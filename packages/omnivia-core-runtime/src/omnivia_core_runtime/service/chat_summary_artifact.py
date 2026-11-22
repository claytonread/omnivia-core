"""Core-owned Workspace Activity Summary artifact writer and `artifact.card` composition.

R151 C11 (owner inputs 22 November 2026): Core owns the durable summary bytes, the
append-only reference/revision, provenance and the viewer access check; the producer is
the Workspace Activity Summary's "Write summary artifact" step, and Platform renders the
`artifact.card` family this module composes. This module is the Core half only and is
**disabled by default**: no route, command, IPC, executor or producer registration calls
it, and nothing here activates or publishes anything.

**Custody.** `write_summary_artifact` publishes the summary bytes first, content-addressed
under the workspace's own blob root (owner-only temporary file, fsync, atomic replace, then
verification), then records the existing 0019 artifact row, declares the 0097 reference
revision, and completes it to `ready`. A write that stops before completion leaves the
reference `generating` (never `ready`); the bytes are only at their address, so a reader
cannot be shown a ready card or partial readable content. An empty authorised result writes
nothing at all and returns `None` (owner rule: no artifact). The receipt is the durable
read-back fact: reference id, revision, artifact id, digest, length, media type and title.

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
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import chat_artifact_reference as artifact
from omnivia_core_runtime.service.chat_part_registry import (
    ARTIFACT_CARD_PART_TYPE,
    validate_registered_payload,
)
from omnivia_core_runtime.storage.agent_runtime import (
    append_artifact,
    read_blob_availability,
    runtime_writer,
)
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


def _append_artifact_row(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    artifact_id: str,
    run_id: str,
    run_step_id: str,
    content_digest: str,
    content_length_bytes: int,
    produced_at_us: int,
) -> None:
    """The one 0019 row write, isolated so an abort can be proven in tests."""
    append_artifact(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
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
    content_digest: str,
    content_length_bytes: int,
    now_us: int,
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
) -> SummaryArtifactReceipt | None:
    """The B2 Write summary artifact step's entry point.

    An empty/absent authorised summary writes nothing at all (owner rule: no artifact).
    """
    if not summary:
        return None
    return write_summary_artifact(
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
) -> SummaryArtifactReceipt | None:
    """Write one summary revision, or write nothing for an empty result.

    The caller is the B2 "Write summary artifact" step. `None` means the authorised result
    was empty, so the owner rule says no artifact: no reference, no 0019 row, no bytes.
    """
    if type(content) is not bytes:
        raise SummaryArtifactRefused("invalid_payload")
    if not content:
        return None
    digest = _digest(content)
    current = artifact._read_current(
        connection, workspace_id=workspace_id, reference_id=reference_id
    )
    if current is not None and current.run_step_id == run_step_id:
        if (
            current.lifecycle == "ready"
            and current.content_digest == digest
            and current.content_length_bytes == len(content)
            and current.artifact_id is not None
            and current.media_type == SUMMARY_MEDIA_TYPE
        ):
            return SummaryArtifactReceipt(
                reference_id=current.reference_id,
                revision=current.revision,
                artifact_id=current.artifact_id,
                content_digest=str(current.content_digest),
                content_length_bytes=int(current.content_length_bytes or 0),
                media_type=SUMMARY_MEDIA_TYPE,
                title=current.title,
                title_provenance=current.title_provenance,
                blob_path=blob_path(blobs_root, digest),
            )
        # A different result under the same producing step/reference cannot rewrite the
        # committed revision; a revise must name a new step (new intent).
        raise SummaryArtifactRefused("revision_conflict")
    # The workspace blob root is the writer's own content-addressed custody; create it
    # owner-only if this is the first publication on the workspace.
    blobs_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    blob = publish_blob(blobs_root, digest, content)
    _register_blob_object(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        content_digest=digest,
        content_length_bytes=len(content),
        now_us=declared_at_us,
    )

    declared = artifact.declare_artifact_reference(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
        declared_at_us=declared_at_us,
        words=None,  # unsupported/absent word count is never invented
    )
    artifact_id = _artifact_id(workspace_id, reference_id, declared.revision)
    _append_artifact_row(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        artifact_id=artifact_id,
        run_id=run_id,
        run_step_id=run_step_id,
        content_digest=digest,
        content_length_bytes=len(content),
        produced_at_us=declared_at_us,
    )
    completed = artifact.complete_artifact_reference(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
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
