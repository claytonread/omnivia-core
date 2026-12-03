"""Core-owned Workspace Activity Summary artifact writer and `artifact.card` composition.

R151 C11 (owner inputs 22 November 2026): Core owns the durable summary bytes, the
append-only reference/revision, provenance and the viewer access check; the producer is
the Workspace Activity Summary's "Write summary artifact" step, and Platform renders the
`artifact.card` family this module composes. This module is the Core half only and is
**disabled by default**: no route, command, IPC, executor or producer registration calls
it, and nothing here activates or publishes anything.

**Custody.** `write_summary_artifact` publishes the summary bytes first, content-addressed
under the workspace's own blob root (owner-only temporary file, fsync, atomic replace, then
verification), then registers them, declares the 0097 reference revision `generating`, and
records the existing 0019 artifact row together with the move to `ready` in one fenced
transaction: neither exists without the other. A write that stops before that commit leaves
no 0019 row and no `ready` revision, so a reader cannot be shown a ready card or partial
readable content. An empty authorised result writes nothing at all and returns `None`
(owner rule: no artifact). The receipt is the durable read-back fact: reference id,
revision, artifact id, digest, length, media type and title.

**Cancellation.** Each of those fenced transactions, and the first filesystem effect, is
preceded by the same check: the producing run and step are non-terminal and the run carries
no unsettled stop request. Inside a transaction the answer holds until its commit, so a
stop is either recorded first and refuses the publication, or follows a `ready` revision
that was already committed. No transaction spans the filesystem write, so a stop landing
beside it can leave unreferenced content-addressed bytes, and a catalogue row for them if
it lands after registration. Neither is an artifact; nothing here retracts them, and their
cleanup is not this module's.

**Budget.** For a Run bound to the candidate summary policy the same points (the first
filesystem effect, registration, declaration and the `ready` transition) also prove its
budget (:func:`summary_execution_budget.require_publication`): the step's open attempt is
reserved, the window is open under this process's clock continuity, and the exact bytes were
admitted for this Run and step (by that attempt itself, or for custody recovery by a
reserved attempt of the same step). Whether a Run is budgeted comes from its stored
binding, never from a caller; a v1 Run's policy enforces no ceiling. A `ready` replay is a
read-only fact and proves no budget.

**Retry.** A producing step declares at most one revision of the reference, and every
retry of that step is answered from what is already durable, never by a second revision:

- `ready`: the committed receipt is a read-only fact, answered without liveness, so it
  survives a later stop. Different content for it is `revision_conflict`.
- `generating`, no 0019 row: nothing about the output was committed (no digest, length or
  source snapshot), so a live retry resumes the same revision with the content it brings.
- `generating` with exactly this revision's deterministic 0019 row (a partial write from
  before the row and `ready` shared one transaction): the existing generating-to-ready
  transition completes it, once the row and its registered, rehashed bytes agree.
  :func:`recover_summary_artifact` does that from custody alone, without new content.
- Anything else stays refused: a newer revision (`stale_revision`), another run, title or
  words, a failed/cancelled revision, a different or unaccounted-for 0019 row
  (`revision_conflict`/`interrupted_unknown`), missing or tampered bytes
  (`missing_object`), and every write while the producer is not live.

**Composition.** `compose_artifact_card` derives the accepted `artifact.card` payload from
the same Core rows the reference reader is authorised against: `artifactId`, `revision`,
`title`, `meta` (the frozen D2 string), `state`, and `words` only while `generating`. It
never publishes run/step/checksum/media/length. The owning Core Chat registry registers the
`artifact.card` family (version 1.0.0; registry version 5 in this candidate); the matching
Platform decoder is the cross-repo half and is not implemented or claimed here.

**Activation.** Still requires B2 to admit the named "Write summary artifact" step and a
real write to yield a durable receipt plus an authorised read-back. A late revision never
overrides a newer one: the foundation's current-revision read refuses an older revision as
`stale_revision`, and every revision is append-only.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from omnivia_core.contracts.v1 import (
    RUN_STEP_TERMINAL_STATUSES,
    RUN_TERMINAL_STATUSES,
)
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import chat_artifact_reference as artifact
from omnivia_core_runtime.service import summary_execution_budget as budget
from omnivia_core_runtime.service.chat_part_registry import (
    ARTIFACT_CARD_PART_TYPE,
    validate_registered_payload,
)
from omnivia_core_runtime.storage.agent_runtime import (
    RuntimeWriter,
    read_artifact,
    read_blob_availability,
    read_run,
    runtime_writer,
)
from omnivia_core_runtime.storage.runtime_stop import read_unsettled_stop_request
from omnivia_core_runtime.workspace.blob_publication import (
    blob_is_intact,
    blob_path,
    publish_blob,
)

#: The frozen first family version for the producer-first `artifact.card` registration.
ARTIFACT_CARD_FAMILY_VERSION: Final = "1.0.0"
#: The 0019 `artifact_kind` this Core writer records for the summary.
SUMMARY_ARTIFACT_KIND: Final = "chat.workspace_activity_summary"
#: The summary media type the smallest Core writer accepts.
SUMMARY_MEDIA_TYPE: Final = "text/markdown"


class SummaryArtifactRefused(Exception):
    """One bounded refusal; no ready artifact is left behind."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason: str = reason


@dataclass(frozen=True, slots=True)
class SummaryArtifactReceipt:
    """The durable receipt a successful write returns for read-back/recovery."""

    reference_id: str
    revision: int
    artifact_id: str
    content_digest: str
    content_length_bytes: int
    media_type: str
    title: str
    title_provenance: str
    blob_path: Path


@dataclass(frozen=True, slots=True)
class SummaryArtifactRead:
    """One authorised read-back of the durable bytes and their reference facts."""

    receipt: SummaryArtifactReceipt
    content: bytes


def _digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _artifact_id(workspace_id: str, reference_id: str, revision: int) -> str:
    digest = hashlib.sha256(
        f"{workspace_id}\x1f{reference_id}\x1f{revision}".encode()
    ).hexdigest()
    return f"artifact-{digest[:48]}"


def require_live_producer(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    run_step_id: str,
) -> None:
    """Refuse unless the producing run and step are non-terminal and no stop is open.

    Authoritative only inside a fenced transaction, where nothing can record a stop between
    this answer and the commit. Outside one it only spares an effect already known unwanted.
    """
    run = read_run(connection, workspace_id=workspace_id, run_id=run_id)
    if (
        run is None
        or run.status in RUN_TERMINAL_STATUSES
        or not any(
            step.run_step_id == run_step_id
            and step.status not in RUN_STEP_TERMINAL_STATUSES
            for step in run.steps
        )
        or read_unsettled_stop_request(
            connection, workspace_id=workspace_id, run_id=run_id
        )
        is not None
    ):
        raise SummaryArtifactRefused("producer_not_live")


def _append_artifact_row(
    writer: RuntimeWriter,
    *,
    artifact_id: str,
    run_id: str,
    run_step_id: str,
    content_digest: str,
    content_length_bytes: int,
    produced_at_us: int,
) -> None:
    """The one 0019 row write, isolated so an abort can be proven in tests."""
    writer.append_artifact(
        artifact_id=artifact_id,
        run_id=run_id,
        run_step_id=run_step_id,
        artifact_kind=SUMMARY_ARTIFACT_KIND,
        media_type=SUMMARY_MEDIA_TYPE,
        content_checksum=content_digest,
        content_length_bytes=content_length_bytes,
        produced_at_us=produced_at_us,
    )


def _register_blob_object(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_id: str,
    run_step_id: str,
    content_digest: str,
    content_length_bytes: int,
    now_us: int,
    prove: Callable[[], None],
) -> None:
    """Register the published bytes in the immutable blob catalogue.

    This is the smallest legitimate custody registration: a verified content identity in
    `omnivia_blob_objects`, so `read_blob_availability` can answer for the summary bytes
    and a later retention/integrity pass can see the object. Retention/quota/gc policy is
    still a separate accepted slice; this row only records the identity that exists.
    """
    available = read_blob_availability(
        connection, workspace_id=workspace_id, content_checksum=content_digest
    )
    if available.available:
        if available.content_length_bytes != content_length_bytes:
            raise SummaryArtifactRefused("invalid_payload")
        return
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        require_live_producer(
            connection,
            workspace_id=workspace_id,
            run_id=run_id,
            run_step_id=run_step_id,
        )
        prove()
        writer.connection.execute(
            "INSERT INTO omnivia_blob_objects "
            "(workspace_id, content_digest, content_length_bytes, created_at_us, "
            "verified_at_us) VALUES (?, ?, ?, ?, ?)",
            (
                workspace_id,
                content_digest,
                content_length_bytes,
                now_us,
                now_us,
            ),
        )


def _step_revision(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
) -> artifact.StoredArtifactReference | None:
    """The one revision this producing step declared, if any.

    Found by workspace and step alone, whatever reference the caller names, so a retry under
    another reference is `revision_conflict` rather than a fresh step. Only the current
    revision answers a retry: an older one is `stale_revision`, so a late retry never
    overrides a newer revision. It must carry the same declaration binding (run, title, no
    words) and still be `generating` or `ready`; otherwise `revision_conflict`, since a
    failed/cancelled revision is committed history.
    """
    declared = [
        artifact._row(connection, tuple(row))
        for row in connection.execute(
            f"SELECT {artifact._REFERENCE_COLUMNS} FROM {artifact._REFERENCES} "
            "WHERE workspace_id = ? AND run_step_id = ? ORDER BY revision DESC",
            (workspace_id, run_step_id),
        )
    ]
    if not declared:
        return None
    if any(row.reference_id != reference_id for row in declared):
        raise SummaryArtifactRefused("revision_conflict")
    prior = declared[0]
    current = artifact._read_current(
        connection, workspace_id=workspace_id, reference_id=reference_id
    )
    if current is None or current.revision != prior.revision:
        raise SummaryArtifactRefused("stale_revision")
    binding = (run_id, *artifact._declared_title(title), None)
    if (prior.run_id, prior.title, prior.title_provenance, prior.words) != binding or (
        prior.lifecycle not in ("generating", "ready")
    ):
        raise SummaryArtifactRefused("revision_conflict")
    return prior


def _custody_proved(
    connection: sqlite3.Connection,
    blobs_root: Path,
    *,
    workspace_id: str,
    content_digest: str,
    content_length_bytes: int,
) -> bool:
    """Whether the catalogue and the rehashed bytes both agree with this digest/length."""
    available = read_blob_availability(
        connection, workspace_id=workspace_id, content_checksum=content_digest
    )
    return (
        available.available
        and available.content_length_bytes == content_length_bytes
        and blob_is_intact(blobs_root, content_digest, content_length_bytes, rehash=True)
    )


def _ready_receipt(
    connection: sqlite3.Connection,
    prior: artifact.StoredArtifactReference,
    *,
    blobs_root: Path,
) -> SummaryArtifactReceipt:
    """The receipt of a `ready` revision this writer committed, once its custody is proved.

    The writer's own identity/custody check, not a read grant: no viewer, no liveness. The
    revision must map this writer's deterministic 0019 row, and that row, the blob
    catalogue and the rehashed bytes must agree with its digest and length.
    """
    if (
        prior.artifact_id
        != _artifact_id(prior.workspace_id, prior.reference_id, prior.revision)
        or prior.content_digest is None
        or prior.content_length_bytes is None
        or prior.media_type != SUMMARY_MEDIA_TYPE
    ):
        raise SummaryArtifactRefused("revision_conflict")
    row = read_artifact(
        connection, workspace_id=prior.workspace_id, artifact_id=prior.artifact_id
    )
    if (
        row is None
        or (
            row.run_id,
            row.run_step_id,
            row.artifact_kind,
            row.media_type,
            row.content_checksum,
            row.content_length_bytes,
        )
        != (
            prior.run_id,
            prior.run_step_id,
            SUMMARY_ARTIFACT_KIND,
            SUMMARY_MEDIA_TYPE,
            prior.content_digest,
            prior.content_length_bytes,
        )
        or not _custody_proved(
            connection,
            blobs_root,
            workspace_id=prior.workspace_id,
            content_digest=prior.content_digest,
            content_length_bytes=prior.content_length_bytes,
        )
    ):
        raise SummaryArtifactRefused("missing_object")
    return SummaryArtifactReceipt(
        reference_id=prior.reference_id,
        revision=prior.revision,
        artifact_id=prior.artifact_id,
        content_digest=prior.content_digest,
        content_length_bytes=prior.content_length_bytes,
        media_type=SUMMARY_MEDIA_TYPE,
        title=prior.title,
        title_provenance=prior.title_provenance,
        blob_path=blob_path(blobs_root, prior.content_digest),
    )


def read_step_receipt(
    connection: sqlite3.Connection,
    blobs_root: Path,
    *,
    workspace_id: str,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
) -> SummaryArtifactReceipt | None:
    """This step's committed `ready` receipt, or `None` while it has none.

    Read-only and asks no liveness: a stop after the commit does not unmake it. It proves
    the binding, the mapping and the custody (`_ready_receipt`) for no viewer; a viewer is
    answered only by that viewer's authorised :func:`read_summary_artifact`.
    """
    prior = _step_revision(
        connection,
        workspace_id=workspace_id,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
    )
    if prior is None or prior.lifecycle != "ready":
        return None
    return _ready_receipt(connection, prior, blobs_root=blobs_root)


def recover_summary_artifact(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    blobs_root: Path,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
    declared_at_us: int,
    clock: budget.ExecutionClock = budget.PROCESS_CLOCK,
) -> SummaryArtifactReceipt | None:
    """Finish this step's revision from durable custody alone, or return `None`.

    `None`: nothing about the output is durable (no revision, or a `generating` one with no
    0019 row), so the caller must produce the content. A `generating` revision whose own
    deterministic 0019 row exists is completed with the bytes that row names, read from the
    registered object after a rehash, through :func:`write_summary_artifact`: nothing is
    recomputed, no row is appended, and its liveness checks still apply.
    """
    prior = _step_revision(
        connection,
        workspace_id=workspace_id,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
    )
    if prior is None:
        return None
    if prior.lifecycle == "ready":
        return _ready_receipt(connection, prior, blobs_root=blobs_root)
    artifact_id = _artifact_id(workspace_id, reference_id, prior.revision)
    produced = [
        str(row[0])
        for row in connection.execute(
            "SELECT artifact_id FROM omnivia_runtime_artifacts "
            "WHERE workspace_id = ? AND run_id = ? AND run_step_id = ?",
            (workspace_id, run_id, run_step_id),
        )
    ]
    if not produced:
        return None
    row = read_artifact(connection, workspace_id=workspace_id, artifact_id=artifact_id)
    if (
        produced != [artifact_id]
        or row is None
        or row.artifact_kind != SUMMARY_ARTIFACT_KIND
        or row.media_type != SUMMARY_MEDIA_TYPE
    ):
        # A row this revision cannot account for keeps its `interrupted_unknown` reading.
        raise SummaryArtifactRefused("interrupted_unknown")
    if not _custody_proved(
        connection,
        blobs_root,
        workspace_id=workspace_id,
        content_digest=row.content_checksum,
        content_length_bytes=row.content_length_bytes,
    ):
        raise SummaryArtifactRefused("missing_object")
    return _write(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        blobs_root=blobs_root,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
        content=blob_path(blobs_root, row.content_checksum).read_bytes(),
        declared_at_us=declared_at_us,
        clock=clock,
        custody_recovery=True,
    )


def write_activity_summary_artifact(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    blobs_root: Path,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
    summary: bytes | None,
    declared_at_us: int,
    clock: budget.ExecutionClock = budget.PROCESS_CLOCK,
) -> SummaryArtifactReceipt | None:
    """The B2 Write summary artifact step's entry point.

    An empty/absent authorised summary writes nothing at all (owner rule: no artifact).
    """
    if not summary:
        return None
    return _write(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        blobs_root=blobs_root,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
        content=summary,
        declared_at_us=declared_at_us,
        clock=clock,
        custody_recovery=False,
    )


def write_summary_artifact(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    blobs_root: Path,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
    content: bytes,
    declared_at_us: int,
    clock: budget.ExecutionClock = budget.PROCESS_CLOCK,
) -> SummaryArtifactReceipt | None:
    """Write one summary revision, or write nothing for an empty result.

    The caller is the B2 "Write summary artifact" step. `None` means the authorised result
    was empty, so the owner rule says no artifact: no reference, no 0019 row, no bytes. A
    producing step that is no longer live is refused as `producer_not_live`. An exact replay
    of a committed revision only reads it back, so it is answered whatever happened since.
    A retry of a step whose revision is still `generating` resumes that same revision.
    A budgeted Run's new bytes must have been admitted by the step's open attempt.
    """
    return _write(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        blobs_root=blobs_root,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
        content=content,
        declared_at_us=declared_at_us,
        clock=clock,
        custody_recovery=False,
    )


def _write(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    blobs_root: Path,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
    content: bytes,
    declared_at_us: int,
    clock: budget.ExecutionClock,
    custody_recovery: bool,
) -> SummaryArtifactReceipt | None:
    if type(content) is not bytes:
        raise SummaryArtifactRefused("invalid_payload")
    if not content:
        return None
    digest = _digest(content)

    def prove() -> None:
        try:
            budget.require_publication(
                connection,
                workspace_id=workspace_id,
                run_id=run_id,
                run_step_id=run_step_id,
                content_digest=digest,
                content_length_bytes=len(content),
                clock=clock,
                custody_recovery=custody_recovery,
            )
        except budget.BudgetRefused as refused:
            raise SummaryArtifactRefused(refused.reason) from refused

    prior = _step_revision(
        connection,
        workspace_id=workspace_id,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
    )
    if prior is not None and prior.lifecycle == "ready":
        receipt = _ready_receipt(connection, prior, blobs_root=blobs_root)
        if (receipt.content_digest, receipt.content_length_bytes) == (digest, len(content)):
            return receipt
        # A different result under the same producing step/reference cannot rewrite the
        # committed revision; a revise must name a new step (new intent).
        raise SummaryArtifactRefused("revision_conflict")
    # The first filesystem effect happens inside a fenced transaction, after liveness and
    # the budget are proved in it: a stale owner is refused by the fence before any bytes
    # reach the disk, and no stop can be recorded between the proof and the write.
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        require_live_producer(
            connection, workspace_id=workspace_id, run_id=run_id, run_step_id=run_step_id
        )
        prove()
        # The workspace blob root is the writer's own content-addressed custody; create it
        # owner-only if this is the first publication on the workspace.
        blobs_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        blob = publish_blob(blobs_root, digest, content)
    _register_blob_object(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        run_id=run_id,
        run_step_id=run_step_id,
        content_digest=digest,
        content_length_bytes=len(content),
        now_us=declared_at_us,
        prove=prove,
    )

    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        require_live_producer(
            connection,
            workspace_id=workspace_id,
            run_id=run_id,
            run_step_id=run_step_id,
        )
        prove()
        # The step's revision is still what the retry decided on, so the declaration below
        # returns that same revision rather than appending another.
        if (
            _step_revision(
                connection,
                workspace_id=workspace_id,
                reference_id=reference_id,
                run_id=run_id,
                run_step_id=run_step_id,
                title=title,
            )
            != prior
        ):
            raise SummaryArtifactRefused("revision_conflict")
        declared = artifact._declare_locked(
            connection,
            workspace_id=workspace_id,
            reference_id=reference_id,
            run_id=run_id,
            run_step_id=run_step_id,
            title=title,
            declared_at_us=declared_at_us,
            words=None,  # unsupported/absent word count is never invented
        )
    artifact_id = _artifact_id(workspace_id, reference_id, declared.revision)
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        require_live_producer(
            connection,
            workspace_id=workspace_id,
            run_id=run_id,
            run_step_id=run_step_id,
        )
        prove()
        existing = read_artifact(
            connection, workspace_id=workspace_id, artifact_id=artifact_id
        )
        if existing is None:
            _append_artifact_row(
                writer,
                artifact_id=artifact_id,
                run_id=run_id,
                run_step_id=run_step_id,
                content_digest=digest,
                content_length_bytes=len(content),
                produced_at_us=declared_at_us,
            )
        elif (
            existing.run_id,
            existing.run_step_id,
            existing.artifact_kind,
            existing.media_type,
            existing.content_checksum,
            existing.content_length_bytes,
        ) != (
            run_id,
            run_step_id,
            SUMMARY_ARTIFACT_KIND,
            SUMMARY_MEDIA_TYPE,
            digest,
            len(content),
        ):
            # This revision's row is immutable: only its own bytes may complete it.
            raise SummaryArtifactRefused("revision_conflict")
        completed = artifact._complete_locked(
            connection,
            workspace_id=workspace_id,
            reference_id=reference_id,
            revision=declared.revision,
            artifact_id=artifact_id,
            completed_at_us=declared_at_us,
        )
        if completed.lifecycle != "ready" or completed.artifact_id != artifact_id:
            raise SummaryArtifactRefused("write_failure")
    return SummaryArtifactReceipt(
        reference_id=completed.reference_id,
        revision=completed.revision,
        artifact_id=artifact_id,
        content_digest=digest,
        content_length_bytes=len(content),
        media_type=SUMMARY_MEDIA_TYPE,
        title=completed.title,
        title_provenance=completed.title_provenance,
        blob_path=blob,
    )


def compose_artifact_card(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    reference_id: str,
    viewer_id: str | None,
) -> dict[str, object]:
    """Compose the accepted `artifact.card` payload from authorised Core facts only."""
    view = artifact.read_artifact_reference(
        connection,
        workspace_id=workspace_id,
        reference_id=reference_id,
        viewer_id=viewer_id,
    )
    payload: dict[str, object] = {
        "artifactId": view.reference_id,
        "revision": view.revision,
        "title": view.title,
        "meta": view.meta,
        "state": view.state,
    }
    if view.state == "generating" and view.words is not None:
        payload["words"] = view.words
    validate_registered_payload(ARTIFACT_CARD_PART_TYPE, payload)
    return payload


def read_summary_artifact(
    connection: sqlite3.Connection,
    blobs_root: Path,
    *,
    workspace_id: str,
    reference_id: str,
    viewer_id: str | None,
    revision: int | None = None,
) -> SummaryArtifactRead:
    """Reopen the summary for an authorised viewer and verify its durable bytes."""
    view = artifact.read_artifact_reference(
        connection,
        workspace_id=workspace_id,
        reference_id=reference_id,
        viewer_id=viewer_id,
        revision=revision,
    )
    if view.state != "ready":
        raise SummaryArtifactRefused("not_ready")
    stored = artifact._read_revision(  # the authorised reader's own row, not a second source
        connection,
        workspace_id=workspace_id,
        reference_id=reference_id,
        revision=view.revision,
    )
    if (
        stored is None
        or stored.artifact_id is None
        or stored.content_digest is None
        or stored.content_length_bytes is None
        or stored.media_type is None
    ):
        raise SummaryArtifactRefused("not_ready")
    if not blob_is_intact(
        blobs_root,
        stored.content_digest,
        stored.content_length_bytes,
        rehash=True,
    ):
        raise SummaryArtifactRefused("missing_object")
    receipt = SummaryArtifactReceipt(
        reference_id=stored.reference_id,
        revision=stored.revision,
        artifact_id=stored.artifact_id,
        content_digest=stored.content_digest,
        content_length_bytes=stored.content_length_bytes,
        media_type=stored.media_type,
        title=stored.title,
        title_provenance=stored.title_provenance,
        blob_path=blob_path(blobs_root, stored.content_digest),
    )
    return SummaryArtifactRead(receipt=receipt, content=receipt.blob_path.read_bytes())
