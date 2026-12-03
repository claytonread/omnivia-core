"""Chat artifact references: row 11's Core reference over the existing 0019 rows.

R151 Q8 / P0.4 (owner resolution 11 November 2026 section 1; Workspace Activity Summary
contract section 4; governed-actions packet section 6; ADR-055 section 5.3). This is the
**Core foundation only, disabled by default**: it is not wired to a route, command,
renderer, Chat part registry, producer registration or activation flag, and no Chat wire
type, `PART_REGISTRY_VERSION` bump or Platform change exists because of it. Its only callers
are its tests until a later B2 producer-first change supplies the named Workflow Run step.

**One reference, monotonic revisions.** A reference is a workspace-scoped, opaque Core
identity; the same text in another Workspace is a different artifact. Revisions are
Core-assigned, gapless and strictly monotonic from 1: :func:`declare_artifact_reference`
appends the next revision as `generating`, a revision is never rewritten (the migration
admits exactly one forward transition, generating to one terminal state), and a revise is
revision n+1 that leaves the earlier mapping untouched.

**Four truthful states, derived from Core facts.** `ready` needs the one `0019`
`omnivia_runtime_artifacts` row the named producing Run step wrote: the revision maps it,
and its run, step, media type, byte length and checksum must agree with the stored
revision facts. `failed` and `cancelled` need a Core terminal fact for the named step,
attempt or run and no mapped row. `generating` needs the named step to still be
non-terminal. Anything else -- an `uncertain` attempt or run, a `skipped` step, a succeeded
step/run with no row, an unmapped row, contradictory terminal facts -- has no truthful
state and is refused as `interrupted_unknown`; it is never shown as one of the four. The
stored lifecycle is the recorded fact; :func:`read_artifact_reference` re-derives the
current answer from these facts, so a local timer cannot advance a card.

**Refusals are a partition, not states.** :class:`ArtifactReferenceRefused` carries exactly
one of the contract's ten words and no fact beyond it. Revision events first resolve range,
then order, then conflict, then staleness; an older revision is `stale_revision`, a latest
terminal revision with a different outcome is `revision_conflict`, and an exact same-binding
replay is idempotent with no write.

**Viewer authorisation is rechecked on every read.** The Core runtime in this base has one
recognised principal for a workspace -- the configured Personal-mode local owner -- so the
read path re-proves `local_owner_label_grant` for the caller's workspace on each call.
Every other principal, a missing viewer and a Workspace/principal mismatch are
`unauthorised`; nothing is cached and no partial fact is disclosed. A reference from
another Workspace is simply not found in the fenced Workspace (`unknown_reference`): it is
never rebound.

**Title provenance and words.** A title is either the named step's declared text (trimmed
NFC UTF-8, 1-256 bytes, control characters refused) or the explicit `declared_none`
declaration stored as the empty string; a raw empty/whitespace title is refused because it
cannot distinguish the two. `words` is optional, measured, 0-100,000,000 and present only
on a `generating` revision; absence is not zero, and a late measurement is not attachable
to a committed revision.

The bounded display projection is intentionally *not* produced here: the `meta` derivation
below is the Core reference's deterministic input fact, frozen by owner decision D2 as
``<media_type> · <content_length_bytes> B`` and produced by the one shared
:func:`format_artifact_meta`; the exact `artifact.card` payload remains the later
producer-first registration's contract.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from omnivia_core.contracts.v1 import (
    ATTEMPT_STATUS_CANCELLED,
    ATTEMPT_STATUS_FAILED,
    ATTEMPT_STATUS_UNCERTAIN,
    RUN_STATUS_CANCELLED,
    RUN_STEP_STATUSES,
    RUN_STEP_TERMINAL_STATUSES,
    RUN_TERMINAL_STATUSES,
    Attempt,
    RunStep,
)
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.storage.agent_runtime import (
    read_run,
    read_run_steps,
    runtime_writer,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.retrieval import local_owner_label_grant

#: The closed lifecycle vocabulary (ADR-055 section 5.3; packet section 6.4).
ARTIFACT_REFERENCE_STATES: Final = ("generating", "ready", "failed", "cancelled")
ARTIFACT_REFERENCE_TERMINAL_STATES: Final = ("ready", "failed", "cancelled")
_GENERATING: Final = "generating"
_READY: Final = "ready"
_FAILED: Final = "failed"
_CANCELLED: Final = "cancelled"

#: The contract's ten bounded refusal words (packet section 6.8), as a closed set.
ARTIFACT_REFERENCE_REFUSALS: Final = (
    "invalid_reference",
    "unknown_reference",
    "revision_out_of_range",
    "revision_out_of_order",
    "revision_conflict",
    "stale_revision",
    "missing_object",
    "invalid_payload",
    "interrupted_unknown",
    "unauthorised",
)

#: Core's title-provenance vocabulary. An empty title is only ever the explicit second one.
TITLE_DECLARED: Final = "declared"
TITLE_DECLARED_NONE: Final = "declared_none"

#: The Platform `artifact.card` display/wire unsafe-text set, mirrored by the writer so a
#: committed title is always drawable: control (Cc), format (Cf), surrogate (Cs), line
#: separator (Zl) and paragraph separator (Zp). SQL cannot express Unicode categories, so
#: this check is writer-fronted and the migration's column CHECK deliberately keeps only
#: the structural bound (see migration 0097).
_TITLE_UNSAFE_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})

MAX_ARTIFACT_REFERENCE_REVISION: Final = 2_147_483_647
MAX_ARTIFACT_WORD_COUNT: Final = 100_000_000
MAX_ARTIFACT_TITLE_BYTES: Final = 256
MAX_ARTIFACT_META_BYTES: Final = 1024

#: Owner decision D2 (11 November 2026): the one frozen separator in the artifact meta
#: string, and the canonical media-type grammar the formatter validates. The producer form
#: is authoritative; the Platform display/fixture formatter mirrors it.
META_SEPARATOR: Final = " · "
_CANONICAL_MEDIA_TYPE: Final = re.compile(
    r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}$"
)

#: The existing 0019 table this module maps onto -- never a second byte store.
_ARTIFACTS: Final = "omnivia_runtime_artifacts"
_REFERENCES: Final = "chat_artifact_references"

_REFERENCE_ID: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_WORKSPACE_ID: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_CHECKSUM: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)

_REFERENCE_COLUMNS: Final = (
    "workspace_id, reference_id, revision, lifecycle, run_id, run_step_id, title, "
    "title_provenance, artifact_id, content_digest, content_length_bytes, media_type, "
    "words, declared_at_us, completed_at_us"
)


class ArtifactReferenceRefused(Exception):
    """One bounded refusal outside the card; never a state and never a success claim."""

    def __init__(self, reason: str) -> None:
        if reason not in ARTIFACT_REFERENCE_REFUSALS:
            raise ValueError("an artifact reference refusal is one of the ten words")
        super().__init__(reason)
        self.reason: str = reason


@dataclass(frozen=True, slots=True)
class StoredArtifactReference:
    """One revision row, materialised from its own columns.

    Internal to this foundation and its tests: the card's payload never carries the
    reference, run/step, checksum, media type or byte length.
    """

    workspace_id: str
    reference_id: str
    revision: int
    lifecycle: str
    run_id: str
    run_step_id: str
    title: str
    title_provenance: str
    artifact_id: str | None
    content_digest: str | None
    content_length_bytes: int | None
    media_type: str | None
    words: int | None
    declared_at_us: int
    completed_at_us: int | None


@dataclass(frozen=True, slots=True)
class ArtifactReferenceView:
    """The bounded current fact set a reader may be told, derived from Core rows only.

    Deliberately not a wire payload: row 11's `artifact.card` type, its exact keys and
    its registration are the later producer-first change, not this module.
    """

    reference_id: str
    revision: int
    state: str
    title: str
    meta: str
    words: int | None


# --- bounded values -------------------------------------------------------------------


def _text(value: object) -> str:
    if type(value) is not str or not value:
        raise ArtifactReferenceRefused("invalid_payload")
    return value


def _reference_id(value: object) -> str:
    """The packet 6.2 id grammar: 1-128 UTF-8 bytes, bounded Core id characters."""
    if type(value) is not str:
        raise ArtifactReferenceRefused("invalid_reference")
    if not 1 <= len(value.encode("utf-8")) <= 128 or _REFERENCE_ID.fullmatch(value) is None:
        raise ArtifactReferenceRefused("invalid_reference")
    return value


def _workspace_id(value: object) -> str:
    if type(value) is not str or _WORKSPACE_ID.fullmatch(value) is None:
        raise ArtifactReferenceRefused("invalid_reference")
    return value


def _timestamp(value: object) -> int:
    if type(value) is not int or isinstance(value, bool) or value <= 0:
        raise ArtifactReferenceRefused("invalid_payload")
    return value


def _revision(value: object) -> int:
    if type(value) is not int or isinstance(value, bool):
        raise ArtifactReferenceRefused("invalid_payload")
    if not 1 <= value <= MAX_ARTIFACT_REFERENCE_REVISION:
        raise ArtifactReferenceRefused("revision_out_of_range")
    return value


def _declared_title(title: object) -> tuple[str, str]:
    """The stored title and its provenance.

    `None` is the producer's explicit "the named step declared no title" fact and stores
    the empty string under `declared_none`. A string is the declared title: trimmed,
    NFC-normalised, 1-256 UTF-8 bytes, and no character from the display/wire unsafe set
    (Cc/Cf/Cs/Zl/Zp, the same classes the Platform `artifact.card` projection refuses).
    A raw empty or whitespace-only string is refused because it cannot say which
    provenance it means.

    Residual: the Platform display/wire still deliberately requires a non-empty title, so
    the `declared_none` empty-title path is not yet drawable; cross-repo title-emptiness
    parity lands with the producer-first/registration display change.
    """
    if title is None:
        return "", TITLE_DECLARED_NONE
    text = _text(title).strip()
    normalized = unicodedata.normalize("NFC", text)
    if any(
        unicodedata.category(character) in _TITLE_UNSAFE_CATEGORIES
        for character in normalized
    ):
        raise ArtifactReferenceRefused("invalid_payload")
    unencodable = False
    try:
        encoded = normalized.encode("utf-8")
    except UnicodeEncodeError:
        unencodable = True
        encoded = b""
    if unencodable or not 1 <= len(encoded) <= MAX_ARTIFACT_TITLE_BYTES:
        raise ArtifactReferenceRefused("invalid_payload")
    return normalized, TITLE_DECLARED


def _word_count(words: object) -> int | None:
    if words is None:
        return None
    if type(words) is not int or isinstance(words, bool):
        raise ArtifactReferenceRefused("invalid_payload")
    if not 0 <= words <= MAX_ARTIFACT_WORD_COUNT:
        raise ArtifactReferenceRefused("invalid_payload")
    return words


def _instant_us(value: str) -> int:
    return (datetime.fromisoformat(value) - _EPOCH) // timedelta(microseconds=1)


# --- rows -----------------------------------------------------------------------------


def _row(connection: sqlite3.Connection, row: tuple[Any, ...]) -> StoredArtifactReference:
    return StoredArtifactReference(
        workspace_id=str(row[0]),
        reference_id=str(row[1]),
        revision=int(row[2]),
        lifecycle=str(row[3]),
        run_id=str(row[4]),
        run_step_id=str(row[5]),
        title=str(row[6]),
        title_provenance=str(row[7]),
        artifact_id=None if row[8] is None else str(row[8]),
        content_digest=None if row[9] is None else str(row[9]),
        content_length_bytes=None if row[10] is None else int(row[10]),
        media_type=None if row[11] is None else str(row[11]),
        words=None if row[12] is None else int(row[12]),
        declared_at_us=int(row[13]),
        completed_at_us=None if row[14] is None else int(row[14]),
    )


def _read_current(
    connection: sqlite3.Connection, *, workspace_id: str, reference_id: str
) -> StoredArtifactReference | None:
    row = connection.execute(
        f"SELECT {_REFERENCE_COLUMNS} FROM {_REFERENCES} "
        "WHERE workspace_id = ? AND reference_id = ? "
        "ORDER BY revision DESC LIMIT 1",
        (workspace_id, reference_id),
    ).fetchone()
    return None if row is None else _row(connection, tuple(row))


def _read_revision(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    reference_id: str,
    revision: int,
) -> StoredArtifactReference | None:
    row = connection.execute(
        f"SELECT {_REFERENCE_COLUMNS} FROM {_REFERENCES} "
        "WHERE workspace_id = ? AND reference_id = ? AND revision = ?",
        (workspace_id, reference_id, revision),
    ).fetchone()
    return None if row is None else _row(connection, tuple(row))


def _artifact_row(
    connection: sqlite3.Connection, *, workspace_id: str, artifact_id: str
) -> tuple[str, str | None, str, str, int] | None:
    """The 0019 row's (run_id, run_step_id, media_type, checksum, byte length)."""
    row = connection.execute(
        "SELECT run_id, run_step_id, media_type, content_checksum, content_length_bytes "
        f"FROM {_ARTIFACTS} WHERE workspace_id = ? AND artifact_id = ?",
        (workspace_id, artifact_id),
    ).fetchone()
    if row is None:
        return None
    return (
        str(row[0]),
        None if row[1] is None else str(row[1]),
        str(row[2]),
        str(row[3]),
        int(row[4]),
    )


def _step(connection: sqlite3.Connection, reference: StoredArtifactReference) -> RunStep:
    """The named producing step, read from its 0018 record."""
    steps = read_run_steps(
        connection, workspace_id=reference.workspace_id, run_id=reference.run_id
    )
    for step in steps:
        if step.run_step_id == reference.run_step_id:
            return step
    raise ArtifactReferenceRefused("invalid_payload")


def _latest_attempt(step: RunStep) -> Attempt | None:
    if not step.attempts:
        return None
    return max(step.attempts, key=lambda attempt: attempt.attempt_number)


def _run_status(connection: sqlite3.Connection, reference: StoredArtifactReference) -> str:
    run = read_run(
        connection, workspace_id=reference.workspace_id, run_id=reference.run_id
    )
    if run is None:  # pragma: no cover - the reference's foreign key holds the run
        raise ArtifactReferenceRefused("interrupted_unknown")
    return run.status


def _terminal_facts(
    connection: sqlite3.Connection, reference: StoredArtifactReference
) -> tuple[bool, bool]:
    """(has_failure_fact, has_cancellation_fact) for the named producing step."""
    step = _step(connection, reference)
    attempt = _latest_attempt(step)
    run_status = _run_status(connection, reference)
    failed = step.status == _FAILED or (
        attempt is not None and attempt.status == ATTEMPT_STATUS_FAILED
    )
    cancelled = (
        step.status == _CANCELLED
        or (attempt is not None and attempt.status == ATTEMPT_STATUS_CANCELLED)
        or run_status == RUN_STATUS_CANCELLED
    )
    return failed, cancelled


# --- the writing half -----------------------------------------------------------------


def _producing_step(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    run_step_id: str,
) -> RunStep:
    """The declared producing step, which must belong to the named run."""
    if (
        type(run_id) is not str
        or not run_id
        or _REFERENCE_ID.fullmatch(run_id) is None
        or type(run_step_id) is not str
        or not run_step_id
        or _REFERENCE_ID.fullmatch(run_step_id) is None
    ):
        raise ArtifactReferenceRefused("invalid_payload")
    if read_run(connection, workspace_id=workspace_id, run_id=run_id) is None:
        raise ArtifactReferenceRefused("invalid_payload")
    steps = read_run_steps(connection, workspace_id=workspace_id, run_id=run_id)
    for step in steps:
        if step.run_step_id == run_step_id:
            return step
    raise ArtifactReferenceRefused("invalid_payload")


def _declaration_binding(reference: StoredArtifactReference) -> tuple[object, ...]:
    return (
        reference.run_id,
        reference.run_step_id,
        reference.title,
        reference.title_provenance,
        reference.words,
    )


def _declare_locked(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
    declared_at_us: int,
    words: int | None = None,
) -> StoredArtifactReference:
    """:func:`declare_artifact_reference`, for a caller already inside a fenced write."""
    workspace = _workspace_id(workspace_id)
    reference = _reference_id(reference_id)
    declared_at = _timestamp(declared_at_us)
    stored_title, provenance = _declared_title(title)
    stored_words = _word_count(words)
    step = _producing_step(
        connection,
        workspace_id=workspace,
        run_id=run_id,
        run_step_id=run_step_id,
    )
    if step.status not in RUN_STEP_STATUSES or step.status in RUN_STEP_TERMINAL_STATUSES:
        raise ArtifactReferenceRefused("interrupted_unknown")
    if declared_at < _instant_us(step.created_at):
        raise ArtifactReferenceRefused("invalid_payload")
    current = _read_current(connection, workspace_id=workspace, reference_id=reference)
    binding = (
        run_id,
        run_step_id,
        stored_title,
        provenance,
        stored_words,
    )
    if current is not None and _declaration_binding(current) == binding:
        return current
    revision = 1 if current is None else current.revision + 1
    if revision > MAX_ARTIFACT_REFERENCE_REVISION:
        raise ArtifactReferenceRefused("revision_out_of_range")
    connection.execute(
        f"INSERT INTO {_REFERENCES} "
        "(workspace_id, reference_id, revision, lifecycle, run_id, run_step_id, "
        "title, title_provenance, artifact_id, content_digest, content_length_bytes, "
        "media_type, words, declared_at_us, completed_at_us) "
        "VALUES (?, ?, ?, 'generating', ?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, NULL)",
        (
            workspace,
            reference,
            revision,
            run_id,
            run_step_id,
            stored_title,
            provenance,
            stored_words,
            declared_at,
        ),
    )
    created = _read_revision(
        connection, workspace_id=workspace, reference_id=reference, revision=revision
    )
    if created is None:  # pragma: no cover - the committed row is this write's own
        raise StorageError("a declared artifact reference revision could not be read back")
    return created


def declare_artifact_reference(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    reference_id: str,
    run_id: str,
    run_step_id: str,
    title: str | None,
    declared_at_us: int,
    words: int | None = None,
) -> StoredArtifactReference:
    """Declare the next revision of one reference as `generating`.

    Revision 1 starts a reference; every later declaration is revision max + 1 (a revise),
    unless it is an exact replay of the current revision's declaration binding, which
    returns that revision and writes nothing. The producing step must belong to the named
    run and still be non-terminal; a terminal step has no truthful `generating` state.
    """
    with runtime_writer(
        connection,
        identity,
        workspace_id=_workspace_id(workspace_id),
        fencing_generation=fencing_generation,
    ):
        return _declare_locked(
            connection,
            workspace_id=workspace_id,
            reference_id=reference_id,
            run_id=run_id,
            run_step_id=run_step_id,
            title=title,
            declared_at_us=declared_at_us,
            words=words,
        )


def _target_revision(current: StoredArtifactReference, revision: object) -> int:
    """Resolve one revision-bearing event against the reference's current maximum."""
    value = _revision(revision)
    if value > current.revision + 1:
        raise ArtifactReferenceRefused("revision_out_of_order")
    if value == current.revision + 1:
        raise ArtifactReferenceRefused("unknown_reference")
    if value < current.revision:
        raise ArtifactReferenceRefused("stale_revision")
    return value


def _complete_locked(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    reference_id: str,
    revision: int,
    artifact_id: str,
    completed_at_us: int,
) -> StoredArtifactReference:
    """:func:`complete_artifact_reference`, for a caller already inside a fenced write.

    Like the public entry it decides nothing about the producing step's liveness: a caller
    publishing a new row proves that itself, in the same transaction.
    """
    workspace = _workspace_id(workspace_id)
    reference = _reference_id(reference_id)
    artifact = _text(artifact_id)
    if _REFERENCE_ID.fullmatch(artifact) is None:
        raise ArtifactReferenceRefused("invalid_payload")
    completed_at = _timestamp(completed_at_us)
    current = _read_current(connection, workspace_id=workspace, reference_id=reference)
    if current is None:
        raise ArtifactReferenceRefused("unknown_reference")
    _target_revision(current, revision)
    if current.lifecycle == _READY:
        if current.artifact_id == artifact:
            return current
        raise ArtifactReferenceRefused("revision_conflict")
    if current.lifecycle in ARTIFACT_REFERENCE_TERMINAL_STATES:
        raise ArtifactReferenceRefused("revision_conflict")
    facts = _artifact_row(connection, workspace_id=workspace, artifact_id=artifact)
    if facts is None:
        raise ArtifactReferenceRefused("missing_object")
    run_id, run_step_id, media_type, checksum, byte_length = facts
    canonical_media_type = _canonical_media_type(media_type)
    canonical_byte_length = _content_length(byte_length)
    if canonical_media_type is None or canonical_byte_length is None:
        # D2: invalid meta input is not ready-able; no reference or artifact is created.
        raise ArtifactReferenceRefused("invalid_payload")
    if (run_id, run_step_id) != (current.run_id, current.run_step_id):
        raise ArtifactReferenceRefused("missing_object")
    produced = connection.execute(
        f"SELECT COUNT(*) FROM {_ARTIFACTS} WHERE workspace_id = ? AND run_id = ? "
        "AND run_step_id = ?",
        (workspace, current.run_id, current.run_step_id),
    ).fetchone()
    if produced is None or int(produced[0]) != 1:
        raise ArtifactReferenceRefused("invalid_payload")
    mapped = connection.execute(
        f"SELECT 1 FROM {_REFERENCES} WHERE workspace_id = ? AND artifact_id = ?",
        (workspace, artifact),
    ).fetchone()
    if mapped is not None:
        raise ArtifactReferenceRefused("invalid_payload")
    if completed_at < current.declared_at_us:
        raise ArtifactReferenceRefused("invalid_payload")
    connection.execute(
        f"UPDATE {_REFERENCES} SET lifecycle = 'ready', artifact_id = ?, "
        "content_digest = ?, content_length_bytes = ?, media_type = ?, "
        "words = NULL, completed_at_us = ? "
        "WHERE workspace_id = ? AND reference_id = ? AND revision = ?",
        (
            artifact,
            checksum,
            canonical_byte_length,
            canonical_media_type,
            completed_at,
            workspace,
            reference,
            current.revision,
        ),
    )
    completed = _read_revision(
        connection,
        workspace_id=workspace,
        reference_id=reference,
        revision=current.revision,
    )
    if completed is None:  # pragma: no cover - the committed row is this write's own
        raise StorageError("a completed artifact reference revision could not be read back")
    return completed


def complete_artifact_reference(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    reference_id: str,
    revision: int,
    artifact_id: str,
    completed_at_us: int,
) -> StoredArtifactReference:
    """Map the named 0019 row to the current `generating` revision and make it `ready`.

    The row must exist in this workspace, belong to the revision's named producing run and
    step, agree with the row's own facts, and not already be named by another revision. A
    replay naming the same row is idempotent; a different row or a different terminal
    outcome for the same revision is `revision_conflict`.
    """
    with runtime_writer(
        connection,
        identity,
        workspace_id=_workspace_id(workspace_id),
        fencing_generation=fencing_generation,
    ):
        return _complete_locked(
            connection,
            workspace_id=workspace_id,
            reference_id=reference_id,
            revision=revision,
            artifact_id=artifact_id,
            completed_at_us=completed_at_us,
        )


def _record_terminal(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    reference_id: str,
    revision: object,
    lifecycle: str,
    completed_at_us: int,
) -> StoredArtifactReference:
    """The shared failed/cancelled transition, from a truthful Core terminal fact only."""
    workspace = _workspace_id(workspace_id)
    reference = _reference_id(reference_id)
    completed_at = _timestamp(completed_at_us)
    current = _read_current(connection, workspace_id=workspace, reference_id=reference)
    if current is None:
        raise ArtifactReferenceRefused("unknown_reference")
    _target_revision(current, revision)
    if current.lifecycle == lifecycle:
        return current
    if current.lifecycle != _GENERATING:
        raise ArtifactReferenceRefused("revision_conflict")
    produced = connection.execute(
        f"SELECT 1 FROM {_ARTIFACTS} WHERE workspace_id = ? AND run_id = ? "
        "AND run_step_id = ?",
        (workspace, current.run_id, current.run_step_id),
    ).fetchone()
    if produced is not None:
        raise ArtifactReferenceRefused("revision_conflict")
    failed, cancelled = _terminal_facts(connection, current)
    if lifecycle == _FAILED and not failed:
        raise ArtifactReferenceRefused("interrupted_unknown")
    if lifecycle == _CANCELLED and not cancelled:
        raise ArtifactReferenceRefused("interrupted_unknown")
    if failed and cancelled:
        raise ArtifactReferenceRefused("interrupted_unknown")
    if completed_at < current.declared_at_us:
        raise ArtifactReferenceRefused("invalid_payload")
    connection.execute(
        f"UPDATE {_REFERENCES} SET lifecycle = ?, completed_at_us = ?, words = NULL "
        "WHERE workspace_id = ? AND reference_id = ? AND revision = ?",
        (lifecycle, completed_at, workspace, reference, current.revision),
    )
    completed = _read_revision(
        connection,
        workspace_id=workspace,
        reference_id=reference,
        revision=current.revision,
    )
    if completed is None:  # pragma: no cover - the committed row is this write's own
        raise StorageError("a terminal artifact reference revision could not be read back")
    return completed


def fail_artifact_reference(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    reference_id: str,
    revision: int,
    completed_at_us: int,
) -> StoredArtifactReference:
    """Record `failed` for the current revision, only from a Core failure fact."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=_workspace_id(workspace_id),
        fencing_generation=fencing_generation,
    ):
        return _record_terminal(
            connection,
            workspace_id=workspace_id,
            reference_id=reference_id,
            revision=revision,
            lifecycle=_FAILED,
            completed_at_us=completed_at_us,
        )


def cancel_artifact_reference(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    reference_id: str,
    revision: int,
    completed_at_us: int,
) -> StoredArtifactReference:
    """Record `cancelled` for the current revision, only from a Core cancellation fact."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=_workspace_id(workspace_id),
        fencing_generation=fencing_generation,
    ):
        return _record_terminal(
            connection,
            workspace_id=workspace_id,
            reference_id=reference_id,
            revision=revision,
            lifecycle=_CANCELLED,
            completed_at_us=completed_at_us,
        )


# --- the reading half -----------------------------------------------------------------


def _fenced_workspace(connection: sqlite3.Connection, workspace_id: str) -> None:
    """The read's Workspace must be the fenced Workspace, not merely a well-formed id."""
    row = connection.execute(
        "SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1"
    ).fetchone()
    if row is None or str(row[0]) != workspace_id:
        raise ArtifactReferenceRefused("invalid_reference")


def _viewer_authorised(*, workspace_id: str, viewer_id: object) -> None:
    """Re-prove the viewer's authority for this workspace on every read.

    This base's Core runtime recognises exactly one principal per workspace -- the
    configured Personal-mode local owner -- so the grant is evaluated, not assumed:
    another principal, a missing viewer and a Workspace/principal mismatch all deny. A
    future authenticated multi-principal authority replaces this one call, not the read
    path's refusal shape.
    """
    if type(viewer_id) is not str or not viewer_id:
        raise ArtifactReferenceRefused("unauthorised")
    grant = local_owner_label_grant(
        principal_id=viewer_id,
        workspace_id=workspace_id,
        granted_workspace=workspace_id,
    )
    if not grant.all_labels:
        raise ArtifactReferenceRefused("unauthorised")


def _derive_state(
    connection: sqlite3.Connection, reference: StoredArtifactReference
) -> str:
    """The current truthful state from the 0019 row and the 0018 run/step facts."""
    if reference.artifact_id is not None:
        facts = _artifact_row(
            connection,
            workspace_id=reference.workspace_id,
            artifact_id=reference.artifact_id,
        )
        if facts is None:
            raise ArtifactReferenceRefused("missing_object")
        if facts != (
            reference.run_id,
            reference.run_step_id,
            reference.media_type,
            reference.content_digest,
            reference.content_length_bytes,
        ):
            raise ArtifactReferenceRefused("missing_object")
        return _READY
    unmapped = connection.execute(
        f"SELECT 1 FROM {_ARTIFACTS} a WHERE a.workspace_id = ? AND a.run_id = ? "
        "AND a.run_step_id = ? AND NOT EXISTS ("
        f"SELECT 1 FROM {_REFERENCES} r WHERE r.workspace_id = a.workspace_id "
        "AND r.artifact_id = a.artifact_id)",
        (reference.workspace_id, reference.run_id, reference.run_step_id),
    ).fetchone()
    if unmapped is not None:
        # An output row from the named step that no revision accounts for: no truthful
        # state (generating may not be shown once a row exists, and ready needs the map).
        raise ArtifactReferenceRefused("interrupted_unknown")
    if reference.lifecycle in (_FAILED, _CANCELLED):
        return reference.lifecycle
    step = _step(connection, reference)
    attempt = _latest_attempt(step)
    if attempt is not None and attempt.status == ATTEMPT_STATUS_UNCERTAIN:
        # Uncertainty is not a truthful terminal state and never becomes one.
        raise ArtifactReferenceRefused("interrupted_unknown")
    run_status = _run_status(connection, reference)
    failed, cancelled = _terminal_facts(connection, reference)
    if failed and cancelled:
        raise ArtifactReferenceRefused("interrupted_unknown")
    if failed:
        return _FAILED
    if cancelled:
        return _CANCELLED
    if step.status in ("pending", "running", "waiting"):
        if run_status == RUN_STATUS_CANCELLED:
            return _CANCELLED
        if run_status in RUN_TERMINAL_STATUSES:
            raise ArtifactReferenceRefused("interrupted_unknown")
        return _GENERATING
    # Succeeded, skipped, uncertain and every unrecognised status has no truthful state.
    raise ArtifactReferenceRefused("interrupted_unknown")


def _canonical_media_type(value: object) -> str | None:
    """The validated canonical media type: lower-case type/subtype, no parameters."""
    if type(value) is not str or _CANONICAL_MEDIA_TYPE.fullmatch(value) is None:
        return None
    return value


def _content_length(value: object) -> int | None:
    """A non-negative integer byte count, booleans excluded."""
    if type(value) is not int or isinstance(value, bool) or value < 0:
        return None
    return value


def format_artifact_meta(
    media_type: str | None, content_length_bytes: int | None
) -> str:
    """The owner-frozen D2 artifact meta string.

    Exactly ``<media_type> · <content_length_bytes> B`` over the validated canonical media
    type and a non-negative integer byte count: plain base-10 digits, no grouping, rounding,
    KB/locale conversion, and zero renders as ``0 B``. Missing or invalid input returns the
    empty string, which is this module's existing unavailable path -- no meta is invented.
    The producer form is authoritative; the Platform display/fixture formatter mirrors it.
    """
    canonical = _canonical_media_type(media_type)
    length = _content_length(content_length_bytes)
    if canonical is None or length is None:
        return ""
    meta = f"{canonical}{META_SEPARATOR}{length} B"
    if len(meta.encode("utf-8")) > MAX_ARTIFACT_META_BYTES:  # pragma: no cover - bounded inputs
        return ""
    return meta


def read_artifact_reference(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    reference_id: str,
    viewer_id: str | None,
    revision: int | None = None,
) -> ArtifactReferenceView:
    """Read the current view of one reference for an authorised viewer.

    Every call re-proves the viewer's authority for the workspace; a reference is never
    resolved across Workspaces. A named older revision is `stale_revision` (the committed
    card is a snapshot and is not rewritten); a revision that was never declared is
    `unknown_reference`. The state is derived from Core facts, never from a caller claim.
    """
    workspace = _workspace_id(workspace_id)
    reference = _reference_id(reference_id)
    _fenced_workspace(connection, workspace)
    current = _read_current(connection, workspace_id=workspace, reference_id=reference)
    if current is None:
        raise ArtifactReferenceRefused("unknown_reference")
    if revision is not None:
        value = _revision(revision)
        if value > current.revision:
            raise ArtifactReferenceRefused("unknown_reference")
        if value < current.revision:
            raise ArtifactReferenceRefused("stale_revision")
    _viewer_authorised(workspace_id=workspace, viewer_id=viewer_id)
    state = _derive_state(connection, current)
    return ArtifactReferenceView(
        reference_id=current.reference_id,
        revision=current.revision,
        state=state,
        title=current.title,
        meta=format_artifact_meta(current.media_type, current.content_length_bytes)
        if state == _READY
        else "",
        words=current.words if state == _GENERATING else None,
    )


__all__ = [
    "ARTIFACT_REFERENCE_REFUSALS",
    "ARTIFACT_REFERENCE_STATES",
    "ARTIFACT_REFERENCE_TERMINAL_STATES",
    "MAX_ARTIFACT_META_BYTES",
    "MAX_ARTIFACT_REFERENCE_REVISION",
    "MAX_ARTIFACT_TITLE_BYTES",
    "MAX_ARTIFACT_WORD_COUNT",
    "META_SEPARATOR",
    "TITLE_DECLARED",
    "TITLE_DECLARED_NONE",
    "ArtifactReferenceRefused",
    "ArtifactReferenceView",
    "StoredArtifactReference",
    "cancel_artifact_reference",
    "complete_artifact_reference",
    "declare_artifact_reference",
    "fail_artifact_reference",
    "format_artifact_meta",
    "read_artifact_reference",
]
