"""Chat staged attachments (C7A, migration 0070): persistence and the evidence read.

Row-oriented like `storage.chat`: each function reads or writes one table's rows and adds
nothing 0070's guards do not already enforce. The writers take the connection of a
fenced transaction the caller already holds (the Chat command seam's), so every write
lands in, and rolls back with, that transaction; 0070's persisted triggers refuse an
unguarded write regardless of who issues it.

`read_attachment_evidence` is the one read this module makes outside the Chat tables. A
staged attachment's reference is an evidence identity (`omnivia_evidence_artifacts`), and
what the service needs to know about it -- its immutable revision, media type, blob
identity and length, whether its staged-source ancestry verified, whether the latest
tombstone observation is a tombstone, whether the latest blob integrity event failed, its
effective permission labels -- is spread over six 0008 tables. It is read here so the service holds no SQL of its own.
It reads only; physical blob presence is the service's, through the blob primitive.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.repository import _fold_labels

__all__ = [
    "AttachmentEvidence",
    "StagedAttachment",
    "attachment_draft_entry",
    "context_queue_entry",
    "count_active_staged_attachments",
    "draft_attachment_references",
    "insert_staged_attachment",
    "queued_submission_references",
    "read_attachment_evidence",
    "read_staged_attachment",
    "read_staged_attachment_page",
    "transition_staged_attachment",
]

#: `omnivia_blob_integrity_events.outcome` values that say the bytes at an address are
#: not the bytes it names. The other outcomes (`verified`, `orphan_candidate`,
#: `staging_protected`, `collection_deferred`) say nothing against the object.
_INTEGRITY_FAILURES: Final = ("missing", "digest_mismatch")

#: `omnivia_chat_drafts.references_json` is one combined array for both reference kinds,
#: and an `AttachmentReference` and a `ContextReference` are the same two-field shape on
#: the wire. Every entry this build stores therefore carries its kind, so a reader splits
#: the array by what the entry says rather than by a guess. An entry without a kind, or
#: with a kind this build does not read, is not decoded: it fails closed.
_ATTACHMENT_KIND: Final = "attachment"
#: Only a queued submission's array holds this kind (a draft still holds none): the
#: pinned `{referenceId, sourceRevision}` an `EnqueueMessage` resolved, never a label.
_CONTEXT_KIND: Final = "context"
_REFERENCE_KEYS: Final = frozenset({"kind", "referenceId", "sourceRevision"})

_COLUMNS = (
    "workspace_id, conversation_id, actor_id, attachment_reference_id, draft_id, "
    "source_revision, blob_content_digest, state, version, staged_at_us, "
    "updated_at_us, removed_at_us, bound_at_us, expired_at_us, display_name"
)

#: R151.D7 (0082): an `active` stage that is unbound and that no draft or waiting queue
#: row holds expires after this long without a change to it or to any queue row that
#: named it. A backstop only: Platform
#: reconciling against `AttachmentListQuery` at open and after a refusal is the primary
#: path, and expiry covers crashes and lost answers. Core also sweeps lazily inside
#: StageAttachment admission, so an abandoned stage cannot hold the 64-file cap for
#: long after reconciliation. Accounting only -- no evidence byte is deleted. Pinned to
#: the contract's `StagingExpirySeconds` (common.schema.json); a different number is a
#: qualification item, not a product question.
STAGING_EXPIRY_SECONDS: Final = 7 * 24 * 60 * 60
STAGING_EXPIRY_US: Final = STAGING_EXPIRY_SECONDS * 1_000_000


@dataclass(frozen=True, slots=True)
class StagedAttachment:
    """One `omnivia_chat_staged_attachments` row, decoded one-for-one."""

    workspace_id: str
    conversation_id: str
    actor_id: str
    attachment_reference_id: str
    draft_id: str | None
    source_revision: str
    blob_content_digest: str
    state: str
    version: int
    staged_at_us: int
    updated_at_us: int
    removed_at_us: int | None
    #: 0082: set once, in the commit of the first message that pins this file.
    bound_at_us: int | None = None
    #: 0082: set when the expiry policy released this stage (unbound, unheld).
    expired_at_us: int | None = None
    #: 0088: the bounded safe name the stage was given (R151.D13), set once; `None` when
    #: none was, or for a row staged before 0088.
    display_name: str | None = None

    @property
    def lifecycle(self) -> str:
        """`active` (staged, unbound: counts), `bound`, `removed` or `expired`."""
        if self.state == "active":
            return "active" if self.bound_at_us is None else "bound"
        return "removed" if self.expired_at_us is None else "expired"


@dataclass(frozen=True, slots=True)
class AttachmentEvidence:
    """What the 0008 tables say about one evidence artifact, for staging decisions."""

    content_checksum: str
    media_type: str
    blob_content_digest: str
    content_length_bytes: int
    #: No staged source names the artifact, or the one that does verified and addresses
    #: exactly these bytes at exactly this length.
    ancestry_verified: bool
    tombstoned: bool
    integrity_failed: bool
    #: The artifact's effective evidence labels (0008's label stream, folded in sequence
    #: order), the policy input an evidence-label grant is checked against.
    permission_labels: tuple[str, ...] = ()


def read_staged_attachment(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    attachment_reference_id: str,
) -> StagedAttachment | None:
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM omnivia_chat_staged_attachments "
        "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
        "AND attachment_reference_id = ?",
        (workspace_id, conversation_id, actor_id, attachment_reference_id),
    ).fetchone()
    return None if row is None else StagedAttachment(*row)


#: `AttachmentListQuery`'s lifecycle filter, as the column facts that state it.
_LIFECYCLE_FILTERS: Final = {
    "active": "s.state = 'active' AND s.bound_at_us IS NULL",
    "bound": "s.state = 'active' AND s.bound_at_us IS NOT NULL",
    "removed": "s.state = 'removed' AND s.expired_at_us IS NULL",
    "expired": "s.state = 'removed' AND s.expired_at_us IS NOT NULL",
}


def read_staged_attachment_page(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    lifecycle: str | None,
    after: str | None,
    limit: int,
) -> tuple[StagedAttachment, ...]:
    """One keyset page of this actor's stages in the conversation, by reference id
    (R151.D7's `AttachmentListQuery`), optionally narrowed to one lifecycle."""
    narrow = "" if lifecycle is None else f"AND {_LIFECYCLE_FILTERS[lifecycle]} "
    rows = connection.execute(
        f"SELECT {_COLUMNS} FROM omnivia_chat_staged_attachments s "
        "WHERE s.workspace_id = ? AND s.conversation_id = ? AND s.actor_id = ? "
        "AND (? IS NULL OR s.attachment_reference_id > ?) " + narrow
        + "ORDER BY s.attachment_reference_id LIMIT ?",
        (workspace_id, conversation_id, actor_id, after, after, limit),
    ).fetchall()
    return tuple(StagedAttachment(*row) for row in rows)


def count_active_staged_attachments(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
) -> int:
    (count,) = connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_staged_attachments "
        "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
        "AND state = 'active' AND bound_at_us IS NULL",
        (workspace_id, conversation_id, actor_id),
    ).fetchone()
    return int(count)


def bind_staged_attachments(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    reference_ids: Sequence[str],
    now_us: int,
) -> int:
    """Bind the actor's active stages a committed message just pinned (R151.D7, 0082).

    Called in the message's own transaction. A bound stage stops counting toward the
    64-file cap, never leaves `active` and is never released or expired, so a Retry or
    Regenerate of that message still finds its file. Already-bound stages are left as
    they are; returns how many this call bound.
    """
    bound = 0
    for reference_id in dict.fromkeys(reference_ids):
        cursor = connection.execute(
            "UPDATE omnivia_chat_staged_attachments SET bound_at_us = MAX(?, updated_at_us), "
            "version = version + 1, updated_at_us = MAX(?, updated_at_us) "
            "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
            "AND attachment_reference_id = ? AND state = 'active' AND bound_at_us IS NULL",
            (now_us, now_us, workspace_id, conversation_id, actor_id, reference_id),
        )
        bound += cursor.rowcount
    return bound


#: A draft of the stage's actor in its conversation, or one of the actor's `queued`
#: rows there (waiting or dispatched), whose stored references name the stage.
#: One reference entry, read only when it is a JSON object: 0029 holds a references
#: array to canonical JSON and nothing more, so a scalar entry from older or foreign data
#: must not make `json_extract` raise inside a sweep, a Remove or a list (R151.D7 refute).
_ENTRY = "CASE WHEN r.type = 'object' THEN r.value END"
_ATTACHMENT_ENTRY = f"json_extract({_ENTRY}, '$.kind') = 'attachment' "

_HELD_BY_DRAFT = (
    "SELECT 1 FROM omnivia_chat_drafts d, json_each(d.references_json) r "
    "WHERE d.workspace_id = s.workspace_id AND d.conversation_id = s.conversation_id "
    f"AND d.actor_id = s.actor_id AND {_ATTACHMENT_ENTRY}"
    f"AND json_extract({_ENTRY}, '$.referenceId') = s.attachment_reference_id"
)
#: A waiting queue row: `queued` and not yet dispatched. A row stays `queued` from the
#: commit that opens its job until the claim, but that commit also bound its files, so
#: the row no longer holds them -- the message does (0081 defines "waiting" the same way).
_NOT_DISPATCHED = (
    "NOT EXISTS (SELECT 1 FROM omnivia_chat_generation_jobs g "
    "WHERE g.workspace_id = q.workspace_id AND g.conversation_id = q.conversation_id "
    "AND g.branch_id = q.branch_id AND g.idempotency_key = q.idempotency_key)"
)
_HELD_BY_QUEUE = (
    "SELECT 1 FROM omnivia_chat_queued_submissions q, json_each(q.references_json) r "
    "WHERE q.workspace_id = s.workspace_id AND q.conversation_id = s.conversation_id "
    "AND q.actor_id = s.actor_id AND q.state = 'queued' "
    f"AND {_ATTACHMENT_ENTRY}"
    f"AND json_extract({_ENTRY}, '$.referenceId') = s.attachment_reference_id "
    f"AND {_NOT_DISPATCHED}"
)
#: A queue row that named the file and changed within the expiry window -- cancelled,
#: say, so the file went back to the caller's tray -- still counts as a hold: the window
#: runs from when the last hold ended, not from the stage row's own last change.
_RECENTLY_QUEUED = (
    "SELECT 1 FROM omnivia_chat_queued_submissions q, json_each(q.references_json) r "
    "WHERE q.workspace_id = s.workspace_id AND q.conversation_id = s.conversation_id "
    f"AND q.actor_id = s.actor_id AND q.updated_at_us > ? AND {_ATTACHMENT_ENTRY}"
    f"AND json_extract({_ENTRY}, '$.referenceId') = s.attachment_reference_id"
)


_HOLDERS_LISTED: Final = 64


def stage_holders(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    reference_id: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The draft ids and waiting queue row ids of this actor that hold the file, sorted,
    at most `_HOLDERS_LISTED` of each (`StagedAttachmentSummary`'s bound)."""
    drafts = connection.execute(
        "SELECT DISTINCT d.draft_id FROM omnivia_chat_drafts d, json_each(d.references_json) r "
        "WHERE d.workspace_id = ? AND d.conversation_id = ? AND d.actor_id = ? "
        f"AND {_ATTACHMENT_ENTRY}"
        f"AND json_extract({_ENTRY}, '$.referenceId') = ? ORDER BY d.draft_id LIMIT ?",
        (workspace_id, conversation_id, actor_id, reference_id, _HOLDERS_LISTED),
    ).fetchall()
    queued = connection.execute(
        "SELECT DISTINCT q.queued_submission_id FROM omnivia_chat_queued_submissions q, "
        "json_each(q.references_json) r "
        "WHERE q.workspace_id = ? AND q.conversation_id = ? AND q.actor_id = ? "
        f"AND q.state = 'queued' AND {_ATTACHMENT_ENTRY}"
        f"AND json_extract({_ENTRY}, '$.referenceId') = ? AND {_NOT_DISPATCHED} "
        "ORDER BY q.queued_submission_id LIMIT ?",
        (workspace_id, conversation_id, actor_id, reference_id, _HOLDERS_LISTED),
    ).fetchall()
    return tuple(str(row[0]) for row in drafts), tuple(str(row[0]) for row in queued)


def expire_abandoned_stages(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    now_us: int,
    conversation_id: str | None = None,
    actor_id: str | None = None,
) -> int:
    """Release every abandoned stage: active, unbound, held by no draft or waiting row,
    and -- with every queue row that named it -- unchanged for `STAGING_EXPIRY_SECONDS`
    (R151.D7). Scoped to one conversation
    and actor when both are given (StageAttachment's lazy sweep), else workspace-wide
    (startup). A bound stage -- one a message pinned, including any a running job's
    trigger pins -- is never eligible, and nothing reads view state, so a branch or
    conversation switch can never expire a file. Accounting only: the evidence bytes
    stay. The caller holds the fenced transaction.
    """
    scope = ""
    cutoff = now_us - STAGING_EXPIRY_US
    parameters: list[Any] = [now_us, now_us, now_us, workspace_id, cutoff]
    if conversation_id is not None and actor_id is not None:
        scope = "AND s.conversation_id = ? AND s.actor_id = ? "
        parameters += [conversation_id, actor_id]
    parameters.append(cutoff)
    cursor = connection.execute(
        "UPDATE omnivia_chat_staged_attachments AS s SET state = 'removed', "
        "version = version + 1, updated_at_us = MAX(?, updated_at_us), "
        "removed_at_us = MAX(?, updated_at_us), expired_at_us = MAX(?, updated_at_us) "
        "WHERE s.workspace_id = ? AND s.state = 'active' AND s.bound_at_us IS NULL "
        "AND s.updated_at_us <= ? " + scope
        + f"AND NOT EXISTS ({_HELD_BY_DRAFT}) AND NOT EXISTS ({_HELD_BY_QUEUE}) "
        + f"AND NOT EXISTS ({_RECENTLY_QUEUED})",
        parameters,
    )
    return cursor.rowcount


def insert_staged_attachment(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    attachment_reference_id: str,
    draft_id: str | None,
    source_revision: str,
    blob_content_digest: str,
    staged_at_us: int,
    display_name: str | None = None,
) -> None:
    """First staging of one reference by one actor in one conversation: active, version 1."""
    connection.execute(
        "INSERT INTO omnivia_chat_staged_attachments "
        f"({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', 1, ?, ?, NULL, NULL, NULL, ?)",
        (
            workspace_id,
            conversation_id,
            actor_id,
            attachment_reference_id,
            draft_id,
            source_revision,
            blob_content_digest,
            staged_at_us,
            staged_at_us,
            display_name,
        ),
    )


def transition_staged_attachment(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    attachment_reference_id: str,
    expected_version: int,
    state: str,
    draft_id: str | None,
    updated_at_us: int,
) -> bool:
    """Move a row between `active` and `removed`, only from the version expected.

    `False` means the compare-and-set matched nothing and the row is untouched. 0070's
    own triggers separately refuse an illegal transition or a broken invariant.
    """
    cursor = connection.execute(
        "UPDATE omnivia_chat_staged_attachments SET state = ?, draft_id = ?, "
        "version = ?, updated_at_us = ?, removed_at_us = ?, "
        # 0082: a re-stage clears an expiry; an active row carries none.
        "expired_at_us = CASE WHEN ? = 'active' THEN NULL ELSE expired_at_us END "
        "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
        "AND attachment_reference_id = ? AND version = ?",
        (
            state,
            draft_id,
            expected_version + 1,
            updated_at_us,
            updated_at_us if state == "removed" else None,
            state,
            workspace_id,
            conversation_id,
            actor_id,
            attachment_reference_id,
            expected_version,
        ),
    )
    return cursor.rowcount == 1


def read_attachment_evidence(
    connection: sqlite3.Connection, *, workspace_id: str, evidence_id: str
) -> AttachmentEvidence | None:
    """The artifact `evidence_id` names in this workspace, or `None` if it holds none."""
    row = connection.execute(
        "SELECT a.content_checksum, a.media_type, a.blob_content_digest, "
        "b.content_length_bytes, a.staged_source_ref "
        "FROM omnivia_evidence_artifacts a "
        "JOIN omnivia_blob_objects b ON b.workspace_id = a.workspace_id "
        "AND b.content_digest = a.blob_content_digest "
        "WHERE a.workspace_id = ? AND a.evidence_id = ?",
        (workspace_id, evidence_id),
    ).fetchone()
    if row is None:
        return None
    checksum, media_type, digest, length, staged_source_ref = row
    ancestry_verified = staged_source_ref is None or (
        connection.execute(
            "SELECT 1 FROM omnivia_staged_sources "
            "WHERE staged_source_ref = ? AND workspace_id = ? "
            "AND staging_outcome = 'verified' AND blob_workspace_id = ? "
            "AND blob_content_digest = ? AND content_length_bytes = ?",
            (staged_source_ref, workspace_id, workspace_id, digest, length),
        ).fetchone()
        is not None
    )
    observation = connection.execute(
        "SELECT tombstoned_observation FROM omnivia_evidence_provenance_events "
        "WHERE workspace_id = ? AND evidence_id = ? "
        "AND tombstoned_observation IS NOT NULL "
        "ORDER BY provenance_sequence DESC LIMIT 1",
        (workspace_id, evidence_id),
    ).fetchone()
    integrity = connection.execute(
        "SELECT outcome FROM omnivia_blob_integrity_events "
        "WHERE workspace_id = ? AND content_digest = ? "
        "ORDER BY integrity_sequence DESC LIMIT 1",
        (workspace_id, digest),
    ).fetchone()
    labels = _fold_labels(
        connection.execute(
            "SELECT evidence_id, label_sequence, label_action, permission_label "
            "FROM omnivia_evidence_permission_labels "
            "WHERE workspace_id = ? AND evidence_id = ? ORDER BY label_sequence",
            (workspace_id, evidence_id),
        ).fetchall()
    )
    return AttachmentEvidence(
        content_checksum=checksum,
        media_type=media_type,
        blob_content_digest=digest,
        content_length_bytes=int(length),
        ancestry_verified=ancestry_verified,
        tombstoned=observation is not None and bool(observation[0]),
        integrity_failed=integrity is not None and integrity[0] in _INTEGRITY_FAILURES,
        permission_labels=labels.get(evidence_id, ()),
    )


def attachment_draft_entry(reference: Mapping[str, Any]) -> Mapping[str, Any]:
    """One wire `AttachmentReference`, as the tagged entry a draft stores."""
    return {"kind": _ATTACHMENT_KIND, **reference}


def draft_attachment_references(
    references: Sequence[Any],
) -> tuple[Mapping[str, Any], ...]:
    """The wire `AttachmentReference`s a draft's stored array holds, in stored order.

    Raises :class:`~omnivia_core_runtime.storage.connection.StorageError` for any entry
    that is not exactly a tagged attachment reference, so a context reference (or
    anything else) can never be read back as an attachment.
    """
    decoded: list[Mapping[str, Any]] = []
    for entry in references:
        if (
            not isinstance(entry, Mapping)
            or entry.get("kind") != _ATTACHMENT_KIND
            or not set(entry) <= _REFERENCE_KEYS
            or not isinstance(entry.get("referenceId"), str)
            or not isinstance(entry.get("sourceRevision", ""), str)
        ):
            raise StorageError("a stored chat draft reference is not an attachment reference")
        decoded.append({key: value for key, value in entry.items() if key != "kind"})
    return tuple(decoded)


def context_queue_entry(reference: Mapping[str, Any]) -> Mapping[str, Any]:
    """One pinned wire `ContextReference`, as the tagged entry a queued row stores."""
    return {"kind": _CONTEXT_KIND, **reference}


def queued_submission_references(
    references: Sequence[Any],
) -> tuple[tuple[Mapping[str, Any], ...], tuple[Mapping[str, Any], ...]]:
    """A queued row's stored array, split into (attachment, context) references in order.

    Raises :class:`~omnivia_core_runtime.storage.connection.StorageError` for any entry
    that is neither a tagged attachment reference nor exactly a tagged, pinned context
    reference: an unknown kind or a malformed entry fails closed. So does a row whose
    context references break Enqueue's own write rule -- a repeated `referenceId`, or more
    than :data:`~omnivia_core_runtime.service.chat_part_registry.CONTEXT_REFERENCE_MAX`.
    """
    # Imported here, not at module top: chat_part_registry -> chat_attachment_authority ->
    # this module is a cycle.
    from omnivia_core_runtime.service.chat_part_registry import CONTEXT_REFERENCE_MAX

    attachments: list[Mapping[str, Any]] = []
    contexts: list[Mapping[str, Any]] = []
    for entry in references:
        if isinstance(entry, Mapping) and entry.get("kind") == _CONTEXT_KIND:
            if set(entry) != _REFERENCE_KEYS or not all(
                isinstance(entry[key], str) for key in ("referenceId", "sourceRevision")
            ):
                raise StorageError("a stored queued context reference is malformed")
            contexts.append({key: value for key, value in entry.items() if key != "kind"})
        else:
            attachments.extend(draft_attachment_references((entry,)))
    if len(contexts) > CONTEXT_REFERENCE_MAX or len(
        {item["referenceId"] for item in contexts}
    ) != len(contexts):
        raise StorageError("a stored queued row's context references are not distinct and bounded")
    return tuple(attachments), tuple(contexts)
