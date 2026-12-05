"""W5 GB-01: production `SubmitMessage` behind the public `chat.command` seam."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
import test_application_audit_idempotency_migration as m1
import test_rt202_policy_budget_snapshot_repository as r202
import test_rt203_approval_capability_grant_repository as r203
import test_rt203_effect_transaction_migration as m23
import test_v06_5_s0_mutation_foundation as s0
from jsonschema import Draft202012Validator
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import FakeClock, SystemClock
from omnivia_core_runtime.service import chat_provider_route, chat_snapshot, chat_submit
from omnivia_core_runtime.service.application import (
    CHAT_FAMILY_PURPOSES,
    WORKFLOW_FAMILY_PURPOSES,
    build_chat_application_dispatcher,
    build_workflow_application_dispatcher,
)
from omnivia_core_runtime.service.authorization import Grant
from omnivia_core_runtime.service.chat_generation import (
    GenerationConflict,
    GenerationTerminal,
    claim_queued_generation,
    renew_generation_lease,
)
from omnivia_core_runtime.service.chat_generation_executor import (
    ChatGenerationExecutor,
    GenerationExecutorConfig,
    ProviderRouteUnavailable,
)
from omnivia_core_runtime.service.chat_part_registry import (
    DATA_TABLE_RESPONSE_SCHEMA_REF,
    NUMBER_TICKER_RESPONSE_SCHEMA_REF,
    RICH_PROSE_PART_TYPE,
)
from omnivia_core_runtime.service.chat_run_lifecycle import record_run_terminal
from omnivia_core_runtime.service.chat_submit import (
    resolve_chat_command,
    retry_generation_attempt_id,
)
from omnivia_core_runtime.service.dispatch import Dispatcher
from omnivia_core_runtime.service.handlers.workflow import (
    WORKFLOW_CONTROL_OPERATION,
    WORKFLOW_INSPECT_OPERATION,
    WORKFLOW_REVIEW_OPERATION,
    WorkflowHandlers,
)
from omnivia_core_runtime.service.main import _default_chat_generation
from omnivia_core_runtime.service.operations import SERVICE_OPERATIONS
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.agent_runtime import runtime_writer
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.runtime_stop import (
    RunStopRequest,
    runtime_stop_writer,
)
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION
from omnivia_core.contracts.v1 import (
    ErrorResponseEnvelope,
    RequestEnvelope,
    SuccessResponseEnvelope,
    get_operation_metadata,
)
from omnivia_core.contracts.v1.generated import ChatCommandResult

OPERATION = "chat.command"
ENTRY = get_operation_metadata(OPERATION)

WORKSPACE_ID = m1.WORKSPACE_ID
INSTALLATION_ID = s0.INSTALLATION_ID
PRINCIPAL = s0.PRINCIPAL
CONVERSATION_ID = "conv-gb01-01"
BRANCH_ID = "branch-gb01-main"
ACTOR_ID = "actor-gb01-human"
ROOT_MESSAGE_ID = "msg-gb01-root"
ROOT_PART_ID = "part-gb01-root-0"
GRAPH_REVISION = 1
SEEDED_SEQUENCE = 1

#: The cold start: `CreateConversation`, then the branchless first `SubmitMessage`.
#: Every server-owned identity below is derived from the caller's own `commandId`
#: exactly as `service/chat_submit.py` derives it, so a test that spells one wrong
#: fails rather than quietly asserting the resolver's own arithmetic back at itself.
CREATE_COMMAND_ID = "cmd-cold-create"
COLD_CONVERSATION_ID = f"{CREATE_COMMAND_ID}.conv"
FIRST_SEND_COMMAND_ID = "cmd-cold-first"
COLD_BRANCH_ID = f"{FIRST_SEND_COMMAND_ID}.br"
COLD_ROOT_MESSAGE_ID = f"{FIRST_SEND_COMMAND_ID}.msg"
BASE_US = 2_600_000_000_000_000
WALL = datetime.fromtimestamp((BASE_US + 1_000_000) / 1_000_000, tz=UTC)

#: The canonical Chat Contract v1 schema bundle, loaded the way
#: `test_chat_snapshot.py` and `tests/chat_contract/test_fixtures.py` do:
#: `jsonschema`/`referencing` are development-only test dependencies.
_SCHEMAS_DIR = (
    Path(__file__).resolve().parents[5] / "contracts" / "chat" / "v1" / "schemas"
)
_SCHEMA_REGISTRY = Registry().with_resources(
    (schema["$id"], Resource.from_contents(schema, default_specification=DRAFT202012))
    for schema in (
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(_SCHEMAS_DIR.glob("*.schema.json"))
    )
)
_SUBMIT_MESSAGE_REF = (
    "https://contracts.omnivia.dev/chat/v1/commands.schema.json#/$defs/SubmitMessageRequest"
)
_CREATE_CONVERSATION_REF = (
    "https://contracts.omnivia.dev/chat/v1/"
    "commands.schema.json#/$defs/CreateConversationRequest"
)
_SNAPSHOT_RESULT_REF = (
    "https://contracts.omnivia.dev/chat/v1/"
    "queries.schema.json#/$defs/ConversationSnapshotResult"
)


def _schema_errors(ref: str, document: Any) -> list[str]:
    validator = Draft202012Validator({"$ref": ref}, registry=_SCHEMA_REGISTRY)
    return [error.message for error in validator.iter_errors(document)]


def _snapshot_schema_errors(document: Any) -> list[str]:
    return _schema_errors(_SNAPSHOT_RESULT_REF, document)


CHAT_TABLES = (
    "omnivia_chat_conversations",
    "omnivia_chat_messages",
    "omnivia_chat_message_parts",
    "omnivia_chat_message_derivations",
    "omnivia_chat_message_branches",
    "omnivia_chat_branch_head_events",
    "omnivia_chat_conversation_view_states",
    "omnivia_chat_drafts",
    "omnivia_chat_queued_submissions",
    "omnivia_chat_generation_jobs",
    "omnivia_chat_generation_attempts",
    "omnivia_chat_generation_events",
    "omnivia_chat_generation_job_status_projection",
    "omnivia_chat_generation_attempt_outcomes",
    "omnivia_chat_generation_text_chunks",
    "omnivia_chat_queue_order_projection",
    "omnivia_chat_transactional_outbox",
    "omnivia_chat_staged_attachments",
)
COUNTED_TABLES = s0.DURABLE_TABLES + CHAT_TABLES


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def seeded(owned: m1.Owned) -> m1.Owned:
    with chat.chat_writer(
        owned.connection,
        owned.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=owned.generation,
    ) as writer:
        writer.append_conversation(
            conversation_id=CONVERSATION_ID,
            state="active",
            graph_revision=GRAPH_REVISION,
            latest_conversation_sequence=0,
            schema_version=1,
            created_by_actor_id=ACTOR_ID,
            created_at_us=BASE_US,
            updated_at_us=BASE_US,
        )
        writer.update_conversation(
            conversation_id=CONVERSATION_ID,
            expected_graph_revision=GRAPH_REVISION,
            graph_revision=GRAPH_REVISION,
            latest_conversation_sequence=SEEDED_SEQUENCE,
            state="active",
            updated_at_us=BASE_US + 1,
        )
        writer.append_message(
            message_id=ROOT_MESSAGE_ID,
            conversation_id=CONVERSATION_ID,
            role="user",
            author_type="human",
            author_id=ACTOR_ID,
            conversation_sequence=SEEDED_SEQUENCE,
            schema_version=1,
            content_hash=_digest("a"),
            completion_status="complete",
            visibility="standard",
            created_at_us=BASE_US + 2,
            committed_at_us=BASE_US + 2,
        )
        writer.append_message_part(
            part_id=ROOT_PART_ID,
            message_id=ROOT_MESSAGE_ID,
            conversation_id=CONVERSATION_ID,
            part_index=0,
            part_type="text",
            schema_version=1,
            visibility="standard",
            payload={"text": "hello"},
            content_hash=_digest("b"),
            created_at_us=BASE_US + 3,
            provenance="human",
        )
        writer.append_branch(
            branch_id=BRANCH_ID,
            conversation_id=CONVERSATION_ID,
            origin_kind="original",
            initial_head_message_id=ROOT_MESSAGE_ID,
            created_by_actor_id=ACTOR_ID,
            created_at_us=BASE_US + 4,
            created_conversation_sequence=SEEDED_SEQUENCE,
            schema_version=1,
        )
        writer.append_branch_head_event(
            event_id="head-event-gb01-1",
            conversation_id=CONVERSATION_ID,
            branch_id=BRANCH_ID,
            head_version=1,
            previous_head_message_id=None,
            new_head_message_id=ROOT_MESSAGE_ID,
            cause="branch_created",
            command_id="command-gb01-seed",
            graph_revision=GRAPH_REVISION,
            conversation_sequence=SEEDED_SEQUENCE,
            actor_id=ACTOR_ID,
            occurred_at_us=BASE_US + 4,
            schema_version=1,
        )
    return owned


def _digest(character: str) -> str:
    return "sha256:" + character * 64


def _counts(holder: m1.Owned) -> dict[str, int]:
    return {table: m1.count(holder.connection, table) for table in COUNTED_TABLES}


def _fallback() -> Dispatcher:
    return Dispatcher.for_service_operations(
        Grant(
            principal=PRINCIPAL,
            workspaces=frozenset({WORKSPACE_ID}),
            operations=frozenset(SERVICE_OPERATIONS),
        )
    )


_UNSET = object()


def _dispatcher(
    holder: m1.Owned,
    *,
    resolve_command: object = _UNSET,
    execute_generation: object = _UNSET,
    clock: FakeClock | None = None,
    core_report_source: object = _UNSET,
) -> Any:
    fields: dict[str, Any] = {
        "service": holder,
        "principal_id": PRINCIPAL,
        "installation_id": INSTALLATION_ID,
        "workspace_id": WORKSPACE_ID,
        "fallback": _fallback(),
        "clock": FakeClock(wall=WALL) if clock is None else clock,
        "execute_generation": (
            (lambda **_fields: None)
            if execute_generation is _UNSET
            else execute_generation
        ),
    }
    if resolve_command is not _UNSET:
        fields["resolve_command"] = resolve_command
    if core_report_source is not _UNSET:
        fields["core_report_source"] = core_report_source
    return build_chat_application_dispatcher(**fields)


def _submit_command(
    *,
    command_id: str = "cmd-gb01-submit",
    message_id: str = "msg-gb01-submitted",
    workspace_id: str = WORKSPACE_ID,
    expected_head_message_id: str = ROOT_MESSAGE_ID,
    expected_head_version: int = 1,
    editable_parts: tuple[Mapping[str, Any], ...] | None = None,
    attachment_references: tuple[Mapping[str, Any], ...] = (),
    context_references: tuple[Mapping[str, Any], ...] = (),
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": workspace_id,
        "conversationId": CONVERSATION_ID,
        "branchId": BRANCH_ID,
        "actorId": ACTOR_ID,
        "expectedHeadMessageId": expected_head_message_id,
        "expectedHeadVersion": expected_head_version,
        "newMessageId": message_id,
        "editableParts": list(
            editable_parts
            if editable_parts is not None
            else ({"type": "text", "payload": {"text": "hello from GB-01"}},)
        ),
        "attachmentReferences": list(attachment_references),
        "contextReferences": list(context_references),
    }
    command.update(extra)
    return command


def _reorder_command(
    *,
    command_id: str = "cmd-gb01-reorder",
    queued_submission_id: str = "cmd-gb01-submit.sub",
    target_position: int = 1,
    expected_version: int = 1,
    workspace_id: str = WORKSPACE_ID,
    conversation_id: str = CONVERSATION_ID,
    actor_id: str = ACTOR_ID,
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": workspace_id,
        "conversationId": conversation_id,
        "actorId": actor_id,
        "queuedSubmissionId": queued_submission_id,
        "targetPosition": target_position,
        "expectedVersion": expected_version,
    }
    command.update(extra)
    return command


def _cancel_queue_command(
    *,
    command_id: str = "cmd-gb01-cancel-queue",
    queued_submission_id: str = "cmd-gb01-submit.sub",
    workspace_id: str = WORKSPACE_ID,
    conversation_id: str = CONVERSATION_ID,
    actor_id: str = ACTOR_ID,
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": workspace_id,
        "conversationId": conversation_id,
        "actorId": actor_id,
        "queuedSubmissionId": queued_submission_id,
    }
    command.update(extra)
    return command


def _stop_generation_command(
    *,
    command_id: str = "cmd-gb01-stop-generation",
    job_id: str = "cmd-gb01-submit.gen",
    workspace_id: str = WORKSPACE_ID,
    conversation_id: str = CONVERSATION_ID,
    actor_id: str = ACTOR_ID,
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": workspace_id,
        "conversationId": conversation_id,
        "actorId": actor_id,
        "jobId": job_id,
    }
    command.update(extra)
    return command


def _retry_generation_command(
    *,
    command_id: str = "cmd-gb01-retry-generation",
    job_id: str = "cmd-gb01-submit.gen",
    workspace_id: str = WORKSPACE_ID,
    conversation_id: str = CONVERSATION_ID,
    actor_id: str = ACTOR_ID,
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": workspace_id,
        "conversationId": conversation_id,
        "actorId": actor_id,
        "jobId": job_id,
    }
    command.update(extra)
    return command


def _create_conversation_command(
    *,
    command_id: str = CREATE_COMMAND_ID,
    workspace_id: str = WORKSPACE_ID,
    actor_id: str = PRINCIPAL,
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": workspace_id,
        "actorId": actor_id,
        "requestedAt": "2052-05-22T14:13:20Z",
    }
    command.update(extra)
    return command


def _first_send_command(
    *,
    command_id: str = FIRST_SEND_COMMAND_ID,
    conversation_id: str = COLD_CONVERSATION_ID,
    workspace_id: str = WORKSPACE_ID,
    actor_id: str = PRINCIPAL,
    **extra: Any,
) -> dict[str, Any]:
    """A `SubmitMessageRequest` in the first-send variant: no expected-head group."""
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": workspace_id,
        "conversationId": conversation_id,
        "actorId": actor_id,
        "editableParts": [{"type": "text", "payload": {"text": "first send"}}],
        "attachmentReferences": [],
        "contextReferences": [],
    }
    command.update(extra)
    return command


def _request(
    command: Mapping[str, Any],
    *,
    command_name: str = "SubmitMessage",
    idempotency_key: str = "idem-gb01-submit",
    request_id: str = "req-gb01-submit",
    expected_sequence: int = SEEDED_SEQUENCE,
    expected_conversation: Any = _UNSET,
) -> RequestEnvelope:
    operation_input: dict[str, Any] = {
        "command_name": command_name,
        "command": dict(command),
    }
    if expected_conversation is _UNSET:
        operation_input["expected_conversation"] = {
            "conversation_id": CONVERSATION_ID,
            "graph_revision": GRAPH_REVISION,
            "latest_conversation_sequence": expected_sequence,
        }
    elif expected_conversation is not None:
        operation_input["expected_conversation"] = dict(expected_conversation)
    return s0.envelope_for(
        ENTRY,
        operation_input=operation_input,
        request_id=request_id,
        correlation_id=f"cor-{request_id}",
        trace_id=f"trc-{request_id}",
        idempotency_key=idempotency_key,
        purpose=CHAT_FAMILY_PURPOSES[OPERATION],
        workspace_id=WORKSPACE_ID,
    )


def _submit_queued(
    holder: m1.Owned,
    *,
    command_id: str,
    expected_head_message_id: str,
    expected_head_version: int,
    expected_sequence: int,
) -> SuccessResponseEnvelope:
    response = _dispatcher(holder).dispatch(
        _request(
            _submit_command(
                command_id=command_id,
                message_id=f"{command_id}.msg",
                expected_head_message_id=expected_head_message_id,
                expected_head_version=expected_head_version,
            ),
            idempotency_key=f"idem-{command_id}",
            request_id=f"req-{command_id}",
            expected_sequence=expected_sequence,
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    return response


def test_gb01_production_chat_command_submits_message_and_opens_generation(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    dispatcher = _dispatcher(seeded)

    response = dispatcher.dispatch(_request(_submit_command()))

    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result == {
        "command_name": "SubmitMessage",
        "command_result": {"commandId": "cmd-gb01-submit", "status": "completed"},
        "conversation_id": CONVERSATION_ID,
    }
    assert _counts(seeded) == {
        **before,
        "omnivia_application_audit_events": before["omnivia_application_audit_events"]
        + 1,
        "omnivia_idempotency_claims": before["omnivia_idempotency_claims"] + 1,
        "omnivia_idempotency_outcomes": before["omnivia_idempotency_outcomes"] + 1,
        s0.EXECUTIONS_TABLE: before[s0.EXECUTIONS_TABLE] + 1,
        "omnivia_chat_messages": before["omnivia_chat_messages"] + 1,
        "omnivia_chat_message_parts": before["omnivia_chat_message_parts"] + 1,
        "omnivia_chat_branch_head_events": before[
            "omnivia_chat_branch_head_events"
        ]
        + 1,
        "omnivia_chat_queued_submissions": before[
            "omnivia_chat_queued_submissions"
        ]
        + 1,
        "omnivia_chat_generation_jobs": before["omnivia_chat_generation_jobs"] + 1,
        "omnivia_chat_generation_job_status_projection": before[
            "omnivia_chat_generation_job_status_projection"
        ]
        + 1,
        "omnivia_chat_queue_order_projection": before[
            "omnivia_chat_queue_order_projection"
        ]
        + 1,
        "omnivia_chat_transactional_outbox": before[
            "omnivia_chat_transactional_outbox"
        ]
        + 1,
    }

    conversation = chat.read_conversation(
        seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID
    )
    assert conversation is not None
    assert conversation.graph_revision == GRAPH_REVISION
    assert conversation.latest_conversation_sequence == SEEDED_SEQUENCE + 1

    branch = chat.read_branch(
        seeded.connection, workspace_id=WORKSPACE_ID, branch_id=BRANCH_ID
    )
    assert branch is not None
    assert branch.head_version == 2
    assert branch.current_head_message_id == "msg-gb01-submitted"

    messages = chat.read_messages_by_conversation_sequence(
        seeded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID
    )
    assert [message.message_id for message in messages] == [
        ROOT_MESSAGE_ID,
        "msg-gb01-submitted",
    ]
    assert messages[-1].parent_message_id == ROOT_MESSAGE_ID
    assert messages[-1].role == "user"
    assert messages[-1].author_type == "human"

    parts = chat.read_message_parts(
        seeded.connection, workspace_id=WORKSPACE_ID, message_id="msg-gb01-submitted"
    )
    assert [(part.part_index, part.part_type, part.payload) for part in parts] == [
        (0, "text", {"text": "hello from GB-01"})
    ]

    queued = chat.read_queued_submission(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        queued_submission_id="cmd-gb01-submit.sub",
    )
    assert queued is not None
    assert queued.state == "queued"
    assert queued.queue_sequence == 1
    assert queued.idempotency_key == "cmd-gb01-submit"
    assert queued.submitted_message_id is None
    assert queued.submitted_generation_job_id is None

    order = chat.read_queue_order_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        queued_submission_id="cmd-gb01-submit.sub",
    )
    assert order is not None
    assert order.conversation_id == CONVERSATION_ID
    assert order.queue_position == queued.queue_sequence
    assert order.version == 1
    assert order.updated_by_actor_id == ACTOR_ID

    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-submit.gen",
    )
    assert job is not None
    assert job.state == "queued"
    assert job.trigger_message_id == "msg-gb01-submitted"
    assert job.current_attempt_id is None
    assert job.last_event_sequence == 0
    # The Job's C6 control token is born with the Job: queued, no attempt, version 1.
    queued_status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-submit.gen",
    )
    assert queued_status is not None
    assert (
        queued_status.conversation_id,
        queued_status.state,
        queued_status.current_attempt_id,
        queued_status.version,
        queued_status.updated_at_us,
    ) == (CONVERSATION_ID, "queued", None, 1, job.created_at_us)

    outbox = chat.read_outbox_event(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        domain_event_id="cmd-gb01-submit.evt",
    )
    assert outbox is not None
    assert outbox.event_kind == "chat.message.committed"
    assert outbox.generation_job_id == "cmd-gb01-submit.gen"
    assert outbox.payload == {
        "branchId": BRANCH_ID,
        "conversationId": CONVERSATION_ID,
        "conversationSequence": SEEDED_SEQUENCE + 1,
        "generationJobId": "cmd-gb01-submit.gen",
        "graphRevision": GRAPH_REVISION,
        "headVersion": 2,
        "messageId": "msg-gb01-submitted",
        "parentMessageId": ROOT_MESSAGE_ID,
        "queuedSubmissionId": "cmd-gb01-submit.sub",
        "role": "user",
    }
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_submit_snapshots_the_host_authorized_provider_route_on_all_created_work(
    seeded: m1.Owned,
) -> None:
    route = {"connectionId": "connection-openai", "modelId": "openai/gpt-5.2"}

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(command_id="cmd-provider-route", providerRoute=route),
            idempotency_key="idem-provider-route",
            request_id="req-provider-route",
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    queued = chat.read_queued_submission(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        queued_submission_id="cmd-provider-route.sub",
    )
    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-provider-route.gen",
    )
    assert queued is not None and job is not None
    assert (queued.provider_connection_id, queued.provider_model_id) == (
        "connection-openai",
        "openai/gpt-5.2",
    )
    assert (job.provider_connection_id, job.provider_model_id) == (
        "connection-openai",
        "openai/gpt-5.2",
    )


@pytest.mark.parametrize(
    "route",
    (
        {"connectionId": "connection-openai"},
        {"modelId": "openai/gpt-5.2"},
        {"connectionId": "connection-openai", "modelId": "https://not-a-model"},
        {
            "connectionId": "connection-openai",
            "modelId": "openai/gpt-5.2",
            "unexpected": "field",
        },
    ),
)
def test_submit_refuses_a_malformed_provider_route_before_writing(
    seeded: m1.Owned,
    route: Mapping[str, str],
) -> None:
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(command_id="cmd-invalid-provider-route", providerRoute=route),
            idempotency_key="idem-invalid-provider-route",
            request_id="req-invalid-provider-route",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


#: The most JSON-escaped text one standard text part holds in the parts array 0029 stores.
_STORED_TEXT_MAX = chat.MAX_EDITABLE_PARTS_JSON_BYTES - len(
    json.dumps([{"payload": {"text": ""}, "type": "text", "visibility": "standard"}], separators=(",", ":"))
)


@pytest.mark.parametrize(
    ("text", "fits"),
    (
        ("a" * _STORED_TEXT_MAX, True),
        ("a" * (_STORED_TEXT_MAX + 1), False),
        # A quote is stored escaped, as two bytes.
        ('"' * (_STORED_TEXT_MAX // 2) + "a", True),
        ('"' * (_STORED_TEXT_MAX // 2 + 1), False),
    ),
    ids=("just-fits", "one-byte-over", "escaped-quotes-just-fit", "escaped-quotes-one-byte-over"),
)
def test_a_send_whose_stored_parts_would_not_fit_is_refused_before_writing(
    seeded: m1.Owned, text: str, fits: bool
) -> None:
    # Each part fits its own payload bound; only the stored array as a whole is over.
    assert len(json.dumps({"text": text}, separators=(",", ":"))) < chat_submit._MAX_PART_PAYLOAD_BYTES
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-stored-parts", editable_parts=({"type": "text", "payload": {"text": text}},)
            ),
            idempotency_key="idem-stored-parts",
            request_id="req-stored-parts",
        )
    )
    if fits:
        assert isinstance(response, SuccessResponseEnvelope), response
        return
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert "editableParts" in response.error.message
    assert _counts(seeded) == before


def test_reorder_queued_submission_updates_authoritative_worker_order(
    seeded: m1.Owned,
) -> None:
    _submit_queued(
        seeded,
        command_id="cmd-gb01-q1",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    _submit_queued(
        seeded,
        command_id="cmd-gb01-q2",
        expected_head_message_id="cmd-gb01-q1.msg",
        expected_head_version=2,
        expected_sequence=SEEDED_SEQUENCE + 1,
    )
    _submit_queued(
        seeded,
        command_id="cmd-gb01-q3",
        expected_head_message_id="cmd-gb01-q2.msg",
        expected_head_version=3,
        expected_sequence=SEEDED_SEQUENCE + 2,
    )

    response = _dispatcher(seeded).dispatch(
        _request(
            _reorder_command(
                command_id="cmd-gb01-q3-first",
                queued_submission_id="cmd-gb01-q3.sub",
                target_position=1,
                expected_version=1,
            ),
            command_name="ReorderQueuedSubmission",
            idempotency_key="idem-gb01-q3-first",
            request_id="req-gb01-q3-first",
            expected_sequence=SEEDED_SEQUENCE + 3,
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result == {
        "command_name": "ReorderQueuedSubmission",
        "command_result": {"commandId": "cmd-gb01-q3-first", "status": "completed"},
        "conversation_id": CONVERSATION_ID,
    }
    assert [
        row.queued_submission_id
        for row in chat.read_queue_order_for_conversation(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            conversation_id=CONVERSATION_ID,
        )
    ] == ["cmd-gb01-q3.sub", "cmd-gb01-q1.sub", "cmd-gb01-q2.sub"]
    assert [
        row.queue_position
        for row in chat.read_queue_order_for_conversation(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            conversation_id=CONVERSATION_ID,
        )
    ] == [1, 2, 3]
    next_queued = chat.read_next_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID
    )
    assert next_queued is not None
    assert next_queued.queued_submission_id == "cmd-gb01-q3.sub"
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_reorder_queued_submission_stale_version_conflicts_without_writes(
    seeded: m1.Owned,
) -> None:
    _submit_queued(
        seeded,
        command_id="cmd-gb01-stale-order",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _reorder_command(
                command_id="cmd-gb01-stale-order-reorder",
                queued_submission_id="cmd-gb01-stale-order.sub",
                target_position=2,
                expected_version=2,
            ),
            command_name="ReorderQueuedSubmission",
            idempotency_key="idem-gb01-stale-order-reorder",
            request_id="req-gb01-stale-order-reorder",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before
    order = chat.read_queue_order_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        queued_submission_id="cmd-gb01-stale-order.sub",
    )
    assert order is not None
    assert order.queue_position == 1
    assert order.version == 1


def test_cancel_queued_submission_marks_only_a_pending_submission_cancelled(
    seeded: m1.Owned,
) -> None:
    command_id = "c" * 128
    # Enqueued, not submitted: a `SubmitMessage` row already has its job, so it is
    # not pending and cancelling it is refused (test_chat_offline_queue.py).
    enqueued = _dispatcher(seeded).dispatch(
        _request(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "commandId": "cmd-gb01-cancellable",
                "workspaceId": WORKSPACE_ID,
                "conversationId": CONVERSATION_ID,
                "branchId": BRANCH_ID,
                "actorId": PRINCIPAL,
                "editableParts": [{"type": "text", "payload": {"text": "not sent yet"}}],
                "attachmentReferences": [],
                "contextReferences": [],
            },
            command_name="EnqueueMessage",
            idempotency_key="idem-gb01-enqueue-cancellable",
            request_id="req-gb01-enqueue-cancellable",
        )
    )
    assert isinstance(enqueued, SuccessResponseEnvelope), enqueued

    response = _dispatcher(seeded).dispatch(
        _request(
            _cancel_queue_command(
                command_id=command_id,
                queued_submission_id="cmd-gb01-cancellable.sub",
                actor_id=PRINCIPAL,
            ),
            command_name="CancelQueuedSubmission",
            idempotency_key="idem-gb01-cancel-cancellable",
            request_id="req-gb01-cancel-cancellable",
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result == {
        "command_name": "CancelQueuedSubmission",
        "command_result": {
            "commandId": command_id,
            "status": "completed",
        },
        "conversation_id": CONVERSATION_ID,
    }
    queued = chat.read_queued_submission(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        queued_submission_id="cmd-gb01-cancellable.sub",
    )
    assert queued is not None
    assert queued.state == "cancelled"
    assert queued.version == 2
    assert queued.claimed_by is None
    assert queued.submitted_generation_job_id is None
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_cancel_queued_submission_after_its_claim_answers_already_dispatched(
    seeded: m1.Owned,
) -> None:
    _submit_queued(
        seeded,
        command_id="cmd-gb01-submitted-cancel",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb01-submitted-cancel.sub",
        generation_job_id="cmd-gb01-submitted-cancel.gen",
        generation_attempt_id="cmd-gb01-submitted-cancel.attempt1",
        trigger_message_id="cmd-gb01-submitted-cancel.msg",
        lease_owner="runner-gb01",
        now_us=BASE_US + 2_000_000,
    )
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _cancel_queue_command(
                command_id="cmd-gb01-cancel-submitted",
                queued_submission_id="cmd-gb01-submitted-cancel.sub",
            ),
            command_name="CancelQueuedSubmission",
            idempotency_key="idem-gb01-cancel-submitted",
            request_id="req-gb01-cancel-submitted",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    # Nothing is cancelled; the answer names the job that now owns the outcome.
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["command_result"] == {
        "commandId": "cmd-gb01-cancel-submitted",
        "status": "conflict",
        "resultRef": "generation:cmd-gb01-submitted-cancel.gen",
    }
    after = _counts(seeded)
    assert {t: after[t] for t in CHAT_TABLES} == {t: before[t] for t in CHAT_TABLES}
    queued = chat.read_queued_submission(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        queued_submission_id="cmd-gb01-submitted-cancel.sub",
    )
    assert queued is not None
    assert queued.state == "submitted"


def test_cancel_missing_queued_submission_conflicts_without_writes(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _cancel_queue_command(
                command_id="cmd-gb01-cancel-missing",
                queued_submission_id="missing-gb01-submission",
            ),
            command_name="CancelQueuedSubmission",
            idempotency_key="idem-gb01-cancel-missing",
            request_id="req-gb01-cancel-missing",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_stop_generation_cancels_a_running_job_and_records_successor_evidence(
    seeded: m1.Owned,
) -> None:
    _submit_queued(
        seeded,
        command_id="cmd-gb01-stoppable",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb01-stoppable.sub",
        generation_job_id="cmd-gb01-stoppable.gen",
        generation_attempt_id="cmd-gb01-stoppable.attempt1",
        trigger_message_id="cmd-gb01-stoppable.msg",
        lease_owner="runner-gb01",
        now_us=BASE_US + 2_000_000,
    )

    response = _dispatcher(seeded).dispatch(
        _request(
            _stop_generation_command(
                command_id="cmd-gb01-stop-stoppable",
                job_id="cmd-gb01-stoppable.gen",
            ),
            command_name="StopGeneration",
            idempotency_key="idem-gb01-stop-stoppable",
            request_id="req-gb01-stop-stoppable",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result == {
        "command_name": "StopGeneration",
        "command_result": {"commandId": "cmd-gb01-stop-stoppable", "status": "completed"},
        "conversation_id": CONVERSATION_ID,
    }
    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-stoppable.gen",
    )
    assert job is not None
    assert job.state == "cancelled"
    assert job.current_attempt_id == "cmd-gb01-stoppable.attempt1"
    assert job.last_event_sequence == 2
    assert job.sanitized_error_code == "cancelled"
    assert job.finished_at_us is not None
    assert [
        (event.event_type, event.generation_event_sequence, dict(event.payload))
        for event in chat.read_generation_events(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id="cmd-gb01-stoppable.gen",
        )
    ] == [
        (
            "chat.generation.queued",
            1,
            {
                "attemptNumber": 1,
                "queuedSubmissionId": "cmd-gb01-stoppable.sub",
            },
        ),
        (
            "chat.generation.cancelled",
            2,
            {
                "finishReason": "cancelled",
                "stoppedByActorId": ACTOR_ID,
            },
        ),
    ]
    outcomes = chat.read_generation_attempt_outcomes(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-stoppable.gen",
    )
    assert len(outcomes) == 1
    assert outcomes[0].generation_attempt_id == "cmd-gb01-stoppable.attempt1"
    assert outcomes[0].terminal_state == "cancelled"
    assert outcomes[0].retryable is False
    assert outcomes[0].sanitized_error_code == "cancelled"
    status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-stoppable.gen",
    )
    assert status is not None
    assert status.state == "cancelled"
    assert status.current_attempt_id == "cmd-gb01-stoppable.attempt1"
    assert status.sanitized_error_code == "cancelled"
    assert status.finished_at_us == job.finished_at_us
    # submit 1 -> claim 2 -> stop 3: exactly one advance for the stop.
    assert status.version == 3
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_stop_generation_terminal_job_conflicts_without_writes(
    seeded: m1.Owned,
) -> None:
    _submit_queued(
        seeded,
        command_id="cmd-gb01-terminal-stop",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb01-terminal-stop.sub",
        generation_job_id="cmd-gb01-terminal-stop.gen",
        generation_attempt_id="cmd-gb01-terminal-stop.attempt1",
        trigger_message_id="cmd-gb01-terminal-stop.msg",
        lease_owner="runner-gb01",
        now_us=BASE_US + 2_000_000,
    )
    assert isinstance(
        _dispatcher(seeded).dispatch(
            _request(
                _stop_generation_command(
                    command_id="cmd-gb01-stop-terminal-once",
                    job_id="cmd-gb01-terminal-stop.gen",
                ),
                command_name="StopGeneration",
                idempotency_key="idem-gb01-stop-terminal-once",
                request_id="req-gb01-stop-terminal-once",
                expected_sequence=SEEDED_SEQUENCE + 1,
            )
        ),
        SuccessResponseEnvelope,
    )
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _stop_generation_command(
                command_id="cmd-gb01-stop-terminal-twice",
                job_id="cmd-gb01-terminal-stop.gen",
            ),
            command_name="StopGeneration",
            idempotency_key="idem-gb01-stop-terminal-twice",
            request_id="req-gb01-stop-terminal-twice",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before
    assert [
        event.event_type
        for event in chat.read_generation_events(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id="cmd-gb01-terminal-stop.gen",
        )
    ] == ["chat.generation.queued", "chat.generation.cancelled"]


def test_stop_generation_refuses_a_running_job_whose_status_is_not_running(
    seeded: m1.Owned,
) -> None:
    """A Job row that ran without the projection following it gets no late token."""
    _submit_queued(
        seeded,
        command_id="cmd-gb01-stop-drift",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    with chat.chat_writer(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
    ) as writer:
        writer.append_generation_attempt(
            generation_attempt_id="cmd-gb01-stop-drift.attempt1",
            conversation_id=CONVERSATION_ID,
            generation_job_id="cmd-gb01-stop-drift.gen",
            attempt_number=1,
            state="running",
            schema_version=1,
            started_at_us=BASE_US + 2_000_000,
        )
        writer.update_generation_job(
            generation_job_id="cmd-gb01-stop-drift.gen",
            expected_state="queued",
            expected_lease_epoch=0,
            state="running",
            lease_epoch=1,
            current_attempt_id="cmd-gb01-stop-drift.attempt1",
            lease_owner="runner-gb01",
            lease_expires_at_us=BASE_US + 62_000_000,
            heartbeat_at_us=BASE_US + 2_000_000,
            last_event_sequence=0,
            updated_at_us=BASE_US + 2_000_000,
            started_at_us=BASE_US + 2_000_000,
        )
    before = _counts(seeded)
    status_before = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-stop-drift.gen",
    )
    assert status_before is not None and status_before.state == "queued"

    response = _dispatcher(seeded).dispatch(
        _request(
            _stop_generation_command(
                command_id="cmd-gb01-stop-drift-stop",
                job_id="cmd-gb01-stop-drift.gen",
            ),
            command_name="StopGeneration",
            idempotency_key="idem-gb01-stop-drift",
            request_id="req-gb01-stop-drift",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before
    assert (
        chat.read_generation_job_status_projection(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id="cmd-gb01-stop-drift.gen",
        )
        == status_before
    )


def test_stop_missing_generation_conflicts_without_writes(seeded: m1.Owned) -> None:
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _stop_generation_command(
                command_id="cmd-gb01-stop-missing",
                job_id="missing-gb01-generation",
            ),
            command_name="StopGeneration",
            idempotency_key="idem-gb01-stop-missing",
            request_id="req-gb01-stop-missing",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_retry_generation_opens_successor_attempt_and_executes_provider(
    seeded: m1.Owned,
) -> None:
    first = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (),
        _executor_config(connection_id=""),
        "cmd-gb01-retryable",
    )
    assert first is not None
    assert first.state == "failed"
    original_attempt_id = first.current_attempt_id
    assert original_attempt_id is not None
    status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=first.generation_job_id,
    )
    assert status is not None
    assert status.state == "retryable"
    assert status.current_attempt_id == original_attempt_id
    assert status.sanitized_error_code == "provider-unavailable"
    assert status.finished_at_us is None
    version_before_retry = status.version

    calls: list[Any] = []

    def provider(request: Any) -> Iterator[Any]:
        calls.append(request)
        for event in _stream(request, ("retried answer",)):
            # Only the delta carries a provider event id, so the durable text event's
            # payload is the one place `providerEventId` has to appear.
            yield (
                {**event, "providerEventId": "provider-retry-delta-1"}
                if event["eventType"] == "text-delta"
                else event
            )

    clock = FakeClock(wall=WALL)
    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=clock,
        invoke=provider,
        config=_executor_config(),
    )
    retry_command_id = "cmd-gb01-retry-after-route"
    expected_attempt_id = retry_generation_attempt_id(
        retry_command_id, first.generation_job_id
    )

    response = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=clock,
        execute_generation=executor.execute,
    ).dispatch(
        _request(
            _retry_generation_command(
                command_id=retry_command_id,
                job_id=first.generation_job_id,
            ),
            command_name="RetryGeneration",
            idempotency_key="idem-gb01-retry-after-route",
            request_id="req-gb01-retry-after-route",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result == {
        "command_name": "RetryGeneration",
        "command_result": {
            "commandId": "cmd-gb01-retry-after-route",
            "status": "completed",
        },
        "conversation_id": CONVERSATION_ID,
    }
    assert len(calls) == 1
    assert calls[0].job_id == first.generation_job_id
    assert calls[0].attempt_id == expected_attempt_id
    attempts = chat.read_generation_attempts(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=first.generation_job_id,
    )
    assert [
        (attempt.generation_attempt_id, attempt.attempt_number, attempt.retry_of_attempt_id)
        for attempt in attempts
    ] == [
        (original_attempt_id, 1, None),
        (expected_attempt_id, 2, original_attempt_id),
    ]
    outcomes = chat.read_generation_attempt_outcomes(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=first.generation_job_id,
    )
    assert [
        (outcome.generation_attempt_id, outcome.terminal_state, outcome.retryable)
        for outcome in outcomes
    ] == [
        (original_attempt_id, "failed", True),
        (expected_attempt_id, "succeeded", False),
    ]
    updated_status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=first.generation_job_id,
    )
    assert updated_status is not None
    assert updated_status.state == "succeeded"
    assert updated_status.current_attempt_id == expected_attempt_id
    # retry open, started, one text delta and the terminal event: one advance each.
    assert updated_status.version == version_before_retry + 4
    assert updated_status.result_message_id is not None
    parts = chat.read_message_parts(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        message_id=updated_status.result_message_id,
    )
    assert [dict(part.payload) for part in parts] == [{"text": "retried answer"}]
    events = chat.read_generation_events(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=first.generation_job_id,
    )
    # The successor attempt's delta is durable in its own right, and ordered before
    # the terminal event that ends the attempt.
    assert [(event.event_type, event.generation_attempt_id) for event in events] == [
        ("chat.generation.queued", None),
        ("chat.generation.failed", original_attempt_id),
        ("chat.generation.started", expected_attempt_id),
        ("chat.generation.text_appended", expected_attempt_id),
        ("chat.generation.succeeded", expected_attempt_id),
    ]
    assert [event.generation_event_sequence for event in events] == [1, 2, 3, 4, 5]
    # The text event takes a sequence of its own, so the terminal event that follows
    # it sits one further along than it would have without it -- and the successor
    # attempt's whole stream stays contiguous across the retry.
    assert events[-1].generation_event_sequence == 5
    retried_job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=first.generation_job_id,
    )
    assert retried_job is not None
    # `last_event_sequence` on the job row is deliberately NOT 5. 0029 never reopens a
    # terminal job, so the row has been frozen at the first attempt's failure since
    # sequence 2; the status projection is the live authority across a retry, and it
    # is the one that moved. The text append respects that boundary exactly as the
    # terminal append does -- neither writes the frozen row.
    assert retried_job.state == "failed"
    assert retried_job.last_event_sequence == 2
    # The wire carried a `providerEventId`, so the payload carries it -- and still
    # nothing else. `chunkOrdinal` restarts at zero for the successor attempt.
    assert dict(events[3].payload) == {
        "providerEventType": "text-delta",
        "providerEventId": "provider-retry-delta-1",
        "chunkOrdinal": 0,
    }
    assert events[3].provider_event_id == "provider-retry-delta-1"
    assert events[3].result_message_id is None
    assert "retried answer" not in str(
        seeded.connection.execute(
            "SELECT payload_json FROM omnivia_chat_generation_events "
            "WHERE workspace_id = ? AND generation_job_id = ?",
            (WORKSPACE_ID, first.generation_job_id),
        ).fetchall()
    )
    assert [
        (chunk.generation_attempt_id, chunk.chunk_ordinal, chunk.text_content)
        for chunk in chat.read_generation_text_chunks(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id=first.generation_job_id,
        )
    ] == [(expected_attempt_id, 0, "retried answer")]
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def _run_status(holder: m1.Owned) -> tuple[str, bool]:
    row = holder.connection.execute(
        "SELECT run_status, terminal_at_us IS NOT NULL FROM omnivia_runtime_run_summaries"
    ).fetchone()
    return str(row[0]), bool(row[1])


def test_a_retryable_failure_keeps_the_run_open_and_a_successful_retry_ends_it(
    seeded: m1.Owned,
) -> None:
    """D2: the Run ends when the GENERATION ends, and a retryable failure is not that.

    The retry reuses the same job and so the same Run. Ending that Run `failed` at the
    retryable attempt left it terminal for good, reading `failed` beside a generation the
    retry then finished `succeeded`.
    """
    first = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (),
        _executor_config(connection_id=""),
        "cmd-run-retryable",
    )
    assert first is not None
    assert _run_status(seeded) == ("running", False)

    clock = FakeClock(wall=WALL)
    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=clock,
        invoke=lambda request: _stream(request, ("retried answer",)),
        config=_executor_config(),
    )
    response = _dispatcher(seeded, execute_generation=executor.execute).dispatch(
        _request(
            _retry_generation_command(
                command_id="cmd-run-retry", job_id=first.generation_job_id
            ),
            command_name="RetryGeneration",
            idempotency_key="idem-run-retry",
            request_id="req-run-retry",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=first.generation_job_id,
    )
    assert status is not None and status.state == "succeeded"
    assert _run_status(seeded) == ("succeeded", True)
    # One Run across the attempt chain, and exactly one terminal fact on it.
    assert [
        str(row[0])
        for row in seeded.connection.execute(
            "SELECT event_kind FROM omnivia_runtime_events ORDER BY sequence"
        )
    ] == ["run_admitted", "run_started", "run_succeeded"]


def test_a_running_retry_attempt_can_be_stopped(seeded: m1.Owned) -> None:
    """A retry runs under a job row 0029 froze at `failed`; Stop must still reach it.

    StopGeneration required that row to read `running`, so no retry -- one whose execution
    never happened after the commit, or one still streaming -- could be stopped, and its
    status read `running` with nothing that could end it.
    """
    first = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (),
        _executor_config(connection_id=""),
        "cmd-stop-retry",
    )
    assert first is not None
    job_id = first.generation_job_id
    events_before = len(
        chat.read_generation_events(
            seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
        )
    )
    retried = _dispatcher(seeded, execute_generation=lambda **_fields: None).dispatch(
        _request(
            _retry_generation_command(command_id="cmd-stop-retry-retry", job_id=job_id),
            command_name="RetryGeneration",
            idempotency_key="idem-stop-retry-retry",
            request_id="req-stop-retry-retry",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(retried, SuccessResponseEnvelope), retried
    retry_attempt_id = retry_generation_attempt_id("cmd-stop-retry-retry", job_id)

    def stop(command_id: str) -> Any:
        return _dispatcher(seeded).dispatch(
            _request(
                _stop_generation_command(command_id=command_id, job_id=job_id),
                command_name="StopGeneration",
                idempotency_key=f"idem-{command_id}",
                request_id=f"req-{command_id}",
                expected_sequence=SEEDED_SEQUENCE + 1,
            )
        )

    response = stop("cmd-stop-retry-stop")

    assert isinstance(response, SuccessResponseEnvelope), response
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    assert (status.state, status.current_attempt_id, status.sanitized_error_code) == (
        "cancelled", retry_attempt_id, "cancelled",
    )
    assert status.finished_at_us is not None
    # The job row stays where 0029 froze it; the stop names the retry, not attempt one.
    job = chat.read_generation_job(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert job is not None and job.state == "failed"
    events = chat.read_generation_events(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert [
        (event.event_type, event.generation_attempt_id, event.generation_event_sequence)
        for event in events[events_before:]
    ] == [("chat.generation.cancelled", retry_attempt_id, events_before + 1)]
    assert [
        (outcome.generation_attempt_id, outcome.terminal_state)
        for outcome in chat.read_generation_attempt_outcomes(
            seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
        )
    ][-1] == (retry_attempt_id, "cancelled")
    retry = chat.read_generation_attempt(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_attempt_id=retry_attempt_id
    )
    assert retry is not None and (retry.state, retry.ended_at_us is not None) == (
        "cancelled", True,
    )
    assert _run_status(seeded) == ("cancelled", True)
    # Stopped once: a second stop finds nothing running.
    again = stop("cmd-stop-retry-stop-again")
    assert isinstance(again, ErrorResponseEnvelope) and again.error.code == "conflict"


def test_a_retryable_failure_nobody_retries_can_be_stopped_and_its_run_ends(
    seeded: m1.Owned,
) -> None:
    """The Run stays open across a retryable failure, so something must be able to end it.

    Only RetryGeneration moved a `retryable` generation, and StopGeneration refused one, so
    a failure the user did not retry left its Run active for ever -- published as live
    work, and under the pilot's one execution slot, holding it for good.
    """
    first = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (),
        _executor_config(connection_id=""),
        "cmd-stop-retryable",
    )
    assert first is not None
    job_id = first.generation_job_id
    failed_attempt_id = first.current_attempt_id
    assert _run_status(seeded) == ("running", False)
    events_before = chat.read_generation_events(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )

    def command(name: str, command_id: str, body: Mapping[str, Any]) -> Any:
        return _dispatcher(seeded).dispatch(
            _request(
                body,
                command_name=name,
                idempotency_key=f"idem-{command_id}",
                request_id=f"req-{command_id}",
                expected_sequence=SEEDED_SEQUENCE + 1,
            )
        )

    response = command(
        "StopGeneration", "cmd-stop-retryable-stop",
        _stop_generation_command(command_id="cmd-stop-retryable-stop", job_id=job_id),
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    assert (status.state, status.current_attempt_id, status.sanitized_error_code) == (
        "cancelled", failed_attempt_id, "cancelled",
    )
    assert status.finished_at_us is not None
    assert _run_status(seeded) == ("cancelled", True)
    assert seeded.connection.execute(
        "SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", (job_id,)
    ).fetchone() == ("cancelled",)
    # The attempt's own history is not rewritten: it failed, and it said so once.
    assert chat.read_generation_events(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    ) == events_before
    assert [
        (outcome.terminal_state, outcome.retryable)
        for outcome in chat.read_generation_attempt_outcomes(
            seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
        )
    ] == [("failed", True)]
    # Ended: neither a retry nor a second stop can move it.
    for name, command_id, body in (
        ("RetryGeneration", "cmd-stop-retryable-retry",
         _retry_generation_command(command_id="cmd-stop-retryable-retry", job_id=job_id)),
        ("StopGeneration", "cmd-stop-retryable-again",
         _stop_generation_command(command_id="cmd-stop-retryable-again", job_id=job_id)),
    ):
        refused = command(name, command_id, body)
        assert isinstance(refused, ErrorResponseEnvelope), refused
        assert refused.error.code == "conflict"


def _workflow_request(
    holder: m1.Owned,
    operation: str,
    payload: Mapping[str, Any],
    request_id: str,
    *,
    idempotency_key: str | None,
) -> Any:
    served = build_workflow_application_dispatcher(
        service=holder,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=FakeClock(wall=WALL),
        allocate_identifier=lambda prefix: f"{prefix}-{request_id}",
        resolve_release=None,
        wait_policy=None,
    )
    return served.dispatch(
        s0.envelope_for(
            get_operation_metadata(operation),
            operation_input=dict(payload),
            request_id=request_id,
            correlation_id=f"cor-{request_id}",
            trace_id=f"trc-{request_id}",
            idempotency_key=idempotency_key,
            purpose=WORKFLOW_FAMILY_PURPOSES[operation],
            workspace_id=WORKSPACE_ID,
        )
    )


def _every_row_count(holder: m1.Owned) -> dict[str, int]:
    return {
        str(row[0]): m1.count(holder.connection, str(row[0]))
        for row in holder.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _chat_run_id(holder: m1.Owned, job_id: str) -> str:
    row = holder.connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs WHERE job_id = ?", (job_id,)
    ).fetchone()
    assert row is not None
    return str(row[0])


def test_workflow_control_refuses_a_chat_run_and_writes_nothing(seeded: m1.Owned) -> None:
    """The chat executor owns a chat Run's execution; `workflow.control` does not.

    A cancel here was accepted and settled -- the Run and its job read `cancelled` -- while
    the executor, which never reads the stop ledger, dispatched the next Retry anyway. It is
    refused as the Run's carrying job is in `job.*`: `not_found`, before any write. Inspect
    still reads the Run, whose status Core keeps true.

    The message is the run-level refusal, not the wait lookup's own `not_found` ("this run
    holds no such durable wait"), which `wait-none` would also draw without the gate.
    """
    first = _run_executor(
        seeded, FakeClock(wall=WALL), lambda _request: (),
        _executor_config(connection_id=""), "cmd-wf-control",
    )
    assert first is not None
    run_id = _chat_run_id(seeded, first.generation_job_id)
    before = _every_row_count(seeded)

    for action, payload in (
        ("cancel", {"run_id": run_id, "action": "cancel"}),
        ("resolve", {
            "run_id": run_id, "action": "resolve_wait", "wait_id": "wait-none",
            "resolution": "approved",
        }),
    ):
        refused = _workflow_request(
            seeded, WORKFLOW_CONTROL_OPERATION, payload, f"req-wf-{action}",
            idempotency_key=f"idem-wf-{action}",
        )
        assert isinstance(refused, ErrorResponseEnvelope), refused
        assert (refused.error.code, refused.error.message) == (
            "not_found", "the requested workflow run was not found"
        )

    assert _every_row_count(seeded) == before
    assert _run_status(seeded) == ("running", False)
    inspected = _workflow_request(
        seeded, WORKFLOW_INSPECT_OPERATION, {"run_id": run_id}, "req-wf-inspect",
        idempotency_key=None,
    )
    assert isinstance(inspected, SuccessResponseEnvelope), inspected
    assert inspected.result["run"]["run_status"] == "running"


def test_a_replayed_chat_run_cancel_from_before_the_gate_answers_its_stored_outcome(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A replay is the seam's to answer, from the outcome it stored.

    A cancel a build before 61722ca2 accepted, replayed under its key after the upgrade
    (its response lost, say), answered `not_found`: the chat-kind refusal ran before the
    seam that answers a replay without running the mutation. A new request is still
    refused, and writes nothing.
    """
    first = _run_executor(
        seeded, FakeClock(wall=WALL), lambda _request: (),
        _executor_config(connection_id=""), "cmd-wf-replay",
    )
    assert first is not None
    payload = {"run_id": _chat_run_id(seeded, first.generation_job_id), "action": "cancel"}

    def cancel(key: str) -> Any:
        return _workflow_request(
            seeded, WORKFLOW_CONTROL_OPERATION, payload, f"req-{key}", idempotency_key=key
        )

    with monkeypatch.context() as patch:  # the build before 61722ca2 served chat Runs
        patch.setattr(WorkflowHandlers, "_controllable_view", WorkflowHandlers._view)
        accepted = cancel("idem-wf-replay")
    assert isinstance(accepted, SuccessResponseEnvelope), accepted
    assert accepted.result["disposition"] == "cancellation_accepted"

    replayed = cancel("idem-wf-replay")

    assert isinstance(replayed, SuccessResponseEnvelope), replayed
    assert replayed.result == accepted.result
    before = _every_row_count(seeded)
    refused = cancel("idem-wf-replay-new")
    assert isinstance(refused, ErrorResponseEnvelope), refused
    assert (refused.error.code, refused.error.message) == (
        "not_found", "the requested workflow run was not found"
    )
    assert _every_row_count(seeded) == before


def _seed_unresolved_effect(holder: m1.Owned, run_id: str, audit_ref: str) -> None:
    """One effect of this Run whose only answer is `unknown`, as a workflow Run's can be.

    Seeded, because Core gives a chat Run no step, attempt or capability grant, so no
    effect and so no stop obligation. No Core writer declares an effect today at all.
    """
    at_us = BASE_US + 1_000_000
    with runtime_writer(
        holder.connection, holder.identity,
        workspace_id=WORKSPACE_ID, fencing_generation=holder.generation,
    ) as writer:
        writer.append_run_step(
            run_id=run_id, run_step_id="step-unresolved", ordinal=1, step_kind="plan",
            created_at_us=at_us, status="running",
        )
        writer.start_attempt(
            attempt_id="att-unresolved", run_id=run_id, run_step_id="step-unresolved",
            attempt_number=1, started_at_us=at_us,
        )
        writer.append_policy_snapshot(r202.policy(
            run_id=run_id, pinned_at=WALL.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            audit_reference=audit_ref,
        ))
        writer.issue_capability_grant(
            r203.grant(run_id=run_id, granted_at=WALL.strftime("%Y-%m-%dT%H:%M:%SZ"))
        )
        for table, row in (
            (m23.INTENTS, m23.intent_row(
                run_id=run_id, run_step_id="step-unresolved", attempt_id="att-unresolved",
                capability_grant_id=r203.GRANT_ID, declared_at_us=at_us,
            )),
            (m23.SETTLEMENTS, m23.settlement_row(
                run_id=run_id, outcome="unknown", effect_receipt_id=None,
                reason="provider_unreachable", settled_at_us=at_us, audit_ref=audit_ref,
            )),
        ):
            holder.connection.execute(
                f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                tuple(row.values()),
            )


@pytest.mark.parametrize("ended_by", ["settled-stop", "unsettled-stop", "legacy-failed-run"])
def test_a_retry_whose_run_admits_no_further_dispatch_never_reaches_the_provider(
    seeded: m1.Owned, ended_by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C05/T-0688: a Run that is terminal, or carries an unsettled stop, dispatches nothing.

    The chat executor checked only that a Run existed. Retry opens under the Run it
    continues, so a Run a stop had already ended still called the provider and its
    Generation succeeded beside a `cancelled` Run.

    `settled-stop` is what the old `workflow.control` cancel wrote for every chat Run: a
    chat Run has no effect obligation, so the cancel settled at once (the Run ends
    `cancelled`). `unsettled-stop` is the one unsettled stop the ledger admits:
    `cancellation_pending_reconciliation`, the intent plus an observation naming an open
    obligation, written here by that old cancel itself. Core never wrote it for a chat
    Run -- the effect behind it is seeded -- so this case holds the executor to the
    scheduler's rule rather than modelling a chat Run Core produced.

    `legacy-failed-run` is the shape a build between c6c38a06 and 9cbf8bc2 left: the Run
    ended `failed` at a retryable failure, the Generation still `retryable`. Its Retry is
    refused the same way, as the unadmitted legacy shape is: dispatching it would end the
    Generation `succeeded` beside a `failed` Run, which RunProjection forbids ("terminal at
    the settlement that ends the Generation"). Regenerate is the way on.
    """
    first = _run_executor(
        seeded, FakeClock(wall=WALL), lambda _request: (),
        _executor_config(connection_id=""), "cmd-run-stopped",
    )
    assert first is not None
    job_id = first.generation_job_id
    run_id = _chat_run_id(seeded, job_id)
    (audit_ref,) = seeded.connection.execute(
        "SELECT audit_ref FROM omnivia_job_application_metadata WHERE job_id = ?", (job_id,)
    ).fetchone()
    if ended_by == "legacy-failed-run":
        with fenced_transaction(
            seeded.connection, seeded.identity,
            workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation,
        ):
            assert record_run_terminal(
                seeded.connection, workspace_id=WORKSPACE_ID, run_id=run_id,
                attempt_id=first.current_attempt_id, terminal_state="failed",
                now_us=BASE_US + 2_000_000,
            )
    elif ended_by == "settled-stop":
        with runtime_stop_writer(
            seeded.connection, seeded.identity,
            workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation,
        ) as writer:
            writer.stop_run(
                RunStopRequest(
                    stop_request_id="stop-run-stopped",
                    run_id=run_id,
                    requested_at_us=BASE_US + 2_000_000,
                    requested_by=PRINCIPAL,
                    reason="operator.cancelled",
                    audit_ref=str(audit_ref),
                ),
                runtime_event_id="runtime-event-run-stopped",
                occurred_at_us=BASE_US + 2_000_000,
                completed_at_us=BASE_US + 2_000_000,
            )
    else:
        _seed_unresolved_effect(seeded, run_id, str(audit_ref))
        with monkeypatch.context() as patch:  # the build before 61722ca2 served chat Runs
            patch.setattr(WorkflowHandlers, "_controllable_view", WorkflowHandlers._view)
            pending = _workflow_request(
                seeded, WORKFLOW_CONTROL_OPERATION, {"run_id": run_id, "action": "cancel"},
                "req-run-stopped-cancel", idempotency_key="idem-run-stopped-cancel",
            )
        assert isinstance(pending, SuccessResponseEnvelope), pending
        assert pending.result["disposition"] == "cancellation_pending_reconciliation"
        # Not the corrupt intent-only shape: review reads this stop.
        reviewed = _workflow_request(
            seeded, WORKFLOW_REVIEW_OPERATION, {"run_id": run_id}, "req-run-stopped-review",
            idempotency_key=None,
        )
        assert isinstance(reviewed, SuccessResponseEnvelope), reviewed
    run_before = _run_status(seeded)
    assert run_before == {
        "settled-stop": ("cancelled", True),
        "unsettled-stop": ("uncertain", False),
        "legacy-failed-run": ("failed", True),
    }[ended_by]

    invoked: list[str] = []

    def provider(request: Any) -> Iterator[Any]:
        invoked.append(request.invocation_id)
        yield from _stream(request, ("answer after the stop",))

    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=provider,
        config=_executor_config(),
    )
    retried = _dispatcher(seeded, execute_generation=executor.execute).dispatch(
        _request(
            _retry_generation_command(command_id="cmd-run-stopped-retry", job_id=job_id),
            command_name="RetryGeneration",
            idempotency_key="idem-run-stopped-retry",
            request_id="req-run-stopped-retry",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(retried, SuccessResponseEnvelope), retried
    assert invoked == []
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    assert (status.state, status.current_attempt_id, status.sanitized_error_code) == (
        "failed", retry_generation_attempt_id("cmd-run-stopped-retry", job_id),
        "invalid-request",
    )
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_messages WHERE generation_job_id = ?", (job_id,)
    ).fetchone() == (0,)
    # The refusal leaves the Run where it found it: a terminal Run keeps its end, and an
    # `uncertain` Run stays under its stop, which only the stop ledger may settle.
    assert _run_status(seeded) == run_before


def test_a_streaming_retry_can_be_stopped_after_it_appended_its_own_events(
    seeded: m1.Owned,
) -> None:
    """The stop's event takes the stream's next position, not the frozen job row's.

    A retry runs under a job row 0029 froze at attempt one's last event, while the retry
    appends its own `started` and text events after it. A stop placed at that row's
    `last_event_sequence + 1` collides with the retry's first event once it has streamed,
    and the retry then settled `failed` instead of `cancelled`.
    """
    first = _run_executor(
        seeded, FakeClock(wall=WALL), lambda _request: (),
        _executor_config(connection_id=""), "cmd-stop-stream",
    )
    assert first is not None
    job_id = first.generation_job_id
    frozen_last_sequence = first.last_event_sequence
    retry_attempt_id = retry_generation_attempt_id("cmd-stop-stream-retry", job_id)
    stopped: list[Any] = []

    def provider(request: Any) -> Iterator[Any]:
        for index, event in enumerate(_stream(request, ("a", "b", "c"))):
            if index == 2 and not stopped:
                stopped.append(
                    _dispatcher(seeded).dispatch(
                        _request(
                            _stop_generation_command(
                                command_id="cmd-stop-stream-stop", job_id=job_id
                            ),
                            command_name="StopGeneration",
                            idempotency_key="idem-cmd-stop-stream-stop",
                            request_id="req-cmd-stop-stream-stop",
                            expected_sequence=SEEDED_SEQUENCE + 1,
                        )
                    )
                )
            yield event

    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=provider,
        config=_executor_config(),
    )
    # The executor meets the stop at its next append and stops there, by raising.
    with contextlib.suppress(GenerationTerminal):
        _dispatcher(seeded, execute_generation=executor.execute).dispatch(
            _request(
                _retry_generation_command(command_id="cmd-stop-stream-retry", job_id=job_id),
                command_name="RetryGeneration",
                idempotency_key="idem-stop-stream-retry",
                request_id="req-stop-stream-retry",
                expected_sequence=SEEDED_SEQUENCE + 1,
            )
        )

    assert len(stopped) == 1 and isinstance(stopped[0], SuccessResponseEnvelope), stopped
    events = chat.read_generation_events(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    retry_events = [
        (event.event_type, event.generation_event_sequence)
        for event in events
        if event.generation_attempt_id == retry_attempt_id
    ]
    # The retry streamed past the frozen row before the stop landed.
    assert [kind for kind, _sequence in retry_events[:-1]] == [
        "chat.generation.started", "chat.generation.text_appended",
    ]
    assert retry_events[0][1] == frozen_last_sequence + 1
    assert retry_events[-1] == (
        "chat.generation.cancelled", retry_events[-2][1] + 1,
    )
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    assert (status.state, status.current_attempt_id) == ("cancelled", retry_attempt_id)
    assert _run_status(seeded) == ("cancelled", True)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_messages WHERE generation_job_id = ?", (job_id,)
    ).fetchone() == (0,)


def test_a_retrys_tool_call_states_are_published_on_the_job_stream(seeded: m1.Owned) -> None:
    """A recorded tool-call state is a published one, on a retry as on attempt one.

    The publisher asked "has this JOB ended?", so a retry -- whose stream already holds
    attempt one's `failed` -- recorded its call's states and published none. Behind that,
    it took the frozen job row's `last_event_sequence + 1`, a position the retry's own
    `started` event already holds.
    """
    first = _run_executor(
        seeded, FakeClock(wall=WALL), lambda _request: (),
        _executor_config(connection_id=""), "cmd-tool-retry",
    )
    assert first is not None
    job_id = first.generation_job_id
    retry_attempt_id = retry_generation_attempt_id("cmd-tool-retry-retry", job_id)

    def provider(request: Any) -> Iterator[Any]:
        streamed = list(_stream(request, ("hello",)))
        tool_call = {
            **streamed[0], "ordinal": 2, "eventType": "tool-call", "toolCallId": "call-1",
            "stepId": "provider-step-1", "toolName": "read_file", "input": {"path": "a"},
        }
        yield from (*streamed[:2], tool_call, {**streamed[2], "ordinal": 3})

    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=provider,
        config=_executor_config(),
    )
    retried = _dispatcher(seeded, execute_generation=executor.execute).dispatch(
        _request(
            _retry_generation_command(command_id="cmd-tool-retry-retry", job_id=job_id),
            command_name="RetryGeneration",
            idempotency_key="idem-tool-retry-retry",
            request_id="req-tool-retry-retry",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(retried, SuccessResponseEnvelope), retried
    (tool_call_id,) = (
        str(row[0])
        for row in seeded.connection.execute(
            "SELECT tool_call_id FROM omnivia_chat_tool_calls WHERE generation_attempt_id = ?",
            (retry_attempt_id,),
        )
    )
    recorded = [
        (event.lifecycle_sequence, event.state)
        for event in chat.read_chat_tool_lifecycle(
            seeded.connection, workspace_id=WORKSPACE_ID, tool_call_id=tool_call_id
        )
    ]
    assert recorded, "the retry recorded no tool-call state"
    events = chat.read_generation_events(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert [event.generation_event_sequence for event in events] == list(
        range(1, len(events) + 1)
    )
    published = [
        (dict(event.payload)["lifecycleSequence"], dict(event.payload)["state"])
        for event in events
        if event.event_type == "chat.tool_call.state_changed"
        and dict(event.payload)["toolCallId"] == tool_call_id
    ]
    assert published == recorded
    assert events[-1].event_type == "chat.generation.succeeded"
    assert events[-1].generation_attempt_id == retry_attempt_id
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    assert (status.state, status.current_attempt_id) == ("succeeded", retry_attempt_id)
    assert _run_status(seeded) == ("succeeded", True)
    # The job row stays where 0029 froze it at attempt one.
    job = chat.read_generation_job(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert job is not None
    assert (job.state, job.last_event_sequence) == ("failed", first.last_event_sequence)


def test_a_retrys_message_carries_none_of_the_failed_attempts_tool_calls(
    seeded: m1.Owned,
) -> None:
    """A Retry's answer is its own attempt's: no part for a call the failed attempt made.

    The Message read its tool calls and reasoning summaries by JOB while its text is this
    attempt's, so a retry that only wrote text stated attempt one's denied `read_file` and
    attempt one's reasoning summary as part of its answer.
    """

    def first_provider(request: Any) -> Iterator[Any]:
        started = next(_stream(request, ()))
        yield started
        yield {
            **started, "ordinal": 1, "eventType": "reasoning-summary", "partId": "summary-1",
            "stepId": "provider-step-1", "summary": "attempt one's reasoning",
        }
        yield {
            **started, "ordinal": 2, "eventType": "tool-call", "toolCallId": "call-1",
            "stepId": "provider-step-1", "toolName": "read_file", "input": {"path": "a"},
        }
        raise ProviderRouteUnavailable("the connection dropped mid-stream")

    first = _run_executor(
        seeded, FakeClock(wall=WALL), first_provider, _executor_config(), "cmd-tool-leak"
    )
    assert first is not None
    job_id = first.generation_job_id
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None and status.state == "retryable"
    ((first_call_state,),) = seeded.connection.execute(
        "SELECT state FROM omnivia_chat_tool_calls WHERE generation_attempt_id = ?",
        (first.current_attempt_id,),
    ).fetchall()
    assert first_call_state == "denied"
    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=lambda request: _stream(request, ("fresh answer",)),
        config=_executor_config(),
    )
    retried = _dispatcher(seeded, execute_generation=executor.execute).dispatch(
        _request(
            _retry_generation_command(command_id="cmd-tool-leak-retry", job_id=job_id),
            command_name="RetryGeneration",
            idempotency_key="idem-tool-leak-retry",
            request_id="req-tool-leak-retry",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(retried, SuccessResponseEnvelope), retried
    ((message_id,),) = seeded.connection.execute(
        "SELECT message_id FROM omnivia_chat_messages WHERE generation_job_id = ?", (job_id,)
    ).fetchall()
    parts = chat.read_message_parts(
        seeded.connection, workspace_id=WORKSPACE_ID, message_id=message_id
    )
    assert [(part.part_type, dict(part.payload)) for part in parts] == [
        ("text", {"text": "fresh answer"})
    ]


def _retried(
    seeded: m1.Owned, job_id: str, invoke: Any, name: str
) -> tuple[str, list[tuple[str, Any]]]:
    """Retry `job_id` with `invoke`: the job's settled state and its Message's parts."""
    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=invoke,
        config=_executor_config(),
    )
    retried = _dispatcher(seeded, execute_generation=executor.execute).dispatch(
        _request(
            _retry_generation_command(command_id=f"{name}-retry", job_id=job_id),
            command_name="RetryGeneration",
            idempotency_key=f"idem-{name}-retry",
            request_id=f"req-{name}-retry",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(retried, SuccessResponseEnvelope), retried
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    # The job row stays where 0029 froze it at attempt one.
    job = chat.read_generation_job(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert job is not None and job.state == "failed"
    messages = seeded.connection.execute(
        "SELECT message_id FROM omnivia_chat_messages WHERE generation_job_id = ?", (job_id,)
    ).fetchall()
    parts = [
        (part.part_type, part.payload.get("text") or part.payload.get("detail") or dict(part.payload))
        for (message_id,) in messages
        for part in chat.read_message_parts(
            seeded.connection, workspace_id=WORKSPACE_ID, message_id=message_id
        )
    ]
    return status.state, parts


def _summaries_then_drop(*summaries: str) -> Any:
    def provider(request: Any) -> Iterator[Any]:
        started = next(_stream(request, ()))
        yield started
        for ordinal, summary in enumerate(summaries, start=1):
            yield {
                **started, "ordinal": ordinal, "eventType": "reasoning-summary",
                "partId": f"summary-{ordinal}", "stepId": "provider-step-1", "summary": summary,
            }
        raise ProviderRouteUnavailable("the connection dropped mid-stream")

    return provider


def _summary_then_text(summary: str, text: str) -> Any:
    def provider(request: Any) -> Iterator[Any]:
        started = next(_stream(request, ()))
        yield started
        yield {
            **started, "ordinal": 1, "eventType": "reasoning-summary", "partId": "summary-1",
            "stepId": "provider-step-1", "summary": summary,
        }
        yield {
            **started, "ordinal": 2, "eventType": "text-delta", "partId": "provider-part-1",
            "stepId": "provider-step-1", "delta": text,
        }
        yield {**started, "ordinal": 3, "eventType": "finish", "finishReason": "stop"}

    return provider


def test_a_retry_may_stream_a_reasoning_summary_of_its_own(seeded: m1.Owned) -> None:
    """The summary appender restated the job row 0029 froze at `failed`, without a code.

    The CHECK refused that write, so a retry whose provider streamed any reasoning summary
    failed as `malformed-response`, no longer retryable.
    """
    first = _run_executor(
        seeded, FakeClock(wall=WALL), _summaries_then_drop("attempt one's reasoning"),
        _executor_config(), "cmd-retry-summary",
    )
    assert first is not None

    state, parts = _retried(
        seeded, first.generation_job_id, _summary_then_text("retry thought", "fresh answer"),
        "cmd-retry-summary",
    )

    assert state == "succeeded"
    assert parts == [("reasoning.summary", "retry thought"), ("text", "fresh answer")]


def test_a_retrys_summary_bound_does_not_count_the_attempt_it_replaced(
    seeded: m1.Owned,
) -> None:
    """The combined-summary bound is the Message's, and a Retry's Message is its own.

    Attempt one's three full summaries leave less room than one more full summary, so a
    bound counted over the whole job refused the retry's first summary.
    """
    full = 65_536
    first = _run_executor(
        seeded, FakeClock(wall=WALL), _summaries_then_drop("a" * full, "b" * full, "c" * full),
        _executor_config(), "cmd-retry-bound",
    )
    assert first is not None

    state, parts = _retried(
        seeded, first.generation_job_id, _summary_then_text("d" * full, "fresh answer"),
        "cmd-retry-bound",
    )

    assert state == "succeeded"
    assert parts == [("reasoning.summary", "d" * full), ("text", "fresh answer")]


def test_a_retry_may_stream_a_structured_output(seeded: m1.Owned) -> None:
    """The structured-output appender restated the frozen `failed` job row as well."""

    def first_provider(request: Any) -> Iterator[Any]:
        yield next(_stream(request, ()))
        raise ProviderRouteUnavailable("the connection dropped mid-stream")

    first_executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=first_provider,
        config=_executor_config(),
    )
    dispatcher = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=FakeClock(wall=WALL),
        execute_generation=first_executor.execute_submission,
    )
    command = _submit_command(
        command_id="cmd-retry-table",
        editable_parts=(
            {"type": "text", "payload": {"text": "Compare the routes"}},
            {
                "type": "response.format",
                "visibility": "internal",
                "payload": {"schemaRef": DATA_TABLE_RESPONSE_SCHEMA_REF},
            },
        ),
    )
    assert isinstance(dispatcher.dispatch(_request(command)), SuccessResponseEnvelope)
    table = {"cols": ["Provider", "Model"], "rows": [["OpenAI", "gpt-5"]]}

    def retry_provider(request: Any) -> Iterator[Any]:
        started = next(_stream(request, ()))
        yield started
        yield {
            **started, "ordinal": 1, "eventType": "structured-output",
            "schemaRef": DATA_TABLE_RESPONSE_SCHEMA_REF, "output": table,
        }
        yield {**started, "ordinal": 2, "eventType": "finish", "finishReason": "stop"}

    state, parts = _retried(seeded, "cmd-retry-table.gen", retry_provider, "cmd-retry-table")

    assert state == "succeeded"
    assert parts == [(RICH_PROSE_PART_TYPE, {"blocks": [{"kind": "table", **table}]})]


def test_a_run_stays_open_through_retryable_failures_and_a_final_one_ends_it_failed_once(
    seeded: m1.Owned,
) -> None:
    """Retryable failures leave the Run open however often the user retries.

    Core has no chat retry budget: the Run ends at a failure that ends the Generation.
    """
    first = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (),
        _executor_config(connection_id=""),
        "cmd-run-final",
    )
    assert first is not None

    def retry(name: str, executor: ChatGenerationExecutor) -> str:
        response = _dispatcher(seeded, execute_generation=executor.execute).dispatch(
            _request(
                _retry_generation_command(command_id=name, job_id=first.generation_job_id),
                command_name="RetryGeneration",
                idempotency_key=f"idem-{name}",
                request_id=f"req-{name}",
                expected_sequence=SEEDED_SEQUENCE + 1,
            )
        )
        assert isinstance(response, SuccessResponseEnvelope), response
        status = chat.read_generation_job_status_projection(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id=first.generation_job_id,
        )
        assert status is not None
        assert status.sanitized_error_code == "provider-unavailable"
        return status.state

    def executor(config: GenerationExecutorConfig, invoke: Any) -> ChatGenerationExecutor:
        return ChatGenerationExecutor(
            connection=seeded.connection,
            identity=seeded.identity,
            fencing_generation=seeded.generation,
            workspace_id=WORKSPACE_ID,
            clock=FakeClock(wall=WALL),
            invoke=invoke,
            config=config,
        )

    def projected() -> tuple[str, bool]:
        [projection], _ = chat_snapshot._run_projections(
            seeded.connection,
            chat_snapshot._SnapshotQuery(
                workspace_id=WORKSPACE_ID,
                conversation_id=CONVERSATION_ID,
                actor_id="actor",
                device_id="device",
            ),
            [first.generation_job_id],
        )
        return projection["displayState"], projection["terminal"]

    unreachable = executor(_executor_config(connection_id=""), lambda _request: ())
    assert retry("cmd-run-final-1", unreachable) == "retryable"
    assert _run_status(seeded) == ("running", False)
    assert projected() == ("running", False)

    def final(request: Any) -> Any:
        start = next(iter(_stream(request, (), finish=False)))
        yield start
        yield {
            **{
                key: start[key]
                for key in ("invocationId", "attemptId", "schemaVersion", "occurredAt", "receivedAt")
            },
            "ordinal": 1,
            "eventType": "error",
            "errorCode": "provider-unavailable",
            "safeMessage": "the provider could not answer",
            "retryable": False,
            "statusClass": "server_error",
        }

    assert retry("cmd-run-final-2", executor(_executor_config(), final)) == "failed"
    assert _run_status(seeded) == ("failed", True)
    assert projected() == ("failed", True)
    assert [
        str(row[0])
        for row in seeded.connection.execute(
            "SELECT event_kind FROM omnivia_runtime_events ORDER BY sequence"
        )
    ] == ["run_admitted", "run_started", "run_failed"]


def test_retry_generation_non_retryable_job_conflicts_without_writes(
    seeded: m1.Owned,
) -> None:
    job = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (_ for _ in ()).throw(RuntimeError("secret")),
        _executor_config(),
        "cmd-gb01-nonretryable",
    )
    assert job is not None
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _retry_generation_command(
                command_id="cmd-gb01-retry-nonretryable",
                job_id=job.generation_job_id,
            ),
            command_name="RetryGeneration",
            idempotency_key="idem-gb01-retry-nonretryable",
            request_id="req-gb01-retry-nonretryable",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_retry_generation_at_the_attempt_ceiling_conflicts_without_writes(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (),
        _executor_config(connection_id=""),
        "cmd-gb01-retry-ceiling-send",
    )
    assert job is not None
    # The one attempt already opened is the last one a ceiling of 1 admits.
    monkeypatch.setattr(chat_submit, "MAX_GENERATION_ATTEMPTS", 1)
    before = _every_row_count(seeded)
    status_before = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert status_before is not None
    assert status_before.state == "retryable"

    response = _dispatcher(seeded).dispatch(
        _request(
            _retry_generation_command(
                command_id="cmd-gb01-retry-ceiling",
                job_id=job.generation_job_id,
            ),
            command_name="RetryGeneration",
            idempotency_key="idem-gb01-retry-ceiling",
            request_id="req-gb01-retry-ceiling",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _every_row_count(seeded) == before
    assert (
        chat.read_generation_job_status_projection(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id=job.generation_job_id,
        )
        == status_before
    )


def test_retry_generation_refuses_before_writing_when_executor_is_absent(
    seeded: m1.Owned,
) -> None:
    job = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda _request: (),
        _executor_config(connection_id=""),
        "cmd-gb01-retry-without-executor",
    )
    assert job is not None
    before = _counts(seeded)

    response = _dispatcher(seeded, execute_generation=None).dispatch(
        _request(
            _retry_generation_command(
                command_id="cmd-gb01-retry-no-executor",
                job_id=job.generation_job_id,
            ),
            command_name="RetryGeneration",
            idempotency_key="idem-gb01-retry-no-executor",
            request_id="req-gb01-retry-no-executor",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "dependency_unavailable"
    assert _counts(seeded) == before


def _pre_admission_send(
    seeded: m1.Owned,
    monkeypatch: pytest.MonkeyPatch,
    command_id: str,
    *,
    execute_generation: Any = _UNSET,
) -> str:
    """A `SubmitMessage` committed by a build from before B2 admission (a0fb439f).

    The same command with the one write that build did not have -- the Run -- so what it
    leaves is what an upgraded workspace holds: claim, audit, queue row, job, and no Run.
    The patch ends with the send: everything after it is the upgraded build.
    """
    with monkeypatch.context() as old_build:
        old_build.setattr(chat_submit, "admit_chat_generation", lambda *_a, **_k: None)
        response = _dispatcher(seeded, execute_generation=execute_generation).dispatch(
            _request(
                _submit_command(command_id=command_id),
                idempotency_key=f"idem-{command_id}",
                request_id=f"req-{command_id}",
            )
        )
    assert isinstance(response, SuccessResponseEnvelope), response
    job_id = f"{command_id}.gen"
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_runtime_runs WHERE job_id = ?", (job_id,)
    ).fetchone() == (0,)
    return job_id


def _never_invoked(request: Any) -> Iterator[Any]:
    raise AssertionError("a generation nothing admitted must never reach the provider")


def test_a_job_queued_before_admission_is_refused_durably_and_its_queue_moves_on(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2 D2 upgrade path: the refusal settles the job instead of stalling the queue.

    It used to raise before the claim and write nothing, so the drain met the same row on
    every wake, the worker swallowed the error, and the conversation's queue never moved.
    """
    job_id = _pre_admission_send(seeded, monkeypatch, "cmd-pre-admission-queued")
    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=_never_invoked,
        config=_executor_config(),
    )

    assert executor.execute_next() == job_id
    # Settled, not stalled: the next drain finds nothing left to run.
    assert executor.execute_next() is None
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    assert (status.state, status.sanitized_error_code) == ("failed", "invalid-request")
    assert status.finished_at_us is not None
    assert [
        (attempt.state, attempt.ended_at_us is not None)
        for attempt in chat.read_generation_attempts(
            seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
        )
    ] == [("failed", True)]
    assert [
        (outcome.terminal_state, outcome.retryable)
        for outcome in chat.read_generation_attempt_outcomes(
            seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
        )
    ] == [("failed", False)]
    assert seeded.connection.execute(
        "SELECT state FROM omnivia_chat_queued_submissions WHERE idempotency_key = ?",
        ("cmd-pre-admission-queued",),
    ).fetchone() == ("submitted",)
    # No Run was invented for it, and no request or invocation exists.
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_runtime_runs"
    ).fetchone() == (0,)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_provider_invocations"
    ).fetchone() == (0,)


def test_a_retry_of_a_failure_from_before_admission_ends_failed_not_running(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B2 D2 upgrade path: RetryGeneration on a pre-admission failure ends in a real state.

    The retry opened an attempt and the status went `running`; the executor then refused
    without settling it, and StopGeneration refuses a job whose own row reads `failed` --
    so the generation read `running` for ever with nothing that could end it.
    """
    unreachable = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=_never_invoked,
        config=_executor_config(connection_id=""),
    )
    with monkeypatch.context() as old_build:
        # The old build ran it, too: no admission check, an unreachable route, retryable.
        old_build.setattr(
            ChatGenerationExecutor, "_execute_attempt",
            lambda self, **fields: self._run_attempt(**fields),
        )
        job_id = _pre_admission_send(
            seeded, monkeypatch, "cmd-pre-admission-retry",
            execute_generation=unreachable.execute,
        )
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None and status.state == "retryable"

    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=FakeClock(wall=WALL),
        invoke=_never_invoked,
        config=_executor_config(),
    )
    retry_command_id = "cmd-pre-admission-retry-after-upgrade"
    response = _dispatcher(seeded, execute_generation=executor.execute).dispatch(
        _request(
            _retry_generation_command(command_id=retry_command_id, job_id=job_id),
            command_name="RetryGeneration",
            idempotency_key="idem-pre-admission-retry-after-upgrade",
            request_id="req-pre-admission-retry-after-upgrade",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    retry_attempt_id = retry_generation_attempt_id(retry_command_id, job_id)
    status = chat.read_generation_job_status_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert status is not None
    assert (status.state, status.current_attempt_id, status.sanitized_error_code) == (
        "failed", retry_attempt_id, "invalid-request",
    )
    assert status.finished_at_us is not None
    retried = chat.read_generation_attempt(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_attempt_id=retry_attempt_id
    )
    assert retried is not None
    assert (retried.state, retried.ended_at_us is not None) == ("failed", True)
    assert seeded.connection.execute(
        "SELECT COUNT(*) FROM omnivia_runtime_runs"
    ).fetchone() == (0,)


def test_gb01_submit_replay_returns_stored_result_without_duplicate_rows(
    seeded: m1.Owned,
) -> None:
    dispatcher = _dispatcher(seeded)
    request = _request(_submit_command())
    first = dispatcher.dispatch(request)
    after_first = _counts(seeded)

    second = dispatcher.dispatch(request)

    assert isinstance(first, SuccessResponseEnvelope), first
    assert isinstance(second, SuccessResponseEnvelope), second
    assert second.result == first.result
    assert _counts(seeded) == {
        **after_first,
        s0.EXECUTIONS_TABLE: after_first[s0.EXECUTIONS_TABLE] + 1,
    }
    assert [
        event.outbox_cursor
        for event in chat.read_outbox_events_since(
            seeded.connection, workspace_id=WORKSPACE_ID, after_cursor=0
        )
    ] == [1]


def test_gb01_unsupported_chat_commands_keep_dependency_refusal(
    seeded: m1.Owned,
) -> None:
    """A name in the frozen registry with no resolver still refuses, and writes nothing.

    `RenameConversation` was this test's example until C10 gave it a resolver.
    Each C10 command that lands takes one more name off the unresolved list;
    when the last one does, this scenario stops existing and the test should
    go with it rather than be kept alive by a name picked to stay broken.
    `InvokeTool` is used here because it is excluded from the hosted bridge BY
    DESIGN, so it is the honest long-lived example.
    """
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            {"protocolVersion": PROTOCOL_VERSION, "commandId": "cmd-gb01-invoke-tool"},
            command_name="InvokeTool",
            idempotency_key="idem-gb01-invoke-tool",
            request_id="req-gb01-invoke-tool",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "dependency_unavailable"
    assert _counts(seeded) == before


def test_gb01_resolverless_wiring_still_refuses_submit_message(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    response = _dispatcher(seeded, resolve_command=None).dispatch(
        _request(
            _submit_command(command_id="cmd-gb01-no-resolver"),
            idempotency_key="idem-gb01-no-resolver",
            request_id="req-gb01-no-resolver",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "dependency_unavailable"
    assert _counts(seeded) == before


def test_submit_refuses_before_writing_when_generation_executor_is_absent(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)

    response = _dispatcher(seeded, execute_generation=None).dispatch(
        _request(
            _submit_command(command_id="cmd-gb01-no-executor"),
            idempotency_key="idem-gb01-no-executor",
            request_id="req-gb01-no-executor",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "dependency_unavailable"
    assert _counts(seeded) == before


def test_submit_runs_provider_and_materialises_assistant_message(
    seeded: m1.Owned,
) -> None:
    clock = FakeClock(wall=WALL)
    requests: list[Any] = []

    def provider(request: Any):
        requests.append(request)
        common = {
            "invocationId": request.invocation_id,
            "attemptId": f"{request.invocation_id}.transport-1",
            "schemaVersion": 1,
            "occurredAt": "2052-05-23T00:00:01Z",
            "receivedAt": "2052-05-23T00:00:01Z",
        }
        yield {**common, "ordinal": 0, "eventType": "stream-start"}
        yield {
            **common,
            "ordinal": 1,
            "eventType": "text-delta",
            "partId": "provider-part-1",
            "stepId": "provider-step-1",
            "delta": "assistant reply",
        }
        yield {
            **common,
            "ordinal": 2,
            "eventType": "finish",
            "finishReason": "stop",
        }

    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=clock,
        invoke=provider,
        config=GenerationExecutorConfig(
            connection_id="provider-connection-1",
            model_id="provider-model-1",
            policy_ref="policy-1",
            classification_ref="classification-1",
            residency_ref="residency-1",
            service_actor_id="actor-core-chat",
        ),
    )
    response = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=clock,
        execute_generation=executor.execute_submission,
    ).dispatch(_request(_submit_command()))

    assert isinstance(response, SuccessResponseEnvelope), response
    assert len(requests) == 1
    assert [message["role"] for message in requests[0].messages] == ["user", "user"]
    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-submit.gen",
    )
    assert job is not None
    assert job.state == "succeeded"
    assert job.result_message_id is not None
    parts = chat.read_message_parts(
        seeded.connection, workspace_id=WORKSPACE_ID, message_id=job.result_message_id
    )
    assert [dict(part.payload) for part in parts] == [{"text": "assistant reply"}]
    events = chat.read_generation_events(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    # The delta is durable, and it is durable *before* the terminal event: a replay
    # that stopped at `succeeded` would otherwise have to invent the text it ordered.
    assert [event.event_type for event in events] == [
        "chat.generation.queued",
        "chat.generation.started",
        "chat.generation.text_appended",
        "chat.generation.succeeded",
    ]
    # The job's own projection of the stream counts the text event, so a reader that
    # resumes from `last_event_sequence` resumes after the delta rather than over it.
    assert [event.generation_event_sequence for event in events] == [1, 2, 3, 4]
    assert job.last_event_sequence == 4
    # Metadata only. `chunkOrdinal` names the chunk that holds the text; the text
    # itself never reaches `payload_json`. This provider event carries no
    # `providerEventId`, so the payload carries none either.
    assert dict(events[2].payload) == {
        "providerEventType": "text-delta",
        "chunkOrdinal": 0,
    }
    assert events[2].result_message_id is None
    assert "assistant reply" not in str(
        seeded.connection.execute(
            "SELECT payload_json FROM omnivia_chat_generation_events "
            "WHERE workspace_id = ? AND generation_job_id = ?",
            (WORKSPACE_ID, job.generation_job_id),
        ).fetchall()
    )
    assert job.current_attempt_id is not None
    chunks = chat.read_generation_text_chunks(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
        generation_attempt_id=job.current_attempt_id,
    )
    assert [chunk.text_content for chunk in chunks] == ["assistant reply"]
    assert [chunk.chunk_ordinal for chunk in chunks] == [0]
    outcomes = chat.read_generation_attempt_outcomes(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert len(outcomes) == 1
    assert outcomes[0].generation_attempt_id == job.current_attempt_id
    assert outcomes[0].terminal_state == "succeeded"
    assert outcomes[0].result_message_id == job.result_message_id
    assert outcomes[0].retryable is False
    status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert status is not None
    assert status.state == "succeeded"
    assert status.result_message_id == job.result_message_id
    assert status.current_attempt_id == job.current_attempt_id
    branch = chat.read_branch(
        seeded.connection, workspace_id=WORKSPACE_ID, branch_id=BRANCH_ID
    )
    assert branch is not None
    assert branch.current_head_message_id == job.result_message_id
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_provider_exception_becomes_sanitized_terminal_generation_failure(
    seeded: m1.Owned,
) -> None:
    clock = FakeClock(wall=WALL)

    def provider(_request: Any):
        raise RuntimeError("secret upstream response body")

    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=clock,
        invoke=provider,
        config=GenerationExecutorConfig(
            connection_id="provider-connection-1",
            model_id="provider-model-1",
            policy_ref="policy-1",
            classification_ref="classification-1",
            residency_ref="residency-1",
            service_actor_id="actor-core-chat",
        ),
    )
    response = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=clock,
        execute_generation=executor.execute_submission,
    ).dispatch(
        _request(
            _submit_command(command_id="cmd-gb01-provider-failure"),
            idempotency_key="idem-gb01-provider-failure",
            request_id="req-gb01-provider-failure",
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-provider-failure.gen",
    )
    assert job is not None
    assert job.state == "failed"
    assert job.sanitized_error_code == "malformed-response"
    assert "secret" not in (job.sanitized_error_detail or "")
    assert job.result_message_id is None
    assert [
        event.event_type
        for event in chat.read_generation_events(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id=job.generation_job_id,
        )
    ] == ["chat.generation.queued", "chat.generation.failed"]
    outcomes = chat.read_generation_attempt_outcomes(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert len(outcomes) == 1
    assert outcomes[0].terminal_state == "failed"
    assert outcomes[0].retryable is False
    assert outcomes[0].sanitized_error_code == "malformed-response"
    status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert status is not None
    assert status.state == "failed"
    assert status.sanitized_error_code == "malformed-response"


@pytest.mark.parametrize(
    ("command", "request_id"),
    (
        (
            {
                **_submit_command(command_id="cmd-gb01-missing-version"),
                "expectedHeadVersion": None,
            },
            "req-gb01-invalid-head-version",
        ),
        (
            {
                **_submit_command(command_id="cmd-gb01-bad-target"),
                "targetReference": {"kind": "app"},
            },
            "req-gb01-invalid-target",
        ),
    ),
)
def test_gb01_malformed_submit_message_refuses_before_any_durable_write(
    seeded: m1.Owned, command: Mapping[str, Any], request_id: str
) -> None:
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            command,
            idempotency_key=f"idem-{request_id}",
            request_id=request_id,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


@pytest.mark.parametrize(
    "schema_ref",
    (DATA_TABLE_RESPONSE_SCHEMA_REF, NUMBER_TICKER_RESPONSE_SCHEMA_REF),
)
def test_gb01_submit_persists_one_internal_structured_response_directive(
    seeded: m1.Owned,
    schema_ref: str,
) -> None:
    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                editable_parts=(
                    {"type": "text", "payload": {"text": "Compare the routes"}},
                    {
                        "type": "response.format",
                        "visibility": "internal",
                        "payload": {"schemaRef": schema_ref},
                    },
                )
            )
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    parts = chat.read_message_parts(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        message_id="msg-gb01-submitted",
    )
    assert [(part.part_type, part.visibility, dict(part.payload)) for part in parts] == [
        ("text", "standard", {"text": "Compare the routes"}),
        (
            "response.format",
            "internal",
            {"schemaRef": schema_ref},
        ),
    ]


@pytest.mark.parametrize(
    "editable_parts",
    (
        (
            {
                "type": "response.format",
                "payload": {"schemaRef": DATA_TABLE_RESPONSE_SCHEMA_REF},
            },
        ),
        (
            {
                "type": "response.format",
                "visibility": "internal",
                "payload": {"schemaRef": "unregistered.schema"},
            },
        ),
        (
            {
                "type": "response.format",
                "visibility": "internal",
                "payload": {"schemaRef": DATA_TABLE_RESPONSE_SCHEMA_REF},
            },
            {
                "type": "response.format",
                "visibility": "internal",
                "payload": {"schemaRef": DATA_TABLE_RESPONSE_SCHEMA_REF},
            },
        ),
    ),
)
def test_gb01_submit_refuses_invalid_response_format_directives_before_writing(
    seeded: m1.Owned,
    editable_parts: tuple[Mapping[str, Any], ...],
) -> None:
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(editable_parts=editable_parts),
            idempotency_key="idem-gb01-bad-response-format",
            request_id="req-gb01-bad-response-format",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


SERVER_PANEL = {
    "title": "Dev MCP server",
    "detail": "Observed read-only with initialize and tools/list.",
    "items": [
        {
            "label": "omnivia-memory",
            "detail": "stdio · omnivia-dev-mcp",
            "state": "complete",
            "values": ["memory_store", "memory_list"],
        }
    ],
}


def test_submit_persists_one_observed_mcp_server_status_on_the_user_turn(
    seeded: m1.Owned,
) -> None:
    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                editable_parts=(
                    {"type": "text", "payload": {"text": "Show the Dev MCP server"}},
                    {"type": "server.panel", "payload": SERVER_PANEL},
                )
            )
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    parts = chat.read_message_parts(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        message_id="msg-gb01-submitted",
    )
    assert [(part.part_type, part.visibility, dict(part.payload)) for part in parts] == [
        ("text", "standard", {"text": "Show the Dev MCP server"}),
        ("server.panel", "standard", SERVER_PANEL),
    ]


@pytest.mark.parametrize(
    "editable_parts",
    (
        ({"type": "server.panel", "payload": {**SERVER_PANEL, "command": "rm"}},),
        ({"type": "server.panel", "payload": {**SERVER_PANEL, "title": " Dev"}},),
        (
            {
                "type": "server.panel",
                "payload": {
                    **SERVER_PANEL,
                    "items": [{**SERVER_PANEL["items"][0], "state": "connected"}],  # type: ignore[index]
                },
            },
        ),
        (
            {
                "type": "server.panel",
                "payload": {
                    **SERVER_PANEL,
                    "items": [{**SERVER_PANEL["items"][0], "values": ["a", "a"]}],  # type: ignore[index]
                },
            },
        ),
        (
            {"type": "server.panel", "payload": SERVER_PANEL},
            {"type": "server.panel", "payload": SERVER_PANEL},
        ),
    ),
)
def test_submit_refuses_malformed_or_repeated_mcp_server_status_before_writing(
    seeded: m1.Owned,
    editable_parts: tuple[Mapping[str, Any], ...],
) -> None:
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(editable_parts=editable_parts),
            idempotency_key="idem-bad-server-panel",
            request_id="req-bad-server-panel",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_gb01_workspace_mismatch_refuses_before_any_durable_write(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb01-other-workspace",
                workspace_id=m1.OTHER_WORKSPACE_ID,
            ),
            idempotency_key="idem-gb01-other-workspace",
            request_id="req-gb01-other-workspace",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_gb01_superseded_wire_version_1_0_is_refused_before_any_durable_write(
    seeded: m1.Owned,
) -> None:
    """Intentional negative: the legacy `1.0` literal stays here to prove it is refused."""
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            {**_submit_command(command_id="cmd-gb01-legacy"), "protocolVersion": "1.0"},
            idempotency_key="idem-gb01-legacy",
            request_id="req-gb01-legacy",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_gb01_stale_branch_head_conflict_rolls_back_the_whole_submission(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb01-stale-head",
                expected_head_message_id="msg-gb01-not-the-head",
            ),
            idempotency_key="idem-gb01-stale-head",
            request_id="req-gb01-stale-head",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_gb01_generation_claim_consumes_the_precreated_queued_job(
    seeded: m1.Owned,
) -> None:
    response = _dispatcher(seeded).dispatch(_request(_submit_command()))
    assert isinstance(response, SuccessResponseEnvelope), response

    claimed = claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb01-submit.sub",
        generation_job_id="cmd-gb01-submit.gen",
        generation_attempt_id="cmd-gb01-submit.attempt1",
        trigger_message_id="msg-gb01-submitted",
        lease_owner="runner-gb01",
        now_us=BASE_US + 2_000_000,
    )

    assert claimed.submission.state == "submitted"
    assert claimed.submission.submitted_message_id == "msg-gb01-submitted"
    assert claimed.submission.submitted_generation_job_id == "cmd-gb01-submit.gen"
    assert claimed.job.state == "running"
    assert claimed.job.current_attempt_id == "cmd-gb01-submit.attempt1"
    assert claimed.job.last_event_sequence == 1

    events = chat.read_generation_events(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-submit.gen",
    )
    assert [(event.event_type, event.generation_event_sequence) for event in events] == [
        ("chat.generation.queued", 1)
    ]
    assert events[0].payload == {
        "attemptNumber": 1,
        "queuedSubmissionId": "cmd-gb01-submit.sub",
    }
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


# --- H1: route availability and lease renewal ---------------------------------------
#
# Two facts the executor could previously not tell apart or keep alive.
#
# The first is WHICH terminal failure happened. Every boundary failure used to
# terminalize as `malformed-response`, so "I never reached a provider" and "a provider
# answered badly" were the same durable outcome -- and they are not the same fact. One
# is a routing or configuration problem, the other is a response to investigate.
#
# The second is the lease. `claim_queued_generation` takes one and every event write
# re-states it, which keeps a chatty stream alive and does nothing for a quiet one. A
# provider thinking for longer than the lease before its first token would let its own
# claim lapse, leaving a job durably `running` under a dead lease.


def _executor_config(**overrides: Any) -> GenerationExecutorConfig:
    return GenerationExecutorConfig(
        **{
            "connection_id": "provider-connection-1",
            "model_id": "provider-model-1",
            "policy_ref": "policy-1",
            "classification_ref": "classification-1",
            "residency_ref": "residency-1",
            "service_actor_id": "actor-core-chat",
            **overrides,
        }
    )


def _run_executor(
    seeded: m1.Owned,
    clock: FakeClock,
    provider: Any,
    config: GenerationExecutorConfig,
    command_id: str,
    *,
    provider_route: Mapping[str, str] | None = None,
) -> Any:
    executor = ChatGenerationExecutor(
        connection=seeded.connection,
        identity=seeded.identity,
        fencing_generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=clock,
        invoke=provider,
        config=config,
    )
    dispatcher = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=clock,
        execute_generation=executor.execute_submission,
    )
    command = _submit_command(command_id=command_id)
    if provider_route is not None:
        command["providerRoute"] = dict(provider_route)
    response = dispatcher.dispatch(_request(command))
    assert isinstance(response, SuccessResponseEnvelope), response
    return chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=f"{command_id}.gen",
    )


def _stream(request: Any, deltas: tuple[str, ...], *, finish: bool = True) -> Iterator[Any]:
    common = {
        "invocationId": request.invocation_id,
        # The provider's transport Attempt, never the Chat Generation Attempt the request names.
        "attemptId": f"{request.invocation_id}.transport-1",
        "schemaVersion": 1,
        "occurredAt": "2052-05-23T00:00:01Z",
        "receivedAt": "2052-05-23T00:00:01Z",
    }
    yield {**common, "ordinal": 0, "eventType": "stream-start"}
    for index, delta in enumerate(deltas, start=1):
        yield {
            **common,
            "ordinal": index,
            "eventType": "text-delta",
            "partId": f"provider-part-{index}",
            "stepId": "provider-step-1",
            "delta": delta,
        }
    if finish:
        yield {
            **common,
            "ordinal": len(deltas) + 1,
            "eventType": "finish",
            "finishReason": "stop",
        }


def test_job_route_overrides_the_executor_startup_route(
    seeded: m1.Owned,
) -> None:
    observed: list[tuple[str, str]] = []

    def provider(request: Any) -> Iterator[Any]:
        observed.append((request.connection_id, request.model_id))
        yield from _stream(request, ("answer",))

    routed = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        provider,
        _executor_config(connection_id="startup-connection", model_id="startup-model"),
        "cmd-provider-route-executor",
        provider_route={
            "connectionId": "selected-connection",
            "modelId": "anthropic/claude-sonnet-4.6",
        },
    )
    assert routed is not None and routed.state == "succeeded"
    assert observed == [("selected-connection", "anthropic/claude-sonnet-4.6")]


def test_a_legacy_job_without_a_route_keeps_the_startup_fallback(
    seeded: m1.Owned,
) -> None:
    observed: list[tuple[str, str]] = []

    def provider(request: Any) -> Iterator[Any]:
        observed.append((request.connection_id, request.model_id))
        yield from _stream(request, ("answer",))

    legacy = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        provider,
        _executor_config(connection_id="legacy-connection", model_id="legacy-model"),
        "cmd-provider-route-legacy",
    )
    assert legacy is not None and legacy.state == "succeeded"
    assert observed == [("legacy-connection", "legacy-model")]


def test_a_non_contiguous_provider_ordinal_fails_the_generation(
    seeded: m1.Owned,
) -> None:
    """A provider stream that skips an event ordinal must fail the generation."""

    def provider(request: Any) -> Iterator[Any]:
        common = {
            "invocationId": request.invocation_id,
            "attemptId": f"{request.invocation_id}.transport-1",
            "schemaVersion": 1,
            "occurredAt": "2052-05-23T00:00:01Z",
            "receivedAt": "2052-05-23T00:00:01Z",
        }
        yield {**common, "ordinal": 0, "eventType": "stream-start"}
        yield {
            **common,
            "ordinal": 2,
            "eventType": "text-delta",
            "partId": "provider-part-1",
            "stepId": "provider-step-1",
            "delta": "assistant reply",
        }
        yield {**common, "ordinal": 3, "eventType": "finish", "finishReason": "stop"}

    job = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        provider,
        _executor_config(),
        "cmd-gb01-noncontiguous",
    )

    assert job is not None
    assert job.state == "failed"
    assert job.result_message_id is None
    assert [
        event.event_type
        for event in chat.read_generation_events(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id=job.generation_job_id,
        )
    ] == [
        "chat.generation.queued",
        "chat.generation.started",
        "chat.generation.failed",
    ]


def test_a_stale_branch_head_at_settlement_fails_the_generation(
    seeded: m1.Owned,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A branch head advance between claim and settlement must fail the generation."""
    import dataclasses

    clock = FakeClock(wall=WALL)
    generating = {"active": False}
    real_read_branch = chat.read_branch

    def provider(request: Any) -> Iterator[Any]:
        generating["active"] = True
        yield from _stream(request, ("assistant reply",))

    def read_branch_with_a_moved_head(
        connection: Any, *, workspace_id: str, branch_id: str
    ) -> Any:
        branch = real_read_branch(
            connection, workspace_id=workspace_id, branch_id=branch_id
        )
        if branch is None or not generating["active"]:
            return branch
        return dataclasses.replace(
            branch, current_head_message_id="msg-gb01-concurrent-advance"
        )

    monkeypatch.setattr(chat, "read_branch", read_branch_with_a_moved_head)

    job = _run_executor(
        seeded,
        clock,
        provider,
        _executor_config(),
        "cmd-gb01-stalehead",
    )

    assert generating["active"], "the provider never ran"
    assert job is not None
    assert job.state == "failed"
    assert job.result_message_id is None


def test_an_unreachable_route_terminalizes_as_provider_unavailable(
    seeded: m1.Owned,
) -> None:
    """No route resolved: real lifecycle, and the outcome names the actual cause."""
    calls: list[Any] = []

    def provider(request: Any) -> Iterator[Any]:
        calls.append(request)
        yield from ()

    job = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        provider,
        _executor_config(connection_id=""),
        "cmd-gb01-no-route",
    )

    # The provider is never asked, because there was nothing to ask.
    assert calls == []
    assert job is not None
    assert job.state == "failed"
    assert job.sanitized_error_code == "provider-unavailable"
    # The point of claiming first: the submission still has a durable lifecycle to
    # observe and replay, rather than disappearing between the queue and the provider.
    assert [
        event.event_type
        for event in chat.read_generation_events(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id=job.generation_job_id,
        )
    ] == ["chat.generation.queued", "chat.generation.failed"]
    outcomes = chat.read_generation_attempt_outcomes(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert len(outcomes) == 1
    assert outcomes[0].terminal_state == "failed"
    assert outcomes[0].retryable is True
    assert outcomes[0].sanitized_error_code == "provider-unavailable"
    status = chat.read_generation_job_status_projection(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert status is not None
    assert status.state == "retryable"
    assert status.current_attempt_id == job.current_attempt_id
    assert status.sanitized_error_code == "provider-unavailable"
    assert status.finished_at_us is None
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_stream_that_ends_without_a_terminal_event_stays_malformed_response(
    seeded: m1.Owned,
) -> None:
    """The provider WAS reached. A bad response must not read as an unreachable one."""
    job = _run_executor(
        seeded,
        FakeClock(wall=WALL),
        lambda request: _stream(request, ("half an answer",), finish=False),
        _executor_config(),
        "cmd-gb01-truncated",
    )
    assert job is not None
    assert job.state == "failed"
    assert job.sanitized_error_code == "malformed-response"
    assert job.current_attempt_id is not None
    chunks = chat.read_generation_text_chunks(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
        generation_attempt_id=job.current_attempt_id,
    )
    assert [chunk.text_content for chunk in chunks] == ["half an answer"]
    outcomes = chat.read_generation_attempt_outcomes(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=job.generation_job_id,
    )
    assert len(outcomes) == 1
    assert outcomes[0].terminal_state == "failed"
    assert outcomes[0].sanitized_error_code == "malformed-response"


def test_the_claim_lease_outlives_the_invocation_deadline(seeded: m1.Owned) -> None:
    """A lease shorter than the deadline expires while the wait is still legitimate."""
    clock = FakeClock(wall=WALL)
    deadline_seconds = 600
    observed: list[int] = []

    def provider(request: Any) -> Iterator[Any]:
        running = chat.read_generation_job(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id="cmd-gb01-long-deadline.gen",
        )
        assert running is not None and running.lease_expires_at_us is not None
        observed.append(running.lease_expires_at_us - int(WALL.timestamp() * 1_000_000))
        yield from _stream(request, ("answer",))

    _run_executor(
        seeded,
        clock,
        provider,
        _executor_config(deadline_seconds=deadline_seconds),
        "cmd-gb01-long-deadline",
    )
    # Sized from the deadline, not left at the 60s default it would otherwise take.
    assert observed and observed[0] >= deadline_seconds * 1_000_000


def test_a_quiet_stream_renews_its_lease_rather_than_letting_it_lapse(
    seeded: m1.Owned,
) -> None:
    """The renewal that does not depend on events arriving.

    The provider goes quiet for longer than half the lease between its start and its
    first token, which is exactly the gap an event-driven re-statement cannot cover.
    """
    clock = FakeClock(wall=WALL)
    job_id = "cmd-gb01-quiet.gen"
    expiries: list[int] = []

    def read_expiry() -> int:
        running = chat.read_generation_job(
            seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
        )
        assert running is not None and running.lease_expires_at_us is not None
        return running.lease_expires_at_us

    def provider(request: Any) -> Iterator[Any]:
        common = {
            "invocationId": request.invocation_id,
            "attemptId": f"{request.invocation_id}.transport-1",
            "schemaVersion": 1,
            "occurredAt": "2052-05-23T00:00:01Z",
            "receivedAt": "2052-05-23T00:00:01Z",
        }
        yield {**common, "ordinal": 0, "eventType": "stream-start"}
        expiries.append(read_expiry())
        # Long enough to pass the renewal point, short enough that a correctly sized
        # lease has not yet expired -- the window where the heartbeat is the only thing
        # keeping the claim alive.
        clock.advance_wall(100)
        yield {
            **common,
            "ordinal": 1,
            "eventType": "text-delta",
            "partId": "provider-part-1",
            "stepId": "provider-step-1",
            "delta": "eventually",
        }
        expiries.append(read_expiry())
        yield {**common, "ordinal": 2, "eventType": "finish", "finishReason": "stop"}

    job = _run_executor(
        seeded, clock, provider, _executor_config(), "cmd-gb01-quiet"
    )
    assert job is not None and job.state == "succeeded"
    assert len(expiries) == 2
    # The lease moved forward without any event having required it to.
    assert expiries[1] > expiries[0]


def test_a_lease_may_not_be_renewed_by_another_instance(seeded: m1.Owned) -> None:
    """Renewal is fenced: losing the lease must be discoverable, not silently undone."""
    clock = FakeClock(wall=WALL)
    refusals: list[str] = []

    def provider(request: Any) -> Iterator[Any]:
        try:
            renew_generation_lease(
                seeded.connection,
                seeded.identity,
                workspace_id=WORKSPACE_ID,
                fencing_generation=seeded.generation,
                generation_job_id="cmd-gb01-fenced.gen",
                lease_owner="some-other-service-instance",
                now_us=int(clock.wall_time().timestamp() * 1_000_000),
            )
        except GenerationConflict as error:
            refusals.append(str(error))
        yield from _stream(request, ("answer",))

    job = _run_executor(
        seeded, clock, provider, _executor_config(), "cmd-gb01-fenced"
    )
    assert job is not None and job.state == "succeeded"
    assert len(refusals) == 1


# --- H1: the production surface installs an executor --------------------------------


def test_the_production_surface_installs_a_generation_executor(seeded: m1.Owned) -> None:
    """A production build must consume a submission, not decline it at the door.

    `_build_production_application_surface` took an `execute_chat_generation` seam that
    nothing supplied, so the real service composed with `None` and every
    `SubmitMessage` refused with `dependency_unavailable` before mutating anything.
    The executor existed and was correct; only Core's own tests, which construct one
    directly, ever reached it.

    That is why this is worth a test rather than being obvious from the wiring: the
    parameter was present, typed and passed through, so the seam LOOKED connected at
    every point a reader would check. Nothing named the absent caller.
    """
    started = SimpleNamespace(
        connection=seeded.connection,
        identity=seeded.identity,
        generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=SystemClock(),
    )
    assert _default_chat_generation(started) is not None  # type: ignore[arg-type]


def test_a_build_with_no_provider_route_still_produces_a_real_lifecycle(
    seeded: m1.Owned,
) -> None:
    """The default install carries a submission to a durable terminal.

    Not a refusal, and not an orphan. `application.py` refuses without an executor so a
    build "cannot leave a queued job that no worker can consume" -- and an installed
    executor honours that invariant more completely, because the job IS consumed: it is
    claimed, opens an attempt, and terminalizes as `provider-unavailable`, which is the
    true outcome when no route is configured.

    This is what makes the H1 restart/resume path exercisable against the real service
    without any provider adapter: there is finally a durable generation to observe.
    """
    clock = FakeClock(wall=WALL)
    started = SimpleNamespace(
        connection=seeded.connection,
        identity=seeded.identity,
        generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=clock,
    )
    execute = _default_chat_generation(started)  # type: ignore[arg-type]
    assert execute is not None

    response = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=clock,
        execute_generation=execute,
    ).dispatch(_request(_submit_command(command_id="cmd-gb01-installed")))

    assert isinstance(response, SuccessResponseEnvelope), response
    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-installed.gen",
    )
    assert job is not None
    assert job.state == "failed"
    assert job.sanitized_error_code == "provider-unavailable"
    # The durable events a restarted client would replay.
    assert [
        event.event_type
        for event in chat.read_generation_events(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            generation_job_id=job.generation_job_id,
        )
    ] == ["chat.generation.queued", "chat.generation.failed"]
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_default_executor_uses_an_explicit_local_provider_route(
    seeded: m1.Owned,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A configured local route changes only the provider boundary, not Chat's lifecycle."""

    class Response:
        status = 200

        def __init__(self, chunks: list[bytes]) -> None:
            self.chunks = chunks

        def read1(self, _size: int = -1) -> bytes:
            return self.chunks.pop(0) if self.chunks else b""

    class Connection:
        seen: ClassVar[list[Connection]] = []

        def __init__(self, host: str, port: int, *, timeout: float) -> None:
            self.host = host
            self.port = port
            self.timeout = timeout
            self.body = b""
            self.headers: Mapping[str, str] = {}
            self.path = ""
            self.closed = False
            self.__class__.seen.append(self)

        def request(
            self,
            method: str,
            path: str,
            *,
            body: bytes,
            headers: Mapping[str, str],
        ) -> None:
            assert method == "POST"
            self.path = path
            self.body = body
            self.headers = headers

        def getresponse(self) -> Response:
            request = json.loads(self.body.decode("utf-8"))
            common = {
                "invocationId": request["invocationId"],
                "attemptId": f"{request['invocationId']}.transport-1",
                "schemaVersion": 1,
                "occurredAt": "2052-05-23T00:00:01Z",
                "receivedAt": "2052-05-23T00:00:01Z",
            }
            return Response(
                [
                    json.dumps(
                        {**common, "ordinal": 0, "eventType": "stream-start"}
                    ).encode("utf-8")
                    + b"\n",
                    json.dumps(
                        {
                            **common,
                            "ordinal": 1,
                            "eventType": "text-delta",
                            "partId": "provider-part-1",
                            "stepId": "provider-step-1",
                            "delta": "assistant reply through local bridge",
                        }
                    ).encode("utf-8")
                    + b"\n",
                    json.dumps(
                        {
                            **common,
                            "ordinal": 2,
                            "eventType": "finish",
                            "finishReason": "stop",
                        }
                    ).encode("utf-8")
                    + b"\n",
                ]
            )

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(chat_provider_route, "HTTPConnection", Connection)
    monkeypatch.setenv(
        chat_provider_route.ENDPOINT_ENV, "http://127.0.0.1:49152/f2a/provider-stream"
    )
    monkeypatch.setenv(chat_provider_route.TOKEN_ENV, "route-token-secret")
    monkeypatch.setenv(chat_provider_route.CONNECTION_ID_ENV, "provider-connection-1")
    monkeypatch.setenv(chat_provider_route.MODEL_ID_ENV, "provider-model-1")
    monkeypatch.setenv(chat_provider_route.POLICY_REF_ENV, "policy-1")
    monkeypatch.setenv(chat_provider_route.CLASSIFICATION_REF_ENV, "classification-1")
    monkeypatch.setenv(chat_provider_route.RESIDENCY_REF_ENV, "residency-1")

    clock = FakeClock(wall=WALL)
    started = SimpleNamespace(
        connection=seeded.connection,
        identity=seeded.identity,
        generation=seeded.generation,
        workspace_id=WORKSPACE_ID,
        clock=clock,
    )
    execute = _default_chat_generation(started)  # type: ignore[arg-type]
    assert execute is not None

    response = build_chat_application_dispatcher(
        service=seeded,
        principal_id=PRINCIPAL,
        installation_id=INSTALLATION_ID,
        workspace_id=WORKSPACE_ID,
        fallback=_fallback(),
        clock=clock,
        execute_generation=execute,
    ).dispatch(_request(_submit_command(command_id="cmd-gb01-local-route")))

    assert isinstance(response, SuccessResponseEnvelope), response
    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb01-local-route.gen",
    )
    assert job is not None
    assert job.state == "succeeded"
    assert job.result_message_id is not None
    parts = chat.read_message_parts(
        seeded.connection, workspace_id=WORKSPACE_ID, message_id=job.result_message_id
    )
    assert [dict(part.payload) for part in parts] == [
        {"text": "assistant reply through local bridge"}
    ]
    assert len(Connection.seen) == 1
    assert Connection.seen[0].headers["Authorization"] == "Bearer route-token-secret"
    assert b"route-token-secret" not in Connection.seen[0].body
    assert Connection.seen[0].closed is True


def test_an_unstarted_service_installs_no_executor(seeded: m1.Owned) -> None:
    """No connection to write through means the refusal-before-mutation path stands."""
    for missing in ("connection", "identity", "generation", "workspace_id"):
        fields = {
            "connection": seeded.connection,
            "identity": seeded.identity,
            "generation": seeded.generation,
            "workspace_id": WORKSPACE_ID,
            "clock": SystemClock(),
        }
        fields[missing] = None
        assert _default_chat_generation(SimpleNamespace(**fields)) is None, missing  # type: ignore[arg-type]


# --- cold start: CreateConversation, then a branchless first SubmitMessage ------------


def _create_request(
    *,
    command: Mapping[str, Any] | None = None,
    idempotency_key: str = "idem-cold-create",
    request_id: str = "req-cold-create",
    expected_conversation: Any = None,
) -> RequestEnvelope:
    return _request(
        _create_conversation_command() if command is None else command,
        command_name="CreateConversation",
        idempotency_key=idempotency_key,
        request_id=request_id,
        expected_conversation=expected_conversation,
    )


def _first_send_request(
    *,
    command: Mapping[str, Any] | None = None,
    idempotency_key: str = "idem-cold-first",
    request_id: str = "req-cold-first",
    expected_conversation: Any = _UNSET,
) -> RequestEnvelope:
    if expected_conversation is _UNSET:
        expected_conversation = {
            "conversation_id": COLD_CONVERSATION_ID,
            "graph_revision": 1,
            "latest_conversation_sequence": 0,
        }
    return _request(
        _first_send_command() if command is None else command,
        idempotency_key=idempotency_key,
        request_id=request_id,
        expected_conversation=expected_conversation,
    )


def _create_conversation(holder: m1.Owned) -> SuccessResponseEnvelope:
    response = _dispatcher(holder).dispatch(_create_request())
    assert isinstance(response, SuccessResponseEnvelope), response
    return response


def test_create_conversation_writes_one_active_conversation_and_no_branch(
    owned: m1.Owned,
) -> None:
    before = _counts(owned)

    response = _create_conversation(owned)

    assert response.result == {
        "command_name": "CreateConversation",
        "command_result": {"commandId": CREATE_COMMAND_ID, "status": "completed"},
        "conversation_id": COLD_CONVERSATION_ID,
        # The empty authoritative state, stated by the command that wrote it, so the
        # caller's first send expects counters it read rather than ones it invented.
        "conversation_authority": {
            "conversation_id": COLD_CONVERSATION_ID,
            "graph_revision": 1,
            "latest_conversation_sequence": 0,
        },
    }
    # REF-042 §9.1: no branch, no root message, no view state until the first send --
    # and no outbox fact either, because an empty conversation has committed no graph
    # fact to announce. The first send is the first thing there is to publish.
    assert _counts(owned) == {
        **before,
        "omnivia_application_audit_events": before["omnivia_application_audit_events"] + 1,
        "omnivia_idempotency_claims": before["omnivia_idempotency_claims"] + 1,
        "omnivia_idempotency_outcomes": before["omnivia_idempotency_outcomes"] + 1,
        s0.EXECUTIONS_TABLE: before[s0.EXECUTIONS_TABLE] + 1,
        "omnivia_chat_conversations": before["omnivia_chat_conversations"] + 1,
    }
    conversation = chat.read_conversation(
        owned.connection, workspace_id=WORKSPACE_ID, conversation_id=COLD_CONVERSATION_ID
    )
    assert conversation is not None
    assert conversation.state == "active"
    assert conversation.graph_revision == 1
    assert conversation.latest_conversation_sequence == 0
    assert conversation.default_branch_id is None
    assert conversation.title is None
    assert conversation.title_source is None
    assert conversation.created_by_actor_id == PRINCIPAL
    assert not chat.read_outbox_events_since(
        owned.connection, workspace_id=WORKSPACE_ID, after_cursor=0
    )


def test_create_conversation_authority_is_the_durable_row_and_stays_optional(
    owned: m1.Owned,
) -> None:
    """The authority fact is read back, not asserted twice: it must agree with the
    conversation row the command wrote, survive a contract encode/decode round trip, and
    stay absent on a command whose post-settlement counters the runtime does not state --
    which is what keeps it compatible for every existing peer."""
    created = _create_conversation(owned)

    decoded = ChatCommandResult.from_wire(created.result)
    authority = decoded.conversation_authority
    assert authority is not None
    conversation = chat.read_conversation(
        owned.connection, workspace_id=WORKSPACE_ID, conversation_id=COLD_CONVERSATION_ID
    )
    assert conversation is not None
    assert authority.conversation_id == conversation.conversation_id
    assert authority.graph_revision == conversation.graph_revision
    assert authority.latest_conversation_sequence == (
        conversation.latest_conversation_sequence
    )
    assert decoded.to_wire() == created.result

    # The first send states no authority, and its result still decodes: absence is the
    # compatible shape, not a hole.
    first_send = _dispatcher(
        owned, execute_generation=lambda **fields: None
    ).dispatch(_first_send_request())
    assert isinstance(first_send, SuccessResponseEnvelope), first_send
    assert "conversation_authority" not in first_send.result
    assert ChatCommandResult.from_wire(first_send.result).conversation_authority is None


@pytest.mark.parametrize("title", ("cold start", ""))
def test_create_conversation_carries_a_caller_title_as_a_user_title(
    owned: m1.Owned, title: str
) -> None:
    """`CreateConversationRequest.title` states no `minLength`, and
    `graph.schema.json#/$defs/Conversation.title` sets it to `0`: an empty title is a
    title the domain record holds, not a document this decoder may refuse."""
    response = _dispatcher(owned).dispatch(
        _create_request(command=_create_conversation_command(title=title))
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    conversation = chat.read_conversation(
        owned.connection, workspace_id=WORKSPACE_ID, conversation_id=COLD_CONVERSATION_ID
    )
    assert conversation is not None
    assert conversation.title == title
    # 0029 admits `user | generated | imported`, and a caller-supplied title is the
    # actor's own, never a generated one.
    assert conversation.title_source == "user"


def test_create_conversation_replay_answers_from_the_settled_outcome(
    owned: m1.Owned,
) -> None:
    dispatcher = _dispatcher(owned)
    request = _create_request()
    first = dispatcher.dispatch(request)
    after_first = _counts(owned)

    second = dispatcher.dispatch(request)

    assert isinstance(first, SuccessResponseEnvelope), first
    assert isinstance(second, SuccessResponseEnvelope), second
    assert second.result == first.result
    # Only the replayed execution record moves; no second conversation.
    assert _counts(owned) == {
        **after_first,
        s0.EXECUTIONS_TABLE: after_first[s0.EXECUTIONS_TABLE] + 1,
    }


def test_create_conversation_under_a_second_key_conflicts_without_writing(
    owned: m1.Owned,
) -> None:
    """The same `commandId` under a different idempotency key is not a replay: the
    conversation it would create is already there, so it fails closed."""
    _create_conversation(owned)
    after_first = _counts(owned)

    response = _dispatcher(owned).dispatch(
        _create_request(
            idempotency_key="idem-cold-create-again",
            request_id="req-cold-create-again",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(owned) == after_first


def test_create_conversation_refuses_a_foreign_actor_before_writing(
    owned: m1.Owned,
) -> None:
    """`actorId` becomes the conversation's durable `createdBy`, so a command may not
    name an author this request was not authenticated as."""
    before = _counts(owned)

    response = _dispatcher(owned).dispatch(
        _create_request(
            command=_create_conversation_command(actor_id="actor-somebody-else"),
            idempotency_key="idem-cold-create-foreign-actor",
            request_id="req-cold-create-foreign-actor",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(owned) == before


@pytest.mark.parametrize(
    ("command", "request_id"),
    (
        (
            {**_create_conversation_command(), "workspaceId": m1.OTHER_WORKSPACE_ID},
            "req-cold-create-other-workspace",
        ),
        (
            {**_create_conversation_command(), "requestedAt": "yesterday"},
            "req-cold-create-bad-instant",
        ),
        (
            {**_create_conversation_command(), "requestedAt": "2052-05-22T14:13:20"},
            "req-cold-create-naive-instant",
        ),
        (
            {**_create_conversation_command(), "conversationId": "conv-client-minted"},
            "req-cold-create-client-identity",
        ),
        (
            {
                key: value
                for key, value in _create_conversation_command().items()
                if key != "requestedAt"
            },
            "req-cold-create-missing-instant",
        ),
    ),
)
def test_create_conversation_refuses_a_malformed_document_before_writing(
    owned: m1.Owned, command: Mapping[str, Any], request_id: str
) -> None:
    before = _counts(owned)

    response = _dispatcher(owned).dispatch(
        _create_request(
            command=command,
            idempotency_key=f"idem-{request_id}",
            request_id=request_id,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(owned) == before


def test_create_conversation_with_a_conversation_expectation_fails_closed(
    owned: m1.Owned,
) -> None:
    """There is no conversation yet, so no revision expectation can be satisfied."""
    before = _counts(owned)

    response = _dispatcher(owned).dispatch(
        _create_request(
            expected_conversation={
                "conversation_id": COLD_CONVERSATION_ID,
                "graph_revision": 1,
                "latest_conversation_sequence": 0,
            },
            idempotency_key="idem-cold-create-expectation",
            request_id="req-cold-create-expectation",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(owned) == before


def test_first_send_creates_the_root_message_branch_and_selection(
    owned: m1.Owned,
) -> None:
    _create_conversation(owned)
    before = _counts(owned)
    generation_calls: list[Mapping[str, Any]] = []

    response = _dispatcher(
        owned, execute_generation=lambda **fields: generation_calls.append(fields)
    ).dispatch(_first_send_request())

    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result == {
        "command_name": "SubmitMessage",
        "command_result": {"commandId": FIRST_SEND_COMMAND_ID, "status": "completed"},
        "conversation_id": COLD_CONVERSATION_ID,
    }
    assert _counts(owned) == {
        **before,
        "omnivia_application_audit_events": before["omnivia_application_audit_events"] + 1,
        "omnivia_idempotency_claims": before["omnivia_idempotency_claims"] + 1,
        "omnivia_idempotency_outcomes": before["omnivia_idempotency_outcomes"] + 1,
        s0.EXECUTIONS_TABLE: before[s0.EXECUTIONS_TABLE] + 1,
        "omnivia_chat_messages": before["omnivia_chat_messages"] + 1,
        "omnivia_chat_message_parts": before["omnivia_chat_message_parts"] + 1,
        "omnivia_chat_message_branches": before["omnivia_chat_message_branches"] + 1,
        "omnivia_chat_branch_head_events": before["omnivia_chat_branch_head_events"] + 1,
        "omnivia_chat_conversation_view_states": (
            before["omnivia_chat_conversation_view_states"] + 1
        ),
        "omnivia_chat_queued_submissions": before["omnivia_chat_queued_submissions"] + 1,
        "omnivia_chat_generation_jobs": before["omnivia_chat_generation_jobs"] + 1,
        "omnivia_chat_generation_job_status_projection": (
            before["omnivia_chat_generation_job_status_projection"] + 1
        ),
        "omnivia_chat_queue_order_projection": (
            before["omnivia_chat_queue_order_projection"] + 1
        ),
        "omnivia_chat_transactional_outbox": before["omnivia_chat_transactional_outbox"] + 1,
    }

    conversation = chat.read_conversation(
        owned.connection, workspace_id=WORKSPACE_ID, conversation_id=COLD_CONVERSATION_ID
    )
    assert conversation is not None
    assert conversation.latest_conversation_sequence == 1
    assert conversation.default_branch_id == COLD_BRANCH_ID
    # The head event foreign-keys the conversation's own revision, so the first send
    # advances the sequence and leaves the revision exactly where a continuation does.
    assert conversation.graph_revision == 1

    message = chat.read_messages_by_conversation_sequence(
        owned.connection, workspace_id=WORKSPACE_ID, conversation_id=COLD_CONVERSATION_ID
    )[0]
    assert message.message_id == COLD_ROOT_MESSAGE_ID
    assert message.parent_message_id is None
    assert message.role == "user"
    assert message.author_id == PRINCIPAL
    assert message.created_on_branch_id == COLD_BRANCH_ID
    assert message.conversation_sequence == 1

    branch = chat.read_branch(
        owned.connection, workspace_id=WORKSPACE_ID, branch_id=COLD_BRANCH_ID
    )
    assert branch is not None
    assert branch.conversation_id == COLD_CONVERSATION_ID
    assert branch.origin_kind == "original"
    assert branch.state == "open"
    assert branch.head_version == 1
    assert branch.initial_head_message_id == COLD_ROOT_MESSAGE_ID
    assert branch.current_head_message_id == COLD_ROOT_MESSAGE_ID
    assert branch.created_conversation_sequence == 1
    assert branch.created_from_branch_id is None
    assert branch.fork_parent_message_id is None
    assert branch.fork_source_message_id is None

    events = chat.read_branch_head_events(
        owned.connection, workspace_id=WORKSPACE_ID, branch_id=COLD_BRANCH_ID
    )
    assert [(event.head_version, event.cause) for event in events] == [
        (1, "branch_created")
    ]
    assert events[0].previous_head_message_id is None
    assert events[0].new_head_message_id == COLD_ROOT_MESSAGE_ID
    assert events[0].conversation_sequence == 1
    assert events[0].graph_revision == 1

    view_state = chat.read_actor_view_state(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        conversation_id=COLD_CONVERSATION_ID,
        actor_id=PRINCIPAL,
    )
    assert view_state is not None
    assert view_state.active_branch_id == COLD_BRANCH_ID
    assert view_state.last_seen_graph_revision == 1
    assert view_state.version == 1

    job = chat.read_generation_job(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id=f"{FIRST_SEND_COMMAND_ID}.gen",
    )
    assert job is not None
    assert job.state == "queued"
    assert job.branch_id == COLD_BRANCH_ID
    assert job.trigger_message_id == COLD_ROOT_MESSAGE_ID

    # `CreateConversation` announced nothing, so the first send is the workspace's
    # first Chat outbox fact and sits at the very first cursor.
    outbox = chat.read_outbox_events_since(
        owned.connection, workspace_id=WORKSPACE_ID, after_cursor=0
    )
    assert [event.event_kind for event in outbox] == ["chat.message.committed"]
    payload = dict(outbox[0].payload)
    # A root message has no parent, and `null` would say it has one that is nothing.
    assert "parentMessageId" not in payload
    assert payload["branchId"] == COLD_BRANCH_ID
    assert payload["headVersion"] == 1

    # The same execution seam a continuation uses, with the same three identities.
    assert generation_calls == [
        {
            "queued_submission_id": f"{FIRST_SEND_COMMAND_ID}.sub",
            "generation_job_id": f"{FIRST_SEND_COMMAND_ID}.gen",
            "trigger_message_id": COLD_ROOT_MESSAGE_ID,
        }
    ]


def test_first_send_then_continuation_appends_on_the_branch_it_created(
    owned: m1.Owned,
) -> None:
    """The branch a first send creates is an ordinary branch: the next send is the
    unchanged continuation, stale-head check and all."""
    _create_conversation(owned)
    dispatcher = _dispatcher(owned)
    assert isinstance(dispatcher.dispatch(_first_send_request()), SuccessResponseEnvelope)

    second = dispatcher.dispatch(
        _request(
            _submit_command(
                command_id="cmd-cold-second",
                message_id="cmd-cold-second.msg",
                expected_head_message_id=COLD_ROOT_MESSAGE_ID,
                expected_head_version=1,
                conversationId=COLD_CONVERSATION_ID,
                branchId=COLD_BRANCH_ID,
                actorId=PRINCIPAL,
            ),
            idempotency_key="idem-cold-second",
            request_id="req-cold-second",
            expected_conversation={
                "conversation_id": COLD_CONVERSATION_ID,
                "graph_revision": 1,
                "latest_conversation_sequence": 1,
            },
        )
    )

    assert isinstance(second, SuccessResponseEnvelope), second
    branch = chat.read_branch(
        owned.connection, workspace_id=WORKSPACE_ID, branch_id=COLD_BRANCH_ID
    )
    assert branch is not None
    assert branch.head_version == 2
    assert branch.current_head_message_id == "cmd-cold-second.msg"
    assert [
        (event.head_version, event.cause)
        for event in chat.read_branch_head_events(
            owned.connection, workspace_id=WORKSPACE_ID, branch_id=COLD_BRANCH_ID
        )
    ] == [(1, "branch_created"), (2, "user_message_appended")]


def test_first_send_replay_writes_nothing_a_second_time(owned: m1.Owned) -> None:
    _create_conversation(owned)
    dispatcher = _dispatcher(owned)
    request = _first_send_request()
    first = dispatcher.dispatch(request)
    after_first = _counts(owned)

    second = dispatcher.dispatch(request)

    assert isinstance(first, SuccessResponseEnvelope), first
    assert isinstance(second, SuccessResponseEnvelope), second
    assert second.result == first.result
    assert _counts(owned) == {
        **after_first,
        s0.EXECUTIONS_TABLE: after_first[s0.EXECUTIONS_TABLE] + 1,
    }


@pytest.mark.parametrize(
    ("command_id", "idempotency_key"),
    (
        # The same identity under a second key: not a replay, so it re-runs and finds
        # the branch its own first run created.
        (FIRST_SEND_COMMAND_ID, "idem-cold-first-again"),
        # And a genuinely second caller, racing the same cold start.
        ("cmd-cold-first-other", "idem-cold-first-other"),
    ),
    ids=("same-command-id", "second-command-id"),
)
def test_a_second_first_send_conflicts_and_leaves_no_partial_state(
    owned: m1.Owned, command_id: str, idempotency_key: str
) -> None:
    """The branchless variant is servable exactly once per conversation: the branch
    the first send created is read inside the fenced transaction, so the second send
    is refused rather than appending past a head it never stated."""
    _create_conversation(owned)
    dispatcher = _dispatcher(owned)
    assert isinstance(dispatcher.dispatch(_first_send_request()), SuccessResponseEnvelope)
    after_first = _counts(owned)

    response = dispatcher.dispatch(
        _first_send_request(
            command=_first_send_command(command_id=command_id),
            idempotency_key=idempotency_key,
            request_id=f"req-{idempotency_key}",
            expected_conversation={
                "conversation_id": COLD_CONVERSATION_ID,
                "graph_revision": 1,
                "latest_conversation_sequence": 1,
            },
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert {table: _counts(owned)[table] for table in CHAT_TABLES} == {
        table: after_first[table] for table in CHAT_TABLES
    }


def test_a_fault_after_the_first_send_writes_rolls_back_every_domain_row(
    owned: m1.Owned,
) -> None:
    """Not a pre-flight refusal: the whole first send is written and *then* the
    settlement fails -- here through the seam's own result validation, the last check
    that runs after every domain row is in. One transaction means the branch, root
    message, head event, view state, queue and outbox rows all go back."""
    _create_conversation(owned)
    before = _counts(owned)

    def resolve_then_fail(request: Any, context: Any) -> Any:
        command = resolve_chat_command(request, context)

        def failing(writer: Any, settlement: Any) -> Mapping[str, Any]:
            command(writer, settlement)
            return {"not": "a governed command result"}

        return failing

    response = _dispatcher(owned, resolve_command=resolve_then_fail).dispatch(
        _first_send_request()
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert {table: _counts(owned)[table] for table in CHAT_TABLES} == {
        table: before[table] for table in CHAT_TABLES
    }
    assert (
        chat.read_branch(owned.connection, workspace_id=WORKSPACE_ID, branch_id=COLD_BRANCH_ID)
        is None
    )
    conversation = chat.read_conversation(
        owned.connection, workspace_id=WORKSPACE_ID, conversation_id=COLD_CONVERSATION_ID
    )
    assert conversation is not None
    assert conversation.default_branch_id is None
    assert conversation.latest_conversation_sequence == 0


def test_first_send_into_a_branched_conversation_conflicts_and_rolls_back(
    seeded: m1.Owned,
) -> None:
    """The seeded conversation already has a branch at a real head, so a request that
    states no head is refused rather than appending past one it never checked."""
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _first_send_command(
                command_id="cmd-cold-into-branched",
                conversation_id=CONVERSATION_ID,
                actor_id=ACTOR_ID,
            ),
            idempotency_key="idem-cold-into-branched",
            request_id="req-cold-into-branched",
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_first_send_into_an_absent_conversation_conflicts_without_writing(
    owned: m1.Owned,
) -> None:
    before = _counts(owned)

    response = _dispatcher(owned).dispatch(
        _first_send_request(
            command=_first_send_command(
                command_id="cmd-cold-absent",
                conversation_id="conv-never-created",
            ),
            idempotency_key="idem-cold-absent",
            request_id="req-cold-absent",
            expected_conversation=None,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(owned) == before


def test_first_send_into_another_workspaces_conversation_refuses(
    owned: m1.Owned,
) -> None:
    before = _counts(owned)

    response = _dispatcher(owned).dispatch(
        _first_send_request(
            command=_first_send_command(
                command_id="cmd-cold-other-workspace",
                workspace_id=m1.OTHER_WORKSPACE_ID,
            ),
            idempotency_key="idem-cold-other-workspace",
            request_id="req-cold-other-workspace",
            expected_conversation=None,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(owned) == before


@pytest.mark.parametrize(
    "stated",
    (
        ("branchId",),
        ("expectedHeadMessageId",),
        ("expectedHeadVersion",),
        ("branchId", "expectedHeadMessageId"),
        ("branchId", "expectedHeadVersion"),
        ("expectedHeadMessageId", "expectedHeadVersion"),
    ),
    ids=lambda stated: "+".join(stated),
)
def test_a_partial_expected_head_group_is_malformed(
    owned: m1.Owned, stated: tuple[str, ...]
) -> None:
    """All three or none. A caller stating one of them has a view of a head, and the
    ones it left out are exactly the checks that would then not run."""
    _create_conversation(owned)
    before = _counts(owned)
    partial = {
        "branchId": COLD_BRANCH_ID,
        "expectedHeadMessageId": COLD_ROOT_MESSAGE_ID,
        "expectedHeadVersion": 1,
    }
    request_id = f"req-cold-partial-{'-'.join(stated)}"

    response = _dispatcher(owned).dispatch(
        _first_send_request(
            command=_first_send_command(
                command_id="cmd-cold-partial",
                **{field: partial[field] for field in stated},
            ),
            idempotency_key=f"idem-{request_id}",
            request_id=request_id,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(owned) == before


def test_the_cold_started_conversation_answers_a_complete_snapshot(
    owned: m1.Owned,
) -> None:
    """The handoff this slice exists for: create, first send, then `chat.snapshot`
    answers with the conversation, the path, the branch record carrying `headVersion`,
    and the actor's view state."""
    _create_conversation(owned)
    dispatcher = _dispatcher(owned)
    assert isinstance(dispatcher.dispatch(_first_send_request()), SuccessResponseEnvelope)

    snapshot_entry = get_operation_metadata("chat.snapshot")
    response = dispatcher.dispatch(
        s0.envelope_for(
            snapshot_entry,
            operation_input={
                "conversation_id": COLD_CONVERSATION_ID,
                "snapshot_query": {
                    "requestId": "req-cold-snapshot",
                    "workspaceId": WORKSPACE_ID,
                    "conversationId": COLD_CONVERSATION_ID,
                    "actorId": PRINCIPAL,
                },
            },
            request_id="req-cold-snapshot",
            purpose=CHAT_FAMILY_PURPOSES["chat.snapshot"],
            workspace_id=WORKSPACE_ID,
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    snapshot = response.result["snapshot"]
    assert set(snapshot) == {
        "conversation",
        "path",
        "branch",
        "viewState",
        "queuedSubmissions",
        "generationJobs",
        "directions",
        # B2 D2: the first send ADMITTED a Run in its own transaction, so the submission
        # this snapshot describes is exactly the kind of work the projection exists to
        # describe -- an execution that is admitted and has started nothing yet.
        "runProjections",
    }
    assert snapshot["runProjections"] == [
        {
            "runId": snapshot["runProjections"][0]["runId"],
            "generationJobId": f"{FIRST_SEND_COMMAND_ID}.gen",
            # Admitted, and no attempt has run: the state is the Run's, not the attempts'.
            "displayState": "admitted",
            "terminal": False,
            "state": "empty",
            "truncated": False,
            "attempts": [],
        }
    ]
    assert snapshot["runProjections"][0]["runId"].startswith("sha256:")
    assert "runProjectionsTruncated" not in snapshot
    # C6: both are required. Nobody has directed anything yet, and the submit's own
    # job is stated while still queued at its born control token.
    assert snapshot["directions"] == []
    assert [
        (job["jobId"], job["state"], job["version"])
        for job in snapshot["generationJobs"]
    ] == [(f"{FIRST_SEND_COMMAND_ID}.gen", "queued", 1)]
    assert "currentAttemptId" not in snapshot["generationJobs"][0]
    # The first send also opened a queued-submission row (the generation work
    # item every SubmitMessage opens), and it is still `queued` -- not yet
    # claimed -- so the actor's snapshot surfaces it (W5 GB-05).
    assert [
        entry["queuedSubmissionId"] for entry in snapshot["queuedSubmissions"]
    ] == [f"{FIRST_SEND_COMMAND_ID}.sub"]
    assert snapshot["queuedSubmissions"][0]["state"] == "queued"
    assert snapshot["queuedSubmissions"][0]["position"] == 1
    assert snapshot["conversation"]["defaultBranchId"] == COLD_BRANCH_ID
    assert [message["messageId"] for message in snapshot["path"]["messages"]] == [
        COLD_ROOT_MESSAGE_ID
    ]
    assert snapshot["branch"] == {
        "workspaceId": WORKSPACE_ID,
        "conversationId": COLD_CONVERSATION_ID,
        "branchId": COLD_BRANCH_ID,
        "originKind": "original",
        "initialHeadMessageId": COLD_ROOT_MESSAGE_ID,
        "currentHeadMessageId": COLD_ROOT_MESSAGE_ID,
        "createdBy": PRINCIPAL,
        "createdAt": snapshot["branch"]["createdAt"],
        "createdConversationSequence": 1,
        "headVersion": 1,
        "schemaVersion": 1,
        "state": "open",
    }
    assert snapshot["viewState"]["activeBranchId"] == COLD_BRANCH_ID
    # And the whole document is the governed one, checked against the frozen schema.
    assert _snapshot_schema_errors(snapshot) == []


def test_the_snapshot_publishes_the_submits_own_job_before_generation_begins(
    owned: m1.Owned,
) -> None:
    """A `SubmitMessage` opens its generation job in the same transaction as the
    user Message, and no assistant Message references that job until generation
    produces one. A hosted controller taking a snapshot immediately afterwards has
    to be able to prove the candidate job, so `path.generationJobIds` carries it
    already -- while it is still `queued` and nothing has run.
    """
    _create_conversation(owned)
    dispatcher = _dispatcher(owned)
    assert isinstance(dispatcher.dispatch(_first_send_request()), SuccessResponseEnvelope)

    job_id = f"{FIRST_SEND_COMMAND_ID}.gen"
    job = chat.read_generation_job(
        owned.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id
    )
    assert job is not None
    assert job.state == "queued"
    assert job.result_message_id is None

    snapshot_entry = get_operation_metadata("chat.snapshot")
    response = dispatcher.dispatch(
        s0.envelope_for(
            snapshot_entry,
            operation_input={
                "conversation_id": COLD_CONVERSATION_ID,
                "snapshot_query": {
                    "requestId": "req-cold-live-job-snapshot",
                    "workspaceId": WORKSPACE_ID,
                    "conversationId": COLD_CONVERSATION_ID,
                    "actorId": PRINCIPAL,
                },
            },
            request_id="req-cold-live-job-snapshot",
            purpose=CHAT_FAMILY_PURPOSES["chat.snapshot"],
            workspace_id=WORKSPACE_ID,
        )
    )

    assert isinstance(response, SuccessResponseEnvelope), response
    snapshot = response.result["snapshot"]
    # No Message on the path names the job; the projection publishes it anyway.
    assert all(
        "generationJobId" not in message for message in snapshot["path"]["messages"]
    )
    assert snapshot["path"]["generationJobIds"] == [job_id]
    assert _snapshot_schema_errors(snapshot) == []


def test_a_branchless_conversation_has_no_snapshot_to_answer_with(
    owned: m1.Owned,
) -> None:
    """Before the first send there is no branch, no path and no view state, and
    `ConversationSnapshotResult` requires all three: the governed `not_found` stands,
    and the `CreateConversation` result is the host's empty authoritative state."""
    created = _create_conversation(owned)
    assert created.result["conversation_id"] == COLD_CONVERSATION_ID
    assert created.result["conversation_authority"] == {
        "conversation_id": COLD_CONVERSATION_ID,
        "graph_revision": 1,
        "latest_conversation_sequence": 0,
    }

    snapshot_entry = get_operation_metadata("chat.snapshot")
    response = _dispatcher(owned).dispatch(
        s0.envelope_for(
            snapshot_entry,
            operation_input={
                "conversation_id": COLD_CONVERSATION_ID,
                "snapshot_query": {
                    "requestId": "req-cold-empty-snapshot",
                    "workspaceId": WORKSPACE_ID,
                    "conversationId": COLD_CONVERSATION_ID,
                    "actorId": PRINCIPAL,
                },
            },
            request_id="req-cold-empty-snapshot",
            purpose=CHAT_FAMILY_PURPOSES["chat.snapshot"],
            workspace_id=WORKSPACE_ID,
        )
    )

    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "not_found"


# --- the widened contract itself, held to the authoritative schema --------------------


def test_both_submit_variants_validate_against_the_frozen_command_schema() -> None:
    """The all-or-none group is the contract's rule, not this resolver's opinion of
    it: both variants are checked against `commands.schema.json` itself."""
    assert _schema_errors(_SUBMIT_MESSAGE_REF, _submit_command()) == []
    assert _schema_errors(_SUBMIT_MESSAGE_REF, _first_send_command()) == []
    assert _schema_errors(_CREATE_CONVERSATION_REF, _create_conversation_command()) == []
    assert (
        _schema_errors(
            _CREATE_CONVERSATION_REF, _create_conversation_command(title="cold start")
        )
        == []
    )


@pytest.mark.parametrize(
    "stated",
    (
        ("branchId",),
        ("expectedHeadMessageId",),
        ("expectedHeadVersion",),
        ("branchId", "expectedHeadMessageId"),
        ("branchId", "expectedHeadVersion"),
        ("expectedHeadMessageId", "expectedHeadVersion"),
    ),
    ids=lambda stated: "+".join(stated),
)
def test_a_partial_expected_head_group_fails_the_frozen_command_schema(
    stated: tuple[str, ...],
) -> None:
    partial = {
        "branchId": BRANCH_ID,
        "expectedHeadMessageId": ROOT_MESSAGE_ID,
        "expectedHeadVersion": 1,
    }
    document = _first_send_command(**{field: partial[field] for field in stated})

    assert _schema_errors(_SUBMIT_MESSAGE_REF, document) != []


def test_the_widened_schema_still_refuses_what_it_always_refused() -> None:
    """Widening the head group is the only thing that moved: a document missing a
    member outside it is refused exactly as before."""
    for dropped in ("editableParts", "attachmentReferences", "contextReferences", "actorId"):
        document = {
            key: value
            for key, value in _first_send_command().items()
            if key != dropped
        }
        assert _schema_errors(_SUBMIT_MESSAGE_REF, document) != [], dropped
    assert _schema_errors(_SUBMIT_MESSAGE_REF, _first_send_command(title="nope")) != []
