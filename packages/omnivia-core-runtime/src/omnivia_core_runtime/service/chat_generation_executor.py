"""Core-owned execution of one durable Chat generation queue item.

The executor is deliberately provider-neutral.  Its injected ``invoke`` boundary
accepts the governed F2a :class:`ProviderInvocationRequest` and yields normalized
F2a event mappings; credentials, SDK objects and endpoints remain outside Core.
"""

from __future__ import annotations

import bisect
import contextlib
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.entities import html5
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

from omnivia_core.chat_contract.v1 import (
    ProviderInvocationRequest,
    codec,
    to_canonical_json,
)
from omnivia_core.chat_contract.v1.generated import (
    DIRECTION_CONTENT_MAX_UTF8_BYTES,
    F2A_PROVIDER_EVENT_TYPES,
)
from omnivia_core_runtime.ownership.identity import Clock, ServiceInstanceIdentity
from omnivia_core_runtime.service.chat_attachment_authority import (
    ATTACHMENT_PART_TYPE,
    AttachmentRefused,
    attachment_reference_of_part,
    revalidate_attachments,
)
from omnivia_core_runtime.service.chat_compaction import derive_model_visible_context
from omnivia_core_runtime.service.chat_generation import (
    DEFAULT_LEASE_US,
    MAX_GENERATION_ATTEMPTS,
    MAX_REASONING_SUMMARY_BYTES,
    MAX_RESPONSE_TEXT_BYTES,
    BoundaryUnavailable,
    ContinuationIdentities,
    DirectionNotPending,
    GenerationConflict,
    GenerationHeartbeat,
    GenerationLifecycleError,
    GenerationNotFound,
    GenerationTerminal,
    StaleGenerationVersion,
    UnsupportedProviderEvent,
    append_provider_generation_event,
    append_provider_reasoning_summary,
    append_provider_structured_output,
    append_provider_text_delta,
    apply_direction_continuation,
    claim_fork_generation,
    claim_queued_generation,
    close_unapplied_direction,
    continuation_identities,
    generated_text_digest,
    provider_finish_id,
    stage_direction_continuation,
)
from omnivia_core_runtime.service.chat_memory_context import (
    MemoryLineage,
    memory_parts,
    memory_prompt_text,
    query_terms,
    read_lineage,
    select_memory,
    write_lineage,
)
from omnivia_core_runtime.service.chat_part_registry import (
    ACTIVITY_SERIES_PART_TYPE,
    ACTIVITY_SERIES_RESPONSE_SCHEMA_REF,
    AGENT_PLAN_PART_TYPE,
    CHART_PART_TYPE,
    CHART_RESPONSE_SCHEMA_REF,
    CODE_DIFF_PART_TYPE,
    CODE_DIFF_RESPONSE_SCHEMA_REF,
    COMPARISON_MATRIX_PART_TYPE,
    COMPARISON_MATRIX_RESPONSE_SCHEMA_REF,
    CONTEXT_REFERENCE_PART_TYPE,
    DATA_TABLE_RESPONSE_SCHEMA_REF,
    DIAGRAM_FLOW_PART_TYPE,
    DIAGRAM_FLOW_RESPONSE_SCHEMA_REF,
    FILE_TREE_PART_TYPE,
    FILE_TREE_RESPONSE_SCHEMA_REF,
    GENERATIVE_UI_PART_TYPE,
    GUARDRAIL_NOTICE_MESSAGES,
    GUARDRAIL_NOTICE_PART_TYPE,
    GUARDRAIL_NOTICE_REASON,
    IMAGE_ASSET_ALT,
    IMAGE_ASSET_PART_TYPE,
    IMAGE_GENERATION_DETAILS,
    IMAGE_GENERATION_MODEL,
    IMAGE_GENERATION_PART_TYPE,
    IMAGE_GENERATION_PROMPT_UNREPORTED,
    IMAGE_GENERATION_PROVIDER,
    IMAGE_MAX_PER_MESSAGE,
    JOB_PROGRESS_PART_TYPE,
    LINK_PREVIEW_MAX_PER_MESSAGE,
    LINK_PREVIEW_PART_TYPE,
    MATH_STEPS_PART_TYPE,
    MATH_STEPS_RESPONSE_SCHEMA_REF,
    MEMORY_REFERENCE_PART_TYPE,
    MEMORY_REQUEST_PART_TYPE,
    METRIC_NUMBER_PART_TYPE,
    NUMBER_TICKER_RESPONSE_SCHEMA_REF,
    PLAN_REQUEST_PART_TYPE,
    PRESENTATION_ONLY_PART_TYPES,
    REASONING_SUMMARY_PART_TYPE,
    RESEARCH_REPORT_MAX_HEADING_UTF8_BYTES,
    RESEARCH_REPORT_MAX_PREVIEW_UTF8_BYTES,
    RESEARCH_REPORT_MAX_SECTIONS,
    RESEARCH_REPORT_PART_TYPE,
    RESEARCH_REPORT_TITLE,
    RESEARCH_REQUEST_PART_TYPE,
    RESPONSE_FORMAT_PART_TYPE,
    RETRIEVAL_CHUNKS_PART_TYPE,
    RICH_PROSE_PART_TYPE,
    SCORE_BREAKDOWN_PART_TYPE,
    SCORE_BREAKDOWN_RESPONSE_SCHEMA_REF,
    SERVER_PANEL_PART_TYPE,
    SPEC_SHEET_PART_TYPE,
    SPEC_SHEET_RESPONSE_SCHEMA_REF,
    TIMELINE_PART_TYPE,
    TIMELINE_RESPONSE_SCHEMA_REF,
    TODO_LIST_PART_TYPE,
    TOOL_CALL_PART_TYPE,
    WEB_PREVIEW_PART_TYPE,
    WEB_SEARCH_PART_TYPE,
    PartPayloadInvalid,
    image_generation_prompt_valid,
    validate_registered_payload,
)
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    PROVIDER_REPORTED_REGISTRY_REF,
    PROVIDER_REPORTED_TOOL_VERSION,
    deny_tool_call,
    open_chat_turn,
    record_provider_tool_result,
    record_tool_proposal,
)
from omnivia_core_runtime.service.chat_turn_run_admission import (
    ChatTurnUnadmitted,
    run_for_generation_job,
)
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.connection import StorageError

__all__ = [
    "AttachmentUnavailable",
    "ChatGenerationExecutor",
    "GenerationExecutorConfig",
    "GenerationExecutorError",
    "ProviderRouteUnavailable",
    "ProviderStream",
]

ProviderStream = Callable[[ProviderInvocationRequest], Iterable[Mapping[str, Any]]]
#: Head-room between an invocation's deadline and the lease that must outlive it.
#: A lease shorter than the deadline expires while the executor is still legitimately
#: waiting, so the claim is sized from the deadline rather than left at the default.
_LEASE_MARGIN_SECONDS: Final = 30
#: Sanitized, caller-safe text per terminal outcome. Never provider content.
_SAFE_MESSAGES: Final = {
    "provider-unavailable": "no provider route was reachable for this generation",
    "malformed-response": "the provider stream could not be completed safely",
    # The closed F2a vocabulary has no attachment code; `invalid-request` is the one that
    # says the request was refused before it was sent, for a reason on the caller's side.
    "invalid-request": "an attached file is no longer available, so no request was sent",
}
_TERMINAL_PROVIDER_EVENTS: Final = frozenset({"finish", "error"})
#: `common.schema.json#/$defs/ProviderAttemptId` is a WorkspaceScopedId used for one
#: provider transport attempt.
_TRANSPORT_ATTEMPT_ID: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
#: `ProviderPartId` and `ProviderStepId` are both `WorkspaceScopedId` in the contract.
_PROVIDER_ID: Final = _TRANSPORT_ATTEMPT_ID
_PROMPT_BUNDLE: Final = {
    "id": "core.chat.default-model-visible-context",
    "version": 1,
    "kind": "message-lineage",
}
#: A continuation assembles its context differently (the output so far and the Direction
#: are model-visible too), so its manifest names a different bundle rather than passing
#: itself off as the default one.
_CONTINUATION_PROMPT_BUNDLE: Final = {
    "id": "core.chat.direction-continuation-context",
    "version": 1,
    "kind": "message-lineage-continuation",
}
#: `provider.schema.json` bounds one request to 4096 messages.
_MAX_REQUEST_MESSAGES: Final = 4096
#: `common.schema.json#/$defs/DirectionTextPart` and `generation.schema.json#/$defs/Direction`.
_DIRECTION_MAX_PARTS: Final = 16
_DIRECTION_TEXT_MAX_CHARS: Final = 4000
#: How often one boundary re-reads the pending Direction after it changed under the
#: transition (a supersession landing between the read and the commit). Each try is
#: fully re-proved; the bound only stops a writer who keeps replacing it from holding the
#: boundary open for ever.
_MAX_DIRECTION_TRIES: Final = 3
#: How a Direction still pending ends once its Generation has, by the status the
#: Generation ended in: a stopped Generation cancels it as `generation_stopped`, one that
#: ended any other way as `job_terminal`, and one paused for a retry has lost the Attempt
#: the Direction was aimed at.
_UNAPPLIED_OF_JOB_STATE: Final = {
    "cancelled": ("cancelled", "generation_stopped"),
    "succeeded": ("cancelled", "job_terminal"),
    "failed": ("cancelled", "job_terminal"),
    "retryable": ("rejected", "target_attempt_ended"),
}


class GenerationExecutorError(Exception):
    """A sanitized executor refusal; provider content is never included."""


class AttachmentUnavailable(GenerationExecutorError):
    """An accepted attachment that may no longer be sent; nothing was sent for it.

    Revoked, removed, changed or physically gone between admission and this attempt. It
    ends the Generation before any provider call, as a non-retryable `invalid-request`:
    retrying cannot bring the file back, and the actor sends again without it.
    """


class ProviderRouteUnavailable(GenerationExecutorError):
    """No provider route could be resolved, or the adapter cannot reach one.

    Distinct from every other executor failure ON PURPOSE. "I never reached a
    provider" and "a provider answered badly" are different facts about the same
    attempt, and collapsing them loses the one a reader needs: whether the failure
    is a routing or configuration problem to fix or a response to investigate. The frozen F2a
    vocabulary already separates them -- `provider-unavailable` against
    `malformed-response` -- so the distinction costs nothing to keep.

    Raised by route resolution here, and available to an injected adapter that
    discovers at call time that its connection is unreachable.
    """


@dataclass(frozen=True, slots=True)
class GenerationExecutorConfig:
    connection_id: str
    model_id: str
    policy_ref: str
    classification_ref: str
    residency_ref: str
    service_actor_id: str
    deadline_seconds: int = 120


def _stable_id(kind: str, source: str) -> str:
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return f"{kind}-{digest[:40]}"


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _now_us(clock: Clock) -> int:
    return int(clock.wall_time().timestamp() * 1_000_000)


def _next_outbox_cursor(connection: sqlite3.Connection, workspace_id: str) -> int:
    row = connection.execute(
        "SELECT COALESCE(MAX(outbox_cursor), 0) + 1 "
        "FROM omnivia_chat_transactional_outbox WHERE workspace_id = ?",
        (workspace_id,),
    ).fetchone()
    return int(row[0])


@dataclass(frozen=True, slots=True)
class _ProviderContext:
    messages: tuple[Mapping[str, Any], ...]
    manifest_message_refs: tuple[Mapping[str, Any], ...]
    #: The attachment references the request sends, pinned, in the order it sends them.
    attachments: tuple[Mapping[str, str], ...] = ()


def _data_table_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed data table.

    The table remains a typed transcript part for rendering. F2a provider messages
    have no table part, so later turns receive the exact validated columns and rows
    as bounded canonical JSON rather than silently losing the prior answer.
    """
    try:
        validate_registered_payload(RICH_PROSE_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed rich-prose table"
        ) from error
    block = payload["blocks"][0]
    return "Data table:\n" + to_canonical_json(
        {"cols": block["cols"], "rows": block["rows"]}
    )


def _metric_number_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed numeric metric."""
    try:
        validate_registered_payload(METRIC_NUMBER_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed numeric metric"
        ) from error
    return "Metric:\n" + to_canonical_json(dict(payload))


def _chart_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed chart answer."""
    try:
        validate_registered_payload(CHART_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed chart"
        ) from error
    return "Chart:\n" + to_canonical_json(dict(payload))


def _diagram_flow_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed directed graph."""
    try:
        validate_registered_payload(DIAGRAM_FLOW_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed diagram flow"
        ) from error
    return "Diagram:\n" + to_canonical_json(dict(payload))


def _activity_series_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed activity series."""
    try:
        validate_registered_payload(ACTIVITY_SERIES_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed activity series"
        ) from error
    return "Activity:\n" + to_canonical_json(dict(payload))


def _math_steps_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed math derivation."""
    try:
        validate_registered_payload(MATH_STEPS_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains malformed structured math"
        ) from error
    return "Math:\n" + to_canonical_json(dict(payload))


def _spec_sheet_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed specification sheet."""
    try:
        validate_registered_payload(SPEC_SHEET_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed specification sheet"
        ) from error
    return "Specification:\n" + to_canonical_json(dict(payload))


def _comparison_matrix_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed comparison matrix."""
    try:
        validate_registered_payload(COMPARISON_MATRIX_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed comparison matrix"
        ) from error
    return "Comparison:\n" + to_canonical_json(dict(payload))


def _timeline_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed timeline."""
    try:
        validate_registered_payload(TIMELINE_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed timeline"
        ) from error
    return "Timeline:\n" + to_canonical_json(dict(payload))


def _score_breakdown_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed score breakdown."""
    try:
        validate_registered_payload(SCORE_BREAKDOWN_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed score breakdown"
        ) from error
    return "Score breakdown:\n" + to_canonical_json(dict(payload))


def _code_diff_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed code diff."""
    try:
        validate_registered_payload(CODE_DIFF_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed code diff"
        ) from error
    return "Code diff:\n" + to_canonical_json(dict(payload))


def _file_tree_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one committed file tree."""
    try:
        validate_registered_payload(FILE_TREE_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed file tree"
        ) from error
    return "File tree:\n" + to_canonical_json(dict(payload))


def _core_report_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one Core-computed report chart."""
    try:
        validate_registered_payload(GENERATIVE_UI_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError("the conversation contains a malformed Core report") from error
    return "OmniVia Core report (computed by Core from this workspace's own chat records):\n" + to_canonical_json(
        dict(payload)
    )


def _server_panel_provider_text(payload: Mapping[str, Any]) -> str:
    """Deterministic model-visible text for one observed MCP server status."""
    try:
        validate_registered_payload(SERVER_PANEL_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the conversation contains a malformed MCP server status"
        ) from error
    return "MCP server status (observed read-only by the App Shell):\n" + to_canonical_json(
        dict(payload)
    )


def _trigger_response_format(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    trigger_message_id: str,
) -> Mapping[str, Any]:
    """Resolve the one internal response-format directive on a trigger Message."""
    directives = tuple(
        part
        for part in chat.read_message_parts(
            connection, workspace_id=workspace_id, message_id=trigger_message_id
        )
        if part.part_type == RESPONSE_FORMAT_PART_TYPE
    )
    if not directives:
        return {"kind": "text"}
    if len(directives) != 1 or directives[0].visibility != "internal":
        raise GenerationExecutorError("the generation response-format directive is invalid")
    directive = directives[0]
    try:
        validate_registered_payload(RESPONSE_FORMAT_PART_TYPE, directive.payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError(
            "the generation response-format directive is invalid"
        ) from error
    return {
        "kind": "structured",
        "schemaRef": directive.payload["schemaRef"],
    }


def _provider_context(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    conversation_id: str,
    branch_id: str,
    trigger_message_id: str,
    blobs_root: Path | None,
) -> _ProviderContext:
    """Build the request projection and the matching hash/reference manifest.

    The request still needs text because the provider boundary needs it. The
    manifest does not copy that text; it records the exact ordered Message/Part
    identities and content hashes from which the request is reconstructable.
    """
    compacted = derive_model_visible_context(
        connection,
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        branch_id=branch_id,
        trigger_message_id=trigger_message_id,
    )
    if compacted is not None:
        return _ProviderContext(
            compacted.messages,
            compacted.manifest_message_refs,
        )

    messages = chat.read_messages_by_conversation_sequence(
        connection, workspace_id=workspace_id, conversation_id=conversation_id
    )
    by_id = {message.message_id: message for message in messages}
    lineage: list[chat.Message] = []
    seen: set[str] = set()
    current_id: str | None = trigger_message_id
    while current_id is not None:
        if current_id in seen:
            raise GenerationExecutorError("the conversation message ancestry contains a cycle")
        seen.add(current_id)
        message = by_id.get(current_id)
        if message is None:
            raise GenerationExecutorError("the generation trigger ancestry is incomplete")
        lineage.append(message)
        current_id = message.parent_message_id

    provider_messages: list[Mapping[str, Any]] = []
    manifest_refs: list[Mapping[str, Any]] = []
    attachments: list[Mapping[str, str]] = []
    for message in reversed(lineage):
        if message.visibility != "standard" or message.completion_status != "complete":
            continue
        provider_parts: list[Mapping[str, Any]] = []
        part_refs: list[Mapping[str, Any]] = []
        for part in chat.read_message_parts(
            connection, workspace_id=workspace_id, message_id=message.message_id
        ):
            if (
                part.part_type in {PLAN_REQUEST_PART_TYPE, RESEARCH_REQUEST_PART_TYPE, MEMORY_REQUEST_PART_TYPE}
                and part.visibility == "internal"
            ):
                # Only on the turn that asked: fixed Core copy, never the user's words.
                # A memory request's block is added by `_compose_request` from the job's
                # lineage row; here it is only referenced, so the manifest names it.
                if message.message_id == trigger_message_id:
                    if part.part_type != MEMORY_REQUEST_PART_TYPE:
                        instruction = (
                            PLAN_REQUEST_INSTRUCTION
                            if part.part_type == PLAN_REQUEST_PART_TYPE
                            else RESEARCH_REQUEST_INSTRUCTION
                        )
                        provider_parts.append({"kind": "text", "text": instruction})
                    part_refs.append(
                        {
                            "partId": part.part_id,
                            "partIndex": part.part_index,
                            "partType": part.part_type,
                            "schemaVersion": part.schema_version,
                            "contentHash": part.content_hash,
                        }
                    )
                continue
            if part.visibility != "standard":
                continue
            if part.part_type == ATTACHMENT_PART_TYPE:
                provider_part = _attachment_file_part(
                    connection,
                    message=message,
                    payload=part.payload,
                    current=message.message_id == trigger_message_id,
                    blobs_root=blobs_root,
                )
                attachments.append(provider_part["attachmentReference"])
                provider_parts.append(provider_part)
            elif part.part_type in PRESENTATION_ONLY_PART_TYPES:
                # These exact Core-authored families belong to the transcript UI.
                # They are not provider prompt content and therefore have no entry
                # in either the F2a message or its model-visible part references.
                # That includes a web search's sources: third-party titles never
                # reach the model, and the cited links are already in the answer.
                continue
            elif part.part_type == RICH_PROSE_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _data_table_provider_text(part.payload)}
                )
            elif part.part_type == METRIC_NUMBER_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _metric_number_provider_text(part.payload)}
                )
            elif part.part_type == CHART_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _chart_provider_text(part.payload)}
                )
            elif part.part_type == DIAGRAM_FLOW_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _diagram_flow_provider_text(part.payload)}
                )
            elif part.part_type == ACTIVITY_SERIES_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _activity_series_provider_text(part.payload)}
                )
            elif part.part_type == MATH_STEPS_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _math_steps_provider_text(part.payload)}
                )
            elif part.part_type == SPEC_SHEET_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _spec_sheet_provider_text(part.payload)}
                )
            elif part.part_type == COMPARISON_MATRIX_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _comparison_matrix_provider_text(part.payload)}
                )
            elif part.part_type == TIMELINE_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _timeline_provider_text(part.payload)}
                )
            elif part.part_type == SCORE_BREAKDOWN_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _score_breakdown_provider_text(part.payload)}
                )
            elif part.part_type == CODE_DIFF_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _code_diff_provider_text(part.payload)}
                )
            elif part.part_type == FILE_TREE_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _file_tree_provider_text(part.payload)}
                )
            elif part.part_type == SERVER_PANEL_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _server_panel_provider_text(part.payload)}
                )
            elif part.part_type == GENERATIVE_UI_PART_TYPE:
                provider_parts.append(
                    {"kind": "text", "text": _core_report_provider_text(part.payload)}
                )
            elif part.part_type in _PLAN_PART_TYPES:
                try:
                    validate_registered_payload(part.part_type, part.payload)
                except PartPayloadInvalid as error:
                    raise GenerationExecutorError("the conversation contains a malformed plan") from error
                provider_parts.append(
                    {
                        "kind": "text",
                        "text": "Plan (reported by the provider):\n" + to_canonical_json(dict(part.payload)),
                    }
                )
            else:
                text = part.payload.get("text") if part.part_type == "text" else None
                if not isinstance(text, str):
                    raise GenerationExecutorError(
                        "the conversation contains a message part this executor cannot project to F2a"
                    )
                provider_parts.append({"kind": "text", "text": text})
            part_refs.append(
                {
                    "partId": part.part_id,
                    "partIndex": part.part_index,
                    "partType": part.part_type,
                    "schemaVersion": part.schema_version,
                    "contentHash": part.content_hash,
                }
            )
        if provider_parts:
            provider_messages.append({"role": message.role, "parts": provider_parts})
            manifest_refs.append(
                {
                    "messageId": message.message_id,
                    "role": message.role,
                    "conversationSequence": message.conversation_sequence,
                    "schemaVersion": message.schema_version,
                    "contentHash": message.content_hash,
                    "parts": part_refs,
                }
            )
    if not provider_messages:
        raise GenerationExecutorError("the conversation contains no provider-visible messages")
    return _ProviderContext(tuple(provider_messages), tuple(manifest_refs), tuple(attachments))


def _attachment_file_part(
    connection: sqlite3.Connection,
    *,
    message: chat.Message,
    payload: Mapping[str, Any],
    current: bool,
    blobs_root: Path | None,
) -> dict[str, Any]:
    """One accepted `attachment` part as the provider contract's `file` part, revalidated.

    The part carries the opaque `AttachmentReference` and nothing else: no path, URL or
    byte. Every attachment is re-proved against the evidence -- the trigger Message's
    (`current`) with a full re-hash as well. None needs its staged row: since R151.D7
    the message itself owns the files it pinned (0082 binds them in its commit), so a
    Retry or Regenerate resolves them from the message even where an older client
    released the stage, and only a revoked, tombstoned or corrupt file is unavailable.
    """
    reference = attachment_reference_of_part(payload)
    if reference is None:
        raise GenerationExecutorError("the conversation contains a malformed attachment part")
    if message.author_id is None:
        # No author means no staged authority to prove the file against.
        raise AttachmentUnavailable("an accepted attachment has no author to prove it against")
    refusal: Exception | None = None
    try:
        (pinned,) = revalidate_attachments(
            connection,
            workspace_id=message.workspace_id,
            conversation_id=message.conversation_id,
            actor_id=message.author_id,
            references=(reference,),
            blobs_root=blobs_root,
            require_staged=False,
            rehash=current,
        )
    except AttachmentRefused:
        refusal = AttachmentUnavailable("an accepted attachment is no longer available")
    if refusal is not None:
        raise refusal
    # `.reference` and never the PinnedAttachment itself: the provider contract's
    # `file` part carries the opaque reference, and the display facts the part payload
    # also holds are for a renderer, not for a model.
    return {"kind": "file", "attachmentReference": dict(pinned.reference)}


def _digest_json(value: Mapping[str, Any] | tuple[Mapping[str, Any], ...]) -> str:
    document = to_canonical_json({"value": _plain_json(value)})
    return "sha256:" + hashlib.sha256(document.encode("utf-8")).hexdigest()


def _plain_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(nested) for key, nested in value.items()}
    if isinstance(value, tuple):
        return [_plain_json(nested) for nested in value]
    if isinstance(value, list):
        return [_plain_json(nested) for nested in value]
    return value


@dataclass(frozen=True, slots=True)
class _Hop:
    """One Direction taken in at an iteration boundary: what a later request adds to its context.

    A durable hop is read from a continuation row and its applied Direction. The hop about
    to be written is planned from the pending Direction and the identities derived for it.
    One builder composes the request and the manifest from either, so the request a
    continuation is first invoked with and the one a replay rebuilds are the same.
    """

    continuation_id: str
    prior_attempt_id: str
    next_attempt_id: str
    direction_id: str
    direction_digest: str
    direction_texts: tuple[str, ...]
    provider_finish_id: str
    prior_output_digest: str
    prior_text: str


class _DirectionRefusedError(Exception):
    """A pending Direction that cannot be taken in here, with the closed pair saying why.

    A signal inside this module, never raised past it: the boundary that sees it closes the
    Direction with that pair and settles the Generation without it.
    """

    def __init__(self, state: str, code: str) -> None:
        super().__init__(code)
        self.state = state
        self.code = code


def _direction_texts(direction: chat.Direction) -> tuple[str, ...] | None:
    """A Direction's authored text parts if its stored content is exactly the contract's.

    `{"editableParts": [...]}` and nothing else, one to sixteen closed text parts of one to
    4000 characters, and the canonical object within its byte bound. Anything else is
    `None`: a Direction this build cannot read as the contract defines it is not text to
    put in front of a model.
    """
    content = direction.content
    parts = content.get("editableParts")
    if (
        set(content) != {"editableParts"}
        or not isinstance(parts, list)
        or not 1 <= len(parts) <= _DIRECTION_MAX_PARTS
    ):
        return None
    texts: list[str] = []
    for part in parts:
        payload = part.get("payload") if isinstance(part, Mapping) else None
        text = payload.get("text") if isinstance(payload, Mapping) else None
        if (
            not isinstance(part, Mapping)
            or not isinstance(payload, Mapping)
            or set(part) != {"payload", "type"}
            or part["type"] != "text"
            or set(payload) != {"text"}
            or not isinstance(text, str)
            or not 1 <= len(text) <= _DIRECTION_TEXT_MAX_CHARS
        ):
            return None
        texts.append(text)
    if codec.direction_content_byte_size(parts) > DIRECTION_CONTENT_MAX_UTF8_BYTES:
        return None
    return tuple(texts)


def _hop_messages(hops: tuple[_Hop, ...]) -> tuple[Mapping[str, Any], ...]:
    """What each hop adds to the model-visible context: the output so far, then the Direction.

    The output is the model's own earlier turn and the Direction is the actor speaking
    again, so they go in as an `assistant` and a `user` message. Neither is a Message in
    the conversation graph, and neither is ever written back to it.
    """
    messages: list[Mapping[str, Any]] = []
    for hop in hops:
        messages.append({"role": "assistant", "parts": [{"kind": "text", "text": hop.prior_text}]})
        messages.append(
            {"role": "user", "parts": [{"kind": "text", "text": text} for text in hop.direction_texts]}
        )
    return tuple(messages)


def _hops_manifest(hops: tuple[_Hop, ...]) -> Mapping[str, Any]:
    """The continuation lineage as identifiers and digests, never as text."""
    return {
        "iteration": len(hops),
        "hops": [
            {
                "continuationId": hop.continuation_id,
                "priorAttemptId": hop.prior_attempt_id,
                "nextAttemptId": hop.next_attempt_id,
                "directionId": hop.direction_id,
                "directionContentDigest": hop.direction_digest,
                "providerFinishId": hop.provider_finish_id,
                "priorOutputDigest": hop.prior_output_digest,
            }
            for hop in hops
        ],
    }


def _request_manifest_body(
    *,
    request: ProviderInvocationRequest,
    job: chat.GenerationJob,
    manifest_message_refs: tuple[Mapping[str, Any], ...],
    attachments: tuple[Mapping[str, str], ...] = (),
    hops: tuple[_Hop, ...] = (),
) -> Mapping[str, Any]:
    response_format_digest = _digest_json(request.response_format)
    generation_options_digest = (
        None if request.generation_options is None else _digest_json(request.generation_options)
    )
    provider_options_digest = (
        None
        if request.provider_options_by_namespace is None
        else _digest_json(request.provider_options_by_namespace)
    )
    prompt_bundle = _CONTINUATION_PROMPT_BUNDLE if hops else _PROMPT_BUNDLE
    prompt_bundle_digest = _digest_json(prompt_bundle)
    body: dict[str, Any] = {
        "schemaVersion": 1,
        "requestManifestId": _stable_id(
            "request-manifest", f"{job.generation_job_id}:{request.attempt_id}"
        ),
        "workspaceId": request.workspace_id,
        "conversationId": request.conversation_id,
        "branchId": job.branch_id,
        "generationJobId": request.job_id,
        "generationAttemptId": request.attempt_id,
        "triggerMessageId": job.trigger_message_id,
        "providerInvocationId": request.invocation_id,
        "idempotencyKey": request.idempotency_key,
        "modelVisible": {
            "messages": list(manifest_message_refs),
            "renderedPromptContent": "not_stored",
            "contentPolicy": "identifiers_and_hashes_only",
        },
        "promptBundle": {
            **prompt_bundle,
            "digest": prompt_bundle_digest,
        },
        "toolDefinitions": [],
        "route": {
            "connectionId": request.connection_id,
            "modelId": request.model_id,
            "operation": request.operation,
        },
        "requestOptions": {
            "responseFormatDigest": response_format_digest,
            "generationOptionsDigest": generation_options_digest,
            "providerOptionsByNamespaceDigest": provider_options_digest,
            "deadlineAt": request.deadline_at,
            "requestedAt": request.requested_at,
            "causationId": request.causation_id,
            "correlationId": request.correlation_id,
        },
        "policy": {
            "policyRef": request.policy_ref,
            "classificationRef": request.classification_ref,
            "residencyRef": request.residency_ref,
        },
        "authorizedReferences": {
            "context": [],
            "attachments": [dict(reference) for reference in attachments],
            "evidence": [],
        },
        "retention": {
            "class": "chat_request_manifest_v1",
            "export": "metadata_and_hashes",
        },
    }
    if hops:
        # 0069's exact binding: three keys, and `directionVersion` is the pending version
        # this manifest was built from -- always 1, whatever the Direction becomes by it.
        body["direction"] = {
            "contentDigest": hops[-1].direction_digest,
            "directionId": hops[-1].direction_id,
            "directionVersion": 1,
        }
        body["continuation"] = _hops_manifest(hops)
    return body


def _existing_manifest_timestamps(
    connection: sqlite3.Connection, *, workspace_id: str, generation_attempt_id: str
) -> tuple[str, str] | None:
    existing = chat.read_request_manifest(
        connection, workspace_id=workspace_id, generation_attempt_id=generation_attempt_id
    )
    if existing is None:
        return None
    options = existing.manifest_body.get("requestOptions")
    if not isinstance(options, Mapping):
        raise GenerationExecutorError("the stored request manifest is malformed")
    requested_at = options.get("requestedAt")
    deadline_at = options.get("deadlineAt")
    if not isinstance(requested_at, str) or not isinstance(deadline_at, str):
        raise GenerationExecutorError("the stored request manifest is missing request timestamps")
    return requested_at, deadline_at


#: Why a provider-proposed tool call without a result is denied at the terminal boundary.
NO_EXECUTION_PATH: Final = "no_governed_execution_path"
MAX_PROVIDER_TOOL_RESULT_BYTES: Final = 64 * 1024
PROVIDER_WEB_SEARCH_TOOL_NAME: Final = "codex.web_search"
#: The provider's own reported plan for the turn (Codex `turn/plan/updated`). A fact
#: carrier, never a tool part: Core turns it into the one plan view the user asked for.
PROVIDER_PLAN_TOOL_NAME: Final = "codex.plan"
#: E6: a provider refusal or usage-policy block the App Shell read from the
#: provider's structured outcome (never from prose), as `{reason}`. A fact
#: carrier like `codex.plan`: it becomes the guardrail notice, never a tool part.
PROVIDER_GUARDRAIL_TOOL_NAME: Final = "provider.guardrail"
_REPORTED_GUARDRAIL_REASONS: Final = frozenset({"provider-refusal", "provider-policy"})
#: The fixed Core-authored instruction a `research.request` adds to its own turn.
RESEARCH_REQUEST_INSTRUCTION: Final = (
    "OmniVia request: research this with web search, then answer as a report: one "
    "level-2 Markdown heading (## ) per section, and cite each source you use as an "
    "inline Markdown link inside the section that uses it."
)
#: The fixed Core-authored instruction a `plan.request` adds to its own turn.
PLAN_REQUEST_INSTRUCTION: Final = (
    "OmniVia request: plan this task with your planning tool before you work on it, "
    "and keep every step's status updated as you go."
)
_PLAN_STATUS_TO_TODO: Final = {"pending": "pending", "inProgress": "active", "completed": "done"}
_PLAN_FAMILY: Final = {
    "agent-plan": AGENT_PLAN_PART_TYPE,
    "todo-list": TODO_LIST_PART_TYPE,
    "job-progress": JOB_PROGRESS_PART_TYPE,
}
_PLAN_PART_TYPES: Final = frozenset(_PLAN_FAMILY.values())
#: E8: one provider-generated image the App Shell already decoded from the
#: provider's own bytes (never Codex's `savedPath`), validated and stored in an
#: OmniVia-owned folder. A fact carrier like `codex.plan`, never a tool part.
PROVIDER_IMAGE_TOOL_NAME: Final = "codex.image_generation"
_IMAGE_FACT_KEYS: Final = frozenset({"assetRef", "sha256", "mediaType", "byteSize", "width", "height"})


def _image_fact(result: chat.ChatToolResult | None) -> tuple[str | None, dict[str, Any] | None, str | None] | None:
    """(revised prompt, asset or None, failure or None) for one valid fact, else None."""
    if result is None or result.status != "succeeded":
        return None
    fact = result.result_payload
    # An optional prompt Core would refuse is dropped alone; the image still counts.
    prompt = fact.get("revisedPrompt")
    if not image_generation_prompt_valid(prompt):
        prompt = None
    keys = set(fact) - {"revisedPrompt"}
    if keys == {"failure"}:
        failure = fact["failure"]
        return (prompt, None, failure) if isinstance(failure, str) and failure in IMAGE_GENERATION_DETAILS else None
    if keys != _IMAGE_FACT_KEYS:
        return None
    asset = {**{key: fact[key] for key in _IMAGE_FACT_KEYS}, "alt": IMAGE_ASSET_ALT}
    return (prompt, asset, None) if _valid(IMAGE_ASSET_PART_TYPE, asset) else None


def image_parts(results: list[chat.ChatToolResult | None]) -> tuple[tuple[str, dict[str, Any]], ...]:
    """The image parts for a message, shaped so the renderer folds or galleries them.

    Built only from committed provider results (saved `{assetRef, ...}` or failed
    `{failure}` facts, each with optional `revisedPrompt`); a fact outside those
    exact shapes gives nothing; at most twelve facts are considered.

    - One valid fact: saved with a revised prompt, an `image.generation`
      (`succeeded`) then its `image.asset`; saved without one, only the
      `image.asset`; failed, one `image.generation` (`failed` + fixed detail)
      whose prompt is the revised prompt, else the fixed fallback.
    - Two or more: every saved `image.asset` first and contiguous (one gallery),
      then one failed `image.generation` per failed fact. No summary for saved
      ones, so their per-image revised prompts are deliberately not shown.
    """
    facts = [fact for result in results[:IMAGE_MAX_PER_MESSAGE] if (fact := _image_fact(result)) is not None]

    def generation(prompt: str | None, failure: str | None) -> tuple[str, dict[str, Any]]:
        payload: dict[str, Any] = {
            "prompt": prompt if prompt is not None else IMAGE_GENERATION_PROMPT_UNREPORTED,
            "provider": IMAGE_GENERATION_PROVIDER,
            "model": IMAGE_GENERATION_MODEL,
            "state": "succeeded" if failure is None else "failed",
        }
        if failure is not None:
            payload["detail"] = IMAGE_GENERATION_DETAILS[failure]
        return IMAGE_GENERATION_PART_TYPE, payload

    if len(facts) == 1:
        prompt, asset, failure = facts[0]
        out = [] if asset is not None and prompt is None else [generation(prompt, failure)]
        if asset is not None:
            out.append((IMAGE_ASSET_PART_TYPE, asset))
        return tuple(out)
    saved = [(IMAGE_ASSET_PART_TYPE, asset) for _, asset, _ in facts if asset is not None]
    failed = [generation(prompt, failure) for prompt, asset, failure in facts if asset is None]
    return tuple(saved + failed)


_DERIVED_PART_TYPES: Final = frozenset(
    {
        LINK_PREVIEW_PART_TYPE,
        WEB_PREVIEW_PART_TYPE,
        IMAGE_GENERATION_PART_TYPE,
        IMAGE_ASSET_PART_TYPE,
        RESEARCH_REPORT_PART_TYPE,
        MEMORY_REFERENCE_PART_TYPE,
        RETRIEVAL_CHUNKS_PART_TYPE,
    }
)


def plan_view_part(view: str | None, result: chat.ChatToolResult | None) -> tuple[str, dict[str, Any]] | None:
    """The one requested view of the provider's last reported plan, or none.

    Built only from the committed provider result; anything outside the registered
    shape (a duplicate stage name, an unknown status) yields no card rather than a
    guessed one.
    """
    if view not in _PLAN_FAMILY or result is None or result.status != "succeeded":
        return None
    steps = result.result_payload.get("steps")
    if not isinstance(steps, list) or not steps:
        return None
    rows: list[tuple[str, str]] = []
    for step in steps:
        if (
            not isinstance(step, Mapping)
            or set(step) != {"step", "status"}
            or not isinstance(step["step"], str)
            or step["status"] not in _PLAN_STATUS_TO_TODO
        ):
            return None
        rows.append((step["step"], str(step["status"])))
    active = next((index for index, (_, status) in enumerate(rows) if status != "completed"), len(rows))
    payload: dict[str, Any]
    if view == "todo-list":
        payload = {
            "title": "Plan checklist",
            "items": [{"text": text, "status": _PLAN_STATUS_TO_TODO[status]} for text, status in rows],
        }
    elif view == "agent-plan":
        payload = {"title": "Plan", "steps": [{"label": text} for text, _ in rows], "activeIndex": active}
    else:
        done = active == len(rows)
        payload = {
            "title": "Plan progress",
            "stages": [{"name": text, "weight": 1} for text, _ in rows],
            "stageIndex": active,
            "stageProgress": 1 if done else 0,
            **({"outcome": {"status": "success"}} if done else {}),
        }
    part_type = _PLAN_FAMILY[view]
    try:
        validate_registered_payload(part_type, payload)
    except PartPayloadInvalid:
        return None
    return part_type, payload


def _trigger_memory(
    connection: sqlite3.Connection, *, workspace_id: str, trigger_message_id: str
) -> tuple[bool, tuple[tuple[str, str], ...]]:
    """Whether the turn asked for memory, and the `(record id, version)` pairs it named."""
    parts = chat.read_message_parts(connection, workspace_id=workspace_id, message_id=trigger_message_id)
    requested = any(part.part_type == MEMORY_REQUEST_PART_TYPE and part.visibility == "internal" for part in parts)
    pinned = tuple(
        (str(reference["referenceId"]), str(reference["sourceRevision"]))
        for part in parts
        if part.part_type == CONTEXT_REFERENCE_PART_TYPE and part.visibility == "standard"
        for reference in part.payload["references"]
    )
    return requested, pinned


def _trigger_requested_research(connection: sqlite3.Connection, *, workspace_id: str, trigger_message_id: str) -> bool:
    return any(
        part.part_type == RESEARCH_REQUEST_PART_TYPE and part.visibility == "internal"
        for part in chat.read_message_parts(connection, workspace_id=workspace_id, message_id=trigger_message_id)
    )


#: The opener of a CommonMark ATX level-2 heading: up to three spaces, `##`, then a
#: space, a tab or the line's end. `_report_heading` reads the rest.
_REPORT_HEADING: Final = re.compile(r" {0,3}##(?![^ \t])")
#: A CommonMark fence opener or closer: up to three spaces, then 3+ ``` or ~~~.
_FENCE: Final = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
#: Container markers: a block quote's `>` with its optional space, a list item's bullet
#: or number. A line's leading run of marker characters has its tabs expanded first.
_QUOTE_MARKER: Final = re.compile(r" {0,3}> ?")
_LIST_MARKER: Final = re.compile(r" {0,3}(?:[-+*]|([0-9]{1,9})[.)])(?= |$)")
_LEADING_MARKERS: Final = re.compile(r"[ \t>*+\-.)0-9]*")
_THEMATIC_BREAK: Final = re.compile(r" {0,3}(?:(?:\*[ \t]*+){3,}+|(?:-[ \t]*+){3,}+|(?:_[ \t]*+){3,}+)$")
#: A setext underline that is no thematic break: a heading's, or else paragraph text.
_SETEXT_UNDERLINE: Final = re.compile(r" {0,3}(?:=+|-{1,2})[ \t]*$")
#: A GFM table delimiter row, at any indentation: its table splits each row into cells at `|`.
_TABLE_DELIMITER: Final = re.compile(
    r"^(?=[^\n]*[|:])[ \t]*+\|?[ \t]*+:?-++:?[ \t]*+(?:\|[ \t]*+:?-++:?[ \t]*+)*+\|?[ \t]*+$", re.MULTILINE
)
#: A GFM footnote definition, shown only where it is referenced.
_FOOTNOTE_DEFINITION: Final = re.compile(r" {0,3}\[\^[^\]\n]*\]:")
_HTML_BLOCK_NAMES: Final = (
    "address|article|aside|base|basefont|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|"
    "dt|fieldset|figcaption|figure|footer|form|frame|frameset|h1|h2|h3|h4|h5|h6|head|header|hr|html|iframe|legend|"
    "li|link|main|menu|menuitem|nav|noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|"
    "th|thead|title|tr|track|ul"
)
#: The starts of CommonMark HTML blocks of types 1 to 6, by kind.
_HTML_FLOW: Final = re.compile(
    r"<(?:(?P<raw>(?i:pre|script|style|textarea)(?=[ \t>]|$))|(?P<comment>!--)|(?P<instruction>\?)"
    rf"|(?P<declaration>![A-Za-z])|(?P<cdata>!\[CDATA\[)|(?P<block>/?(?i:{_HTML_BLOCK_NAMES})(?=[ \t>]|/>|$)))"
)
#: The line that ends an HTML block of types 1 to 5 holds this; types 6 and 7 end at a blank line.
_HTML_FLOW_ENDS: Final = {
    "raw": re.compile(r"</(?:pre|script|style|textarea)>", re.IGNORECASE),
    "comment": re.compile("-->"),
    "instruction": re.compile(r"\?>"),
    "declaration": re.compile(">"),
    "cdata": re.compile(r"\]\]>"),
}


def _html_tag(space: str) -> str:
    """A CommonMark open or closing tag, with `space` the whitespace allowed between its parts."""
    value = r"""(?:[^ \t\n"'=<>`]++|'[^']*+'|"[^"]*+")"""
    attribute = rf"(?:{space}++[A-Za-z_:][A-Za-z0-9_.:-]*+(?:{space}*+={space}*+{value})?+)"
    return rf"<[A-Za-z][A-Za-z0-9-]*+{attribute}*+{space}*+/?>|</[A-Za-z][A-Za-z0-9-]*+{space}*+>"


#: An HTML block of type 7: a whole tag alone on its line.
_HTML_TAG_LINE: Final = re.compile("(?:" + _html_tag(r"[ \t]") + r")[ \t]*$")
#: A link or image, whose text group 1 keeps, or else a `[` that opens none, passed over
#: whole to the `]` or line end its text stopped at: every `[` before that stop fails the
#: same way, so substituting is linear. No quantifier here can give back what a match
#: needs, so the possessive ones match exactly what greedy ones would.
_MARKDOWN_LINK: Final = re.compile(
    r"!?\[([^\]\n]*+)\](?:\((?:[^()\n]++|\([^()\n]*+\))*+\)|\[[^\]\n]*+\])|!?\[[^\]\n]*+"
)
_LINK_DEFINITION: Final = re.compile(r"^ {0,3}\[[^\]\n]+\]:.*$", re.MULTILINE)
_URL_OR_TAG: Final = re.compile(r"<[^<>\n]*>|\b(?:https?|ftp)://\S+|\bwww\.\S+")
#: C0/C1 controls and U+FEFF, which Python's strip keeps and JavaScript's trim removes.
_REPORT_CONTROL: Final = re.compile("[\\u0000-\\u001f\\u007f-\\u009f\\ufeff]")
#: The only starters whose canonical decomposition is all non-starters (Tibetan vowel
#: signs), so a run of combining marks continues through them once decomposed.
_MARK_STARTERS: Final = str.maketrans({c: unicodedata.normalize("NFD", c) for c in "\u0f73\u0f75\u0f81"})


def _nfc(text: str) -> str:
    """`unicodedata.normalize("NFC", text)`, without CPython's quadratic reordering.

    CPython puts each run of combining marks in canonical order by insertion sort, which
    is quadratic in a run whose marks are out of order. Each run is first sorted stably by
    combining class here (n log n), which swaps only adjacent marks of different classes:
    the text stays canonically equivalent, so its NFC is the same. CPython then moves a
    mark only past the few marks a precomposed starter before its run decomposes into.
    """
    if text.isascii():
        return text
    ordered: list[str] = []
    run: list[str] = []
    for character in text.translate(_MARK_STARTERS):
        if unicodedata.combining(character):
            run.append(character)
            continue
        if run:
            ordered.extend(sorted(run, key=unicodedata.combining))
            run = []
        ordered.append(character)
    ordered.extend(sorted(run, key=unicodedata.combining))
    return unicodedata.normalize("NFC", "".join(ordered))


def _report_plain(text: str, maximum: int) -> str:
    """Plain display text: link text only, no URL, HTML, markup or controls; NFC; clipped at a word."""
    text = _LINK_DEFINITION.sub(" ", text)
    text = _MARKDOWN_LINK.sub(lambda match: match[0] if match[1] is None else match[1], text)
    text = _URL_OR_TAG.sub(" ", text)
    text = re.sub(r"^\s{0,3}(?:[#>]+|[-*+]|\d+[.)])\s+", "", text, flags=re.MULTILINE)
    text = _nfc(" ".join(_REPORT_CONTROL.sub(" ", text.replace("*", "").replace("`", "")).split()))
    if len(text.encode("utf-8")) <= maximum:
        return text
    # Clipped at a word, with an ellipsis, inside the byte bound: one encode, one cut.
    room = maximum - len("…".encode())
    clipped = text.encode("utf-8")[:room].decode("utf-8", errors="ignore")
    cut = clipped.rsplit(" ", 1)[0] if " " in clipped else clipped
    return _nfc(cut.rstrip(" ,;:") + "…")


_QUOTE: Final = -1  # a block quote on the container stack; a list item is its content column
#: ponytail: past this many nested block quotes and list items nothing more is read, which
#: keeps each line's reading linear; raise it if a reviewed answer ever nests deeper.
_MAX_CONTAINERS: Final = 32
_Fence = tuple[int, str, int]  # the containers it is in, its character and length
_HtmlBlock = tuple[int, re.Pattern[str] | None]  # the containers it is in, its end (None: a blank line)


def _expanded(line: str) -> str:
    """`line` with each tab in its leading markers and indentation expanded to its tab stop."""
    leading = _LEADING_MARKERS.match(line)
    if leading is None or "\t" not in leading.group():
        return line
    out: list[str] = []
    column = 0
    for character in leading.group():
        width = 4 - column % 4 if character == "\t" else 1
        out.append(" " * width if character == "\t" else character)
        column += width
    return "".join(out) + line[leading.end() :]


def _continued(line: str, stack: list[int]) -> tuple[int, int]:
    """How many of the open containers `line` continues, and where its text then starts.

    A block quote continues on its `>`; a list item on a blank line or one indented
    to its content column (a lazy paragraph line is decided by the caller).
    """
    at = 0
    for index, container in enumerate(stack):
        if container == _QUOTE:
            if (marker := _QUOTE_MARKER.match(line, at)) is None:
                return index, at
            at = marker.end()
        elif not line[at:].strip(" "):
            at = len(line)
        elif line.startswith(" " * (container - at), at):
            at = container
        else:
            return index, at
    return len(stack), at


def _cell_ends(row: str) -> list[int]:
    """Where each cell of a GFM table row ends: its unescaped `|`s, less a leading one."""
    ends: list[int] = []
    escaped = False
    for index, character in enumerate(row):
        if character == "|" and not escaped:
            ends.append(index)
        escaped = character == "\\" and not escaped
    if ends and not row[: ends[0]].strip(" \t"):
        ends.pop(0)  # a leading `|` opens the first cell
    return ends


def _cells(row: str) -> int:
    ends = _cell_ends(row)
    return len(ends) + (1 if not ends or row[ends[-1] + 1 :].strip(" \t") else 0)


def _hidden_block(body: str, containers: int, tag: bool) -> tuple[_Fence | None, _HtmlBlock | None] | None:
    """The fence or raw HTML block `body` opens, (None, None) for one it also closes, or None.

    `tag` says whether an HTML block of type 7, which cannot interrupt a paragraph, may start.
    """
    opener = _FENCE.match(body)
    if opener is not None and not (opener.group(1)[0] == "`" and "`" in opener.group(2)):
        return (containers, opener.group(1)[0], len(opener.group(1))), None
    flow = _HTML_FLOW.match(body)
    if flow is not None and flow.lastgroup != "block":
        end = _HTML_FLOW_ENDS[str(flow.lastgroup)]
        # `<!-->`, `<?>`, `<!X>` and `<![CDATA[]]>` close on their own line.
        return None, None if end.search(body, 2 if flow.lastgroup == "comment" else 1) else (containers, end)
    if flow is not None or (tag and _HTML_TAG_LINE.match(body)):
        return None, (containers, None)
    return None


# Core's scan is a best-effort pre-filter, not micromark: it can rarely cite a link Markdown
# never draws, and where its reading is in doubt it reads nothing further rather than model
# more. Platform's host gate decides what is drawn or opened: it keeps a link or web preview
# only for the href of a link the renderer's own Markdown pipeline draws (r2-link, 5 Nov 2026).
def _prose_lines(text: str) -> list[str]:
    """The answer's lines as Markdown reads their text, with any line that is not, or may not be, prose made empty.

    Lines split on newlines only (Markdown's own line ends), and each is read as
    CommonMark with GFM reads blocks: its block quotes and list items are followed
    as containers and their markers removed. Made empty: fenced and indented code,
    raw HTML blocks, thematic breaks and setext underlines, and footnote definitions
    to the next blank line (one is shown only where it is referenced). A new list
    item or block quote ends the block before it with an empty line. Neither a
    heading nor a citation can come from an emptied line, and it still ends the
    paragraph before it. Where micromark itself would leave the reading in doubt
    (a list a GFM table row may or may not start) the rest of the answer is empty.
    A comment inside a paragraph is left to the inline scan, which reads it after
    code spans, as CommonMark does.
    """
    lines: list[str] = []
    stack: list[int] = []  # the open containers, outermost first
    fence: _Fence | None = None
    html: _HtmlBlock | None = None
    empty: int | None = None  # the stack index of a list item opened empty, which a blank line closes
    paragraph = hide = table = code = False  # `code`: indented code, open until a line of other text
    header = ""  # the last prose line, which a delimiter row makes a table's header
    columns = 0  # a table row's cells past its header's are not shown
    for line in map(_expanded, text.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
        keep, at = _continued(line, stack)
        blank = not line[at:].strip(" ")
        if blank and empty is not None and keep > empty:
            keep = empty  # an item that opened empty ends at a blank line
        empty = None
        if (block := fence or html) is not None:
            if keep >= block[0]:
                rest = line[at:]
                if fence is not None:
                    # Only spaces and tabs may follow a closing fence.
                    closer = _FENCE.match(rest)
                    if closer is not None and closer.group(1)[0] == fence[1] and len(closer.group(1)) >= fence[2] and not closer.group(2).strip(" \t"):
                        fence = None
                elif html is not None and (blank if html[1] is None else html[1].search(rest) is not None):
                    html = None
                lines.append("")
                continue
            fence = html = None  # its container closed (no fence or HTML line is lazy): read the line afresh
        if blank:
            del stack[keep:]  # a blank line closes a block quote it is not in
            lines.append("")
            paragraph = hide = table = False
            continue
        rest, new = line[at:], 0
        while True:
            if (quote := _QUOTE_MARKER.match(rest)) is not None:
                if not new:
                    del stack[keep:]
                stack.append(_QUOTE)
                rest, new = rest[quote.end() :], new + 1
                if len(stack) > _MAX_CONTAINERS:
                    return lines
                continue
            item = None if _THEMATIC_BREAK.match(rest) else _LIST_MARKER.match(rest)
            if item is None:
                break
            content = rest[item.end() :]
            if (paragraph or code) and not new and keep == len(stack) and (not content.strip(" ") or item.group(1) not in (None, "1")):
                # It cannot interrupt a paragraph, nor (in micromark) indented code. After a
                # table row micromark may start it or not, so nothing after it is read.
                if table:
                    return lines
                break
            if not new:
                del stack[keep:]
            spaces = len(content) - len(content.lstrip(" "))
            own = spaces if content.strip(" ") and spaces <= 4 else 1  # the rest of a wider gap is indented code
            stack.append(len(line) - len(content) + own)
            empty = None if content.strip(" ") else len(stack) - 1
            rest, new = content[own:] if content.strip(" ") else "", new + 1
            if len(stack) > _MAX_CONTAINERS:
                return lines
        if not rest.strip(" "):
            lines.append("")
            paragraph = hide = table = code = False
            continue
        cont = paragraph and not new  # a paragraph line, lazily when a container did not continue
        lazy = cont and keep < len(stack)
        indent = len(rest) - len(rest.lstrip(" "))
        body = rest[indent:]
        if indent >= 4 and (not cont or table):
            if not new:
                del stack[keep:]
            lines.append("")
            paragraph, code = False, True
            continue
        code = False
        if new or (keep < len(stack) and not cont):
            lines.append("")  # a new list item or block quote ends the block before it
            hide = table = False
        if indent < 4:
            opened = _hidden_block(body, keep if not new else len(stack), not cont or table)
            heading = _ATX_HEADING.match(body) is not None
            footnote = _FOOTNOTE_DEFINITION.match(body) is not None
            underline = cont and not lazy and not table and _SETEXT_UNDERLINE.match(body) is not None
            if opened is not None or heading or footnote or underline or _THEMATIC_BREAK.match(body):
                if not new:
                    del stack[keep:]
                if opened is not None:
                    fence, html = opened
                lines.append(body if heading else "")
                paragraph = hide = footnote  # a footnote's text is hidden to a blank line
                table = False
                continue
            if not table and cont and not lazy and header.strip(" \t") != "|" and _TABLE_DELIMITER.match(body) is not None and _cells(body) == _cells(header):
                # GFM starts a table only on a delimiter row that is no lazy line, below a header
                # of its own cell count in the same paragraph, and never below a lone `|`.
                table, columns = True, _cells(body)
            elif table and len(ends := _cell_ends(rest)) >= columns:
                rest = rest[: ends[columns - 1]]
        if not lazy and not new:
            del stack[keep:]
        lines.append("" if hide else rest)
        paragraph, header = True, rest
    return lines


def _report_heading(line: str) -> str | None:
    """A level-2 ATX heading's text, empty for a bare `##`, or None for any other line.

    The optional closing `#` run needs a space or tab before it, so `## C#` keeps its `#`.
    String operations rather than a lazy regex, which tried every end of the text against
    a closing run and so rescanned a heading's spaces at each character.
    """
    if (opener := _REPORT_HEADING.match(line)) is None:
        return None
    text = line[opener.end() :].strip(" \t")
    unclosed = text.rstrip("#")
    return unclosed.rstrip(" \t") if unclosed[-1:] in (" ", "\t") else text


def _report_sections(text: str) -> list[tuple[str, list[str]]]:
    """Level-2 ATX headings in the answer's prose (`_prose_lines`), each with its prose lines."""
    found: list[tuple[str, list[str]]] = []
    for line in _prose_lines(text):
        heading = _report_heading(line)
        if heading is not None:
            found.append((heading, []))
        elif found:
            found[-1][1].append(line)
    return found


def research_report_part(
    text: str, parts: list[tuple[str, dict[str, Any]]]
) -> tuple[str, dict[str, Any]] | None:
    """D2 ADR §3.2: the report of a researched answer, or None.

    Only for a turn whose user message carried `research.request` and that
    committed at least one `web.search` source. Sections are the answer's
    level-2 ATX headings outside code and comments, in order, at most twelve;
    each counts the distinct committed sources it visibly cites (the `cited`
    rule) and keeps a plain-text preview. `sourcesRead` counts the message's
    distinct committed sources. Every number is Core's exact count of committed
    facts: a count past its registry bound fails validation, so there is no
    report rather than a clamped number.
    Setext headings (`Heading` over `---`) are not sections in this version.
    """
    source_urls = list(
        dict.fromkeys(
            source["url"]
            for part_type, payload in parts
            if part_type == WEB_SEARCH_PART_TYPE
            for source in payload.get("sources", ())
        )
    )
    if not source_urls:
        return None
    sections: list[dict[str, Any]] = []
    definitions = _answer_blocks(text)[1]  # a section's reference may be defined in another
    for heading_text, body_lines in _report_sections(text):
        heading = _report_plain(heading_text, RESEARCH_REPORT_MAX_HEADING_UTF8_BYTES)
        if not heading or len(sections) == RESEARCH_REPORT_MAX_SECTIONS:
            continue
        body = "\n".join(body_lines)
        cited = answer_link_urls(body, definitions) & set(source_urls)
        preview = _report_plain(body, RESEARCH_REPORT_MAX_PREVIEW_UTF8_BYTES)
        sections.append(
            {
                "id": f"section-{len(sections) + 1}",
                "heading": heading,
                "state": "done",
                "sources": len(cited),
                **({"preview": preview} if preview else {}),
            }
        )
    if not sections:
        return None
    report = {"title": RESEARCH_REPORT_TITLE, "sections": sections, "sourcesRead": len(source_urls)}
    return (RESEARCH_REPORT_PART_TYPE, report) if _valid(RESEARCH_REPORT_PART_TYPE, report) else None


def _trigger_plan_view(connection: sqlite3.Connection, *, workspace_id: str, trigger_message_id: str) -> str | None:
    for part in chat.read_message_parts(connection, workspace_id=workspace_id, message_id=trigger_message_id):
        if part.part_type == PLAN_REQUEST_PART_TYPE and part.visibility == "internal":
            view = part.payload.get("view")
            return view if isinstance(view, str) else None
    return None


def tool_call_part_payload(call: chat.ChatToolCall) -> dict[str, Any]:
    """The `tool.call` part payload for one ledger row.

    NO ARGUMENTS, IN ANY FORM -- not the values, not the digest. The ledger
    records them; a Message part publishes to every reader of the conversation,
    and C8 settled that this bundle discloses no tool input outbound, refusing
    to project it even to the reviewer deciding on the call.
    `chat_part_registry` closes this shape so the absence is enforced rather
    than remembered.

    `state` is the row's own state, verbatim, not translated into a consumer's
    display vocabulary. `detail` is fixed Core prose: provider output and call
    arguments never become transcript content.
    """
    payload: dict[str, Any] = {"name": call.tool_name, "id": call.tool_call_id, "state": call.state}
    if call.registry_ref == PROVIDER_REPORTED_REGISTRY_REF:
        if call.state == "succeeded":
            payload["detail"] = "The connected provider reported this tool call completed."
        elif call.state == "failed":
            payload["detail"] = "The connected provider reported this tool call failed."
        else:
            payload["detail"] = (
                "Proposed by the model. Not run by OmniVia: no governed tool execution path was available."
            )
    return payload


# A citation is a link the reader sees in the rendered answer: an inline link
# `[label](url)`, a reference link `[label][ref]`, `[ref][]` or `[ref]` whose
# definition is in the answer, or an autolink `<url>`. It is read as CommonMark
# with GFM reads it: only in prose (`_prose_lines`), outside code spans of any
# backtick length and raw inline HTML, with backslash escapes counted by parity,
# never inside an image, never a link inside a link, never one a GFM bare URL
# swallows, and in a block with a table never one a cell boundary may cut. It
# is recorded when its target, as Markdown decodes it (micromark's `decodeString`:
# backslash escapes and character references; an autolink is never decoded) or
# as its rendered href (`normalizeUri`), is exactly a committed source URL; bare
# URLs in prose are never read, and nothing is inferred.
# ponytail: a scanner, not a CommonMark parser, held to micromark by differential
# tests. Where it cannot tell what micromark would make (a bare URL's exact end,
# whether a list starts after a table row, nesting past `_MAX_CONTAINERS`) it
# reads less, never more: such a link is not cited. A parser is the upgrade if a
# reviewed answer ever needs one.
_ATX_HEADING: Final = re.compile(r" {0,3}#{1,6}(?:[ \t]|$)")
_ESCAPABLE: Final = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_BACKTICKS: Final = re.compile(r"`+")
_AUTOLINK: Final = re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\x00-\x20<>]*)>")
_INLINE_TAG: Final = re.compile(_html_tag(r"[ \t\n]"))
#: Raw inline HTML other than a tag or comment: its opener, closer, and where the closer may start.
_INLINE_HTML: Final = (("<?", "?>", 2), ("<![CDATA[", "]]>", 9), ("<!", ">", 3))
#: The start of a GFM bare URL, which runs to whitespace or `<` and takes any `[` in it.
_BARE_URL: Final = re.compile(r"(?i:www\.|https?://)")
_BARE_URL_END: Final = re.compile(r"[ \t\n<]")
_LINK_LABEL: Final = re.compile(r"\[((?:[^\\\[\]]|\\.){0,999})\]", re.DOTALL)
_REFERENCE_DEFINITION: Final = re.compile(r" {0,3}\[((?:[^\\\[\]]|\\.){1,999})\]:[ \t]*\n?[ \t]*", re.DOTALL)
_ANGLE_DESTINATION: Final = re.compile(r"<((?:[^<>\n\\]|\\.)*)>")
#: Micromark's bound on a raw destination's open parentheses, past which there is no link.
_DESTINATION_PAREN_DEPTH: Final = 32
# Whitespace runs are possessive (`*+`) and a backslash run is matched only from its
# start, so no pattern here backtracks over a long run.
_INLINE_LINK_START: Final = re.compile(r"\([ \t]*+\n?[ \t]*+")
_INLINE_TITLE_START: Final = re.compile(r"(?=[ \t\n])[ \t]*+\n?[ \t]*+[\"'(]")
_INLINE_LINK_CLOSE: Final = re.compile(r"[ \t]*+\n?[ \t]*+\)")
#: A title's closing character where it is unescaped: after an even run of backslashes.
_TITLE_CLOSER: Final = re.compile(r"(?<!\\)(\\*)([\"')])")
_TITLE_CLOSES: Final = {'"': '"', "'": "'", "(": ")"}
#: A link title. Like micromark (Platform's renderer), a `(` title may hold an unescaped `(`.
_LINK_TITLE: Final = r"(?:\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'|\((?:[^)\\]|\\.)*\))"
#: The rest of a definition: a title (on its line or the next) that ends its
#: line, or else nothing more on the destination's line.
_DEFINITION_END: Final = re.compile(rf"(?:(?=[ \t\n])[ \t]*+\n?[ \t]*+{_LINK_TITLE}[ \t]*+|[ \t]*+)(?:\n|$)", re.DOTALL)
_LABEL_SPACE: Final = re.compile(r"[\t\n\r ]+")
#: micromark's `decodeString`: an escape, or a reference that ends in `;`. ASCII
#: only, so no Unicode case folding widens a name or a digit.
_ESCAPE_OR_REFERENCE: Final = re.compile(
    r"\\([!-/:-@\[-`{-~])|&(#(?:[0-9]{1,7}|x[0-9a-f]{1,6})|[0-9a-z]{1,31});", re.ASCII | re.IGNORECASE
)


def _decoded(match: re.Match[str]) -> str:
    escaped, reference = match.groups()
    if escaped is not None:
        return escaped
    if reference[0] != "#":
        # The HTML named references, each with its `;`: the table micromark's
        # `character-entities` holds, with none of the legacy unterminated forms.
        return html5.get(reference + ";", match.group())
    hexadecimal = reference[1] in "xX"
    code = int(reference[2:] if hexadecimal else reference[1:], 16 if hexadecimal else 10)
    # Controls, surrogates, noncharacters and out of range are U+FFFD, as micromark makes them.
    if (
        code < 9
        or code == 11
        or 13 < code < 32
        or 126 < code < 160
        or 55_295 < code < 57_344
        or 64_975 < code < 65_008
        or (code & 65_535) in (65_534, 65_535)
        or code > 1_114_111
    ):
        return "\ufffd"
    return chr(code)


def _link_label(text: str) -> str:
    """A label as micromark matches it: spaces collapsed, then case-folded its way."""
    return _LABEL_SPACE.sub(" ", text).strip(" ").lower().upper()


def _link_destination(text: str, start: int, max_depth: int = _DESTINATION_PAREN_DEPTH) -> tuple[str, int] | None:
    """The link destination at `start`, as Markdown decodes it, and where it ends; or None."""
    angle = _ANGLE_DESTINATION.match(text, start)
    if angle is not None:
        return _ESCAPE_OR_REFERENCE.sub(_decoded, angle.group(1)), angle.end()
    if text.startswith("<", start):
        return None
    depth, end = 0, start
    while end < len(text) and ord(text[end]) > 32 and text[end] != "\x7f":
        if text[end] == "\\" and text[end + 1 : end + 2] in _ESCAPABLE:
            end += 1
        elif text[end] == "(":
            if depth == max_depth:
                return None
            depth += 1
        elif text[end] == ")":
            if depth == 0:
                break
            depth -= 1
        end += 1
    return (_ESCAPE_OR_REFERENCE.sub(_decoded, text[start:end]), end) if depth == 0 else None


def _link_blocks(lines: list[str]) -> Iterable[str]:
    """Runs of lines no link can cross: a blank line or an ATX heading ends one."""
    block: list[str] = []
    for line in lines:
        if line.strip(" \t") and _ATX_HEADING.match(line) is None:
            block.append(line)
            continue
        yield "\n".join(block)
        yield line
        block = []
    yield "\n".join(block)


def _answer_blocks(text: str) -> tuple[list[str], dict[str, str]]:
    """The answer's prose blocks without their link reference definitions, and the definitions.

    As CommonMark reads them, definitions open a block (so one never interrupts
    prose) and the first per label wins; a GFM footnote (`[^1]:`) is none.
    """
    definitions: dict[str, str] = {}
    blocks: list[str] = []
    for block in _link_blocks(_prose_lines(text)):
        at = 0  # read forward, not by slicing the block once per definition
        while (start := _REFERENCE_DEFINITION.match(block, at)) is not None and start.group(1).strip(" \t\n") and not start.group(1).startswith("^"):
            destination = _link_destination(block, start.end(), max_depth=len(block))  # unbounded, as micromark
            end = None if destination is None or destination[1] == start.end() else _DEFINITION_END.match(block, destination[1])
            if destination is None or end is None:
                break
            definitions.setdefault(_link_label(start.group(1)), destination[0])
            at = end.end()
        blocks.append(block[at:])
    return blocks, definitions


def _link_target(
    block: str, text: int, after: int, closers: Mapping[str, list[int]], definitions: Mapping[str, str]
) -> tuple[str, int] | None:
    """The target of a link whose text runs from `text` to its `]` at `after` - 1, and where the link ends; or None.

    An inline `(destination "title")` first, then a full `[ref]`, collapsed `[]` or
    shortcut reference, as CommonMark tries them. A title ends at its first
    unescaped closer (`closers`), so no `]` rescans the rest of the block.
    """
    opening = _INLINE_LINK_START.match(block, after)
    destination = None if opening is None else _link_destination(block, opening.end())
    if destination is not None:
        end: int | None = destination[1]
        title = _INLINE_TITLE_START.match(block, destination[1])
        if title is not None:
            ends = closers[_TITLE_CLOSES[block[title.end() - 1]]]
            index = bisect.bisect_left(ends, title.end())
            end = ends[index] + 1 if index < len(ends) else None
        close = None if end is None else _INLINE_LINK_CLOSE.match(block, end)
        if close is not None:
            return destination[0], close.end()
    label = _LINK_LABEL.match(block, after)
    if label is not None and label.group(1).strip(" \t\n"):
        url = definitions.get(_link_label(label.group(1)))
        return None if url is None else (url, label.end())
    if block.startswith("[", after) and (label is None or label.group(1) != ""):
        return None  # micromark: a `[` that is neither a full nor a collapsed reference ends it
    # Collapsed or shortcut: the text is the label, so it is at most 999 characters.
    url = definitions.get(_link_label(block[text : after - 1])) if after - 1 - text <= 999 else None
    if url is None:
        return None
    return url, label.end() if label is not None and label.group(1) == "" else after


def _inline_html_end(block: str, at: int, last: Mapping[str, int]) -> int | None:
    """Where raw inline HTML other than a comment that starts at `at` ends, or None.

    `last` is each closer's last index in the block, so no opener without one rescans it.
    """
    if (tag := _INLINE_TAG.match(block, at)) is not None:
        return tag.end()
    for opener, closer, skip in _INLINE_HTML:
        if block.startswith(opener, at) and last[closer] >= at + skip:
            if opener == "<!" and not (block[at + 2].isascii() and block[at + 2].isalpha()):
                continue  # a declaration opens with a letter
            return block.index(closer, at + skip) + len(closer)
    return None


def _block_links(block: str, definitions: Mapping[str, str], table: bool = False) -> list[tuple[int, str]]:
    """Each link CommonMark makes in one block, by its start, in time linear in the block.

    In a block with a `table`, a link holding a `|` or a line end is none: a cell
    boundary may cut it.
    """
    found: list[tuple[int, str]] = []
    closers: dict[str, list[int]] = {'"': [], "'": [], ")": []}
    for closer in _TITLE_CLOSER.finditer(block):
        if len(closer.group(1)) % 2 == 0:
            closers[closer.group(2)].append(closer.start(2))
    # A code span closes at the next backtick run of its opener's exact length.
    runs: dict[int, list[int]] = {}
    for run in _BACKTICKS.finditer(block):
        runs.setdefault(len(run.group()), []).append(run.start())
    # Each `[` or `![` waiting for its `]`: where it starts, whether it is an image,
    # how many links were made before it (a later link deactivates a `[`), and
    # how many were found before it (an image's links are only alt text).
    openers: list[tuple[int, bool, int, int]] = []
    links = 0
    comment_close = block.rfind("-->")  # no `<!--` after the last `-->` is a comment
    last = {closer: block.rfind(closer) for _, closer, _ in _INLINE_HTML}
    bare_end = 0  # a GFM bare URL may run to here, and a `[` in it opens nothing
    at = 0
    while at < len(block):
        character = block[at]
        if character == "\\" and block[at + 1 : at + 2] in _ESCAPABLE:
            at += 2
        elif character == "`" and (opener := _BACKTICKS.match(block, at)) is not None:
            starts = runs.get(len(opener.group()), [])
            index = bisect.bisect_left(starts, opener.end())
            at = starts[index] + len(opener.group()) if index < len(starts) else opener.end()
        elif character == "<" and block.startswith("<!--", at) and comment_close >= at + 2:
            at = block.index("-->", at + 2) + 3  # `<!-->` and `<!--->` close at once
        elif character == "<" and (autolink := _AUTOLINK.match(block, at)) is not None:
            if not (table and "|" in autolink.group(1)):
                found.append((at, autolink.group(1)))
            at = autolink.end()
        elif character == "<" and (html_end := _inline_html_end(block, at, last)) is not None:
            if table and ("|" in block[at:html_end] or "\n" in block[at:html_end]):
                break  # a cell boundary may cut the tag, and which code span it then leaves is unknown
            at = html_end
        elif at >= bare_end and character in "wWhH" and _BARE_URL.match(block, at) is not None:
            stop = _BARE_URL_END.search(block, at)
            bare_end = len(block) if stop is None else stop.start()
            if "`" in block[at:bare_end]:
                break  # whether it takes the backtick, and so which code span it leaves, is unknown
            at += 1
        elif (character == "[" or block.startswith("![", at)) and at >= bare_end:
            image = character == "!"
            openers.append((at, image, links, len(found)))
            at += 1 + image
        elif character == "]" and openers:
            start, image, links_before, found_before = openers.pop()
            target = None
            if image or links_before == links:
                target = _link_target(block, start + 1 + image, at + 1, closers, definitions)
            if target is None:
                at += 1
                continue
            url, end = target
            if image:
                del found[found_before:]
            else:
                if not (table and ("|" in block[start:end] or "\n" in block[start:end])):
                    found.append((start, url))
                links += 1
            at = end
        else:
            at += 1
    return found


def answer_link_order(text: str, definitions: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Every URL the answer visibly links, first mention first: each as Markdown decodes
    it, then as its rendered href where that is another spelling.

    `definitions` are the whole answer's, when `text` is one section of it.
    """
    blocks, own = _answer_blocks(text)
    known = own if definitions is None else definitions
    urls = (
        url
        for block in blocks
        for _, url in sorted(_block_links(block, known, _TABLE_DELIMITER.search(block) is not None))
    )
    return tuple(dict.fromkeys(spelling for url in urls for spelling in (url, _rendered_href(url))))


def answer_link_urls(text: str, definitions: Mapping[str, str] | None = None) -> frozenset[str]:
    """Every URL the answer visibly links, as Markdown decodes it."""
    return frozenset(answer_link_order(text, definitions))


def web_search_part_payload(
    call: chat.ChatToolCall,
    result: chat.ChatToolResult | None = None,
    answer_text: str = "",
) -> dict[str, Any]:
    """Publish only the query of one exact, completed provider search.

    The provider tool result contains no result documents, URLs or snippets,
    so none are inferred from assistant prose. The query is the sole public
    display fact and remains bounded by the registered part validator.
    """
    arguments = call.proposed_arguments
    if (
        call.registry_ref != PROVIDER_REPORTED_REGISTRY_REF
        or call.tool_version != PROVIDER_REPORTED_TOOL_VERSION
        or call.tool_name != PROVIDER_WEB_SEARCH_TOOL_NAME
        or call.state != "succeeded"
        or not isinstance(arguments, Mapping)
        or set(arguments) != {"query"}
    ):
        raise GenerationExecutorError("a provider web search is malformed")
    payload: dict[str, Any] = {"query": arguments.get("query"), "state": "complete"}
    try:
        validate_registered_payload(WEB_SEARCH_PART_TYPE, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError("a provider web search is malformed") from error
    return _with_committed_sources(payload, result, answer_text)


def _with_committed_sources(
    payload: dict[str, Any], result: chat.ChatToolResult | None, answer_text: str
) -> dict[str, Any]:
    """Add the sources from this call's committed provider result, or none.

    Sources come only from the durable tool result of the same call. Anything
    that does not pass the registered shape drops ALL sources rather than some:
    the search is still shown by its query, and nothing unchecked is kept.
    """
    if result is None or result.status != "succeeded":
        return payload
    reported = result.result_payload.get("sources")
    if not isinstance(reported, list) or not reported:
        return payload
    cited = answer_link_urls(answer_text)
    sources: list[dict[str, Any]] = []
    for source in reported:
        if (
            not isinstance(source, Mapping)
            or set(source) != {"url", "title", "domain", "opened"}
            or not isinstance(source["url"], str)
        ):
            return payload
        sources.append({**source, "cited": source["url"] in cited})
    with_sources = {**payload, "sources": sources}
    try:
        validate_registered_payload(WEB_SEARCH_PART_TYPE, with_sources)
    except PartPayloadInvalid:
        return payload
    return with_sources


def _tool_call_message_part(
    call: chat.ChatToolCall,
    tool_results: Mapping[str, chat.ChatToolResult],
    answer_text: str,
) -> tuple[str, dict[str, Any]]:
    if (
        call.registry_ref == PROVIDER_REPORTED_REGISTRY_REF
        and getattr(call, "tool_version", None) == PROVIDER_REPORTED_TOOL_VERSION
        and call.tool_name == PROVIDER_WEB_SEARCH_TOOL_NAME
        and call.state == "succeeded"
    ):
        return WEB_SEARCH_PART_TYPE, web_search_part_payload(
            call, tool_results.get(call.tool_call_id), answer_text
        )
    return TOOL_CALL_PART_TYPE, tool_call_part_payload(call)


def _valid(part_type: str, payload: dict[str, Any]) -> bool:
    try:
        validate_registered_payload(part_type, payload)
    except PartPayloadInvalid:
        return False
    return True


#: A character Markdown's href (micromark's `normalizeUri`) would percent-encode.
_HREF_ENCODES: Final = re.compile(r"[^!#$%&-;=?-Z_a-z~]|%(?![0-9A-Za-z]{2})")


def _rendered_href(url: str) -> str:
    """The href Markdown renders for a destination it has decoded: micromark's `normalizeUri`."""
    return _HREF_ENCODES.sub(
        lambda match: quote("\ufffd" if "\ud800" <= match.group() <= "\udfff" else match.group(), safe=""), url
    )


def source_preview_parts(
    parts: list[tuple[str, dict[str, Any]]],
    answer_text: str = "",
) -> list[tuple[str, dict[str, Any]]]:
    """D5: previews of this message's committed `web.search` sources, never fetched.

    `link.preview`: one per cited source, in citation order (first mention in the
    answer; committed source order breaks ties), one per URL, at most eight.
    `web.preview`: the first such source that was opened in ANY of the message's
    searches. A source Platform would refuse (a non-default port, a site name over
    128 bytes) gives no preview, nor does one whose rendered link href is another
    spelling (`|`, `[`, a bare `%`), since Open would reach a URL the link did not name.
    """
    sources: dict[str, Mapping[str, Any]] = {}
    opened: set[str] = set()
    for part_type, payload in parts:
        if part_type == WEB_SEARCH_PART_TYPE:
            for source in payload.get("sources", ()):
                if source["cited"]:
                    sources.setdefault(source["url"], source)
                    if source["opened"]:
                        opened.add(source["url"])
    mentions = {url: index for index, url in enumerate(answer_link_order(answer_text))}
    ordered = sorted(sources.values(), key=lambda source: mentions.get(source["url"], len(mentions)))
    links: list[tuple[str, dict[str, Any]]] = []
    web: list[tuple[str, dict[str, Any]]] = []
    for source in ordered:
        if _HREF_ENCODES.search(source["url"]) is not None:
            continue
        link = {"title": source["title"], "siteName": source["domain"], "url": source["url"]}
        if len(links) < LINK_PREVIEW_MAX_PER_MESSAGE and _valid(LINK_PREVIEW_PART_TYPE, link):
            links.append((LINK_PREVIEW_PART_TYPE, link))
        page = {"title": source["title"], "url": source["url"]}
        if not web and source["url"] in opened and _valid(WEB_PREVIEW_PART_TYPE, page):
            web.append((WEB_PREVIEW_PART_TYPE, page))
    return links + web


def _part_document(part_type: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    return {"payload": dict(payload), "type": part_type, "visibility": "standard"}


def reasoning_summary_part_payload(
    summaries: tuple[chat.GenerationReasoningSummary, ...],
) -> dict[str, Any]:
    """Project explicit provider summaries without reading any reasoning content."""
    return {
        "title": "Reasoning summary",
        "detail": "\n\n".join(item.summary_text for item in summaries),
    }


def guardrail_notice_part_payload(reason: str = GUARDRAIL_NOTICE_REASON) -> dict[str, Any]:
    """The fixed transcript notice for one closed provider guardrail reason."""
    return {"reasonCode": reason, "safeMessage": GUARDRAIL_NOTICE_MESSAGES[reason]}


def structured_output_message_part(
    output: chat.GenerationStructuredOutput,
) -> tuple[str, dict[str, Any]]:
    if output.schema_ref == ACTIVITY_SERIES_RESPONSE_SCHEMA_REF:
        part_type = ACTIVITY_SERIES_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == MATH_STEPS_RESPONSE_SCHEMA_REF:
        part_type = MATH_STEPS_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == SPEC_SHEET_RESPONSE_SCHEMA_REF:
        part_type = SPEC_SHEET_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == COMPARISON_MATRIX_RESPONSE_SCHEMA_REF:
        part_type = COMPARISON_MATRIX_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == TIMELINE_RESPONSE_SCHEMA_REF:
        part_type = TIMELINE_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == SCORE_BREAKDOWN_RESPONSE_SCHEMA_REF:
        part_type = SCORE_BREAKDOWN_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == CODE_DIFF_RESPONSE_SCHEMA_REF:
        part_type = CODE_DIFF_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == FILE_TREE_RESPONSE_SCHEMA_REF:
        part_type = FILE_TREE_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == DATA_TABLE_RESPONSE_SCHEMA_REF:
        part_type = RICH_PROSE_PART_TYPE
        payload = {"blocks": [{**dict(output.output), "kind": "table"}]}
    elif output.schema_ref == NUMBER_TICKER_RESPONSE_SCHEMA_REF:
        part_type = METRIC_NUMBER_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == CHART_RESPONSE_SCHEMA_REF:
        part_type = CHART_PART_TYPE
        payload = dict(output.output)
    elif output.schema_ref == DIAGRAM_FLOW_RESPONSE_SCHEMA_REF:
        part_type = DIAGRAM_FLOW_PART_TYPE
        payload = dict(output.output)
    else:
        raise GenerationExecutorError("the structured output schema is unsupported")
    try:
        validate_registered_payload(part_type, payload)
    except PartPayloadInvalid as error:
        raise GenerationExecutorError("the structured output is malformed") from error
    return part_type, payload


def _message_parts(
    text: str,
    tool_calls: tuple[chat.ChatToolCall, ...] = (),
    reasoning_summaries: tuple[chat.GenerationReasoningSummary, ...] = (),
    guardrail_notice: str | None = None,
    structured_outputs: tuple[chat.GenerationStructuredOutput, ...] = (),
    tool_results: Mapping[str, chat.ChatToolResult] | None = None,
    plan_part: tuple[str, dict[str, Any]] | None = None,
    images: tuple[tuple[str, dict[str, Any]], ...] = (),
    research: bool = False,
    memory: tuple[tuple[str, dict[str, Any]], ...] = (),
) -> tuple[tuple[str, dict[str, Any]], ...]:
    """Ordered parts: provider summary, answer text, guardrail, then tools.

    No text with typed non-text content means no text part, never an empty one: a
    tool-call-only or fully filtered response commits only its typed parts rather than
    inventing empty prose. Hash, part index and the rows written all come from this one
    list.
    """
    parts: list[tuple[str, dict[str, Any]]] = []
    if reasoning_summaries:
        parts.append(
            (REASONING_SUMMARY_PART_TYPE, reasoning_summary_part_payload(reasoning_summaries))
        )
    # Memory parts never stand in for the answer: a memory turn with empty text keeps
    # its text part, so later turns still see that the assistant answered.
    if text or (not tool_calls and not structured_outputs and guardrail_notice is None and not images):
        # A text-only commit keeps its text part whatever it holds, so no pre-C9
        # message changes meaning; only typed non-text content can omit it.
        parts.append(("text", {"text": text}))
    # D6: the memory Core gave the provider for this turn, from the lineage row.
    parts.extend(memory)
    parts.extend(structured_output_message_part(output) for output in structured_outputs)
    if plan_part is not None:
        parts.append(plan_part)
    parts.extend(images)
    if guardrail_notice is not None:
        parts.append((GUARDRAIL_NOTICE_PART_TYPE, guardrail_notice_part_payload(guardrail_notice)))
    parts.extend(_tool_call_message_part(call, tool_results or {}, text) for call in tool_calls)
    if research and (report := research_report_part(text, parts)) is not None:
        parts.append(report)
    parts.extend(source_preview_parts(parts, text))
    return tuple(parts)


def _message_hash(
    text: str,
    tool_calls: tuple[chat.ChatToolCall, ...] = (),
    reasoning_summaries: tuple[chat.GenerationReasoningSummary, ...] = (),
    guardrail_notice: str | None = None,
    structured_outputs: tuple[chat.GenerationStructuredOutput, ...] = (),
    tool_results: Mapping[str, chat.ChatToolResult] | None = None,
    plan_part: tuple[str, dict[str, Any]] | None = None,
    images: tuple[tuple[str, dict[str, Any]], ...] = (),
    research: bool = False,
    memory: tuple[tuple[str, dict[str, Any]], ...] = (),
) -> tuple[str, tuple[str, ...]]:
    """The Message `content_hash` and one part hash per part, in part order.

    The message hash is computed over the WHOLE part list, which is what makes
    it the message's content hash rather than its text's. C9 adds parts after
    the text, so they have to be in it: a hash over the text alone would call
    two different messages identical, and the idempotency check in
    :meth:`_materialize_assistant` compares exactly this value against the
    durable one to decide whether a replay is the same commit.

    That check is also why the order has to be deterministic.
    `read_chat_tool_calls_for_generation_job` orders by provider position
    (attempt, step ordinal) for this reason, and the tool calls are durable
    before the commit, so a replay of the same generation hashes the same way.
    The same holds for `tool_results`: provider results are durable before the
    commit too.
    """
    parts = _message_parts(
        text,
        tool_calls,
        reasoning_summaries,
        guardrail_notice,
        structured_outputs,
        tool_results,
        plan_part,
        images,
        research,
        memory,
    )
    documents = [_part_document(part_type, payload) for part_type, payload in parts]
    part_hashes = tuple(
        "sha256:" + hashlib.sha256(to_canonical_json(payload).encode("utf-8")).hexdigest()
        for _, payload in parts
    )
    message_document = json.dumps(
        documents,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    message_hash = "sha256:" + hashlib.sha256(message_document.encode("utf-8")).hexdigest()
    return message_hash, part_hashes


@dataclass(frozen=True, slots=True)
class ChatGenerationExecutor:
    connection: sqlite3.Connection
    identity: ServiceInstanceIdentity
    fencing_generation: int
    workspace_id: str
    clock: Clock
    invoke: ProviderStream
    config: GenerationExecutorConfig
    heartbeat_factory: Callable[..., GenerationHeartbeat] = GenerationHeartbeat
    #: The workspace blob root attachments are proved present under. Without one, any
    #: attachment fails closed as unavailable rather than being sent unchecked.
    blobs_root: Path | None = None

    def execute(self, **fields: Any) -> None:
        """Run either a fresh queued submission or an already-opened retry attempt."""
        if fields.get("stopped_generation_job_id") is not None:
            return  # run inline, nothing else can be streaming while a stop commits
        if fields.get("queued_submission_id") is not None:
            self.execute_submission(
                queued_submission_id=str(fields["queued_submission_id"]),
                generation_job_id=str(fields["generation_job_id"]),
                trigger_message_id=str(fields["trigger_message_id"]),
            )
            return
        if fields.get("generation_attempt_id") is not None:
            self.execute_generation_attempt(
                generation_job_id=str(fields["generation_job_id"]),
                generation_attempt_id=str(fields["generation_attempt_id"]),
            )
            return
        if fields.get("generation_job_id") is not None and fields.get("trigger_message_id") is not None:
            self.execute_fork_generation(
                generation_job_id=str(fields["generation_job_id"]),
                trigger_message_id=str(fields["trigger_message_id"]),
            )
            return
        raise GenerationExecutorError("no executable chat generation target was supplied")

    def execute_next(self) -> str | None:
        """Execute the next executable queued item, or return ``None`` when idle.

        Queued submissions first, then fork-created jobs
        (:func:`chat.read_next_executable_fork_generation_job`), which have no queue row
        and would otherwise never be found after a restart.

        Reads only rows with a matching generation job already committed
        (:func:`chat.read_next_executable_queued_submission`): an `EnqueueMessage`
        row is `queued` from the moment it is written, well before any
        `SubmitMessage` drains it into a Message and opens the job that makes it
        executable (W5 GB-05). Such a pre-submit row is therefore invisible to this
        read rather than returned and failed -- it waits for its drain, and a later,
        already-executable row is picked up in the meantime.
        """
        submission = chat.read_next_executable_queued_submission(
            self.connection, workspace_id=self.workspace_id
        )
        if submission is None:
            fork = chat.read_next_executable_fork_generation_job(
                self.connection, workspace_id=self.workspace_id
            )
            if fork is None:
                return None
            self.execute_fork_generation(
                generation_job_id=fork.generation_job_id,
                trigger_message_id=fork.trigger_message_id,
            )
            return fork.generation_job_id
        # The join above already proved this job exists; SubmitMessage creates it
        # in the same transaction as the row itself (directly, or by drain).
        existing = self.connection.execute(
            "SELECT generation_job_id, trigger_message_id FROM omnivia_chat_generation_jobs "
            "WHERE workspace_id = ? AND conversation_id = ? AND idempotency_key = ?",
            (self.workspace_id, submission.conversation_id, submission.idempotency_key),
        ).fetchone()
        if existing is None:
            raise GenerationExecutorError("a queued submission has no generation job")
        job_id, trigger_message_id = str(existing[0]), str(existing[1])
        self.execute_submission(
            queued_submission_id=submission.queued_submission_id,
            generation_job_id=job_id,
            trigger_message_id=trigger_message_id,
        )
        return job_id

    def execute_submission(
        self,
        *,
        queued_submission_id: str,
        generation_job_id: str,
        trigger_message_id: str,
    ) -> None:
        """Claim, invoke and durably settle one submitted message's generation."""
        existing_job = chat.read_generation_job(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=generation_job_id,
        )
        if existing_job is not None and existing_job.state in {
            "succeeded",
            "failed",
            "cancelled",
        }:
            self._close_unapplied_direction(generation_job_id)
            return
        # Before the claim, and only for a job that exists: a job nothing admitted is refused
        # without writing, so its queue row stays claimable and no attempt is opened for it.
        # A job that does not exist yet keeps its own `not found` refusal from the claim --
        # the refusal for an unadmitted execution is not a substitute for it.
        if existing_job is not None:
            self._require_admitted_run(generation_job_id)
        attempt_id = _stable_id("genatt", generation_job_id)
        resumed = self._continued_attempt(existing_job, attempt_id)
        if existing_job is not None and resumed is not None:
            self._execute_attempt(
                job=existing_job,
                attempt_id=resumed,
                trigger_message_id=trigger_message_id,
                renew_lease=True,
            )
            return
        claimed = claim_queued_generation(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
            queued_submission_id=queued_submission_id,
            generation_job_id=generation_job_id,
            generation_attempt_id=attempt_id,
            trigger_message_id=trigger_message_id,
            lease_owner=self.identity.service_instance_id,
            now_us=_now_us(self.clock),
            lease_duration_us=self._lease_duration_us(),
        )
        self._execute_attempt(
            job=claimed.job,
            attempt_id=attempt_id,
            trigger_message_id=trigger_message_id,
            renew_lease=True,
        )

    def execute_fork_generation(
        self, *, generation_job_id: str, trigger_message_id: str
    ) -> None:
        """Claim, invoke and durably settle a fork-created job (no queued submission row).

        A job already running is left to its lease and never invoked again, and a
        finished one only has its unapplied Direction closed, so a repeated or late wake
        is harmless. Anything else that is not an unclaimed fork job raises before a write.
        """
        existing_job = chat.read_generation_job(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=generation_job_id,
        )
        if existing_job is not None and existing_job.state != "queued":
            if existing_job.state in {"succeeded", "failed", "cancelled"}:
                self._close_unapplied_direction(generation_job_id)
            return
        if existing_job is not None:
            self._require_admitted_run(generation_job_id)
        attempt_id = _stable_id("genatt", generation_job_id)
        claimed = claim_fork_generation(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
            generation_job_id=generation_job_id,
            generation_attempt_id=attempt_id,
            trigger_message_id=trigger_message_id,
            lease_owner=self.identity.service_instance_id,
            now_us=_now_us(self.clock),
            lease_duration_us=self._lease_duration_us(),
        )
        self._execute_attempt(
            job=claimed,
            attempt_id=attempt_id,
            trigger_message_id=trigger_message_id,
            renew_lease=True,
        )

    def execute_generation_attempt(
        self, *, generation_job_id: str, generation_attempt_id: str
    ) -> None:
        """Invoke the provider for an already-opened retry or continuation attempt.

        A continuation attempt is rebuilt from the durable rows that opened it, so
        calling this for one whose provider was never invoked (or was interrupted) sends
        the very request it would have sent the first time.
        """
        job = chat.read_generation_job(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=generation_job_id,
        )
        status = chat.read_generation_job_status_projection(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=generation_job_id,
        )
        if (
            job is None
            or status is None
            or status.state != "running"
            or status.current_attempt_id != generation_attempt_id
        ):
            self._close_unapplied_direction(generation_job_id)
            return
        self._execute_attempt(
            job=job,
            attempt_id=generation_attempt_id,
            trigger_message_id=job.trigger_message_id,
            renew_lease=job.state not in {"succeeded", "failed", "cancelled"},
        )

    def _require_admitted_run(self, generation_job_id: str) -> str:
        """The Run this generation was admitted under, or a refusal before any provider call.

        B2 D2: execution without valid admission must refuse before any provider or tool
        invocation. The Run is written by the `chat.command` that created the job, in that
        command's own transaction, so a job without one was created outside the application
        boundary -- a migration, a fixture, or a caller that bypassed the seam. Refusing is
        the point: an execution nothing admitted must not be given a Run to look admitted.
        """
        run_id = run_for_generation_job(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=generation_job_id,
        )
        if run_id is None:
            raise ChatTurnUnadmitted(
                f"generation job {generation_job_id!r} has no admitted Run; "
                "refusing to execute it"
            )
        return run_id

    def _execute_attempt(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        trigger_message_id: str,
        renew_lease: bool,
    ) -> None:
        # The invariant, in the last place every execution passes through: no admission, no
        # provider call. The entry points check first so their refusal happens before a
        # claim writes anything; this one makes the rule true for every path, including a
        # resumed attempt whose job lost its Run to a hand-edited database.
        self._require_admitted_run(job.generation_job_id)
        """Run an attempt, and then each continuation attempt a Direction opens after it.

        Each pass is one attempt's provider invocation. It returns the successor attempt
        when its iteration ended at a boundary where a Direction was taken in, and `None`
        when the Generation ended there. A loop rather than a recursion, because a
        Generation may be steered as often as it has attempts left.
        """
        next_attempt_id: str | None = attempt_id
        while next_attempt_id is not None:
            next_attempt_id = self._run_attempt(
                job=job,
                attempt_id=next_attempt_id,
                trigger_message_id=trigger_message_id,
                renew_lease=renew_lease,
            )

    def _compose_request(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        trigger_message_id: str,
        hops: tuple[_Hop, ...],
        requested_at_text: str,
        deadline_at_text: str,
    ) -> tuple[ProviderInvocationRequest, Mapping[str, Any]]:
        """The provider request for one attempt and the manifest that accounts for it.

        With no hops this is an ordinary attempt's, as it always was. With hops it
        extends the same model-visible context by each hop's output and Direction, under
        a derived idempotency key (the provider must not mistake it for the request it
        continues) and caused by the Direction rather than by the trigger Message.
        """
        request_context = _provider_context(
            self.connection,
            workspace_id=self.workspace_id,
            conversation_id=job.conversation_id,
            branch_id=job.branch_id,
            trigger_message_id=trigger_message_id,
            blobs_root=self.blobs_root,
        )
        memory_text = self._memory_prompt(job=job, trigger_message_id=trigger_message_id)
        context_messages = request_context.messages
        if memory_text is not None:
            # D6: Core's memory block on the asking turn only, on the plain and the
            # compacted path alike; later turns never see it again.
            *earlier, asking = context_messages
            if asking.get("role") != "user":
                raise GenerationExecutorError("the trigger turn is not the last user message")
            context_messages = (*earlier, {**asking, "parts": [*asking["parts"], {"kind": "text", "text": memory_text}]})
        messages = (*context_messages, *_hop_messages(hops))
        if len(messages) > _MAX_REQUEST_MESSAGES:
            raise _DirectionRefusedError("rejected", "boundary_unavailable")
        connection_id, model_id = self._effective_route(job)
        response_format = _trigger_response_format(
            self.connection,
            workspace_id=self.workspace_id,
            trigger_message_id=trigger_message_id,
        )
        if hops and response_format.get("kind") == "structured":
            raise _DirectionRefusedError("rejected", "boundary_unavailable")
        request = ProviderInvocationRequest(
            invocation_id=_stable_id("provider-inv", f"{job.generation_job_id}:{attempt_id}"),
            workspace_id=self.workspace_id,
            conversation_id=job.conversation_id,
            job_id=job.generation_job_id,
            attempt_id=attempt_id,
            connection_id=connection_id,
            model_id=model_id,
            operation="language.stream",
            messages=messages,
            response_format=response_format,
            policy_ref=self.config.policy_ref,
            classification_ref=self.config.classification_ref,
            residency_ref=self.config.residency_ref,
            idempotency_key=(
                _stable_id("continuation-idem", f"{job.idempotency_key}:{attempt_id}")
                if hops
                else job.idempotency_key
            ),
            correlation_id=_stable_id("correlation", job.generation_job_id),
            deadline_at=deadline_at_text,
            requested_at=requested_at_text,
            causation_id=hops[-1].direction_id if hops else trigger_message_id,
        )
        manifest_body = _request_manifest_body(
            request=request,
            job=job,
            manifest_message_refs=request_context.manifest_message_refs,
            attachments=request_context.attachments,
            hops=hops,
        )
        return request, manifest_body

    def _run_attempt(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        trigger_message_id: str,
        renew_lease: bool,
    ) -> str | None:
        lease_expires_at_us = _now_us(self.clock) + self._lease_duration_us()
        requested_at = self.clock.wall_time()
        try:
            self._resolve_route(job)
            manifest_timestamps = _existing_manifest_timestamps(
                self.connection,
                workspace_id=self.workspace_id,
                generation_attempt_id=attempt_id,
            )
            hops = self._read_hops(job=job, attempt_id=attempt_id)
            if manifest_timestamps is None:
                requested_at_text = _timestamp(requested_at)
                deadline_at_text = _timestamp(
                    requested_at + timedelta(seconds=self.config.deadline_seconds)
                )
            else:
                requested_at_text, deadline_at_text = manifest_timestamps
            request, manifest_body = self._compose_request(
                job=job,
                attempt_id=attempt_id,
                trigger_message_id=trigger_message_id,
                hops=hops,
                requested_at_text=requested_at_text,
                deadline_at_text=deadline_at_text,
            )
        except AttachmentUnavailable:
            # Refused before any request existed: nothing was sent, and the lifecycle is
            # still a real terminal outcome rather than a submission that vanished.
            self._fail_generation(job.generation_job_id, attempt_id, error_code="invalid-request")
            return None
        except ProviderRouteUnavailable:
            # Never reached a provider at all. The lifecycle is still real -- claimed,
            # attempted, terminal -- which is what makes this a durable outcome rather
            # than a submission that vanished.
            self._fail_generation(
                job.generation_job_id, attempt_id, error_code="provider-unavailable"
            )
            return None
        except Exception:  # noqa: BLE001 - boundary failures are terminalized, never exposed
            self._fail_generation(
                job.generation_job_id, attempt_id, error_code="malformed-response"
            )
            return None

        invocation_id = request.invocation_id
        structured_response = request.response_format.get("kind") == "structured"
        # D4: the invocation itself, before the manifest that references it. 0028's row is
        # what a usage observation hangs off, and until now only continuations wrote one --
        # a first attempt's provider call had no durable identity to attach its usage to.
        # Idempotent on the invocation id, so a resumed attempt converges.
        try:
            chat.append_provider_invocation_once(
                self.connection,
                self.identity,
                workspace_id=self.workspace_id,
                fencing_generation=self.fencing_generation,
                invocation_id=invocation_id,
                conversation_id=job.conversation_id,
                job_id=job.generation_job_id,
                generation_attempt_id=attempt_id,
                configured_connection_id=request.connection_id,
                configured_model_id=request.model_id,
                created_at_us=_now_us(self.clock),
            )
        except chat.ProviderInvocationConflict as error:
            raise GenerationExecutorError("the provider invocation identity conflicts") from error
        try:
            chat.append_request_manifest_once(
                self.connection,
                self.identity,
                workspace_id=self.workspace_id,
                fencing_generation=self.fencing_generation,
                conversation_id=job.conversation_id,
                branch_id=job.branch_id,
                generation_job_id=job.generation_job_id,
                generation_attempt_id=attempt_id,
                trigger_message_id=trigger_message_id,
                provider_invocation_id=invocation_id,
                request_manifest_id=str(manifest_body["requestManifestId"]),
                idempotency_key=request.idempotency_key,
                manifest_body=manifest_body,
                created_at_us=_now_us(self.clock),
            )
        except chat.RequestManifestConflict as error:
            raise GenerationExecutorError("the provider request manifest conflicts") from error

        # A turn exists for every attempt that runs, not only for one that records a
        # provider tool call (A4 finding 2). Opening it here, before the stream, is what
        # makes turn-level measurement cover every started generation and what lets a run
        # identity be linked to a turn at all; the tool-call path later finds this same
        # turn by its attempt. The window starts at the ATTEMPT's own start rather than
        # now, because that is when the turn began -- the row is written a few
        # milliseconds later and backdating it is a statement of fact, not an invention.
        #
        # An attempt that never reached a provider has no turn: no request was sent, no
        # assistant turn exists, and settlement does not invent one.
        attempt_row = chat.read_generation_attempt(
            self.connection, workspace_id=self.workspace_id, generation_attempt_id=attempt_id
        )
        open_chat_turn(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
            generation_job_id=job.generation_job_id,
            generation_attempt_id=attempt_id,
            turn_id=_stable_id("turn", attempt_id),
            now_us=(
                attempt_row.started_at_us
                if attempt_row is not None
                else _now_us(self.clock)
            ),
        )

        # What the earlier attempts of this Generation already wrote of its response: the
        # response bound is the Generation's, not each attempt's.
        prior_bytes = sum(len(hop.prior_text.encode("utf-8")) for hop in hops)
        continued_as: str | None = None
        text_chunks: list[str] = []
        reasoning_summaries: list[str] = []
        structured_outputs: list[chat.GenerationStructuredOutput] = []
        # C9: the step ordinal of the next tool call in THIS attempt. Per
        # attempt, not per job: `open_chat_turn` opens one turn per attempt, and
        # a step ordinal is a position within its own turn.
        tool_call_ordinal = 1
        expected_ordinal = 0
        transport_attempt_id: str | None = None
        saw_start = False
        saw_terminal = False
        heartbeat = self.heartbeat_factory(
            connection=self.connection,
            identity=self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
            generation_job_id=job.generation_job_id,
            generation_attempt_id=attempt_id,
            lease_owner=self.identity.service_instance_id,
            clock=self.clock,
            lease_duration_us=self._lease_duration_us(),
        )
        if renew_lease:
            heartbeat.start(lease_expires_at_us)
        durable_started = any(
            event.event_type == "chat.generation.started"
            and event.generation_attempt_id == attempt_id
            for event in chat.read_generation_events(
                self.connection,
                workspace_id=self.workspace_id,
                generation_job_id=job.generation_job_id,
            )
        )
        try:
            stream = self.invoke(request)
            for event in stream:
                # Before the event is durable, not after: the append itself requires an
                # unexpired lease, so a stream that paused past the renewal point would
                # otherwise fail on the very write that proves it is still alive.
                if renew_lease:
                    lease_expires_at_us = heartbeat.tick() or lease_expires_at_us
                event_type, expected_ordinal, transport_attempt_id = self._validate_event(
                    event,
                    invocation_id=invocation_id,
                    attempt_id=attempt_id,
                    transport_attempt_id=transport_attempt_id,
                    expected_ordinal=expected_ordinal,
                )
                if event_type == "stream-start":
                    if saw_start or expected_ordinal != 1:
                        raise GenerationExecutorError("the provider stream start is misplaced")
                    saw_start = True
                elif not saw_start:
                    raise GenerationExecutorError("the provider stream has no leading start event")
                if event_type in _TERMINAL_PROVIDER_EVENTS:
                    self._deny_unsettled_provider_calls(job.generation_job_id, attempt_id)
                if event_type == "text-delta":
                    if structured_response:
                        raise GenerationExecutorError(
                            "a structured provider response emitted text"
                        )
                    delta = event.get("delta")
                    if not isinstance(delta, str):
                        raise GenerationExecutorError("a provider text delta is malformed")
                    # Checked here as well as in the service so an oversized stream is a
                    # terminalized `malformed-response` rather than a lifecycle refusal
                    # that would leave this job durably running.
                    candidate = "".join([*text_chunks, delta])
                    if prior_bytes + len(candidate.encode("utf-8")) > MAX_RESPONSE_TEXT_BYTES:
                        raise GenerationExecutorError("the provider response exceeds message bounds")
                    # The chunk, its ordering event and the job's sequence commit
                    # together: a crash mid-delta leaves none of them rather than a
                    # chunk no event orders.
                    append_provider_text_delta(
                        self.connection,
                        self.identity,
                        workspace_id=self.workspace_id,
                        fencing_generation=self.fencing_generation,
                        generation_job_id=job.generation_job_id,
                        generation_attempt_id=attempt_id,
                        provider_event=event,
                        chunk_ordinal=len(text_chunks),
                        now_us=_now_us(self.clock),
                        prior_response_bytes=prior_bytes,
                    )
                    text_chunks.append(delta)
                elif event_type == "reasoning-summary":
                    summary = event.get("summary")
                    part_id = event.get("partId")
                    step_id = event.get("stepId")
                    summary_bytes: bytes | None = None
                    if isinstance(summary, str):
                        try:
                            summary_bytes = summary.encode("utf-8")
                        except UnicodeEncodeError:
                            pass
                    if (
                        not isinstance(summary, str)
                        or not summary
                        or "\x00" in summary
                        or len(summary) > 65_536
                        or summary_bytes is None
                        or len(summary_bytes) > MAX_REASONING_SUMMARY_BYTES
                        or not isinstance(part_id, str)
                        or _PROVIDER_ID.fullmatch(part_id) is None
                        or not isinstance(step_id, str)
                        or _PROVIDER_ID.fullmatch(step_id) is None
                    ):
                        raise GenerationExecutorError("a provider reasoning summary is malformed")
                    append_provider_reasoning_summary(
                        self.connection,
                        self.identity,
                        workspace_id=self.workspace_id,
                        fencing_generation=self.fencing_generation,
                        generation_job_id=job.generation_job_id,
                        generation_attempt_id=attempt_id,
                        provider_event=event,
                        summary_ordinal=len(reasoning_summaries),
                        now_us=_now_us(self.clock),
                        lease_duration_us=self._lease_duration_us(),
                    )
                    reasoning_summaries.append(summary)
                elif event_type == "structured-output" and structured_response:
                    # `structured-output` is also part of the existing open F2a
                    # event vocabulary for ordinary text/tool streams. Those
                    # events retain their pre-table behaviour and fall through
                    # to the identity-only generation-event projection below.
                    # Only an explicitly requested, allow-listed structured
                    # response enters the governed structured-output ledger.
                    if structured_outputs:
                        raise GenerationExecutorError(
                            "a structured provider response emitted more than one output"
                        )
                    try:
                        structured_outputs.append(
                            append_provider_structured_output(
                                self.connection,
                                self.identity,
                                workspace_id=self.workspace_id,
                                fencing_generation=self.fencing_generation,
                                generation_job_id=job.generation_job_id,
                                generation_attempt_id=attempt_id,
                                provider_event=event,
                                output_ordinal=0,
                                now_us=_now_us(self.clock),
                                lease_duration_us=self._lease_duration_us(),
                            )
                        )
                    except UnsupportedProviderEvent as error:
                        raise GenerationExecutorError(
                            "a provider structured output is malformed"
                        ) from error
                elif event_type == "tool-call":
                    # C9: the one non-text family with a durable home and a
                    # built consumer. Recorded BEFORE the stream goes on, so a
                    # crash mid-stream keeps what the provider already asked
                    # for -- the same guarantee `append_provider_text_delta`
                    # gives text, and the reason this is not assembled from
                    # memory at commit. A Direction continuation commits text
                    # read back from durable chunks across attempts, so an
                    # in-memory tool call would be lost while its own text
                    # survived.
                    self._record_tool_proposal(
                        job=job,
                        attempt_id=attempt_id,
                        event=event,
                        step_ordinal=tool_call_ordinal,
                    )
                    tool_call_ordinal += 1
                elif event_type == "tool-result":
                    self._record_provider_tool_result(
                        job=job,
                        attempt_id=attempt_id,
                        event=event,
                    )
                elif event_type == "finish" and event.get("finishReason") not in {
                    "error",
                    "cancelled",
                }:
                    guardrail = (
                        GUARDRAIL_NOTICE_REASON
                        if event.get("finishReason") == GUARDRAIL_NOTICE_REASON
                        else self._reported_guardrail(job.generation_job_id, attempt_id)
                    )
                    guarded = guardrail is not None
                    durable_chunks = chat.read_generation_text_chunks(
                        self.connection,
                        workspace_id=self.workspace_id,
                        generation_job_id=job.generation_job_id,
                        generation_attempt_id=attempt_id,
                    )
                    durable_outputs = chat.read_generation_structured_outputs(
                        self.connection,
                        workspace_id=self.workspace_id,
                        generation_job_id=job.generation_job_id,
                        generation_attempt_id=attempt_id,
                    )
                    # A successful stream must have produced SOMETHING this attempt:
                    # text, a durable tool call, or the provider's exact closed
                    # content-filter finish. The latter itself produces the fixed
                    # guardrail part; every other empty success remains malformed.
                    has_required_response = (
                        len(durable_outputs) == 1
                        if structured_response and not guarded
                        else bool(
                            durable_chunks
                            # An unusable guardrail fact is no response; a valid one is `guarded`.
                            or any(
                                call.tool_name != PROVIDER_GUARDRAIL_TOOL_NAME
                                for call in self._attempt_tool_calls(job.generation_job_id, attempt_id)
                            )
                            or guarded
                        )
                    )
                    if (
                        not saw_start
                        or not has_required_response
                        or (structured_response and durable_chunks)
                        or (not structured_response and durable_outputs)
                        or len(durable_outputs) > 1
                    ):
                        raise GenerationExecutorError("a successful provider stream is incomplete")
                    # The one earliest-safe boundary: a provider iteration that completed,
                    # never a delta inside one. A Direction pending here is taken in and
                    # this Generation goes on as its successor attempt; otherwise the
                    # Generation settles, as it always did.
                    # A filtered boundary is final for this attempt: continuing it
                    # with a Direction would ask a second request to evade the exact
                    # provider decision the committed notice reports.
                    if not guarded and not structured_response:
                        continued_as = self._continue_with_direction(
                            job=job,
                            attempt_id=attempt_id,
                            hops=hops,
                            finish_event=event,
                            durable_chunks=durable_chunks,
                        )
                    if continued_as is None:
                        result_message_id = self._materialize_assistant(
                            job=job,
                            attempt_id=attempt_id,
                            text="".join(hop.prior_text for hop in hops)
                            + "".join(chunk.text_content for chunk in durable_chunks),
                            guardrail_notice=guardrail,
                        )
                        append_provider_generation_event(
                            self.connection,
                            self.identity,
                            workspace_id=self.workspace_id,
                            fencing_generation=self.fencing_generation,
                            generation_job_id=job.generation_job_id,
                            generation_attempt_id=attempt_id,
                            provider_event=self._settling_finish(
                                job=job, attempt_id=attempt_id, finish_event=event
                            ),
                            result_message_id=result_message_id,
                            now_us=_now_us(self.clock),
                            lease_owner=self.identity.service_instance_id,
                        )
                elif event_type != "stream-start" or not durable_started:
                    append_provider_generation_event(
                        self.connection,
                        self.identity,
                        workspace_id=self.workspace_id,
                        fencing_generation=self.fencing_generation,
                        generation_job_id=job.generation_job_id,
                        generation_attempt_id=attempt_id,
                        provider_event=event,
                        now_us=_now_us(self.clock),
                        lease_owner=self.identity.service_instance_id,
                    )
                if event_type in _TERMINAL_PROVIDER_EVENTS:
                    saw_terminal = True
                    break
            if not saw_terminal:
                raise GenerationExecutorError("the provider stream ended without a terminal event")
        except GenerationTerminal:
            # The Generation ended under this stream (a stop, or another terminal write):
            # a Direction still aimed at it can never be applied, so it is closed before
            # the refusal goes on to the caller.
            self._close_unapplied_direction(job.generation_job_id)
            raise
        except GenerationLifecycleError:
            # Includes losing the lease to another instance. Terminalizing here would
            # write over a job this executor no longer owns.
            raise
        except AttachmentUnavailable:
            # A file withdrawn while the Generation was running, found when a Direction
            # continuation re-proved the request: no further request is sent for it.
            self._fail_generation(job.generation_job_id, attempt_id, error_code="invalid-request")
            return None
        except ProviderRouteUnavailable:
            self._fail_generation(
                job.generation_job_id, attempt_id, error_code="provider-unavailable"
            )
            return None
        except Exception:  # noqa: BLE001 - provider/iterator failures cross this boundary
            # A stream that started and then failed, or ended without a terminal event,
            # is a bad RESPONSE -- the provider was reached. `malformed-response`, never
            # `provider-unavailable`.
            self._fail_generation(
                job.generation_job_id, attempt_id, error_code="malformed-response"
            )
            return None
        finally:
            heartbeat.stop()
        if continued_as is None:
            # This Generation ended here, so a Direction that arrived after the boundary
            # was last read was never going to be applied.
            self._close_unapplied_direction(job.generation_job_id)
        return continued_as

    @staticmethod
    def _validate_event(
        event: Mapping[str, Any],
        *,
        invocation_id: str,
        attempt_id: str,
        transport_attempt_id: str | None,
        expected_ordinal: int,
    ) -> tuple[str, int, str]:
        """The event's type, the next ordinal, and the transport Attempt of this stream.

        An event's `attemptId` is the provider's transport Attempt (`ProviderAttemptId`),
        not the Chat Generation Attempt (`attempt_id`) the request named. It is an id of its
        own, never that one, and the same on every event of one stream: the first event
        fixes it (`transport_attempt_id` is `None` until then). Another stream, such as a
        same-route retry, may carry another.
        """
        if not isinstance(event, Mapping):
            raise GenerationExecutorError("a provider event is not a JSON object")
        event_type = event.get("eventType")
        if event_type not in F2A_PROVIDER_EVENT_TYPES:
            raise GenerationExecutorError("a provider event type is unsupported")
        transport = event.get("attemptId")
        if (
            not isinstance(transport, str)
            or not _TRANSPORT_ATTEMPT_ID.fullmatch(transport)
            or transport == attempt_id
            or (transport_attempt_id is not None and transport != transport_attempt_id)
        ):
            raise GenerationExecutorError("the provider event transport attempt is not this stream's")
        ordinal = event.get("ordinal")
        if (
            event.get("invocationId") != invocation_id
            or not isinstance(ordinal, int)
            or isinstance(ordinal, bool)
            or ordinal != expected_ordinal
        ):
            raise GenerationExecutorError("the provider event stream is not contiguous")
        return str(event_type), expected_ordinal + 1, transport

    def _lease_duration_us(self) -> int:
        """A lease that outlives the invocation it is protecting."""
        deadline_us = (self.config.deadline_seconds + _LEASE_MARGIN_SECONDS) * 1_000_000
        return max(DEFAULT_LEASE_US, deadline_us)

    def _effective_route(self, job: chat.GenerationJob) -> tuple[str, str]:
        """The route this job runs on: the one pinned on the job (0074), else the
        executor's startup configuration for a legacy job that pinned none. Every
        attempt and continuation of the job resolves the same pair, because it is read
        from the job and the job's route is immutable.
        """
        if job.provider_connection_id is not None and job.provider_model_id is not None:
            return job.provider_connection_id, job.provider_model_id
        return self.config.connection_id, self.config.model_id

    def _resolve_route(self, job: chat.GenerationJob) -> None:
        """Refuse before invoking when the job's effective route cannot name a provider.

        Deliberately AFTER the claim, not before it. The owner's distinction is that a
        workspace with an executor installed but no reachable route must still produce
        a real lifecycle -- claimed, attempted, terminal -- rather than silently
        swallowing the submission. Refusing before mutation is the separate case where
        no executor boundary is installed at all, and that belongs to the handler.
        """
        if not all(self._effective_route(job)):
            raise ProviderRouteUnavailable("no provider route is configured")

    def _fail_generation(
        self, generation_job_id: str, attempt_id: str, *, error_code: str
    ) -> None:
        job = chat.read_generation_job(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=generation_job_id,
        )
        status = chat.read_generation_job_status_projection(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=generation_job_id,
        )
        if job is None:
            return
        if job.state != "running" and not (
            status is not None
            and status.state == "running"
            and status.current_attempt_id == attempt_id
        ):
            return
        self._deny_unsettled_provider_calls(generation_job_id, attempt_id)
        append_provider_generation_event(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
            generation_job_id=generation_job_id,
            generation_attempt_id=attempt_id,
            provider_event={
                "eventType": "error",
                "errorCode": error_code,
                # An unreachable route is worth retrying; a response this build cannot
                # read is not, because retrying reproduces it.
                "retryable": error_code == "provider-unavailable",
                "statusClass": "client_error" if error_code == "invalid-request" else "unknown",
                "safeMessage": _SAFE_MESSAGES[error_code],
            },
            now_us=_now_us(self.clock),
            lease_owner=self.identity.service_instance_id,
        )
        self._close_unapplied_direction(generation_job_id)

    # --- C6: a Direction taken in at an iteration boundary --------------------------

    def _attempt_text(self, *, job: chat.GenerationJob, attempt_id: str) -> str:
        return "".join(
            chunk.text_content
            for chunk in chat.read_generation_text_chunks(
                self.connection,
                workspace_id=self.workspace_id,
                generation_job_id=job.generation_job_id,
                generation_attempt_id=attempt_id,
            )
        )

    def _read_hops(self, *, job: chat.GenerationJob, attempt_id: str) -> tuple[_Hop, ...]:
        """The Directions already taken in on the way to `attempt_id`, oldest first.

        Empty for an attempt no Direction opened. Read from the durable rows alone, so a
        continuation attempt rebuilt after a crash is the one that was opened. Each hop is
        held to what was recorded about it: the continuation names this attempt and the
        Direction's target, and the prior output still hashes to the digest it recorded.
        """
        directions = chat.read_directions_for_generation_job(
            self.connection, workspace_id=self.workspace_id, generation_job_id=job.generation_job_id
        )
        opened_by = {
            direction.applied_attempt_id: direction
            for direction in directions
            if direction.state == "applied" and direction.applied_attempt_id is not None
        }
        chain: list[_Hop] = []
        current = attempt_id
        while current in opened_by:
            direction = opened_by[current]
            continuation = chat.read_generation_continuation_for_direction(
                self.connection, workspace_id=self.workspace_id, direction_id=direction.direction_id
            )
            texts = _direction_texts(direction)
            if (
                continuation is None
                or texts is None
                or continuation.next_attempt_id != current
                or continuation.prior_attempt_id != direction.target_attempt_id
                or len(chain) >= MAX_GENERATION_ATTEMPTS
            ):
                raise GenerationExecutorError("the continuation of this attempt cannot be read")
            prior_text = self._attempt_text(job=job, attempt_id=continuation.prior_attempt_id)
            if generated_text_digest(prior_text) != continuation.prior_output_digest:
                raise GenerationExecutorError("the output a continuation followed has changed")
            chain.append(
                _Hop(
                    continuation_id=continuation.continuation_id,
                    prior_attempt_id=continuation.prior_attempt_id,
                    next_attempt_id=current,
                    direction_id=direction.direction_id,
                    direction_digest=direction.content_digest,
                    direction_texts=texts,
                    provider_finish_id=continuation.provider_finish_id,
                    prior_output_digest=continuation.prior_output_digest,
                    prior_text=prior_text,
                )
            )
            current = direction.target_attempt_id
        chain.reverse()
        return tuple(chain)

    def _continued_attempt(
        self, job: chat.GenerationJob | None, first_attempt_id: str
    ) -> str | None:
        """The attempt a Generation has since continued on to, if its first one was continued.

        The claim of a queue row already submitted is a replay that insists on the first
        attempt, but a Generation steered since then is running on a successor. Only a
        running job whose current attempt is reached from the first one through applied
        Directions counts; anything else is the ordinary replay.
        """
        if job is None or job.state != "running":
            return None
        status = chat.read_generation_job_status_projection(
            self.connection, workspace_id=self.workspace_id, generation_job_id=job.generation_job_id
        )
        if (
            status is None
            or status.state != "running"
            or status.current_attempt_id in (None, first_attempt_id)
        ):
            return None
        hops = self._read_hops(job=job, attempt_id=str(status.current_attempt_id))
        if hops and hops[0].prior_attempt_id == first_attempt_id:
            return status.current_attempt_id
        return None

    def _trigger_actor(self, job: chat.GenerationJob) -> str | None:
        """The human who sent the Message this Generation answers: the only actor who steers it."""
        for message in chat.read_messages_by_conversation_sequence(
            self.connection, workspace_id=self.workspace_id, conversation_id=job.conversation_id
        ):
            if message.message_id == job.trigger_message_id:
                return message.author_id if message.author_type == "human" else None
        return None

    def _close_direction(
        self, *, job: chat.GenerationJob, direction: chat.Direction, state: str, code: str
    ) -> None:
        """End a pending Direction as never applied. A Direction that moved first stays as it moved."""
        with contextlib.suppress(DirectionNotPending):
            close_unapplied_direction(
                self.connection,
                self.identity,
                workspace_id=self.workspace_id,
                fencing_generation=self.fencing_generation,
                generation_job_id=job.generation_job_id,
                direction_id=direction.direction_id,
                state=state,
                code=code,
                now_us=_now_us(self.clock),
                lease_owner=self.identity.service_instance_id,
                lease_duration_us=self._lease_duration_us(),
            )

    def _close_unapplied_direction(self, generation_job_id: str) -> None:
        """Close a Direction still pending on a Generation that is no longer running.

        The Generation can only have ended or paused for a retry, and either way the
        Direction can never be applied. It is closed with the pair that says which.
        Nothing happens while the Generation runs. A Direction that cannot be read safely
        is left exactly as it is: it is never guessed at, and it is not this path's place
        to turn a finished Generation into an error.
        """
        status = chat.read_generation_job_status_projection(
            self.connection, workspace_id=self.workspace_id, generation_job_id=generation_job_id
        )
        closing = None if status is None else _UNAPPLIED_OF_JOB_STATE.get(status.state)
        if closing is None:
            return
        with contextlib.suppress(StorageError, DirectionNotPending):
            pending = chat.read_pending_direction(
                self.connection, workspace_id=self.workspace_id, generation_job_id=generation_job_id
            )
            if pending is not None:
                close_unapplied_direction(
                    self.connection,
                    self.identity,
                    workspace_id=self.workspace_id,
                    fencing_generation=self.fencing_generation,
                    generation_job_id=generation_job_id,
                    direction_id=pending.direction_id,
                    state=closing[0],
                    code=closing[1],
                    now_us=_now_us(self.clock),
                    lease_owner=self.identity.service_instance_id,
                    lease_duration_us=self._lease_duration_us(),
                )

    def _boundary_direction(
        self, *, job: chat.GenerationJob, attempt_id: str
    ) -> chat.Direction | None:
        """The Direction to take in at this attempt's iteration boundary, re-proved, or `None`.

        A Direction already applied at this boundary is returned first, so a replay resumes
        the continuation it wrote rather than looking for a new one. Otherwise the job's one
        pending Direction, and only if everything about it still holds: this attempt is the
        one running, it is aimed at this attempt, its actor is the one the Generation
        answers, and its stored content is the contract's. One that is not applicable is
        closed with the reason it is not and not applied; the Generation settles without it.
        """
        directions = chat.read_directions_for_generation_job(
            self.connection, workspace_id=self.workspace_id, generation_job_id=job.generation_job_id
        )
        for direction in directions:
            if direction.state == "applied" and direction.target_attempt_id == attempt_id:
                return direction
        pending = next((d for d in directions if d.state == "pending"), None)
        if pending is None:
            return None
        status = chat.read_generation_job_status_projection(
            self.connection, workspace_id=self.workspace_id, generation_job_id=job.generation_job_id
        )
        if status is not None and status.state in {"succeeded", "failed", "cancelled"}:
            # Stopped (or ended) under a Direction waiting for this boundary: there is
            # nothing to settle, so no Message is written for a Generation that is over.
            raise GenerationTerminal(f"generation job {job.generation_job_id!r} already ended")
        if status is None or status.state != "running" or status.current_attempt_id != attempt_id:
            # This attempt no longer owns the Generation. Settling it is refused on its own
            # terms; whatever the Direction becomes is decided by whoever does own it.
            return None
        if (
            pending.generation_job_id != job.generation_job_id
            or pending.conversation_id != job.conversation_id
            or pending.branch_id != job.branch_id
            or pending.requested_boundary != "earliest_safe"
        ):
            raise GenerationConflict(
                f"direction {pending.direction_id!r} does not belong to this generation"
            )
        refusal: tuple[str, str] | None = None
        if pending.target_attempt_id != attempt_id:
            refusal = ("rejected", "target_attempt_ended")
        elif pending.actor_id != self._trigger_actor(job) or _direction_texts(pending) is None:
            refusal = ("rejected", "policy_refused")
        if refusal is not None:
            self._close_direction(job=job, direction=pending, state=refusal[0], code=refusal[1])
            return None
        return pending

    def _plan_continuation(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        hops: tuple[_Hop, ...],
        direction: chat.Direction,
        prior_text: str,
        prior_digest: str,
        finish_id: str,
    ) -> tuple[ContinuationIdentities, Mapping[str, Any]]:
        """The identities and request manifest of the continuation that takes `direction` in.

        Pure of writes. Raises :class:`_DirectionRefusedError` for a boundary that cannot be
        continued from: no room left in the response the Generation may produce, or a
        request the provider contract would refuse. Whether an Attempt or event position is
        left to open the successor in is the service's to decide, with the rows it reads.
        """
        written = sum(len(hop.prior_text.encode("utf-8")) for hop in hops)
        written += len(prior_text.encode("utf-8"))
        if written >= MAX_RESPONSE_TEXT_BYTES:
            raise _DirectionRefusedError("rejected", "boundary_unavailable")
        texts = _direction_texts(direction)
        if texts is None:  # re-proved by the caller; this guards against a row that changed
            raise _DirectionRefusedError("rejected", "policy_refused")
        # This attempt completed the iteration at its depth in the chain; the Direction
        # takes effect at the next one.
        identities = continuation_identities(
            generation_job_id=job.generation_job_id,
            direction_id=direction.direction_id,
            iteration=len(hops) + 1,
        )
        if direction.state == "applied" and direction.applied_iteration != len(hops) + 1:
            raise GenerationConflict(
                f"direction {direction.direction_id!r} was applied at another iteration"
            )
        hop = _Hop(
            continuation_id=identities.continuation_id,
            prior_attempt_id=attempt_id,
            next_attempt_id=identities.generation_attempt_id,
            direction_id=direction.direction_id,
            direction_digest=direction.content_digest,
            direction_texts=texts,
            provider_finish_id=finish_id,
            prior_output_digest=prior_digest,
            prior_text=prior_text,
        )
        timestamps = _existing_manifest_timestamps(
            self.connection,
            workspace_id=self.workspace_id,
            generation_attempt_id=identities.generation_attempt_id,
        )
        if timestamps is None:
            requested_at = self.clock.wall_time()
            timestamps = (
                _timestamp(requested_at),
                _timestamp(requested_at + timedelta(seconds=self.config.deadline_seconds)),
            )
        _, manifest_body = self._compose_request(
            job=job,
            attempt_id=identities.generation_attempt_id,
            trigger_message_id=job.trigger_message_id,
            hops=(*hops, hop),
            requested_at_text=timestamps[0],
            deadline_at_text=timestamps[1],
        )
        return identities, manifest_body

    def _continue_with_direction(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        hops: tuple[_Hop, ...],
        finish_event: Mapping[str, Any],
        durable_chunks: tuple[chat.GenerationTextChunk, ...],
    ) -> str | None:
        """Take the Direction pending at this completed iteration in, or return `None`.

        Two commits, in order, and the provider is invoked for the successor only after the
        second. Phase A closes the iteration and stages the successor
        (:func:`stage_direction_continuation`); phase B applies the Direction to it and moves
        the Generation onto it (:func:`apply_direction_continuation`). The successor
        attempt's id is returned for the caller to run. `None` means no Direction applies
        here and the Generation settles: none pending, or the one pending was closed
        unapplied. Both phases are idempotent on the durable rows, so a replay of this
        boundary (after a crash between them, or by a second worker) writes nothing twice and
        returns the successor already opened. A Direction that changed under either phase
        (replaced between the read and the commit) is read again, a bounded number of times,
        each fully re-proved.
        """
        for _ in range(_MAX_DIRECTION_TRIES):
            direction = self._boundary_direction(job=job, attempt_id=attempt_id)
            if direction is None:
                return None
            prior_text = "".join(chunk.text_content for chunk in durable_chunks)
            prior_digest = generated_text_digest(prior_text)
            finish_id = provider_finish_id(finish_event)
            refused: tuple[str, str] | None = None
            try:
                identities, manifest_body = self._plan_continuation(
                    job=job,
                    attempt_id=attempt_id,
                    hops=hops,
                    direction=direction,
                    prior_text=prior_text,
                    prior_digest=prior_digest,
                    finish_id=finish_id,
                )
                stage_direction_continuation(
                    self.connection,
                    self.identity,
                    workspace_id=self.workspace_id,
                    fencing_generation=self.fencing_generation,
                    generation_job_id=job.generation_job_id,
                    prior_attempt_id=attempt_id,
                    direction_id=direction.direction_id,
                    actor_id=direction.actor_id,
                    identities=identities,
                    manifest_body=manifest_body,
                    provider_event=finish_event,
                    prior_output_digest=prior_digest,
                    lease_owner=self.identity.service_instance_id,
                    now_us=_now_us(self.clock),
                    lease_duration_us=self._lease_duration_us(),
                )
                status = chat.read_generation_job_status_projection(
                    self.connection,
                    workspace_id=self.workspace_id,
                    generation_job_id=job.generation_job_id,
                )
                if status is None:
                    raise GenerationNotFound(
                        f"generation job {job.generation_job_id!r} is not in this workspace"
                    )
                applied = apply_direction_continuation(
                    self.connection,
                    self.identity,
                    workspace_id=self.workspace_id,
                    fencing_generation=self.fencing_generation,
                    generation_job_id=job.generation_job_id,
                    prior_attempt_id=attempt_id,
                    direction_id=direction.direction_id,
                    actor_id=direction.actor_id,
                    identities=identities,
                    manifest_body=manifest_body,
                    expected_status_version=status.version,
                    lease_owner=self.identity.service_instance_id,
                    now_us=_now_us(self.clock),
                    lease_duration_us=self._lease_duration_us(),
                )
            except _DirectionRefusedError as error:
                refused = (error.state, error.code)
            except BoundaryUnavailable:
                refused = ("rejected", "boundary_unavailable")
            except (DirectionNotPending, StaleGenerationVersion):
                continue
            if refused is not None:
                self._close_direction(
                    job=job, direction=direction, state=refused[0], code=refused[1]
                )
                return None
            return applied.attempt.generation_attempt_id
        raise GenerationConflict(
            f"the direction pending on generation job {job.generation_job_id!r} kept changing"
        )

    def _settling_finish(
        self, *, job: chat.GenerationJob, attempt_id: str, finish_event: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """The finish event as the Generation settles on it.

        An iteration closed on this very finish and then not continued (the Direction it
        was closed for ended before it could be applied) already holds the finish's
        provider event id, and a durable provider event id belongs to one event. The
        settling event is then the same finish without it, so the Generation ends rather
        than waiting on an id it can no longer use.
        """
        closings = [
            event
            for event in chat.read_generation_events(
                self.connection,
                workspace_id=self.workspace_id,
                generation_job_id=job.generation_job_id,
            )
            if event.generation_attempt_id == attempt_id
            and event.event_type == "chat.generation.iteration_completed"
        ]
        if not closings:
            return finish_event
        finish_id = provider_finish_id(finish_event)
        if all(event.provider_event_id != finish_id for event in closings):
            return finish_event
        return {key: value for key, value in finish_event.items() if key != "providerEventId"}

    def _memory_prompt(self, *, job: chat.GenerationJob, trigger_message_id: str) -> str | None:
        """This job's memory block, selecting and recording its lineage once.

        Only a turn that asked for memory, or named records as context, has one; a
        turn that only named records gets exactly those (D6 slice 2).
        """
        requested, pinned = _trigger_memory(
            self.connection, workspace_id=self.workspace_id, trigger_message_id=trigger_message_id
        )
        if not requested and not pinned:
            return None
        lineage = read_lineage(self.connection, workspace_id=self.workspace_id, generation_job_id=job.generation_job_id)
        if lineage is None:
            trigger = chat.read_message(
                self.connection,
                workspace_id=self.workspace_id,
                conversation_id=job.conversation_id,
                message_id=trigger_message_id,
            )
            if trigger is None:
                raise GenerationExecutorError("the trigger message is missing")
            # No human author, no grant: such a message selects nothing.
            author = trigger.author_id if trigger.author_type == "human" else None
            asked = " ".join(
                str(part.payload.get("text", ""))
                for part in chat.read_message_parts(
                    self.connection, workspace_id=self.workspace_id, message_id=trigger_message_id
                )
                if part.part_type == "text"
            )
            terms = query_terms(asked) if author else ()
            with chat.chat_writer(
                self.connection,
                self.identity,
                workspace_id=self.workspace_id,
                fencing_generation=self.fencing_generation,
            ):
                lineage = MemoryLineage(
                    query_terms=terms,
                    selected=select_memory(
                        self.connection,
                        workspace_id=self.workspace_id,
                        principal_id=author or "",
                        resolution_instant_us=job.created_at_us,
                        terms=terms,
                        pinned=pinned if author else (),
                        match=requested,
                    ),
                )
                write_lineage(
                    self.connection,
                    workspace_id=self.workspace_id,
                    conversation_id=job.conversation_id,
                    generation_job_id=job.generation_job_id,
                    trigger_message_id=trigger_message_id,
                    resolution_instant_us=job.created_at_us,
                    lineage=lineage,
                    created_at_us=_now_us(self.clock),
                )
        return memory_prompt_text(lineage)

    def _reported_guardrail(self, generation_job_id: str, attempt_id: str) -> str | None:
        """The closed reason of this attempt's last `provider.guardrail` fact, or None."""
        calls = [
            call
            for call in self._attempt_tool_calls(generation_job_id, attempt_id)
            if call.tool_name == PROVIDER_GUARDRAIL_TOOL_NAME
        ]
        result = (
            chat.read_chat_tool_result(self.connection, workspace_id=self.workspace_id, tool_call_id=calls[-1].tool_call_id)
            if calls
            else None
        )
        if result is None or result.status != "succeeded" or set(result.result_payload) != {"reason"}:
            return None
        reason = result.result_payload["reason"]
        return reason if isinstance(reason, str) and reason in _REPORTED_GUARDRAIL_REASONS else None

    def _attempt_tool_calls(
        self, generation_job_id: str, attempt_id: str
    ) -> tuple[chat.ChatToolCall, ...]:
        """The durable tool calls THIS attempt recorded, not the whole job's."""
        return tuple(
            call
            for call in chat.read_chat_tool_calls_for_generation_job(
                self.connection,
                workspace_id=self.workspace_id,
                generation_job_id=generation_job_id,
            )
            if call.generation_attempt_id == attempt_id
        )

    def _record_tool_proposal(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        event: Mapping[str, Any],
        step_ordinal: int,
    ) -> None:
        """Make one provider `tool-call` event durable pending a result or terminal.

        A canonical F2a `tool-result` may follow when the provider itself ran
        the operation. Until then this is only a proposal. The terminal boundary
        denies any call still unresolved, preserving the old no-execution truth
        for OpenAI-style function calls that expect the application to run them.

        These provider-reported calls write no review-lifecycle row, so they do
        not enter C8 Review or open a wait. A crash leaves the proposal durable;
        replaying the same stream either settles the same result or denies it at
        the terminal boundary.

        THE ARGUMENTS ARE RECORDED, NOT PUBLISHED. `proposed_arguments` is what
        the ledger is for and it is digested there; the `tool.call` message part
        carries no arguments at all (see `chat_part_registry`), so nothing
        outbound discloses them.

        Idempotent through stable ids: a redelivered provider stream recomputes
        the same turn, step and tool-call ids, `record_tool_proposal` returns the
        existing row for an identical proposal, and `deny_tool_call` returns the
        existing denial. A replay therefore converges instead of conflicting. The
        same `(attempt, stepId, toolCallId)` with other arguments is a conflict
        and fails the generation; the durable row is never rewritten.
        """
        provider_call_id = event.get("toolCallId")
        provider_step_id = event.get("stepId")
        tool_name = event.get("toolName")
        arguments = event.get("input")
        if (
            not isinstance(provider_call_id, str)
            or not _PROVIDER_ID.fullmatch(provider_call_id)
            or not isinstance(provider_step_id, str)
            or not _PROVIDER_ID.fullmatch(provider_step_id)
            or not isinstance(tool_name, str)
            or not tool_name
            or not isinstance(arguments, Mapping)
        ):
            raise GenerationExecutorError("a provider tool call is malformed")
        now_us = _now_us(self.clock)
        # One turn per generation ATTEMPT, which is what `open_chat_turn` itself
        # states and keys on; one step per CALL, because the turn-step table is
        # keyed by step and two calls sharing a provider step would collide.
        turn = open_chat_turn(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
            generation_job_id=job.generation_job_id,
            generation_attempt_id=attempt_id,
            turn_id=_stable_id("turn", attempt_id),
            now_us=now_us,
        )
        # The F2a identity is the whole tuple: a provider may reuse one
        # `toolCallId` on distinct steps, and keying on the call id alone would
        # make the second a conflicting proposal. JSON, not a delimiter join,
        # so no id can be crafted to collide with another tuple.
        tool_call_id = _stable_id(
            "toolcall", json.dumps([attempt_id, provider_step_id, provider_call_id])
        )
        record_tool_proposal(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
            turn_id=turn.turn_id,
            step_id=_stable_id("step", tool_call_id),
            step_ordinal=step_ordinal,
            tool_call_id=tool_call_id,
            tool_name=tool_name,
            tool_version=PROVIDER_REPORTED_TOOL_VERSION,
            registry_ref=PROVIDER_REPORTED_REGISTRY_REF,
            proposed_arguments=dict(arguments),
            now_us=now_us,
        )

    def _record_provider_tool_result(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        event: Mapping[str, Any],
    ) -> None:
        """Settle only the exact call identity named by a bounded F2a result."""
        provider_call_id = event.get("toolCallId")
        provider_step_id = event.get("stepId")
        output = event.get("output")
        is_error = event.get("isError", False)
        if (
            not isinstance(provider_call_id, str)
            or not _PROVIDER_ID.fullmatch(provider_call_id)
            or not isinstance(provider_step_id, str)
            or not _PROVIDER_ID.fullmatch(provider_step_id)
            or not isinstance(output, Mapping)
            or not isinstance(is_error, bool)
        ):
            raise GenerationExecutorError("a provider tool result is malformed")
        try:
            output_document = to_canonical_json(dict(output)).encode("utf-8")
        except Exception as error:
            raise GenerationExecutorError("a provider tool result is malformed") from error
        if len(output_document) > MAX_PROVIDER_TOOL_RESULT_BYTES:
            raise GenerationExecutorError("a provider tool result exceeds message bounds")
        tool_call_id = _stable_id(
            "toolcall", json.dumps([attempt_id, provider_step_id, provider_call_id])
        )
        try:
            record_provider_tool_result(
                self.connection,
                self.identity,
                workspace_id=self.workspace_id,
                fencing_generation=self.fencing_generation,
                tool_call_id=tool_call_id,
                result_payload=dict(output),
                is_error=is_error,
                now_us=_now_us(self.clock),
            )
        except Exception as error:
            raise GenerationExecutorError("a provider tool result is unmatched or unsafe") from error

    def _deny_unsettled_provider_calls(self, generation_job_id: str, attempt_id: str) -> None:
        """Close every call that reached a terminal stream without a result."""
        for call in self._attempt_tool_calls(generation_job_id, attempt_id):
            if call.state == "proposed":
                deny_tool_call(
                    self.connection,
                    self.identity,
                    workspace_id=self.workspace_id,
                    fencing_generation=self.fencing_generation,
                    tool_call_id=call.tool_call_id,
                    failure_code=NO_EXECUTION_PATH,
                    now_us=_now_us(self.clock),
                )
            elif call.state not in {"succeeded", "failed", "denied", "cancelled"}:
                raise GenerationExecutorError("a provider tool lifecycle ended without a result")

    def _materialize_assistant(
        self,
        *,
        job: chat.GenerationJob,
        attempt_id: str,
        text: str,
        guardrail_notice: str | None = None,
    ) -> str:
        message_id = _stable_id("assistant", job.generation_job_id)
        # C9: read BEFORE the hash, because the hash is over the whole part
        # list. Read by job, not attempt: `text` above is assembled across
        # every hop of this Generation, so the parts beside it must span the
        # same attempts or the Message would state only its last hop's calls.
        all_calls = chat.read_chat_tool_calls_for_generation_job(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=job.generation_job_id,
        )
        # A reported plan is a fact carrier, not a tool part; the user's requested
        # view of the LAST reported plan is the only thing it becomes.
        tool_calls = tuple(
            call
            for call in all_calls
            if call.tool_name not in {PROVIDER_PLAN_TOOL_NAME, PROVIDER_IMAGE_TOOL_NAME, PROVIDER_GUARDRAIL_TOOL_NAME}
        )
        images = image_parts(
            [
                chat.read_chat_tool_result(
                    self.connection, workspace_id=self.workspace_id, tool_call_id=call.tool_call_id
                )
                for call in all_calls
                if call.tool_name == PROVIDER_IMAGE_TOOL_NAME
            ]
        )
        research = _trigger_requested_research(
            self.connection, workspace_id=self.workspace_id, trigger_message_id=job.trigger_message_id
        )
        memory_lineage = read_lineage(
            self.connection, workspace_id=self.workspace_id, generation_job_id=job.generation_job_id
        )
        memory = memory_parts(memory_lineage) if memory_lineage is not None else ()
        plan_calls = [call for call in all_calls if call.tool_name == PROVIDER_PLAN_TOOL_NAME]
        plan_part = plan_view_part(
            _trigger_plan_view(
                self.connection, workspace_id=self.workspace_id, trigger_message_id=job.trigger_message_id
            ),
            chat.read_chat_tool_result(
                self.connection, workspace_id=self.workspace_id, tool_call_id=plan_calls[-1].tool_call_id
            )
            if plan_calls
            else None,
        )
        reasoning_summaries = chat.read_generation_reasoning_summaries(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=job.generation_job_id,
        )
        structured_outputs = chat.read_generation_structured_outputs(
            self.connection,
            workspace_id=self.workspace_id,
            generation_job_id=job.generation_job_id,
            generation_attempt_id=attempt_id,
        )
        # Only a provider web search turns its result into display data (sources).
        tool_results = {
            call.tool_call_id: result
            for call in tool_calls
            if call.tool_name == PROVIDER_WEB_SEARCH_TOOL_NAME
            and (
                result := chat.read_chat_tool_result(
                    self.connection,
                    workspace_id=self.workspace_id,
                    tool_call_id=call.tool_call_id,
                )
            )
            is not None
        }
        message_hash, part_hashes = _message_hash(
            text,
            tool_calls,
            reasoning_summaries,
            guardrail_notice,
            structured_outputs,
            tool_results,
            plan_part,
            images,
            research,
            memory,
        )
        existing = self.connection.execute(
            "SELECT content_hash FROM omnivia_chat_messages "
            "WHERE workspace_id = ? AND message_id = ?",
            (self.workspace_id, message_id),
        ).fetchone()
        if existing is not None:
            if str(existing[0]) != message_hash:
                raise GenerationExecutorError("the generation result conflicts with durable content")
            return message_id

        conversation = chat.read_conversation(
            self.connection,
            workspace_id=self.workspace_id,
            conversation_id=job.conversation_id,
        )
        branch = chat.read_branch(
            self.connection, workspace_id=self.workspace_id, branch_id=job.branch_id
        )
        if conversation is None or branch is None:
            raise GenerationExecutorError("the generation conversation is unavailable")
        if branch.current_head_message_id != job.trigger_message_id:
            raise GenerationExecutorError("the generation branch head changed before settlement")
        now_us = _now_us(self.clock)
        sequence = conversation.latest_conversation_sequence + 1
        head_version = branch.head_version + 1
        command_id = _stable_id("gencommand", job.generation_job_id)
        with chat.chat_writer(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
        ) as writer:
            writer.update_conversation(
                conversation_id=job.conversation_id,
                expected_graph_revision=conversation.graph_revision,
                graph_revision=conversation.graph_revision,
                latest_conversation_sequence=sequence,
                state=conversation.state,
                title=conversation.title,
                title_source=conversation.title_source,
                default_branch_id=conversation.default_branch_id,
                updated_at_us=now_us,
                archived_at_us=conversation.archived_at_us,
                tombstoned_at_us=conversation.tombstoned_at_us,
            )
            writer.append_message(
                message_id=message_id,
                conversation_id=job.conversation_id,
                parent_message_id=job.trigger_message_id,
                role="assistant",
                author_type="provider",
                author_id=self.config.service_actor_id,
                conversation_sequence=sequence,
                schema_version=1,
                content_hash=message_hash,
                completion_status="complete",
                visibility="standard",
                created_on_branch_id=job.branch_id,
                generation_job_id=job.generation_job_id,
                created_at_us=now_us,
                committed_at_us=now_us,
            )
            # One loop over the ordered part list the hash was computed from.
            # An explicit reasoning summary (if any) precedes answer text, the
            # Core-authored guardrail notice, and tool parts in ledger order. Every
            # typed payload is validated against the registry before it is written,
            # so a shape a family does not state -- the tool's arguments above all --
            # cannot reach a committed Message even by mistake.
            tool_calls_by_index = iter(tool_calls)
            for index, (part_type, payload) in enumerate(
                _message_parts(
                    text,
                    tool_calls,
                    reasoning_summaries,
                    guardrail_notice,
                    structured_outputs,
                    tool_results,
                    plan_part,
                    images,
                    research,
                    memory,
                )
            ):
                if part_type in {TOOL_CALL_PART_TYPE, WEB_SEARCH_PART_TYPE}:
                    validate_registered_payload(part_type, payload)
                    part_id = _stable_id("assistant-tool-part", next(tool_calls_by_index).tool_call_id)
                elif part_type == REASONING_SUMMARY_PART_TYPE:
                    validate_registered_payload(part_type, payload)
                    part_id = _stable_id("assistant-reasoning-part", job.generation_job_id)
                elif part_type == GUARDRAIL_NOTICE_PART_TYPE:
                    validate_registered_payload(part_type, payload)
                    part_id = _stable_id("assistant-guardrail-part", job.generation_job_id)
                elif part_type == RICH_PROSE_PART_TYPE:
                    validate_registered_payload(part_type, payload)
                    part_id = _stable_id("assistant-table-part", job.generation_job_id)
                elif part_type == METRIC_NUMBER_PART_TYPE:
                    validate_registered_payload(part_type, payload)
                    part_id = _stable_id("assistant-metric-part", job.generation_job_id)
                elif part_type in _PLAN_PART_TYPES:
                    validate_registered_payload(part_type, payload)
                    part_id = _stable_id("assistant-plan-part", job.generation_job_id)
                elif part_type in _DERIVED_PART_TYPES:
                    # Several per message, so keyed by position in the hashed list.
                    validate_registered_payload(part_type, payload)
                    part_id = _stable_id("assistant-derived-part", json.dumps([job.generation_job_id, index]))
                else:
                    part_id = _stable_id("assistant-part", job.generation_job_id)
                writer.append_message_part(
                    part_id=part_id,
                    message_id=message_id,
                    conversation_id=job.conversation_id,
                    part_index=index,
                    part_type=part_type,
                    schema_version=1,
                    visibility="standard",
                    payload=payload,
                    provenance="ai",
                    content_hash=part_hashes[index],
                    created_at_us=now_us,
                )
            # C10 RegenerateResponse: the `regeneration` relation, written
            # here because this is the first moment both of its ends exist.
            # The command that opened this job could not write it -- the
            # derived message did not exist yet -- so it recorded the
            # provenance on the branch and this reads it back.
            #
            # KEYED TO THIS JOB, NOT THE BRANCH'S LIFETIME. `origin_kind` and
            # `fork_source_message_id` are immutable and stay true forever, so
            # testing them alone made EVERY generation the branch ever ran
            # write another `(original -> message, regeneration)` row. Continue
            # the conversation normally on a regenerated branch -- the expected
            # thing to do with it -- and turn two, three and four each append a
            # false edge claiming to be a regeneration of the original. The
            # derivations primary key does not catch it because the derived id
            # differs every time, and the table forbids UPDATE and DELETE, so
            # the corruption is silent and permanent.
            #
            # The regeneration's own job is the one whose trigger is the branch
            # head the fork started from: `_regenerate_response` opens it with
            # `trigger_message_id` and `initial_head_message_id` both set to the
            # shared user parent. A later send on the same branch triggers off
            # its own new user message, so it fails this test. A RETRY of the
            # regeneration reuses the job id and never reaches here at all.
            if (
                branch is not None
                and branch.origin_kind == "assistant_regeneration"
                and branch.fork_source_message_id is not None
                and job.trigger_message_id == branch.initial_head_message_id
            ):
                writer.append_message_derivation(
                    conversation_id=job.conversation_id,
                    source_message_id=branch.fork_source_message_id,
                    derived_message_id=message_id,
                    derivation_kind="regeneration",
                    created_by_actor_id=self.config.service_actor_id,
                    created_at_us=now_us,
                )
            writer.append_branch_head_event(
                event_id=_stable_id("assistant-head", job.generation_job_id),
                conversation_id=job.conversation_id,
                branch_id=job.branch_id,
                head_version=head_version,
                previous_head_message_id=job.trigger_message_id,
                new_head_message_id=message_id,
                cause="assistant_message_materialised",
                command_id=command_id,
                graph_revision=conversation.graph_revision,
                conversation_sequence=sequence,
                actor_id=self.config.service_actor_id,
                occurred_at_us=now_us,
                schema_version=1,
            )
            writer.update_branch_head(
                branch_id=job.branch_id,
                expected_head_version=branch.head_version,
                head_version=head_version,
                current_head_message_id=message_id,
                state=branch.state,
                archived_at_us=branch.archived_at_us,
                tombstoned_at_us=branch.tombstoned_at_us,
            )
            writer.append_outbox_entry(
                outbox_cursor=_next_outbox_cursor(self.connection, self.workspace_id),
                domain_event_id=_stable_id("assistant-event", job.generation_job_id),
                event_kind="chat.message.committed",
                conversation_id=job.conversation_id,
                generation_job_id=job.generation_job_id,
                payload={
                    "conversationId": job.conversation_id,
                    "branchId": job.branch_id,
                    "messageId": message_id,
                    "parentMessageId": job.trigger_message_id,
                    "conversationSequence": sequence,
                    "graphRevision": conversation.graph_revision,
                    "headVersion": head_version,
                    "role": "assistant",
                    "generationJobId": job.generation_job_id,
                },
                created_at_us=now_us,
            )
        return message_id
