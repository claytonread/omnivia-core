"""Durable repository over the Chat foundation tables (migration 0029, W2-R).

Row-oriented, not service-shaped: every public function reads or writes exactly
one table's rows, using the caller-supplied identifiers and values migration 0029
already validates in SQL (contiguous sequences, immutability, terminal-state
refusal, transition legality). This module adds nothing 0029 does not already
enforce -- it is the seam that lets Python reach those guarded tables at all,
mirroring `storage/agent_runtime.py`'s writer/fence composition for the Runtime
tables.

Two ways to get a writer, and no third, following `agent_runtime.RuntimeWriter`:
:func:`chat_writer` opens its own `fenced_transaction` for a caller with none, and
:func:`transaction_local_writer` hands a :class:`ChatWriter` into a transaction the
caller already holds -- the composition seam a later W2-S command envelope needs to
settle more than one Chat write atomically. Every standalone function below is a
thin wrapper that opens one fence for a single write.

Mutability is exactly as narrow as 0029 declares it. Conversations, branches,
actor view state, drafts, queued submissions, generation jobs and outbox delivery
rows have compare-and-set update functions, each keyed by whatever expected prior
value is this table's optimistic-concurrency token (a `version` column that must
advance by exactly one, or the `graph_revision`/`head_version`/`state` +
`lease_epoch`/`delivery_state` + `delivery_attempts` tuple 0029's own triggers hold
the row to). A row that does not match the expected token is left untouched and
:class:`StaleVersion` is raised; 0029's own triggers separately refuse an illegal
transition regardless of whether the expected token matched. Every other table is
append-only: messages, message parts, derivations, branch head events, generation
attempts and generation events are written once and never updated.

`payload_json`, `references_json`, `editable_parts_json` and `target_json` are
stored as exact canonical JSON, because 0029's own triggers require it for the
columns they can check (`payload_json` on parts/generation events/outbox rows;
`references_json`/`target_json` on drafts; `editable_parts_json`/`references_json`
on queued submissions) and this module holds the rest to the same rule rather than
leaving them merely valid JSON. An object column canonicalises through the Chat
contract codec's `to_canonical_json`; an array column has no contract type to
canonicalise through, so it is serialised the same way by hand (sorted keys,
`allow_nan=False`, compact separators). Every read recomputes the canonical form
and requires the stored bytes to match it exactly, so a file edited outside this
database's own guards -- the case 0029's `CHECK` constraints do not run again on
read -- fails with :class:`StorageError` rather than returning something that
merely parses.

Migration 0069 adds two more tables, both reached the same way. A Direction
(`omnivia_chat_directions`) is inserted pending at version one and takes exactly one
guarded transition to a terminal state; its own `version` is the compare-and-set
token and is unrelated to the Generation Job's public CAS token, which stays 0030's
status projection version. A generation continuation is append-only. Direction
content is stored as exact canonical JSON with `content_digest` = `sha256:` plus the
SHA-256 of those exact UTF-8 bytes; SQLite cannot compute that, so this module
computes it on append and every Direction reader recomputes it and fails closed.

A continuation Attempt's provider identity (migration 0028's
`omnivia_provider_invocations`) is written through :meth:`ChatWriter.append_provider_invocation`
and :func:`append_provider_invocation_once`, never by a service issuing SQL of its own: the
Attempt and an applied Direction both foreign-key that row, so it has to exist first.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from hashlib import sha256
from types import MappingProxyType
from typing import Any, Final

from omnivia_core.chat_contract.v1 import ChatContractDecodeError, to_canonical_json
from omnivia_core.contracts.v1 import ContractSemanticError
from omnivia_core.contracts.v1.canonical_json import canonical_bytes
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.storage.connection import StorageError, authorised

__all__ = [
    "ActiveQueueEntry",
    "Branch",
    "BranchHeadEvent",
    "BranchListEntry",
    "ChatToolCall",
    "ChatToolLifecycleEvent",
    "ChatToolResult",
    "ChatTurn",
    "ChatTurnStep",
    "ChatWaitDecision",
    "ChatWriter",
    "Conversation",
    "ConversationListEntry",
    "ConversationSnapshotInputs",
    "Direction",
    "Draft",
    "GenerationAttempt",
    "GenerationAttemptOutcome",
    "GenerationContinuation",
    "GenerationEvent",
    "GenerationJob",
    "GenerationJobStatusProjection",
    "GenerationReasoningSummary",
    "GenerationStructuredOutput",
    "GenerationTextChunk",
    "Message",
    "MessageDerivation",
    "MessageFeedback",
    "MessagePart",
    "OutboxEntry",
    "ProviderInvocation",
    "ProviderInvocationConflict",
    "QueueOrderProjection",
    "QueuedSubmission",
    "RequestManifest",
    "RequestManifestConflict",
    "StaleVersion",
    "ViewState",
    "append_branch",
    "append_branch_head_event",
    "append_chat_tool_call",
    "append_chat_tool_result",
    "append_chat_turn",
    "append_chat_turn_step",
    "append_conversation",
    "append_direction",
    "append_generation_attempt",
    "append_generation_attempt_outcome",
    "append_generation_continuation",
    "append_generation_event",
    "append_generation_job",
    "append_generation_reasoning_summary",
    "append_generation_structured_output",
    "append_generation_text_chunk",
    "append_message",
    "append_message_derivation",
    "append_message_part",
    "append_outbox_entry",
    "append_provider_invocation_once",
    "append_queued_submission",
    "append_request_manifest_once",
    "chat_writer",
    "insert_draft",
    "insert_generation_job_status_projection",
    "insert_queue_order_projection",
    "insert_view_state",
    "read_active_draft",
    "read_active_drafts",
    "read_active_queue_for_actor",
    "read_actor_directions_for_branch",
    "read_actor_view_state",
    "read_branch",
    "read_branch_head_events",
    "read_chat_tool_call",
    "read_chat_tool_calls",
    "read_chat_tool_result",
    "read_chat_turn",
    "read_chat_turn_by_attempt",
    "read_chat_turn_steps",
    "read_conversation",
    "read_conversation_snapshot_inputs",
    "read_direction",
    "read_directions_for_generation_job",
    "read_draft",
    "read_generation_attempt",
    "read_generation_attempt_outcome",
    "read_generation_attempt_outcomes",
    "read_generation_attempts",
    "read_generation_continuation",
    "read_generation_continuation_for_direction",
    "read_generation_events",
    "read_generation_job",
    "read_generation_job_status_projection",
    "read_generation_reasoning_summaries",
    "read_generation_structured_outputs",
    "read_generation_text_chunks",
    "read_message",
    "read_message_feedback",
    "read_message_feedback_for_actor",
    "read_message_parts",
    "read_messages_by_conversation_sequence",
    "read_next_executable_fork_generation_job",
    "read_next_executable_queued_submission",
    "read_next_queued_submission",
    "read_outbox_event",
    "read_outbox_events_since",
    "read_pending_direction",
    "read_provider_invocation",
    "read_queue_order_for_conversation",
    "read_queue_order_projection",
    "read_queued_submission",
    "read_request_manifest",
    "transaction_local_writer",
    "update_branch_head",
    "update_chat_tool_call",
    "update_chat_turn",
    "update_chat_turn_step",
    "update_conversation",
    "update_direction",
    "update_draft",
    "update_generation_job",
    "update_generation_job_status_projection",
    "update_outbox_delivery",
    "update_queue_order_projection",
    "update_queued_submission",
    "update_queued_submission_content",
    "update_view_state",
]


class StaleVersion(StorageError):
    """A compare-and-set update did not match the row's expected prior state.

    The row is left exactly as it was: the `WHERE` clause carrying the expected
    token matched zero rows, so nothing committed. This is distinct from 0029's own
    trigger refusals (an illegal state transition, a terminal row reopened), which
    surface as `sqlite3.IntegrityError` regardless of whether the expected token
    matched.
    """


class RequestManifestConflict(StorageError):
    """An attempt already has a different request manifest.

    The existing row is left untouched. This is the request boundary equivalent
    of an idempotency-key conflict: replays of the same attempt may re-use the
    same manifest bytes, but a different manifest for that attempt must fail
    closed before any provider invocation is attempted.
    """


class ProviderInvocationConflict(StorageError):
    """A provider invocation id already names a different identity.

    The existing row is left untouched: `omnivia_provider_invocations` is append-only,
    so a replay may find the identity it wrote but never a changed one.
    """


#: The grammar 0028 holds every provider-invocation identifier to: `[A-Za-z0-9]` first,
#: then `[A-Za-z0-9._:-]`, up to 128 characters. The model id also admits `/` and `@`,
#: up to 256 characters, and never a `://`. Restated here so an out-of-bounds value is
#: a refusal naming the field, decided before the INSERT rather than by a CHECK.
_IDENTIFIER_INITIAL: Final = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
)
_IDENTIFIER_BODY: Final = _IDENTIFIER_INITIAL | frozenset("._:-")
_MODEL_IDENTIFIER_BODY: Final = _IDENTIFIER_INITIAL | frozenset("/._:@-")


def _require_provider_identifier(
    label: str,
    value: object,
    *,
    limit: int = 128,
    body: frozenset[str] = _IDENTIFIER_BODY,
) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= limit
        or value[0] not in _IDENTIFIER_INITIAL
        or any(character not in body for character in value)
        or "://" in value
    ):
        raise StorageError(
            f"a provider invocation {label} is outside the identifier bounds"
        )
    return value


def _reject_json_constant(token: str) -> Any:
    raise StorageError(
        f"a stored chat JSON value contains the non-finite constant {token!r}"
    )


#: R151.L8: every reply that carries a part (a snapshot, a message page, an event)
#: nests its payload inside its own envelope, and one OVC1 frame admits JCS only to
#: depth 64 and only binary64 numbers. A part payload is stored only if it still
#: encodes with this many levels of envelope around it, so no stored part can make a
#: reply unencodable -- the conversation it sits in would never read again.
REPLY_NESTING_HEADROOM: Final = 16


def frame_safe_payload(payload: Mapping[str, Any]) -> bool:
    """Whether a part payload encodes inside any reply envelope (R151.L8)."""
    nested: Any = dict(payload)
    for _ in range(REPLY_NESTING_HEADROOM):
        nested = [nested]
    try:
        canonical_bytes(nested)
    except ContractSemanticError:
        return False
    return True


def _canonical_json_object(value: Mapping[str, Any]) -> str:
    if not isinstance(value, Mapping):
        raise StorageError("a chat JSON object column requires a mapping")
    try:
        return to_canonical_json(dict(value))
    except ChatContractDecodeError as error:
        raise StorageError(
            f"a chat JSON object column is not representable as canonical JSON: {error}"
        ) from error


def _canonical_json_object_digest(value: Mapping[str, Any]) -> str:
    return "sha256:" + sha256(_canonical_json_object(value).encode("utf-8")).hexdigest()


def _canonical_json_array(value: Sequence[Any]) -> str:
    if isinstance(value, (str, bytes, bytearray, Mapping)) or not isinstance(
        value, Sequence
    ):
        raise StorageError("a chat JSON array column requires a sequence")
    try:
        return json.dumps(
            list(value),
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as error:
        raise StorageError(
            f"a chat JSON array column is not representable as canonical JSON: {error}"
        ) from error


#: 0029's bound on a queued submission's `editable_parts_json`, in bytes.
MAX_EDITABLE_PARTS_JSON_BYTES: Final = 262_144


def storable_editable_parts(editable_parts: Sequence[Any]) -> bool:
    """Whether a submission's editable parts fit 0029's bound, measured as they are stored."""
    stored = _canonical_json_array(editable_parts).encode("utf-8")
    return len(stored) <= MAX_EDITABLE_PARTS_JSON_BYTES


def _verified_json_object(text: object, label: str) -> Mapping[str, Any]:
    document = str(text)
    try:
        decoded = json.loads(document, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as error:
        raise StorageError(f"a stored {label} is not valid JSON") from error
    if not isinstance(decoded, dict):
        raise StorageError(f"a stored {label} is not a JSON object")
    if to_canonical_json(decoded) != document:
        raise StorageError(f"a stored {label} is not canonical JSON")
    return MappingProxyType(decoded)


def _verified_json_array(text: object, label: str) -> tuple[Any, ...]:
    document = str(text)
    try:
        decoded = json.loads(document, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as error:
        raise StorageError(f"a stored {label} is not valid JSON") from error
    if not isinstance(decoded, list):
        raise StorageError(f"a stored {label} is not a JSON array")
    canonical = json.dumps(
        decoded,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    if canonical != document:
        raise StorageError(f"a stored {label} is not canonical JSON")
    return tuple(decoded)


def _require_cas_match(cursor: sqlite3.Cursor, label: str, identifier: str) -> None:
    if cursor.rowcount == 0:
        raise StaleVersion(
            f"{label} {identifier!r} did not match its expected prior state"
        )


# --- rows -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Conversation:
    workspace_id: str
    conversation_id: str
    title: str | None
    title_source: str | None
    state: str
    default_branch_id: str | None
    graph_revision: int
    latest_conversation_sequence: int
    schema_version: int
    created_by_actor_id: str
    created_at_us: int
    updated_at_us: int
    archived_at_us: int | None
    tombstoned_at_us: int | None


@dataclass(frozen=True, slots=True)
class Message:
    workspace_id: str
    conversation_id: str
    message_id: str
    parent_message_id: str | None
    role: str
    author_type: str
    author_id: str | None
    conversation_sequence: int
    schema_version: int
    content_hash: str
    completion_status: str
    visibility: str
    created_on_branch_id: str | None
    generation_job_id: str | None
    created_at_us: int
    committed_at_us: int
    tombstoned_at_us: int | None


@dataclass(frozen=True, slots=True)
class MessageFeedback:
    workspace_id: str
    conversation_id: str
    message_id: str
    actor_id: str
    reaction: str
    reasons: tuple[str, ...]
    note: str | None
    schema_version: int
    version: int
    created_at_us: int
    updated_at_us: int


@dataclass(frozen=True, slots=True)
class MessagePart:
    workspace_id: str
    conversation_id: str
    message_id: str
    part_id: str
    part_index: int
    part_type: str
    schema_version: int
    visibility: str
    payload: Mapping[str, Any]
    provenance: str | None
    content_hash: str
    created_at_us: int


@dataclass(frozen=True, slots=True)
class MessageDerivation:
    workspace_id: str
    conversation_id: str
    source_message_id: str
    derived_message_id: str
    derivation_kind: str
    created_by_actor_id: str
    created_at_us: int
    metadata: Mapping[str, Any] | None


@dataclass(frozen=True, slots=True)
class Branch:
    workspace_id: str
    conversation_id: str
    branch_id: str
    origin_kind: str
    created_from_branch_id: str | None
    fork_parent_message_id: str | None
    fork_source_message_id: str | None
    initial_head_message_id: str
    current_head_message_id: str
    created_by_actor_id: str
    created_at_us: int
    created_conversation_sequence: int
    head_version: int
    schema_version: int
    state: str
    archived_at_us: int | None
    tombstoned_at_us: int | None


@dataclass(frozen=True, slots=True)
class BranchHeadEvent:
    workspace_id: str
    conversation_id: str
    branch_id: str
    event_id: str
    head_version: int
    previous_head_message_id: str | None
    new_head_message_id: str
    cause: str
    command_id: str
    graph_revision: int
    conversation_sequence: int
    actor_id: str
    occurred_at_us: int
    schema_version: int


@dataclass(frozen=True, slots=True)
class ViewState:
    workspace_id: str
    conversation_id: str
    actor_id: str
    device_id: str
    active_branch_id: str
    focused_message_id: str | None
    last_seen_graph_revision: int
    schema_version: int
    version: int
    updated_at_us: int


@dataclass(frozen=True, slots=True)
class Draft:
    workspace_id: str
    conversation_id: str
    actor_id: str
    device_id: str
    draft_id: str
    mode: str
    source_message_id: str | None
    text_content: str
    references: tuple[Any, ...]
    target: Mapping[str, Any] | None
    stashed_from_draft_id: str | None
    schema_version: int
    version: int
    updated_at_us: int
    expires_at_us: int | None


@dataclass(frozen=True, slots=True)
class QueuedSubmission:
    workspace_id: str
    conversation_id: str
    actor_id: str
    queued_submission_id: str
    queue_sequence: int
    branch_id: str
    editable_parts: tuple[Any, ...]
    references: tuple[Any, ...]
    idempotency_key: str
    state: str
    version: int
    claimed_by: str | None
    claim_epoch: int | None
    claim_expires_at_us: int | None
    submitted_message_id: str | None
    submitted_generation_job_id: str | None
    sanitized_error_code: str | None
    sanitized_error_detail: str | None
    created_at_us: int
    updated_at_us: int
    #: The host-authorized Provider route pinned at enqueue time (0074); both or neither.
    provider_connection_id: str | None = None
    provider_model_id: str | None = None


@dataclass(frozen=True, slots=True)
class GenerationJob:
    workspace_id: str
    conversation_id: str
    branch_id: str
    trigger_message_id: str
    generation_job_id: str
    state: str
    graph_revision_observed: int
    idempotency_key: str
    current_attempt_id: str | None
    result_message_id: str | None
    lease_owner: str | None
    lease_epoch: int
    lease_expires_at_us: int | None
    heartbeat_at_us: int | None
    last_event_sequence: int
    sanitized_error_code: str | None
    sanitized_error_detail: str | None
    schema_version: int
    created_at_us: int
    updated_at_us: int
    started_at_us: int | None
    finished_at_us: int | None
    #: The Provider route snapshotted onto the job (0074); both or neither. Neither
    #: means the executor's startup configuration, the pre-0074 behaviour.
    provider_connection_id: str | None = None
    provider_model_id: str | None = None


@dataclass(frozen=True, slots=True)
class GenerationAttempt:
    workspace_id: str
    conversation_id: str
    generation_job_id: str
    generation_attempt_id: str
    attempt_number: int
    retry_of_attempt_id: str | None
    state: str
    provider_invocation_id: str | None
    schema_version: int
    started_at_us: int
    ended_at_us: int | None


@dataclass(frozen=True, slots=True)
class GenerationEvent:
    workspace_id: str
    conversation_id: str
    branch_id: str
    generation_job_id: str
    generation_attempt_id: str | None
    event_id: str
    event_type: str
    generation_event_sequence: int
    trigger_message_id: str
    result_message_id: str | None
    provider_event_id: str | None
    cursor: str
    payload: Mapping[str, Any]
    occurred_at_us: int
    schema_version: int


@dataclass(frozen=True, slots=True)
class GenerationJobStatusProjection:
    workspace_id: str
    conversation_id: str
    generation_job_id: str
    state: str
    current_attempt_id: str | None
    result_message_id: str | None
    sanitized_error_code: str | None
    sanitized_error_detail: str | None
    version: int
    schema_version: int
    updated_at_us: int
    finished_at_us: int | None
    #: R151.C2 (0080): advances only when the job's lifecycle does -- never on a
    #: streamed delta or a lease renewal, which advance `version` alone.
    control_revision: int = 1


@dataclass(frozen=True, slots=True)
class GenerationAttemptOutcome:
    workspace_id: str
    conversation_id: str
    generation_job_id: str
    generation_attempt_id: str
    terminal_state: str
    result_message_id: str | None
    provider_event_id: str | None
    retryable: bool
    sanitized_error_code: str | None
    sanitized_error_detail: str | None
    schema_version: int
    occurred_at_us: int


@dataclass(frozen=True, slots=True)
class GenerationTextChunk:
    workspace_id: str
    conversation_id: str
    generation_job_id: str
    generation_attempt_id: str
    chunk_ordinal: int
    provider_event_id: str | None
    text_content: str
    content_hash: str
    schema_version: int
    occurred_at_us: int


@dataclass(frozen=True, slots=True)
class GenerationReasoningSummary:
    workspace_id: str
    conversation_id: str
    generation_job_id: str
    generation_attempt_id: str
    summary_ordinal: int
    provider_event_id: str | None
    provider_part_id: str
    provider_step_id: str
    summary_text: str
    content_hash: str
    schema_version: int
    occurred_at_us: int


@dataclass(frozen=True, slots=True)
class GenerationStructuredOutput:
    workspace_id: str
    conversation_id: str
    generation_job_id: str
    generation_attempt_id: str
    output_ordinal: int
    provider_event_id: str | None
    schema_ref: str
    output: Mapping[str, Any]
    content_hash: str
    schema_version: int
    occurred_at_us: int


@dataclass(frozen=True, slots=True)
class RequestManifest:
    workspace_id: str
    conversation_id: str
    branch_id: str
    generation_job_id: str
    generation_attempt_id: str
    trigger_message_id: str
    provider_invocation_id: str
    request_manifest_id: str
    idempotency_key: str
    schema_version: int
    manifest_digest: str
    manifest_body: Mapping[str, Any]
    created_at_us: int


@dataclass(frozen=True, slots=True)
class ProviderInvocation:
    """One `omnivia_provider_invocations` row (0028): the identity of a provider call.

    Identity only. It names the Chat Generation Attempt it drives (`generation_attempt_id`)
    and the route it was configured with; a provider's transport Attempts and lifecycle
    live in 0028's other tables and are not read here.
    """

    workspace_id: str
    invocation_id: str
    conversation_id: str
    job_id: str
    generation_attempt_id: str
    operation: str
    configured_connection_id: str
    configured_model_id: str
    created_at_us: int


@dataclass(frozen=True, slots=True)
class ChatTurn:
    workspace_id: str
    conversation_id: str
    branch_id: str
    generation_job_id: str
    generation_attempt_id: str
    turn_id: str
    state: str
    current_step_id: str | None
    version: int
    schema_version: int
    created_at_us: int
    updated_at_us: int
    finished_at_us: int | None


@dataclass(frozen=True, slots=True)
class ChatTurnStep:
    workspace_id: str
    conversation_id: str
    turn_id: str
    step_id: str
    generation_job_id: str
    generation_attempt_id: str
    step_ordinal: int
    step_kind: str
    state: str
    version: int
    schema_version: int
    created_at_us: int
    updated_at_us: int
    finished_at_us: int | None


@dataclass(frozen=True, slots=True)
class ChatToolCall:
    workspace_id: str
    conversation_id: str
    turn_id: str
    step_id: str
    generation_job_id: str
    generation_attempt_id: str
    tool_call_id: str
    tool_name: str
    tool_version: str
    registry_ref: str
    state: str
    policy_state: str
    proposed_arguments: Mapping[str, Any]
    proposed_arguments_digest: str
    post_policy_arguments: Mapping[str, Any] | None
    post_policy_arguments_digest: str | None
    executed_arguments_digest: str | None
    result_id: str | None
    failure_code: str | None
    version: int
    schema_version: int
    created_at_us: int
    updated_at_us: int
    finished_at_us: int | None


@dataclass(frozen=True, slots=True)
class ChatToolLifecycleEvent:
    """One `omnivia_chat_tool_lifecycle_events` row (0071): a C8 state of one tool call."""

    workspace_id: str
    tool_call_id: str
    lifecycle_sequence: int
    state: str
    wait_id: str | None
    agent_run_id: str | None
    reason_code: str | None
    result_id: str | None
    evidence_refs: tuple[str, ...]
    artifact_refs: tuple[str, ...]
    occurred_at_us: int
    schema_version: int


@dataclass(frozen=True, slots=True)
class ChatWaitDecision:
    """One `omnivia_chat_wait_decisions` row (0071): the single command that decided a wait."""

    workspace_id: str
    wait_id: str
    command_id: str
    command_kind: str
    actor_id: str
    outcome: str
    request_version: int
    target_action_digest: str | None
    target_resource_revision: int | None
    authorization_basis: str
    request_digest: str
    answer_digest: str | None
    answer_bytes: int | None
    audit_ref: str | None
    decided_at_us: int
    schema_version: int


@dataclass(frozen=True, slots=True)
class ChatToolResult:
    workspace_id: str
    conversation_id: str
    turn_id: str
    step_id: str
    generation_job_id: str
    generation_attempt_id: str
    tool_call_id: str
    result_id: str
    status: str
    result_payload: Mapping[str, Any]
    result_digest: str
    schema_version: int
    created_at_us: int


@dataclass(frozen=True, slots=True)
class QueueOrderProjection:
    workspace_id: str
    conversation_id: str
    queued_submission_id: str
    queue_position: int
    version: int
    updated_by_actor_id: str
    updated_at_us: int


@dataclass(frozen=True, slots=True)
class QueuePause:
    """An open pause on one path's queue (0081, R151.D3) and the answer that set it."""

    workspace_id: str
    conversation_id: str
    branch_id: str
    generation_job_id: str
    cause: str
    paused_at_us: int
    #: The path's monotonic pause revision: what `ResumeQueue` must state.
    pause_sequence: int


@dataclass(frozen=True, slots=True)
class ActiveQueueEntry:
    """One actor's active (`queued`) submission, joined to its order projection.

    Both optimistic tokens travel together because a caller acting on this row --
    updating its content or reordering it -- needs both: `submission.version` for
    :func:`update_queued_submission_content`, `order.version` for
    :func:`update_queue_order_projection`. Never returned for a cancelled,
    claimed, submitted or failed row, and never for another actor's.

    `generation_job_id` is the row's own drained job where one exists and `None`
    otherwise -- see :func:`read_active_queue_for_actor` for the exact correlation
    and what it is verified against.
    """

    submission: QueuedSubmission
    order: QueueOrderProjection
    generation_job_id: str | None = None


@dataclass(frozen=True, slots=True)
class OutboxEntry:
    workspace_id: str
    outbox_cursor: int
    domain_event_id: str
    event_kind: str
    conversation_id: str | None
    generation_job_id: str | None
    payload: Mapping[str, Any]
    delivery_state: str
    delivery_attempts: int
    next_delivery_after_us: int | None
    delivered_at_us: int | None
    retained_until_us: int | None
    created_at_us: int


@dataclass(frozen=True, slots=True)
class Direction:
    """One `omnivia_chat_directions` row; every column decoded one-for-one.

    `content` is the verified canonical object and `content_digest` keeps the
    prefixed storage form (`sha256:<64 hex>`); the bare public `contentHash` is a
    later service projection.
    """

    workspace_id: str
    conversation_id: str
    branch_id: str
    generation_job_id: str
    target_attempt_id: str
    direction_id: str
    direction_sequence: int
    actor_id: str
    state: str
    version: int
    content: Mapping[str, Any]
    content_digest: str
    requested_boundary: str
    effective_boundary: str | None
    supersedes_direction_id: str | None
    superseded_by_direction_id: str | None
    applied_attempt_id: str | None
    applied_provider_invocation_id: str | None
    applied_request_manifest_id: str | None
    applied_iteration: int | None
    terminal_reason: Mapping[str, Any] | None
    schema_version: int
    created_at_us: int
    updated_at_us: int
    terminal_at_us: int | None


@dataclass(frozen=True, slots=True)
class GenerationContinuation:
    workspace_id: str
    conversation_id: str
    generation_job_id: str
    continuation_id: str
    prior_attempt_id: str
    next_attempt_id: str
    direction_id: str
    direction_version: int
    provider_finish_id: str
    prior_output_digest: str
    schema_version: int
    created_at_us: int


@dataclass(frozen=True, slots=True)
class ConversationSnapshotInputs:
    """Everything an authoritative Conversation snapshot is composed from, at one
    revision.

    The rows, not a contract shape: this module owns no Chat Contract document, so
    the caller (`service/chat_snapshot.py`) is what turns these into a
    `ConversationSnapshotResult`. `path` is the selected branch's real message
    path -- the parent chain walked back from the branch head and reversed --
    rather than every message that happens to name the branch, because that chain
    is what a snapshot publishes.
    """

    conversation: Conversation
    branch: Branch | None
    view_state: ViewState | None
    path: tuple[Message, ...]
    parts_by_message_id: Mapping[str, tuple[MessagePart, ...]]
    generation_job_ids: tuple[str, ...]
    generation_job_ids_truncated: bool
    queued_submissions: tuple[ActiveQueueEntry, ...]
    queued_submissions_truncated: bool
    drafts: tuple[Draft, ...] = ()
    #: The authenticated actor's private feedback records, read in the same
    #: revision window and filtered to the selected path by the projector.
    message_feedback: tuple[MessageFeedback, ...] = ()
    #: C8. This conversation's tool calls, bounded, inside the SAME revision
    #: window as everything else here -- read within the one authoritative read
    #: rather than fetched afterwards, which is what keeps a snapshot exactly
    #: one observation of one revision. Defaulted so no existing construction
    #: site changes.
    tool_calls: tuple[ChatToolCall, ...] = ()
    tool_calls_truncated: bool = False
    #: B1 (R151.D9). This conversation's turns, bounded, read in the SAME revision
    #: window: a turn and the message it produced share a generation job, which is
    #: how a reader attributes a turn's tool calls to that message.
    turns: tuple[ChatTurn, ...] = ()
    #: R151.D3: the selected path's open queue pause, read in this same window.
    queue_pause: QueuePause | None = None


# --- writer -----------------------------------------------------------------------


#: One provider usage observation, as the provider reported it.
USAGE_REPORTED: Final = "reported"
#: The provider gave no counts. Recorded so "we do not know" never becomes "it was zero".
USAGE_UNAVAILABLE: Final = "unavailable"


@dataclass(frozen=True, slots=True)
class ProviderUsageObservation:
    """One append-only usage fact, for the invocation it names."""

    usage_id: str
    generation_job_id: str
    generation_attempt_id: str
    provider_invocation_id: str
    workflow_run_id: str | None
    usage_state: str
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None
    reasoning_tokens: int | None
    reported_at_us: int


@dataclass(frozen=True, slots=True)
class ChatWriter:
    """Every Chat write, issued into a transaction that is already open.

    Not constructible usefully on its own: :func:`chat_writer` and
    :func:`transaction_local_writer` are what hand one out, matching
    `agent_runtime.RuntimeWriter`. The workspace is bound at construction, because a
    composition is one workspace's work.
    """

    connection: sqlite3.Connection
    workspace_id: str

    # --- append: immutable facts, and the first row of a mutable projection -----

    def append_provider_usage_observation(self, observation: ProviderUsageObservation) -> None:
        """Record one invocation's usage, once.

        The counts are the provider's, not a derivation: a caller must say `unavailable`
        with NULLs rather than pass zeros, so the row cannot claim a free invocation. The
        table is append-only and unique per invocation, so a second report is a conflict
        at the schema rather than an amendment here.
        """
        reported = observation.usage_state == USAGE_REPORTED
        if reported and (observation.input_tokens is None or observation.output_tokens is None):
            raise ValueError("a reported usage observation must carry input and output counts")
        if not reported and observation.usage_state != USAGE_UNAVAILABLE:
            raise ValueError(f"{observation.usage_state!r} is not a usage state")
        if not reported and (
            observation.input_tokens is not None or observation.output_tokens is not None
        ):
            raise ValueError("an unavailable usage observation must carry no counts")
        for name, value in (
            ("input_tokens", observation.input_tokens),
            ("output_tokens", observation.output_tokens),
            ("cached_input_tokens", observation.cached_input_tokens),
            ("reasoning_tokens", observation.reasoning_tokens),
        ):
            if value is not None and (not isinstance(value, int) or value < 0):
                raise ValueError(f"{name} must be a non-negative integer or absent")
        self.connection.execute(
            "INSERT INTO omnivia_provider_usage_observations "
            "(workspace_id, usage_id, generation_job_id, generation_attempt_id, "
            "provider_invocation_id, workflow_run_id, usage_state, input_tokens, "
            "output_tokens, cached_input_tokens, reasoning_tokens, reported_at_us, "
            "schema_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                self.workspace_id,
                observation.usage_id,
                observation.generation_job_id,
                observation.generation_attempt_id,
                observation.provider_invocation_id,
                observation.workflow_run_id,
                observation.usage_state,
                observation.input_tokens,
                observation.output_tokens,
                observation.cached_input_tokens,
                observation.reasoning_tokens,
                observation.reported_at_us,
            ),
        )

    def append_conversation(
        self,
        *,
        conversation_id: str,
        state: str,
        graph_revision: int,
        latest_conversation_sequence: int,
        schema_version: int,
        created_by_actor_id: str,
        created_at_us: int,
        updated_at_us: int,
        title: str | None = None,
        title_source: str | None = None,
        default_branch_id: str | None = None,
        archived_at_us: int | None = None,
        tombstoned_at_us: int | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_conversations "
            "(workspace_id, conversation_id, title, title_source, state, "
            "default_branch_id, graph_revision, latest_conversation_sequence, "
            "schema_version, created_by_actor_id, created_at_us, updated_at_us, "
            "archived_at_us, tombstoned_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                title,
                title_source,
                state,
                default_branch_id,
                graph_revision,
                latest_conversation_sequence,
                schema_version,
                created_by_actor_id,
                created_at_us,
                updated_at_us,
                archived_at_us,
                tombstoned_at_us,
            ),
        )

    def append_message(
        self,
        *,
        message_id: str,
        conversation_id: str,
        role: str,
        author_type: str,
        conversation_sequence: int,
        schema_version: int,
        content_hash: str,
        completion_status: str,
        visibility: str,
        created_at_us: int,
        committed_at_us: int,
        parent_message_id: str | None = None,
        author_id: str | None = None,
        created_on_branch_id: str | None = None,
        generation_job_id: str | None = None,
        tombstoned_at_us: int | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_messages "
            "(workspace_id, conversation_id, message_id, parent_message_id, role, "
            "author_type, author_id, conversation_sequence, schema_version, "
            "content_hash, completion_status, visibility, created_on_branch_id, "
            "generation_job_id, created_at_us, committed_at_us, tombstoned_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                message_id,
                parent_message_id,
                role,
                author_type,
                author_id,
                conversation_sequence,
                schema_version,
                content_hash,
                completion_status,
                visibility,
                created_on_branch_id,
                generation_job_id,
                created_at_us,
                committed_at_us,
                tombstoned_at_us,
            ),
        )

    def append_message_part(
        self,
        *,
        part_id: str,
        message_id: str,
        conversation_id: str,
        part_index: int,
        part_type: str,
        schema_version: int,
        visibility: str,
        payload: Mapping[str, Any],
        content_hash: str,
        created_at_us: int,
        provenance: str | None = None,
    ) -> None:
        if not frame_safe_payload(payload):
            raise StorageError(
                "a message part payload nests too deeply, or holds a number, for a reply to carry"
            )
        self.connection.execute(
            "INSERT INTO omnivia_chat_message_parts "
            "(workspace_id, conversation_id, message_id, part_id, part_index, "
            "part_type, schema_version, visibility, payload_json, provenance, "
            "content_hash, created_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                message_id,
                part_id,
                part_index,
                part_type,
                schema_version,
                visibility,
                _canonical_json_object(payload),
                provenance,
                content_hash,
                created_at_us,
            ),
        )

    def insert_message_feedback(
        self,
        *,
        conversation_id: str,
        message_id: str,
        actor_id: str,
        reaction: str,
        reasons: Sequence[str],
        note: str | None,
        created_at_us: int,
        schema_version: int = 1,
        version: int = 1,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_message_feedback "
            "(workspace_id, conversation_id, message_id, actor_id, reaction, "
            "reasons_json, note_text, schema_version, version, created_at_us, "
            "updated_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                message_id,
                actor_id,
                reaction,
                _canonical_json_array(reasons),
                note,
                schema_version,
                version,
                created_at_us,
                created_at_us,
            ),
        )

    def append_message_derivation(
        self,
        *,
        conversation_id: str,
        source_message_id: str,
        derived_message_id: str,
        derivation_kind: str,
        created_by_actor_id: str,
        created_at_us: int,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_message_derivations "
            "(workspace_id, conversation_id, source_message_id, derived_message_id, "
            "derivation_kind, created_by_actor_id, created_at_us, metadata_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                source_message_id,
                derived_message_id,
                derivation_kind,
                created_by_actor_id,
                created_at_us,
                None if metadata is None else _canonical_json_object(metadata),
            ),
        )

    def append_branch(
        self,
        *,
        branch_id: str,
        conversation_id: str,
        origin_kind: str,
        initial_head_message_id: str,
        created_by_actor_id: str,
        created_at_us: int,
        created_conversation_sequence: int,
        schema_version: int,
        state: str = "open",
        created_from_branch_id: str | None = None,
        fork_parent_message_id: str | None = None,
        fork_source_message_id: str | None = None,
    ) -> None:
        """Insert a branch. 0029 requires `head_version = 1` and `current_head =
        initial_head` at creation, so both are fixed here rather than accepted as
        parameters a caller could get wrong.
        """
        self.connection.execute(
            "INSERT INTO omnivia_chat_message_branches "
            "(workspace_id, conversation_id, branch_id, origin_kind, "
            "created_from_branch_id, fork_parent_message_id, fork_source_message_id, "
            "initial_head_message_id, current_head_message_id, created_by_actor_id, "
            "created_at_us, created_conversation_sequence, head_version, "
            "schema_version, state) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                branch_id,
                origin_kind,
                created_from_branch_id,
                fork_parent_message_id,
                fork_source_message_id,
                initial_head_message_id,
                initial_head_message_id,
                created_by_actor_id,
                created_at_us,
                created_conversation_sequence,
                schema_version,
                state,
            ),
        )

    def append_branch_head_event(
        self,
        *,
        event_id: str,
        conversation_id: str,
        branch_id: str,
        head_version: int,
        new_head_message_id: str,
        cause: str,
        command_id: str,
        graph_revision: int,
        conversation_sequence: int,
        actor_id: str,
        occurred_at_us: int,
        schema_version: int,
        previous_head_message_id: str | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_branch_head_events "
            "(workspace_id, conversation_id, branch_id, event_id, head_version, "
            "previous_head_message_id, new_head_message_id, cause, command_id, "
            "graph_revision, conversation_sequence, actor_id, occurred_at_us, "
            "schema_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                branch_id,
                event_id,
                head_version,
                previous_head_message_id,
                new_head_message_id,
                cause,
                command_id,
                graph_revision,
                conversation_sequence,
                actor_id,
                occurred_at_us,
                schema_version,
            ),
        )

    def insert_view_state(
        self,
        *,
        conversation_id: str,
        actor_id: str,
        active_branch_id: str,
        last_seen_graph_revision: int,
        schema_version: int,
        updated_at_us: int,
        device_id: str = "",
        focused_message_id: str | None = None,
        version: int = 1,
    ) -> None:
        """First write of one actor/device's view-state row; later writes are
        :meth:`update_view_state`.
        """
        self.connection.execute(
            "INSERT INTO omnivia_chat_conversation_view_states "
            "(workspace_id, conversation_id, actor_id, device_id, active_branch_id, "
            "focused_message_id, last_seen_graph_revision, schema_version, version, "
            "updated_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                actor_id,
                device_id,
                active_branch_id,
                focused_message_id,
                last_seen_graph_revision,
                schema_version,
                version,
                updated_at_us,
            ),
        )

    def insert_draft(
        self,
        *,
        draft_id: str,
        conversation_id: str,
        actor_id: str,
        mode: str,
        text_content: str,
        references: Sequence[Any],
        schema_version: int,
        updated_at_us: int,
        device_id: str = "",
        source_message_id: str | None = None,
        target: Mapping[str, Any] | None = None,
        stashed_from_draft_id: str | None = None,
        version: int = 1,
        expires_at_us: int | None = None,
    ) -> None:
        """First write of one actor/device/mode's draft row; later writes are
        :meth:`update_draft`.
        """
        self.connection.execute(
            "INSERT INTO omnivia_chat_drafts "
            "(workspace_id, conversation_id, actor_id, device_id, draft_id, mode, "
            "source_message_id, text_content, references_json, target_json, "
            "stashed_from_draft_id, schema_version, version, updated_at_us, "
            "expires_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                actor_id,
                device_id,
                draft_id,
                mode,
                source_message_id,
                text_content,
                _canonical_json_array(references),
                None if target is None else _canonical_json_object(target),
                stashed_from_draft_id,
                schema_version,
                version,
                updated_at_us,
                expires_at_us,
            ),
        )

    def append_queued_submission(
        self,
        *,
        queued_submission_id: str,
        conversation_id: str,
        actor_id: str,
        queue_sequence: int,
        branch_id: str,
        editable_parts: Sequence[Any],
        references: Sequence[Any],
        idempotency_key: str,
        created_at_us: int,
        updated_at_us: int,
        version: int = 1,
        provider_connection_id: str | None = None,
        provider_model_id: str | None = None,
    ) -> None:
        """0029 requires a queued submission to be inserted in `queued` state, so
        that is fixed here rather than accepted as a parameter.
        """
        self.connection.execute(
            "INSERT INTO omnivia_chat_queued_submissions "
            "(workspace_id, conversation_id, actor_id, queued_submission_id, "
            "queue_sequence, branch_id, editable_parts_json, references_json, "
            "idempotency_key, state, version, created_at_us, updated_at_us, "
            "provider_connection_id, provider_model_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                actor_id,
                queued_submission_id,
                queue_sequence,
                branch_id,
                _canonical_json_array(editable_parts),
                _canonical_json_array(references),
                idempotency_key,
                version,
                created_at_us,
                updated_at_us,
                provider_connection_id,
                provider_model_id,
            ),
        )

    def append_generation_job(
        self,
        *,
        generation_job_id: str,
        conversation_id: str,
        branch_id: str,
        trigger_message_id: str,
        graph_revision_observed: int,
        idempotency_key: str,
        schema_version: int,
        created_at_us: int,
        updated_at_us: int,
        lease_epoch: int = 0,
        last_event_sequence: int = 0,
        provider_connection_id: str | None = None,
        provider_model_id: str | None = None,
    ) -> None:
        """0029 requires a generation job to be inserted in `queued` state, so that
        is fixed here rather than accepted as a parameter.
        """
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_jobs "
            "(workspace_id, conversation_id, branch_id, trigger_message_id, "
            "generation_job_id, state, graph_revision_observed, idempotency_key, "
            "lease_epoch, last_event_sequence, schema_version, created_at_us, "
            "updated_at_us, provider_connection_id, provider_model_id) "
            "VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                branch_id,
                trigger_message_id,
                generation_job_id,
                graph_revision_observed,
                idempotency_key,
                lease_epoch,
                last_event_sequence,
                schema_version,
                created_at_us,
                updated_at_us,
                provider_connection_id,
                provider_model_id,
            ),
        )

    def append_generation_attempt(
        self,
        *,
        generation_attempt_id: str,
        conversation_id: str,
        generation_job_id: str,
        attempt_number: int,
        state: str,
        schema_version: int,
        started_at_us: int,
        retry_of_attempt_id: str | None = None,
        provider_invocation_id: str | None = None,
        ended_at_us: int | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_attempts "
            "(workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
            "attempt_number, retry_of_attempt_id, state, provider_invocation_id, "
            "schema_version, started_at_us, ended_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                generation_job_id,
                generation_attempt_id,
                attempt_number,
                retry_of_attempt_id,
                state,
                provider_invocation_id,
                schema_version,
                started_at_us,
                ended_at_us,
            ),
        )

    def settle_generation_attempt(
        self,
        *,
        generation_attempt_id: str,
        state: str,
        ended_at_us: int,
    ) -> bool:
        """Record the one end a running attempt has. False when it already ended.

        The attempt row is the attempt's own statement of how and when it stopped, so it
        is written from the same terminal fact that writes the outcome, in the same
        transaction. 0083 admits exactly one transition -- `running` to a terminal state,
        with an end -- so the `state = 'running'` predicate is the whole idempotence
        argument: a replayed settlement matches no row, changes nothing, and reports it,
        and the end already recorded is never moved.

        The end may not be recorded before the start, and 0029's CHECK says so. A terminal
        fact stamped by a caller whose clock is behind the attempt's own start therefore
        settles at the start rather than failing the whole generation: a skew reads as a
        zero-length tail, while refusing the write would leave the attempt `running`
        forever -- the exact defect settlement exists to remove. The true stamp is still on
        the outcome row, which has no ordering constraint.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_generation_attempts "
            "SET state = ?, ended_at_us = MAX(?, started_at_us) "
            "WHERE workspace_id = ? AND generation_attempt_id = ? AND state = 'running'",
            (state, ended_at_us, self.workspace_id, generation_attempt_id),
        )
        return cursor.rowcount == 1

    def append_generation_event(
        self,
        *,
        event_id: str,
        conversation_id: str,
        branch_id: str,
        generation_job_id: str,
        event_type: str,
        generation_event_sequence: int,
        trigger_message_id: str,
        cursor: str,
        payload: Mapping[str, Any],
        occurred_at_us: int,
        schema_version: int,
        generation_attempt_id: str | None = None,
        result_message_id: str | None = None,
        provider_event_id: str | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_events "
            "(workspace_id, conversation_id, branch_id, generation_job_id, "
            "generation_attempt_id, event_id, event_type, generation_event_sequence, "
            "trigger_message_id, result_message_id, provider_event_id, cursor, "
            "payload_json, occurred_at_us, schema_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                branch_id,
                generation_job_id,
                generation_attempt_id,
                event_id,
                event_type,
                generation_event_sequence,
                trigger_message_id,
                result_message_id,
                provider_event_id,
                cursor,
                _canonical_json_object(payload),
                occurred_at_us,
                schema_version,
            ),
        )

    def insert_generation_job_status_projection(
        self,
        *,
        generation_job_id: str,
        conversation_id: str,
        state: str,
        updated_at_us: int,
        current_attempt_id: str | None = None,
        result_message_id: str | None = None,
        sanitized_error_code: str | None = None,
        sanitized_error_detail: str | None = None,
        version: int = 1,
        schema_version: int = 1,
        finished_at_us: int | None = None,
    ) -> None:
        """First write of 0030's retry-aware generation-job projection.

        Migration 0029 stays immutable about its job state set; 0030 carries the
        successor projection that can pause a failed attempt as `retryable` and
        later resume the same job with a new attempt.
        """
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_job_status_projection "
            "(workspace_id, conversation_id, generation_job_id, state, "
            "current_attempt_id, result_message_id, sanitized_error_code, "
            "sanitized_error_detail, version, schema_version, updated_at_us, "
            "finished_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                generation_job_id,
                state,
                current_attempt_id,
                result_message_id,
                sanitized_error_code,
                sanitized_error_detail,
                version,
                schema_version,
                updated_at_us,
                finished_at_us,
            ),
        )

    def append_generation_attempt_outcome(
        self,
        *,
        conversation_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        terminal_state: str,
        retryable: bool,
        occurred_at_us: int,
        result_message_id: str | None = None,
        provider_event_id: str | None = None,
        sanitized_error_code: str | None = None,
        sanitized_error_detail: str | None = None,
        schema_version: int = 1,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_attempt_outcomes "
            "(workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
            "terminal_state, result_message_id, provider_event_id, retryable, "
            "sanitized_error_code, sanitized_error_detail, schema_version, "
            "occurred_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                generation_job_id,
                generation_attempt_id,
                terminal_state,
                result_message_id,
                provider_event_id,
                1 if retryable else 0,
                sanitized_error_code,
                sanitized_error_detail,
                schema_version,
                occurred_at_us,
            ),
        )

    def append_generation_text_chunk(
        self,
        *,
        conversation_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        chunk_ordinal: int,
        text_content: str,
        content_hash: str,
        occurred_at_us: int,
        provider_event_id: str | None = None,
        schema_version: int = 1,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_text_chunks "
            "(workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
            "chunk_ordinal, provider_event_id, text_content, content_hash, "
            "schema_version, occurred_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                generation_job_id,
                generation_attempt_id,
                chunk_ordinal,
                provider_event_id,
                text_content,
                content_hash,
                schema_version,
                occurred_at_us,
            ),
        )

    def append_generation_reasoning_summary(
        self,
        *,
        conversation_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        summary_ordinal: int,
        provider_part_id: str,
        provider_step_id: str,
        summary_text: str,
        content_hash: str,
        occurred_at_us: int,
        provider_event_id: str | None = None,
        schema_version: int = 1,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_reasoning_summaries "
            "(workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
            "summary_ordinal, provider_event_id, provider_part_id, provider_step_id, "
            "summary_text, content_hash, schema_version, occurred_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                generation_job_id,
                generation_attempt_id,
                summary_ordinal,
                provider_event_id,
                provider_part_id,
                provider_step_id,
                summary_text,
                content_hash,
                schema_version,
                occurred_at_us,
            ),
        )

    def append_generation_structured_output(
        self,
        *,
        conversation_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        output_ordinal: int,
        schema_ref: str,
        output: Mapping[str, Any],
        occurred_at_us: int,
        provider_event_id: str | None = None,
        schema_version: int = 1,
    ) -> None:
        output_json = _canonical_json_object(output)
        content_hash = "sha256:" + sha256(output_json.encode("utf-8")).hexdigest()
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_structured_outputs "
            "(workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
            "output_ordinal, provider_event_id, schema_ref, output_json, content_hash, "
            "schema_version, occurred_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                generation_job_id,
                generation_attempt_id,
                output_ordinal,
                provider_event_id,
                schema_ref,
                output_json,
                content_hash,
                schema_version,
                occurred_at_us,
            ),
        )

    def append_request_manifest(
        self,
        *,
        conversation_id: str,
        branch_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        trigger_message_id: str,
        provider_invocation_id: str,
        request_manifest_id: str,
        idempotency_key: str,
        manifest_body: Mapping[str, Any],
        created_at_us: int,
        schema_version: int = 1,
        manifest_digest: str | None = None,
    ) -> None:
        digest = (
            _canonical_json_object_digest(manifest_body)
            if manifest_digest is None
            else manifest_digest
        )
        self.connection.execute(
            "INSERT INTO omnivia_chat_request_manifests "
            "(workspace_id, conversation_id, branch_id, generation_job_id, "
            "generation_attempt_id, trigger_message_id, provider_invocation_id, "
            "request_manifest_id, idempotency_key, schema_version, manifest_digest, "
            "request_manifest_body_json, created_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                branch_id,
                generation_job_id,
                generation_attempt_id,
                trigger_message_id,
                provider_invocation_id,
                request_manifest_id,
                idempotency_key,
                schema_version,
                digest,
                _canonical_json_object(manifest_body),
                created_at_us,
            ),
        )

    def append_provider_invocation(
        self,
        *,
        invocation_id: str,
        conversation_id: str,
        job_id: str,
        generation_attempt_id: str,
        configured_connection_id: str,
        configured_model_id: str,
        created_at_us: int,
    ) -> ProviderInvocation:
        """Write one provider-invocation identity (0028), or return the identical one.

        `operation` is fixed at `language.stream`, the only value 0028 admits, so it is
        no parameter. The row is append-only: an identity already durable under
        `invocation_id` is this write's replay, and is returned with nothing written when
        everything but `created_at_us` is the same. Any other difference is
        :class:`ProviderInvocationConflict`. The identifiers and the time are held to
        0028's bounds first, so an out-of-bounds value writes nothing and names the field.
        """
        if (
            isinstance(created_at_us, bool)
            or not isinstance(created_at_us, int)
            or created_at_us <= 0
        ):
            raise StorageError(
                "a provider invocation creation time is not a positive integer"
            )
        candidate = ProviderInvocation(
            workspace_id=self.workspace_id,
            invocation_id=_require_provider_identifier("invocation id", invocation_id),
            conversation_id=_require_provider_identifier(
                "conversation id", conversation_id
            ),
            job_id=_require_provider_identifier("job id", job_id),
            generation_attempt_id=_require_provider_identifier(
                "generation attempt id", generation_attempt_id
            ),
            operation="language.stream",
            configured_connection_id=_require_provider_identifier(
                "configured connection id", configured_connection_id
            ),
            configured_model_id=_require_provider_identifier(
                "configured model id",
                configured_model_id,
                limit=256,
                body=_MODEL_IDENTIFIER_BODY,
            ),
            created_at_us=created_at_us,
        )
        existing = read_provider_invocation(
            self.connection, workspace_id=self.workspace_id, invocation_id=invocation_id
        )
        if existing is not None:
            if replace(existing, created_at_us=created_at_us) != candidate:
                raise ProviderInvocationConflict(
                    f"provider invocation {invocation_id!r} already names a different identity"
                )
            return existing
        self.connection.execute(
            "INSERT INTO omnivia_provider_invocations "
            "(workspace_id, invocation_id, conversation_id, job_id, "
            "generation_attempt_id, operation, configured_connection_id, "
            "configured_model_id, created_at_us) "
            "VALUES (?, ?, ?, ?, ?, 'language.stream', ?, ?, ?)",
            (
                self.workspace_id,
                invocation_id,
                conversation_id,
                job_id,
                generation_attempt_id,
                configured_connection_id,
                configured_model_id,
                created_at_us,
            ),
        )
        return candidate

    def append_direction(
        self,
        *,
        direction_id: str,
        conversation_id: str,
        branch_id: str,
        generation_job_id: str,
        target_attempt_id: str,
        direction_sequence: int,
        actor_id: str,
        content: Mapping[str, Any],
        created_at_us: int,
        supersedes_direction_id: str | None = None,
        schema_version: int = 1,
    ) -> None:
        """Insert a Direction pending at version one aimed at `earliest_safe`.

        State, version, boundary, digest and every application or terminal column
        are fixed here, never caller-supplied. The digest is computed from the exact
        UTF-8 bytes stored. 0069 enforces the running-Job, contiguity and
        successor-linkage rules.

        A valid supersession MUST use one caller-held :func:`chat_writer`
        transaction: :meth:`update_direction` to `superseded` on the old row first,
        then this insert naming it in `supersedes_direction_id`, before commit. The
        two cannot be separate transactions: the insert guard needs the old row
        already superseded by the successor, and the deferred foreign key on the old
        row needs the successor present at commit.
        """
        content_json = _canonical_json_object(content)
        content_digest = "sha256:" + sha256(content_json.encode("utf-8")).hexdigest()
        self.connection.execute(
            "INSERT INTO omnivia_chat_directions "
            "(workspace_id, conversation_id, branch_id, generation_job_id, "
            "target_attempt_id, direction_id, direction_sequence, actor_id, state, "
            "version, content_json, content_digest, requested_boundary, "
            "effective_boundary, supersedes_direction_id, superseded_by_direction_id, "
            "applied_attempt_id, applied_provider_invocation_id, "
            "applied_request_manifest_id, applied_iteration, terminal_reason_json, "
            "schema_version, created_at_us, updated_at_us, terminal_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 1, ?, ?, 'earliest_safe', "
            "NULL, ?, NULL, NULL, NULL, NULL, NULL, NULL, ?, ?, ?, NULL)",
            (
                self.workspace_id,
                conversation_id,
                branch_id,
                generation_job_id,
                target_attempt_id,
                direction_id,
                direction_sequence,
                actor_id,
                content_json,
                content_digest,
                supersedes_direction_id,
                schema_version,
                created_at_us,
                created_at_us,
            ),
        )

    def append_generation_continuation(
        self,
        *,
        continuation_id: str,
        conversation_id: str,
        generation_job_id: str,
        prior_attempt_id: str,
        next_attempt_id: str,
        direction_id: str,
        direction_version: int,
        provider_finish_id: str,
        prior_output_digest: str,
        schema_version: int,
        created_at_us: int,
    ) -> None:
        """0069 requires the applied Direction and the prior Attempt's event."""
        self.connection.execute(
            "INSERT INTO omnivia_chat_generation_continuations "
            "(workspace_id, conversation_id, generation_job_id, continuation_id, "
            "prior_attempt_id, next_attempt_id, direction_id, direction_version, "
            "provider_finish_id, prior_output_digest, schema_version, created_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                generation_job_id,
                continuation_id,
                prior_attempt_id,
                next_attempt_id,
                direction_id,
                direction_version,
                provider_finish_id,
                prior_output_digest,
                schema_version,
                created_at_us,
            ),
        )

    def append_chat_turn(
        self,
        *,
        conversation_id: str,
        branch_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        turn_id: str,
        created_at_us: int,
        updated_at_us: int,
        state: str = "running",
        current_step_id: str | None = None,
        version: int = 1,
        schema_version: int = 1,
        finished_at_us: int | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_turns "
            "(workspace_id, conversation_id, branch_id, generation_job_id, "
            "generation_attempt_id, turn_id, state, current_step_id, version, "
            "schema_version, created_at_us, updated_at_us, finished_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                branch_id,
                generation_job_id,
                generation_attempt_id,
                turn_id,
                state,
                current_step_id,
                version,
                schema_version,
                created_at_us,
                updated_at_us,
                finished_at_us,
            ),
        )

    def append_chat_turn_step(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        step_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        step_ordinal: int,
        step_kind: str,
        created_at_us: int,
        updated_at_us: int,
        state: str = "proposed",
        version: int = 1,
        schema_version: int = 1,
        finished_at_us: int | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_turn_steps "
            "(workspace_id, conversation_id, turn_id, step_id, generation_job_id, "
            "generation_attempt_id, step_ordinal, step_kind, state, version, "
            "schema_version, created_at_us, updated_at_us, finished_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                turn_id,
                step_id,
                generation_job_id,
                generation_attempt_id,
                step_ordinal,
                step_kind,
                state,
                version,
                schema_version,
                created_at_us,
                updated_at_us,
                finished_at_us,
            ),
        )

    def append_chat_tool_call(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        step_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        tool_call_id: str,
        tool_name: str,
        tool_version: str,
        registry_ref: str,
        proposed_arguments: Mapping[str, Any],
        created_at_us: int,
        updated_at_us: int,
        state: str = "proposed",
        policy_state: str = "pending",
        post_policy_arguments: Mapping[str, Any] | None = None,
        executed_arguments_digest: str | None = None,
        result_id: str | None = None,
        failure_code: str | None = None,
        version: int = 1,
        schema_version: int = 1,
        finished_at_us: int | None = None,
    ) -> None:
        proposed_digest = _canonical_json_object_digest(proposed_arguments)
        post_policy_digest = (
            None
            if post_policy_arguments is None
            else _canonical_json_object_digest(post_policy_arguments)
        )
        self.connection.execute(
            "INSERT INTO omnivia_chat_tool_calls "
            "(workspace_id, conversation_id, turn_id, step_id, generation_job_id, "
            "generation_attempt_id, tool_call_id, tool_name, tool_version, "
            "registry_ref, state, policy_state, proposed_arguments_json, "
            "proposed_arguments_digest, post_policy_arguments_json, "
            "post_policy_arguments_digest, executed_arguments_digest, result_id, "
            "failure_code, version, schema_version, created_at_us, updated_at_us, "
            "finished_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                turn_id,
                step_id,
                generation_job_id,
                generation_attempt_id,
                tool_call_id,
                tool_name,
                tool_version,
                registry_ref,
                state,
                policy_state,
                _canonical_json_object(proposed_arguments),
                proposed_digest,
                None
                if post_policy_arguments is None
                else _canonical_json_object(post_policy_arguments),
                post_policy_digest,
                executed_arguments_digest,
                result_id,
                failure_code,
                version,
                schema_version,
                created_at_us,
                updated_at_us,
                finished_at_us,
            ),
        )

    def append_chat_tool_result(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        step_id: str,
        generation_job_id: str,
        generation_attempt_id: str,
        tool_call_id: str,
        result_id: str,
        status: str,
        result_payload: Mapping[str, Any],
        created_at_us: int,
        schema_version: int = 1,
        result_digest: str | None = None,
    ) -> None:
        digest = (
            _canonical_json_object_digest(result_payload)
            if result_digest is None
            else result_digest
        )
        self.connection.execute(
            "INSERT INTO omnivia_chat_tool_results "
            "(workspace_id, conversation_id, turn_id, step_id, generation_job_id, "
            "generation_attempt_id, tool_call_id, result_id, status, "
            "result_payload_json, result_digest, schema_version, created_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                turn_id,
                step_id,
                generation_job_id,
                generation_attempt_id,
                tool_call_id,
                result_id,
                status,
                _canonical_json_object(result_payload),
                digest,
                schema_version,
                created_at_us,
            ),
        )

    def append_chat_tool_lifecycle_event(
        self,
        *,
        tool_call_id: str,
        lifecycle_sequence: int,
        state: str,
        occurred_at_us: int,
        wait_id: str | None = None,
        agent_run_id: str | None = None,
        reason_code: str | None = None,
        result_id: str | None = None,
        evidence_refs: Sequence[str] = (),
        artifact_refs: Sequence[str] = (),
        schema_version: int = 1,
    ) -> None:
        """Append the next state of a tool call. The 0071 guard owns the transition rules."""
        self.connection.execute(
            "INSERT INTO omnivia_chat_tool_lifecycle_events "
            "(workspace_id, tool_call_id, lifecycle_sequence, state, wait_id, agent_run_id, "
            "reason_code, result_id, evidence_refs_json, artifact_refs_json, occurred_at_us, "
            "schema_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                tool_call_id,
                lifecycle_sequence,
                state,
                wait_id,
                agent_run_id,
                reason_code,
                result_id,
                json.dumps(list(evidence_refs), separators=(",", ":")),
                json.dumps(list(artifact_refs), separators=(",", ":")),
                occurred_at_us,
                schema_version,
            ),
        )

    def append_chat_wait_decision(
        self,
        *,
        wait_id: str,
        command_id: str,
        command_kind: str,
        actor_id: str,
        outcome: str,
        request_version: int,
        authorization_basis: str,
        request_digest: str,
        decided_at_us: int,
        target_action_digest: str | None = None,
        target_resource_revision: int | None = None,
        answer_digest: str | None = None,
        answer_bytes: int | None = None,
        audit_ref: str | None = None,
        schema_version: int = 1,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_wait_decisions "
            "(workspace_id, wait_id, command_id, command_kind, actor_id, outcome, "
            "request_version, target_action_digest, target_resource_revision, "
            "authorization_basis, request_digest, answer_digest, answer_bytes, audit_ref, "
            "decided_at_us, schema_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                wait_id,
                command_id,
                command_kind,
                actor_id,
                outcome,
                request_version,
                target_action_digest,
                target_resource_revision,
                authorization_basis,
                request_digest,
                answer_digest,
                answer_bytes,
                audit_ref,
                decided_at_us,
                schema_version,
            ),
        )

    def insert_queue_order_projection(
        self,
        *,
        queued_submission_id: str,
        conversation_id: str,
        queue_position: int,
        updated_by_actor_id: str,
        updated_at_us: int,
        version: int = 1,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_queue_order_projection "
            "(workspace_id, conversation_id, queued_submission_id, queue_position, "
            "version, updated_by_actor_id, updated_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                conversation_id,
                queued_submission_id,
                queue_position,
                version,
                updated_by_actor_id,
                updated_at_us,
            ),
        )

    def append_outbox_entry(
        self,
        *,
        outbox_cursor: int,
        domain_event_id: str,
        event_kind: str,
        payload: Mapping[str, Any],
        created_at_us: int,
        conversation_id: str | None = None,
        generation_job_id: str | None = None,
        delivery_state: str = "pending",
        delivery_attempts: int = 0,
        next_delivery_after_us: int | None = None,
        delivered_at_us: int | None = None,
        retained_until_us: int | None = None,
    ) -> None:
        self.connection.execute(
            "INSERT INTO omnivia_chat_transactional_outbox "
            "(workspace_id, outbox_cursor, domain_event_id, event_kind, "
            "conversation_id, generation_job_id, payload_json, delivery_state, "
            "delivery_attempts, next_delivery_after_us, delivered_at_us, "
            "retained_until_us, created_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                outbox_cursor,
                domain_event_id,
                event_kind,
                conversation_id,
                generation_job_id,
                _canonical_json_object(payload),
                delivery_state,
                delivery_attempts,
                next_delivery_after_us,
                delivered_at_us,
                retained_until_us,
                created_at_us,
            ),
        )

    # --- compare-and-set: mutable projections ------------------------------------

    def update_conversation(
        self,
        *,
        conversation_id: str,
        expected_graph_revision: int,
        graph_revision: int,
        latest_conversation_sequence: int,
        state: str,
        updated_at_us: int,
        title: str | None = None,
        title_source: str | None = None,
        default_branch_id: str | None = None,
        archived_at_us: int | None = None,
        tombstoned_at_us: int | None = None,
    ) -> None:
        """Replace the conversation's mutable fields, guarded by its current
        `graph_revision`. 0029 separately refuses a `graph_revision` that goes
        backwards and a terminal `state` that reopens.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_conversations SET title = ?, title_source = ?, "
            "state = ?, default_branch_id = ?, graph_revision = ?, "
            "latest_conversation_sequence = ?, updated_at_us = ?, archived_at_us = ?, "
            "tombstoned_at_us = ? "
            "WHERE workspace_id = ? AND conversation_id = ? AND graph_revision = ?",
            (
                title,
                title_source,
                state,
                default_branch_id,
                graph_revision,
                latest_conversation_sequence,
                updated_at_us,
                archived_at_us,
                tombstoned_at_us,
                self.workspace_id,
                conversation_id,
                expected_graph_revision,
            ),
        )
        _require_cas_match(cursor, "conversation", conversation_id)

    def update_branch_head(
        self,
        *,
        branch_id: str,
        expected_head_version: int,
        head_version: int,
        current_head_message_id: str,
        state: str,
        archived_at_us: int | None = None,
        tombstoned_at_us: int | None = None,
    ) -> None:
        """Advance a branch's head projection to a version 0029 requires be backed
        by a `omnivia_chat_branch_head_events` row of the same `head_version` and
        `new_head_message_id` -- appended separately, in the same transaction, via
        :meth:`append_branch_head_event`.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_message_branches SET current_head_message_id = ?, "
            "head_version = ?, state = ?, archived_at_us = ?, tombstoned_at_us = ? "
            "WHERE workspace_id = ? AND branch_id = ? AND head_version = ?",
            (
                current_head_message_id,
                head_version,
                state,
                archived_at_us,
                tombstoned_at_us,
                self.workspace_id,
                branch_id,
                expected_head_version,
            ),
        )
        _require_cas_match(cursor, "branch", branch_id)

    def update_view_state(
        self,
        *,
        conversation_id: str,
        actor_id: str,
        expected_version: int,
        active_branch_id: str,
        last_seen_graph_revision: int,
        updated_at_us: int,
        device_id: str = "",
        focused_message_id: str | None = None,
    ) -> None:
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_conversation_view_states SET active_branch_id = ?, "
            "focused_message_id = ?, last_seen_graph_revision = ?, version = ?, "
            "updated_at_us = ? "
            "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
            "AND device_id = ? AND version = ?",
            (
                active_branch_id,
                focused_message_id,
                last_seen_graph_revision,
                expected_version + 1,
                updated_at_us,
                self.workspace_id,
                conversation_id,
                actor_id,
                device_id,
                expected_version,
            ),
        )
        _require_cas_match(
            cursor, "view state", f"{conversation_id}/{actor_id}/{device_id}"
        )

    def update_message_feedback(
        self,
        *,
        message_id: str,
        actor_id: str,
        expected_version: int,
        reaction: str,
        reasons: Sequence[str],
        note: str | None,
        updated_at_us: int,
    ) -> None:
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_message_feedback SET reaction = ?, reasons_json = ?, "
            "note_text = ?, version = ?, updated_at_us = ? "
            "WHERE workspace_id = ? AND message_id = ? AND actor_id = ? AND version = ?",
            (
                reaction,
                _canonical_json_array(reasons),
                note,
                expected_version + 1,
                updated_at_us,
                self.workspace_id,
                message_id,
                actor_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "message feedback", f"{message_id}/{actor_id}")

    def update_draft(
        self,
        *,
        draft_id: str,
        expected_version: int,
        text_content: str,
        references: Sequence[Any],
        updated_at_us: int,
        target: Mapping[str, Any] | None = None,
        stashed_from_draft_id: str | None = None,
        expires_at_us: int | None = None,
    ) -> None:
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_drafts SET text_content = ?, references_json = ?, "
            "target_json = ?, stashed_from_draft_id = ?, version = ?, "
            "updated_at_us = ?, expires_at_us = ? "
            "WHERE workspace_id = ? AND draft_id = ? AND version = ?",
            (
                text_content,
                _canonical_json_array(references),
                None if target is None else _canonical_json_object(target),
                stashed_from_draft_id,
                expected_version + 1,
                updated_at_us,
                expires_at_us,
                self.workspace_id,
                draft_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "draft", draft_id)

    def update_queued_submission(
        self,
        *,
        queued_submission_id: str,
        expected_version: int,
        state: str,
        updated_at_us: int,
        claimed_by: str | None = None,
        claim_epoch: int | None = None,
        claim_expires_at_us: int | None = None,
        submitted_message_id: str | None = None,
        submitted_generation_job_id: str | None = None,
        sanitized_error_code: str | None = None,
        sanitized_error_detail: str | None = None,
    ) -> None:
        """0029 separately refuses an illegal `state` transition regardless of
        whether `expected_version` matched.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_queued_submissions SET state = ?, version = ?, "
            "claimed_by = ?, claim_epoch = ?, claim_expires_at_us = ?, "
            "submitted_message_id = ?, submitted_generation_job_id = ?, "
            "sanitized_error_code = ?, sanitized_error_detail = ?, updated_at_us = ? "
            "WHERE workspace_id = ? AND queued_submission_id = ? AND version = ?",
            (
                state,
                expected_version + 1,
                claimed_by,
                claim_epoch,
                claim_expires_at_us,
                submitted_message_id,
                submitted_generation_job_id,
                sanitized_error_code,
                sanitized_error_detail,
                updated_at_us,
                self.workspace_id,
                queued_submission_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "queued submission", queued_submission_id)

    def resume_queue(
        self, *, conversation_id: str, branch_id: str, resumed_at_us: int
    ) -> int:
        """Close every open pause on one path (R151.D3); returns how many it closed.

        `MAX` keeps a resume stamped no earlier than its pause even if the clock stepped
        back, which 0081's CHECK requires.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_queue_pauses SET resumed_at_us = MAX(?, paused_at_us) "
            "WHERE workspace_id = ? AND conversation_id = ? AND branch_id = ? "
            "AND resumed_at_us IS NULL",
            (resumed_at_us, self.workspace_id, conversation_id, branch_id),
        )
        return cursor.rowcount

    def update_queued_submission_content(
        self,
        *,
        queued_submission_id: str,
        expected_version: int,
        editable_parts: Sequence[Any],
        updated_at_us: int,
    ) -> None:
        """CAS-update only a queued submission's editable content and version.

        Distinct from :meth:`update_queued_submission`'s state-transition CAS: this
        leaves state, claim, branch, idempotency key and every other column
        untouched, so an actor editing their own unclaimed content can never smuggle
        a state change through it. The `state = 'queued'` predicate is not merely
        defensive -- a caller updating an already-claimed row must fail the same CAS
        conflict a version mismatch does, not silently edit content generation has
        already started reading.

        Eligibility is narrower than `state = 'queued'` alone: a `SubmitMessage`
        drain (`service/chat_submit.py`) opens this row's correlated generation job
        -- and with it the immutable Message/parts/outbox a claim will read -- while
        leaving the row itself `queued` until a worker claims it
        (`read_next_executable_queued_submission`, W5 GB-05). The `NOT EXISTS`
        clause below closes that window in the same `UPDATE` predicate rather than
        in a pre-read: once a job correlated by this row's own
        `(workspace_id, conversation_id, branch_id, idempotency_key)` is committed,
        editing the row's content is the same governed conflict a version mismatch
        is, decided atomically against the row this statement is already locking. A
        fork command's job that reuses the key on its fork branch is not this row's.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_queued_submissions SET editable_parts_json = ?, "
            "version = ?, updated_at_us = ? "
            "WHERE workspace_id = ? AND queued_submission_id = ? AND version = ? "
            "AND state = 'queued' "
            "AND NOT EXISTS ("
            "SELECT 1 FROM omnivia_chat_generation_jobs g "
            "WHERE g.workspace_id = omnivia_chat_queued_submissions.workspace_id "
            "AND g.conversation_id = omnivia_chat_queued_submissions.conversation_id "
            "AND g.branch_id = omnivia_chat_queued_submissions.branch_id "
            "AND g.idempotency_key = omnivia_chat_queued_submissions.idempotency_key"
            ")",
            (
                _canonical_json_array(editable_parts),
                expected_version + 1,
                updated_at_us,
                self.workspace_id,
                queued_submission_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "queued submission", queued_submission_id)

    def update_generation_job(
        self,
        *,
        generation_job_id: str,
        expected_state: str,
        expected_lease_epoch: int,
        state: str,
        lease_epoch: int,
        updated_at_us: int,
        current_attempt_id: str | None = None,
        result_message_id: str | None = None,
        lease_owner: str | None = None,
        lease_expires_at_us: int | None = None,
        heartbeat_at_us: int | None = None,
        last_event_sequence: int = 0,
        sanitized_error_code: str | None = None,
        sanitized_error_detail: str | None = None,
        started_at_us: int | None = None,
        finished_at_us: int | None = None,
    ) -> None:
        """A generation job has no `version` column; its own `state` and
        `lease_epoch` are the compare-and-set token. 0029 separately refuses an
        illegal `state` transition regardless of whether the token matched.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_generation_jobs SET state = ?, current_attempt_id = ?, "
            "result_message_id = ?, lease_owner = ?, lease_epoch = ?, "
            "lease_expires_at_us = ?, heartbeat_at_us = ?, last_event_sequence = ?, "
            "sanitized_error_code = ?, sanitized_error_detail = ?, updated_at_us = ?, "
            "started_at_us = ?, finished_at_us = ? "
            "WHERE workspace_id = ? AND generation_job_id = ? AND state = ? "
            "AND lease_epoch = ?",
            (
                state,
                current_attempt_id,
                result_message_id,
                lease_owner,
                lease_epoch,
                lease_expires_at_us,
                heartbeat_at_us,
                last_event_sequence,
                sanitized_error_code,
                sanitized_error_detail,
                updated_at_us,
                started_at_us,
                finished_at_us,
                self.workspace_id,
                generation_job_id,
                expected_state,
                expected_lease_epoch,
            ),
        )
        _require_cas_match(cursor, "generation job", generation_job_id)

    def update_generation_job_status_projection(
        self,
        *,
        generation_job_id: str,
        expected_version: int,
        state: str,
        updated_at_us: int,
        current_attempt_id: str | None = None,
        result_message_id: str | None = None,
        sanitized_error_code: str | None = None,
        sanitized_error_detail: str | None = None,
        finished_at_us: int | None = None,
    ) -> None:
        # 0080 fixes the control revision's rule in a trigger; this states the same
        # rule, so it advances only when one of the lifecycle columns changes.
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_generation_job_status_projection SET "
            "control_revision = control_revision + (CASE WHEN state IS NOT ? "
            "OR current_attempt_id IS NOT ? OR result_message_id IS NOT ? "
            "OR sanitized_error_code IS NOT ? OR sanitized_error_detail IS NOT ? "
            "OR finished_at_us IS NOT ? THEN 1 ELSE 0 END), state = ?, "
            "current_attempt_id = ?, result_message_id = ?, sanitized_error_code = ?, "
            "sanitized_error_detail = ?, version = ?, updated_at_us = ?, "
            "finished_at_us = ? "
            "WHERE workspace_id = ? AND generation_job_id = ? AND version = ?",
            (
                state,
                current_attempt_id,
                result_message_id,
                sanitized_error_code,
                sanitized_error_detail,
                finished_at_us,
                state,
                current_attempt_id,
                result_message_id,
                sanitized_error_code,
                sanitized_error_detail,
                expected_version + 1,
                updated_at_us,
                finished_at_us,
                self.workspace_id,
                generation_job_id,
                expected_version,
            ),
        )
        _require_cas_match(
            cursor, "generation job status projection", generation_job_id
        )

    def update_direction(
        self,
        *,
        direction_id: str,
        expected_version: int,
        state: str,
        terminal_at_us: int,
        terminal_reason: Mapping[str, Any] | None = None,
        superseded_by_direction_id: str | None = None,
        effective_boundary: str | None = None,
        applied_attempt_id: str | None = None,
        applied_provider_invocation_id: str | None = None,
        applied_request_manifest_id: str | None = None,
        applied_iteration: int | None = None,
    ) -> None:
        """The one transition out of `pending`, guarded by the Direction's own version.

        Matches only a `pending` row at `expected_version`; any other row (stale,
        or already terminal) raises :class:`StaleVersion`. The version advances by
        exactly one and `updated_at_us` equals `terminal_at_us`. Identity, scope,
        content and digest are never touched. Which columns each terminal state
        needs (`applied` evidence, `superseded_by`, `terminal_reason`) is enforced
        by 0069, whose evidence checks run at this statement. A `superseded`
        transition is only valid inside the same transaction as its successor
        insert; see :meth:`append_direction`.
        """
        reason_json = (
            None if terminal_reason is None else _canonical_json_object(terminal_reason)
        )
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_directions SET state = ?, version = ?, "
            "effective_boundary = ?, superseded_by_direction_id = ?, "
            "applied_attempt_id = ?, applied_provider_invocation_id = ?, "
            "applied_request_manifest_id = ?, applied_iteration = ?, "
            "terminal_reason_json = ?, updated_at_us = ?, terminal_at_us = ? "
            "WHERE workspace_id = ? AND direction_id = ? AND state = 'pending' "
            "AND version = ?",
            (
                state,
                expected_version + 1,
                effective_boundary,
                superseded_by_direction_id,
                applied_attempt_id,
                applied_provider_invocation_id,
                applied_request_manifest_id,
                applied_iteration,
                reason_json,
                terminal_at_us,
                terminal_at_us,
                self.workspace_id,
                direction_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "direction", direction_id)

    def update_queue_order_projection(
        self,
        *,
        queued_submission_id: str,
        expected_version: int,
        queue_position: int,
        updated_by_actor_id: str,
        updated_at_us: int,
    ) -> None:
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_queue_order_projection SET queue_position = ?, "
            "version = ?, updated_by_actor_id = ?, updated_at_us = ? "
            "WHERE workspace_id = ? AND queued_submission_id = ? AND version = ?",
            (
                queue_position,
                expected_version + 1,
                updated_by_actor_id,
                updated_at_us,
                self.workspace_id,
                queued_submission_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "queue order projection", queued_submission_id)

    def update_chat_turn(
        self,
        *,
        turn_id: str,
        expected_version: int,
        state: str,
        updated_at_us: int,
        current_step_id: str | None = None,
        finished_at_us: int | None = None,
    ) -> None:
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_turns SET state = ?, current_step_id = ?, "
            "version = ?, updated_at_us = ?, finished_at_us = ? "
            "WHERE workspace_id = ? AND turn_id = ? AND version = ?",
            (
                state,
                current_step_id,
                expected_version + 1,
                updated_at_us,
                finished_at_us,
                self.workspace_id,
                turn_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "chat turn", turn_id)

    def update_chat_turn_step(
        self,
        *,
        step_id: str,
        expected_version: int,
        state: str,
        updated_at_us: int,
        finished_at_us: int | None = None,
    ) -> None:
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_turn_steps SET state = ?, version = ?, "
            "updated_at_us = ?, finished_at_us = ? "
            "WHERE workspace_id = ? AND step_id = ? AND version = ?",
            (
                state,
                expected_version + 1,
                updated_at_us,
                finished_at_us,
                self.workspace_id,
                step_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "chat turn step", step_id)

    def update_chat_tool_call(
        self,
        *,
        tool_call_id: str,
        expected_version: int,
        state: str,
        policy_state: str,
        updated_at_us: int,
        post_policy_arguments: Mapping[str, Any] | None = None,
        executed_arguments_digest: str | None = None,
        result_id: str | None = None,
        failure_code: str | None = None,
        finished_at_us: int | None = None,
    ) -> None:
        post_policy_digest = (
            None
            if post_policy_arguments is None
            else _canonical_json_object_digest(post_policy_arguments)
        )
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_tool_calls SET state = ?, policy_state = ?, "
            "post_policy_arguments_json = ?, post_policy_arguments_digest = ?, "
            "executed_arguments_digest = ?, result_id = ?, failure_code = ?, "
            "version = ?, updated_at_us = ?, finished_at_us = ? "
            "WHERE workspace_id = ? AND tool_call_id = ? AND version = ?",
            (
                state,
                policy_state,
                None
                if post_policy_arguments is None
                else _canonical_json_object(post_policy_arguments),
                post_policy_digest,
                executed_arguments_digest,
                result_id,
                failure_code,
                expected_version + 1,
                updated_at_us,
                finished_at_us,
                self.workspace_id,
                tool_call_id,
                expected_version,
            ),
        )
        _require_cas_match(cursor, "chat tool call", tool_call_id)

    def update_outbox_delivery(
        self,
        *,
        outbox_cursor: int,
        expected_delivery_state: str,
        expected_delivery_attempts: int,
        delivery_state: str,
        delivery_attempts: int,
        next_delivery_after_us: int | None = None,
        delivered_at_us: int | None = None,
    ) -> None:
        """An outbox row has no `version` column; its own `delivery_state` and
        `delivery_attempts` are the compare-and-set token. 0029 separately refuses a
        delivered entry reopening regardless of whether the token matched.
        """
        cursor = self.connection.execute(
            "UPDATE omnivia_chat_transactional_outbox SET delivery_state = ?, "
            "delivery_attempts = ?, next_delivery_after_us = ?, delivered_at_us = ? "
            "WHERE workspace_id = ? AND outbox_cursor = ? AND delivery_state = ? "
            "AND delivery_attempts = ?",
            (
                delivery_state,
                delivery_attempts,
                next_delivery_after_us,
                delivered_at_us,
                self.workspace_id,
                outbox_cursor,
                expected_delivery_state,
                expected_delivery_attempts,
            ),
        )
        _require_cas_match(cursor, "outbox entry", str(outbox_cursor))


def transaction_local_writer(
    connection: sqlite3.Connection, *, workspace_id: str
) -> ChatWriter:
    """The Chat writes, for a caller that already holds a fenced transaction.

    Opens no transaction and validates no authority; everything it issues lands in
    whatever transaction the caller opened, and is covered by that transaction's
    entry and pre-commit validation. Calling it outside one is not a way past the
    guard: 0029's persisted triggers refuse an unguarded write regardless of which
    Python object issued it.
    """
    return ChatWriter(connection, workspace_id)


@contextmanager
def chat_writer(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
) -> Iterator[ChatWriter]:
    """One fenced transaction, and the Chat writes that may be issued into it."""
    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        yield transaction_local_writer(connection, workspace_id=workspace_id)


# --- standalone writers: each opens its own fence --------------------------------


def append_conversation(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_conversation(**fields)


def append_message(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_message(**fields)


def append_message_part(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_message_part(**fields)


def append_message_derivation(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_message_derivation(**fields)


def append_branch(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_branch(**fields)


def append_branch_head_event(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_branch_head_event(**fields)


def insert_view_state(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.insert_view_state(**fields)


def insert_draft(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.insert_draft(**fields)


def append_queued_submission(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_queued_submission(**fields)


def append_generation_job(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_job(**fields)


def append_generation_attempt(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_attempt(**fields)


def append_generation_event(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_event(**fields)


def insert_generation_job_status_projection(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.insert_generation_job_status_projection(**fields)


def append_generation_attempt_outcome(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_attempt_outcome(**fields)


def append_generation_text_chunk(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_text_chunk(**fields)


def append_generation_reasoning_summary(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_reasoning_summary(**fields)


def append_generation_structured_output(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_structured_output(**fields)


def append_request_manifest_once(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    conversation_id: str,
    branch_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    trigger_message_id: str,
    provider_invocation_id: str,
    request_manifest_id: str,
    idempotency_key: str,
    manifest_body: Mapping[str, Any],
    created_at_us: int,
    schema_version: int = 1,
) -> RequestManifest:
    """Append one attempt's manifest, or return the identical durable replay.

    The idempotency boundary is the generation attempt. Re-running the same
    attempt after a crash may see the existing manifest and continue only if the
    canonical bytes still match; any drift in path selection, policy, model,
    tool schemas or request options is refused before a provider can be invoked.
    """
    expected_digest = _canonical_json_object_digest(manifest_body)
    existing = read_request_manifest(
        connection,
        workspace_id=workspace_id,
        generation_attempt_id=generation_attempt_id,
    )
    if existing is not None:
        if existing.manifest_digest != expected_digest or _canonical_json_object(
            existing.manifest_body
        ) != _canonical_json_object(manifest_body):
            raise RequestManifestConflict(
                f"generation attempt {generation_attempt_id!r} already has a different request manifest"
            )
        return existing
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_request_manifest(
            conversation_id=conversation_id,
            branch_id=branch_id,
            generation_job_id=generation_job_id,
            generation_attempt_id=generation_attempt_id,
            trigger_message_id=trigger_message_id,
            provider_invocation_id=provider_invocation_id,
            request_manifest_id=request_manifest_id,
            idempotency_key=idempotency_key,
            manifest_body=manifest_body,
            manifest_digest=expected_digest,
            created_at_us=created_at_us,
            schema_version=schema_version,
        )
    appended = read_request_manifest(
        connection,
        workspace_id=workspace_id,
        generation_attempt_id=generation_attempt_id,
    )
    if appended is None:  # pragma: no cover - the transaction just committed it
        raise StorageError(
            f"chat request manifest {request_manifest_id!r} did not settle"
        )
    return appended


def append_provider_invocation_once(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    invocation_id: str,
    conversation_id: str,
    job_id: str,
    generation_attempt_id: str,
    configured_connection_id: str,
    configured_model_id: str,
    created_at_us: int,
) -> ProviderInvocation:
    """One provider-invocation identity in its own fenced transaction, or its identical replay.

    The idempotency boundary is the invocation id, as the manifest's is the Attempt: a
    repeat of the same identity returns the durable row and writes nothing, and a repeat
    that names another conversation, job, Attempt or route is
    :class:`ProviderInvocationConflict`. Use :meth:`ChatWriter.append_provider_invocation`
    to write it inside a transaction already held.
    """
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        return writer.append_provider_invocation(
            invocation_id=invocation_id,
            conversation_id=conversation_id,
            job_id=job_id,
            generation_attempt_id=generation_attempt_id,
            configured_connection_id=configured_connection_id,
            configured_model_id=configured_model_id,
            created_at_us=created_at_us,
        )


def append_direction(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    """One Direction in its own transaction. Not for supersession: use one
    caller-held :func:`chat_writer` transaction (old `update_direction`, then the
    successor insert), because two standalone transactions cannot work.
    """
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_direction(**fields)


def append_generation_continuation(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_generation_continuation(**fields)


def append_chat_turn(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_chat_turn(**fields)


def append_chat_turn_step(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_chat_turn_step(**fields)


def append_chat_tool_call(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_chat_tool_call(**fields)


def append_chat_tool_result(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_chat_tool_result(**fields)


def insert_queue_order_projection(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.insert_queue_order_projection(**fields)


def append_outbox_entry(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_outbox_entry(**fields)


def update_conversation(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_conversation(**fields)


def update_branch_head(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_branch_head(**fields)


def update_view_state(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_view_state(**fields)


def update_draft(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_draft(**fields)


def update_queued_submission(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_queued_submission(**fields)


def update_queued_submission_content(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_queued_submission_content(**fields)


def update_generation_job(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_generation_job(**fields)


def update_generation_job_status_projection(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_generation_job_status_projection(**fields)


def update_direction(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    """One terminal transition in its own transaction. Never a `superseded`
    transition: that must share one caller-held :func:`chat_writer` transaction with
    the successor insert, or the deferred successor foreign key fails the commit.
    """
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_direction(**fields)


def update_queue_order_projection(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_queue_order_projection(**fields)


def update_chat_turn(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_chat_turn(**fields)


def update_chat_turn_step(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_chat_turn_step(**fields)


def update_chat_tool_call(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_chat_tool_call(**fields)


def update_outbox_delivery(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    **fields: Any,
) -> None:
    with chat_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.update_outbox_delivery(**fields)


# --- reads: workspace-scoped, deterministic --------------------------------------

_CONVERSATION_COLUMNS = (
    "workspace_id, conversation_id, title, title_source, state, "
    "default_branch_id, graph_revision, latest_conversation_sequence, "
    "schema_version, created_by_actor_id, created_at_us, updated_at_us, "
    "archived_at_us, tombstoned_at_us"
)


def _conversation_from_row(row: tuple[Any, ...]) -> Conversation:
    return Conversation(
        workspace_id=row[0],
        conversation_id=row[1],
        title=row[2],
        title_source=row[3],
        state=row[4],
        default_branch_id=row[5],
        graph_revision=row[6],
        latest_conversation_sequence=row[7],
        schema_version=row[8],
        created_by_actor_id=row[9],
        created_at_us=row[10],
        updated_at_us=row[11],
        archived_at_us=row[12],
        tombstoned_at_us=row[13],
    )


def read_conversation(
    connection: sqlite3.Connection, *, workspace_id: str, conversation_id: str
) -> Conversation | None:
    row = connection.execute(
        f"SELECT {_CONVERSATION_COLUMNS} FROM omnivia_chat_conversations "
        "WHERE workspace_id = ? AND conversation_id = ?",
        (workspace_id, conversation_id),
    ).fetchone()
    return None if row is None else _conversation_from_row(row)


_MESSAGE_COLUMNS = (
    "workspace_id, conversation_id, message_id, parent_message_id, role, "
    "author_type, author_id, conversation_sequence, schema_version, content_hash, "
    "completion_status, visibility, created_on_branch_id, generation_job_id, "
    "created_at_us, committed_at_us, tombstoned_at_us"
)


def _message_from_row(row: tuple[Any, ...]) -> Message:
    return Message(
        workspace_id=row[0],
        conversation_id=row[1],
        message_id=row[2],
        parent_message_id=row[3],
        role=row[4],
        author_type=row[5],
        author_id=row[6],
        conversation_sequence=row[7],
        schema_version=row[8],
        content_hash=row[9],
        completion_status=row[10],
        visibility=row[11],
        created_on_branch_id=row[12],
        generation_job_id=row[13],
        created_at_us=row[14],
        committed_at_us=row[15],
        tombstoned_at_us=row[16],
    )


def read_message(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    message_id: str,
) -> Message | None:
    """One message row, or `None`.

    Scoped by conversation as well as id: a message id is unique in the
    workspace, so without the conversation a caller could address a message
    belonging to a conversation it is not operating on.
    """
    row = connection.execute(
        f"SELECT {_MESSAGE_COLUMNS} FROM omnivia_chat_messages "
        "WHERE workspace_id = ? AND conversation_id = ? AND message_id = ?",
        (workspace_id, conversation_id, message_id),
    ).fetchone()
    return None if row is None else _message_from_row(row)


_MESSAGE_FEEDBACK_COLUMNS: Final = (
    "workspace_id, conversation_id, message_id, actor_id, reaction, reasons_json, "
    "note_text, schema_version, version, created_at_us, updated_at_us"
)


def _message_feedback_from_row(row: tuple[Any, ...]) -> MessageFeedback:
    reasons = _verified_json_array(row[5], "message feedback reasons")
    if any(not isinstance(reason, str) for reason in reasons):
        raise StorageError("stored message feedback reasons are not strings")
    return MessageFeedback(
        workspace_id=str(row[0]),
        conversation_id=str(row[1]),
        message_id=str(row[2]),
        actor_id=str(row[3]),
        reaction=str(row[4]),
        reasons=tuple(str(reason) for reason in reasons),
        note=None if row[6] is None else str(row[6]),
        schema_version=int(row[7]),
        version=int(row[8]),
        created_at_us=int(row[9]),
        updated_at_us=int(row[10]),
    )


def read_message_feedback(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    message_id: str,
    actor_id: str,
) -> MessageFeedback | None:
    row = connection.execute(
        f"SELECT {_MESSAGE_FEEDBACK_COLUMNS} FROM omnivia_chat_message_feedback "
        "WHERE workspace_id = ? AND message_id = ? AND actor_id = ?",
        (workspace_id, message_id, actor_id),
    ).fetchone()
    return None if row is None else _message_feedback_from_row(row)


def read_message_feedback_for_actor(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
) -> tuple[MessageFeedback, ...]:
    rows = connection.execute(
        f"SELECT {_MESSAGE_FEEDBACK_COLUMNS} FROM omnivia_chat_message_feedback "
        "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
        "ORDER BY message_id",
        (workspace_id, conversation_id, actor_id),
    ).fetchall()
    return tuple(_message_feedback_from_row(row) for row in rows)


def read_messages_by_conversation_sequence(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    from_sequence: int = 1,
    limit: int | None = None,
) -> tuple[Message, ...]:
    query = (
        f"SELECT {_MESSAGE_COLUMNS} FROM omnivia_chat_messages "
        "WHERE workspace_id = ? AND conversation_id = ? AND conversation_sequence >= ? "
        "ORDER BY conversation_sequence"
    )
    params: list[Any] = [workspace_id, conversation_id, from_sequence]
    if limit is not None:
        query += " LIMIT ?"
        params.append(limit)
    rows = connection.execute(query, params).fetchall()
    return tuple(_message_from_row(row) for row in rows)


_MESSAGE_PART_COLUMNS = (
    "workspace_id, conversation_id, message_id, part_id, part_index, part_type, "
    "schema_version, visibility, payload_json, provenance, content_hash, created_at_us"
)


def _message_part_from_row(row: tuple[Any, ...]) -> MessagePart:
    return MessagePart(
        workspace_id=row[0],
        conversation_id=row[1],
        message_id=row[2],
        part_id=row[3],
        part_index=row[4],
        part_type=row[5],
        schema_version=row[6],
        visibility=row[7],
        payload=_verified_json_object(row[8], "chat message part payload"),
        provenance=row[9],
        content_hash=row[10],
        created_at_us=row[11],
    )


def read_message_parts(
    connection: sqlite3.Connection, *, workspace_id: str, message_id: str
) -> tuple[MessagePart, ...]:
    rows = connection.execute(
        f"SELECT {_MESSAGE_PART_COLUMNS} FROM omnivia_chat_message_parts "
        "WHERE workspace_id = ? AND message_id = ? ORDER BY part_index",
        (workspace_id, message_id),
    ).fetchall()
    return tuple(_message_part_from_row(row) for row in rows)


_BRANCH_COLUMNS = (
    "workspace_id, conversation_id, branch_id, origin_kind, created_from_branch_id, "
    "fork_parent_message_id, fork_source_message_id, initial_head_message_id, "
    "current_head_message_id, created_by_actor_id, created_at_us, "
    "created_conversation_sequence, head_version, schema_version, state, "
    "archived_at_us, tombstoned_at_us"
)


def _branch_from_row(row: tuple[Any, ...]) -> Branch:
    return Branch(
        workspace_id=row[0],
        conversation_id=row[1],
        branch_id=row[2],
        origin_kind=row[3],
        created_from_branch_id=row[4],
        fork_parent_message_id=row[5],
        fork_source_message_id=row[6],
        initial_head_message_id=row[7],
        current_head_message_id=row[8],
        created_by_actor_id=row[9],
        created_at_us=row[10],
        created_conversation_sequence=row[11],
        head_version=row[12],
        schema_version=row[13],
        state=row[14],
        archived_at_us=row[15],
        tombstoned_at_us=row[16],
    )


def read_branch(
    connection: sqlite3.Connection, *, workspace_id: str, branch_id: str
) -> Branch | None:
    """One branch's row, including the head projection a command appends against.

    The projection rather than the head-event history: `head_version` and
    `current_head_message_id` are what 0029 holds an advancing writer to, so a
    command checking a caller's expected head against anything else would be
    checking against a value the guard does not use.
    """
    row = connection.execute(
        f"SELECT {_BRANCH_COLUMNS} FROM omnivia_chat_message_branches "
        "WHERE workspace_id = ? AND branch_id = ?",
        (workspace_id, branch_id),
    ).fetchone()
    return None if row is None else _branch_from_row(row)


_BRANCH_HEAD_EVENT_COLUMNS = (
    "workspace_id, conversation_id, branch_id, event_id, head_version, "
    "previous_head_message_id, new_head_message_id, cause, command_id, "
    "graph_revision, conversation_sequence, actor_id, occurred_at_us, schema_version"
)


def _branch_head_event_from_row(row: tuple[Any, ...]) -> BranchHeadEvent:
    return BranchHeadEvent(
        workspace_id=row[0],
        conversation_id=row[1],
        branch_id=row[2],
        event_id=row[3],
        head_version=row[4],
        previous_head_message_id=row[5],
        new_head_message_id=row[6],
        cause=row[7],
        command_id=row[8],
        graph_revision=row[9],
        conversation_sequence=row[10],
        actor_id=row[11],
        occurred_at_us=row[12],
        schema_version=row[13],
    )


def read_branch_head_events(
    connection: sqlite3.Connection, *, workspace_id: str, branch_id: str
) -> tuple[BranchHeadEvent, ...]:
    rows = connection.execute(
        f"SELECT {_BRANCH_HEAD_EVENT_COLUMNS} FROM omnivia_chat_branch_head_events "
        "WHERE workspace_id = ? AND branch_id = ? ORDER BY head_version",
        (workspace_id, branch_id),
    ).fetchall()
    return tuple(_branch_head_event_from_row(row) for row in rows)


_VIEW_STATE_COLUMNS = (
    "workspace_id, conversation_id, actor_id, device_id, active_branch_id, "
    "focused_message_id, last_seen_graph_revision, schema_version, version, "
    "updated_at_us"
)


def _view_state_from_row(row: tuple[Any, ...]) -> ViewState:
    return ViewState(
        workspace_id=row[0],
        conversation_id=row[1],
        actor_id=row[2],
        device_id=row[3],
        active_branch_id=row[4],
        focused_message_id=row[5],
        last_seen_graph_revision=row[6],
        schema_version=row[7],
        version=row[8],
        updated_at_us=row[9],
    )


def read_actor_view_state(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    device_id: str = "",
) -> ViewState | None:
    row = connection.execute(
        f"SELECT {_VIEW_STATE_COLUMNS} FROM omnivia_chat_conversation_view_states "
        "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
        "AND device_id = ?",
        (workspace_id, conversation_id, actor_id, device_id),
    ).fetchone()
    return None if row is None else _view_state_from_row(row)


_DRAFT_COLUMNS = (
    "workspace_id, conversation_id, actor_id, device_id, draft_id, mode, "
    "source_message_id, text_content, references_json, target_json, "
    "stashed_from_draft_id, schema_version, version, updated_at_us, expires_at_us"
)


def _draft_from_row(row: tuple[Any, ...]) -> Draft:
    return Draft(
        workspace_id=row[0],
        conversation_id=row[1],
        actor_id=row[2],
        device_id=row[3],
        draft_id=row[4],
        mode=row[5],
        source_message_id=row[6],
        text_content=row[7],
        references=_verified_json_array(row[8], "chat draft references"),
        target=None
        if row[9] is None
        else _verified_json_object(row[9], "chat draft target"),
        stashed_from_draft_id=row[10],
        schema_version=row[11],
        version=row[12],
        updated_at_us=row[13],
        expires_at_us=row[14],
    )


def read_active_draft(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    device_id: str = "",
    mode: str = "normal",
) -> Draft | None:
    row = connection.execute(
        f"SELECT {_DRAFT_COLUMNS} FROM omnivia_chat_drafts "
        "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
        "AND device_id = ? AND mode = ?",
        (workspace_id, conversation_id, actor_id, device_id, mode),
    ).fetchone()
    return None if row is None else _draft_from_row(row)


def read_draft(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    draft_id: str,
) -> Draft | None:
    """One draft row by its own identity, whatever slot it lives in.

    `read_active_draft` answers the composer-slot question; `DiscardDraft` names a
    `draftId` directly and must not guess which slot holds it, so this is the
    identity read. It does not filter on expiry or content: a discarded (emptied)
    row is still addressable until a later save overwrites it in place.
    """
    row = connection.execute(
        f"SELECT {_DRAFT_COLUMNS} FROM omnivia_chat_drafts "
        "WHERE workspace_id = ? AND draft_id = ?",
        (workspace_id, draft_id),
    ).fetchone()
    return None if row is None else _draft_from_row(row)


def read_active_drafts(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    device_id: str = "",
) -> tuple[Draft, ...]:
    """Every draft the slot vocabulary holds for one actor/device, all modes.

    The snapshot projection's read: the mode vocabulary is closed at three and the
    slot UNIQUE keeps one row per mode, so this answers at most three rows and can
    never be partial -- the completeness rule `ConversationSnapshotResult` states
    for it. Ordered by mode then draft id, which is the order the projection
    publishes.
    """
    rows = connection.execute(
        f"SELECT {_DRAFT_COLUMNS} FROM omnivia_chat_drafts "
        "WHERE workspace_id = ? AND conversation_id = ? AND actor_id = ? "
        "AND device_id = ? ORDER BY mode, draft_id",
        (workspace_id, conversation_id, actor_id, device_id),
    ).fetchall()
    return tuple(_draft_from_row(row) for row in rows)


_QUEUED_SUBMISSION_COLUMNS = (
    "workspace_id, conversation_id, actor_id, queued_submission_id, queue_sequence, "
    "branch_id, editable_parts_json, references_json, idempotency_key, state, "
    "version, claimed_by, claim_epoch, claim_expires_at_us, submitted_message_id, "
    "submitted_generation_job_id, sanitized_error_code, sanitized_error_detail, "
    "created_at_us, updated_at_us, provider_connection_id, provider_model_id"
)


def _queued_submission_from_row(row: tuple[Any, ...]) -> QueuedSubmission:
    return QueuedSubmission(
        workspace_id=row[0],
        conversation_id=row[1],
        actor_id=row[2],
        queued_submission_id=row[3],
        queue_sequence=row[4],
        branch_id=row[5],
        editable_parts=_verified_json_array(
            row[6], "chat queued submission editable parts"
        ),
        references=_verified_json_array(row[7], "chat queued submission references"),
        idempotency_key=row[8],
        state=row[9],
        version=row[10],
        claimed_by=row[11],
        claim_epoch=row[12],
        claim_expires_at_us=row[13],
        submitted_message_id=row[14],
        submitted_generation_job_id=row[15],
        sanitized_error_code=row[16],
        sanitized_error_detail=row[17],
        created_at_us=row[18],
        updated_at_us=row[19],
        provider_connection_id=row[20],
        provider_model_id=row[21],
    )


def read_queued_submission(
    connection: sqlite3.Connection, *, workspace_id: str, queued_submission_id: str
) -> QueuedSubmission | None:
    row = connection.execute(
        f"SELECT {_QUEUED_SUBMISSION_COLUMNS} FROM omnivia_chat_queued_submissions "
        "WHERE workspace_id = ? AND queued_submission_id = ?",
        (workspace_id, queued_submission_id),
    ).fetchone()
    return None if row is None else _queued_submission_from_row(row)


def read_next_queued_submission(
    connection: sqlite3.Connection, *, workspace_id: str
) -> QueuedSubmission | None:
    """Return the next claimable submission in deterministic queue order.

    0030's queue-order projection is authoritative when present; 0029's immutable
    `queue_sequence` is the fallback for rows created before the projection existed.
    The state predicate is part of the query: a restarted worker never mistakes an
    already submitted row for fresh work.
    """
    row = connection.execute(
        "SELECT q.workspace_id, q.conversation_id, q.actor_id, q.queued_submission_id, "
        "q.queue_sequence, q.branch_id, q.editable_parts_json, q.references_json, "
        "q.idempotency_key, q.state, q.version, q.claimed_by, q.claim_epoch, "
        "q.claim_expires_at_us, q.submitted_message_id, q.submitted_generation_job_id, "
        "q.sanitized_error_code, q.sanitized_error_detail, q.created_at_us, q.updated_at_us, "
        "q.provider_connection_id, q.provider_model_id "
        "FROM omnivia_chat_queued_submissions q "
        "LEFT JOIN omnivia_chat_queue_order_projection p "
        "ON p.workspace_id = q.workspace_id "
        "AND p.conversation_id = q.conversation_id "
        "AND p.queued_submission_id = q.queued_submission_id "
        "WHERE q.workspace_id = ? AND q.state = 'queued' "
        "ORDER BY COALESCE(p.queue_position, q.queue_sequence), "
        "q.created_at_us, q.conversation_id, q.queued_submission_id "
        "LIMIT 1",
        (workspace_id,),
    ).fetchone()
    return None if row is None else _queued_submission_from_row(row)


def read_next_executable_queued_submission(
    connection: sqlite3.Connection, *, workspace_id: str
) -> QueuedSubmission | None:
    """Return the next claimable submission that already has a generation job.

    The generation-worker counterpart to :func:`read_next_queued_submission`,
    distinct in meaning: an `EnqueueMessage` row is `queued` from the moment it is
    written, long before any `SubmitMessage` drains it into a committed Message and
    opens the generation job that makes it executable. Selecting every `queued` row
    indiscriminately would hand the worker a pre-submit row it cannot execute; this
    read's `INNER JOIN` to `omnivia_chat_generation_jobs` -- on the conversation and
    the submission's own `idempotency_key`, which a drain deliberately carries
    forward from the queue row rather than from its own `commandId` (0029, W5 GB-05)
    -- means a pre-submit row is silently absent from this read rather than
    returned and failed, so the worker waits on it and moves on to the next
    eligible row instead. Deterministic order among eligible rows is unchanged
    from :func:`read_next_queued_submission`.

    The join additionally requires the correlated job to still be in its freshly
    opened state -- `state = 'queued'`, `lease_epoch = 0`, `current_attempt_id IS
    NULL`, `last_event_sequence = 0` -- the exact initial-job predicate
    `service/chat_generation.claim_queued_generation` itself checks before
    claiming. A submission row only ever reads `queued` here until a claim moves
    both it and its job together in one transaction, so this is defence in depth
    against ever treating a claimed, retried or terminal job's row as freshly
    executable, never a state this build's own writers can otherwise reach.
    """
    row = connection.execute(
        "SELECT q.workspace_id, q.conversation_id, q.actor_id, q.queued_submission_id, "
        "q.queue_sequence, q.branch_id, q.editable_parts_json, q.references_json, "
        "q.idempotency_key, q.state, q.version, q.claimed_by, q.claim_epoch, "
        "q.claim_expires_at_us, q.submitted_message_id, q.submitted_generation_job_id, "
        "q.sanitized_error_code, q.sanitized_error_detail, q.created_at_us, q.updated_at_us, "
        "q.provider_connection_id, q.provider_model_id "
        "FROM omnivia_chat_queued_submissions q "
        "LEFT JOIN omnivia_chat_queue_order_projection p "
        "ON p.workspace_id = q.workspace_id "
        "AND p.conversation_id = q.conversation_id "
        "AND p.queued_submission_id = q.queued_submission_id "
        "JOIN omnivia_chat_generation_jobs g "
        "ON g.workspace_id = q.workspace_id "
        "AND g.conversation_id = q.conversation_id "
        "AND g.idempotency_key = q.idempotency_key "
        "AND g.state = 'queued' "
        "AND g.lease_epoch = 0 "
        "AND g.current_attempt_id IS NULL "
        "AND g.last_event_sequence = 0 "
        "WHERE q.workspace_id = ? AND q.state = 'queued' "
        "ORDER BY COALESCE(p.queue_position, q.queue_sequence), "
        "q.created_at_us, q.conversation_id, q.queued_submission_id "
        "LIMIT 1",
        (workspace_id,),
    ).fetchone()
    return None if row is None else _queued_submission_from_row(row)


def read_next_executable_fork_generation_job(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    generation_job_id: str | None = None,
) -> GenerationJob | None:
    """The next fork-created generation job nothing has claimed yet, or ``None``.

    `RegenerateResponse` and `CommitMessageAmendment` each commit a `queued` job of their
    own on the branch they fork: no queued submission row, no attempt, no event -- the job
    is the work. This is their counterpart to
    :func:`read_next_executable_queued_submission`, and the two never overlap: a job any
    queue row carries the idempotency key of belongs to that row's claim, whatever the
    row's state, so it is absent here.

    The job must still be exactly as the fork committed it (`queued`, no lease, no
    attempt, no event) with its status projection at `queued`, version 1, on a branch a
    fork opened. `generation_job_id` narrows the read to one job, so the claim and the
    startup drain prove one and the same predicate. A running job, whose lease is
    another instance's to expire, and a terminal one are never returned.
    """
    row = connection.execute(
        "SELECT "
        + ", ".join(f"g.{column}" for column in _GENERATION_JOB_COLUMNS.split(", "))
        + " FROM omnivia_chat_generation_jobs g "
        "JOIN omnivia_chat_generation_job_status_projection s "
        "ON s.workspace_id = g.workspace_id AND s.generation_job_id = g.generation_job_id "
        "AND s.conversation_id = g.conversation_id "
        "AND s.state = 'queued' AND s.version = 1 AND s.current_attempt_id IS NULL "
        "JOIN omnivia_chat_message_branches b "
        "ON b.workspace_id = g.workspace_id AND b.conversation_id = g.conversation_id "
        "AND b.branch_id = g.branch_id "
        "AND b.origin_kind IN ('assistant_regeneration', 'message_amendment') "
        "WHERE g.workspace_id = ? AND g.state = 'queued' AND g.lease_epoch = 0 "
        "AND g.current_attempt_id IS NULL AND g.last_event_sequence = 0 "
        "AND (? IS NULL OR g.generation_job_id = ?) "
        "AND NOT EXISTS (SELECT 1 FROM omnivia_chat_queued_submissions q "
        "WHERE q.workspace_id = g.workspace_id AND q.idempotency_key = g.idempotency_key) "
        "ORDER BY g.created_at_us, g.generation_job_id LIMIT 1",
        (workspace_id, generation_job_id, generation_job_id),
    ).fetchone()
    return None if row is None else _generation_job_from_row(row)


def read_active_queue_for_actor(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    limit: int = 200,
    branch_id: str | None = None,
) -> tuple[ActiveQueueEntry, ...]:
    """One actor's active (`queued`) queue rows in one conversation, in order.

    `branch_id` narrows the read to one path's rows (R151.C4: the snapshot shows
    only its selected path's queue). Omitted, it is every branch's rows, which the
    reorder command needs because queue positions are conversation-wide. Rows the
    narrowed read leaves out are untouched, never deleted.

    Joins `omnivia_chat_queued_submissions` to `omnivia_chat_queue_order_projection`
    and returns both optimistic tokens together (freeze W5 GB-05): the submission's
    own `version`, for a later `UpdateQueuedSubmission`, and the order projection's
    `version`, for a later `ReorderQueuedSubmission`. Workspace-, conversation- and
    actor-scoped, and filtered to `state = 'queued'` in SQL rather than in Python,
    so a cancelled, claimed, submitted or failed row -- or another actor's row --
    is never a row this function can hand back. Ordered by queue position (falling
    back to the row's own `queued_submission_id` for a tie), which is what makes
    this the one read both the snapshot resolver and the reorder command use.

    Each entry additionally carries the row's own generation job id where one
    already exists. A queue id is Core-derived as `<source command id>.sub` and the
    job `SubmitMessage.fromQueuedSubmissionId` opens for it as `<source command
    id>.gen`, so the correlation is the exact replacement of a terminal `.sub` by
    `.gen` -- never a prefix or fuzzy match, and never attempted at all for an id
    this convention did not derive. The derived id is then *verified* by the join:
    it is reported only where a real job row with that exact id exists in the same
    workspace, conversation and branch, so a missing or foreign job is simply
    absent rather than named. Nothing about the job beyond its identity is read --
    claim owner, lease, state and error detail stay execution internals.
    """
    rows = connection.execute(
        "SELECT q.workspace_id, q.conversation_id, q.actor_id, q.queued_submission_id, "
        "q.queue_sequence, q.branch_id, q.editable_parts_json, q.references_json, "
        "q.idempotency_key, q.state, q.version, q.claimed_by, q.claim_epoch, "
        "q.claim_expires_at_us, q.submitted_message_id, q.submitted_generation_job_id, "
        "q.sanitized_error_code, q.sanitized_error_detail, q.created_at_us, q.updated_at_us, "
        "q.provider_connection_id, q.provider_model_id, "
        "p.queue_position, p.version, p.updated_by_actor_id, p.updated_at_us, "
        "g.generation_job_id "
        "FROM omnivia_chat_queued_submissions q "
        "JOIN omnivia_chat_queue_order_projection p "
        "ON p.workspace_id = q.workspace_id "
        "AND p.conversation_id = q.conversation_id "
        "AND p.queued_submission_id = q.queued_submission_id "
        "LEFT JOIN omnivia_chat_generation_jobs g "
        "ON g.workspace_id = q.workspace_id "
        "AND g.conversation_id = q.conversation_id "
        "AND g.branch_id = q.branch_id "
        "AND substr(q.queued_submission_id, -4) = '.sub' "
        "AND g.generation_job_id = "
        "substr(q.queued_submission_id, 1, length(q.queued_submission_id) - 4) || '.gen' "
        "WHERE q.workspace_id = ? AND q.conversation_id = ? AND q.actor_id = ? "
        "AND q.state = 'queued' AND (? IS NULL OR q.branch_id = ?) "
        "ORDER BY p.queue_position, q.queued_submission_id "
        "LIMIT ?",
        (workspace_id, conversation_id, actor_id, branch_id, branch_id, limit),
    ).fetchall()
    entries = []
    for row in rows:
        submission = _queued_submission_from_row(row[0:22])
        order = QueueOrderProjection(
            workspace_id=row[0],
            conversation_id=row[1],
            queued_submission_id=row[3],
            queue_position=row[22],
            version=row[23],
            updated_by_actor_id=row[24],
            updated_at_us=row[25],
        )
        entries.append(
            ActiveQueueEntry(
                submission=submission, order=order, generation_job_id=row[26]
            )
        )
    return tuple(entries)


_GENERATION_ATTEMPT_COLUMNS = (
    "workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
    "attempt_number, retry_of_attempt_id, state, provider_invocation_id, "
    "schema_version, started_at_us, ended_at_us"
)


def _generation_attempt_from_row(row: tuple[Any, ...]) -> GenerationAttempt:
    return GenerationAttempt(
        workspace_id=row[0],
        conversation_id=row[1],
        generation_job_id=row[2],
        generation_attempt_id=row[3],
        attempt_number=row[4],
        retry_of_attempt_id=row[5],
        state=row[6],
        provider_invocation_id=row[7],
        schema_version=row[8],
        started_at_us=row[9],
        ended_at_us=row[10],
    )


def read_generation_attempt(
    connection: sqlite3.Connection, *, workspace_id: str, generation_attempt_id: str
) -> GenerationAttempt | None:
    row = connection.execute(
        f"SELECT {_GENERATION_ATTEMPT_COLUMNS} FROM omnivia_chat_generation_attempts "
        "WHERE workspace_id = ? AND generation_attempt_id = ?",
        (workspace_id, generation_attempt_id),
    ).fetchone()
    return None if row is None else _generation_attempt_from_row(row)


def read_generation_attempts(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> tuple[GenerationAttempt, ...]:
    rows = connection.execute(
        f"SELECT {_GENERATION_ATTEMPT_COLUMNS} FROM omnivia_chat_generation_attempts "
        "WHERE workspace_id = ? AND generation_job_id = ? ORDER BY attempt_number",
        (workspace_id, generation_job_id),
    ).fetchall()
    return tuple(_generation_attempt_from_row(row) for row in rows)


_GENERATION_JOB_COLUMNS = (
    "workspace_id, conversation_id, branch_id, trigger_message_id, generation_job_id, "
    "state, graph_revision_observed, idempotency_key, current_attempt_id, "
    "result_message_id, lease_owner, lease_epoch, lease_expires_at_us, "
    "heartbeat_at_us, last_event_sequence, sanitized_error_code, "
    "sanitized_error_detail, schema_version, created_at_us, updated_at_us, "
    "started_at_us, finished_at_us, provider_connection_id, provider_model_id"
)


def _generation_job_from_row(row: tuple[Any, ...]) -> GenerationJob:
    return GenerationJob(
        workspace_id=row[0],
        conversation_id=row[1],
        branch_id=row[2],
        trigger_message_id=row[3],
        generation_job_id=row[4],
        state=row[5],
        graph_revision_observed=row[6],
        idempotency_key=row[7],
        current_attempt_id=row[8],
        result_message_id=row[9],
        lease_owner=row[10],
        lease_epoch=row[11],
        lease_expires_at_us=row[12],
        heartbeat_at_us=row[13],
        last_event_sequence=row[14],
        sanitized_error_code=row[15],
        sanitized_error_detail=row[16],
        schema_version=row[17],
        created_at_us=row[18],
        updated_at_us=row[19],
        started_at_us=row[20],
        finished_at_us=row[21],
        provider_connection_id=row[22],
        provider_model_id=row[23],
    )


def read_generation_job(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> GenerationJob | None:
    row = connection.execute(
        f"SELECT {_GENERATION_JOB_COLUMNS} FROM omnivia_chat_generation_jobs "
        "WHERE workspace_id = ? AND generation_job_id = ?",
        (workspace_id, generation_job_id),
    ).fetchone()
    return None if row is None else _generation_job_from_row(row)


_GENERATION_EVENT_COLUMNS = (
    "workspace_id, conversation_id, branch_id, generation_job_id, "
    "generation_attempt_id, event_id, event_type, generation_event_sequence, "
    "trigger_message_id, result_message_id, provider_event_id, cursor, "
    "payload_json, occurred_at_us, schema_version"
)


def _generation_event_from_row(row: tuple[Any, ...]) -> GenerationEvent:
    return GenerationEvent(
        workspace_id=row[0],
        conversation_id=row[1],
        branch_id=row[2],
        generation_job_id=row[3],
        generation_attempt_id=row[4],
        event_id=row[5],
        event_type=row[6],
        generation_event_sequence=row[7],
        trigger_message_id=row[8],
        result_message_id=row[9],
        provider_event_id=row[10],
        cursor=row[11],
        payload=_verified_json_object(row[12], "chat generation event payload"),
        occurred_at_us=row[13],
        schema_version=row[14],
    )


def read_generation_events(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> tuple[GenerationEvent, ...]:
    rows = connection.execute(
        f"SELECT {_GENERATION_EVENT_COLUMNS} FROM omnivia_chat_generation_events "
        "WHERE workspace_id = ? AND generation_job_id = ? "
        "ORDER BY generation_event_sequence",
        (workspace_id, generation_job_id),
    ).fetchall()
    return tuple(_generation_event_from_row(row) for row in rows)


_GENERATION_JOB_STATUS_PROJECTION_COLUMNS = (
    "workspace_id, conversation_id, generation_job_id, state, current_attempt_id, "
    "result_message_id, sanitized_error_code, sanitized_error_detail, version, "
    "schema_version, updated_at_us, finished_at_us, control_revision"
)


def _generation_job_status_projection_from_row(
    row: tuple[Any, ...],
) -> GenerationJobStatusProjection:
    return GenerationJobStatusProjection(
        workspace_id=row[0],
        conversation_id=row[1],
        generation_job_id=row[2],
        state=row[3],
        current_attempt_id=row[4],
        result_message_id=row[5],
        sanitized_error_code=row[6],
        sanitized_error_detail=row[7],
        version=row[8],
        schema_version=row[9],
        updated_at_us=row[10],
        finished_at_us=row[11],
        control_revision=row[12],
    )


def read_generation_job_status_projection(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> GenerationJobStatusProjection | None:
    row = connection.execute(
        f"SELECT {_GENERATION_JOB_STATUS_PROJECTION_COLUMNS} "
        "FROM omnivia_chat_generation_job_status_projection "
        "WHERE workspace_id = ? AND generation_job_id = ?",
        (workspace_id, generation_job_id),
    ).fetchone()
    return None if row is None else _generation_job_status_projection_from_row(row)


_GENERATION_ATTEMPT_OUTCOME_COLUMNS = (
    "workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
    "terminal_state, result_message_id, provider_event_id, retryable, "
    "sanitized_error_code, sanitized_error_detail, schema_version, occurred_at_us"
)


def _generation_attempt_outcome_from_row(
    row: tuple[Any, ...],
) -> GenerationAttemptOutcome:
    return GenerationAttemptOutcome(
        workspace_id=row[0],
        conversation_id=row[1],
        generation_job_id=row[2],
        generation_attempt_id=row[3],
        terminal_state=row[4],
        result_message_id=row[5],
        provider_event_id=row[6],
        retryable=bool(row[7]),
        sanitized_error_code=row[8],
        sanitized_error_detail=row[9],
        schema_version=row[10],
        occurred_at_us=row[11],
    )


def read_generation_attempt_outcome(
    connection: sqlite3.Connection, *, workspace_id: str, generation_attempt_id: str
) -> GenerationAttemptOutcome | None:
    row = connection.execute(
        f"SELECT {_GENERATION_ATTEMPT_OUTCOME_COLUMNS} "
        "FROM omnivia_chat_generation_attempt_outcomes "
        "WHERE workspace_id = ? AND generation_attempt_id = ?",
        (workspace_id, generation_attempt_id),
    ).fetchone()
    return None if row is None else _generation_attempt_outcome_from_row(row)


def read_generation_attempt_outcomes(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> tuple[GenerationAttemptOutcome, ...]:
    rows = connection.execute(
        f"SELECT {_GENERATION_ATTEMPT_OUTCOME_COLUMNS} "
        "FROM omnivia_chat_generation_attempt_outcomes "
        "WHERE workspace_id = ? AND generation_job_id = ? ORDER BY occurred_at_us, generation_attempt_id",
        (workspace_id, generation_job_id),
    ).fetchall()
    return tuple(_generation_attempt_outcome_from_row(row) for row in rows)


_GENERATION_TEXT_CHUNK_COLUMNS = (
    "workspace_id, conversation_id, generation_job_id, generation_attempt_id, "
    "chunk_ordinal, provider_event_id, text_content, content_hash, schema_version, "
    "occurred_at_us"
)


def _generation_text_chunk_from_row(row: tuple[Any, ...]) -> GenerationTextChunk:
    return GenerationTextChunk(
        workspace_id=row[0],
        conversation_id=row[1],
        generation_job_id=row[2],
        generation_attempt_id=row[3],
        chunk_ordinal=row[4],
        provider_event_id=row[5],
        text_content=row[6],
        content_hash=row[7],
        schema_version=row[8],
        occurred_at_us=row[9],
    )


def read_generation_text_chunks(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    generation_job_id: str,
    generation_attempt_id: str | None = None,
) -> tuple[GenerationTextChunk, ...]:
    query = (
        f"SELECT {_GENERATION_TEXT_CHUNK_COLUMNS} "
        "FROM omnivia_chat_generation_text_chunks "
        "WHERE workspace_id = ? AND generation_job_id = ?"
    )
    params: list[Any] = [workspace_id, generation_job_id]
    if generation_attempt_id is not None:
        query += " AND generation_attempt_id = ?"
        params.append(generation_attempt_id)
    query += " ORDER BY generation_attempt_id, chunk_ordinal"
    rows = connection.execute(query, params).fetchall()
    return tuple(_generation_text_chunk_from_row(row) for row in rows)


_GENERATION_REASONING_SUMMARY_COLUMNS = (
    "s.workspace_id, s.conversation_id, s.generation_job_id, s.generation_attempt_id, "
    "s.summary_ordinal, s.provider_event_id, s.provider_part_id, s.provider_step_id, "
    "s.summary_text, s.content_hash, s.schema_version, s.occurred_at_us"
)


def _generation_reasoning_summary_from_row(
    row: tuple[Any, ...],
) -> GenerationReasoningSummary:
    return GenerationReasoningSummary(
        workspace_id=row[0],
        conversation_id=row[1],
        generation_job_id=row[2],
        generation_attempt_id=row[3],
        summary_ordinal=row[4],
        provider_event_id=row[5],
        provider_part_id=row[6],
        provider_step_id=row[7],
        summary_text=row[8],
        content_hash=row[9],
        schema_version=row[10],
        occurred_at_us=row[11],
    )


def read_generation_reasoning_summaries(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    generation_job_id: str,
    generation_attempt_id: str | None = None,
) -> tuple[GenerationReasoningSummary, ...]:
    """Read summaries in provider order, and Attempts in Generation order."""
    query = (
        f"SELECT {_GENERATION_REASONING_SUMMARY_COLUMNS} "
        "FROM omnivia_chat_generation_reasoning_summaries s "
        "JOIN omnivia_chat_generation_attempts a "
        "ON a.workspace_id = s.workspace_id "
        "AND a.generation_job_id = s.generation_job_id "
        "AND a.generation_attempt_id = s.generation_attempt_id "
        "WHERE s.workspace_id = ? AND s.generation_job_id = ?"
    )
    params: list[Any] = [workspace_id, generation_job_id]
    if generation_attempt_id is not None:
        query += " AND s.generation_attempt_id = ?"
        params.append(generation_attempt_id)
    query += " ORDER BY a.attempt_number, s.summary_ordinal"
    rows = connection.execute(query, params).fetchall()
    return tuple(_generation_reasoning_summary_from_row(row) for row in rows)


_GENERATION_STRUCTURED_OUTPUT_COLUMNS = (
    "o.workspace_id, o.conversation_id, o.generation_job_id, o.generation_attempt_id, "
    "o.output_ordinal, o.provider_event_id, o.schema_ref, o.output_json, "
    "o.content_hash, o.schema_version, o.occurred_at_us"
)


def _generation_structured_output_from_row(
    row: tuple[Any, ...],
) -> GenerationStructuredOutput:
    output = _verified_json_object(row[7], "chat generation structured output")
    content_hash = _canonical_json_object_digest(output)
    if content_hash != row[8]:
        raise StorageError(
            "a stored chat generation structured output digest does not match its output"
        )
    return GenerationStructuredOutput(
        workspace_id=row[0],
        conversation_id=row[1],
        generation_job_id=row[2],
        generation_attempt_id=row[3],
        output_ordinal=row[4],
        provider_event_id=row[5],
        schema_ref=row[6],
        output=output,
        content_hash=row[8],
        schema_version=row[9],
        occurred_at_us=row[10],
    )


def read_generation_structured_outputs(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    generation_job_id: str,
    generation_attempt_id: str | None = None,
) -> tuple[GenerationStructuredOutput, ...]:
    """Read structured outputs in provider order and Attempts in Generation order."""
    query = (
        f"SELECT {_GENERATION_STRUCTURED_OUTPUT_COLUMNS} "
        "FROM omnivia_chat_generation_structured_outputs o "
        "JOIN omnivia_chat_generation_attempts a "
        "ON a.workspace_id = o.workspace_id "
        "AND a.generation_job_id = o.generation_job_id "
        "AND a.generation_attempt_id = o.generation_attempt_id "
        "WHERE o.workspace_id = ? AND o.generation_job_id = ?"
    )
    params: list[Any] = [workspace_id, generation_job_id]
    if generation_attempt_id is not None:
        query += " AND o.generation_attempt_id = ?"
        params.append(generation_attempt_id)
    query += " ORDER BY a.attempt_number, o.output_ordinal"
    rows = connection.execute(query, params).fetchall()
    return tuple(_generation_structured_output_from_row(row) for row in rows)


_DIRECTION_COLUMNS = (
    "workspace_id, conversation_id, branch_id, generation_job_id, target_attempt_id, "
    "direction_id, direction_sequence, actor_id, state, version, content_json, "
    "content_digest, requested_boundary, effective_boundary, supersedes_direction_id, "
    "superseded_by_direction_id, applied_attempt_id, applied_provider_invocation_id, "
    "applied_request_manifest_id, applied_iteration, terminal_reason_json, "
    "schema_version, created_at_us, updated_at_us, terminal_at_us"
)


def _direction_from_row(row: tuple[Any, ...]) -> Direction:
    content = _verified_json_object(row[10], "chat direction content")
    if "sha256:" + sha256(str(row[10]).encode("utf-8")).hexdigest() != row[11]:
        raise StorageError(
            "a stored chat direction content digest does not match its content"
        )
    return Direction(
        workspace_id=row[0],
        conversation_id=row[1],
        branch_id=row[2],
        generation_job_id=row[3],
        target_attempt_id=row[4],
        direction_id=row[5],
        direction_sequence=row[6],
        actor_id=row[7],
        state=row[8],
        version=row[9],
        content=content,
        content_digest=row[11],
        requested_boundary=row[12],
        effective_boundary=row[13],
        supersedes_direction_id=row[14],
        superseded_by_direction_id=row[15],
        applied_attempt_id=row[16],
        applied_provider_invocation_id=row[17],
        applied_request_manifest_id=row[18],
        applied_iteration=row[19],
        terminal_reason=(
            None
            if row[20] is None
            else _verified_json_object(row[20], "chat direction terminal reason")
        ),
        schema_version=row[21],
        created_at_us=row[22],
        updated_at_us=row[23],
        terminal_at_us=row[24],
    )


def read_direction(
    connection: sqlite3.Connection, *, workspace_id: str, direction_id: str
) -> Direction | None:
    row = connection.execute(
        f"SELECT {_DIRECTION_COLUMNS} FROM omnivia_chat_directions "
        "WHERE workspace_id = ? AND direction_id = ?",
        (workspace_id, direction_id),
    ).fetchone()
    return None if row is None else _direction_from_row(row)


def read_pending_direction(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> Direction | None:
    row = connection.execute(
        f"SELECT {_DIRECTION_COLUMNS} FROM omnivia_chat_directions "
        "WHERE workspace_id = ? AND generation_job_id = ? AND state = 'pending'",
        (workspace_id, generation_job_id),
    ).fetchone()
    return None if row is None else _direction_from_row(row)


def read_directions_for_generation_job(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> tuple[Direction, ...]:
    rows = connection.execute(
        f"SELECT {_DIRECTION_COLUMNS} FROM omnivia_chat_directions "
        "WHERE workspace_id = ? AND generation_job_id = ? "
        "ORDER BY direction_sequence, direction_id",
        (workspace_id, generation_job_id),
    ).fetchall()
    return tuple(_direction_from_row(row) for row in rows)


def read_actor_directions_for_branch(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    branch_id: str,
    actor_id: str,
) -> tuple[Direction, ...]:
    rows = connection.execute(
        f"SELECT {_DIRECTION_COLUMNS} FROM omnivia_chat_directions "
        "WHERE workspace_id = ? AND conversation_id = ? AND branch_id = ? "
        "AND actor_id = ? ORDER BY generation_job_id, direction_sequence, direction_id",
        (workspace_id, conversation_id, branch_id, actor_id),
    ).fetchall()
    return tuple(_direction_from_row(row) for row in rows)


_GENERATION_CONTINUATION_COLUMNS = (
    "workspace_id, conversation_id, generation_job_id, continuation_id, "
    "prior_attempt_id, next_attempt_id, direction_id, direction_version, "
    "provider_finish_id, prior_output_digest, schema_version, created_at_us"
)


def _generation_continuation_from_row(row: tuple[Any, ...]) -> GenerationContinuation:
    return GenerationContinuation(
        workspace_id=row[0],
        conversation_id=row[1],
        generation_job_id=row[2],
        continuation_id=row[3],
        prior_attempt_id=row[4],
        next_attempt_id=row[5],
        direction_id=row[6],
        direction_version=row[7],
        provider_finish_id=row[8],
        prior_output_digest=row[9],
        schema_version=row[10],
        created_at_us=row[11],
    )


def read_generation_continuation(
    connection: sqlite3.Connection, *, workspace_id: str, continuation_id: str
) -> GenerationContinuation | None:
    row = connection.execute(
        f"SELECT {_GENERATION_CONTINUATION_COLUMNS} "
        "FROM omnivia_chat_generation_continuations "
        "WHERE workspace_id = ? AND continuation_id = ?",
        (workspace_id, continuation_id),
    ).fetchone()
    return None if row is None else _generation_continuation_from_row(row)


def read_generation_continuation_for_direction(
    connection: sqlite3.Connection, *, workspace_id: str, direction_id: str
) -> GenerationContinuation | None:
    row = connection.execute(
        f"SELECT {_GENERATION_CONTINUATION_COLUMNS} "
        "FROM omnivia_chat_generation_continuations "
        "WHERE workspace_id = ? AND direction_id = ?",
        (workspace_id, direction_id),
    ).fetchone()
    return None if row is None else _generation_continuation_from_row(row)


_REQUEST_MANIFEST_COLUMNS = (
    "workspace_id, conversation_id, branch_id, generation_job_id, "
    "generation_attempt_id, trigger_message_id, provider_invocation_id, "
    "request_manifest_id, idempotency_key, schema_version, manifest_digest, "
    "request_manifest_body_json, created_at_us"
)


def _request_manifest_from_row(row: tuple[Any, ...]) -> RequestManifest:
    body = _verified_json_object(row[11], "chat request manifest body")
    digest = _canonical_json_object_digest(body)
    if digest != row[10]:
        raise StorageError(
            "a stored chat request manifest digest does not match its body"
        )
    return RequestManifest(
        workspace_id=row[0],
        conversation_id=row[1],
        branch_id=row[2],
        generation_job_id=row[3],
        generation_attempt_id=row[4],
        trigger_message_id=row[5],
        provider_invocation_id=row[6],
        request_manifest_id=row[7],
        idempotency_key=row[8],
        schema_version=row[9],
        manifest_digest=row[10],
        manifest_body=body,
        created_at_us=row[12],
    )


def read_request_manifest(
    connection: sqlite3.Connection, *, workspace_id: str, generation_attempt_id: str
) -> RequestManifest | None:
    row = connection.execute(
        f"SELECT {_REQUEST_MANIFEST_COLUMNS} FROM omnivia_chat_request_manifests "
        "WHERE workspace_id = ? AND generation_attempt_id = ?",
        (workspace_id, generation_attempt_id),
    ).fetchone()
    return None if row is None else _request_manifest_from_row(row)


def read_provider_invocation(
    connection: sqlite3.Connection, *, workspace_id: str, invocation_id: str
) -> ProviderInvocation | None:
    row = connection.execute(
        "SELECT workspace_id, invocation_id, conversation_id, job_id, "
        "generation_attempt_id, operation, configured_connection_id, "
        "configured_model_id, created_at_us FROM omnivia_provider_invocations "
        "WHERE workspace_id = ? AND invocation_id = ?",
        (workspace_id, invocation_id),
    ).fetchone()
    if row is None:
        return None
    return ProviderInvocation(
        workspace_id=row[0],
        invocation_id=row[1],
        conversation_id=row[2],
        job_id=row[3],
        generation_attempt_id=row[4],
        operation=row[5],
        configured_connection_id=row[6],
        configured_model_id=row[7],
        created_at_us=row[8],
    )


_CHAT_TURN_COLUMNS = (
    "workspace_id, conversation_id, branch_id, generation_job_id, "
    "generation_attempt_id, turn_id, state, current_step_id, version, "
    "schema_version, created_at_us, updated_at_us, finished_at_us"
)


def _chat_turn_from_row(row: tuple[Any, ...]) -> ChatTurn:
    return ChatTurn(
        workspace_id=row[0],
        conversation_id=row[1],
        branch_id=row[2],
        generation_job_id=row[3],
        generation_attempt_id=row[4],
        turn_id=row[5],
        state=row[6],
        current_step_id=row[7],
        version=row[8],
        schema_version=row[9],
        created_at_us=row[10],
        updated_at_us=row[11],
        finished_at_us=row[12],
    )


def read_chat_turn(
    connection: sqlite3.Connection, *, workspace_id: str, turn_id: str
) -> ChatTurn | None:
    row = connection.execute(
        f"SELECT {_CHAT_TURN_COLUMNS} FROM omnivia_chat_turns "
        "WHERE workspace_id = ? AND turn_id = ?",
        (workspace_id, turn_id),
    ).fetchone()
    return None if row is None else _chat_turn_from_row(row)


def read_chat_turn_by_attempt(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
) -> ChatTurn | None:
    row = connection.execute(
        f"SELECT {_CHAT_TURN_COLUMNS} FROM omnivia_chat_turns "
        "WHERE workspace_id = ? AND generation_job_id = ? "
        "AND generation_attempt_id = ?",
        (workspace_id, generation_job_id, generation_attempt_id),
    ).fetchone()
    return None if row is None else _chat_turn_from_row(row)


_CHAT_TURN_STEP_COLUMNS = (
    "workspace_id, conversation_id, turn_id, step_id, generation_job_id, "
    "generation_attempt_id, step_ordinal, step_kind, state, version, "
    "schema_version, created_at_us, updated_at_us, finished_at_us"
)


def _chat_turn_step_from_row(row: tuple[Any, ...]) -> ChatTurnStep:
    return ChatTurnStep(
        workspace_id=row[0],
        conversation_id=row[1],
        turn_id=row[2],
        step_id=row[3],
        generation_job_id=row[4],
        generation_attempt_id=row[5],
        step_ordinal=row[6],
        step_kind=row[7],
        state=row[8],
        version=row[9],
        schema_version=row[10],
        created_at_us=row[11],
        updated_at_us=row[12],
        finished_at_us=row[13],
    )


def read_chat_turns_for_conversation(
    connection: sqlite3.Connection, *, workspace_id: str, conversation_id: str
) -> tuple[ChatTurn, ...]:
    """Every Turn of one Conversation, oldest first.

    B1 (R151.D9): a snapshot states which Message each Turn produced, so a reader can
    attribute a turn's tool calls to the message they belong to. Bounded by the caller.
    """
    rows = connection.execute(
        f"SELECT {_CHAT_TURN_COLUMNS} FROM omnivia_chat_turns "
        "WHERE workspace_id = ? AND conversation_id = ? "
        "ORDER BY created_at_us ASC, turn_id ASC",
        (workspace_id, conversation_id),
    ).fetchall()
    return tuple(_chat_turn_from_row(row) for row in rows)


def read_chat_turn_steps(
    connection: sqlite3.Connection, *, workspace_id: str, turn_id: str
) -> tuple[ChatTurnStep, ...]:
    rows = connection.execute(
        f"SELECT {_CHAT_TURN_STEP_COLUMNS} FROM omnivia_chat_turn_steps "
        "WHERE workspace_id = ? AND turn_id = ? ORDER BY step_ordinal",
        (workspace_id, turn_id),
    ).fetchall()
    return tuple(_chat_turn_step_from_row(row) for row in rows)


_CHAT_TOOL_CALL_COLUMNS = (
    "workspace_id, conversation_id, turn_id, step_id, generation_job_id, "
    "generation_attempt_id, tool_call_id, tool_name, tool_version, registry_ref, "
    "state, policy_state, proposed_arguments_json, proposed_arguments_digest, "
    "post_policy_arguments_json, post_policy_arguments_digest, "
    "executed_arguments_digest, result_id, failure_code, version, schema_version, "
    "created_at_us, updated_at_us, finished_at_us"
)


def _chat_tool_call_from_row(row: tuple[Any, ...]) -> ChatToolCall:
    proposed_arguments = _verified_json_object(row[12], "chat tool proposed arguments")
    proposed_digest = _canonical_json_object_digest(proposed_arguments)
    if proposed_digest != row[13]:
        raise StorageError(
            "a stored chat tool proposed-arguments digest does not match"
        )
    post_policy_arguments = (
        None
        if row[14] is None
        else _verified_json_object(row[14], "chat tool post-policy arguments")
    )
    if post_policy_arguments is None:
        if row[15] is not None:
            raise StorageError("a stored chat tool post-policy digest has no arguments")
    elif _canonical_json_object_digest(post_policy_arguments) != row[15]:
        raise StorageError("a stored chat tool post-policy digest does not match")
    return ChatToolCall(
        workspace_id=row[0],
        conversation_id=row[1],
        turn_id=row[2],
        step_id=row[3],
        generation_job_id=row[4],
        generation_attempt_id=row[5],
        tool_call_id=row[6],
        tool_name=row[7],
        tool_version=row[8],
        registry_ref=row[9],
        state=row[10],
        policy_state=row[11],
        proposed_arguments=proposed_arguments,
        proposed_arguments_digest=row[13],
        post_policy_arguments=post_policy_arguments,
        post_policy_arguments_digest=row[15],
        executed_arguments_digest=row[16],
        result_id=row[17],
        failure_code=row[18],
        version=row[19],
        schema_version=row[20],
        created_at_us=row[21],
        updated_at_us=row[22],
        finished_at_us=row[23],
    )


def read_chat_tool_call(
    connection: sqlite3.Connection, *, workspace_id: str, tool_call_id: str
) -> ChatToolCall | None:
    row = connection.execute(
        f"SELECT {_CHAT_TOOL_CALL_COLUMNS} FROM omnivia_chat_tool_calls "
        "WHERE workspace_id = ? AND tool_call_id = ?",
        (workspace_id, tool_call_id),
    ).fetchone()
    return None if row is None else _chat_tool_call_from_row(row)


def read_chat_tool_calls(
    connection: sqlite3.Connection, *, workspace_id: str, turn_id: str
) -> tuple[ChatToolCall, ...]:
    """One turn's tool calls in the order the turn made them: their step ordinal, never the clock."""
    columns = ", ".join(f"c.{name.strip()}" for name in _CHAT_TOOL_CALL_COLUMNS.split(","))
    rows = connection.execute(
        f"SELECT {columns} FROM omnivia_chat_tool_calls c "
        "JOIN omnivia_chat_turn_steps s ON s.workspace_id = c.workspace_id AND s.step_id = c.step_id "
        "WHERE c.workspace_id = ? AND c.turn_id = ? ORDER BY s.step_ordinal, c.tool_call_id",
        (workspace_id, turn_id),
    ).fetchall()
    return tuple(_chat_tool_call_from_row(row) for row in rows)


#: The governed ceiling on tool calls one snapshot carries. Chosen to match
#: `.directions`' own bound rather than invented: a snapshot is one bounded
#: observation, and a conversation that has run more tool calls than this needs
#: a paged read rather than a silently shortened snapshot.
CONVERSATION_SNAPSHOT_TOOL_CALL_MAXIMUM: Final = 64


def read_chat_tool_calls_for_generation_job(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> tuple[ChatToolCall, ...]:
    """Every tool call of one generation JOB, across all of its attempts.

    By job rather than by attempt because a Direction continuation assembles its
    text from the durable chunks of several attempts, so the parts beside that
    text have to span the same set. Not every attempt of a job is in that set:
    a Retry's answer is its own attempt's, so the caller keeps the attempts its
    text spans.

    Ordered by PROVIDER order: attempt number, then the call's step ordinal within
    its turn. The step ordinal is assigned in stream order, whereas `created_at_us`
    is a clock reading that ties for calls recorded in one tick, and a tie broken
    by `tool_call_id` (a hash) would reorder them. The order is deterministic, which
    the Message's own `content_hash` needs, because it is computed over the parts.
    """
    columns = ", ".join(
        f"c.{name.strip()}" for name in _CHAT_TOOL_CALL_COLUMNS.split(",")
    )
    rows = connection.execute(
        f"SELECT {columns} FROM omnivia_chat_tool_calls c "
        "JOIN omnivia_chat_turn_steps s "
        "ON s.workspace_id = c.workspace_id AND s.step_id = c.step_id "
        "JOIN omnivia_chat_generation_attempts a "
        "ON a.workspace_id = c.workspace_id AND a.generation_attempt_id = c.generation_attempt_id "
        "WHERE c.workspace_id = ? AND c.generation_job_id = ? "
        "ORDER BY a.attempt_number, s.step_ordinal, c.tool_call_id",
        (workspace_id, generation_job_id),
    ).fetchall()
    return tuple(_chat_tool_call_from_row(row) for row in rows)


def read_chat_tool_calls_for_conversation(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    maximum: int = CONVERSATION_SNAPSHOT_TOOL_CALL_MAXIMUM,
) -> tuple[tuple[ChatToolCall, ...], bool]:
    """Every tool call of one conversation, bounded, with whether it truncated.

    `read_chat_tool_calls` is scoped by TURN, which is what the lifecycle itself
    needs; a snapshot is scoped by conversation. Same table, same ordering rule,
    one row past the bound read so truncation is a fact rather than a guess --
    exactly how the generation-job and queue reads in this module already report
    theirs.

    B5 (2): ordered as the work was done, never by the clock: by Generation Job in
    the order the snapshot's `generationJobs` states (`createdAt`, then `jobId`),
    then by attempt number and the call's step ordinal -- within one job the order
    `read_chat_tool_calls_for_generation_job` gives its Message's parts. A clock
    reading ties for calls recorded in one tick (and can step back), and a tie
    broken by `tool_call_id` (a hash) reversed them. Past the bound the NEWEST
    calls are kept -- the one a turn may be blocked on is the newest -- so the read
    runs newest first and is reversed back into that order.
    """
    columns = ", ".join(f"c.{name.strip()}" for name in _CHAT_TOOL_CALL_COLUMNS.split(","))
    rows = connection.execute(
        f"SELECT {columns} FROM omnivia_chat_tool_calls c "
        "JOIN omnivia_chat_generation_jobs j "
        "ON j.workspace_id = c.workspace_id AND j.generation_job_id = c.generation_job_id "
        "JOIN omnivia_chat_generation_attempts a "
        "ON a.workspace_id = c.workspace_id AND a.generation_attempt_id = c.generation_attempt_id "
        "JOIN omnivia_chat_turn_steps s ON s.workspace_id = c.workspace_id AND s.step_id = c.step_id "
        "WHERE c.workspace_id = ? AND c.conversation_id = ? "
        "ORDER BY j.created_at_us / 1000 DESC, j.generation_job_id DESC, a.attempt_number DESC, "
        "s.step_ordinal DESC, c.tool_call_id DESC LIMIT ?",
        (workspace_id, conversation_id, maximum + 1),
    ).fetchall()
    calls = tuple(_chat_tool_call_from_row(row) for row in reversed(rows[:maximum]))
    return calls, len(rows) > maximum


_CHAT_TOOL_RESULT_COLUMNS = (
    "workspace_id, conversation_id, turn_id, step_id, generation_job_id, "
    "generation_attempt_id, tool_call_id, result_id, status, result_payload_json, "
    "result_digest, schema_version, created_at_us"
)


def _chat_tool_result_from_row(row: tuple[Any, ...]) -> ChatToolResult:
    result_payload = _verified_json_object(row[9], "chat tool result payload")
    digest = _canonical_json_object_digest(result_payload)
    if digest != row[10]:
        raise StorageError(
            "a stored chat tool result digest does not match its payload"
        )
    return ChatToolResult(
        workspace_id=row[0],
        conversation_id=row[1],
        turn_id=row[2],
        step_id=row[3],
        generation_job_id=row[4],
        generation_attempt_id=row[5],
        tool_call_id=row[6],
        result_id=row[7],
        status=row[8],
        result_payload=result_payload,
        result_digest=row[10],
        schema_version=row[11],
        created_at_us=row[12],
    )


def read_chat_tool_result(
    connection: sqlite3.Connection, *, workspace_id: str, tool_call_id: str
) -> ChatToolResult | None:
    row = connection.execute(
        f"SELECT {_CHAT_TOOL_RESULT_COLUMNS} FROM omnivia_chat_tool_results "
        "WHERE workspace_id = ? AND tool_call_id = ?",
        (workspace_id, tool_call_id),
    ).fetchone()
    return None if row is None else _chat_tool_result_from_row(row)


_CHAT_TOOL_LIFECYCLE_COLUMNS = (
    "workspace_id, tool_call_id, lifecycle_sequence, state, wait_id, agent_run_id, "
    "reason_code, result_id, evidence_refs_json, artifact_refs_json, occurred_at_us, "
    "schema_version"
)


def _chat_tool_lifecycle_event_from_row(row: tuple[Any, ...]) -> ChatToolLifecycleEvent:
    return ChatToolLifecycleEvent(
        workspace_id=row[0],
        tool_call_id=row[1],
        lifecycle_sequence=row[2],
        state=row[3],
        wait_id=row[4],
        agent_run_id=row[5],
        reason_code=row[6],
        result_id=row[7],
        evidence_refs=tuple(json.loads(row[8])),
        artifact_refs=tuple(json.loads(row[9])),
        occurred_at_us=row[10],
        schema_version=row[11],
    )


def read_chat_tool_lifecycle(
    connection: sqlite3.Connection, *, workspace_id: str, tool_call_id: str
) -> tuple[ChatToolLifecycleEvent, ...]:
    """Every state of one tool call, in the order it happened."""
    rows = connection.execute(
        f"SELECT {_CHAT_TOOL_LIFECYCLE_COLUMNS} FROM omnivia_chat_tool_lifecycle_events "
        "WHERE workspace_id = ? AND tool_call_id = ? ORDER BY lifecycle_sequence",
        (workspace_id, tool_call_id),
    ).fetchall()
    return tuple(_chat_tool_lifecycle_event_from_row(row) for row in rows)


def read_open_chat_tool_lifecycle_heads(
    connection: sqlite3.Connection, *, workspace_id: str
) -> tuple[ChatToolLifecycleEvent, ...]:
    """The latest event of every tool call that has not reached a terminal state."""
    rows = connection.execute(
        f"SELECT {_CHAT_TOOL_LIFECYCLE_COLUMNS} FROM omnivia_chat_tool_lifecycle_events e "
        "WHERE e.workspace_id = ? AND e.state IN "
        "('prepared', 'policy_checking', 'awaiting_review', 'running', 'interrupted') "
        "AND e.lifecycle_sequence = (SELECT MAX(x.lifecycle_sequence) "
        "FROM omnivia_chat_tool_lifecycle_events x "
        "WHERE x.workspace_id = e.workspace_id AND x.tool_call_id = e.tool_call_id) "
        "ORDER BY e.occurred_at_us, e.tool_call_id",
        (workspace_id,),
    ).fetchall()
    return tuple(_chat_tool_lifecycle_event_from_row(row) for row in rows)


_CHAT_WAIT_DECISION_COLUMNS = (
    "workspace_id, wait_id, command_id, command_kind, actor_id, outcome, request_version, "
    "target_action_digest, target_resource_revision, authorization_basis, request_digest, "
    "answer_digest, answer_bytes, audit_ref, decided_at_us, schema_version"
)


def _read_chat_wait_decision(
    connection: sqlite3.Connection, *, workspace_id: str, column: str, value: str
) -> ChatWaitDecision | None:
    row = connection.execute(
        f"SELECT {_CHAT_WAIT_DECISION_COLUMNS} FROM omnivia_chat_wait_decisions "
        f"WHERE workspace_id = ? AND {column} = ?",
        (workspace_id, value),
    ).fetchone()
    return None if row is None else ChatWaitDecision(*row)


def read_chat_wait_decision_by_command(
    connection: sqlite3.Connection, *, workspace_id: str, command_id: str
) -> ChatWaitDecision | None:
    return _read_chat_wait_decision(
        connection, workspace_id=workspace_id, column="command_id", value=command_id
    )


def read_chat_wait_decision_by_wait(
    connection: sqlite3.Connection, *, workspace_id: str, wait_id: str
) -> ChatWaitDecision | None:
    return _read_chat_wait_decision(
        connection, workspace_id=workspace_id, column="wait_id", value=wait_id
    )


_QUEUE_ORDER_PROJECTION_COLUMNS = (
    "workspace_id, conversation_id, queued_submission_id, queue_position, version, "
    "updated_by_actor_id, updated_at_us"
)


def _queue_order_projection_from_row(row: tuple[Any, ...]) -> QueueOrderProjection:
    return QueueOrderProjection(
        workspace_id=row[0],
        conversation_id=row[1],
        queued_submission_id=row[2],
        queue_position=row[3],
        version=row[4],
        updated_by_actor_id=row[5],
        updated_at_us=row[6],
    )


def read_queue_pause(
    connection: sqlite3.Connection, *, workspace_id: str, conversation_id: str, branch_id: str
) -> QueuePause | None:
    """The path's latest open pause, or `None` while its queue may advance (R151.D3)."""
    row = connection.execute(
        "SELECT workspace_id, conversation_id, branch_id, generation_job_id, cause, "
        "paused_at_us, pause_sequence FROM omnivia_chat_queue_pauses "
        "WHERE workspace_id = ? AND conversation_id = ? AND branch_id = ? "
        "AND resumed_at_us IS NULL "
        "ORDER BY pause_sequence DESC LIMIT 1",
        (workspace_id, conversation_id, branch_id),
    ).fetchone()
    return None if row is None else QueuePause(*row)


def pause_queues_after_uncertain_answers(
    connection: sqlite3.Connection, *, workspace_id: str, now_us: int
) -> int:
    """Pause every path whose job is still `running` at service start (R151.D3).

    Nothing else recovers such a job, so its answer is uncertain. Only a path with a
    waiting row is paused -- as 0081's trigger does for a failed answer -- and each job
    at most once: a path the person already resumed past this job stays resumed, so a
    restart cannot undo a Resume. One statement per job, so each takes its path's next
    `pause_sequence` even when two jobs share a path. The caller holds the fenced
    transaction.
    """
    uncertain = connection.execute(
        "SELECT j.conversation_id, j.branch_id, j.generation_job_id "
        "FROM omnivia_chat_generation_job_status_projection s "
        "JOIN omnivia_chat_generation_jobs j ON j.workspace_id = s.workspace_id "
        "AND j.generation_job_id = s.generation_job_id "
        "WHERE s.workspace_id = ? AND s.state = 'running' AND EXISTS ("
        "SELECT 1 FROM omnivia_chat_queued_submissions q "
        "WHERE q.workspace_id = j.workspace_id AND q.conversation_id = j.conversation_id "
        "AND q.branch_id = j.branch_id AND q.state = 'queued' AND NOT EXISTS ("
        "SELECT 1 FROM omnivia_chat_generation_jobs g "
        "WHERE g.workspace_id = q.workspace_id AND g.conversation_id = q.conversation_id "
        "AND g.branch_id = q.branch_id AND g.idempotency_key = q.idempotency_key)) "
        "ORDER BY j.created_at_us, j.generation_job_id",
        (workspace_id,),
    ).fetchall()
    paused = 0
    for conversation_id, branch_id, generation_job_id in uncertain:
        cursor = connection.execute(
            "INSERT INTO omnivia_chat_queue_pauses (workspace_id, conversation_id, "
            "branch_id, generation_job_id, cause, paused_at_us, pause_sequence) "
            "VALUES (?, ?, ?, ?, 'outcome_unknown', ?, ("
            "SELECT COALESCE(MAX(pause_sequence), 0) + 1 FROM omnivia_chat_queue_pauses "
            "WHERE workspace_id = ? AND conversation_id = ? AND branch_id = ?)) "
            "ON CONFLICT (workspace_id, conversation_id, branch_id, generation_job_id) "
            "DO UPDATE SET cause = excluded.cause, paused_at_us = excluded.paused_at_us, "
            "resumed_at_us = NULL, pause_sequence = excluded.pause_sequence "
            "WHERE omnivia_chat_queue_pauses.cause <> 'outcome_unknown'",
            (
                workspace_id,
                conversation_id,
                branch_id,
                generation_job_id,
                now_us,
                workspace_id,
                conversation_id,
                branch_id,
            ),
        )
        paused += cursor.rowcount
    return paused


def read_queue_order_projection(
    connection: sqlite3.Connection, *, workspace_id: str, queued_submission_id: str
) -> QueueOrderProjection | None:
    row = connection.execute(
        f"SELECT {_QUEUE_ORDER_PROJECTION_COLUMNS} FROM omnivia_chat_queue_order_projection "
        "WHERE workspace_id = ? AND queued_submission_id = ?",
        (workspace_id, queued_submission_id),
    ).fetchone()
    return None if row is None else _queue_order_projection_from_row(row)


def read_queue_order_for_conversation(
    connection: sqlite3.Connection, *, workspace_id: str, conversation_id: str
) -> tuple[QueueOrderProjection, ...]:
    rows = connection.execute(
        f"SELECT {_QUEUE_ORDER_PROJECTION_COLUMNS} FROM omnivia_chat_queue_order_projection "
        "WHERE workspace_id = ? AND conversation_id = ? ORDER BY queue_position, queued_submission_id",
        (workspace_id, conversation_id),
    ).fetchall()
    return tuple(_queue_order_projection_from_row(row) for row in rows)


_OUTBOX_COLUMNS = (
    "workspace_id, outbox_cursor, domain_event_id, event_kind, conversation_id, "
    "generation_job_id, payload_json, delivery_state, delivery_attempts, "
    "next_delivery_after_us, delivered_at_us, retained_until_us, created_at_us"
)


def _outbox_entry_from_row(row: tuple[Any, ...]) -> OutboxEntry:
    return OutboxEntry(
        workspace_id=row[0],
        outbox_cursor=row[1],
        domain_event_id=row[2],
        event_kind=row[3],
        conversation_id=row[4],
        generation_job_id=row[5],
        payload=_verified_json_object(row[6], "chat outbox payload"),
        delivery_state=row[7],
        delivery_attempts=row[8],
        next_delivery_after_us=row[9],
        delivered_at_us=row[10],
        retained_until_us=row[11],
        created_at_us=row[12],
    )


def read_outbox_event(
    connection: sqlite3.Connection, *, workspace_id: str, domain_event_id: str
) -> OutboxEntry | None:
    """One outbox row by its domain event identity."""
    row = connection.execute(
        f"SELECT {_OUTBOX_COLUMNS} FROM omnivia_chat_transactional_outbox "
        "WHERE workspace_id = ? AND domain_event_id = ?",
        (workspace_id, domain_event_id),
    ).fetchone()
    return None if row is None else _outbox_entry_from_row(row)


def read_outbox_events_since(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    after_cursor: int = 0,
    limit: int = 100,
) -> tuple[OutboxEntry, ...]:
    """Outbox rows after a delivery cursor, in cursor order -- the delivery
    worker's own read.
    """
    rows = connection.execute(
        f"SELECT {_OUTBOX_COLUMNS} FROM omnivia_chat_transactional_outbox "
        "WHERE workspace_id = ? AND outbox_cursor > ? ORDER BY outbox_cursor LIMIT ?",
        (workspace_id, after_cursor, limit),
    ).fetchall()
    return tuple(_outbox_entry_from_row(row) for row in rows)


#: `queries.schema.json#/$defs/ConversationSnapshotResult.queuedSubmissions`'
#: governed maximum. `read_conversation_snapshot_inputs` reads one row past it so
#: `queued_submissions_truncated` can tell a complete queue apart from one this
#: bound cannot represent -- the caller fails closed on the latter rather than
#: silently answering a partial queue.
_QUEUE_SNAPSHOT_LIMIT: Final = 200

#: `queries.schema.json#/$defs/BranchPathResult.generationJobIds`' governed
#: maximum, read one past for the same complete-or-fail reason the queue bound is.
_BRANCH_JOB_SNAPSHOT_LIMIT: Final = 4096


def read_branch_generation_job_ids(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    branch_id: str,
    limit: int = _BRANCH_JOB_SNAPSHOT_LIMIT,
) -> tuple[str, ...]:
    """Every durable generation job id on one branch, oldest first.

    Identities only, and every one of them: a job is durable from the moment
    `SubmitMessage` opens it, long before any assistant result Message references
    it, so a `queued` or `running` job is here exactly as a `succeeded` one is.
    Ordered by `(created_at_us, generation_job_id)` so the projection built from
    this is stable across reads. Nothing else about a job -- state, lease, attempt,
    provider content or error detail -- is read.
    """
    rows = connection.execute(
        "SELECT generation_job_id FROM omnivia_chat_generation_jobs "
        "WHERE workspace_id = ? AND conversation_id = ? AND branch_id = ? "
        "ORDER BY created_at_us, generation_job_id LIMIT ?",
        (workspace_id, conversation_id, branch_id, limit),
    ).fetchall()
    return tuple(row[0] for row in rows)


def read_conversation_snapshot_inputs(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    actor_id: str,
    device_id: str = "",
    branch_id: str | None = None,
    max_path_messages: int = 1024,
) -> ConversationSnapshotInputs | None:
    """Every row an authoritative Conversation snapshot is composed from.

    Workspace-scoped throughout, and `None` for a conversation this workspace does
    not hold -- the same answer :func:`read_conversation` already gives, so this is
    no wider an existence oracle than the read it starts from.

    The branch is the caller's `branch_id`, else the actor/device view state's
    active branch, else the conversation's default branch. A resolved branch that
    belongs to a different conversation is treated as absent, the same as one that
    does not exist. The path is that branch's head walked back through
    `parent_message_id` and reversed into chronological order, bounded by
    `max_path_messages`; a chain longer than the bound is truncated at its oldest
    end, so the newest messages -- the ones a snapshot exists to show -- are always
    present. The walk stops rather than raising on a missing parent row or a cycle.

    `generation_job_ids` is the selected branch's complete durable job projection --
    the path's own job references *plus* every job row that branch holds, including
    one still `queued` or `running` with no result Message yet. That set is complete
    or it is nothing: one row past the governed 4096 maximum is read, and
    `generation_job_ids_truncated` says so rather than a silently shortened list.

    All of it -- the conversation, the view state, the branch, the message walk and
    every message's parts -- is read inside one explicit read transaction, so a
    concurrent write between two of these reads can never produce a snapshot whose
    pieces disagree about the moment they were read at. A caller already holding a
    transaction keeps it: only a transaction begun here is committed or rolled back
    here, matching `governed.py` and `graph.py`'s own ownership rule.
    """
    if not 1 <= max_path_messages <= 1024:
        raise StorageError(
            f"max_path_messages must be between 1 and 1024, got {max_path_messages}"
        )

    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN")
    try:
        conversation = read_conversation(
            connection, workspace_id=workspace_id, conversation_id=conversation_id
        )
        if conversation is None:
            result = None
        else:
            view_state = read_actor_view_state(
                connection,
                workspace_id=workspace_id,
                conversation_id=conversation_id,
                actor_id=actor_id,
                device_id=device_id,
            )
            selected = branch_id
            if selected is None and view_state is not None:
                selected = view_state.active_branch_id
            if selected is None:
                selected = conversation.default_branch_id

            branch = (
                None
                if selected is None
                else read_branch(
                    connection, workspace_id=workspace_id, branch_id=selected
                )
            )
            if branch is not None and branch.conversation_id != conversation_id:
                branch = None

            path: list[Message] = []
            if branch is not None:
                message_id: str | None = branch.current_head_message_id
                seen: set[str] = set()
                with authorised(connection, mutations=False, ddl=False) as fenced:
                    while message_id is not None and len(path) < max_path_messages:
                        if message_id in seen:
                            break
                        seen.add(message_id)
                        row = fenced.execute(
                            f"SELECT {_MESSAGE_COLUMNS} FROM omnivia_chat_messages "
                            "WHERE workspace_id = ? AND conversation_id = ? "
                            "AND message_id = ?",
                            (workspace_id, conversation_id, message_id),
                        ).fetchone()
                        if row is None:
                            break
                        message = _message_from_row(row)
                        path.append(message)
                        message_id = message.parent_message_id
            path.reverse()

            parts = {
                message.message_id: read_message_parts(
                    connection, workspace_id=workspace_id, message_id=message.message_id
                )
                for message in path
            }
            # Every durable job on the selected branch, not merely the ones a
            # result Message already names: a job is opened in the same transaction
            # as the user Message that triggers it, so a snapshot taken between
            # `SubmitMessage` and the assistant reply must still publish it. Path
            # ids stay first and in path order -- an ancestor message carried over
            # from a forked-from branch names a job this branch does not own, and
            # dropping it would narrow what the projection already published.
            branch_job_ids = (
                ()
                if branch is None
                else read_branch_generation_job_ids(
                    connection,
                    workspace_id=workspace_id,
                    conversation_id=conversation_id,
                    branch_id=branch.branch_id,
                    limit=_BRANCH_JOB_SNAPSHOT_LIMIT + 1,
                )
            )
            job_ids = tuple(
                dict.fromkeys(
                    (
                        *(
                            message.generation_job_id
                            for message in path
                            if message.generation_job_id is not None
                        ),
                        *branch_job_ids,
                    )
                )
            )

            # The selected path's rows only, bounded on that scope (R151.C4). Every
            # queued row names an open branch, so a branchless conversation has none.
            queue_rows = (
                ()
                if branch is None
                else read_active_queue_for_actor(
                    connection,
                    workspace_id=workspace_id,
                    conversation_id=conversation_id,
                    actor_id=actor_id,
                    limit=_QUEUE_SNAPSHOT_LIMIT + 1,
                    branch_id=branch.branch_id,
                )
            )

            # C8's tool calls, read INSIDE this window like every other member.
            tool_calls, tool_calls_truncated = read_chat_tool_calls_for_conversation(
                connection, workspace_id=workspace_id, conversation_id=conversation_id
            )
            result = ConversationSnapshotInputs(
                conversation=conversation,
                branch=branch,
                view_state=view_state,
                path=tuple(path),
                parts_by_message_id=MappingProxyType(parts),
                generation_job_ids=job_ids,
                generation_job_ids_truncated=len(job_ids) > _BRANCH_JOB_SNAPSHOT_LIMIT,
                queued_submissions=queue_rows[:_QUEUE_SNAPSHOT_LIMIT],
                queued_submissions_truncated=len(queue_rows) > _QUEUE_SNAPSHOT_LIMIT,
                turns=read_chat_turns_for_conversation(
                    connection,
                    workspace_id=conversation.workspace_id,
                    conversation_id=conversation.conversation_id,
                ),
                queue_pause=(
                    None
                    if branch is None
                    else read_queue_pause(
                        connection,
                        workspace_id=workspace_id,
                        conversation_id=conversation_id,
                        branch_id=branch.branch_id,
                    )
                ),
                # R151.D2: SaveDraft names no device, so every draft is written at
                # device "" -- read there, or a snapshot taken with a device id
                # (which its view state needs) would never show a saved draft.
                drafts=read_active_drafts(
                    connection,
                    workspace_id=workspace_id,
                    conversation_id=conversation_id,
                    actor_id=actor_id,
                    device_id="",
                ),
                message_feedback=read_message_feedback_for_actor(
                    connection,
                    workspace_id=workspace_id,
                    conversation_id=conversation_id,
                    actor_id=actor_id,
                ),
                tool_calls=tool_calls,
                tool_calls_truncated=tool_calls_truncated,
            )
    except BaseException:
        if owns_transaction:
            connection.execute("ROLLBACK")
        raise
    if owns_transaction:
        connection.execute("COMMIT")
    return result


# --- bounded list reads for `chat.query` -----------------------------------------
#
# Three reads, each keyset-paged on a persisted sort key and a unique tiebreaker, so
# a page is a bounded index range and a cursor is a position, never an offset. All
# parameterised; the only text spliced into SQL is the fixed fragments below.
#
# A message is *accessible* when it is not tombstoned and not `internal`. There is no
# per-conversation ACL in this model (the snapshot reader scopes by workspace and the
# authenticated actor alone), so visibility here is exactly those two durable facts.

_ACCESSIBLE_MESSAGE = "tombstoned_at_us IS NULL AND visibility <> 'internal'"


def _prefixed(columns: str, alias: str) -> str:
    return ", ".join(f"{alias}.{column.strip()}" for column in columns.split(","))


@dataclass(frozen=True, slots=True)
class BranchListEntry:
    branch: Branch
    last_advanced_at_us: int | None


def read_branch_page(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    include_archived: bool,
    after: tuple[int, str] | None,
    limit: int,
) -> tuple[BranchListEntry, ...]:
    """Branch rows of one conversation by `(created_at_us, branch_id)`, tombstoned excluded.

    Reads the branch row and its head event's instant only; no message is loaded, so
    listing branches never touches an inactive transcript.
    """
    sql = (
        f"SELECT {_prefixed(_BRANCH_COLUMNS, 'b')}, "
        "(SELECT e.occurred_at_us FROM omnivia_chat_branch_head_events e "
        "WHERE e.workspace_id = b.workspace_id AND e.branch_id = b.branch_id "
        "AND e.head_version = b.head_version) "
        "FROM omnivia_chat_message_branches b "
        "WHERE b.workspace_id = ? AND b.conversation_id = ? AND b.state IN (?, ?)"
    )
    params: list[Any] = [
        workspace_id,
        conversation_id,
        "open",
        "archived" if include_archived else "open",
    ]
    if after is not None:
        sql += " AND (b.created_at_us > ? OR (b.created_at_us = ? AND b.branch_id > ?))"
        params += [after[0], after[0], after[1]]
    sql += " ORDER BY b.created_at_us, b.branch_id LIMIT ?"
    params.append(limit)
    return tuple(
        BranchListEntry(branch=_branch_from_row(row[:17]), last_advanced_at_us=row[17])
        for row in connection.execute(sql, params).fetchall()
    )


def read_message_ancestry_accessible(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    message_id: str,
) -> bool | None:
    """Whether a message and every ancestor to the root are accessible; `None` if absent.

    `UNION` rather than `UNION ALL` so a malformed parent cycle terminates.
    """
    row = connection.execute(
        "WITH RECURSIVE up(message_id, parent_message_id, ok) AS ("
        "SELECT message_id, parent_message_id, "
        f"({_ACCESSIBLE_MESSAGE}) FROM omnivia_chat_messages "
        "WHERE workspace_id = ? AND conversation_id = ? AND message_id = ? "
        "UNION "
        "SELECT m.message_id, m.parent_message_id, "
        "(m.tombstoned_at_us IS NULL AND m.visibility <> 'internal') "
        "FROM omnivia_chat_messages m JOIN up ON m.message_id = up.parent_message_id "
        "WHERE m.workspace_id = ? AND m.conversation_id = ?) "
        "SELECT COUNT(*), MIN(ok) FROM up",
        (workspace_id, conversation_id, message_id, workspace_id, conversation_id),
    ).fetchone()
    if row[0] == 0:
        return None
    return bool(row[1] == 1)


def read_accessible_descendants(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    from_message_id: str,
    after_sequence: int,
    limit: int,
) -> tuple[tuple[Message, tuple[MessagePart, ...]], ...]:
    """The strict subtree under `from_message_id`, by `conversation_sequence`, with parts.

    The walk descends only through accessible messages, so a descendant reachable
    solely through a tombstoned or internal one is never returned. Internal parts are
    dropped. The traversal is bounded by the subtree, not the page; the page is bounded
    by `limit`. ponytail: re-walks the subtree per page, a materialised path column is
    the upgrade if a single divergence ever holds more than a few thousand messages.
    """
    rows = connection.execute(
        "WITH RECURSIVE sub(message_id) AS ("
        "SELECT message_id FROM omnivia_chat_messages "
        f"WHERE workspace_id = ? AND conversation_id = ? AND parent_message_id = ? "
        f"AND {_ACCESSIBLE_MESSAGE} "
        "UNION "
        "SELECT m.message_id FROM omnivia_chat_messages m "
        "JOIN sub ON m.parent_message_id = sub.message_id "
        "WHERE m.workspace_id = ? AND m.conversation_id = ? "
        "AND m.tombstoned_at_us IS NULL AND m.visibility <> 'internal') "
        f"SELECT {_MESSAGE_COLUMNS} FROM omnivia_chat_messages "
        "WHERE workspace_id = ? AND conversation_id = ? AND conversation_sequence > ? "
        "AND message_id IN (SELECT message_id FROM sub) "
        "ORDER BY conversation_sequence LIMIT ?",
        (
            workspace_id,
            conversation_id,
            from_message_id,
            workspace_id,
            conversation_id,
            workspace_id,
            conversation_id,
            after_sequence,
            limit,
        ),
    ).fetchall()
    messages = tuple(_message_from_row(row) for row in rows)
    return tuple(
        (
            message,
            tuple(
                part
                for part in read_message_parts(
                    connection, workspace_id=workspace_id, message_id=message.message_id
                )
                if part.visibility != "internal"
            ),
        )
        for message in messages
    )


@dataclass(frozen=True, slots=True)
class ConversationListEntry:
    conversation: Conversation
    active_branch_id: str | None
    matched_message_id: str | None
    matched_branch_id: str | None


_TEXT_MATCH_FROM = (
    "FROM omnivia_chat_messages m "
    "JOIN omnivia_chat_message_parts p "
    "ON p.workspace_id = m.workspace_id AND p.message_id = m.message_id "
    "LEFT JOIN omnivia_chat_message_branches b "
    "ON b.workspace_id = m.workspace_id AND b.branch_id = m.created_on_branch_id "
    "WHERE m.workspace_id = ? AND m.conversation_id = {conversation} "
    "AND m.tombstoned_at_us IS NULL AND m.visibility <> 'internal' "
    "AND p.part_type = 'text' AND p.visibility <> 'internal' "
    "AND (b.branch_id IS NULL OR b.state <> 'tombstoned') "
    "AND CASE WHEN json_valid(p.payload_json) "
    "THEN json_extract(p.payload_json, '$.text') END LIKE ? ESCAPE '\\'"
)


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def read_conversation_page(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    actor_id: str,
    state: str,
    search_text: str | None,
    after: tuple[int, str] | None,
    limit: int,
) -> tuple[ConversationListEntry, ...]:
    """Conversations in one state by `(updated_at_us DESC, conversation_id DESC)`.

    `omnivia_idx_chat_conversations_list` serves the order. A search keeps a
    conversation whose title, or any accessible `text` part, contains `search_text`
    (case-insensitive for ASCII, a literal substring, never a pattern), and names the
    newest accessible matching message. Hidden messages and parts never match.
    ponytail: a substring scan with no FTS index; bounded by the page limit per
    conversation but linear in a conversation's text, so FTS is the upgrade if
    workspaces grow large.
    """
    sql = (
        f"SELECT {_prefixed(_CONVERSATION_COLUMNS, 'c')}, "
        "COALESCE(v.active_branch_id, c.default_branch_id) "
        "FROM omnivia_chat_conversations c "
        "LEFT JOIN omnivia_chat_conversation_view_states v "
        "ON v.workspace_id = c.workspace_id AND v.conversation_id = c.conversation_id "
        "AND v.actor_id = ? AND v.device_id = '' "
        "WHERE c.workspace_id = ? AND c.state = ?"
    )
    params: list[Any] = [actor_id, workspace_id, state]
    if after is not None:
        sql += " AND (c.updated_at_us < ? OR (c.updated_at_us = ? AND c.conversation_id < ?))"
        params += [after[0], after[0], after[1]]
    pattern = None if search_text is None else _like_pattern(search_text)
    if pattern is not None:
        sql += (
            " AND (c.title LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 "
            + _TEXT_MATCH_FROM.format(conversation="c.conversation_id")
            + "))"
        )
        params += [pattern, workspace_id, pattern]
    sql += " ORDER BY c.updated_at_us DESC, c.conversation_id DESC LIMIT ?"
    params.append(limit)
    entries: list[ConversationListEntry] = []
    for row in connection.execute(sql, params).fetchall():
        conversation = _conversation_from_row(row[:14])
        matched: tuple[str, str | None] | None = None
        if pattern is not None:
            matched = connection.execute(
                "SELECT m.message_id, m.created_on_branch_id "
                + _TEXT_MATCH_FROM.format(conversation="?")
                + " ORDER BY m.conversation_sequence DESC LIMIT 1",
                (workspace_id, conversation.conversation_id, pattern),
            ).fetchone()
        entries.append(
            ConversationListEntry(
                conversation=conversation,
                active_branch_id=row[14],
                matched_message_id=None if matched is None else matched[0],
                matched_branch_id=None if matched is None else matched[1],
            )
        )
    return tuple(entries)
