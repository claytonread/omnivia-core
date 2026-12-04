"""One place that decides whether a staged attachment may still be sent (C7A).

`SubmitMessage`/`EnqueueMessage` admission (`service/chat_submit.py`) and the generation
executor (`service/chat_generation_executor.py`) must agree on what "this attachment is
still good" means, so both call :func:`revalidate_attachments`. It reads the staged row
(`omnivia_chat_staged_attachments`), the evidence tables behind it (the file's labels
among them) and the physical blob, and nothing else: no path, URL or byte ever leaves it,
and it writes nothing. :func:`label_grant_admits` is the one evidence-label check that
send admission, the executor, `AttachmentListQuery` and the reference reads share.

An accepted user Message keeps each attachment as a standard `attachment` part whose
payload carries the contract's opaque :class:`AttachmentReference` -- with the revision
always stated -- plus the two display facts migration 0070's own header says the service
owns and the database cannot see: `mediaType` and `sizeBytes`. Both are read here anyway,
from the evidence artifact and its blob row, to decide whether the file may be sent at
all; before they were carried they were read and dropped, and a renderer that received
the part had nothing to say about the file but an opaque id. `MessagePart.payload` is an
open, schema-versioned object by contract, so carrying them is a payload-registry fact
and not a schema widening.

There is deliberately NO name. Core stores none: the reference is identity only, and
0070 forbids a path, URL or renderer handle in every column. A consumer can say what a
file is and how big it is, never what it was called.

The executor projects that part to the provider contract's `file` part, carrying the
reference and nothing else.

:func:`resolve_reference` is the other decision here: whether one actor may read one
document reference now (R151.D13, F1), for the `ReferenceResolveQuery` read.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from omnivia_core.contracts.v1 import (
    EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES,
    EVIDENCE_CAPTURE_TEXT_MEDIA_TYPES,
)
from omnivia_core_runtime.storage.chat_attachments import (
    AttachmentEvidence,
    StagedAttachment,
    read_attachment_evidence,
    read_staged_attachment,
)
from omnivia_core_runtime.storage.retrieval import local_owner_label_grant
from omnivia_core_runtime.workspace.blob_publication import blob_is_intact

__all__ = [
    "ATTACHMENT_PART_TYPE",
    "REFERENCE_MEDIA_TYPES",
    "AttachmentRefusal",
    "AttachmentRefused",
    "PinnedAttachment",
    "ReferenceUnavailable",
    "attachment_part_payload",
    "attachment_reference_of_part",
    "attachment_unavailable",
    "label_grant_admits",
    "resolve_reference",
    "revalidate_attachments",
]

#: The Message part type an accepted attachment is kept as. Open and dot-namespaced by the
#: contract's own part-type vocabulary; the per-type payload registry is outside this repo.
ATTACHMENT_PART_TYPE: Final = "attachment"

#: Why a reference was refused. Deliberately coarse: one kind covers a missing, removed,
#: foreign-actor, foreign-conversation and foreign-workspace reference, so a refusal never
#: tells a caller anything about a file it did not stage. `permission_denied` is R151.D13's
#: revoked: a file the actor's evidence-label grant no longer admits (a tombstoned source
#: is `unavailable`, D13's deleted).
AttachmentRefusal = Literal[
    "duplicate", "not_staged", "unavailable", "permission_denied", "revision"
]


class AttachmentRefused(Exception):
    """An attachment that may not be sent, with the coarse reason and no value."""

    def __init__(self, reason: AttachmentRefusal) -> None:
        super().__init__(reason)
        self.reason: AttachmentRefusal = reason


#: The display facts an `attachment` part payload may carry beside the reference.
#: Optional, because a part committed before they were carried has neither; closed,
#: because a payload with anything else in it is not one this build wrote.
_DISPLAY_FACT_KEYS: Final = frozenset({"mediaType", "sizeBytes"})


@dataclass(frozen=True, slots=True)
class PinnedAttachment:
    """One reference proved sendable, with what the evidence says about the file.

    Deliberately NOT a `Mapping`. The wire `AttachmentReference` is closed
    (`additionalProperties: false`) and a draft's stored entry is validated as
    "exactly a tagged attachment reference", so a dict carrying the two display
    facts would leak them into the draft entry, the queued row and the provider
    `file` part the first time one was spread. :attr:`reference` is the only way
    to the wire shape, and it carries exactly the two contract fields.
    """

    reference_id: str
    source_revision: str
    media_type: str
    size_bytes: int

    @property
    def reference(self) -> Mapping[str, str]:
        """Exactly the contract's `AttachmentReference`, and nothing else."""
        return {"referenceId": self.reference_id, "sourceRevision": self.source_revision}


def attachment_part_payload(pinned: PinnedAttachment) -> Mapping[str, Any]:
    """The stored payload of one `attachment` Message part.

    The opaque reference, plus the media type and byte size the admission check
    already read from the evidence artifact and its blob row. No name: see this
    module's header -- Core stores none.
    """
    return {
        "attachmentReference": dict(pinned.reference),
        "mediaType": pinned.media_type,
        "sizeBytes": pinned.size_bytes,
    }


def attachment_reference_of_part(payload: Mapping[str, Any]) -> Mapping[str, str] | None:
    """The reference an `attachment` part's payload holds, or `None` if it is not exactly one.

    The display facts (`mediaType`, `sizeBytes`) are tolerated and ignored: they are
    optional, so a part committed before they were carried still decodes, and they are
    display only, so nothing downstream of this function may read them. Anything ELSE
    beside the reference is still malformed.
    """
    reference = payload.get("attachmentReference")
    if (
        "attachmentReference" not in payload
        or not (set(payload) - {"attachmentReference"}) <= _DISPLAY_FACT_KEYS
        or not isinstance(reference, Mapping)
        or set(reference) != {"referenceId", "sourceRevision"}
        or not isinstance(reference["referenceId"], str)
        or not isinstance(reference["sourceRevision"], str)
    ):
        return None
    return {
        "referenceId": reference["referenceId"],
        "sourceRevision": reference["sourceRevision"],
    }


def label_grant_admits(
    evidence: AttachmentEvidence, *, actor_id: str, workspace_id: str
) -> bool:
    """Whether `actor_id`'s evidence-label grant still admits this file (R151.D13).

    Deny by default: `local_owner_label_grant` gives every label to the configured local
    owner in its own workspace and none to anyone else, so an unlabelled file is admitted
    for any actor and a labelled one only for that owner.
    """
    return local_owner_label_grant(
        principal_id=actor_id, workspace_id=workspace_id, granted_workspace=workspace_id
    ).permits(evidence.permission_labels)


def attachment_unavailable(
    evidence: AttachmentEvidence, blobs_root: Path, *, rehash: bool
) -> bool:
    """Whether a file can no longer be offered: a tombstone, a failed ancestry or
    integrity record, or bytes that are not physically there."""
    return (
        evidence.tombstoned
        or not evidence.ancestry_verified
        or evidence.integrity_failed
        or not blob_is_intact(
            blobs_root,
            evidence.blob_content_digest,
            evidence.content_length_bytes,
            rehash=rehash,
        )
    )


def revalidate_attachments(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    references: Sequence[Mapping[str, Any]],
    blobs_root: Path | None,
    require_staged: bool,
    rehash: bool,
) -> tuple[PinnedAttachment, ...]:
    """Prove every reference is still sendable, or raise :class:`AttachmentRefused`.

    Returns the references in the order given, each with the revision it is pinned to
    and the media type and byte size the evidence states for it.
    All-or-nothing: the first refusal raises and nothing partial is returned. Writes
    nothing, so a refusal inside a fenced transaction leaves nothing to undo.

    `require_staged` is the admission rule: each reference must be an *active* staged
    attachment of this workspace, conversation and `actor_id`, and a stated
    `sourceRevision` must equal the one pinned at staging (an unstated one takes it). Off,
    the reference is a sent Message's own, which must state its revision, and only the
    evidence is re-proved: the composer's later removal of a staged file does not
    retroactively unsend an earlier turn.

    Either way the evidence must still exist at that exact revision and blob, `actor_id`'s
    evidence-label grant must still admit it (else `permission_denied`), and it must be
    neither tombstoned, unverified in its ancestry, integrity-failed nor physically
    absent. `rehash` also re-reads the bytes against their address.
    """
    seen: set[str] = set()
    pinned: list[PinnedAttachment] = []
    for reference in references:
        reference_id = reference["referenceId"]
        if reference_id in seen:
            raise AttachmentRefused("duplicate")
        seen.add(reference_id)
        stated = reference.get("sourceRevision")
        row_digest: str | None = None
        if require_staged:
            row = read_staged_attachment(
                connection,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                actor_id=actor_id,
                attachment_reference_id=reference_id,
            )
            if row is None or row.state != "active":
                raise AttachmentRefused("not_staged")
            revision, row_digest = row.source_revision, row.blob_content_digest
        elif isinstance(stated, str):
            revision = stated
        else:
            raise AttachmentRefused("revision")
        evidence = read_attachment_evidence(
            connection, workspace_id=workspace_id, evidence_id=reference_id
        )
        if evidence is None or blobs_root is None:
            raise AttachmentRefused("unavailable")
        if not label_grant_admits(evidence, actor_id=actor_id, workspace_id=workspace_id):
            raise AttachmentRefused("permission_denied")
        if attachment_unavailable(evidence, blobs_root, rehash=rehash):
            raise AttachmentRefused("unavailable")
        if (
            (stated is not None and stated != revision)
            or evidence.content_checksum != revision
            or (row_digest is not None and evidence.blob_content_digest != row_digest)
        ):
            raise AttachmentRefused("revision")
        pinned.append(
            PinnedAttachment(
                reference_id=reference_id,
                source_revision=revision,
                media_type=evidence.media_type,
                size_bytes=evidence.content_length_bytes,
            )
        )
    return tuple(pinned)


#: The media types a staged reference may be read as: text and Markdown (R151.D13, whose
#: bytes are the text) and audio (R151 row 23, proved against its bytes at staging). PDF
#: and video wait on their own review.
REFERENCE_MEDIA_TYPES: Final = (
    EVIDENCE_CAPTURE_TEXT_MEDIA_TYPES | EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES
)

#: Why a document reference cannot be read, as the contract's own `ReferenceFailureReason`:
#: D13's deleted (`not_found`: never staged here, released, its source tombstoned or its
#: bytes gone), expired (`retention_expired`), revoked (`permission_denied`: the actor's
#: evidence-label grant no longer admits it), another revision
#: (`source_revision_unavailable`) and unsupported (`target_incompatible`). Offline is
#: the caller's own state: Core is not answering.
ReferenceUnavailableReason = Literal[
    "not_found",
    "retention_expired",
    "permission_denied",
    "source_revision_unavailable",
    "target_incompatible",
]


class ReferenceUnavailable(Exception):
    """A document reference this caller may not read now, with the reason and no value."""

    def __init__(self, reason: ReferenceUnavailableReason) -> None:
        super().__init__(reason)
        self.reason: ReferenceUnavailableReason = reason


def resolve_reference(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    reference_id: str,
    source_revision: str,
    blobs_root: Path,
    rehash: bool = True,
) -> tuple[StagedAttachment, AttachmentEvidence]:
    """Revalidate one document reference for `actor_id`, or raise :class:`ReferenceUnavailable`.

    R151.D13's read authority, checked at every resolve and read and never inherited from
    the conversation: the reference must be one `actor_id` staged in this workspace and
    conversation (any other -- missing, another actor's, another conversation's -- is
    `not_found`, so the answer says nothing about a file the caller may not see), its
    stage must not be released, the actor's evidence-label grant must admit it (else
    `permission_denied`, D13's revoked), its source must not be tombstoned (else
    `not_found`, D13's deleted), `source_revision` must be the revision pinned at staging,
    verified bytes must still be there, and its type must be one of
    :data:`REFERENCE_MEDIA_TYPES`.

    `rehash` re-reads the bytes against their address, so an object altered in place is
    `not_found` rather than `valid` with its name; only a caller that verifies the whole
    object itself as it reads it (`ReferenceReadQuery`) turns it off.

    This is not :func:`revalidate_attachments` with ``require_staged=False``: that path
    re-proves only the evidence, for a reference a sent Message already carries, and
    checks no principal and no conversation.
    """
    row = read_staged_attachment(
        connection,
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        actor_id=actor_id,
        attachment_reference_id=reference_id,
    )
    if row is None or row.lifecycle == "removed":
        raise ReferenceUnavailable("not_found")
    if row.lifecycle == "expired":
        raise ReferenceUnavailable("retention_expired")
    evidence = read_attachment_evidence(
        connection, workspace_id=workspace_id, evidence_id=reference_id
    )
    if evidence is None:
        raise ReferenceUnavailable("not_found")
    if not label_grant_admits(evidence, actor_id=actor_id, workspace_id=workspace_id):
        raise ReferenceUnavailable("permission_denied")
    if evidence.tombstoned:
        raise ReferenceUnavailable("not_found")
    if (
        source_revision != row.source_revision
        or evidence.content_checksum != row.source_revision
        or evidence.blob_content_digest != row.blob_content_digest
    ):
        raise ReferenceUnavailable("source_revision_unavailable")
    if attachment_unavailable(evidence, blobs_root, rehash=rehash):
        raise ReferenceUnavailable("not_found")
    if evidence.media_type not in REFERENCE_MEDIA_TYPES:
        raise ReferenceUnavailable("target_incompatible")
    return row, evidence
