"""The production `chat.query` resolver: the closed Chat Contract v1 reads.

`chat.query` serves exactly `BranchListQuery`, `DescendantsQuery`,
`ConversationListQuery`, `AttachmentListQuery` (R151.D7),
`BackgroundRunListQuery` (R151 B2), `MessagePageQuery`
(R151.L8), `ReferenceResolveQuery` and `ReferenceReadQuery` (R151.D13), and
`VoiceSessionQuery` (R151.D14, V1-3c), the reads the hosted UI needs and `chat.snapshot` does not carry. It is not a generic query surface: the Application envelope names the query in
a closed enumeration and carries its Chat Contract document opaquely, so everything
that decides a request lives here and is checked in this order, before any storage
read: the document against the *exact* Chat Contract definition the name selects
(`omnivia_core.chat_contract.v1.codec.validate_chat_query`), then the trusted facts
the envelope already decided -- workspace, authenticated principal and request id --
which a document may restate but never contradict. The definitions are closed objects,
so a document carrying another query's fields fails the first check closed. A branch
list and an attachment list require the same fields, so a document with only those is
a valid document of either, and the name -- never the document -- selects the read.

**Authority and visibility.** Core is the only reader. There is no per-conversation
ACL in the model, so the visibility rule is the one `chat.snapshot` enforces --
workspace scoping plus the authenticated actor -- narrowed by the durable lifecycle
facts: a tombstoned conversation, branch or message, and an `internal` message or
part, are not accessible. A conversation that is absent, tombstoned or in another
workspace, a `fromMessageId` that is absent, in another conversation, or whose
ancestry to the root includes an inaccessible message, all refuse identically
(`not_found`, one constant sentence), so the refusal is never an oracle and a partial
path is never assembled.

**Cursors.** Server-issued, signed (`service.pagination`), versioned, and bound to a
digest of the query name, trusted workspace and actor, and every filter and sort fact
the page was read under. The payload carries a keyset position, never an offset. A
token that is malformed, tampered, from another process, of another version, or
replayed under a different query, filter or search refuses as `invalid_request`.

**Bounded.** `pageSize` is the Chat Contract's own 1..200; one extra row is read to
state `hasMore`. Every read is parameterised and runs in one read transaction.
"""

from __future__ import annotations

import base64
import sqlite3
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any, Final

from omnivia_core.chat_contract.v1 import ChatContractDecodeError
from omnivia_core.chat_contract.v1.codec import (
    validate_chat_query,
    validate_chat_query_result,
)
from omnivia_core.contracts.v1 import (
    ERROR_CODE_DEPENDENCY_UNAVAILABLE,
    ERROR_CODE_INTERNAL_NON_RECOVERABLE,
    ERROR_CODE_INVALID_REQUEST,
    ERROR_CODE_NOT_FOUND,
    ERROR_CODE_SIZE_LIMIT_EXCEEDED,
    RUN_TERMINAL_STATUSES,
)
from omnivia_core.contracts.v1.canonical_json import canonical_bytes
from omnivia_core.contracts.v1.generated import ChatQueryInput, ChatQueryResult
from omnivia_core_runtime.service.chat_attachment_authority import (
    ReferenceUnavailable,
    attachment_unavailable,
    label_grant_admits,
    resolve_reference,
)
from omnivia_core_runtime.service.chat_snapshot import (
    REPLY_BUDGET_BYTES,
    message_document,
    timestamp,
)
from omnivia_core_runtime.service.chat_voice_session import live_voice_session
from omnivia_core_runtime.service.operations import OperationContext, OperationError
from omnivia_core_runtime.service.pagination import (
    PROCESS_CONTINUATION_TOKENS,
    ContinuationTokenCodec,
    token_digest,
)
from omnivia_core_runtime.storage.chat import (
    BranchListEntry,
    ConversationListEntry,
    read_accessible_descendants,
    read_branch,
    read_branch_page,
    read_conversation,
    read_conversation_page,
    read_message,
    read_message_ancestry_accessible,
    read_message_parts,
)
from omnivia_core_runtime.storage.chat_attachments import (
    StagedAttachment,
    read_attachment_evidence,
    read_staged_attachment_page,
    stage_holders,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.projections.runtime_run_summary import (
    BackgroundRunSummaryEntry,
    RuntimeRunSummary,
    read_background_run_summary_page,
)
from omnivia_core_runtime.workspace.blob_publication import read_verified_blob_range

__all__ = ["resolve_chat_query"]

BRANCH_LIST_QUERY: Final = "BranchListQuery"
DESCENDANTS_QUERY: Final = "DescendantsQuery"
CONVERSATION_LIST_QUERY: Final = "ConversationListQuery"
ATTACHMENT_LIST_QUERY: Final = "AttachmentListQuery"
BACKGROUND_RUN_LIST_QUERY: Final = "BackgroundRunListQuery"
MESSAGE_PAGE_QUERY: Final = "MessagePageQuery"
REFERENCE_RESOLVE_QUERY: Final = "ReferenceResolveQuery"
REFERENCE_READ_QUERY: Final = "ReferenceReadQuery"
VOICE_SESSION_QUERY: Final = "VoiceSessionQuery"

_TOKEN_VERSION: Final = 1
_TOKEN_KEYS: Final = frozenset({"a", "c", "v"})
#: `queries.schema.json#/$defs/ConversationSummary.title` is `maxLength: 512`; the
#: column admits 2048 bytes, so the summary shows a bounded prefix, never a refusal.
_TITLE_MAX_CHARS: Final = 512

_MESSAGE_NOT_FOUND: Final = "no accessible chat data is available for this request"
_MESSAGE_CURSOR: Final = (
    "the chat query cursor is not valid for this query"
)
_MESSAGE_INTERNAL: Final = (
    "the chat query could not be answered from consistent durable state"
)


def _invalid(field: str, rule: str) -> OperationError:
    return OperationError(
        ERROR_CODE_INVALID_REQUEST, f"the chat query field {field!r} {rule}"
    )


def _not_found() -> OperationError:
    return OperationError(ERROR_CODE_NOT_FOUND, _MESSAGE_NOT_FOUND)


def _internal() -> OperationError:
    return OperationError(ERROR_CODE_INTERNAL_NON_RECOVERABLE, _MESSAGE_INTERNAL)


def _optional(document: dict[str, Any], field: str, value: Any) -> None:
    if value is not None:
        document[field] = value


def _decode(
    name: str, query: Mapping[str, Any], context: OperationContext
) -> Mapping[str, Any]:
    """The query document, held to its exact definition and to the trusted envelope."""
    refusal: OperationError | None = None
    try:
        validate_chat_query(name, query)
    except ChatContractDecodeError as error:
        refusal = _invalid(error.path or "query", error.rule)
    if refusal is not None:
        raise refusal
    if query["workspaceId"] != context.workspace_id:
        raise _invalid("workspaceId", "is not the workspace this request was authorized for")
    if query["actorId"] != context.principal:
        raise _invalid("actorId", "is not the principal this request was authenticated as")
    if query["requestId"] != context.request.metadata.request_id:
        raise _invalid("requestId", "is not the identifier of this request")
    return query


def _binding(name: str, context: OperationContext, **facts: Any) -> str:
    """The digest a cursor is bound to: query, trusted identity, filter and sort."""
    return token_digest(
        {
            "query": name,
            "workspace": context.workspace_id,
            "actor": context.principal,
            **facts,
        }
    )


def _decode_cursor(
    tokens: ContinuationTokenCodec, cursor: str | None, binding: str, shape: tuple[type, ...]
) -> tuple[Any, ...] | None:
    """The keyset position a cursor names, or a refusal; `None` for a first page."""
    if cursor is None:
        return None
    payload: Mapping[str, Any] | None = None
    try:
        payload = tokens.decode(cursor)
    except ValueError:
        pass
    if (
        payload is None
        or set(payload) != _TOKEN_KEYS
        or payload["v"] != _TOKEN_VERSION
        or payload["c"] != binding
    ):
        raise OperationError(ERROR_CODE_INVALID_REQUEST, _MESSAGE_CURSOR)
    position = payload["a"]
    if (
        not isinstance(position, list)
        or len(position) != len(shape)
        or any(type(item) is not kind for item, kind in zip(position, shape, strict=True))
    ):
        raise OperationError(ERROR_CODE_INVALID_REQUEST, _MESSAGE_CURSOR)
    return tuple(position)


def _encode_cursor(
    tokens: ContinuationTokenCodec, binding: str, position: list[Any]
) -> str:
    return tokens.encode({"a": position, "c": binding, "v": _TOKEN_VERSION})


def _require_conversation(
    connection: sqlite3.Connection, context: OperationContext, conversation_id: str
) -> None:
    conversation = read_conversation(
        connection, workspace_id=context.workspace_id, conversation_id=conversation_id
    )
    if conversation is None or conversation.state == "tombstoned":
        raise _not_found()


def _branch_summary(entry: BranchListEntry) -> Mapping[str, Any]:
    branch = entry.branch
    document: dict[str, Any] = {
        "branchId": branch.branch_id,
        "originKind": branch.origin_kind,
        "state": branch.state,
        "currentHeadMessageId": branch.current_head_message_id,
        "headVersion": branch.head_version,
    }
    if entry.last_advanced_at_us is not None:
        document["lastAdvancedAt"] = timestamp(entry.last_advanced_at_us)
    return document


def _branch_list(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
) -> dict[str, Any]:
    conversation_id = query["conversationId"]
    include_archived = query.get("includeArchived", False)
    limit = query["pageSize"]
    binding = _binding(
        BRANCH_LIST_QUERY,
        context,
        conversation=conversation_id,
        includeArchived=include_archived,
        sort="created_at_us,branch_id",
    )
    after = _decode_cursor(tokens, query.get("cursor"), binding, (int, str))
    _require_conversation(connection, context, conversation_id)
    rows = read_branch_page(
        connection,
        workspace_id=context.workspace_id,
        conversation_id=conversation_id,
        include_archived=include_archived,
        after=after,
        limit=limit + 1,
    )
    page = rows[:limit]
    result: dict[str, Any] = {
        "branches": [_branch_summary(entry) for entry in page],
        "hasMore": len(rows) > limit,
    }
    if result["hasMore"]:
        last = page[-1].branch
        result["nextCursor"] = _encode_cursor(
            tokens, binding, [last.created_at_us, last.branch_id]
        )
    return result


def _descendants(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
) -> dict[str, Any]:
    conversation_id = query["conversationId"]
    from_message_id = query["fromMessageId"]
    limit = query["pageSize"]
    binding = _binding(
        DESCENDANTS_QUERY,
        context,
        conversation=conversation_id,
        fromMessage=from_message_id,
        sort="conversation_sequence",
    )
    after = _decode_cursor(tokens, query.get("cursor"), binding, (int,))
    _require_conversation(connection, context, conversation_id)
    # The ancestor and every message above it must be accessible before a single
    # descendant is read: a path is whole or it is nothing.
    if (
        read_message_ancestry_accessible(
            connection,
            workspace_id=context.workspace_id,
            conversation_id=conversation_id,
            message_id=from_message_id,
        )
        is not True
    ):
        raise _not_found()
    rows = read_accessible_descendants(
        connection,
        workspace_id=context.workspace_id,
        conversation_id=conversation_id,
        from_message_id=from_message_id,
        after_sequence=0 if after is None else after[0],
        limit=limit + 1,
    )
    page = rows[:limit]
    result: dict[str, Any] = {
        "messages": [message_document(message, parts) for message, parts in page],
        "hasMore": len(rows) > limit,
    }
    if result["hasMore"]:
        result["nextCursor"] = _encode_cursor(
            tokens, binding, [page[-1][0].conversation_sequence]
        )
    return result


def _conversation_summary(entry: ConversationListEntry) -> Mapping[str, Any]:
    conversation = entry.conversation
    document: dict[str, Any] = {
        "conversationId": conversation.conversation_id,
        "state": conversation.state,
        "graphRevision": conversation.graph_revision,
    }
    if conversation.title is not None:
        document["title"] = conversation.title[:_TITLE_MAX_CHARS]
    _optional(document, "activeBranchId", entry.active_branch_id)
    _optional(document, "matchedMessageId", entry.matched_message_id)
    _optional(document, "matchedBranchId", entry.matched_branch_id)
    return document


def _conversation_list(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
) -> dict[str, Any]:
    # Absent `state` is the active list; archived conversations are asked for by name.
    state = query.get("state", "active")
    limit = query["pageSize"]
    search = (query.get("searchText") or "").strip() or None
    binding = _binding(
        CONVERSATION_LIST_QUERY,
        context,
        state=state,
        search=search,
        sort="updated_at_us desc,conversation_id desc",
    )
    after = _decode_cursor(tokens, query.get("cursor"), binding, (int, str))
    # A tombstoned conversation is never accessible, so that list is empty by definition.
    rows = (
        ()
        if state == "tombstoned"
        else read_conversation_page(
            connection,
            workspace_id=context.workspace_id,
            actor_id=context.principal,
            state=state,
            search_text=search,
            after=after,
            limit=limit + 1,
        )
    )
    page = rows[:limit]
    result: dict[str, Any] = {
        "conversations": [_conversation_summary(entry) for entry in page],
        "hasMore": len(rows) > limit,
    }
    if result["hasMore"]:
        last = page[-1].conversation
        result["nextCursor"] = _encode_cursor(
            tokens, binding, [last.updated_at_us, last.conversation_id]
        )
    return result


def _attachment_summary(
    connection: sqlite3.Connection, row: StagedAttachment, blobs_root: Path
) -> Mapping[str, Any]:
    """One stage, with its holders and a current availability check (R151.D7)."""
    drafts, queued = stage_holders(
        connection,
        workspace_id=row.workspace_id,
        conversation_id=row.conversation_id,
        actor_id=row.actor_id,
        reference_id=row.attachment_reference_id,
    )
    document: dict[str, Any] = {
        "attachmentReference": {
            "referenceId": row.attachment_reference_id,
            "sourceRevision": row.source_revision,
        },
        "lifecycle": row.lifecycle,
        "draftIds": list(drafts),
        "queuedSubmissionIds": list(queued),
    }
    if row.lifecycle in ("removed", "expired"):
        document["availability"] = row.lifecycle
        return document
    evidence = read_attachment_evidence(
        connection, workspace_id=row.workspace_id, evidence_id=row.attachment_reference_id
    )
    if (
        evidence is None
        or evidence.content_checksum != row.source_revision
        or evidence.blob_content_digest != row.blob_content_digest
    ):
        document["availability"] = "not_found"
    elif not label_grant_admits(
        evidence, actor_id=row.actor_id, workspace_id=row.workspace_id
    ):
        # R151.D13's revoked: the grant send admission and the reference reads hold.
        document["availability"] = "revoked"
    elif attachment_unavailable(evidence, blobs_root, rehash=False):  # a tombstone too
        document["availability"] = "not_found"
    else:
        document["availability"] = "available"
        document["mediaType"] = evidence.media_type
        document["sizeBytes"] = evidence.content_length_bytes
    return document


def _attachment_list(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
    *,
    blobs_root: Path | None,
) -> dict[str, Any]:
    root = _blob_store(blobs_root)
    conversation_id = query["conversationId"]
    lifecycle = query.get("lifecycle")
    limit = query["pageSize"]
    binding = _binding(
        ATTACHMENT_LIST_QUERY,
        context,
        conversation=conversation_id,
        lifecycle=lifecycle,
        sort="attachment_reference_id",
    )
    after = _decode_cursor(tokens, query.get("cursor"), binding, (str,))
    _require_conversation(connection, context, conversation_id)
    rows = read_staged_attachment_page(
        connection,
        workspace_id=context.workspace_id,
        conversation_id=conversation_id,
        actor_id=context.principal,
        lifecycle=lifecycle,
        after=None if after is None else after[0],
        limit=limit + 1,
    )
    page = rows[:limit]
    result: dict[str, Any] = {
        "attachments": [_attachment_summary(connection, row, root) for row in page],
        "hasMore": len(rows) > limit,
    }
    if result["hasMore"]:
        result["nextCursor"] = _encode_cursor(
            tokens, binding, [page[-1].attachment_reference_id]
        )
    return result


def _background_run_summary(summary: RuntimeRunSummary) -> Mapping[str, Any]:
    document: dict[str, Any] = {
        "runId": summary.run_id,
        "definitionKind": summary.definition.definition_kind,
        "definitionId": summary.definition.definition_id,
        "status": summary.status,
        "terminal": summary.status in RUN_TERMINAL_STATUSES,
        "createdAt": summary.created_at,
        "updatedAt": summary.updated_at,
        "sequence": summary.last_sequence,
    }
    _optional(document, "finishedAt", summary.finished_at)
    return document


def _background_run_list(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
) -> dict[str, Any]:
    """The read-only Workspace inbox over canonical non-Chat Run summaries."""
    limit = query["pageSize"]
    binding = _binding(
        BACKGROUND_RUN_LIST_QUERY,
        context,
        foregroundOperation="chat.command",
        sort="updated_at_us desc,run_id desc",
    )
    after = _decode_cursor(tokens, query.get("cursor"), binding, (int, str))
    rows = read_background_run_summary_page(
        connection,
        workspace_id=context.workspace_id,
        after=after,
        limit=limit + 1,
    )
    page = rows[:limit]
    result: dict[str, Any] = {
        "runs": [_background_run_summary(entry.summary) for entry in page],
        "hasMore": len(rows) > limit,
    }
    if result["hasMore"]:
        last: BackgroundRunSummaryEntry = page[-1]
        result["nextCursor"] = _encode_cursor(
            tokens, binding, [last.updated_at_us, last.summary.run_id]
        )
    return result


#: One constant, display-safe sentence per reason; never parsed, never branched on.
_REFERENCE_FAILURE_MESSAGES: Final[Mapping[str, str]] = {
    "not_found": "this file is no longer available",
    "retention_expired": "this file was released after it went unused",
    "permission_denied": "this file can no longer be opened",
    "source_revision_unavailable": "this file is not the revision this message pinned",
    "target_incompatible": "this file is not a type that can be opened here",
}


def _blob_store(blobs_root: Path | None) -> Path:
    # Without the service's blob root no availability can be stated truthfully.
    if blobs_root is None:
        raise OperationError(
            ERROR_CODE_DEPENDENCY_UNAVAILABLE, "the attachment store is not available"
        )
    return blobs_root


def _reference(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    blobs_root: Path | None,
    *,
    read: bool,
) -> dict[str, Any]:
    """One document reference, revalidated now (R151.D13, F1): resolved, or read.

    `revalidation` is the contract's `ReferenceRevalidation`. Only a `valid` answer
    carries anything about the file -- its media type and size, and then the stored safe
    name (a resolve) or the range's verified bytes (a read); a refusal carries the reason
    alone, so a denied read never reveals a name (D13).
    """
    root = _blob_store(blobs_root)
    _require_conversation(connection, context, query["conversationId"])
    revalidation: dict[str, Any] = {"kind": "attachment", "referenceId": query["referenceId"]}
    content: bytes | None = None
    try:
        row, evidence = resolve_reference(
            connection,
            workspace_id=context.workspace_id,
            conversation_id=query["conversationId"],
            actor_id=context.principal,
            reference_id=query["referenceId"],
            source_revision=query["sourceRevision"],
            blobs_root=root,
            # A read re-hashes the whole object itself, in the pass that keeps its range.
            rehash=not read,
        )
        if read:
            content = read_verified_blob_range(
                root,
                evidence.blob_content_digest,
                evidence.content_length_bytes,
                offset=query["offset"],
                count=query["length"],
            )
            if content is None:
                raise ReferenceUnavailable("not_found")
    except ReferenceUnavailable as refused:
        revalidation["outcome"] = "invalid"
        revalidation["failure"] = {
            "referenceId": query["referenceId"],
            "reason": refused.reason,
            "safeMessage": _REFERENCE_FAILURE_MESSAGES[refused.reason],
        }
        return {"revalidation": revalidation}
    revalidation["outcome"] = "valid"
    revalidation["sourceRevision"] = row.source_revision
    result: dict[str, Any] = {
        "revalidation": revalidation,
        "mediaType": evidence.media_type,
        "sizeBytes": evidence.content_length_bytes,
    }
    if content is None:
        _optional(result, "displayName", row.display_name)
    else:
        result["offset"] = query["offset"]
        result["contentBase64"] = base64.b64encode(content).decode("ascii")
    return result


def _reference_resolve(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
    *,
    blobs_root: Path | None,
) -> dict[str, Any]:
    """One document reference's current state for its viewer: `ReferenceResolveQuery`."""
    return _reference(connection, query, context, blobs_root, read=False)


def _reference_read(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
    *,
    blobs_root: Path | None,
) -> dict[str, Any]:
    """A bounded byte range of one document reference: `ReferenceReadQuery` (F1-3).

    The authority is the resolve's, checked again at this read and never carried over
    from an earlier one, so a file revoked between two reads refuses the second.
    """
    return _reference(connection, query, context, blobs_root, read=True)


def _message_page(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
) -> dict[str, Any]:
    """Older messages along one branch's path, for a snapshot that left them out (R151.L8).

    Only `before` is served: a snapshot always ends at the head, so the one thing a
    reader can be missing is what lies before its first message. A page is the
    messages strictly before `anchorMessageId` (or from the head, without one), walked
    through `parentMessageId` and returned oldest first, at most `pageSize` and within
    the same bounded reply a snapshot keeps to; `nextCursor` continues further back. A
    message's ancestors are the same on every branch that holds it, so the anchor is
    proved to be in this conversation, and the branch names where an anchorless page
    starts. The visibility rule is `DescendantsQuery`'s: the message a page starts from
    -- the anchor, the head or the cursor's next message -- and every ancestor above it
    must be accessible, or the page is the one constant `not_found`, so a path is whole
    or nothing; internal parts are dropped.
    """
    if query["direction"] != "before":
        raise _invalid("direction", "is served only as 'before': a snapshot always ends at the head")
    conversation_id = query["conversationId"]
    anchor = query.get("anchorMessageId")
    limit = query["pageSize"]
    binding = _binding(
        MESSAGE_PAGE_QUERY,
        context,
        conversation=conversation_id,
        branch=query["branchId"],
        anchor=anchor,
        direction="before",
    )
    after = _decode_cursor(tokens, query.get("cursor"), binding, (str,))
    _require_conversation(connection, context, conversation_id)
    branch = read_branch(connection, workspace_id=context.workspace_id, branch_id=query["branchId"])
    if branch is None or branch.conversation_id != conversation_id or branch.state == "tombstoned":
        raise _not_found()
    start = after[0] if after is not None else anchor or branch.current_head_message_id
    if (
        read_message_ancestry_accessible(
            connection,
            workspace_id=context.workspace_id,
            conversation_id=conversation_id,
            message_id=start,
        )
        is not True
    ):
        raise _not_found()
    if after is not None:
        next_id: str | None = after[0]
    elif anchor is not None:
        message = read_message(
            connection,
            workspace_id=context.workspace_id,
            conversation_id=conversation_id,
            message_id=anchor,
        )
        if message is None:
            raise _not_found()
        next_id = message.parent_message_id
    else:
        next_id = branch.current_head_message_id
    page: list[Mapping[str, Any]] = []
    room = REPLY_BUDGET_BYTES - 1024  # the result's own members around the messages
    while next_id is not None and len(page) < limit:
        message = read_message(
            connection,
            workspace_id=context.workspace_id,
            conversation_id=conversation_id,
            message_id=next_id,
        )
        if message is None:
            raise _internal()
        parts = read_message_parts(connection, workspace_id=context.workspace_id, message_id=next_id)
        document = message_document(
            message, tuple(part for part in parts if part.visibility != "internal")
        )
        room -= len(canonical_bytes(document)) + 1
        if room < 0:
            if not page:
                raise OperationError(
                    ERROR_CODE_SIZE_LIMIT_EXCEEDED,
                    "this message is larger than one bounded reply can carry",
                )
            break
        page.append(document)
        next_id = message.parent_message_id
    page.reverse()
    result: dict[str, Any] = {"messages": page, "hasMore": next_id is not None}
    if next_id is not None:
        result["nextCursor"] = _encode_cursor(tokens, binding, [next_id])
    return result


def _voice_session(
    connection: sqlite3.Connection,
    query: Mapping[str, Any],
    context: OperationContext,
    tokens: ContinuationTokenCodec,
) -> dict[str, Any]:
    """The actor's live voice session in an accessible Conversation (R151.D14, V1-3c)."""
    _require_conversation(connection, context, query["conversationId"])
    session = live_voice_session(
        connection,
        workspace_id=context.workspace_id,
        actor_id=context.principal,
        conversation_id=query["conversationId"],
    )
    return {"found": False} if session is None else {"found": True, "session": session}


_READS: Final[Mapping[str, Callable[..., dict[str, Any]]]] = {
    BRANCH_LIST_QUERY: _branch_list,
    DESCENDANTS_QUERY: _descendants,
    CONVERSATION_LIST_QUERY: _conversation_list,
    ATTACHMENT_LIST_QUERY: _attachment_list,
    BACKGROUND_RUN_LIST_QUERY: _background_run_list,
    MESSAGE_PAGE_QUERY: _message_page,
    REFERENCE_RESOLVE_QUERY: _reference_resolve,
    REFERENCE_READ_QUERY: _reference_read,
    VOICE_SESSION_QUERY: _voice_session,
}
#: The reads that check files against the service's blob store.
_BLOB_READS: Final = frozenset({_attachment_list, _reference_resolve, _reference_read})


def resolve_chat_query(
    connection: sqlite3.Connection,
    request: ChatQueryInput,
    context: OperationContext,
    *,
    tokens: ContinuationTokenCodec = PROCESS_CONTINUATION_TOKENS,
    blobs_root: Path | None = None,
) -> Mapping[str, Any]:
    """One `chat.query` request, as the `ChatQueryResult` wire mapping.

    Raises `invalid_request` for a document the named query does not admit, one that
    disagrees with the envelope, or a cursor that is not this query's; `not_found`
    for anything inaccessible; and `internal_non_recoverable` where durable state
    cannot be projected as the Chat Contract's own result document. `blobs_root` is
    the service's blob store, which `AttachmentListQuery` and the two reference reads
    check each file against; without it they refuse as `dependency_unavailable`.
    """
    name = request.query_name
    read = _READS.get(name)
    if read is None:  # the envelope's enumeration is closed; this is belt and braces
        raise _invalid("query_name", "is not a Chat Contract v1 list query")
    if read in _BLOB_READS:
        read = partial(read, blobs_root=blobs_root)
    query = _decode(name, request.query, context)
    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN")
    storage_failed = False
    try:
        result = read(connection, query, context, tokens)
    except BaseException as error:
        if owns_transaction:
            connection.execute("ROLLBACK")
        if not isinstance(error, StorageError):
            raise
        storage_failed = True
    if storage_failed:
        raise _internal()
    if owns_transaction:
        connection.execute("COMMIT")
    result_invalid = False
    try:
        validate_chat_query_result(name, result)
    except ChatContractDecodeError:
        result_invalid = True
    if result_invalid:
        raise _internal()
    return ChatQueryResult(query_name=name, query_result=result).to_wire()
