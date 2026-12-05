"""The production `SubmitMessage` resolver behind `chat.command` (W5 GB-01).

`handlers/chat.py` takes a :data:`~service.handlers.chat.ChatCommandResolver` and every
build before this one supplied none, so an authorized, granted, well-formed
`chat.command` refused with `dependency_unavailable`. This module is the first real
resolver: it turns one `SubmitMessage` request document into the
:data:`~service.chat_command.ChatCommand` that `execute_chat_command` settles, and
returns `None` for everything else, so every other Chat command keeps exactly the
refusal it has today.

**What one accepted `SubmitMessage` writes**, in the order migration 0029 admits and
all inside the seam's single fenced transaction: the conversation's
`latest_conversation_sequence` moves (a message may not point past it), the user
message and its parts are appended, the durable branch head event is appended, the
branch projection that event backs is advanced, one queued-submission row and its
queued generation job are opened, and one transactional outbox row announces the
whole thing. `graph_revision`
deliberately does not move: `omnivia_chat_branch_head_events.graph_revision`
foreign-keys the conversation's single row through a non-deferrable key, so advancing
it would orphan the head event this command just wrote and every earlier one.

**What it deliberately does not do.** No provider is invoked, contacted or recorded.
0028's `omnivia_provider_invocations` requires a `generation_attempt_id`, and a
submission has no attempt: the job is `queued` and the attempt is opened by whoever
claims it (`service/chat_generation.py`). Writing an invocation row here would be a
record of a call that has not happened. It also opens no network connection, adds no
SDK, and registers no operation of its own.

**The bounded variant this build serves.** `SubmitMessageRequest` admits attachment
and context references, a `targetReference` and a `fromQueuedSubmissionId`. Context
references resolve at submit (D6 slice 2): up to eight current records the author may
read, at their stated revisions, or the whole submission is refused; a queued
submission or a drain cannot carry them. Another authority's target and the
queued-submission claim walk have no implementation in this repository, so a request
carrying a `targetReference` is refused as `dependency_unavailable` rather than served
with the field silently dropped. A structurally invalid document is a
different refusal (`invalid_request`) and is decided before any grant is issued.

**Attachments (C7A).** `StageAttachment` and `RemoveStagedAttachment` keep a durable
authority row per reference (migration 0070), and `SaveDraft` stores attachment
references only when each resolves to an active one. `SubmitMessage` and
`EnqueueMessage` accept a non-empty `attachmentReferences` and, before any Message,
queue, branch, job or outbox write, prove every one inside the same fenced transaction
(`service/chat_attachment_authority.revalidate_attachments`): an active staged row of
this conversation and the authenticated actor, the stated revision, the evidence still
at that revision and blob, no tombstone or integrity failure, and the bytes physically
present. One refusal writes nothing. The staged row is *not* consumed -- 0070 has only
`active` and `removed`, and `removed` means the actor withdrew the file -- so a sent
attachment stays staged until the actor removes it, and removing it before the
generation runs refuses that generation.

Each accepted reference is stored pinned (its revision always stated) in the queued
row's combined `references_json` as a tagged entry (`storage.chat_attachments`), and as
one standard `attachment` Message part after the authored parts, so the transcript, the
provider projection and a restart all read the same governed state and nothing else:
no path, URL or byte exists in either. An audio attachment (R151 row 23) is followed
directly by one `media.asset` part restating its digest, type and size for playback;
that part is presentation only and never provider content. The Message's `content_hash`
covers all of these parts too.
A drain (`fromQueuedSubmissionId`) takes its references from the queue row, which
is authoritative: the request must restate exactly that list -- same length, same order,
same ids, and a `sourceRevision`, where stated, equal to the pinned one -- or it is the
queue-content conflict, and the references are revalidated again before the Message
is written.

**Identifiers are derived from the caller's own `commandId`**, not allocated randomly,
so the rows one command wrote are addressable by the caller that wrote them without a
second read-back operation this contract does not have. That is also what makes a
`commandId` replayed under a *different* idempotency key refuse rather than duplicate:
the branch head it expects has already moved.

**Cold start: `CreateConversation`, then a branchless first `SubmitMessage`.** REF-042
§9.1 gives a new Conversation no branch until its first committed user Message, so
`CreateConversation` writes exactly one active conversation row -- no branch, no
message, no outbox fact -- and invents neither a synthetic root message nor a branch
to hang one on. The first
`SubmitMessage` into that conversation is then the request that has no head to state:
the contract's expected-head group is all-or-none, and a request that omits all three
is served only when the named active conversation genuinely has no default branch and
no branches. That send creates the root user message, the `original` branch at head
version 1, its `branch_created` head event, the actor's view state selecting it, and
the same queued submission, generation job and outbox facts a continuation writes --
one transaction, one executor, one set of rules. A request that omits *part* of the
group is refused as malformed: a caller stating one of the three has a view of a head,
and the two it left out are exactly the halves that would then go unchecked.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, TypedDict

from omnivia_core.chat_contract.v1 import (
    ChatContractDecodeError,
    CommandResultEnvelope,
    UnsupportedProtocolVersionError,
    codec,
    negotiate_protocol_version,
    to_canonical_json,
)
from omnivia_core.contracts.v1 import (
    ERROR_CODE_INVALID_REQUEST,
    EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES,
    EVIDENCE_CAPTURE_MAX_AUDIO_BYTES,
    evidence_audio_content_is_admitted,
)
from omnivia_core.contracts.v1.generated import (
    ChatCommandInput,
    ChatCommandResult,
    ChatConversationExpectation,
)
from omnivia_core_runtime.ownership.identity import Clock
from omnivia_core_runtime.service.chat_attachment_authority import (
    ATTACHMENT_PART_TYPE,
    AttachmentRefused,
    PinnedAttachment,
    attachment_part_payload,
    attachment_unavailable,
    revalidate_attachments,
)
from omnivia_core_runtime.service.chat_command import ChatAggregateConflict, ChatCommand
from omnivia_core_runtime.service.chat_core_reports import (
    CoreReportUnavailable,
    core_report_chart,
)
from omnivia_core_runtime.service.chat_generation import MAX_GENERATION_ATTEMPTS
from omnivia_core_runtime.service.chat_interactions import (
    ChatWaitConflict,
    read_chat_wait,
)
from omnivia_core_runtime.service.chat_memory_context import (
    ContextReferenceRefused,
    resolve_context_references,
)
from omnivia_core_runtime.service.chat_part_registry import (
    CONTEXT_REFERENCE_MAX,
    CONTEXT_REFERENCE_PART_TYPE,
    CORE_REPORT_PART_TYPE,
    GENERATIVE_UI_PART_TYPE,
    MEDIA_ASSET_PART_TYPE,
    MEMORY_REQUEST_PART_TYPE,
    PLAN_REQUEST_PART_TYPE,
    REGISTERED_PART_TYPES,
    RESEARCH_REQUEST_PART_TYPE,
    RESPONSE_FORMAT_PART_TYPE,
    SERVER_PANEL_PART_TYPE,
    TEXT_PART_TYPE,
    PartPayloadInvalid,
    media_asset_title,
    validate_registered_payload,
)
from omnivia_core_runtime.service.chat_tool_review import (
    decide_tool_review,
    revoke_tool_review,
    submit_human_input,
)
from omnivia_core_runtime.service.chat_turn_run_admission import admit_chat_generation
from omnivia_core_runtime.service.chat_turn_settlement import settle_terminal_attempt
from omnivia_core_runtime.service.chat_voice_session import (
    VOICE_SESSION_COMMANDS,
    end_conversation_voice_sessions,
    voice_session_command,
)
from omnivia_core_runtime.service.mutation import MutationSettlementContext
from omnivia_core_runtime.service.operations import OperationContext, OperationError
from omnivia_core_runtime.storage.chat import (
    MAX_EDITABLE_PARTS_JSON_BYTES,
    ChatWriter,
    Draft,
    QueuedSubmission,
    StaleVersion,
    frame_safe_payload,
    read_active_draft,
    read_active_queue_for_actor,
    read_actor_view_state,
    read_branch,
    read_conversation,
    read_directions_for_generation_job,
    read_draft,
    read_generation_attempt_outcome,
    read_generation_attempts,
    read_generation_events,
    read_generation_job,
    read_generation_job_status_projection,
    read_message,
    read_message_feedback,
    read_message_parts,
    read_messages_by_conversation_sequence,
    read_queue_order_for_conversation,
    read_queue_order_projection,
    read_queue_pause,
    read_queued_submission,
    storable_editable_parts,
)
from omnivia_core_runtime.storage.chat_attachments import (
    attachment_draft_entry,
    bind_staged_attachments,
    context_queue_entry,
    count_active_staged_attachments,
    expire_abandoned_stages,
    insert_staged_attachment,
    queued_submission_references,
    read_attachment_evidence,
    read_staged_attachment,
    stage_holders,
    transition_staged_attachment,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.trigger_telemetry import (
    SCHEDULE_OCCURRENCE_KEY_PREFIX,
)
from omnivia_core_runtime.workspace.blob_publication import read_verified_blob_range

__all__ = [
    "CANCEL_QUEUED_SUBMISSION_COMMAND",
    "CREATE_CONVERSATION_COMMAND",
    "DISCARD_DRAFT_COMMAND",
    "ENQUEUE_MESSAGE_COMMAND",
    "REMOVE_STAGED_ATTACHMENT_COMMAND",
    "REORDER_QUEUED_SUBMISSION_COMMAND",
    "RESUME_QUEUE_COMMAND",
    "RETRY_GENERATION_COMMAND",
    "SAVE_DRAFT_COMMAND",
    "SET_MESSAGE_FEEDBACK_COMMAND",
    "STAGE_ATTACHMENT_COMMAND",
    "STOP_GENERATION_COMMAND",
    "SUBMIT_MESSAGE_COMMAND",
    "SUBMIT_STEERING_INPUT_COMMAND",
    "UPDATE_QUEUED_SUBMISSION_COMMAND",
    "CoreReportSource",
    "resolve_chat_command",
    "retry_generation_attempt_id",
]

# A trusted, local Core composition seam for source-backed reports. It receives
# only the fixed report token and current Core authority facts; client-authored
# source data is never part of SubmitMessage. Returning None is a bounded
# source-unavailable refusal, not an empty or synthetic card.
CoreReportSource = Callable[[str, str, int], Mapping[str, Any] | None]

CANCEL_QUEUED_SUBMISSION_COMMAND: Final = "CancelQueuedSubmission"
CREATE_CONVERSATION_COMMAND: Final = "CreateConversation"
ENQUEUE_MESSAGE_COMMAND: Final = "EnqueueMessage"
REORDER_QUEUED_SUBMISSION_COMMAND: Final = "ReorderQueuedSubmission"
#: R151.D3: lets a path's queue advance again after the answer that paused it.
RESUME_QUEUE_COMMAND: Final = "ResumeQueue"
RETRY_GENERATION_COMMAND: Final = "RetryGeneration"
STOP_GENERATION_COMMAND: Final = "StopGeneration"
SUBMIT_MESSAGE_COMMAND: Final = "SubmitMessage"
SUBMIT_STEERING_INPUT_COMMAND: Final = "SubmitSteeringInput"
UPDATE_QUEUED_SUBMISSION_COMMAND: Final = "UpdateQueuedSubmission"
SAVE_DRAFT_COMMAND: Final = "SaveDraft"
DISCARD_DRAFT_COMMAND: Final = "DiscardDraft"
#: C10. Already frozen in `CHAT_COMMAND_NAMES` and shaped in
#: `commands.schema.json`; what was missing was a resolver, so every
#: `RenameConversation` answered `dependency_unavailable`.
RENAME_CONVERSATION_COMMAND: Final = "RenameConversation"
SET_MESSAGE_FEEDBACK_COMMAND: Final = "SetMessageFeedback"
#: C8. The two names admitted into `ChatCommandName` on 10 October 2026.
REVIEW_DECISION_COMMAND: Final = "ReviewDecision"
#: D6. Withdraws an approval that was already recorded. NOT a second decision command: a
#: denial refuses a pending request, a revocation withdraws an existing authorisation.
REVOKE_TOOL_REVIEW_COMMAND: Final = "RevokeToolReview"
SUBMIT_HUMAN_INPUT_COMMAND: Final = "SubmitHumanInput"
ARCHIVE_CONVERSATION_COMMAND: Final = "ArchiveConversation"
#: A tombstone, not a row removal: 0029 forbids DELETE on the table outright.
DELETE_CONVERSATION_COMMAND: Final = "DeleteConversation"
#: C10. The actor's OWN selected path, which is view state -- not the
#: conversation's default, which is a conversation fact. They are two
#: different rows on purpose and the two commands must not be collapsed.
#: C10. A SIBLING assistant message under the same user parent, on its own
#: branch. The original assistant message and its descendants remain --
#: regeneration never replaces, it forks.
#: C10. A SIBLING user message under the same parent, on its own branch,
#: with an `amendment` derivation. Unlike the regeneration the derived id
#: is the caller's, so the derivation is writable here.
COMMIT_MESSAGE_AMENDMENT_COMMAND: Final = "CommitMessageAmendment"
REGENERATE_RESPONSE_COMMAND: Final = "RegenerateResponse"
SELECT_CONVERSATION_PATH_COMMAND: Final = "SelectConversationPath"
SET_DEFAULT_CONVERSATION_PATH_COMMAND: Final = "SetDefaultConversationPath"
STAGE_ATTACHMENT_COMMAND: Final = "StageAttachment"
REMOVE_STAGED_ATTACHMENT_COMMAND: Final = "RemoveStagedAttachment"

#: `queued-submission:<id>` is the one opaque `resultRef` shape this build mints
#: (D07 `CommandResultEnvelope.resultRef`), naming the row `EnqueueMessage` just
#: wrote so a caller can address it without a second read-back operation.
_QUEUED_SUBMISSION_RESULT_REF_PREFIX: Final = "queued-submission:"

#: The domain event kind the outbox row carries. A member of the Chat contract's own
#: durable event vocabulary rather than a name invented here, because the delivery
#: worker that reads this row publishes it as that event.
_OUTBOX_EVENT_KIND: Final = "chat.message.committed"

#: `common.schema.json#/$defs/WorkspaceScopedId`, which is also exactly what 0029's own
#: identifier `CHECK`s admit. One pattern rather than two that could drift apart.
_IDENTIFIER: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
#: `common.schema.json#/$defs/OpenCode`, the part type's own open registry.
_PART_TYPE: Final = re.compile(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*")
_VISIBILITY: Final = frozenset({"standard", "user_only", "internal"})
_TARGET_KINDS: Final = frozenset({"app", "workflow", "agent"})

#: The longest identifier this module may be handed and still derive a durable one from
#: it: 128 minus the longest suffix appended below (`.p4095`).
_DERIVED_IDENTIFIER_MAX: Final = 122
#: 0029's own bound on `omnivia_chat_message_parts.payload_json`.
_MAX_PART_PAYLOAD_BYTES: Final = 262_144
#: The registered families a client may write, each admitted below with its own rules:
#: the composer's text, the five internal directives, and `server.panel`, the App
#: Shell's read-only Dev MCP observation.
_CLIENT_WRITTEN_PART_TYPES: Final = frozenset(
    {
        TEXT_PART_TYPE,
        RESPONSE_FORMAT_PART_TYPE,
        CORE_REPORT_PART_TYPE,
        PLAN_REQUEST_PART_TYPE,
        RESEARCH_REQUEST_PART_TYPE,
        MEMORY_REQUEST_PART_TYPE,
        SERVER_PANEL_PART_TYPE,
    }
)
#: Every other registered family is one only Core writes -- presentation-only parts,
#: the provider plan's views, Core's charts, validated structured outputs, and the
#: `attachment` parts submit writes itself from the pinned `attachmentReferences` --
#: so a family registered later is refused from a client until it is named above.
_CORE_ONLY_PART_TYPES: Final = frozenset(REGISTERED_PART_TYPES) - _CLIENT_WRITTEN_PART_TYPES
_MAX_REFERENCE_COUNT: Final = 64
_MAX_PARTS: Final = 4096
#: `commands.schema.json#/$defs/CreateConversationRequest.title`. 0029 bounds the
#: stored column at 2048 *bytes*, which 512 characters can never exceed.
_MAX_TITLE_LENGTH: Final = 512
#: The revision a created conversation starts at. One, not zero: the conversation row
#: is itself the first durable structural graph fact (REF-042 §4.19), and every later
#: branch head event this build writes cites the conversation's revision through 0029's
#: non-deferrable foreign key rather than moving it.
_INITIAL_GRAPH_REVISION: Final = 1
#: The append position a created conversation starts at. Zero, because nothing has been
#: appended to it yet: `CreateConversation` writes no branch and no message.
_INITIAL_CONVERSATION_SEQUENCE: Final = 0
_MAX_OPEN_CODE: Final = 128
_MAX_SAFE_INTEGER: Final = 9_007_199_254_740_991

_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "branchId",
        "actorId",
        "expectedHeadMessageId",
        "expectedHeadVersion",
        "newMessageId",
        "editableParts",
        "attachmentReferences",
        "contextReferences",
        "targetReference",
        "providerRoute",
        "fromQueuedSubmissionId",
        "clientCorrelationHint",
        "consumesDraft",
    }
)
#: `commands.schema.json#/$defs/SubmitMessageRequest`'s all-or-none expected-head
#: group. Present in full is the continuation this command has always been; absent in
#: full is the first send into a conversation REF-042 §9.1 leaves branchless.
_HEAD_GROUP: Final = ("branchId", "expectedHeadMessageId", "expectedHeadVersion")
_RENAME_CONVERSATION_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "title",
    }
)
_SET_MESSAGE_FEEDBACK_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "messageId",
        "actorId",
        "reaction",
        "reasons",
        "note",
        "expectedVersion",
    }
)
_MESSAGE_FEEDBACK_REACTIONS: Final = frozenset({"helpful", "not_helpful"})
_MESSAGE_FEEDBACK_REASONS: Final = frozenset(
    {"incorrect", "wrong_source", "missing_evidence", "unsafe_or_private", "other"}
)
_MAX_MESSAGE_FEEDBACK_NOTE_LENGTH: Final = 600
_AMENDMENT_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "sourceMessageId",
        "newMessageId",
        "newBranchId",
        "editableParts",
        "attachmentReferences",
        "contextReferences",
        "requestedAt",
        "expectedSourceContentHash",
        "clientObservedGraphRevision",
        "clientCorrelationHint",
        "targetReference",
        "providerRoute",
    }
)
_REGENERATE_RESPONSE_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "sourceMessageId",
        "newBranchId",
        "providerRoute",
    }
)
#: `SelectConversationPathRequest` and `SetDefaultConversationPathRequest`
#: share one closed shape: the identity plus the branch being selected.
_CONVERSATION_PATH_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "branchId",
    }
)
#: `ArchiveConversationRequest` and `DeleteConversationRequest` are the same
#: closed identity-only shape; neither carries a field the other does not.
_CONVERSATION_LIFECYCLE_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
    }
)
_CREATE_CONVERSATION_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "actorId",
        "title",
        "requestedAt",
    }
)
_REORDER_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "queuedSubmissionId",
        "targetPosition",
        "expectedVersion",
    }
)
_CANCEL_QUEUE_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "queuedSubmissionId",
    }
)
_RESUME_QUEUE_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "branchId",
        "expectedPauseRevision",
    }
)
_STOP_GENERATION_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "jobId",
    }
)
_RETRY_GENERATION_FIELDS: Final = _STOP_GENERATION_FIELDS
_ENQUEUE_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "branchId",
        "actorId",
        "editableParts",
        "attachmentReferences",
        "contextReferences",
        "targetReference",
        "providerRoute",
        "consumesDraft",
    }
)
_UPDATE_QUEUE_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "queuedSubmissionId",
        "editableParts",
        "expectedVersion",
    }
)
#: The optional fields whose *presence* names work this build cannot perform. Separate
#: from the unknown-field check: these are contract members, and a request carrying one
#: is unimplemented rather than malformed.
_UNSUPPORTED_FIELDS: Final = ("targetReference",)
_MESSAGE_MEMORY_AUTHOR: Final = (
    "only the author of a turn that uses memory may regenerate it"
)
_MESSAGE_CONTEXT_REFERENCE: Final = (
    "a context reference does not name a current record you may read at that revision"
)
#: `EnqueueMessageRequest` carries the same unsupported `targetReference` member as
#: `SubmitMessageRequest`.
_ENQUEUE_UNSUPPORTED_FIELDS: Final = ("targetReference",)
#: `common.schema.json#/$defs/ProviderModelId`: 1..256 provider-safe characters that never
#: contain the `://` URL-scheme marker. The connection id is an ordinary `_IDENTIFIER`.
_PROVIDER_MODEL_ID: Final = re.compile(r"(?!.*://)[A-Za-z0-9][A-Za-z0-9/._:@-]{0,255}")
_PROVIDER_ROUTE_FIELDS: Final = frozenset({"connectionId", "modelId"})
_PART_FIELDS: Final = frozenset({"type", "payload", "visibility"})
_REFERENCE_FIELDS: Final = frozenset({"referenceId", "sourceRevision"})
_TARGET_FIELDS: Final = frozenset({"kind", "referenceId"})

_MESSAGE_CONVERSATION: Final = "the conversation this command names is not an active conversation of this workspace"
_MESSAGE_BRANCH: Final = (
    "the branch this command names is not an open branch of that conversation"
)
_MESSAGE_STALE_HEAD: Final = (
    "the branch is not at the head this command expects to append to"
)
_MESSAGE_ALREADY_BRANCHED: Final = (
    "the conversation this command names already has a branch, so a first send into it "
    "would append past a head it did not state"
)
_MESSAGE_CONVERSATION_EXISTS: Final = (
    "the conversation this command would create already exists in this workspace"
)
_MESSAGE_QUEUE_ROW: Final = (
    "the queued submission this command names is not a queued row of that conversation "
    "and actor"
)
_MESSAGE_QUEUE_CONTENT: Final = (
    "the queued submission is not updatable, or the request does not exactly match its "
    "current content, identity or head"
)
_MESSAGE_QUEUE_ROUTE: Final = (
    "the request's provider route differs from the route the queued submission pinned "
    "at enqueue time"
)
_MESSAGE_QUEUE_PAUSED: Final = (
    "the queue on this path is paused after a failed, stopped or uncertain answer; "
    "ResumeQueue lets it advance"
)
_MESSAGE_QUEUE_NOT_PAUSED: Final = (
    "the queue on this path is not paused by the answer this command names"
)
_MESSAGE_QUEUE_DRAINED: Final = (
    "the queued submission this command names has already been drained by another "
    "SubmitMessage"
)


def _invalid(field: str, rule: str) -> OperationError:
    """A decode refusal naming the field and the rule, and never the value.

    The refused document is the one most likely to be carrying content this service
    should not echo, so the diagnostic is built from two constants and a field name --
    all three of which are the contract's, not the caller's.
    """
    return OperationError(
        ERROR_CODE_INVALID_REQUEST,
        f"the chat command field {field!r} {rule}",
    )


def _refuse_unencodable_text(command: object) -> None:
    """Every string a command carries, in any field or key, is text UTF-8 can encode.

    A lone surrogate cannot be encoded. Left to the command, it raised out of a part's size
    check, the idempotency digest or a SQLite bind instead of refusing the request, so every
    command is refused it here, before any of them.
    """
    try:
        json.dumps(_plain_json(command), ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as error:
        raise OperationError(
            ERROR_CODE_INVALID_REQUEST,
            "the chat command holds text UTF-8 cannot encode (a lone surrogate)",
        ) from error


_RESERVED_KEY_RULE: Final = (
    f"begins with {SCHEDULE_OCCURRENCE_KEY_PREFIX!r}, which Core's schedule dispatcher reserves"
)


def _refuse_reserved_keys(command: object, context: OperationContext) -> None:
    """The two fields this build derives durable identifiers from, and the idempotency key."""
    document = command if isinstance(command, Mapping) else {}
    for field in ("commandId", "newMessageId"):
        value = document.get(field)
        if isinstance(value, str) and value.startswith(SCHEDULE_OCCURRENCE_KEY_PREFIX):
            raise _invalid(field, _RESERVED_KEY_RULE)
    key = context.request.metadata.idempotency_key
    if key is not None and key.startswith(SCHEDULE_OCCURRENCE_KEY_PREFIX):
        raise OperationError(
            ERROR_CODE_INVALID_REQUEST, f"the chat command idempotency key {_RESERVED_KEY_RULE}"
        )


# --- the request document ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Part:
    part_type: str
    visibility: str
    payload: Mapping[str, Any]
    content_hash: str


@dataclass(frozen=True, slots=True)
class _ProviderRoute:
    """One decoded `ProviderRouteBinding`: execution authority from the trusted host."""

    connection_id: str
    model_id: str


@dataclass(frozen=True, slots=True)
class _DraftConsumption:
    """`consumesDraft` (R151.D2): the draft the send consumes, at the version sent."""

    draft_id: str
    version: int


@dataclass(frozen=True, slots=True)
class _SubmitMessage:
    """One decoded `SubmitMessageRequest`, in the variant this build serves.

    The three expected-head members are `None` together or set together, never one
    without the others: :func:`_decode` refuses a partial group before constructing
    this, so `branch_id is None` is the whole first-send test the command needs.
    """

    command_id: str
    workspace_id: str
    conversation_id: str
    branch_id: str | None
    actor_id: str
    expected_head_message_id: str | None
    expected_head_version: int | None
    message_id: str
    parts: tuple[_Part, ...]
    content_hash: str
    from_queued_submission_id: str | None
    attachment_references: tuple[Mapping[str, Any], ...]
    provider_route: _ProviderRoute | None = None
    context_references: tuple[Mapping[str, Any], ...] = ()
    consumes_draft: _DraftConsumption | None = None


@dataclass(frozen=True, slots=True)
class _EnqueueMessage:
    """One decoded `EnqueueMessageRequest`, in the variant this build serves.

    The Gate B slice this build serves is always a continuation: `branchId` is
    required by the frozen request schema itself (unlike `SubmitMessage`'s
    all-or-none group), so an offline queue row always names the open branch it
    was composed against and this command never fabricates a branch or a head.
    """

    command_id: str
    workspace_id: str
    conversation_id: str
    branch_id: str
    actor_id: str
    parts: tuple[_Part, ...]
    attachment_references: tuple[Mapping[str, Any], ...]
    provider_route: _ProviderRoute | None = None
    context_references: tuple[Mapping[str, Any], ...] = ()
    consumes_draft: _DraftConsumption | None = None


@dataclass(frozen=True, slots=True)
class _UpdateQueuedSubmission:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    queued_submission_id: str
    parts: tuple[_Part, ...]
    expected_version: int


@dataclass(frozen=True, slots=True)
class _CreateConversation:
    """One decoded `CreateConversationRequest`."""

    command_id: str
    workspace_id: str
    actor_id: str
    title: str | None


@dataclass(frozen=True, slots=True)
class _RenameConversation:
    """One decoded `RenameConversationRequest` (C10)."""

    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    title: str


@dataclass(frozen=True, slots=True)
class _SetMessageFeedback:
    """One decoded `SetMessageFeedbackRequest`."""

    command_id: str
    workspace_id: str
    conversation_id: str
    message_id: str
    actor_id: str
    reaction: str
    reasons: tuple[str, ...]
    note: str | None
    expected_version: int | None


@dataclass(frozen=True, slots=True)
class _ReviewDecision:
    """One decoded `ReviewDecisionRequest` (C8).

    No `conversation_id`: the wait row names its own conversation. Every other
    command here carries one because it addresses a conversation directly; this
    one addresses a wait, and taking a second statement of the conversation
    would admit a disagreement nobody could resolve.
    """

    command_id: str
    workspace_id: str
    actor_id: str
    wait_id: str
    decision: str
    expected_request_version: int
    target_action_digest: str | None
    target_resource_revision: int | None
    current_resource_revision: int | None
    audit_ref: str | None


@dataclass(frozen=True, slots=True)
class _RevokeToolReview:
    """One decoded `RevokeToolReviewRequest` (D6).

    No `conversation_id` and no decision: this withdraws an approval that already exists,
    and taking a second statement of either would admit a disagreement the revocation fact
    could not resolve.
    """

    command_id: str
    workspace_id: str
    actor_id: str
    wait_id: str
    expected_authorised_version: int
    reason_code: str | None
    audit_ref: str | None


@dataclass(frozen=True, slots=True)
class _SubmitHumanInput:
    """One decoded `SubmitHumanInputRequest` (C8)."""

    command_id: str
    workspace_id: str
    actor_id: str
    wait_id: str
    expected_request_version: int
    answer: Mapping[str, Any]
    audit_ref: str | None


@dataclass(frozen=True, slots=True)
class _MessageAmendment:
    """One decoded `CommitMessageAmendmentRequest`."""

    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    source_message_id: str
    new_message_id: str
    new_branch_id: str
    parts: tuple[Any, ...]
    content_hash: str
    expected_source_content_hash: str | None
    provider_route: _ProviderRoute | None = None


@dataclass(frozen=True, slots=True)
class _RegenerateResponse:
    """One decoded `RegenerateResponseRequest`."""

    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    source_message_id: str
    new_branch_id: str
    provider_route: _ProviderRoute | None = None


@dataclass(frozen=True, slots=True)
class _ConversationPath:
    """One decoded `SelectConversationPath` or `SetDefaultConversationPath`."""

    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    branch_id: str


@dataclass(frozen=True, slots=True)
class _ConversationLifecycle:
    """One decoded `ArchiveConversationRequest` or `DeleteConversationRequest`."""

    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str


@dataclass(frozen=True, slots=True)
class _ReorderQueuedSubmission:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    queued_submission_id: str
    target_position: int
    expected_version: int


@dataclass(frozen=True, slots=True)
class _CancelQueuedSubmission:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    queued_submission_id: str


@dataclass(frozen=True, slots=True)
class _ResumeQueue:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    branch_id: str
    expected_pause_revision: int


@dataclass(frozen=True, slots=True)
class _StopGeneration:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    job_id: str


@dataclass(frozen=True, slots=True)
class _RetryGeneration:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    job_id: str


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        return value
    return [_plain_json(item) for item in value]


def _identifier(document: Mapping[str, Any], field: str) -> str:
    value = document.get(field)
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise _invalid(field, "is not a workspace-scoped identifier")
    return value


def _derivable_identifier(document: Mapping[str, Any], field: str) -> str:
    value = _identifier(document, field)
    if len(value) > _DERIVED_IDENTIFIER_MAX:
        # This build derives every durable identifier one submission needs from these
        # two, and 0029 bounds a durable identifier at 128 characters. Refusing here is
        # what keeps the derivation from silently truncating one.
        raise _invalid(
            field,
            f"is longer than the {_DERIVED_IDENTIFIER_MAX} characters this build "
            "can derive durable identifiers from",
        )
    return value


def _canonical(payload: object, field: str) -> tuple[Mapping[str, Any], str]:
    """One part payload, and the exact canonical JSON its content hash is taken over."""
    if not isinstance(payload, Mapping):
        raise _invalid(field, "is not a JSON object")
    plain = _plain_json(payload)
    if not isinstance(plain, Mapping):  # pragma: no cover - guarded above
        raise _invalid(field, "is not a JSON object")
    try:
        document = to_canonical_json(plain)
    except ChatContractDecodeError as error:
        raise _invalid(field, "is not representable as canonical JSON") from error
    if len(document.encode("utf-8")) > _MAX_PART_PAYLOAD_BYTES:
        raise _invalid(field, "is larger than a durable message part payload may be")
    return plain, document


def _part(item: object, index: int) -> tuple[_Part, str]:
    field = f"editableParts[{index}]"
    if not isinstance(item, Mapping):
        raise _invalid(field, "is not a JSON object")
    unknown = sorted(set(item) - _PART_FIELDS)
    if unknown:
        raise _invalid(f"{field}.{unknown[0]}", "is not a field of this command")
    part_type = item.get("type")
    if (
        not isinstance(part_type, str)
        or len(part_type) > _MAX_OPEN_CODE
        or _PART_TYPE.fullmatch(part_type) is None
    ):
        raise _invalid(f"{field}.type", "is not an open part-type code")
    visibility = item.get("visibility", "standard")
    if visibility not in _VISIBILITY:
        raise _invalid(f"{field}.visibility", "is not a governed message visibility")
    if part_type == RESPONSE_FORMAT_PART_TYPE and visibility != "internal":
        raise _invalid(
            f"{field}.visibility",
            "must be internal for a response-format directive",
        )
    if part_type == CORE_REPORT_PART_TYPE and visibility != "internal":
        raise _invalid(f"{field}.visibility", "must be internal for a Core report directive")
    if part_type == PLAN_REQUEST_PART_TYPE and visibility != "internal":
        raise _invalid(f"{field}.visibility", "must be internal for a plan request")
    if part_type == MEMORY_REQUEST_PART_TYPE and visibility != "internal":
        raise _invalid(f"{field}.visibility", "must be internal for a memory request")
    if part_type == RESEARCH_REQUEST_PART_TYPE and visibility != "internal":
        raise _invalid(f"{field}.visibility", "must be internal for a research request")
    if part_type in _CORE_ONLY_PART_TYPES:
        # Only Core produces these (see `_CORE_ONLY_PART_TYPES`): a client that could
        # submit one could present anything as any of them.
        raise _invalid(f"{field}.type", "is produced only by Core")
    if "payload" not in item:
        raise _invalid(f"{field}.payload", "is required")
    payload, document = _canonical(item["payload"], f"{field}.payload")
    if not frame_safe_payload(payload):
        raise _invalid(
            f"{field}.payload",
            "nests too deeply, or holds a number, for a reply to carry (R151.L8)",
        )
    # A REGISTERED family must match its registered shape. An unregistered type
    # is passed through exactly as before: `MessagePart.type` is an open code by
    # contract and an unrecognised one decodes to the inert fallback, so
    # refusing it here would narrow the contract. This closes the gap only
    # where a shape is actually stated -- see `service/chat_part_registry.py`.
    refusal: Exception | None = None
    try:
        validate_registered_payload(part_type, payload)
    except PartPayloadInvalid as refused:
        refusal = _invalid(f"{field}.payload.{refused.field}", refused.rule)
    if refusal is not None:
        raise refusal
    canonical = to_canonical_json(
        {"type": part_type, "visibility": visibility, "payload": dict(payload)}
    )
    return (
        _Part(
            part_type=part_type,
            visibility=str(visibility),
            payload=payload,
            content_hash=_digest(document),
        ),
        canonical,
    )


def _validate_response_format_directives(parts: Sequence[_Part]) -> None:
    """A submission names at most one internal response-format directive and
    attaches at most one observed MCP server status."""
    if sum(part.part_type == RESPONSE_FORMAT_PART_TYPE for part in parts) > 1:
        raise _invalid(
            "editableParts",
            "contains more than one response-format directive",
        )
    if sum(part.part_type == SERVER_PANEL_PART_TYPE for part in parts) > 1:
        raise _invalid(
            "editableParts",
            "contains more than one MCP server status",
        )
    if sum(part.part_type == CORE_REPORT_PART_TYPE for part in parts) > 1:
        raise _invalid("editableParts", "contains more than one Core report directive")
    if sum(part.part_type == PLAN_REQUEST_PART_TYPE for part in parts) > 1:
        raise _invalid("editableParts", "contains more than one plan request")
    if sum(part.part_type == MEMORY_REQUEST_PART_TYPE for part in parts) > 1:
        raise _invalid("editableParts", "contains more than one memory request")
    if sum(part.part_type == RESEARCH_REQUEST_PART_TYPE for part in parts) > 1:
        raise _invalid("editableParts", "contains more than one research request")
    if any(part.part_type == RESEARCH_REQUEST_PART_TYPE for part in parts) and any(
        part.part_type == RESPONSE_FORMAT_PART_TYPE for part in parts
    ):
        # A research answer is ordinary sectioned prose; a structured card is not.
        raise _invalid("editableParts", "cannot ask for a research report and a structured response together")


def _validate_stored_parts(parts: Sequence[_Part]) -> None:
    """The parts fit the one array a queued submission stores them in.

    Each part already fits its own payload bound, but 0029 also bounds the stored array as a
    whole, so a submission is measured as it is written and refused here rather than at the
    `CHECK`.
    """
    if not storable_editable_parts([_editable_part_wire(part) for part in parts]):
        raise _invalid(
            "editableParts",
            f"is larger than the {MAX_EDITABLE_PARTS_JSON_BYTES} bytes of canonical JSON a "
            "queued submission stores",
        )


def _digest(document: str) -> str:
    return "sha256:" + hashlib.sha256(document.encode("utf-8")).hexdigest()


def _positive_integer(
    document: Mapping[str, Any], field: str, *, maximum: int = _MAX_SAFE_INTEGER
) -> int:
    value = document.get(field)
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
        or value < 1
        or value > maximum
    ):
        raise _invalid(field, f"is not an integer from 1 to {maximum}")
    return value


def _array(document: Mapping[str, Any], field: str, *, max_items: int) -> Sequence[Any]:
    value = document.get(field)
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Sequence):
        raise _invalid(field, f"is not an array of up to {max_items} items")
    if len(value) > max_items:
        raise _invalid(field, f"has more than {max_items} items")
    return value


def _utc_timestamp(document: Mapping[str, Any], field: str) -> None:
    """Assert one governed `Timestamp`: RFC 3339 with an explicit offset.

    Asserted rather than annotated, and asserted rather than kept: this is a required
    member of the command's closed field set, so a document carrying something that is
    not an instant is malformed even though nothing durable is written from it.
    """
    value = document.get(field)
    if not isinstance(value, str):
        raise _invalid(field, "is not an RFC 3339 timestamp")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as error:
        raise _invalid(field, "is not an RFC 3339 timestamp") from error
    if moment.tzinfo is None:
        raise _invalid(field, "is not an RFC 3339 timestamp")


def _bounded_optional_text(
    item: Mapping[str, Any], name: str, path: str, *, max_length: int
) -> None:
    if name not in item:
        return
    value = item[name]
    if not isinstance(value, str) or not 1 <= len(value) <= max_length:
        raise _invalid(path, f"is not a string of one to {max_length} characters")


def _reference(item: object, field: str) -> None:
    if not isinstance(item, Mapping):
        raise _invalid(field, "is not a JSON object")
    unknown = sorted(set(item) - _REFERENCE_FIELDS)
    if unknown:
        raise _invalid(f"{field}.{unknown[0]}", "is not a field of this reference")
    _identifier(item, "referenceId")
    _bounded_optional_text(
        item, "sourceRevision", f"{field}.sourceRevision", max_length=128
    )


def _attachment_references(attachments: Sequence[Any]) -> tuple[Mapping[str, Any], ...]:
    """The decoded `attachmentReferences`, each a plain `{referenceId[, sourceRevision]}`."""
    for index, item in enumerate(attachments):
        _reference(item, f"attachmentReferences[{index}]")
    if len({item["referenceId"] for item in attachments}) != len(attachments):
        raise _invalid(
            "attachmentReferences", "names the same reference more than once"
        )
    return tuple(_plain_json(item) for item in attachments)


def _context_references(contexts: Sequence[Any]) -> tuple[Mapping[str, Any], ...]:
    """Submit's or Enqueue's `contextReferences`: distinct, pinned, at most eight.

    The decoder has already shape-checked each one. A drain restates its queue row's.
    """
    if not contexts:
        return ()
    if len(contexts) > CONTEXT_REFERENCE_MAX:
        raise _invalid("contextReferences", f"names more than {CONTEXT_REFERENCE_MAX} records")
    for index, item in enumerate(contexts):
        if "sourceRevision" not in item:
            raise _invalid(f"contextReferences[{index}].sourceRevision", "is required")
    if len({item["referenceId"] for item in contexts}) != len(contexts):
        raise _invalid("contextReferences", "names the same reference more than once")
    return tuple(_plain_json(item) for item in contexts)


def _resolve_context_references(
    writer: ChatWriter,
    *,
    principal_id: str,
    now: int,
    references: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, str], ...]:
    """`resolve_context_references`, refused as the chat conflict with nothing chained."""
    resolved: tuple[dict[str, str], ...] | None = None
    try:
        resolved = resolve_context_references(
            writer.connection,
            workspace_id=writer.workspace_id,
            principal_id=principal_id,
            resolution_instant_us=now,
            references=references,
        )
    except ContextReferenceRefused:
        pass
    if resolved is None:
        raise ChatAggregateConflict(_MESSAGE_CONTEXT_REFERENCE)
    return resolved


def _context_reference_parts(writer: ChatWriter, request: _SubmitMessage, now: int) -> tuple[_Part, ...]:
    """The Core-authored `context.reference` part, resolved under the author's labels.

    Every reference must name a current canonical record the author may read, at
    exactly the stated revision, or the whole submission is refused.
    """
    if not request.context_references:
        return ()
    resolved = _resolve_context_references(
        writer,
        principal_id=request.actor_id,
        now=now,
        references=request.context_references,
    )
    payload = {
        "references": [{"id": f"ref-{index + 1}", **item} for index, item in enumerate(resolved)]
    }
    validate_registered_payload(CONTEXT_REFERENCE_PART_TYPE, payload)
    return (
        _Part(
            part_type=CONTEXT_REFERENCE_PART_TYPE,
            visibility="standard",
            payload=payload,
            content_hash=_digest(to_canonical_json(payload)),
        ),
    )


def _target_reference(value: object) -> None:
    field = "targetReference"
    if not isinstance(value, Mapping):
        raise _invalid(field, "is not a JSON object")
    unknown = sorted(set(value) - _TARGET_FIELDS)
    if unknown:
        raise _invalid(f"{field}.{unknown[0]}", "is not a field of this reference")
    kind = value.get("kind")
    if kind not in _TARGET_KINDS:
        raise _invalid(f"{field}.kind", "is not a governed target kind")
    _identifier(value, "referenceId")


def _provider_route(command: Mapping[str, Any]) -> _ProviderRoute | None:
    """The optional `providerRoute`: closed, both members required, never partial."""
    if "providerRoute" not in command:
        return None
    field = "providerRoute"
    value = command["providerRoute"]
    if not isinstance(value, Mapping):
        raise _invalid(field, "is not a JSON object")
    unknown = sorted(set(value) - _PROVIDER_ROUTE_FIELDS)
    if unknown:
        raise _invalid(f"{field}.{unknown[0]}", "is not a field of this route")
    connection_id = value.get("connectionId")
    if (
        not isinstance(connection_id, str)
        or _IDENTIFIER.fullmatch(connection_id) is None
    ):
        raise _invalid(
            f"{field}.connectionId", "is not a provider connection identifier"
        )
    model_id = value.get("modelId")
    if not isinstance(model_id, str) or _PROVIDER_MODEL_ID.fullmatch(model_id) is None:
        raise _invalid(f"{field}.modelId", "is not a provider model identifier")
    return _ProviderRoute(connection_id=connection_id, model_id=model_id)


class _RouteColumns(TypedDict):
    provider_connection_id: str | None
    provider_model_id: str | None


def _route_columns(route: _ProviderRoute | None) -> _RouteColumns:
    """The two nullable storage columns a route is written to, both or neither."""
    return {
        "provider_connection_id": None if route is None else route.connection_id,
        "provider_model_id": None if route is None else route.model_id,
    }


def _editable_part_wire(part: _Part) -> Mapping[str, Any]:
    return {
        "type": part.part_type,
        "visibility": part.visibility,
        "payload": _plain_json(part.payload),
    }


def _consumes_draft(command: Mapping[str, Any]) -> _DraftConsumption | None:
    """The optional `consumesDraft` member: exactly `{draftId, version}`."""
    if "consumesDraft" not in command:
        return None
    value = command["consumesDraft"]
    if not isinstance(value, Mapping) or set(value) != {"draftId", "version"}:
        raise _invalid("consumesDraft", "is not exactly a draftId and a version")
    return _DraftConsumption(
        draft_id=_identifier(value, "draftId"), version=_positive_integer(value, "version")
    )


#: The composer modes whose text a send carries; an `edit_message` draft is consumed by
#: its amendment, never by a send.
_SENDABLE_DRAFT_MODES: Final = frozenset({"normal", "reuse_message"})


def _consume_draft(
    writer: ChatWriter,
    *,
    conversation_id: str,
    actor_id: str,
    consumption: _DraftConsumption | None,
    now_us: int,
) -> Mapping[str, Any] | None:
    """Clear the sent draft in the send's own transaction, only at the version sent.

    R151.D2: a separate DiscardDraft after the send left a crash window where sent
    text came back, and could erase text typed meanwhile. Here the draft is emptied
    (as DiscardDraft empties it: 0029 forbids DELETE) only if its version is still
    the one the caller sent; newer text is kept. `absent` is a draft id that is not
    this conversation's and actor's, or one a send does not carry (an `edit_message`
    draft is an amendment's) -- nothing is touched.
    """
    if consumption is None:
        return None
    draft = read_draft(writer.connection, workspace_id=writer.workspace_id, draft_id=consumption.draft_id)
    if (
        draft is None
        or draft.conversation_id != conversation_id
        or draft.actor_id != actor_id
        or draft.mode not in _SENDABLE_DRAFT_MODES
    ):
        return {"draftId": consumption.draft_id, "outcome": "absent"}
    if draft.version != consumption.version:
        return {"draftId": draft.draft_id, "outcome": "kept-newer", "version": draft.version}
    writer.update_draft(
        draft_id=draft.draft_id,
        expected_version=draft.version,
        text_content="",
        references=(),
        target=None,
        stashed_from_draft_id=draft.stashed_from_draft_id,
        expires_at_us=draft.expires_at_us,
        updated_at_us=now_us,
    )
    return {"draftId": draft.draft_id, "outcome": "consumed", "version": draft.version + 1}


def _decode(command: Mapping[str, Any]) -> _SubmitMessage:
    """Decode one `SubmitMessageRequest`, or refuse it as an invalid request.

    Held to `commands.schema.json#/$defs/SubmitMessageRequest` field by field, including
    its closed field set: the generated codec exposes no `SubmitMessageRequest` type and
    the generated validator carries no subschema for it, so this is the tight local
    decoder over those frozen fields rather than a second, looser reading of them.
    """
    unknown = sorted(set(command) - _FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error

    attachments = _array(
        command, "attachmentReferences", max_items=_MAX_REFERENCE_COUNT
    )
    contexts = _array(command, "contextReferences", max_items=_MAX_REFERENCE_COUNT)
    attachment_references = _attachment_references(attachments)
    for index, item in enumerate(contexts):
        _reference(item, f"contextReferences[{index}]")
    if "targetReference" in command:
        _target_reference(command["targetReference"])
    from_queued_submission_id = (
        None
        if "fromQueuedSubmissionId" not in command
        else _identifier(command, "fromQueuedSubmissionId")
    )

    # The expected-head group, all-or-none. A partial group names the *missing*
    # member and the rule, because that is the field the caller has to supply; the
    # ones it did state are not the defect.
    stated = [field for field in _HEAD_GROUP if field in command]
    if stated and len(stated) != len(_HEAD_GROUP):
        missing = next(field for field in _HEAD_GROUP if field not in command)
        raise _invalid(
            missing,
            "is required whenever any of the expected-head group is stated, and "
            "forbidden when none of it is",
        )
    first_send = not stated

    expected_head_version: int | None = None
    if not first_send:
        expected_head_version = command.get("expectedHeadVersion")
        if (
            not isinstance(expected_head_version, int)
            or isinstance(expected_head_version, bool)
            or expected_head_version < 1
            or expected_head_version > _MAX_SAFE_INTEGER
        ):
            raise _invalid("expectedHeadVersion", "is not a head version")

    parts = command.get("editableParts")
    if (
        not isinstance(parts, Sequence)
        or isinstance(parts, (str, bytes, Mapping))
        or not 1 <= len(parts) <= _MAX_PARTS
    ):
        raise _invalid("editableParts", "is not an array of one to 4096 parts")
    decoded = tuple(_part(item, index) for index, item in enumerate(parts))
    _validate_response_format_directives(tuple(part for part, _ in decoded))
    _validate_stored_parts(tuple(part for part, _ in decoded))

    command_id = _derivable_identifier(command, "commandId")
    message_id = (
        f"{command_id}.msg"
        if "newMessageId" not in command
        else _derivable_identifier(command, "newMessageId")
    )
    if "clientCorrelationHint" in command:
        # Validated and then dropped: the hint is inert by contract, and the frozen
        # `CommandResultEnvelope` this command answers with has nowhere to echo it.
        _identifier(command, "clientCorrelationHint")
    return _SubmitMessage(
        command_id=command_id,
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        branch_id=None if first_send else _identifier(command, "branchId"),
        actor_id=_identifier(command, "actorId"),
        expected_head_message_id=(
            None if first_send else _identifier(command, "expectedHeadMessageId")
        ),
        expected_head_version=expected_head_version,
        message_id=message_id,
        parts=tuple(part for part, _ in decoded),
        content_hash=_digest(f"[{','.join(canonical for _, canonical in decoded)}]"),
        from_queued_submission_id=from_queued_submission_id,
        attachment_references=attachment_references,
        provider_route=_provider_route(command),
        context_references=_context_references(contexts),
        consumes_draft=_consumes_draft(command),
    )


def _decode_enqueue(command: Mapping[str, Any]) -> _EnqueueMessage:
    """Decode one `EnqueueMessageRequest`, or refuse it as an invalid request.

    Held to `commands.schema.json#/$defs/EnqueueMessageRequest`'s exact closed
    field set, reusing `_part`/`_reference`/`_target_reference` -- the same
    governed per-field rules `SubmitMessage` already validates editable parts and
    references with, so an accepted `EnqueueMessageRequest` and an accepted
    `SubmitMessageRequest` can never disagree about what a valid part is.
    """
    unknown = sorted(set(command) - _ENQUEUE_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error

    attachments = _array(
        command, "attachmentReferences", max_items=_MAX_REFERENCE_COUNT
    )
    contexts = _array(command, "contextReferences", max_items=_MAX_REFERENCE_COUNT)
    attachment_references = _attachment_references(attachments)
    for index, item in enumerate(contexts):
        _reference(item, f"contextReferences[{index}]")
    if "targetReference" in command:
        _target_reference(command["targetReference"])

    parts = command.get("editableParts")
    if (
        not isinstance(parts, Sequence)
        or isinstance(parts, (str, bytes, Mapping))
        or not 1 <= len(parts) <= _MAX_PARTS
    ):
        raise _invalid("editableParts", "is not an array of one to 4096 parts")
    decoded = tuple(_part(item, index) for index, item in enumerate(parts))
    _validate_response_format_directives(tuple(part for part, _ in decoded))
    _validate_stored_parts(tuple(part for part, _ in decoded))

    return _EnqueueMessage(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        branch_id=_identifier(command, "branchId"),
        actor_id=_identifier(command, "actorId"),
        parts=tuple(part for part, _ in decoded),
        attachment_references=attachment_references,
        provider_route=_provider_route(command),
        context_references=_context_references(contexts),
        consumes_draft=_consumes_draft(command),
    )


def _decode_update_queue(command: Mapping[str, Any]) -> _UpdateQueuedSubmission:
    """Decode one `UpdateQueuedSubmissionRequest`, or refuse it as an invalid request."""
    unknown = sorted(set(command) - _UPDATE_QUEUE_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error

    parts = command.get("editableParts")
    if (
        not isinstance(parts, Sequence)
        or isinstance(parts, (str, bytes, Mapping))
        or not 1 <= len(parts) <= _MAX_PARTS
    ):
        raise _invalid("editableParts", "is not an array of one to 4096 parts")
    decoded = tuple(_part(item, index) for index, item in enumerate(parts))
    _validate_response_format_directives(tuple(part for part, _ in decoded))
    _validate_stored_parts(tuple(part for part, _ in decoded))

    return _UpdateQueuedSubmission(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        queued_submission_id=_identifier(command, "queuedSubmissionId"),
        parts=tuple(part for part, _ in decoded),
        expected_version=_positive_integer(command, "expectedVersion"),
    )


def _decode_create_conversation(command: Mapping[str, Any]) -> _CreateConversation:
    """Decode one `CreateConversationRequest`, or refuse it as an invalid request.

    Held to `commands.schema.json#/$defs/CreateConversationRequest`'s exact closed
    field set. `requestedAt` is validated and then dropped: it is the caller's own
    clock, and every durable instant this command writes is the seam's settlement
    time, so keeping it would be recording a time this service did not observe.
    """
    unknown = sorted(set(command) - _CREATE_CONVERSATION_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    _utc_timestamp(command, "requestedAt")
    title = command.get("title")
    if "title" in command and (
        not isinstance(title, str)
        # Zero is the floor the contract actually states: `CreateConversationRequest`
        # carries no `minLength`, and `graph.schema.json#/$defs/Conversation.title`
        # sets it to `0` outright, so an empty title is a title the domain record can
        # hold and not a document this decoder may refuse.
        or len(title) > _MAX_TITLE_LENGTH
        # 0029 refuses a title carrying a NUL outright, and a `CHECK` tripped inside
        # the mutation is an integrity failure where this is a malformed request.
        or "\x00" in title
    ):
        raise _invalid(
            "title", f"is not a string of at most {_MAX_TITLE_LENGTH} characters"
        )
    return _CreateConversation(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        actor_id=_identifier(command, "actorId"),
        title=None if "title" not in command else str(title),
    )


def _decode_rename_conversation(command: Mapping[str, Any]) -> _RenameConversation:
    """Decode one `RenameConversationRequest`, or refuse it as an invalid request.

    Held to `commands.schema.json#/$defs/RenameConversationRequest`'s exact closed
    field set, where `title` is REQUIRED -- unlike the create, whose title is
    optional. The same two bounds the create states apply: at most
    `_MAX_TITLE_LENGTH`, and no NUL, because 0029 refuses that outright and a
    `CHECK` tripped inside the mutation would be an integrity failure where this
    is a malformed request. An empty title is admitted, for the create's reason:
    `graph.schema.json` sets the conversation title's `minLength` to 0, so it is
    a title the domain record can hold.
    """
    unknown = sorted(set(command) - _RENAME_CONVERSATION_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    title = command.get("title")
    if not isinstance(title, str) or len(title) > _MAX_TITLE_LENGTH or "\x00" in title:
        raise _invalid(
            "title", f"is not a string of at most {_MAX_TITLE_LENGTH} characters"
        )
    return _RenameConversation(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        title=title,
    )


def _decode_set_message_feedback(command: Mapping[str, Any]) -> _SetMessageFeedback:
    """Decode one bounded private message-feedback mutation."""
    unknown = sorted(set(command) - _SET_MESSAGE_FEEDBACK_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error

    reaction = command.get("reaction")
    if reaction not in _MESSAGE_FEEDBACK_REACTIONS:
        raise _invalid("reaction", "is not a supported message feedback reaction")
    raw_reasons = _array(command, "reasons", max_items=5)
    reasons: list[str] = []
    for index, reason in enumerate(raw_reasons):
        if not isinstance(reason, str) or reason not in _MESSAGE_FEEDBACK_REASONS:
            raise _invalid(
                f"reasons[{index}]", "is not a supported message feedback reason"
            )
        if reason in reasons:
            raise _invalid(f"reasons[{index}]", "duplicates an earlier reason")
        reasons.append(reason)

    note_value = command.get("note")
    note: str | None = None
    if "note" in command:
        if (
            not isinstance(note_value, str)
            or len(note_value) > _MAX_MESSAGE_FEEDBACK_NOTE_LENGTH
            or "\x00" in note_value
        ):
            raise _invalid(
                "note",
                f"is not a string of at most {_MAX_MESSAGE_FEEDBACK_NOTE_LENGTH} characters",
            )
        note = note_value
    if reaction == "helpful" and (reasons or note is not None):
        raise _invalid("reaction", "helpful feedback cannot carry reasons or a note")

    expected_version = (
        _positive_integer(command, "expectedVersion")
        if "expectedVersion" in command
        else None
    )
    return _SetMessageFeedback(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        message_id=_identifier(command, "messageId"),
        actor_id=_identifier(command, "actorId"),
        reaction=str(reaction),
        reasons=tuple(reasons),
        note=note,
        expected_version=expected_version,
    )


#: `ReviewDecisionRequest`'s closed field set, and `SubmitHumanInputRequest`'s.
_REVIEW_DECISION_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "actorId",
        "waitId",
        "decision",
        "expectedRequestVersion",
        "targetActionDigest",
        "targetResourceRevision",
        "currentResourceRevision",
        "auditRef",
    }
)

#: 0087's own CHECK, restated here so a malformed code is refused before a grant is issued:
#: a permitted reason is a short lower-case code, never prose.
_REASON_CODE: Final = re.compile(r"[a-z0-9_.-]{1,64}")

#: `RevokeToolReviewRequest`'s closed field set, beside the decision command's above.
_REVOKE_TOOL_REVIEW_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "actorId",
        "waitId",
        "expectedAuthorisedVersion",
        "reasonCode",
        "auditRef",
    }
)
_SUBMIT_HUMAN_INPUT_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "actorId",
        "waitId",
        "expectedRequestVersion",
        "answer",
        "auditRef",
    }
)

#: 0071's own CHECK on `target_action_digest`: `sha256:` plus 64 lowercase hex,
#: length exactly 71. Stated here so a malformed digest is an invalid request
#: rather than a CHECK tripped inside the mutation, which would be an integrity
#: failure where this is a bad document.
_ACTION_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")

#: `MAX_ANSWER_BYTES` in `service/chat_tool_review.py`. The wait's own
#: `prompt.maxAnswerBytes` may bound an answer further and defaults to 4096, so
#: a document admitted here can still be refused by the wait that receives it.
_MAX_ANSWER_BYTES: Final = 16_384

#: `auditRef` has no CHECK in 0071, so the bound is this wire's own.
_MAX_AUDIT_REF: Final = 512


def _protocol(command: Mapping[str, Any]) -> None:
    """The protocol-version check every decoder here repeats."""
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error


def _request_version(command: Mapping[str, Any]) -> int:
    value = command.get("expectedRequestVersion")
    # `bool` is an `int` in Python, and `True` is not a version.
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _invalid("expectedRequestVersion", "is not a wait request version")
    return value


def _optional_revision(command: Mapping[str, Any], field: str) -> int | None:
    if field not in command or command[field] is None:
        return None
    value = command[field]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise _invalid(field, "is not a non-negative resource revision")
    return value


def _optional_audit_ref(command: Mapping[str, Any]) -> str | None:
    if "auditRef" not in command:
        return None
    value = command["auditRef"]
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= _MAX_AUDIT_REF
        or "\x00" in value
    ):
        raise _invalid(
            "auditRef", f"is not a string of 1 to {_MAX_AUDIT_REF} characters"
        )
    return value


def _decode_review_decision(command: Mapping[str, Any]) -> _ReviewDecision:
    """Decode one `ReviewDecisionRequest`, or refuse it as an invalid request.

    `targetActionDigest` and `targetResourceRevision` are REQUIRED and may be
    null: a decision that cannot say what the reviewer was shown is not a
    reviewable decision, so their absence is a malformed document while their
    nullity is a legitimate wait that carries neither. `_decode` would accept
    the same values either way; stating them keeps the distinction on the wire.
    """
    unknown = sorted(set(command) - _REVIEW_DECISION_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    _protocol(command)
    decision = command.get("decision")
    if decision not in {"approved", "denied"}:
        raise _invalid("decision", "is not a Review decision")
    for field in ("targetActionDigest", "targetResourceRevision"):
        if field not in command:
            raise _invalid(
                field, "is required, and is null where the wait carries none"
            )
    digest = command["targetActionDigest"]
    if digest is not None and (
        not isinstance(digest, str) or _ACTION_DIGEST.fullmatch(digest) is None
    ):
        raise _invalid("targetActionDigest", "is not a sha256 content digest")
    return _ReviewDecision(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        actor_id=_identifier(command, "actorId"),
        wait_id=_identifier(command, "waitId"),
        decision=str(decision),
        expected_request_version=_request_version(command),
        target_action_digest=digest,
        target_resource_revision=_optional_revision(command, "targetResourceRevision"),
        current_resource_revision=_optional_revision(
            command, "currentResourceRevision"
        ),
        audit_ref=_optional_audit_ref(command),
    )


def _decode_revoke_tool_review(command: Mapping[str, Any]) -> _RevokeToolReview:
    """Decode one `RevokeToolReviewRequest`, or refuse it as an invalid request.

    `expectedAuthorisedVersion` is required and is the version the APPROVAL was made
    against -- not the wait's current version, which is one past it because deciding a wait
    advances it. A withdrawal aimed at any other revision is refused as stale by the
    library rather than applied to whatever the wait says now.
    """
    unknown = sorted(set(command) - _REVOKE_TOOL_REVIEW_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    _protocol(command)
    authorised_version = command.get("expectedAuthorisedVersion")
    if (
        isinstance(authorised_version, bool)
        or not isinstance(authorised_version, int)
        or authorised_version < 1
    ):
        raise _invalid(
            "expectedAuthorisedVersion", "is not a wait request version"
        )
    reason_code = command.get("reasonCode")
    if reason_code is not None and (
        not isinstance(reason_code, str)
        or _REASON_CODE.fullmatch(reason_code) is None
    ):
        raise _invalid("reasonCode", "is not a permitted revocation reason code")
    return _RevokeToolReview(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        actor_id=_identifier(command, "actorId"),
        wait_id=_identifier(command, "waitId"),
        expected_authorised_version=authorised_version,
        reason_code=reason_code,
        audit_ref=_optional_audit_ref(command),
    )


def _decode_submit_human_input(command: Mapping[str, Any]) -> _SubmitHumanInput:
    """Decode one `SubmitHumanInputRequest`, or refuse it as an invalid request.

    The answer is bounded HERE as well as by the library, because this is the
    one place its content exists at all -- only a digest and a byte length
    become durable -- so an oversize answer must be refused before a
    transaction opens rather than after the library has hashed it.
    """
    unknown = sorted(set(command) - _SUBMIT_HUMAN_INPUT_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    _protocol(command)
    answer = command.get("answer")
    if not isinstance(answer, Mapping) or not answer:
        raise _invalid("answer", "is not a non-empty JSON object")
    decoded, document = _canonical(answer, "answer")
    if len(document.encode("utf-8")) > _MAX_ANSWER_BYTES:
        raise _invalid("answer", f"is longer than {_MAX_ANSWER_BYTES} UTF-8 bytes")
    return _SubmitHumanInput(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        actor_id=_identifier(command, "actorId"),
        wait_id=_identifier(command, "waitId"),
        expected_request_version=_request_version(command),
        answer=decoded,
        audit_ref=_optional_audit_ref(command),
    )


def _decode_amendment(command: Mapping[str, Any]) -> _MessageAmendment:
    """Decode one `CommitMessageAmendmentRequest`.

    The parts are decoded by the same `_part` the ordinary submit uses, and
    hashed the same way, so an amended message is byte-identical in shape to
    one that had been sent that way first.

    `attachmentReferences` and `contextReferences` are REQUIRED by the contract
    and required to be EMPTY here. Resolving staged references through an
    amendment is C7 work that nothing has exercised, and silently accepting a
    non-empty array would claim a resolution this command does not perform.
    Refusing is the honest answer until that lane is built.

    `targetReference`, `clientObservedGraphRevision` and
    `clientCorrelationHint` are validated where cheap and then dropped: the
    frozen result envelope has nowhere to echo them, and the graph revision is
    explicitly "never itself an authority grant".
    """
    unknown = sorted(set(command) - _AMENDMENT_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    _utc_timestamp(command, "requestedAt")
    for field in ("attachmentReferences", "contextReferences"):
        value = command.get(field)
        if not isinstance(value, Sequence) or isinstance(value, (str, bytes, Mapping)):
            raise _invalid(field, "is not an array")
        if len(value) != 0:
            raise _invalid(field, "is not empty, which this build cannot yet resolve")
    parts = command.get("editableParts")
    if (
        not isinstance(parts, Sequence)
        or isinstance(parts, (str, bytes, Mapping))
        or not 1 <= len(parts) <= _MAX_PARTS
    ):
        raise _invalid("editableParts", "is not an array of one to 4096 parts")
    decoded = tuple(_part(item, index) for index, item in enumerate(parts))
    _validate_response_format_directives(tuple(part for part, _ in decoded))
    expected_hash = command.get("expectedSourceContentHash")
    if "expectedSourceContentHash" in command and not isinstance(expected_hash, str):
        raise _invalid("expectedSourceContentHash", "is not a content hash")
    if "clientCorrelationHint" in command:
        _identifier(command, "clientCorrelationHint")
    return _MessageAmendment(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        source_message_id=_identifier(command, "sourceMessageId"),
        new_message_id=_derivable_identifier(command, "newMessageId"),
        new_branch_id=_identifier(command, "newBranchId"),
        parts=tuple(part for part, _ in decoded),
        content_hash=_digest(f"[{','.join(canonical for _, canonical in decoded)}]"),
        expected_source_content_hash=(
            None if "expectedSourceContentHash" not in command else str(expected_hash)
        ),
        provider_route=_provider_route(command),
    )


def _decode_regenerate_response(command: Mapping[str, Any]) -> _RegenerateResponse:
    """Decode one `RegenerateResponseRequest`."""
    unknown = sorted(set(command) - _REGENERATE_RESPONSE_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _RegenerateResponse(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        source_message_id=_identifier(command, "sourceMessageId"),
        new_branch_id=_identifier(command, "newBranchId"),
        provider_route=_provider_route(command),
    )


def _decode_conversation_path(command: Mapping[str, Any]) -> _ConversationPath:
    """Decode one `SelectConversationPath` or `SetDefaultConversationPath`."""
    unknown = sorted(set(command) - _CONVERSATION_PATH_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _ConversationPath(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        branch_id=_identifier(command, "branchId"),
    )


def _decode_conversation_lifecycle(
    command: Mapping[str, Any],
) -> _ConversationLifecycle:
    """Decode one `ArchiveConversationRequest` or `DeleteConversationRequest`.

    One decoder for both: `commands.schema.json` gives them the same closed
    identity-only field set, and two decoders would be two places for that to
    drift.
    """
    unknown = sorted(set(command) - _CONVERSATION_LIFECYCLE_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _ConversationLifecycle(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
    )


def _decode_reorder(command: Mapping[str, Any]) -> _ReorderQueuedSubmission:
    unknown = sorted(set(command) - _REORDER_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _ReorderQueuedSubmission(
        command_id=_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        queued_submission_id=_identifier(command, "queuedSubmissionId"),
        target_position=_positive_integer(command, "targetPosition", maximum=100_000),
        expected_version=_positive_integer(command, "expectedVersion"),
    )


def _decode_resume_queue(command: Mapping[str, Any]) -> _ResumeQueue:
    unknown = sorted(set(command) - _RESUME_QUEUE_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _ResumeQueue(
        command_id=_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        branch_id=_identifier(command, "branchId"),
        expected_pause_revision=_positive_integer(command, "expectedPauseRevision"),
    )


def _decode_cancel_queue(command: Mapping[str, Any]) -> _CancelQueuedSubmission:
    unknown = sorted(set(command) - _CANCEL_QUEUE_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _CancelQueuedSubmission(
        command_id=_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        queued_submission_id=_identifier(command, "queuedSubmissionId"),
    )


def _decode_stop_generation(command: Mapping[str, Any]) -> _StopGeneration:
    unknown = sorted(set(command) - _STOP_GENERATION_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _StopGeneration(
        command_id=_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        job_id=_identifier(command, "jobId"),
    )


def _decode_retry_generation(command: Mapping[str, Any]) -> _RetryGeneration:
    unknown = sorted(set(command) - _RETRY_GENERATION_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _RetryGeneration(
        command_id=_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        job_id=_identifier(command, "jobId"),
    )


# --- the command ---------------------------------------------------------------------


def _next_outbox_cursor(connection: sqlite3.Connection, workspace_id: str) -> int:
    """The cursor 0029's own INSERT guard requires the next outbox row to carry."""
    row = connection.execute(
        "SELECT COALESCE(MAX(outbox_cursor), 0) + 1 "
        "FROM omnivia_chat_transactional_outbox WHERE workspace_id = ?",
        (workspace_id,),
    ).fetchone()
    return int(row[0])


def _conversation_has_branch(
    connection: sqlite3.Connection, *, workspace_id: str, conversation_id: str
) -> bool:
    """Whether this conversation holds any branch at all, open or terminal.

    Any branch, not just an open one: the first-send variant states no head, and a
    conversation with an archived branch has a head history a caller could and should
    have stated. 0029's own view-state key foreign-keys a branch, so a conversation
    with no branch also has no view state to disagree with.
    """
    row = connection.execute(
        "SELECT 1 FROM omnivia_chat_message_branches "
        "WHERE workspace_id = ? AND conversation_id = ? LIMIT 1",
        (workspace_id, conversation_id),
    ).fetchone()
    return row is not None


def _next_queue_sequence(
    connection: sqlite3.Connection, *, workspace_id: str, conversation_id: str
) -> int:
    """The queue position 0029 requires for the next submission in this conversation."""
    row = connection.execute(
        "SELECT COALESCE(MAX(queue_sequence), 0) + 1 "
        "FROM omnivia_chat_queued_submissions "
        "WHERE workspace_id = ? AND conversation_id = ?",
        (workspace_id, conversation_id),
    ).fetchone()
    return int(row[0])


def _queued_content_hash(editable_parts: Sequence[Mapping[str, Any]]) -> str:
    """The same digest `_decode`'s `content_hash` is, recomputed from a stored row.

    `editable_parts` is already the exact `{type, visibility, payload}` wire shape
    `_editable_part_wire` writes and `_verified_json_array` re-verifies as canonical
    on read, so hashing it the same way `_decode` hashes a fresh request's parts is
    what makes the two directly comparable: a `SubmitMessage` drain matches this
    queue row's content if and only if the digests are equal, with no field-by-field
    deep comparison to keep in sync with `_part`'s own canonical form.
    """
    canonical_parts = tuple(to_canonical_json(dict(item)) for item in editable_parts)
    return _digest(f"[{','.join(canonical_parts)}]")


def _drained_generation_job_id(queue_idempotency_key: str) -> str:
    """A drain's generation job id, derived from the queue row's own correlation key.

    Not from the draining `SubmitMessage`'s own `commandId`: `EnqueueMessage` and the
    `SubmitMessage` that later drains it are different commands with different
    ids, and this is what keeps the job addressable by the row it serves regardless
    of which drain command opened it. `queue_idempotency_key` is already bounded to
    `_DERIVED_IDENTIFIER_MAX` characters at `EnqueueMessage` decode time, so the
    `.gen` suffix never exceeds 0029's 128-character identifier bound.
    """
    return f"{queue_idempotency_key}.gen"


def _generation_job_exists_for_idempotency_key(
    connection: sqlite3.Connection, *, workspace_id: str, idempotency_key: str
) -> bool:
    """Whether a generation job already carries this idempotency key.

    The same correlation `read_next_executable_queued_submission` joins on
    (`storage/chat.py`), used here the other way around: before opening a drain's
    job, prove no earlier drain of the same queue row already opened one. 0029's own
    `UNIQUE(workspace_id, idempotency_key)` on `omnivia_chat_generation_jobs` is the
    durable backstop if this read and the later insert ever race.
    """
    row = connection.execute(
        "SELECT 1 FROM omnivia_chat_generation_jobs "
        "WHERE workspace_id = ? AND idempotency_key = ?",
        (workspace_id, idempotency_key),
    ).fetchone()
    return row is not None


def _queued_row_job_id(connection: sqlite3.Connection, row: QueuedSubmission) -> str | None:
    """The generation job a `SubmitMessage` already opened for this queue row, if any.

    The row's own conversation, branch and idempotency key, as
    `update_queued_submission_content` refuses on. The row stays `queued` from that
    commit until a worker claims it. The branch matters: a fork command that reuses
    the row's command id opens a job with the same key on its fork branch, which is
    not this row's job and must not make the row uncancellable.
    """
    found = connection.execute(
        "SELECT generation_job_id FROM omnivia_chat_generation_jobs "
        "WHERE workspace_id = ? AND conversation_id = ? AND branch_id = ? "
        "AND idempotency_key = ?",
        (row.workspace_id, row.conversation_id, row.branch_id, row.idempotency_key),
    ).fetchone()
    return None if found is None else str(found[0])


def _generation_event_id(generation_job_id: str, sequence: int) -> str:
    candidate = f"{generation_job_id}.e{sequence}"
    if len(candidate) <= 128:
        return candidate
    digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()
    return f"generation-event-{digest[:40]}"


def _generation_cursor(generation_job_id: str, sequence: int) -> str:
    return f"{generation_job_id}:{sequence:06d}"


def retry_generation_attempt_id(command_id: str, generation_job_id: str) -> str:
    document = to_canonical_json(
        {
            "commandId": command_id,
            "generationJobId": generation_job_id,
            "kind": "RetryGeneration",
        }
    )
    digest = hashlib.sha256(document.encode("utf-8")).hexdigest()
    return f"retry-attempt-{digest[:40]}"


def _ack(
    command_name: str,
    command_id: str,
    conversation_id: str,
    *,
    conversation_authority: ChatConversationExpectation | None = None,
    result_ref: str | None = None,
    status: str = "completed",
    current_version: int | None = None,
    draft_consumption: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    """One settled command's result envelope.

    `conversation_authority` is stated only by a command whose post-settlement counters
    this runtime knows exactly -- it is the conversation aggregate as written, not a
    guess -- and is otherwise absent, which is the shape every existing caller reads.
    `result_ref` is the same D07 `CommandResultEnvelope.resultRef` every other command
    here leaves absent; `EnqueueMessage` is the one caller that states it, opaquely
    naming the queued row this command just wrote.
    """
    return ChatCommandResult(
        command_name=command_name,
        command_result=CommandResultEnvelope(
            command_id=command_id,
            status=status,
            result_ref=result_ref,
            current_version=current_version,
            draft_consumption=draft_consumption,
        ).to_wire(),
        conversation_id=conversation_id,
        conversation_authority=conversation_authority,
    ).to_wire()


def _same_references(
    stored: Sequence[Mapping[str, Any]], stated: Sequence[Mapping[str, Any]]
) -> bool:
    """Whether a request restates a queue row's attachment references exactly.

    Same length, same order, same ids; a stated `sourceRevision` must equal the pinned one,
    and an unstated one is the pinned one (the same meaning it has at admission).
    """
    return len(stored) == len(stated) and all(
        held["referenceId"] == given["referenceId"]
        and given.get("sourceRevision", held.get("sourceRevision"))
        == held.get("sourceRevision")
        for held, given in zip(stored, stated, strict=True)
    )


def _core_report_parts(
    writer: ChatWriter,
    parts: Sequence[_Part],
    now: int,
    core_report_source: CoreReportSource | None,
    core_report_clock: Clock | None,
) -> tuple[_Part, ...]:
    """The one Core-owned generative payload a `core.report` directive asks for."""
    directives = [part for part in parts if part.part_type == CORE_REPORT_PART_TYPE]
    if not directives:
        return ()
    refusal: Exception | None = None
    try:
        report = str(directives[0].payload["report"])
        if report == "view-event":
            if core_report_source is None or core_report_clock is None:
                raise CoreReportUnavailable("source observation unavailable")
            payload = core_report_source(report, writer.workspace_id, now)
            if payload is None or not isinstance(payload, Mapping):
                raise CoreReportUnavailable("source observation unavailable")
            try:
                completed_at = core_report_clock.wall_time()
                if completed_at.utcoffset() is None:
                    raise ValueError("the Core report clock must be offset-aware")
                completed_at_us = int(completed_at.timestamp() * 1_000_000)
            except (OSError, OverflowError, ValueError):
                raise CoreReportUnavailable("source observation unavailable") from None
        else:
            payload = core_report_chart(
                writer.connection,
                workspace_id=writer.workspace_id,
                report=report,
                now_us=now,
            )
        validate_registered_payload(GENERATIVE_UI_PART_TYPE, payload)
        if report == "view-event":
            observed = payload["observedAt"]
            try:
                observed_us = int(datetime.fromisoformat(observed).timestamp() * 1_000_000)
            except (OSError, OverflowError, ValueError):
                raise CoreReportUnavailable("source observation unavailable") from None
            fraction = re.search(r"\.(\d{1,6})(?:Z|[+-]\d{2}:\d{2})$", observed)
            resolution_us = 1_000_000 if fraction is None else 10 ** (6 - len(fraction[1]))
            if observed_us + resolution_us <= now or observed_us > completed_at_us:
                raise CoreReportUnavailable("source observation unavailable")
    except (CoreReportUnavailable, PartPayloadInvalid) as refused:
        refusal = ChatAggregateConflict(f"this Core report is not available: {refused}")
    if refusal is not None:
        raise refusal
    return (
        _Part(
            part_type=GENERATIVE_UI_PART_TYPE,
            visibility="standard",
            payload=payload,
            content_hash=_digest(to_canonical_json(payload)),
        ),
    )


def _audio_asset_payload(pinned: PinnedAttachment) -> Mapping[str, Any]:
    """The `media.asset` payload of one pinned audio attachment, validated before storage.

    Only what admission pinned: nothing here is client-supplied, and nothing is measured.
    """
    algorithm, _, digest = pinned.source_revision.partition(":")
    payload = {
        # Only a `sha256:` revision names the bytes; any other leaves a ref refused below.
        "resourceRef": f"aud:{digest}" if algorithm == "sha256" else "",
        "title": media_asset_title(pinned.media_type, pinned.size_bytes),
        "mediaType": pinned.media_type,
        "byteSize": pinned.size_bytes,
    }
    refusal: ChatAggregateConflict | None = None
    try:
        validate_registered_payload(MEDIA_ASSET_PART_TYPE, payload)
    except PartPayloadInvalid:
        refusal = ChatAggregateConflict(_ATTACHMENT_AUDIO)
    if refusal is not None:
        raise refusal
    return payload


def _attachment_parts(pinned: Sequence[PinnedAttachment]) -> tuple[_Part, ...]:
    """One standard `attachment` Message part per pinned reference, in order.

    An audio one (R151 row 23) is followed directly by its `media.asset` sibling, so
    two audio files read attachment, asset, attachment, asset. Every other type adds
    its `attachment` part alone.
    """
    payloads: list[tuple[str, Mapping[str, Any]]] = []
    for reference in pinned:
        payloads.append((ATTACHMENT_PART_TYPE, attachment_part_payload(reference)))
        if reference.media_type in EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES:
            payloads.append((MEDIA_ASSET_PART_TYPE, _audio_asset_payload(reference)))
    return tuple(
        _Part(
            part_type=part_type,
            visibility="standard",
            payload=payload,
            content_hash=_digest(to_canonical_json(dict(payload))),
        )
        for part_type, payload in payloads
    )


def _attachment_entries(
    pinned: Sequence[PinnedAttachment],
) -> tuple[Mapping[str, Any], ...]:
    """The tagged entries a queued row stores for its pinned attachment references.

    `.reference` and never the :class:`PinnedAttachment` itself: a stored entry is read
    back by `queued_submission_references`, which refuses anything that is not EXACTLY a
    tagged reference, so the part payload's display facts must not reach it.
    """
    return tuple(attachment_draft_entry(reference.reference) for reference in pinned)


def _submit(
    request: _SubmitMessage,
    blobs_root: Path | None = None,
    author_type: str = "human",
    core_report_source: CoreReportSource | None = None,
    core_report_clock: Clock | None = None,
) -> ChatCommand:
    """One decoded submission, as the command the mutation seam runs.

    `author_type` is `human` for a message a person sent, and `service` only for the one
    Core posts itself: a schedule's chat turn (A11), whose dispatcher is the author while
    the owner who wrote the words keeps the text part's `human` provenance.

    Two variants, one transaction and one write order. The continuation advances an
    existing branch's head; the first send creates the branch that continuation would
    have advanced, at head version 1, and selects it for the actor. Everything after
    the head -- the message, its parts, the queued submission, the generation job and
    the outbox row -- is identical, because it is the same submission either way.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        now = settlement.settled_at_us
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)

        queued_row: QueuedSubmission | None = None
        submitted_references = request.attachment_references
        job_route = request.provider_route
        if request.from_queued_submission_id is not None:
            queued_row = read_queued_submission(
                writer.connection,
                workspace_id=writer.workspace_id,
                queued_submission_id=request.from_queued_submission_id,
            )
            if (
                queued_row is None
                or queued_row.conversation_id != request.conversation_id
                or queued_row.actor_id != request.actor_id
                or queued_row.state != "queued"
            ):
                raise ChatAggregateConflict(_MESSAGE_QUEUE_ROW)
            # `EnqueueMessage` always names an open branch (Gate B admits no
            # branchless offline row), so a drain that omits the head group or
            # names a different branch cannot be this row's drain.
            if request.branch_id is None or request.branch_id != queued_row.branch_id:
                raise ChatAggregateConflict(_MESSAGE_QUEUE_ROW)
            # R151.D3: after a failed, stopped or uncertain answer the path's queue
            # waits for ResumeQueue; a plain send (no queued row) is not advancement.
            if (
                read_queue_pause(
                    writer.connection,
                    workspace_id=writer.workspace_id,
                    conversation_id=request.conversation_id,
                    branch_id=queued_row.branch_id,
                )
                is not None
            ):
                raise ChatAggregateConflict(_MESSAGE_QUEUE_PAUSED)
            refusal: Exception | None = None
            try:
                queued_references, queued_contexts = queued_submission_references(
                    queued_row.references
                )
            except StorageError:
                refusal = ChatAggregateConflict(_MESSAGE_QUEUE_CONTENT)
            if refusal is not None:
                raise refusal
            if (
                not _same_references(queued_references, request.attachment_references)
                # Restated exactly, then re-resolved below at this drain's instant.
                or not _same_references(queued_contexts, request.context_references)
                or _queued_content_hash(queued_row.editable_parts)
                != request.content_hash
            ):
                # A stale renderer's view of this row's content, identity, head or
                # attachments is a governed conflict requiring resnapshot, never a
                # silent commit of whichever content happened to arrive. The row's
                # references are authoritative: a request may restate them exactly,
                # never substitute, drop, add, reorder or re-pin one.
                raise ChatAggregateConflict(_MESSAGE_QUEUE_CONTENT)
            submitted_references = queued_references
            # Pinned at enqueue time, including the legacy/null meaning "use the
            # executor startup route". A drain may omit the route and inherit that
            # pin, but may never state a different one (or add one to a null-pinned
            # row) and silently re-route queued work.
            row_route = (
                None
                if queued_row.provider_connection_id is None
                else _ProviderRoute(
                    connection_id=queued_row.provider_connection_id,
                    model_id=str(queued_row.provider_model_id),
                )
            )
            if request.provider_route not in (None, row_route):
                raise ChatAggregateConflict(_MESSAGE_QUEUE_ROUTE)
            job_route = row_route
            if _generation_job_exists_for_idempotency_key(
                writer.connection,
                workspace_id=writer.workspace_id,
                idempotency_key=queued_row.idempotency_key,
            ):
                raise ChatAggregateConflict(_MESSAGE_QUEUE_DRAINED)

        stated_branch_id = request.branch_id
        first_send = stated_branch_id is None
        if stated_branch_id is None:
            # A branchless conversation is what the omitted head group asserts, and it
            # is read here rather than trusted from the request: inside the fenced
            # transaction is the only place the answer is still true when it is used.
            if conversation.default_branch_id is not None or _conversation_has_branch(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
            ):
                raise ChatAggregateConflict(_MESSAGE_ALREADY_BRANCHED)
            branch_id = f"{request.command_id}.br"
            parent_message_id: str | None = None
            head_version = 1
        else:
            branch = read_branch(
                writer.connection,
                workspace_id=writer.workspace_id,
                branch_id=stated_branch_id,
            )
            if (
                branch is None
                or branch.conversation_id != request.conversation_id
                or branch.state != "open"
            ):
                raise ChatAggregateConflict(_MESSAGE_BRANCH)
            if (
                branch.head_version != request.expected_head_version
                or branch.current_head_message_id != request.expected_head_message_id
            ):
                raise ChatAggregateConflict(_MESSAGE_STALE_HEAD)
            branch_id = branch.branch_id
            parent_message_id = request.expected_head_message_id
            head_version = branch.head_version + 1

        # Every attachment is proved here, before the first write below, so a refusal
        # leaves no Message, queue row, branch, job or outbox row behind.
        pinned = _admit_attachments(
            writer,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            references=submitted_references,
            blobs_root=blobs_root,
        )
        attachment_parts = _attachment_parts(pinned)
        # A Core report is computed here, inside the same transaction and before the
        # first write, from validated Core records or the trusted current-source
        # seam; absence refuses the whole submission rather than invent a payload.
        report_parts = (
            *_core_report_parts(
                writer,
                request.parts,
                now,
                core_report_source,
                core_report_clock,
            ),
            *_context_reference_parts(writer, request, now),
        )
        message_parts = (*request.parts, *attachment_parts, *report_parts)

        sequence = conversation.latest_conversation_sequence + 1
        if queued_row is None:
            queued_submission_id = f"{request.command_id}.sub"
            generation_job_id = f"{request.command_id}.gen"
            generation_job_idempotency_key = request.command_id
        else:
            # Reused, not re-derived: this drain writes no second queue row, and the
            # job's idempotency key is deliberately the queue row's own -- carried
            # forward from `EnqueueMessage`'s `commandId` rather than this drain's --
            # so `read_next_executable_queued_submission` finds exactly this job for
            # this row, and 0029's `UNIQUE(workspace_id, idempotency_key)` on
            # `omnivia_chat_generation_jobs` makes a second drain of the same row
            # impossible even if the pre-check above raced.
            queued_submission_id = queued_row.queued_submission_id
            generation_job_id = _drained_generation_job_id(queued_row.idempotency_key)
            generation_job_idempotency_key = queued_row.idempotency_key

        writer.update_conversation(
            conversation_id=request.conversation_id,
            expected_graph_revision=conversation.graph_revision,
            graph_revision=conversation.graph_revision,
            latest_conversation_sequence=sequence,
            state="active",
            title=conversation.title,
            title_source=conversation.title_source,
            # The first send is what gives a conversation its default branch; a
            # continuation leaves whatever the conversation already selected alone.
            default_branch_id=branch_id
            if first_send
            else conversation.default_branch_id,
            updated_at_us=now,
        )
        writer.append_message(
            message_id=request.message_id,
            conversation_id=request.conversation_id,
            role="user",
            author_type=author_type,
            author_id=request.actor_id,
            parent_message_id=parent_message_id,
            conversation_sequence=sequence,
            schema_version=1,
            content_hash=(
                _queued_content_hash(
                    [_editable_part_wire(part) for part in message_parts]
                )
                if attachment_parts or report_parts
                else request.content_hash
            ),
            completion_status="complete",
            visibility="standard",
            created_on_branch_id=branch_id,
            created_at_us=now,
            committed_at_us=now,
        )
        for index, part in enumerate(message_parts):
            writer.append_message_part(
                part_id=f"{request.message_id}.p{index}",
                message_id=request.message_id,
                conversation_id=request.conversation_id,
                part_index=index,
                part_type=part.part_type,
                schema_version=1,
                visibility=part.visibility,
                payload=part.payload,
                content_hash=part.content_hash,
                created_at_us=now,
                provenance=(
                    "system"
                    if part.part_type
                    in (
                        GENERATIVE_UI_PART_TYPE,
                        CONTEXT_REFERENCE_PART_TYPE,
                        MEDIA_ASSET_PART_TYPE,
                    )
                    else "human"
                ),
            )
        if pinned:
            # R151.D7: the message's own commit binds its files. A bound stage stops
            # counting toward the cap and is never released or expired, so a Retry
            # or Regenerate of this message still resolves them.
            bind_staged_attachments(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                reference_ids=[str(item.reference["referenceId"]) for item in pinned],
                now_us=now,
            )
        if first_send:
            # After the message and before the head event, because 0029 keys the
            # branch's initial head to a real message row and keys the first head
            # event to the branch's initial head.
            writer.append_branch(
                branch_id=branch_id,
                conversation_id=request.conversation_id,
                origin_kind="original",
                initial_head_message_id=request.message_id,
                created_by_actor_id=request.actor_id,
                created_at_us=now,
                created_conversation_sequence=sequence,
                schema_version=1,
            )
            # R151.D14 (V1-3c): a voice session started before this branch existed is
            # pinned to "no branch"; it ends here rather than being retargeted to it.
            end_conversation_voice_sessions(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
                at_us=now,
                branchless=True,
            )
        writer.append_branch_head_event(
            event_id=f"{request.command_id}.head",
            conversation_id=request.conversation_id,
            branch_id=branch_id,
            head_version=head_version,
            previous_head_message_id=parent_message_id,
            new_head_message_id=request.message_id,
            cause="branch_created" if first_send else "user_message_appended",
            # The seam's own claim identity, so the durable head event names the exact
            # mutation claim that settled it.
            command_id=settlement.claim_id,
            graph_revision=conversation.graph_revision,
            conversation_sequence=sequence,
            actor_id=request.actor_id,
            occurred_at_us=now,
            schema_version=1,
        )
        if first_send:
            # `append_branch` already inserted the projection at head version 1 with
            # this exact head, so there is nothing to advance -- only the actor's
            # selection of the branch the send just created.
            writer.insert_view_state(
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                active_branch_id=branch_id,
                last_seen_graph_revision=conversation.graph_revision,
                schema_version=1,
                updated_at_us=now,
            )
        else:
            writer.update_branch_head(
                branch_id=branch_id,
                expected_head_version=head_version - 1,
                head_version=head_version,
                current_head_message_id=request.message_id,
                state="open",
            )
        if queued_row is None:
            queue_sequence = _next_queue_sequence(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
            )
            writer.append_queued_submission(
                queued_submission_id=queued_submission_id,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                queue_sequence=queue_sequence,
                branch_id=branch_id,
                editable_parts=tuple(
                    _editable_part_wire(part) for part in request.parts
                ),
                references=_attachment_entries(pinned),
                idempotency_key=request.command_id,
                created_at_us=now,
                updated_at_us=now,
                **_route_columns(job_route),
            )
            writer.insert_queue_order_projection(
                queued_submission_id=queued_submission_id,
                conversation_id=request.conversation_id,
                queue_position=queue_sequence,
                updated_by_actor_id=request.actor_id,
                updated_at_us=now,
            )
        # A drain reuses the existing queue and queue-order rows and leaves them
        # `queued`: the generation claimant still walks `queued -> claimed ->
        # submitted` (`service/chat_generation.py`), now against the job this
        # command opens below.
        writer.append_generation_job(
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            branch_id=branch_id,
            trigger_message_id=request.message_id,
            graph_revision_observed=conversation.graph_revision,
            idempotency_key=generation_job_idempotency_key,
            schema_version=1,
            created_at_us=now,
            updated_at_us=now,
            **_route_columns(job_route),
        )
        # The Job's C6 control token starts here, at version 1.
        writer.insert_generation_job_status_projection(
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            state="queued",
            updated_at_us=now,
        )
        # B2 D2: the submission is admitted here, in the transaction that commits it, so the
        # Run exists before the outbox row that can dispatch it. The claim and audit are this
        # command's own -- the seam wrote both before this callback for exactly this write.
        admit_chat_generation(
            writer.connection,
            workspace_id=writer.workspace_id,
            claim_id=settlement.claim_id,
            audit_ref=settlement.audit_ref,
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            trigger_message_id=request.message_id,
            now_us=now,
        )
        payload: dict[str, Any] = {
            "conversationId": request.conversation_id,
            "branchId": branch_id,
            "messageId": request.message_id,
            "conversationSequence": sequence,
            "graphRevision": conversation.graph_revision,
            "headVersion": head_version,
            "role": "user",
            "queuedSubmissionId": queued_submission_id,
            "generationJobId": generation_job_id,
        }
        if parent_message_id is not None:
            # A root message has no parent, and `parentMessageId: null` would state
            # that it has one that is nothing.
            payload["parentMessageId"] = parent_message_id
        writer.append_outbox_entry(
            outbox_cursor=_next_outbox_cursor(writer.connection, writer.workspace_id),
            domain_event_id=f"{request.command_id}.evt",
            event_kind=_OUTBOX_EVENT_KIND,
            payload=payload,
            created_at_us=now,
            conversation_id=request.conversation_id,
            generation_job_id=generation_job_id,
        )
        return _ack(
            SUBMIT_MESSAGE_COMMAND,
            request.command_id,
            request.conversation_id,
            draft_consumption=_consume_draft(
                writer,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                consumption=request.consumes_draft,
                now_us=now,
            ),
        )

    return command


def _review_decision(request: _ReviewDecision) -> ChatCommand:
    """One decoded `ReviewDecisionRequest`, as the command the seam runs.

    The domain logic is `service/chat_tool_review.decide_tool_review` and is
    NOT reimplemented here: it owns the nine-state machine, the append-only
    ledgers and the DB triggers behind them. This function's whole job is to
    hand it the seam's own writer.

    LENDING THE WRITER is the point. That library opens its own fenced
    transaction when called without one, and a second fence on this connection
    would nest inside the one the seam already opened -- the exact defect
    repaired in `_fenced` earlier on 10 October. Lending also keeps the Review
    decision in the same unit of work as the seam's idempotency record, so a
    decision cannot be durable while its replay guard is not.

    `identity` and `fencing_generation` are None because the fence is already
    open and the library ignores them on this path. They are passed as None
    rather than as a fabricated identity: a ChatCommand closure receives only
    `(writer, settlement)` and holds no service identity, and a placeholder
    passed because it is currently ignored is exactly the value that stops
    being ignored after a refactor.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        # `ChatWaitDecision` carries no conversation, and `_ack` needs one. The
        # wait row is where it lives, so it is read first -- which also refuses
        # a wait this workspace does not hold before the library is entered,
        # rather than discovering it mid-mutation.
        wait = read_chat_wait(
            writer.connection, workspace_id=writer.workspace_id, wait_id=request.wait_id
        )
        if wait is None:
            raise ChatAggregateConflict("the wait is not open in this workspace")
        # The library's domain refusals are `ChatWaitConflict` -- a wait already
        # decided, a superseded request version, an unauthorised responder, a
        # resource that moved. Mapped onto the seam's own conflict type so each
        # is a clean `conflict` rather than an unexpected error, which is what
        # an unmapped exception escaping a DomainMutation becomes.
        refusal: Exception | None = None
        try:
            decide_tool_review(
                writer.connection,
                None,
                workspace_id=writer.workspace_id,
                fencing_generation=None,
                command_id=request.command_id,
                wait_id=request.wait_id,
                actor_id=request.actor_id,
                decision=request.decision,
                expected_request_version=request.expected_request_version,
                target_action_digest=request.target_action_digest,
                target_resource_revision=request.target_resource_revision,
                now_us=settlement.settled_at_us,
                current_resource_revision=request.current_resource_revision,
                audit_ref=request.audit_ref,
                writer=writer,
            )
        except ChatWaitConflict as refused:
            refusal = ChatAggregateConflict(str(refused))
        if refusal is not None:
            raise refusal
        return _ack(
            REVIEW_DECISION_COMMAND,
            request.command_id,
            wait.conversation_id,
        )

    return command


def _revoke_tool_review(request: _RevokeToolReview) -> ChatCommand:
    """One decoded `RevokeToolReviewRequest`, as the command the seam runs.

    The same lending discipline as the decision above: the revocation is appended inside the
    seam's transaction, so it is atomic with the seam's own idempotency record and cannot
    commit beside a grant that never landed. Nothing about the approval is rewritten.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        wait = read_chat_wait(
            writer.connection, workspace_id=writer.workspace_id, wait_id=request.wait_id
        )
        try:
            revoke_tool_review(
                writer.connection,
                None,
                workspace_id=writer.workspace_id,
                fencing_generation=None,
                command_id=request.command_id,
                wait_id=request.wait_id,
                actor_id=request.actor_id,
                expected_authorised_version=request.expected_authorised_version,
                reason_code=request.reason_code,
                now_us=settlement.settled_at_us,
                audit_ref=request.audit_ref,
                writer=writer,
            )
        except ChatWaitConflict as refused:
            raise ChatAggregateConflict(str(refused)) from refused
        # The wait is the authorisation's own record and names the conversation the ack
        # belongs to; `revoke_tool_review` refuses above when it does not exist.
        if wait is None:  # pragma: no cover - the library refused before this point
            raise ChatAggregateConflict("the revoked authorisation names no conversation")
        return _ack(
            REVOKE_TOOL_REVIEW_COMMAND,
            request.command_id,
            wait.conversation_id,
        )

    return command


def _submit_human_input(request: _SubmitHumanInput) -> ChatCommand:
    """One decoded `SubmitHumanInputRequest`, as the command the seam runs.

    Same lending discipline as the Review decision above. Only a digest and the
    byte length of the answer become durable, which the library does; this
    command never writes the answer itself anywhere.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        wait = read_chat_wait(
            writer.connection, workspace_id=writer.workspace_id, wait_id=request.wait_id
        )
        if wait is None:
            raise ChatAggregateConflict("the wait is not open in this workspace")
        refusal: Exception | None = None
        try:
            submit_human_input(
                writer.connection,
                None,
                workspace_id=writer.workspace_id,
                fencing_generation=None,
                command_id=request.command_id,
                wait_id=request.wait_id,
                actor_id=request.actor_id,
                expected_request_version=request.expected_request_version,
                answer=request.answer,
                now_us=settlement.settled_at_us,
                audit_ref=request.audit_ref,
                writer=writer,
            )
        except ChatWaitConflict as refused:
            refusal = ChatAggregateConflict(str(refused))
        if refusal is not None:
            raise refusal
        return _ack(
            SUBMIT_HUMAN_INPUT_COMMAND,
            request.command_id,
            wait.conversation_id,
        )

    return command


def _rename_conversation(request: _RenameConversation) -> ChatCommand:
    """One decoded `RenameConversationRequest`, as the command the seam runs.

    The title and its source, and NOTHING else. `update_conversation` replaces
    every mutable column at once, so each one this command does not own is read
    from the row and written back unchanged -- state, default branch, the
    archived and tombstoned instants. Passing a default for any of them would
    silently un-archive a conversation or drop its branch selection, which is
    why they are read first rather than omitted.

    `graph_revision` is carried, not bumped. It is the optimistic guard
    `update_conversation` matches on, and a rename changes no graph fact: no
    message, no branch, no sequence. Bumping it would invalidate every
    concurrently held expectation to record that a label changed. The sequence
    is carried for the same reason.

    `title_source` becomes `user`, because a person typed this one. The create
    sets it only when a title was supplied, and generation sets its own.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        # ACTIVE ONLY. Every other command in this module has held this line
        # since the foundation -- `_submit`, enqueue, SaveDraft, the
        # attachment pair -- and these five shipped without it. 0029 does not
        # close the gap: its update trigger refuses only a state CHANGE out of
        # a terminal state, and these commands write `state` back unchanged,
        # so a tombstoned conversation could be renamed, re-pathed, amended or
        # REGENERATED -- the last two forking a branch and opening a paid
        # generation job against a conversation the user deleted.
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        writer.update_conversation(
            conversation_id=request.conversation_id,
            expected_graph_revision=conversation.graph_revision,
            graph_revision=conversation.graph_revision,
            latest_conversation_sequence=conversation.latest_conversation_sequence,
            state=conversation.state,
            title=request.title,
            title_source="user",
            default_branch_id=conversation.default_branch_id,
            archived_at_us=conversation.archived_at_us,
            tombstoned_at_us=conversation.tombstoned_at_us,
            updated_at_us=settlement.settled_at_us,
        )
        return _ack(
            RENAME_CONVERSATION_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


_MESSAGE_FEEDBACK_TARGET: Final = "the message feedback record changed or does not match this request's expected version"
_MESSAGE_FEEDBACK_MESSAGE: Final = (
    "the message this feedback names is not a committed standard assistant message"
)


def _set_message_feedback(request: _SetMessageFeedback) -> ChatCommand:
    """Create or compare-and-set the actor's private feedback for one Message."""

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        message = read_message(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            message_id=request.message_id,
        )
        if (
            message is None
            or message.role != "assistant"
            or message.completion_status != "complete"
            or message.visibility != "standard"
            or message.tombstoned_at_us is not None
        ):
            raise ChatAggregateConflict(_MESSAGE_FEEDBACK_MESSAGE)
        existing = read_message_feedback(
            writer.connection,
            workspace_id=writer.workspace_id,
            message_id=request.message_id,
            actor_id=request.actor_id,
        )
        if existing is None:
            if request.expected_version is not None:
                raise ChatAggregateConflict(_MESSAGE_FEEDBACK_TARGET)
            writer.insert_message_feedback(
                conversation_id=request.conversation_id,
                message_id=request.message_id,
                actor_id=request.actor_id,
                reaction=request.reaction,
                reasons=request.reasons,
                note=request.note,
                created_at_us=settlement.settled_at_us,
            )
            version = 1
        else:
            if (
                existing.conversation_id != request.conversation_id
                or request.expected_version != existing.version
            ):
                raise ChatAggregateConflict(_MESSAGE_FEEDBACK_TARGET)
            try:
                writer.update_message_feedback(
                    message_id=request.message_id,
                    actor_id=request.actor_id,
                    expected_version=existing.version,
                    reaction=request.reaction,
                    reasons=request.reasons,
                    note=request.note,
                    updated_at_us=settlement.settled_at_us,
                )
            except StaleVersion as error:
                raise ChatAggregateConflict(_MESSAGE_FEEDBACK_TARGET) from error
            version = existing.version + 1
        return _ack(
            SET_MESSAGE_FEEDBACK_COMMAND,
            request.command_id,
            request.conversation_id,
            result_ref=f"message-feedback:{request.message_id}:{version}",
        )

    return command


#: 0029 makes `archived` and `tombstoned` BOTH terminal: its update trigger
#: aborts any state change out of either. So a conversation is archived or
#: tombstoned from `active` and from nowhere else -- an archived conversation
#: cannot later be tombstoned, which is a domain fact these commands state as
#: a clean conflict rather than discovering as an integrity abort mid-mutation.
_MESSAGE_CONVERSATION_TERMINAL: Final = (
    "the conversation has already been archived or deleted"
)


def _conversation_lifecycle(
    request: _ConversationLifecycle, *, command_name: str, state: str
) -> ChatCommand:
    """`ArchiveConversation` and `DeleteConversation`, which differ only in the
    terminal state they write and the instant column they stamp.

    Neither removes a row. 0029 forbids DELETE on the conversations table
    outright, so `DeleteConversation` is a tombstone -- the record stays and
    stops being addressable as a live conversation.

    As with the rename, every mutable column this command does not own is read
    and written back unchanged, and `graph_revision` is carried rather than
    bumped: archiving changes no graph fact.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        now = settlement.settled_at_us
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        if conversation is None:
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        if conversation.state == state:
            # Already there. Idempotent by replay through the seam's stored
            # outcome; a DIFFERENT command id asking again is a conflict, not a
            # silent success, because the caller believes it changed something.
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION_TERMINAL)
        if conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION_TERMINAL)
        writer.update_conversation(
            conversation_id=request.conversation_id,
            expected_graph_revision=conversation.graph_revision,
            graph_revision=conversation.graph_revision,
            latest_conversation_sequence=conversation.latest_conversation_sequence,
            state=state,
            title=conversation.title,
            title_source=conversation.title_source,
            default_branch_id=conversation.default_branch_id,
            archived_at_us=now if state == "archived" else conversation.archived_at_us,
            tombstoned_at_us=(
                now if state == "tombstoned" else conversation.tombstoned_at_us
            ),
            updated_at_us=now,
        )
        # R151.D14 (V1-3c): the Conversation's live voice sessions end with it.
        end_conversation_voice_sessions(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            at_us=now,
        )
        return _ack(command_name, request.command_id, request.conversation_id)

    return command


_MESSAGE_NOT_ASSISTANT: Final = (
    "the message this command names is not an assistant message of that conversation"
)
_MESSAGE_NO_PARENT: Final = (
    "the assistant message this command names has no user parent to regenerate under"
)
_MESSAGE_BRANCH_EXISTS: Final = "the branch this command would create already exists"


_MESSAGE_NOT_USER: Final = (
    "the message this command names is not a user message of that conversation"
)
_MESSAGE_SOURCE_HASH: Final = (
    "the message this command amends is not at the content this request expects"
)


def _commit_message_amendment(request: _MessageAmendment) -> ChatCommand:
    """`CommitMessageAmendment`: a SIBLING user message under the same parent.

    The same shape as a regeneration and for the same reason -- the original
    message and everything under it stays, and the amended version lives on
    its own branch -- but the derived id is the caller's, so the `amendment`
    derivation is written here rather than deferred to the executor.

    The new branch starts AT the amended message, with `fork_parent_message_id`
    naming the shared parent. That handles the root case without a special
    path: a conversation's first message has no parent, and the branch simply
    starts at the amendment.

    A generation job is opened on the new branch, because an amended question
    is a question: leaving it unanswered would make the amendment a silent
    edit rather than a new turn.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        now = settlement.settled_at_us
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        # ACTIVE ONLY. Every other command in this module has held this line
        # since the foundation -- `_submit`, enqueue, SaveDraft, the
        # attachment pair -- and these five shipped without it. 0029 does not
        # close the gap: its update trigger refuses only a state CHANGE out of
        # a terminal state, and these commands write `state` back unchanged,
        # so a tombstoned conversation could be renamed, re-pathed, amended or
        # REGENERATED -- the last two forking a branch and opening a paid
        # generation job against a conversation the user deleted.
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        source = read_message(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            message_id=request.source_message_id,
        )
        if source is None or source.role != "user":
            raise ChatAggregateConflict(_MESSAGE_NOT_USER)
        if (
            request.expected_source_content_hash is not None
            and source.content_hash != request.expected_source_content_hash
        ):
            raise ChatAggregateConflict(_MESSAGE_SOURCE_HASH)
        if (
            read_branch(
                writer.connection,
                workspace_id=writer.workspace_id,
                branch_id=request.new_branch_id,
            )
            is not None
        ):
            raise ChatAggregateConflict(_MESSAGE_BRANCH_EXISTS)

        sequence = conversation.latest_conversation_sequence + 1
        writer.update_conversation(
            conversation_id=request.conversation_id,
            expected_graph_revision=conversation.graph_revision,
            graph_revision=conversation.graph_revision,
            latest_conversation_sequence=sequence,
            state=conversation.state,
            title=conversation.title,
            title_source=conversation.title_source,
            default_branch_id=conversation.default_branch_id,
            archived_at_us=conversation.archived_at_us,
            tombstoned_at_us=conversation.tombstoned_at_us,
            updated_at_us=now,
        )
        writer.append_message(
            message_id=request.new_message_id,
            conversation_id=request.conversation_id,
            parent_message_id=source.parent_message_id,
            role="user",
            author_type="human",
            author_id=request.actor_id,
            conversation_sequence=sequence,
            schema_version=1,
            content_hash=request.content_hash,
            completion_status="complete",
            visibility="standard",
            created_on_branch_id=request.new_branch_id,
            created_at_us=now,
            committed_at_us=now,
        )
        for index, part in enumerate(request.parts):
            writer.append_message_part(
                part_id=f"{request.new_message_id}.p{index}",
                message_id=request.new_message_id,
                conversation_id=request.conversation_id,
                part_index=index,
                part_type=part.part_type,
                schema_version=1,
                visibility="standard",
                payload=part.payload,
                content_hash=part.content_hash,
                created_at_us=now,
                provenance="human",
            )
        # Appended AFTER the message, because 0029 keys a branch's initial head
        # to a real message row.
        writer.append_branch(
            branch_id=request.new_branch_id,
            conversation_id=request.conversation_id,
            origin_kind="message_amendment",
            initial_head_message_id=request.new_message_id,
            created_by_actor_id=request.actor_id,
            created_at_us=now,
            created_conversation_sequence=sequence,
            schema_version=1,
            created_from_branch_id=source.created_on_branch_id,
            fork_parent_message_id=source.parent_message_id,
            fork_source_message_id=request.source_message_id,
        )
        # The branch's first head event, as `SubmitMessage` writes one for the branch it
        # creates: without it the executor's assistant head event (version 2) is refused
        # as non-contiguous and the fork's job can never settle.
        writer.append_branch_head_event(
            event_id=f"{request.command_id}.head",
            conversation_id=request.conversation_id,
            branch_id=request.new_branch_id,
            head_version=1,
            previous_head_message_id=None,
            new_head_message_id=request.new_message_id,
            cause="branch_created",
            command_id=settlement.claim_id,
            graph_revision=conversation.graph_revision,
            conversation_sequence=sequence,
            actor_id=request.actor_id,
            occurred_at_us=now,
            schema_version=1,
        )
        writer.append_message_derivation(
            conversation_id=request.conversation_id,
            source_message_id=request.source_message_id,
            derived_message_id=request.new_message_id,
            derivation_kind="amendment",
            created_by_actor_id=request.actor_id,
            created_at_us=now,
        )
        generation_job_id = f"{request.command_id}.gen"
        writer.append_generation_job(
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            branch_id=request.new_branch_id,
            trigger_message_id=request.new_message_id,
            graph_revision_observed=conversation.graph_revision,
            idempotency_key=request.command_id,
            schema_version=1,
            created_at_us=now,
            updated_at_us=now,
            **_route_columns(request.provider_route),
        )
        writer.insert_generation_job_status_projection(
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            state="queued",
            updated_at_us=now,
        )
        # B2 D2: an amendment is its own submission, so it admits its own Run -- under this
        # command's claim and audit, in this command's transaction.
        admit_chat_generation(
            writer.connection,
            workspace_id=writer.workspace_id,
            claim_id=settlement.claim_id,
            audit_ref=settlement.audit_ref,
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            trigger_message_id=request.new_message_id,
            now_us=now,
        )
        return _ack(
            COMMIT_MESSAGE_AMENDMENT_COMMAND,
            request.command_id,
            request.conversation_id,
            result_ref=f"message:{request.new_message_id}",
        )

    return command


def _regenerate_response(request: _RegenerateResponse) -> ChatCommand:
    """`RegenerateResponse`: a SIBLING assistant message under the same user parent.

    The contract is explicit that the original assistant Message and its
    descendants REMAIN, so this forks rather than replaces. It opens a new
    branch whose head is the user parent and a generation job triggered by
    that parent; the assistant message itself is the executor's to write, as
    it is for an ordinary send.

    The `regeneration` derivation cannot be written here -- the derived
    message does not exist yet -- so the branch carries the provenance
    instead: `origin_kind='assistant_regeneration'` with
    `fork_source_message_id` naming the message being regenerated. The
    executor reads those back when it materialises the reply and writes the
    derivation then, which is the only point at which both ends of the
    relation exist.

    No conversation counter moves. The branch is new, the parent is already
    committed, and nothing is appended to the conversation here.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        now = settlement.settled_at_us
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        # ACTIVE ONLY. Every other command in this module has held this line
        # since the foundation -- `_submit`, enqueue, SaveDraft, the
        # attachment pair -- and these five shipped without it. 0029 does not
        # close the gap: its update trigger refuses only a state CHANGE out of
        # a terminal state, and these commands write `state` back unchanged,
        # so a tombstoned conversation could be renamed, re-pathed, amended or
        # REGENERATED -- the last two forking a branch and opening a paid
        # generation job against a conversation the user deleted.
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        source = read_message(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            message_id=request.source_message_id,
        )
        if source is None or source.role != "assistant":
            raise ChatAggregateConflict(_MESSAGE_NOT_ASSISTANT)
        parent_message_id = source.parent_message_id
        if parent_message_id is None:
            raise ChatAggregateConflict(_MESSAGE_NO_PARENT)
        # A turn that asked for memory or named records resolves them again under its
        # author's labels; only that author may start such a resolution.
        parent = read_message(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            message_id=parent_message_id,
        )
        parent_parts = read_message_parts(
            writer.connection, workspace_id=writer.workspace_id, message_id=parent_message_id
        )
        if parent is not None and parent.author_id != request.actor_id and any(
            part.part_type in (MEMORY_REQUEST_PART_TYPE, CONTEXT_REFERENCE_PART_TYPE)
            for part in parent_parts
        ):
            raise ChatAggregateConflict(_MESSAGE_MEMORY_AUTHOR)
        # The new job pins the named records as of now. A record superseded or withdrawn
        # since the turn was sent refuses the regeneration, rather than answering without
        # it while the turn still shows its chip.
        named = tuple(
            {"referenceId": item["referenceId"], "sourceRevision": item["sourceRevision"]}
            for part in parent_parts
            if part.part_type == CONTEXT_REFERENCE_PART_TYPE and part.visibility == "standard"
            for item in part.payload["references"]
        )
        if named:
            _resolve_context_references(
                writer, principal_id=request.actor_id, now=now, references=named
            )
        if (
            read_branch(
                writer.connection,
                workspace_id=writer.workspace_id,
                branch_id=request.new_branch_id,
            )
            is not None
        ):
            raise ChatAggregateConflict(_MESSAGE_BRANCH_EXISTS)

        writer.append_branch(
            branch_id=request.new_branch_id,
            conversation_id=request.conversation_id,
            origin_kind="assistant_regeneration",
            initial_head_message_id=parent_message_id,
            created_by_actor_id=request.actor_id,
            created_at_us=now,
            created_conversation_sequence=conversation.latest_conversation_sequence,
            schema_version=1,
            created_from_branch_id=source.created_on_branch_id,
            fork_parent_message_id=parent_message_id,
            # Read back by the executor to write the `regeneration` derivation
            # once the new assistant message exists.
            fork_source_message_id=request.source_message_id,
        )
        # The branch's first head event, as `SubmitMessage` writes one for the branch it
        # creates: without it the executor's assistant head event (version 2) is refused
        # as non-contiguous and the fork's job can never settle.
        writer.append_branch_head_event(
            event_id=f"{request.command_id}.head",
            conversation_id=request.conversation_id,
            branch_id=request.new_branch_id,
            head_version=1,
            previous_head_message_id=None,
            new_head_message_id=parent_message_id,
            cause="branch_created",
            command_id=settlement.claim_id,
            graph_revision=conversation.graph_revision,
            conversation_sequence=conversation.latest_conversation_sequence,
            actor_id=request.actor_id,
            occurred_at_us=now,
            schema_version=1,
        )
        generation_job_id = f"{request.command_id}.gen"
        writer.append_generation_job(
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            branch_id=request.new_branch_id,
            trigger_message_id=parent_message_id,
            graph_revision_observed=conversation.graph_revision,
            idempotency_key=request.command_id,
            schema_version=1,
            created_at_us=now,
            updated_at_us=now,
            **_route_columns(request.provider_route),
        )
        writer.insert_generation_job_status_projection(
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            state="queued",
            updated_at_us=now,
        )
        # B2 D2: a regeneration is a separately admitted output branch, so it creates a new
        # Run -- one per submission, never one per retry of an existing Run.
        admit_chat_generation(
            writer.connection,
            workspace_id=writer.workspace_id,
            claim_id=settlement.claim_id,
            audit_ref=settlement.audit_ref,
            generation_job_id=generation_job_id,
            conversation_id=request.conversation_id,
            trigger_message_id=parent_message_id,
            now_us=now,
        )
        return _ack(
            REGENERATE_RESPONSE_COMMAND,
            request.command_id,
            request.conversation_id,
            result_ref=f"generation:{generation_job_id}",
        )

    return command


def _select_conversation_path(request: _ConversationPath) -> ChatCommand:
    """`SelectConversationPath`: the ACTOR's own active branch.

    View state, not a conversation fact. It is per actor and per device, so it
    touches no column any other actor reads and bumps no graph revision --
    which is exactly why this is a different command from
    `SetDefaultConversationPath` and why the two must not be collapsed.

    The branch is proved to belong to this conversation first. Writing an
    `active_branch_id` that names nothing, or names another conversation's
    branch, would leave the actor pointed at a path that cannot be read back.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        now = settlement.settled_at_us
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        # ACTIVE ONLY. Every other command in this module has held this line
        # since the foundation -- `_submit`, enqueue, SaveDraft, the
        # attachment pair -- and these five shipped without it. 0029 does not
        # close the gap: its update trigger refuses only a state CHANGE out of
        # a terminal state, and these commands write `state` back unchanged,
        # so a tombstoned conversation could be renamed, re-pathed, amended or
        # REGENERATED -- the last two forking a branch and opening a paid
        # generation job against a conversation the user deleted.
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        # Branches are addressed by id alone within a workspace, so belonging
        # to THIS conversation is a separate check -- and the one that stops a
        # caller selecting another conversation's branch.
        branch = read_branch(
            writer.connection,
            workspace_id=writer.workspace_id,
            branch_id=request.branch_id,
        )
        # OPEN, not merely existing, matching `_submit`'s continuation path.
        #
        # DEFENCE IN DEPTH, not a live fix: nothing can close a branch today.
        # No command does it and `ChatWriter` has no branch-state mutator at
        # all -- only `append_branch` and `update_branch_head` -- so `state`
        # is `open` for every branch this build can produce. The guard is here
        # because the consequence if that changes is severe and silent: a
        # conversation whose default names a closed branch refuses every later
        # send that follows it, cannot fall back to the branchless first-send
        # path because `default_branch_id` is set, and cannot be repaired,
        # since `SetDefaultConversationPath` requires a branchId and nothing
        # clears it to NULL. Cheap now, unfixable later. Deliberately
        # untested: a test would have to forge a state the system cannot
        # reach.
        if (
            branch is None
            or branch.conversation_id != request.conversation_id
            or branch.state != "open"
        ):
            raise ChatAggregateConflict(_MESSAGE_BRANCH)
        existing = read_actor_view_state(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
        )
        if existing is None:
            writer.insert_view_state(
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                active_branch_id=request.branch_id,
                last_seen_graph_revision=conversation.graph_revision,
                schema_version=1,
                updated_at_us=now,
            )
        else:
            writer.update_view_state(
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                expected_version=existing.version,
                active_branch_id=request.branch_id,
                last_seen_graph_revision=conversation.graph_revision,
                updated_at_us=now,
                focused_message_id=existing.focused_message_id,
            )
        return _ack(
            SELECT_CONVERSATION_PATH_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


def _set_default_conversation_path(request: _ConversationPath) -> ChatCommand:
    """`SetDefaultConversationPath`: the CONVERSATION's default branch.

    A conversation fact every actor sees, where the select above is one
    actor's own view. Same read-and-write-back discipline as the rename, and
    the same carried `graph_revision`: choosing a default changes no graph.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        # ACTIVE ONLY. Every other command in this module has held this line
        # since the foundation -- `_submit`, enqueue, SaveDraft, the
        # attachment pair -- and these five shipped without it. 0029 does not
        # close the gap: its update trigger refuses only a state CHANGE out of
        # a terminal state, and these commands write `state` back unchanged,
        # so a tombstoned conversation could be renamed, re-pathed, amended or
        # REGENERATED -- the last two forking a branch and opening a paid
        # generation job against a conversation the user deleted.
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        # Branches are addressed by id alone within a workspace, so belonging
        # to THIS conversation is a separate check -- and the one that stops a
        # caller selecting another conversation's branch.
        branch = read_branch(
            writer.connection,
            workspace_id=writer.workspace_id,
            branch_id=request.branch_id,
        )
        # OPEN, not merely existing, matching `_submit`'s continuation path.
        #
        # DEFENCE IN DEPTH, not a live fix: nothing can close a branch today.
        # No command does it and `ChatWriter` has no branch-state mutator at
        # all -- only `append_branch` and `update_branch_head` -- so `state`
        # is `open` for every branch this build can produce. The guard is here
        # because the consequence if that changes is severe and silent: a
        # conversation whose default names a closed branch refuses every later
        # send that follows it, cannot fall back to the branchless first-send
        # path because `default_branch_id` is set, and cannot be repaired,
        # since `SetDefaultConversationPath` requires a branchId and nothing
        # clears it to NULL. Cheap now, unfixable later. Deliberately
        # untested: a test would have to forge a state the system cannot
        # reach.
        if (
            branch is None
            or branch.conversation_id != request.conversation_id
            or branch.state != "open"
        ):
            raise ChatAggregateConflict(_MESSAGE_BRANCH)
        writer.update_conversation(
            conversation_id=request.conversation_id,
            expected_graph_revision=conversation.graph_revision,
            graph_revision=conversation.graph_revision,
            latest_conversation_sequence=conversation.latest_conversation_sequence,
            state=conversation.state,
            title=conversation.title,
            title_source=conversation.title_source,
            default_branch_id=request.branch_id,
            archived_at_us=conversation.archived_at_us,
            tombstoned_at_us=conversation.tombstoned_at_us,
            updated_at_us=settlement.settled_at_us,
        )
        return _ack(
            SET_DEFAULT_CONVERSATION_PATH_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


def _create_conversation(request: _CreateConversation) -> ChatCommand:
    """One decoded `CreateConversationRequest`, as the command the seam runs.

    One conversation row, and deliberately nothing else -- no branch, no message, no
    view state, no queued submission, no generation job, and no transactional outbox
    row either. REF-042 §9.1 gives a new Conversation no branch until its first
    committed user Message, so a synthetic root message or an empty branch invented
    here would be a durable fabrication -- and the branchless first `SubmitMessage`
    above is what closes the gap honestly. The outbox carries *committed graph* facts
    that a delivery worker republishes to live subscribers, and an empty conversation
    has produced none: the first send is the first thing there is to announce.

    The conversation identity is derived from the caller's own `commandId`, the same
    way every other identity this module writes is, so an honest replay answers from
    the seam's stored outcome and a `commandId` reused under a *different* idempotency
    key finds its conversation already there and refuses.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        now = settlement.settled_at_us
        conversation_id = f"{request.command_id}.conv"
        if (
            read_conversation(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=conversation_id,
            )
            is not None
        ):
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION_EXISTS)
        writer.append_conversation(
            conversation_id=conversation_id,
            state="active",
            graph_revision=_INITIAL_GRAPH_REVISION,
            latest_conversation_sequence=_INITIAL_CONVERSATION_SEQUENCE,
            schema_version=1,
            created_by_actor_id=request.actor_id,
            created_at_us=now,
            updated_at_us=now,
            title=request.title,
            title_source=None if request.title is None else "user",
        )
        return _ack(
            CREATE_CONVERSATION_COMMAND,
            request.command_id,
            conversation_id,
            # The empty authoritative state, stated rather than fabricated: the caller's
            # next command -- the branchless first `SubmitMessage` -- expects exactly the
            # counters this command just wrote, and `chat.snapshot` still answers
            # `not_found` for a conversation that has appended nothing.
            conversation_authority=ChatConversationExpectation(
                conversation_id=conversation_id,
                graph_revision=_INITIAL_GRAPH_REVISION,
                latest_conversation_sequence=_INITIAL_CONVERSATION_SEQUENCE,
            ),
        )

    return command


def _enqueue_message(
    request: _EnqueueMessage, blobs_root: Path | None = None
) -> ChatCommand:
    """One decoded `EnqueueMessageRequest`, as the command the seam runs.

    Writes exactly one queued-submission row and its queue-order projection, and
    nothing else: no Message, MessagePart, GenerationJob, GenerationEvent, Attempt,
    provider invocation or Chat outbox generation event (W5 GB-05). A queued row
    from this command is not generation-executable -- `execute_next`
    (`service/chat_generation_executor.py`) only ever selects a row with a matching
    generation job already committed, and this command commits none -- until a
    later `SubmitMessage.fromQueuedSubmissionId` drains it.

    The queued submission id is derived from this command's own `commandId`, the
    same bounded deterministic convention `SubmitMessage` derives one from its own
    id with, so a replay under the same `commandId` answers from the seam's stored
    outcome and a `commandId` reused under a different idempotency key finds its
    row already there and refuses.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        now = settlement.settled_at_us
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        branch = read_branch(
            writer.connection,
            workspace_id=writer.workspace_id,
            branch_id=request.branch_id,
        )
        if (
            branch is None
            or branch.conversation_id != request.conversation_id
            or branch.state != "open"
        ):
            raise ChatAggregateConflict(_MESSAGE_BRANCH)
        pinned = _admit_attachments(
            writer,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            references=request.attachment_references,
            blobs_root=blobs_root,
        )
        # Resolved at the enqueue instant so a dead reference fails fast; only the pin
        # is stored, and the drain resolves it again at its own instant.
        if request.context_references:
            _resolve_context_references(
                writer,
                principal_id=request.actor_id,
                now=now,
                references=request.context_references,
            )

        queued_submission_id = f"{request.command_id}.sub"
        queue_sequence = _next_queue_sequence(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        writer.append_queued_submission(
            queued_submission_id=queued_submission_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            queue_sequence=queue_sequence,
            branch_id=request.branch_id,
            editable_parts=tuple(_editable_part_wire(part) for part in request.parts),
            references=(
                *_attachment_entries(pinned),
                *(context_queue_entry(item) for item in request.context_references),
            ),
            idempotency_key=request.command_id,
            created_at_us=now,
            updated_at_us=now,
            **_route_columns(request.provider_route),
        )
        writer.insert_queue_order_projection(
            queued_submission_id=queued_submission_id,
            conversation_id=request.conversation_id,
            queue_position=queue_sequence,
            updated_by_actor_id=request.actor_id,
            updated_at_us=now,
        )
        return _ack(
            ENQUEUE_MESSAGE_COMMAND,
            request.command_id,
            request.conversation_id,
            result_ref=f"{_QUEUED_SUBMISSION_RESULT_REF_PREFIX}{queued_submission_id}",
            draft_consumption=_consume_draft(
                writer,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                consumption=request.consumes_draft,
                now_us=settlement.settled_at_us,
            ),
        )

    return command


def _update_queued_submission(request: _UpdateQueuedSubmission) -> ChatCommand:
    """One decoded `UpdateQueuedSubmissionRequest`, as the command the seam runs.

    CAS-updates only `editableParts` and the submission's `version`; identity,
    order, branch, idempotency key and every other field this row carries are
    untouched (`storage.chat.ChatWriter.update_queued_submission_content`). Only a
    row this same workspace/conversation/actor still holds `queued` -- not yet
    claimed for generation -- is eligible; a claimed, submitted, cancelled or
    missing row, or a stale `expectedVersion`, is the same governed conflict with no
    write, so a caller cannot distinguish "wrong version" from "already claimed"
    and race a claim it cannot see.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        submission = read_queued_submission(
            writer.connection,
            workspace_id=writer.workspace_id,
            queued_submission_id=request.queued_submission_id,
        )
        if (
            submission is None
            or submission.conversation_id != request.conversation_id
            or submission.actor_id != request.actor_id
            or submission.state != "queued"
        ):
            raise ChatAggregateConflict(_MESSAGE_QUEUE_CONTENT)
        try:
            writer.update_queued_submission_content(
                queued_submission_id=request.queued_submission_id,
                expected_version=request.expected_version,
                editable_parts=tuple(
                    _editable_part_wire(part) for part in request.parts
                ),
                updated_at_us=settlement.settled_at_us,
            )
        except StaleVersion as error:
            raise ChatAggregateConflict(_MESSAGE_QUEUE_CONTENT) from error
        return _ack(
            UPDATE_QUEUED_SUBMISSION_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


def _reorder_queued_submission(request: _ReorderQueuedSubmission) -> ChatCommand:
    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        submission = read_queued_submission(
            writer.connection,
            workspace_id=writer.workspace_id,
            queued_submission_id=request.queued_submission_id,
        )
        projection = read_queue_order_projection(
            writer.connection,
            workspace_id=writer.workspace_id,
            queued_submission_id=request.queued_submission_id,
        )
        if (
            submission is None
            or projection is None
            or submission.conversation_id != request.conversation_id
            or projection.conversation_id != request.conversation_id
            or submission.actor_id != request.actor_id
            or submission.state != "queued"
        ):
            raise ChatAggregateConflict("the queued submission is not reorderable")
        try:
            _move_queue_projection(
                writer,
                queued_submission_id=request.queued_submission_id,
                expected_version=request.expected_version,
                target_position=request.target_position,
                actor_id=request.actor_id,
                now_us=settlement.settled_at_us,
            )
        except StaleVersion as error:
            raise ChatAggregateConflict(
                "the queued submission order version moved"
            ) from error
        return _ack(
            REORDER_QUEUED_SUBMISSION_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


def _move_queue_projection(
    writer: ChatWriter,
    *,
    queued_submission_id: str,
    expected_version: int,
    target_position: int,
    actor_id: str,
    now_us: int,
) -> None:
    """Move one queue row to `target_position`, touching only the caller's own
    active queue.

    `_reorder_queued_submission` has already proved the moving row is
    `actor_id`'s own and `queued`; this function additionally proves that about
    every row it *shifts*. A conversation's `omnivia_chat_queue_order_projection`
    keeps a position for a cancelled, submitted or another actor's row exactly as
    long as that row keeps existing (0029 never deletes it), so reading every
    conversation row and shifting whichever ones are in the way -- the previous
    behaviour -- could move or reveal one of those. Only `actor_id`'s own active
    rows (`read_active_queue_for_actor`) are candidates to shift; a `target_position`
    occupied by anything else is a position outside the caller's mutable queue and
    fails closed rather than moving into it or exposing that it is occupied. The
    same is true of every position strictly *between* the row's own position and
    `target_position`: moving between two of the caller's own positions can still
    cross an outsider-held one in between, and shifting a caller's own row onto
    that position would collide with the outsider's unique position rather than
    fail this governed conflict, so every intermediate occupied position is proved
    the caller's own before any write.
    """
    projection = read_queue_order_projection(
        writer.connection,
        workspace_id=writer.workspace_id,
        queued_submission_id=queued_submission_id,
    )
    if projection is None:
        raise StaleVersion("queue order projection is missing")
    if projection.version != expected_version:
        raise StaleVersion("queue order projection version moved")
    if projection.queue_position == target_position:
        writer.update_queue_order_projection(
            queued_submission_id=queued_submission_id,
            expected_version=expected_version,
            queue_position=target_position,
            updated_by_actor_id=actor_id,
            updated_at_us=now_us,
        )
        return

    all_rows = read_queue_order_for_conversation(
        writer.connection,
        workspace_id=writer.workspace_id,
        conversation_id=projection.conversation_id,
    )
    occupied_by_anyone = {row.queue_position for row in all_rows}
    if target_position not in occupied_by_anyone:
        writer.update_queue_order_projection(
            queued_submission_id=queued_submission_id,
            expected_version=expected_version,
            queue_position=target_position,
            updated_by_actor_id=actor_id,
            updated_at_us=now_us,
        )
        return

    own_entries = read_active_queue_for_actor(
        writer.connection,
        workspace_id=writer.workspace_id,
        conversation_id=projection.conversation_id,
        actor_id=actor_id,
        # The contract's own queue-position ceiling (`ReorderQueuedSubmission
        # .targetPosition`'s maximum, mirrored below in `free_position`'s bound),
        # not the snapshot's 200-row presentation limit: this internal read must
        # see every one of the caller's own active rows, never a page of them, or
        # the interval check below could wrongly fail closed on a real own row it
        # never saw.
        limit=100_000,
    )
    rows = [entry.order for entry in own_entries]
    own_positions = {row.queue_position for row in rows}
    if target_position not in own_positions:
        # Occupied, but not by one of the caller's own active rows: another
        # actor's row or a terminal (cancelled/submitted) one still holding its
        # position. Fail closed rather than revealing or displacing it.
        raise ChatAggregateConflict("the requested queue position is not available")

    old_position = projection.queue_position
    movement_lo, movement_hi = sorted((old_position, target_position))
    for position in occupied_by_anyone:
        # `old_position` and `target_position` are already proved the caller's own
        # above; every OTHER occupied position the shift below would cross must be
        # too, or shifting a caller's own row through it would land that row on
        # another actor's or a terminal row's unique position -- surfacing as a raw
        # storage constraint violation rather than this governed refusal. Checked
        # before any write, so a violation here leaves the queue untouched.
        if movement_lo < position < movement_hi and position not in own_positions:
            raise ChatAggregateConflict(
                "the requested reorder would cross another actor's queue position"
            )

    free_position = max(occupied_by_anyone) + 1
    if free_position > 100_000:
        raise ChatAggregateConflict(
            "the queued submission order has no temporary position"
        )

    moving_expected = expected_version
    writer.update_queue_order_projection(
        queued_submission_id=queued_submission_id,
        expected_version=moving_expected,
        queue_position=free_position,
        updated_by_actor_id=actor_id,
        updated_at_us=now_us,
    )
    moving_expected += 1

    if target_position < old_position:
        shifted = sorted(
            (
                row
                for row in rows
                if target_position <= row.queue_position < old_position
            ),
            key=lambda row: row.queue_position,
            reverse=True,
        )
        delta = 1
    else:
        shifted = sorted(
            (
                row
                for row in rows
                if old_position < row.queue_position <= target_position
            ),
            key=lambda row: row.queue_position,
        )
        delta = -1
    for row in shifted:
        writer.update_queue_order_projection(
            queued_submission_id=row.queued_submission_id,
            expected_version=row.version,
            queue_position=row.queue_position + delta,
            updated_by_actor_id=actor_id,
            updated_at_us=now_us,
        )

    writer.update_queue_order_projection(
        queued_submission_id=queued_submission_id,
        expected_version=moving_expected,
        queue_position=target_position,
        updated_by_actor_id=actor_id,
        updated_at_us=now_us,
    )


def _cancel_queued_submission(request: _CancelQueuedSubmission) -> ChatCommand:
    """Cancel a waiting row, or say it was already dispatched and name its job.

    A row stays `queued` from the commit that opens its job until a worker claims
    it, and cancelling it in that window would strand a job no claim can reach (the
    claim needs the row `queued`). So once dispatch has won -- the row has its own
    job, or a claim already submitted it -- the cancel writes nothing and settles as
    `status: "conflict"` with `resultRef: "generation:<job id>"`, the job whose
    truthful outcome the caller then reads. A row this actor cannot cancel for any
    other reason (unknown, foreign, already cancelled) stays the plain conflict.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        submission = read_queued_submission(
            writer.connection,
            workspace_id=writer.workspace_id,
            queued_submission_id=request.queued_submission_id,
        )
        if (
            submission is None
            or submission.conversation_id != request.conversation_id
            or submission.actor_id != request.actor_id
        ):
            raise ChatAggregateConflict("the queued submission is not cancellable")
        dispatched = (
            submission.submitted_generation_job_id
            if submission.state == "submitted"
            else _queued_row_job_id(writer.connection, submission)
            if submission.state in ("queued", "claimed")
            else None
        )
        if dispatched is not None:
            return _ack(
                CANCEL_QUEUED_SUBMISSION_COMMAND,
                request.command_id,
                request.conversation_id,
                status="conflict",
                result_ref=f"generation:{dispatched}",
            )
        if submission.state != "queued":
            raise ChatAggregateConflict("the queued submission is not cancellable")
        writer.update_queued_submission(
            queued_submission_id=request.queued_submission_id,
            expected_version=submission.version,
            state="cancelled",
            updated_at_us=settlement.settled_at_us,
        )
        return _ack(
            CANCEL_QUEUED_SUBMISSION_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


def _resume_queue(request: _ResumeQueue) -> ChatCommand:
    """Let a paused path's queue advance again (R151.D3).

    States the pause revision the caller saw (`expectedPauseRevision`, the snapshot's
    `queuePause.pauseRevision`). Every new pause or re-pause on the path takes the next
    revision, so a pause set after that view -- a newer answer, or the same answer
    failing again -- is not lifted unseen: that, an unpaused path, and a branch or
    conversation that is not this one (or not active) are the same governed conflict.
    Closes every open pause on the path and nothing else -- it drains nothing, retries
    nothing and leaves the failed answer's own Retry where it was.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        branch = read_branch(
            writer.connection, workspace_id=writer.workspace_id, branch_id=request.branch_id
        )
        pause = (
            None
            if conversation is None
            or conversation.state != "active"
            or branch is None
            or branch.conversation_id != request.conversation_id
            else read_queue_pause(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
                branch_id=request.branch_id,
            )
        )
        if pause is None or pause.pause_sequence != request.expected_pause_revision:
            raise ChatAggregateConflict(_MESSAGE_QUEUE_NOT_PAUSED)
        writer.resume_queue(
            conversation_id=request.conversation_id,
            branch_id=request.branch_id,
            resumed_at_us=settlement.settled_at_us,
        )
        return _ack(RESUME_QUEUE_COMMAND, request.command_id, request.conversation_id)

    return command


def _stop_generation(request: _StopGeneration) -> ChatCommand:
    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        job = read_generation_job(
            writer.connection,
            workspace_id=writer.workspace_id,
            generation_job_id=request.job_id,
        )
        if job is None or job.conversation_id != request.conversation_id:
            raise ChatAggregateConflict("the generation job is not running")
        status = read_generation_job_status_projection(
            writer.connection,
            workspace_id=writer.workspace_id,
            generation_job_id=request.job_id,
        )
        now = settlement.settled_at_us
        if (
            status is not None
            and status.conversation_id == request.conversation_id
            and status.state == "retryable"
            and status.current_attempt_id is not None
        ):
            # A retryable failure has not ended the Generation -- a retry would continue it
            # under the same Run -- so until this stop, nothing could end it, and its Run
            # stayed active for ever. Stopping it is that end: the failed attempt and its
            # turn already settled, so only the Generation and its Run end here.
            settle_terminal_attempt(
                writer.connection,
                writer,
                generation_job_id=request.job_id,
                generation_attempt_id=status.current_attempt_id,
                terminal_state="cancelled",
                now_us=now,
            )
            writer.update_generation_job_status_projection(
                generation_job_id=request.job_id,
                expected_version=status.version,
                state="cancelled",
                current_attempt_id=status.current_attempt_id,
                sanitized_error_code="cancelled",
                updated_at_us=now,
                finished_at_us=now,
            )
            return _ack(
                STOP_GENERATION_COMMAND, request.command_id, request.conversation_id
            )
        if (
            status is None
            or status.conversation_id != request.conversation_id
            or status.state != "running"
            or status.current_attempt_id is None
        ):
            raise ChatAggregateConflict(
                "the generation job has no running status projection"
            )
        # The status projection names the running attempt, as it does for the executor's own
        # terminal path. The job row speaks for attempt one only: a retry runs under a row
        # 0029 froze at its first terminal state (`failed`), so a stop that required that
        # row to read `running` could stop no retry, and its status read `running` for ever.
        attempt_id = status.current_attempt_id
        job_row_runs = job.state == "running"
        if (job_row_runs and job.current_attempt_id != attempt_id) or (
            not job_row_runs and job.state != "failed"
        ):
            raise ChatAggregateConflict("the generation job is not running")
        events = read_generation_events(
            writer.connection,
            workspace_id=writer.workspace_id,
            generation_job_id=request.job_id,
        )
        if any(
            event.generation_attempt_id == attempt_id
            and event.event_type
            in {
                "chat.generation.succeeded",
                "chat.generation.failed",
                "chat.generation.cancelled",
            }
            for event in events
        ):
            raise ChatAggregateConflict("the generation job is already terminal")
        # The next position in the job's own event stream (0029 holds it contiguous); a
        # frozen job row's `last_event_sequence` stopped where attempt one ended.
        sequence = max((event.generation_event_sequence for event in events), default=0) + 1
        writer.append_generation_event(
            event_id=_generation_event_id(request.job_id, sequence),
            conversation_id=job.conversation_id,
            branch_id=job.branch_id,
            generation_job_id=request.job_id,
            generation_attempt_id=attempt_id,
            event_type="chat.generation.cancelled",
            generation_event_sequence=sequence,
            trigger_message_id=job.trigger_message_id,
            result_message_id=None,
            provider_event_id=None,
            cursor=_generation_cursor(request.job_id, sequence),
            payload={"finishReason": "cancelled", "stoppedByActorId": request.actor_id},
            occurred_at_us=now,
            schema_version=1,
        )
        writer.append_generation_attempt_outcome(
            conversation_id=job.conversation_id,
            generation_job_id=request.job_id,
            generation_attempt_id=attempt_id,
            terminal_state="cancelled",
            retryable=False,
            sanitized_error_code="cancelled",
            occurred_at_us=now,
        )
        # A stop is a terminal fact like any other, so the attempt records its own end and
        # its turn settles here rather than staying `running` forever.
        settle_terminal_attempt(
            writer.connection,
            writer,
            generation_job_id=request.job_id,
            generation_attempt_id=attempt_id,
            terminal_state="cancelled",
            now_us=now,
        )
        if job_row_runs:
            writer.update_generation_job(
                generation_job_id=request.job_id,
                expected_state=job.state,
                expected_lease_epoch=job.lease_epoch,
                state="cancelled",
                lease_epoch=job.lease_epoch,
                current_attempt_id=job.current_attempt_id,
                last_event_sequence=sequence,
                sanitized_error_code="cancelled",
                updated_at_us=now,
                started_at_us=job.started_at_us,
                finished_at_us=now,
            )
        writer.update_generation_job_status_projection(
            generation_job_id=request.job_id,
            expected_version=status.version,
            state="cancelled",
            current_attempt_id=attempt_id,
            sanitized_error_code="cancelled",
            updated_at_us=now,
            finished_at_us=now,
        )
        return _ack(
            STOP_GENERATION_COMMAND, request.command_id, request.conversation_id
        )

    return command


def _retry_generation(request: _RetryGeneration) -> ChatCommand:
    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        job = read_generation_job(
            writer.connection,
            workspace_id=writer.workspace_id,
            generation_job_id=request.job_id,
        )
        status = read_generation_job_status_projection(
            writer.connection,
            workspace_id=writer.workspace_id,
            generation_job_id=request.job_id,
        )
        if (
            job is None
            or status is None
            or job.conversation_id != request.conversation_id
            or status.conversation_id != request.conversation_id
            or status.state != "retryable"
            or status.current_attempt_id is None
        ):
            raise ChatAggregateConflict("the generation job is not retryable")

        previous = read_generation_attempt_outcome(
            writer.connection,
            workspace_id=writer.workspace_id,
            generation_attempt_id=status.current_attempt_id,
        )
        if (
            previous is None
            or previous.generation_job_id != request.job_id
            or previous.terminal_state != "failed"
            or not previous.retryable
        ):
            raise ChatAggregateConflict("the generation attempt is not retryable")

        attempts = read_generation_attempts(
            writer.connection,
            workspace_id=writer.workspace_id,
            generation_job_id=request.job_id,
        )
        next_attempt_number = (
            max((attempt.attempt_number for attempt in attempts), default=0) + 1
        )
        if next_attempt_number > MAX_GENERATION_ATTEMPTS:
            raise ChatAggregateConflict("the generation job has no attempts left")
        generation_attempt_id = retry_generation_attempt_id(
            request.command_id, request.job_id
        )
        if any(
            attempt.generation_attempt_id == generation_attempt_id
            for attempt in attempts
        ):
            raise ChatAggregateConflict("the retry command already opened an attempt")
        now = settlement.settled_at_us
        writer.append_generation_attempt(
            generation_attempt_id=generation_attempt_id,
            conversation_id=job.conversation_id,
            generation_job_id=request.job_id,
            attempt_number=next_attempt_number,
            retry_of_attempt_id=status.current_attempt_id,
            state="running",
            schema_version=1,
            started_at_us=now,
        )
        writer.update_generation_job_status_projection(
            generation_job_id=request.job_id,
            expected_version=status.version,
            state="running",
            current_attempt_id=generation_attempt_id,
            updated_at_us=now,
        )
        return _ack(
            RETRY_GENERATION_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


# --- C5A: the durable draft commands -------------------------------------------------


_DRAFT_MODES: Final = frozenset({"normal", "edit_message", "reuse_message"})
_SAVE_DRAFT_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "draftId",
        "mode",
        "sourceMessageId",
        "text",
        "attachmentReferences",
        "contextReferences",
        "targetReference",
        "expectedVersion",
    }
)
_DISCARD_DRAFT_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "draftId",
        "expectedVersion",
    }
)
#: `draft:<id>` names the draft row a `SaveDraft` just wrote or advanced, the same
#: opaque resultRef convention `queued-submission:<id>` established for `EnqueueMessage`:
#: identity only, so a caller can address what it wrote without a read-back operation
#: this build does not yet serve. The row's `version` is not echoed here -- the frozen
#: `CommandResultEnvelope` has nowhere to carry the typed `DraftSavedResult` record --
#: and the caller's own CAS expectation (`expectedVersion`) is what proves staleness.
_DRAFT_RESULT_REF_PREFIX: Final = "draft:"
#: 0029's own bound on `omnivia_chat_drafts.text_content`, in bytes. The schema's
#: `maxLength` counts characters; this is the honest check a 262144-character astral
#: string would otherwise fail only once it reached the INSERT.
_MAX_DRAFT_TEXT_BYTES: Final = 262_144


@dataclass(frozen=True, slots=True)
class _SaveDraft:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    draft_id: str | None
    mode: str
    source_message_id: str | None
    text: str
    attachment_references: tuple[Any, ...]
    context_references: tuple[Any, ...]
    target: Mapping[str, Any] | None
    expected_version: int | None


@dataclass(frozen=True, slots=True)
class _DiscardDraft:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    draft_id: str
    expected_version: int


def _decode_save_draft(command: Mapping[str, Any]) -> _SaveDraft:
    """Decode one `SaveDraftRequest`, or refuse it as an invalid request.

    Held to `commands.schema.json#/$defs/SaveDraftRequest` field by field, including
    its closed field set, the same way `_decode` holds a `SubmitMessageRequest`. The
    mode/source pairing mirrors the 0029 draft table's own CHECKs, so a document that
    would be refused at the INSERT is refused here instead, before any grant.
    """
    unknown = sorted(set(command) - _SAVE_DRAFT_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error

    mode = command.get("mode")
    if mode not in _DRAFT_MODES:
        raise _invalid("mode", "is not a governed composer draft mode")
    source_message_id = None
    if mode == "normal":
        if "sourceMessageId" in command:
            raise _invalid(
                "sourceMessageId", "is forbidden for a draft in the normal mode"
            )
    elif "sourceMessageId" not in command:
        raise _invalid(
            "sourceMessageId",
            "is required whenever the draft's mode is edit_message or reuse_message",
        )
    else:
        source_message_id = _identifier(command, "sourceMessageId")

    text = command.get("text")
    if (
        not isinstance(text, str)
        or len(text) > _MAX_DRAFT_TEXT_BYTES
        or len(text.encode("utf-8")) > _MAX_DRAFT_TEXT_BYTES
    ):
        raise _invalid("text", "is not a draft's composition text")

    attachments = _array(
        command, "attachmentReferences", max_items=_MAX_REFERENCE_COUNT
    )
    contexts = _array(command, "contextReferences", max_items=_MAX_REFERENCE_COUNT)
    for index, item in enumerate(attachments):
        _reference(item, f"attachmentReferences[{index}]")
    if len({item["referenceId"] for item in attachments}) != len(attachments):
        raise _invalid(
            "attachmentReferences", "names the same reference more than once"
        )
    for index, item in enumerate(contexts):
        _reference(item, f"contextReferences[{index}]")

    target = None
    if "targetReference" in command:
        _target_reference(command["targetReference"])
        target = command["targetReference"]

    expected_version: int | None = None
    if "expectedVersion" in command:
        expected_version = command.get("expectedVersion")
        if (
            not isinstance(expected_version, int)
            or isinstance(expected_version, bool)
            or expected_version < 1
            or expected_version > _MAX_SAFE_INTEGER
        ):
            raise _invalid("expectedVersion", "is not a draft version")

    return _SaveDraft(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        draft_id=(
            None if "draftId" not in command else _identifier(command, "draftId")
        ),
        mode=mode,
        source_message_id=source_message_id,
        text=text,
        attachment_references=tuple(attachments),
        context_references=tuple(contexts),
        target=target,
        expected_version=expected_version,
    )


def _decode_discard_draft(command: Mapping[str, Any]) -> _DiscardDraft:
    unknown = sorted(set(command) - _DISCARD_DRAFT_FIELDS)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _DiscardDraft(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        draft_id=_identifier(command, "draftId"),
        expected_version=_positive_integer(command, "expectedVersion"),
    )


def _draft_conflict(command_name: str, request_command_id: str, conversation_id: str, draft: Draft) -> Mapping[str, Any]:
    """A draft CAS refusal that names the row it lost to (R151.D2).

    Settled, writing nothing, as `status: "conflict"` with `resultRef: "draft:<id>"`
    and `currentVersion`: the occupant's identity and version, so the caller can show
    or merge the draft another window or device saved instead of overwriting it.
    """
    return _ack(
        command_name,
        request_command_id,
        conversation_id,
        status="conflict",
        result_ref=f"{_DRAFT_RESULT_REF_PREFIX}{draft.draft_id}",
        current_version=draft.version,
    )


def _save_draft(request: _SaveDraft, blobs_root: Path | None) -> ChatCommand:
    """One decoded `SaveDraftRequest`, as the command the mutation seam runs.

    Writes or advances exactly one `omnivia_chat_drafts` row and nothing else: no
    Message, no branch, no graph counter, no generation job, no outbox row -- a
    draft is composition state, not a conversation fact, so a save the snapshot
    never announced is exactly a draft the caller reads back through its own slot
    (the ComposerDraft read-back operation is a later packet's; the caller's CAS
    expectation is the staleness guard either way).

    **The composer slot decides the write's shape.** 0029 keeps one draft per
    `(conversation, actor, device, mode)` (`UNIQUE`), and its triggers make a
    draft's identity and mode immutable while `version` must advance by one:

    - an empty slot takes a NEW row: the request's `draftId` when it names one,
      else the bounded derived `{commandId}.draft`, version 1;
    - an occupied slot whose row is the draft being saved (by identity when the
      request names one, by the slot row's own otherwise) is CAS-updated in
      place -- `expectedVersion`, when stated, is checked against the row's
      current version first, so a stale caller conflicts without writing;
    - an occupied slot holding a DIFFERENT draft identity is a conflict: two
      drafts cannot share one slot, and silently replacing the occupant would
      discard somebody's composition this command was never asked to discard.

    A stashed-from link and an expiry, where the row carries one, are preserved:
    this command owns the composition content, never the row's provenance.

    **Attachment references (C7A)** are stored only when every one resolves, in this
    same transaction, to an *active* staged attachment of this conversation and actor
    (bound to no draft or to this one) whose file is still available and whose pinned
    revision is the evidence's current one. Any other reference refuses the whole save
    and the draft row is untouched. Each is stored tagged as an attachment so a reader
    never confuses it with a context reference, which this build still refuses.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        if request.source_message_id is not None:
            source_messages = read_messages_by_conversation_sequence(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
            )
            if not any(
                message.message_id == request.source_message_id
                for message in source_messages
            ):
                raise ChatAggregateConflict(
                    "the draft's source message is not in this conversation"
                )

        existing = read_active_draft(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            mode=request.mode,
        )
        if request.draft_id is not None:
            draft_id = request.draft_id
            if existing is not None and existing.draft_id != draft_id:
                return _draft_conflict(
                    SAVE_DRAFT_COMMAND, request.command_id, request.conversation_id, existing
                )
            named = read_draft(
                writer.connection,
                workspace_id=writer.workspace_id,
                draft_id=draft_id,
            )
            if named is not None and (
                named.conversation_id != request.conversation_id
                or named.actor_id != request.actor_id
                or named.mode != request.mode
            ):
                raise ChatAggregateConflict(
                    "the named draft belongs to another conversation, actor or mode"
                )
        else:
            draft_id = (
                existing.draft_id
                if existing is not None
                else (f"{request.command_id}.draft")
            )

        references = _draft_attachment_entries(
            writer, request, draft_id=draft_id, blobs_root=blobs_root
        )
        now = settlement.settled_at_us
        if existing is not None and existing.draft_id == draft_id:
            # R151.D2: an existing row is changed only at the version the caller saw. A
            # save that states none -- a first save from a window or device that never
            # read this row -- would otherwise overwrite it unseen.
            if request.expected_version is None or existing.version != request.expected_version:
                return _draft_conflict(
                    SAVE_DRAFT_COMMAND, request.command_id, request.conversation_id, existing
                )
            writer.update_draft(
                draft_id=draft_id,
                expected_version=existing.version,
                text_content=request.text,
                references=references,
                target=request.target,
                stashed_from_draft_id=existing.stashed_from_draft_id,
                expires_at_us=existing.expires_at_us,
                updated_at_us=now,
            )
        else:
            writer.insert_draft(
                draft_id=draft_id,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                mode=request.mode,
                text_content=request.text,
                references=references,
                source_message_id=request.source_message_id,
                target=request.target,
                schema_version=1,
                updated_at_us=now,
            )
        return _ack(
            SAVE_DRAFT_COMMAND,
            request.command_id,
            request.conversation_id,
            result_ref=f"{_DRAFT_RESULT_REF_PREFIX}{draft_id}",
            # R151.D2: the version this save left, so no read-back is needed.
            current_version=(
                existing.version + 1
                if existing is not None and existing.draft_id == draft_id
                else 1
            ),
        )

    return command


def _discard_draft(request: _DiscardDraft) -> ChatCommand:
    """One decoded `DiscardDraftRequest`, as the command the mutation seam runs.

    0029 forbids DELETE on `omnivia_chat_drafts` outright, so a discard cannot
    remove its row: the honest transition the schema admits is the CAS update that
    empties the draft in place -- text `""`, references `[]`, target absent --
    leaving identity, mode, provenance and the advanced version standing. A caller
    that hydrates an emptied draft composes an empty composer, which is exactly
    what a discarded one left it; a later `SaveDraft` (derived identity) overwrites
    the same row with fresh content. A second, non-empty representation of
    "discarded" would be a contract change, which this packet does not make.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        draft = read_draft(
            writer.connection,
            workspace_id=writer.workspace_id,
            draft_id=request.draft_id,
        )
        if (
            draft is None
            or draft.conversation_id != request.conversation_id
            or draft.actor_id != request.actor_id
        ):
            raise ChatAggregateConflict("the draft is not discardable")
        # R151.D2: discard only the version the caller saw; newer text another window
        # saved is not erased.
        if draft.version != request.expected_version:
            return _draft_conflict(
                DISCARD_DRAFT_COMMAND, request.command_id, request.conversation_id, draft
            )
        writer.update_draft(
            draft_id=request.draft_id,
            expected_version=draft.version,
            text_content="",
            references=(),
            target=None,
            stashed_from_draft_id=draft.stashed_from_draft_id,
            expires_at_us=draft.expires_at_us,
            updated_at_us=settlement.settled_at_us,
        )
        return _ack(
            DISCARD_DRAFT_COMMAND,
            request.command_id,
            request.conversation_id,
            result_ref=f"{_DRAFT_RESULT_REF_PREFIX}{request.draft_id}",
            current_version=draft.version + 1,
        )

    return command


# --- C7A: staged attachments -----------------------------------------------------------

_ATTACHMENT_FIELDS: Final = frozenset(
    {
        "protocolVersion",
        "commandId",
        "workspaceId",
        "conversationId",
        "actorId",
        "attachmentReferenceId",
        "draftId",
    }
)
#: `attachment:<referenceId>@<sourceRevision>` is the opaque `resultRef` a `StageAttachment`
#: returns: the closed `CommandResultEnvelope` has nowhere to carry the typed
#: `AttachmentStagedResult`, whose `attachmentReference` is exactly these two values.
#: `@` is outside both alphabets (a reference id is `[A-Za-z0-9._:-]`, a revision is
#: `[A-Za-z0-9+/=_:-]`), so the first `@` splits it unambiguously. `resultRef` is bounded
#: at 256 characters and `sourceRevision` at 128, so a revision that cannot be stated
#: whole is refused rather than truncated.
_ATTACHMENT_RESULT_REF_PREFIX: Final = "attachment:"
_MAX_RESULT_REF: Final = 256
_MAX_SOURCE_REVISION: Final = 128
#: The active staged attachments one actor holds in one conversation, which is
#: `SaveDraftRequest.attachmentReferences.maxItems` so a full stage can always be saved.
_MAX_ACTIVE_STAGED_ATTACHMENTS: Final = _MAX_REFERENCE_COUNT
#: This slice's own bound, not a contract one: the largest file it stages that is not
#: audio, in bytes. A later slice that knows the provider's limits may move it. Audio's
#: bound is the contract's staged-recording ceiling, `EVIDENCE_CAPTURE_MAX_AUDIO_BYTES`
#: (R151 row 23), so a recording Core captures can also be staged.
_MAX_ATTACHMENT_BYTES: Final = 25 * 1024 * 1024
#: Exact media types (the evidence column admits no parameters) a file may have to be
#: staged. A deny-by-default list: an unlisted type is refused, not guessed at. The audio
#: types are `evidence.capture`'s own, and are held to its policy over all their bytes
#: at staging.
_ATTACHMENT_MEDIA_TYPES: Final = EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES | {
    "text/plain",
    "text/markdown",
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
}

_ATTACHMENT_UNKNOWN: Final = (
    "the attachment reference does not name a file this workspace holds"
)
_ATTACHMENT_UNAVAILABLE: Final = (
    "the file this attachment names is not currently available"
)
_ATTACHMENT_TOO_LARGE: Final = (
    "the file this attachment names is larger than an attachment may be"
)
_ATTACHMENT_MEDIA: Final = "the media type of the file this attachment names is not an accepted attachment type"
_ATTACHMENT_AUDIO: Final = (
    "the audio this attachment names does not match its recorded type and digest"
)
_ATTACHMENT_REVISION: Final = (
    "the file's source revision is not the revision this attachment was staged at"
)
_ATTACHMENT_REVISION_UNSTATABLE: Final = (
    "the file's source revision cannot be stated as an attachment reference"
)
_ATTACHMENT_DUPLICATE: Final = "the attachment is already staged in this conversation"
_ATTACHMENT_LIMIT: Final = (
    "the actor already holds the most staged attachments a conversation allows"
)
_ATTACHMENT_NOT_STAGED: Final = "the attachment reference is not an active staged attachment of this conversation and actor"
_ATTACHMENT_HELD: Final = (
    "the staged attachment is still held; update the draft or update or cancel the "
    "queued submission first:"
)
_ATTACHMENT_HELD_BY_MESSAGE: Final = (
    "the staged attachment is bound to a sent message and stays with it"
)
_ATTACHMENT_NEVER_STAGED: Final = (
    "the attachment reference was never staged in this conversation by this actor"
)
#: How many holders a refusal names; the rest are counted, never listed.
_HOLDERS_NAMED: Final = 8
_ATTACHMENT_DRAFT: Final = (
    "the draft this command names is not the draft this attachment is staged for"
)


#: R151.D13 (0088): the longest stored display name, in UTF-16 code units -- Platform's
#: own `CHAT_ATTACHMENT_NAME_MAX` -- and the longest one a request may state before it is
#: cut to that (`StageAttachmentRequest.displayName.maxLength`).
_DISPLAY_NAME_MAX_UTF16: Final = 120
_DISPLAY_NAME_INPUT_MAX: Final = 1024
#: Unicode categories a display name never keeps: controls, format characters (the
#: bidirectional overrides among them), surrogates, and line and paragraph separators.
_DISPLAY_NAME_DROPPED: Final = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def _utf16_units(text: str) -> int:
    return sum(2 if ord(character) > 0xFFFF else 1 for character in text)


def _safe_display_name(value: str) -> str | None:
    """The bounded safe name D13 stores, or `None` when nothing displayable is left.

    The base name only (everything up to the last `/` or `\\` is dropped, so no path is
    ever stored), without any control, format or separator character, trimmed, and cut on
    a code-point boundary to at most 120 UTF-16 code units, ending `...` where it was cut:
    Platform's own rule for the name it shows.
    """
    name = "".join(
        character
        for character in re.split(r"[/\\]", value)[-1]
        if unicodedata.category(character) not in _DISPLAY_NAME_DROPPED
    ).strip()
    if _utf16_units(name) <= _DISPLAY_NAME_MAX_UTF16:
        return name or None
    kept, units = "", 0
    for character in name:
        units += _utf16_units(character)
        if units > _DISPLAY_NAME_MAX_UTF16 - 3:
            break
        kept += character
    return f"{kept}..."


@dataclass(frozen=True, slots=True)
class _AttachmentCommand:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    attachment_reference_id: str
    draft_id: str | None
    #: StageAttachment's sanitised `displayName`; `None` when none was stated or none is left.
    display_name: str | None = None


def _decode_attachment_command(
    command: Mapping[str, Any], *, stage: bool
) -> _AttachmentCommand:
    """Decode one `StageAttachmentRequest` or `RemoveStagedAttachmentRequest`.

    The two share one closed field set, so one decode; only a stage may also name the
    file (`displayName`). Raw bytes, a path or a URL have no field to arrive in: an
    unknown member is refused by name before any grant.
    """
    fields = _ATTACHMENT_FIELDS | {"displayName"} if stage else _ATTACHMENT_FIELDS
    unknown = sorted(set(command) - fields)
    if unknown:
        raise _invalid(unknown[0], "is not a field of this command")
    display_name = command.get("displayName")
    if display_name is not None and (
        not isinstance(display_name, str)
        or not 1 <= len(display_name) <= _DISPLAY_NAME_INPUT_MAX
    ):
        raise _invalid("displayName", "is not a name of 1 to 1024 characters")
    protocol_version = command.get("protocolVersion")
    if not isinstance(protocol_version, str):
        raise _invalid("protocolVersion", "is not this contract's wire version")
    try:
        negotiate_protocol_version(protocol_version)
    except UnsupportedProtocolVersionError as error:
        raise _invalid(
            "protocolVersion", "is not this contract's wire version"
        ) from error
    return _AttachmentCommand(
        command_id=_derivable_identifier(command, "commandId"),
        workspace_id=_identifier(command, "workspaceId"),
        conversation_id=_identifier(command, "conversationId"),
        actor_id=_identifier(command, "actorId"),
        attachment_reference_id=_identifier(command, "attachmentReferenceId"),
        draft_id=None if "draftId" not in command else _identifier(command, "draftId"),
        display_name=None if display_name is None else _safe_display_name(display_name),
    )


def _stage_attachment(request: _AttachmentCommand, blobs_root: Path) -> ChatCommand:
    """One decoded `StageAttachmentRequest`, as the command the mutation seam runs.

    The attachment reference is the evidence identity of a file this workspace already
    holds, and its `sourceRevision` is that artifact's `content_checksum`; both are
    immutable (0008 is append-only), so the revision pinned here is the revision of the
    bytes. No bytes, path or URL ever reach this command. Writes or re-activates exactly
    one `omnivia_chat_staged_attachments` row: no Message, no draft, no outbox row.

    A reference already active for this actor and conversation is a conflict, not a
    silent success, so a caller that lost track learns that. A removed reference stages
    again as the same row (version advances) and only at the revision it was first
    staged at. The full blob is re-hashed here, once, at admission, and audio is also
    held whole to the contract's audio admission policy; later reads only prove the
    object is still there at its length.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        if request.draft_id is not None:
            draft = read_draft(
                writer.connection,
                workspace_id=writer.workspace_id,
                draft_id=request.draft_id,
            )
            if (
                draft is None
                or draft.conversation_id != request.conversation_id
                or draft.actor_id != request.actor_id
            ):
                raise ChatAggregateConflict(_ATTACHMENT_DRAFT)
        evidence = read_attachment_evidence(
            writer.connection,
            workspace_id=writer.workspace_id,
            evidence_id=request.attachment_reference_id,
        )
        if evidence is None:
            raise ChatAggregateConflict(_ATTACHMENT_UNKNOWN)
        existing = read_staged_attachment(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            attachment_reference_id=request.attachment_reference_id,
        )
        if existing is not None and existing.state == "active":
            raise ChatAggregateConflict(_ATTACHMENT_DUPLICATE)
        revision = evidence.content_checksum
        result_ref = f"{_ATTACHMENT_RESULT_REF_PREFIX}{request.attachment_reference_id}@{revision}"
        if len(revision) > _MAX_SOURCE_REVISION or len(result_ref) > _MAX_RESULT_REF:
            raise ChatAggregateConflict(_ATTACHMENT_REVISION_UNSTATABLE)
        audio = evidence.media_type in EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES
        if evidence.content_length_bytes > (
            EVIDENCE_CAPTURE_MAX_AUDIO_BYTES if audio else _MAX_ATTACHMENT_BYTES
        ):
            raise ChatAggregateConflict(_ATTACHMENT_TOO_LARGE)
        if evidence.media_type not in _ATTACHMENT_MEDIA_TYPES:
            raise ChatAggregateConflict(_ATTACHMENT_MEDIA)
        # Audio is re-hashed by the read of the whole object below instead.
        if attachment_unavailable(evidence, blobs_root, rehash=not audio):
            raise ChatAggregateConflict(_ATTACHMENT_UNAVAILABLE)
        if audio:
            # `evidence.capture` is not the only writer of evidence, so audio is held to
            # its policy again here, over every stored byte: the recorded checksum names
            # the stored object, and that object is admitted as the recorded type.
            content = read_verified_blob_range(
                blobs_root,
                evidence.blob_content_digest,
                evidence.content_length_bytes,
                offset=0,
                count=evidence.content_length_bytes,
            )
            if content is None:
                raise ChatAggregateConflict(_ATTACHMENT_UNAVAILABLE)
            if (
                evidence.content_checksum != evidence.blob_content_digest
                or not evidence_audio_content_is_admitted(evidence.media_type, content)
            ):
                raise ChatAggregateConflict(_ATTACHMENT_AUDIO)
        # R151.D7: release this actor's abandoned stages first, so one a crash or a lost
        # answer left behind cannot hold the cap past the expiry backstop.
        expire_abandoned_stages(
            writer.connection,
            workspace_id=writer.workspace_id,
            now_us=settlement.settled_at_us,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
        )
        if (
            count_active_staged_attachments(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
            )
            >= _MAX_ACTIVE_STAGED_ATTACHMENTS
        ):
            raise ChatAggregateConflict(_ATTACHMENT_LIMIT)
        if existing is None:
            insert_staged_attachment(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                attachment_reference_id=request.attachment_reference_id,
                draft_id=request.draft_id,
                source_revision=revision,
                blob_content_digest=evidence.blob_content_digest,
                staged_at_us=settlement.settled_at_us,
                display_name=request.display_name,
            )
        else:
            if (
                existing.source_revision != revision
                or existing.blob_content_digest != evidence.blob_content_digest
            ):
                raise ChatAggregateConflict(_ATTACHMENT_REVISION)
            if not transition_staged_attachment(
                writer.connection,
                workspace_id=writer.workspace_id,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                attachment_reference_id=request.attachment_reference_id,
                expected_version=existing.version,
                state="active",
                draft_id=request.draft_id,
                updated_at_us=settlement.settled_at_us,
            ):
                raise ChatAggregateConflict(_ATTACHMENT_NOT_STAGED)
        return _ack(
            STAGE_ATTACHMENT_COMMAND,
            request.command_id,
            request.conversation_id,
            result_ref=result_ref,
        )

    return command


def _remove_staged_attachment(request: _AttachmentCommand) -> ChatCommand:
    """One decoded `RemoveStagedAttachmentRequest`, as the command the mutation seam runs.

    Moves one active, unheld staged attachment to `removed` (the row stays, 0070 forbids
    DELETE). A `draftId`, when stated, must be the
    draft the attachment was staged for. R151.D7: a file a sent message is bound to is
    refused (it stays with that message); a file any of the actor's drafts or `queued`
    rows holds, on any branch, is refused with those holders named, so the caller
    updates them first; a reference never staged is `not_found`, distinct from one
    already released.
    """

    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        conversation = read_conversation(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
        )
        if conversation is None or conversation.state != "active":
            raise ChatAggregateConflict(_MESSAGE_CONVERSATION)
        row = read_staged_attachment(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            attachment_reference_id=request.attachment_reference_id,
        )
        if row is None:
            # R151.D7 / P6: distinct from a release that already happened, so a client
            # whose Remove overtook its own Stage does not record the file as removed.
            raise OperationError("not_found", _ATTACHMENT_NEVER_STAGED)
        if row.state != "active":
            raise ChatAggregateConflict(_ATTACHMENT_NOT_STAGED)
        if row.bound_at_us is not None:
            raise ChatAggregateConflict(_ATTACHMENT_HELD_BY_MESSAGE)
        if request.draft_id is not None and request.draft_id != row.draft_id:
            raise ChatAggregateConflict(_ATTACHMENT_DRAFT)
        drafts, queued = stage_holders(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            reference_id=request.attachment_reference_id,
        )
        holders = (*(f"draft {draft}" for draft in drafts), *(f"queued {row_id}" for row_id in queued))
        if holders:
            # Named, at most eight; the rest are "others" (each list is read capped).
            named = ", ".join(holders[:_HOLDERS_NAMED])
            others = " and others" if len(holders) > _HOLDERS_NAMED else ""
            raise ChatAggregateConflict(f"{_ATTACHMENT_HELD} {named}{others}")
        if not transition_staged_attachment(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            attachment_reference_id=request.attachment_reference_id,
            expected_version=row.version,
            state="removed",
            draft_id=row.draft_id,
            updated_at_us=settlement.settled_at_us,
        ):
            raise ChatAggregateConflict(_ATTACHMENT_NOT_STAGED)
        return _ack(
            REMOVE_STAGED_ATTACHMENT_COMMAND,
            request.command_id,
            request.conversation_id,
        )

    return command


_ATTACHMENT_REPEATED: Final = (
    "the request names the same attachment reference more than once"
)
#: R151.D13's revoked, at send: the grant `ReferenceResolveQuery` and `AttachmentListQuery`
#: hold, so a file the list shows `revoked` is never committed into a Message.
_ATTACHMENT_NOT_ADMITTED: Final = (
    "the actor's evidence-label grant no longer admits a file this message names"
)
_ATTACHMENT_REFUSALS: Final = {
    "duplicate": _ATTACHMENT_REPEATED,
    "not_staged": _ATTACHMENT_NOT_STAGED,
    "unavailable": _ATTACHMENT_UNAVAILABLE,
    "permission_denied": _ATTACHMENT_NOT_ADMITTED,
    "revision": _ATTACHMENT_REVISION,
}


def _admit_attachments(
    writer: ChatWriter,
    *,
    conversation_id: str,
    actor_id: str,
    references: Sequence[Mapping[str, Any]],
    blobs_root: Path | None,
) -> tuple[PinnedAttachment, ...]:
    """Every reference a `SubmitMessage` or `EnqueueMessage` names, proved or refused whole.

    Runs inside the command's fenced transaction and before its first write, so the
    authority it reads is the authority the Message is committed under. The full blob is
    re-hashed here, once: admission is the last point an actor's file is vouched for by
    this build before a model sees it. The refusal is the coarse governed conflict and
    never says which of the files was the cause.
    """
    refusal: Exception | None = None
    try:
        return revalidate_attachments(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=conversation_id,
            actor_id=actor_id,
            references=references,
            blobs_root=blobs_root,
            require_staged=True,
            rehash=True,
        )
    except AttachmentRefused as refused:
        refusal = ChatAggregateConflict(_ATTACHMENT_REFUSALS[refused.reason])
    if refusal is not None:
        raise refusal


def _draft_attachment_entries(
    writer: ChatWriter,
    request: _SaveDraft,
    *,
    draft_id: str,
    blobs_root: Path | None,
) -> tuple[Mapping[str, Any], ...]:
    """The tagged entries a `SaveDraft` stores, or a refusal that stores nothing.

    Every reference must be an active staged attachment of this conversation and actor
    that is bound to no draft or to `draft_id`, whose evidence is still available and
    still at the pinned revision (a stated `sourceRevision` must equal it too). One
    refusal message covers a missing, removed, other-scope and other-draft reference, so
    a caller learns nothing about files it did not stage.
    """
    entries: list[Mapping[str, Any]] = []
    for reference in request.attachment_references:
        row = read_staged_attachment(
            writer.connection,
            workspace_id=writer.workspace_id,
            conversation_id=request.conversation_id,
            actor_id=request.actor_id,
            attachment_reference_id=reference["referenceId"],
        )
        if (
            row is None
            or row.state != "active"
            or (row.draft_id is not None and row.draft_id != draft_id)
        ):
            raise ChatAggregateConflict(_ATTACHMENT_NOT_STAGED)
        evidence = read_attachment_evidence(
            writer.connection,
            workspace_id=writer.workspace_id,
            evidence_id=row.attachment_reference_id,
        )
        if (
            evidence is None
            or blobs_root is None
            or attachment_unavailable(evidence, blobs_root, rehash=False)
        ):
            raise ChatAggregateConflict(_ATTACHMENT_UNAVAILABLE)
        stated = reference.get("sourceRevision")
        if (stated is not None and stated != row.source_revision) or (
            evidence.content_checksum != row.source_revision
            or evidence.blob_content_digest != row.blob_content_digest
        ):
            raise ChatAggregateConflict(_ATTACHMENT_REVISION)
        entries.append(attachment_draft_entry(_plain_json(reference)))
    return tuple(entries)


# --- C6: private Direction admission ---------------------------------------------------


_STEERING_TARGET: Final = (
    "the generation job is not a running job this command may steer at the control "
    "revision the request expects"
)
_STEERING_DIRECTION: Final = (
    "the direction this command names cannot be superseded, or an unsuperseded "
    "direction is already pending"
)
_DIRECTION_STATE_CHANGED: Final = "chat.direction.state_changed"
_TERMINAL_GENERATION_EVENTS: Final = frozenset(
    {"chat.generation.succeeded", "chat.generation.failed", "chat.generation.cancelled"}
)
#: `direction:<id>` names the durable Direction row the command just wrote, the same
#: opaque resultRef convention as `draft:<id>`: identity only. The typed
#: `DirectionSubmittedResult` is that row; the closed envelope carries no part of it.
_DIRECTION_RESULT_REF_PREFIX: Final = "direction:"


@dataclass(frozen=True, slots=True)
class _SubmitSteeringInput:
    command_id: str
    workspace_id: str
    conversation_id: str
    actor_id: str
    job_id: str
    expected_version: int
    parts: tuple[Mapping[str, Any], ...]
    supersedes_direction_id: str | None
    consumes_draft: _DraftConsumption | None = None


def _decode_steering_input(command: Mapping[str, Any]) -> _SubmitSteeringInput:
    """The closed `SubmitSteeringInputRequest`, decided by the package codec alone.

    The codec holds the exact schema (closed field set, `2.0`, bool-vs-int, text-only
    parts, empty references) and the aggregate UTF-8 content bound. Its diagnostic is
    discarded: the document is authored content and this refusal names no value.
    """
    plain = _plain_json(command)
    try:
        codec.validate_submit_steering_input_request(plain)
    except ChatContractDecodeError:
        pass
    else:
        supersedes = plain.get("supersedesDirectionId")
        return _SubmitSteeringInput(
            command_id=plain["commandId"],
            workspace_id=plain["workspaceId"],
            conversation_id=plain["conversationId"],
            actor_id=plain["actorId"],
            job_id=plain["targetGenerationJobId"],
            expected_version=plain["expectedControlRevision"],
            parts=tuple(plain["editableParts"]),
            supersedes_direction_id=supersedes,
            consumes_draft=_consumes_draft(plain),
        )
    raise OperationError(
        ERROR_CODE_INVALID_REQUEST,
        "the chat command is not a valid SubmitSteeringInput request",
    )


def steering_direction_id(workspace_id: str, command_id: str) -> str:
    """The server-issued Direction identity: a pure function of the command's own identity.

    Derived, never read from the request, so a `commandId` reused under any other outer
    key reaches the same identity and collides rather than minting a second Direction.
    """
    document = to_canonical_json(
        {
            "commandId": command_id,
            "kind": SUBMIT_STEERING_INPUT_COMMAND,
            "workspaceId": workspace_id,
        }
    )
    return f"direction-{hashlib.sha256(document.encode('utf-8')).hexdigest()[:40]}"


def _submit_steering_input(request: _SubmitSteeringInput) -> ChatCommand:
    def command(
        writer: ChatWriter, settlement: MutationSettlementContext
    ) -> Mapping[str, Any]:
        connection, workspace_id = writer.connection, writer.workspace_id
        job = read_generation_job(
            connection, workspace_id=workspace_id, generation_job_id=request.job_id
        )
        status = read_generation_job_status_projection(
            connection, workspace_id=workspace_id, generation_job_id=request.job_id
        )
        if (
            job is None
            or status is None
            or job.conversation_id != request.conversation_id
            or status.conversation_id != request.conversation_id
            or job.state != "running"
            or status.state != "running"
            or job.current_attempt_id is None
            or status.current_attempt_id != job.current_attempt_id
            # R151.C2: the job's control revision, which only its lifecycle advances.
            # `version` also moves on every streamed delta and lease renewal, so a
            # caller that matched it raced the stream it was trying to steer.
            or status.control_revision != request.expected_version
        ):
            raise ChatAggregateConflict(_STEERING_TARGET)
        attempt_id = job.current_attempt_id
        attempt = next(
            (
                candidate
                for candidate in read_generation_attempts(
                    connection,
                    workspace_id=workspace_id,
                    generation_job_id=request.job_id,
                )
                if candidate.generation_attempt_id == attempt_id
            ),
            None,
        )
        events = read_generation_events(
            connection, workspace_id=workspace_id, generation_job_id=request.job_id
        )
        sequence = events[-1].generation_event_sequence if events else 0
        if (
            attempt is None
            or attempt.state != "running"
            or attempt.ended_at_us is not None
            or sequence != job.last_event_sequence
            or any(event.event_type in _TERMINAL_GENERATION_EVENTS for event in events)
        ):
            raise ChatAggregateConflict(_STEERING_TARGET)

        directions = read_directions_for_generation_job(
            connection, workspace_id=workspace_id, generation_job_id=request.job_id
        )
        direction_id = steering_direction_id(workspace_id, request.command_id)
        pending = [
            direction for direction in directions if direction.state == "pending"
        ]
        superseded = None
        if request.supersedes_direction_id is not None:
            superseded = next(
                (
                    d
                    for d in directions
                    if d.direction_id == request.supersedes_direction_id
                ),
                None,
            )
            if (
                superseded is None
                or superseded.state != "pending"
                or superseded.actor_id != request.actor_id
                or superseded.branch_id != job.branch_id
                or superseded.conversation_id != job.conversation_id
                or superseded.target_attempt_id != attempt_id
            ):
                raise ChatAggregateConflict(_STEERING_DIRECTION)
        if any(
            direction.direction_id == direction_id for direction in directions
        ) or len(pending) != (superseded is not None):
            raise ChatAggregateConflict(_STEERING_DIRECTION)

        job_sequence = max((d.direction_sequence for d in directions), default=0) + 1
        now = settlement.settled_at_us

        def state_changed(identity: str, version: int, state: str) -> None:
            nonlocal sequence
            sequence += 1
            writer.append_generation_event(
                event_id=_generation_event_id(request.job_id, sequence),
                conversation_id=job.conversation_id,
                branch_id=job.branch_id,
                generation_job_id=request.job_id,
                event_type=_DIRECTION_STATE_CHANGED,
                generation_event_sequence=sequence,
                trigger_message_id=job.trigger_message_id,
                cursor=_generation_cursor(request.job_id, sequence),
                payload={
                    "directionId": identity,
                    "directionVersion": version,
                    "state": state,
                },
                occurred_at_us=now,
                schema_version=1,
            )

        try:
            # Old row first, successor second, before commit: 0069's insert guard needs
            # the old row already superseded by the successor.
            if superseded is not None:
                writer.update_direction(
                    direction_id=superseded.direction_id,
                    expected_version=superseded.version,
                    state="superseded",
                    terminal_at_us=now,
                    terminal_reason={"code": "superseded"},
                    superseded_by_direction_id=direction_id,
                )
            writer.append_direction(
                direction_id=direction_id,
                conversation_id=job.conversation_id,
                branch_id=job.branch_id,
                generation_job_id=request.job_id,
                target_attempt_id=attempt_id,
                direction_sequence=job_sequence,
                actor_id=request.actor_id,
                content={"editableParts": list(request.parts)},
                created_at_us=now,
                supersedes_direction_id=request.supersedes_direction_id,
            )
            if superseded is not None:
                state_changed(
                    superseded.direction_id, superseded.version + 1, "superseded"
                )
            state_changed(direction_id, 1, "pending")
            writer.update_generation_job(
                generation_job_id=request.job_id,
                expected_state=job.state,
                expected_lease_epoch=job.lease_epoch,
                state=job.state,
                lease_epoch=job.lease_epoch,
                updated_at_us=job.updated_at_us,
                current_attempt_id=job.current_attempt_id,
                result_message_id=job.result_message_id,
                lease_owner=job.lease_owner,
                lease_expires_at_us=job.lease_expires_at_us,
                heartbeat_at_us=job.heartbeat_at_us,
                last_event_sequence=sequence,
                sanitized_error_code=job.sanitized_error_code,
                sanitized_error_detail=job.sanitized_error_detail,
                started_at_us=job.started_at_us,
                finished_at_us=job.finished_at_us,
            )
            writer.update_generation_job_status_projection(
                generation_job_id=request.job_id,
                # The version read above, in this same transaction: a delta can't
                # land in between, and the caller's token is the control revision.
                expected_version=status.version,
                state=status.state,
                updated_at_us=now,
                current_attempt_id=status.current_attempt_id,
                result_message_id=status.result_message_id,
                sanitized_error_code=status.sanitized_error_code,
                sanitized_error_detail=status.sanitized_error_detail,
                finished_at_us=status.finished_at_us,
            )
        except StaleVersion as error:
            raise ChatAggregateConflict(_STEERING_TARGET) from error
        return _ack(
            SUBMIT_STEERING_INPUT_COMMAND,
            request.command_id,
            request.conversation_id,
            status="accepted",
            result_ref=f"{_DIRECTION_RESULT_REF_PREFIX}{direction_id}",
            draft_consumption=_consume_draft(
                writer,
                conversation_id=request.conversation_id,
                actor_id=request.actor_id,
                consumption=request.consumes_draft,
                now_us=now,
            ),
        )

    return command


def resolve_chat_command(
    request: ChatCommandInput,
    context: OperationContext,
    *,
    blobs_root: Path | None = None,
    author_type: str = "human",
    core_report_source: CoreReportSource | None = None,
    core_report_clock: Clock | None = None,
) -> ChatCommand | None:
    """The production resolver for the Core-owned Chat W5 command subset.

    `author_type` reaches `SubmitMessage` only. It stays `human` on every path a caller
    can reach; the schedule dispatcher alone resolves with `service` (A11).

    `blobs_root` is the workspace blob root the attachment commands prove a file's
    physical presence against. Without one (a build that does not serve blobs) the
    commands that need it are `None`, the same `dependency_unavailable` refusal every
    unimplemented command gets, rather than staging a file nobody checked.

    `None` is a refusal the handler renders as `dependency_unavailable`, and it is
    still the honest answer for commands this build has no implementation of. A
    document for a supported command raises `invalid_request` instead when malformed,
    before a grant is issued and before a transaction is opened, so a malformed request
    writes nothing.

    The workspace the command document names must be the one the request was authorized
    for. It is checked rather than trusted or ignored: the envelope is workspace-scoped
    through the request's selected workspace, and a payload naming a second one is a
    request this seam cannot settle honestly under either.

    `CreateConversation` additionally holds `actorId` to the authenticated principal,
    because that value becomes the conversation's durable `createdBy`: a command may
    not name someone else as the author of a record this request is about to write.
    The other commands here name an actor that is matched against a row this workspace
    already holds, so the check that matters there is the one against the row.

    A schedule occurrence's key is its post's command id and idempotency key, and every
    durable identifier the post derives from it, so it is the schedule dispatcher's alone,
    as `trigger.ingest` reserves it: a caller who computed it could otherwise take the
    occurrence. Every caller-reachable command is refused a command id, new message id or
    idempotency key with that prefix.
    """
    _refuse_unencodable_text(request.command)
    if author_type != "service":
        _refuse_reserved_keys(request.command, context)
    if request.command_name == REVIEW_DECISION_COMMAND:
        review = _decode_review_decision(request.command)
        if review.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if review.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        # The same coupling every C10 command holds: the seam keys replay on the
        # request's IDEMPOTENCY KEY, and a decision that replayed under a fresh
        # key would be a SECOND decision on a wait the library allows to be
        # decided once -- which it would then refuse, turning a legitimate retry
        # into a conflict.
        if context.request.metadata.idempotency_key != review.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _review_decision(review)
    if request.command_name == REVOKE_TOOL_REVIEW_COMMAND:
        revocation = _decode_revoke_tool_review(request.command)
        if revocation.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if revocation.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        # Same coupling as every other command here: a revocation replayed under a fresh
        # idempotency key would be a second withdrawal of one authorisation.
        if context.request.metadata.idempotency_key != revocation.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _revoke_tool_review(revocation)
    if request.command_name == SUBMIT_HUMAN_INPUT_COMMAND:
        human = _decode_submit_human_input(request.command)
        if human.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if human.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if context.request.metadata.idempotency_key != human.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _submit_human_input(human)
    if request.command_name == RENAME_CONVERSATION_COMMAND:
        rename = _decode_rename_conversation(request.command)
        if rename.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if rename.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        # THE COUPLING THE REPLAY GUARANTEE DEPENDS ON. These commands are
        # documented as replaying idempotently "by command id", but the seam
        # keys replay on the request's IDEMPOTENCY KEY, not on `commandId`.
        # Decoupled, a legitimate retry under a fresh key re-runs the command:
        # a second Archive then refuses "already archived", and a second
        # amendment or regeneration collides on its branch, message or job.
        # `SubmitSteeringInput` has held this line since C6; these did not.
        if context.request.metadata.idempotency_key != rename.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _rename_conversation(rename)
    if request.command_name == SET_MESSAGE_FEEDBACK_COMMAND:
        feedback = _decode_set_message_feedback(request.command)
        if feedback.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if feedback.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if context.request.metadata.idempotency_key != feedback.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _set_message_feedback(feedback)
    if request.command_name == COMMIT_MESSAGE_AMENDMENT_COMMAND:
        amendment = _decode_amendment(request.command)
        if amendment.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if amendment.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if context.request.metadata.idempotency_key != amendment.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _commit_message_amendment(amendment)
    if request.command_name == REGENERATE_RESPONSE_COMMAND:
        regenerate = _decode_regenerate_response(request.command)
        if regenerate.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if regenerate.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if context.request.metadata.idempotency_key != regenerate.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _regenerate_response(regenerate)
    if request.command_name in (
        SELECT_CONVERSATION_PATH_COMMAND,
        SET_DEFAULT_CONVERSATION_PATH_COMMAND,
    ):
        path = _decode_conversation_path(request.command)
        if path.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if path.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if context.request.metadata.idempotency_key != path.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return (
            _select_conversation_path(path)
            if request.command_name == SELECT_CONVERSATION_PATH_COMMAND
            else _set_default_conversation_path(path)
        )
    if request.command_name in (
        ARCHIVE_CONVERSATION_COMMAND,
        DELETE_CONVERSATION_COMMAND,
    ):
        lifecycle = _decode_conversation_lifecycle(request.command)
        if lifecycle.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if lifecycle.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if context.request.metadata.idempotency_key != lifecycle.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _conversation_lifecycle(
            lifecycle,
            command_name=request.command_name,
            state=(
                "archived"
                if request.command_name == ARCHIVE_CONVERSATION_COMMAND
                else "tombstoned"
            ),
        )
    if request.command_name == CREATE_CONVERSATION_COMMAND:
        create = _decode_create_conversation(request.command)
        if create.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if create.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        return _create_conversation(create)
    if request.command_name == SUBMIT_MESSAGE_COMMAND:
        submit = _decode(request.command)
        if submit.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if (
            submit.attachment_references
            or submit.context_references
            or any(part.part_type == MEMORY_REQUEST_PART_TYPE for part in submit.parts)
            # R151.D2: a send consumes the stated actor's draft, so it must be the
            # authenticated principal's own -- never another actor's composition.
            or submit.consumes_draft is not None
        ) and submit.actor_id != context.principal:
            # The staged rows an attachment resolves against are the authenticated
            # actor's own; naming another actor would read someone else's staging.
            # Memory and context references resolve under the author's labels, so likewise.
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if (
            any(field in request.command for field in _UNSUPPORTED_FIELDS)
            or (submit.attachment_references and blobs_root is None)
        ):
            # Attachments cannot be proved without a blob root: dependency_unavailable,
            # never an unchecked file.
            return None
        return _submit(
            submit,
            blobs_root,
            author_type,
            core_report_source,
            core_report_clock,
        )
    if request.command_name == ENQUEUE_MESSAGE_COMMAND:
        enqueue = _decode_enqueue(request.command)
        if enqueue.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if enqueue.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if (
            any(field in request.command for field in _ENQUEUE_UNSUPPORTED_FIELDS)
            or (enqueue.attachment_references and blobs_root is None)
        ):
            return None
        return _enqueue_message(enqueue, blobs_root)
    if request.command_name == UPDATE_QUEUED_SUBMISSION_COMMAND:
        update_queue = _decode_update_queue(request.command)
        if update_queue.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        return _update_queued_submission(update_queue)
    if request.command_name == REORDER_QUEUED_SUBMISSION_COMMAND:
        reorder = _decode_reorder(request.command)
        if reorder.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        return _reorder_queued_submission(reorder)
    if request.command_name == CANCEL_QUEUED_SUBMISSION_COMMAND:
        cancel_queue = _decode_cancel_queue(request.command)
        if cancel_queue.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        return _cancel_queued_submission(cancel_queue)
    if request.command_name == RESUME_QUEUE_COMMAND:
        resume_queue = _decode_resume_queue(request.command)
        if resume_queue.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if resume_queue.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        return _resume_queue(resume_queue)
    if request.command_name == STOP_GENERATION_COMMAND:
        stop_generation = _decode_stop_generation(request.command)
        if stop_generation.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        return _stop_generation(stop_generation)
    if request.command_name == RETRY_GENERATION_COMMAND:
        retry_generation = _decode_retry_generation(request.command)
        if retry_generation.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        return _retry_generation(retry_generation)
    if request.command_name == SAVE_DRAFT_COMMAND:
        save = _decode_save_draft(request.command)
        if save.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if save.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if save.context_references or (
            save.attachment_references and blobs_root is None
        ):
            # Context references have no authority in this build, and attachment
            # references cannot be proved without a blob root: a draft that states
            # either is a dependency_unavailable refusal, not a silent drop.
            return None
        return _save_draft(save, blobs_root)
    if request.command_name in (
        STAGE_ATTACHMENT_COMMAND,
        REMOVE_STAGED_ATTACHMENT_COMMAND,
    ):
        attachment = _decode_attachment_command(
            request.command, stage=request.command_name == STAGE_ATTACHMENT_COMMAND
        )
        if attachment.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if attachment.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if request.command_name == REMOVE_STAGED_ATTACHMENT_COMMAND:
            return _remove_staged_attachment(attachment)
        return None if blobs_root is None else _stage_attachment(attachment, blobs_root)
    if request.command_name == SUBMIT_STEERING_INPUT_COMMAND:
        steer = _decode_steering_input(request.command)
        if steer.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if steer.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        if context.request.metadata.idempotency_key != steer.command_id:
            raise _invalid("commandId", "is not the idempotency key of this request")
        return _submit_steering_input(steer)
    if request.command_name == DISCARD_DRAFT_COMMAND:
        discard = _decode_discard_draft(request.command)
        if discard.workspace_id != context.workspace_id:
            raise _invalid(
                "workspaceId", "is not the workspace this request was authorized for"
            )
        if discard.actor_id != context.principal:
            raise _invalid(
                "actorId", "is not the principal this request was authenticated as"
            )
        return _discard_draft(discard)
    if request.command_name in VOICE_SESSION_COMMANDS:
        # R151.D14 (V1-3c): Core's voice session, moved only by Platform's acknowledgements.
        return voice_session_command(request.command_name, request.command, context)
    return None
