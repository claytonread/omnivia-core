"""W5 GB-05: offline queue commands, drain, and the authoritative queue snapshot.

Reuses the GB-01 harness (`test_chat_submit_message_resolver.py`) for its
dispatcher, workspace/actor/conversation fixtures and its `seeded` conversation
rather than re-deriving them, so a fixture drift between the two suites is
impossible.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_v06_5_s0_mutation_foundation as s0
from jsonschema import Draft202012Validator
from omnivia_core_runtime.service.chat_generation import claim_queued_generation
from omnivia_core_runtime.service.chat_snapshot import resolve_chat_snapshot
from omnivia_core_runtime.service.operations import OperationContext, OperationError
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from test_chat_submit_message_resolver import (
    _SCHEMA_REGISTRY,
    ACTOR_ID,
    BASE_US,
    BRANCH_ID,
    CHAT_TABLES,
    CONVERSATION_ID,
    GRAPH_REVISION,
    PRINCIPAL,
    ROOT_MESSAGE_ID,
    SEEDED_SEQUENCE,
    WORKSPACE_ID,
    _counts,
    _dispatcher,
    _request,
    _snapshot_schema_errors,
    _submit_command,
    _submit_queued,
    owned,
    seeded,
)

from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION
from omnivia_core.contracts.v1 import (
    ErrorResponseEnvelope,
    SuccessResponseEnvelope,
    get_operation_metadata,
)
from omnivia_core.contracts.v1.generated import ChatSnapshotInput

__all__ = ["owned", "seeded"]  # re-exported fixtures

_SNAPSHOT_ENTRY = get_operation_metadata("chat.snapshot")
_BRIDGE_SNAPSHOT_ITEM_REF = (
    "https://contracts.omnivia.dev/chat/v1/bridge.schema.json#/$defs/BridgeSnapshotItem"
)


def _schema_errors(ref: str, document: Any) -> list[str]:
    validator = Draft202012Validator({"$ref": ref}, registry=_SCHEMA_REGISTRY)
    return [error.message for error in validator.iter_errors(document)]


def _enqueue_command(
    *,
    command_id: str = "cmd-gb05-enqueue",
    branch_id: str = BRANCH_ID,
    actor_id: str = PRINCIPAL,
    text: str = "queued offline",
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "branchId": branch_id,
        "actorId": actor_id,
        "editableParts": [{"type": "text", "payload": {"text": text}}],
        "attachmentReferences": [],
        "contextReferences": [],
    }
    command.update(extra)
    return command


def _update_queue_command(
    *,
    command_id: str = "cmd-gb05-update",
    queued_submission_id: str,
    expected_version: int = 1,
    text: str = "edited offline",
    actor_id: str = PRINCIPAL,
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": actor_id,
        "queuedSubmissionId": queued_submission_id,
        "editableParts": [{"type": "text", "payload": {"text": text}}],
        "expectedVersion": expected_version,
    }
    command.update(extra)
    return command


def _reorder_command(
    *,
    command_id: str,
    queued_submission_id: str,
    target_position: int,
    expected_version: int,
    actor_id: str = PRINCIPAL,
) -> dict[str, Any]:
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": actor_id,
        "queuedSubmissionId": queued_submission_id,
        "targetPosition": target_position,
        "expectedVersion": expected_version,
    }


def _cancel_command(*, command_id: str, queued_submission_id: str, actor_id: str = PRINCIPAL) -> dict[str, Any]:
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": actor_id,
        "queuedSubmissionId": queued_submission_id,
    }


def _enqueue(
    holder: m1.Owned,
    *,
    command_id: str = "cmd-gb05-enqueue",
    text: str = "queued offline",
    request_id: str | None = None,
    provider_route: Mapping[str, str] | None = None,
) -> SuccessResponseEnvelope:
    command = _enqueue_command(command_id=command_id, text=text)
    if provider_route is not None:
        command["providerRoute"] = dict(provider_route)
    response = _dispatcher(holder).dispatch(
        _request(
            command,
            command_name="EnqueueMessage",
            idempotency_key=f"idem-{command_id}",
            request_id=request_id or f"req-{command_id}",
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    return response


def _seed_foreign_row(
    holder: m1.Owned,
    *,
    queued_submission_id: str,
    queue_position: int,
    actor_id: str = "actor-gb05-other",
    text: str = "not mine",
) -> None:
    """Write a queued row directly, as another actor's own request would have.

    `EnqueueMessage` always requires `actorId == context.principal`, so a second
    actor's row can only be produced here the way it would be in production: by
    that actor's own request, simulated by writing the row directly rather than
    through this fixture's single-principal dispatcher.
    """
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.append_queued_submission(
            queued_submission_id=queued_submission_id,
            conversation_id=CONVERSATION_ID,
            actor_id=actor_id,
            queue_sequence=queue_position,
            branch_id=BRANCH_ID,
            editable_parts=({"type": "text", "visibility": "standard", "payload": {"text": text}},),
            references=(),
            idempotency_key=queued_submission_id.removesuffix(".sub"),
            created_at_us=BASE_US + queue_position,
            updated_at_us=BASE_US + queue_position,
        )
        writer.insert_queue_order_projection(
            queued_submission_id=queued_submission_id,
            conversation_id=CONVERSATION_ID,
            queue_position=queue_position,
            updated_by_actor_id=actor_id,
            updated_at_us=BASE_US + queue_position,
        )


def _give_principal_a_view_state(holder: m1.Owned, *, actor_id: str = PRINCIPAL) -> None:
    """A `chat.snapshot` answers only where the actor has view state (REF-042 §15.1).

    `seeded` (GB-01) writes its conversation, message, branch and head event
    directly rather than through `SubmitMessage`, so it -- like this restart
    fixture's own direct seed -- opens no view state for any actor. These tests
    read the offline queue, not the branch path, so they only need one to exist.
    """
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.insert_view_state(
            conversation_id=CONVERSATION_ID,
            actor_id=actor_id,
            active_branch_id=BRANCH_ID,
            last_seen_graph_revision=GRAPH_REVISION,
            schema_version=1,
            updated_at_us=BASE_US + 5,
        )


def _snapshot_context(request_id: str, *, actor_id: str = PRINCIPAL) -> OperationContext:
    return OperationContext(
        request=s0.envelope_for(
            _SNAPSHOT_ENTRY,
            operation_input={
                "conversation_id": CONVERSATION_ID,
                "snapshot_query": {
                    "requestId": request_id,
                    "workspaceId": WORKSPACE_ID,
                    "conversationId": CONVERSATION_ID,
                    "actorId": actor_id,
                },
            },
            request_id=request_id,
            workspace_id=WORKSPACE_ID,
        ),
        principal=actor_id,
        workspace_id=WORKSPACE_ID,
        granted_operations=frozenset({"chat.snapshot"}),
    )


def _snapshot_input(request_id: str, *, actor_id: str = PRINCIPAL) -> ChatSnapshotInput:
    return ChatSnapshotInput(
        conversation_id=CONVERSATION_ID,
        snapshot_query={
            "requestId": request_id,
            "workspaceId": WORKSPACE_ID,
            "conversationId": CONVERSATION_ID,
            "actorId": actor_id,
        },
    )


def _snapshot(holder: m1.Owned, *, request_id: str, actor_id: str = PRINCIPAL) -> Mapping[str, Any]:
    return resolve_chat_snapshot(
        holder.connection,
        _snapshot_input(request_id, actor_id=actor_id),
        _snapshot_context(request_id, actor_id=actor_id),
    )["snapshot"]


# --- 1. EnqueueMessage writes only queue + order, and replays idempotently ---------


def test_enqueue_writes_only_queue_and_order_rows_and_replays_idempotently(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    response = _enqueue(seeded)

    after = _counts(seeded)
    delta = {table: after[table] - before[table] for table in CHAT_TABLES}
    assert {table: n for table, n in delta.items() if n} == {
        "omnivia_chat_queued_submissions": 1,
        "omnivia_chat_queue_order_projection": 1,
    }
    assert response.result["command_result"]["resultRef"] == "queued-submission:cmd-gb05-enqueue.sub"

    queued = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-enqueue.sub"
    )
    assert queued is not None
    assert queued.state == "queued"
    assert queued.actor_id == PRINCIPAL
    assert queued.submitted_message_id is None
    assert queued.submitted_generation_job_id is None

    # No generation job exists yet: an enqueued row is not generation-executable.
    assert chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID) is None

    replay_before = _counts(seeded)
    replay = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(),
            command_name="EnqueueMessage",
            idempotency_key="idem-cmd-gb05-enqueue",
            request_id="req-cmd-gb05-enqueue",
        )
    )
    assert isinstance(replay, SuccessResponseEnvelope), replay
    assert replay.result == response.result
    # The mutation seam itself records one execution row per replayed attempt
    # (`test_gb01_submit_replay_returns_stored_result_without_duplicate_rows`);
    # every domain write is otherwise unchanged.
    assert _counts(seeded) == {
        **replay_before,
        s0.EXECUTIONS_TABLE: replay_before[s0.EXECUTIONS_TABLE] + 1,
    }


# --- 2. strict refusal paths write nothing ------------------------------------------


def test_enqueue_refuses_a_foreign_actor_before_writing(seeded: m1.Owned) -> None:
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(actor_id=ACTOR_ID),
            command_name="EnqueueMessage",
            idempotency_key="idem-gb05-foreign-actor",
            request_id="req-gb05-foreign-actor",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_enqueue_refuses_an_unopened_branch_without_an_existence_oracle(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(branch_id="branch-does-not-exist"),
            command_name="EnqueueMessage",
            idempotency_key="idem-gb05-no-branch",
            request_id="req-gb05-no-branch",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_enqueue_with_a_nonempty_reference_stays_dependency_unavailable(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(attachmentReferences=[{"referenceId": "att-1"}]),
            command_name="EnqueueMessage",
            idempotency_key="idem-gb05-attach",
            request_id="req-gb05-attach",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "dependency_unavailable"
    assert _counts(seeded) == before


def test_enqueue_malformed_editable_parts_refuses_before_writing(seeded: m1.Owned) -> None:
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(editableParts=[]),
            command_name="EnqueueMessage",
            idempotency_key="idem-gb05-empty-parts",
            request_id="req-gb05-empty-parts",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_enqueue_and_update_refuse_parts_too_large_to_store_before_writing(seeded: m1.Owned) -> None:
    stored_empty = '[{"payload":{"text":""},"type":"text","visibility":"standard"}]'
    over = "a" * (chat.MAX_EDITABLE_PARTS_JSON_BYTES - len(stored_empty) + 1)
    before = _counts(seeded)
    enqueued = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(text=over),
            command_name="EnqueueMessage",
            idempotency_key="idem-gb05-over",
            request_id="req-gb05-over",
        )
    )
    assert isinstance(enqueued, ErrorResponseEnvelope) and enqueued.error.code == "invalid_request"
    assert _counts(seeded) == before

    _enqueue(seeded)
    queued = _counts(seeded)
    updated = _dispatcher(seeded).dispatch(
        _request(
            _update_queue_command(queued_submission_id="cmd-gb05-enqueue.sub", text=over),
            command_name="UpdateQueuedSubmission",
            idempotency_key="idem-gb05-update-over",
            request_id="req-gb05-update-over",
        )
    )
    assert isinstance(updated, ErrorResponseEnvelope) and updated.error.code == "invalid_request"
    assert _counts(seeded) == queued


def test_a_lone_surrogate_in_caller_text_is_refused_before_writing(seeded: m1.Owned) -> None:
    lone = "a\ud800b"
    _enqueue(seeded)
    draft = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": "cmd-surrogate-draft",
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": PRINCIPAL,
        "mode": "normal",
        "text": lone,
        "attachmentReferences": [],
        "contextReferences": [],
    }
    rename = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": "cmd-surrogate-rename",
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": PRINCIPAL,
        "title": lone,
    }
    commands = {
        "SubmitMessage": _submit_command(
            command_id="cmd-surrogate-submit",
            editable_parts=({"type": "text", "payload": {"text": lone}},),
        ),
        "EnqueueMessage": _enqueue_command(command_id="cmd-surrogate-enqueue", text=lone),
        "UpdateQueuedSubmission": _update_queue_command(
            command_id="cmd-surrogate-update", queued_submission_id="cmd-gb05-enqueue.sub", text=lone
        ),
        "SaveDraft": draft,
        "RenameConversation": rename,
    }
    before = _counts(seeded)
    for name, command in commands.items():
        response = _dispatcher(seeded).dispatch(
            _request(
                command,
                command_name=name,
                idempotency_key=command["commandId"],
                request_id=f"req-{command['commandId']}",
            )
        )
        assert isinstance(response, ErrorResponseEnvelope), (name, response)
        assert (name, response.error.code) == (name, "invalid_request")
        assert "lone surrogate" in response.error.message, (name, response.error.message)
    assert _counts(seeded) == before


# --- 3. UpdateQueuedSubmission changes only content + version -----------------------


def test_update_queued_submission_changes_only_content_and_version(seeded: m1.Owned) -> None:
    _enqueue(seeded)
    before = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-enqueue.sub"
    )
    assert before is not None

    response = _dispatcher(seeded).dispatch(
        _request(
            _update_queue_command(
                queued_submission_id="cmd-gb05-enqueue.sub", expected_version=1, text="revised"
            ),
            command_name="UpdateQueuedSubmission",
            idempotency_key="idem-gb05-update",
            request_id="req-gb05-update",
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response

    after = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-enqueue.sub"
    )
    assert after is not None
    assert after.version == before.version + 1
    assert after.editable_parts[0]["payload"]["text"] == "revised"
    # Identity, order, branch and idempotency are untouched.
    assert after.queue_sequence == before.queue_sequence
    assert after.branch_id == before.branch_id
    assert after.idempotency_key == before.idempotency_key
    assert after.state == "queued"


def test_update_queued_submission_stale_version_conflicts_without_writes(
    seeded: m1.Owned,
) -> None:
    _enqueue(seeded)
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _update_queue_command(queued_submission_id="cmd-gb05-enqueue.sub", expected_version=2),
            command_name="UpdateQueuedSubmission",
            idempotency_key="idem-gb05-update-stale",
            request_id="req-gb05-update-stale",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_update_queued_submission_after_claim_conflicts_without_writes(
    seeded: m1.Owned,
) -> None:
    _enqueue(seeded)
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb05-enqueue.sub",
        generation_job_id="cmd-gb05-enqueue.gen",
        generation_attempt_id="cmd-gb05-enqueue.attempt1",
        trigger_message_id=ROOT_MESSAGE_ID,
        lease_owner="runner-gb05",
        now_us=BASE_US + 2_000_000,
    )
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _update_queue_command(queued_submission_id="cmd-gb05-enqueue.sub", expected_version=1),
            command_name="UpdateQueuedSubmission",
            idempotency_key="idem-gb05-update-claimed",
            request_id="req-gb05-update-claimed",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_update_queued_submission_after_drain_conflicts_without_writes(
    seeded: m1.Owned,
) -> None:
    """Once `SubmitMessage.fromQueuedSubmissionId` opens this row's correlated
    generation job, the row is executable and its content is frozen -- even
    though the row itself stays `queued` (drained, not yet claimed).
    """
    _enqueue(seeded, command_id="cmd-gb05-drain-freeze", text="freeze me")
    drain = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-drain-freeze-drain",
                message_id="cmd-gb05-drain-freeze-drain.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "freeze me"}},),
                fromQueuedSubmissionId="cmd-gb05-drain-freeze.sub",
            ),
            idempotency_key="idem-gb05-drain-freeze-drain",
            request_id="req-gb05-drain-freeze-drain",
        )
    )
    assert isinstance(drain, SuccessResponseEnvelope), drain

    before = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-drain-freeze.sub"
    )
    assert before is not None
    assert before.state == "queued"  # drained but not yet claimed
    assert chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID) is not None
    before_counts = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _update_queue_command(queued_submission_id="cmd-gb05-drain-freeze.sub", expected_version=1),
            command_name="UpdateQueuedSubmission",
            idempotency_key="idem-gb05-update-after-drain",
            request_id="req-gb05-update-after-drain",
            # The drain's own sequence: a stale one is refused before the row is read.
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before_counts

    after = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-drain-freeze.sub"
    )
    assert after is not None
    assert after.version == before.version
    assert after.editable_parts == before.editable_parts


def _opened_by_a_drain(holder: m1.Owned) -> str:
    """An `EnqueueMessage` row a later `SubmitMessage` drained; returns its actor."""
    _enqueue(holder, command_id="cmd-gb05-open", text="open job")
    drain = _dispatcher(holder).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-open-drain",
                message_id="cmd-gb05-open.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "open job"}},),
                fromQueuedSubmissionId="cmd-gb05-open.sub",
            ),
            idempotency_key="idem-gb05-open-drain",
            request_id="req-gb05-open-drain",
        )
    )
    assert isinstance(drain, SuccessResponseEnvelope), drain
    return PRINCIPAL


def _opened_by_a_submit(holder: m1.Owned) -> str:
    """A row `SubmitMessage` wrote in the same commit as its job; returns its actor."""
    _submit_queued(
        holder,
        command_id="cmd-gb05-open",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    return ACTOR_ID


@pytest.mark.parametrize(
    ("command_name", "command"),
    [
        (
            "CancelQueuedSubmission",
            lambda actor_id: _cancel_command(
                command_id="cmd-gb05-touch-open",
                queued_submission_id="cmd-gb05-open.sub",
                actor_id=actor_id,
            ),
        ),
        (
            "UpdateQueuedSubmission",
            lambda actor_id: _update_queue_command(
                command_id="cmd-gb05-touch-open",
                queued_submission_id="cmd-gb05-open.sub",
                expected_version=1,
                actor_id=actor_id,
            ),
        ),
    ],
    ids=["cancel", "update"],
)
@pytest.mark.parametrize(
    "open_job", [_opened_by_a_drain, _opened_by_a_submit], ids=["drained", "submitted"]
)
def test_a_dispatched_row_is_neither_cancelled_nor_edited_and_stays_claimable(
    seeded: m1.Owned, open_job: Any, command_name: str, command: Any
) -> None:
    """A row stays `queued` from the commit that opens its job until a worker claims
    it. A cancel in that window would strand the job: the executable read needs the
    row `queued`, and the fork read skips every job a queue row names. So dispatch
    has won: the cancel answers that, naming the job, and the edit is refused.
    """
    actor_id = open_job(seeded)
    before = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-open.sub"
    )
    assert before is not None
    assert before.state == "queued"
    before_counts = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            command(actor_id),
            command_name=command_name,
            idempotency_key="idem-gb05-touch-open",
            request_id="req-gb05-touch-open",
            # Current after the send, so only the open job can refuse this command.
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    if command_name == "CancelQueuedSubmission":
        assert isinstance(response, SuccessResponseEnvelope), response
        assert response.result["command_result"] == {
            "commandId": "cmd-gb05-touch-open",
            "status": "conflict",
            "resultRef": "generation:cmd-gb05-open.gen",
        }
        # Settled, so the seam keeps its own audit and idempotency rows; no chat row.
        after_counts = _counts(seeded)
        assert {t: after_counts[t] for t in CHAT_TABLES} == {t: before_counts[t] for t in CHAT_TABLES}
    else:
        assert isinstance(response, ErrorResponseEnvelope), response
        assert response.error.code == "conflict"
        assert _counts(seeded) == before_counts
    assert (
        chat.read_queued_submission(
            seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-open.sub"
        )
        == before
    )

    executable = chat.read_next_executable_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID
    )
    assert executable is not None
    assert executable.queued_submission_id == "cmd-gb05-open.sub"
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb05-open.sub",
        generation_job_id="cmd-gb05-open.gen",
        generation_attempt_id="cmd-gb05-open.attempt1",
        trigger_message_id="cmd-gb05-open.msg",
        lease_owner="runner-gb05",
        now_us=BASE_US + 2_000_000,
    )
    claimed = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-open.sub"
    )
    assert claimed is not None
    assert claimed.state == "submitted"
    assert claimed.submitted_generation_job_id == "cmd-gb05-open.gen"


def _cancel(holder: m1.Owned, row: str, command_id: str, *, sequence: int) -> Any:
    return _dispatcher(holder).dispatch(
        _request(
            _cancel_command(command_id=command_id, queued_submission_id=row),
            command_name="CancelQueuedSubmission",
            idempotency_key=f"idem-{command_id}",
            request_id=f"req-{command_id}",
            expected_sequence=sequence,
        )
    )


def test_cancel_and_dispatch_race_either_way_and_the_answer_survives_a_restart(
    tmp_path,
) -> None:
    """Cancel first: the row is cancelled and a later drain opens no job. Dispatch
    first: the cancel writes nothing and names the job, before and after a restart
    and after the claim, and the job stays claimable throughout."""
    path = tmp_path / "gb05-cancel-race.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        _seed_restart_workspace(holder)
        _enqueue(holder, command_id="cmd-gb05-race-cancelled", text="cancel wins")
        _enqueue(holder, command_id="cmd-gb05-race-sent", text="dispatch wins")

        cancelled = _cancel(holder, "cmd-gb05-race-cancelled.sub", "cmd-gb05-race-c1", sequence=SEEDED_SEQUENCE)
        assert isinstance(cancelled, SuccessResponseEnvelope), cancelled
        assert cancelled.result["command_result"]["status"] == "completed"
        late = _dispatcher(holder).dispatch(
            _request(
                _submit_command(
                    command_id="cmd-gb05-race-late-drain",
                    message_id="cmd-gb05-race-late-drain.msg",
                    actorId=PRINCIPAL,
                    editable_parts=({"type": "text", "payload": {"text": "cancel wins"}},),
                    fromQueuedSubmissionId="cmd-gb05-race-cancelled.sub",
                ),
                idempotency_key="idem-gb05-race-late-drain",
                request_id="req-gb05-race-late-drain",
            )
        )
        assert isinstance(late, ErrorResponseEnvelope), late
        assert late.error.code == "conflict"
        assert (
            holder.connection.execute(
                "SELECT count(*) FROM omnivia_chat_generation_jobs WHERE idempotency_key = ?",
                ("cmd-gb05-race-cancelled",),
            ).fetchone()[0]
            == 0
        )

        drain = _dispatcher(holder).dispatch(
            _request(
                _submit_command(
                    command_id="cmd-gb05-race-drain",
                    message_id="cmd-gb05-race-sent.msg",
                    actorId=PRINCIPAL,
                    editable_parts=({"type": "text", "payload": {"text": "dispatch wins"}},),
                    fromQueuedSubmissionId="cmd-gb05-race-sent.sub",
                ),
                idempotency_key="idem-gb05-race-drain",
                request_id="req-gb05-race-drain",
            )
        )
        assert isinstance(drain, SuccessResponseEnvelope), drain
    finally:
        holder.connection.close()

    reopened = m1.take_ownership(path)
    try:
        before = chat.read_queued_submission(
            reopened.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-race-sent.sub"
        )
        answer = _cancel(reopened, "cmd-gb05-race-sent.sub", "cmd-gb05-race-c2", sequence=SEEDED_SEQUENCE + 1)
        assert isinstance(answer, SuccessResponseEnvelope), answer
        assert answer.result["command_result"] == {
            "commandId": "cmd-gb05-race-c2",
            "status": "conflict",
            "resultRef": "generation:cmd-gb05-race-sent.gen",
        }
        assert (
            chat.read_queued_submission(
                reopened.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-race-sent.sub"
            )
            == before
        )

        claim_queued_generation(
            reopened.connection,
            reopened.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=reopened.generation,
            queued_submission_id="cmd-gb05-race-sent.sub",
            generation_job_id="cmd-gb05-race-sent.gen",
            generation_attempt_id="cmd-gb05-race-sent.attempt1",
            trigger_message_id="cmd-gb05-race-sent.msg",
            lease_owner="runner-gb05",
            now_us=BASE_US + 3_000_000,
        )
        after_claim = _cancel(reopened, "cmd-gb05-race-sent.sub", "cmd-gb05-race-c3", sequence=SEEDED_SEQUENCE + 1)
        assert isinstance(after_claim, SuccessResponseEnvelope), after_claim
        assert after_claim.result["command_result"]["resultRef"] == "generation:cmd-gb05-race-sent.gen"
        assert after_claim.result["command_result"]["status"] == "conflict"
        submitted = chat.read_queued_submission(
            reopened.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-race-sent.sub"
        )
        assert submitted is not None
        assert submitted.state == "submitted"

        again = _cancel(reopened, "cmd-gb05-race-cancelled.sub", "cmd-gb05-race-c4", sequence=SEEDED_SEQUENCE + 1)
        assert isinstance(again, ErrorResponseEnvelope), again
        assert again.error.code == "conflict"
    finally:
        reopened.connection.close()


def _another_rows_job(holder: m1.Owned) -> int:
    """A sent message's job beside the pending row; returns the conversation sequence."""
    _submit_queued(
        holder,
        command_id="cmd-gb05-sent",
        expected_head_message_id=ROOT_MESSAGE_ID,
        expected_head_version=1,
        expected_sequence=SEEDED_SEQUENCE,
    )
    return SEEDED_SEQUENCE + 1


OTHER_CONVERSATION_ID = "conv-gb05-other"


def _a_same_keyed_job_elsewhere(holder: m1.Owned) -> int:
    """A job in another conversation carrying the pending row's key: not its job."""
    _another_conversation(holder)
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.append_generation_job(
            generation_job_id="job-gb05-other",
            conversation_id=OTHER_CONVERSATION_ID,
            branch_id="branch-gb05-other",
            trigger_message_id="msg-gb05-other-root",
            graph_revision_observed=GRAPH_REVISION,
            idempotency_key="cmd-gb05-pending",
            schema_version=1,
            created_at_us=BASE_US + 23,
            updated_at_us=BASE_US + 23,
        )
        writer.insert_generation_job_status_projection(
            generation_job_id="job-gb05-other",
            conversation_id=OTHER_CONVERSATION_ID,
            state="queued",
            updated_at_us=BASE_US + 23,
        )
    return SEEDED_SEQUENCE


def _another_conversation(holder: m1.Owned) -> None:
    """A second active conversation (sequence 1) with its own branch."""
    other = OTHER_CONVERSATION_ID
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.append_conversation(
            conversation_id=other,
            state="active",
            graph_revision=GRAPH_REVISION,
            latest_conversation_sequence=1,
            schema_version=1,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 20,
            updated_at_us=BASE_US + 20,
        )
        writer.append_message(
            message_id="msg-gb05-other-root",
            conversation_id=other,
            role="user",
            author_type="human",
            author_id=PRINCIPAL,
            conversation_sequence=1,
            schema_version=1,
            content_hash="sha256:" + "c" * 64,
            completion_status="complete",
            visibility="standard",
            created_at_us=BASE_US + 21,
            committed_at_us=BASE_US + 21,
        )
        writer.append_branch(
            branch_id="branch-gb05-other",
            conversation_id=other,
            origin_kind="original",
            initial_head_message_id="msg-gb05-other-root",
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 22,
            created_conversation_sequence=1,
            schema_version=1,
        )


@pytest.mark.parametrize("mismatch", ["actor", "conversation"])
@pytest.mark.parametrize("dispatched", [False, True], ids=["waiting", "dispatched"])
def test_a_cancel_naming_another_actor_or_conversation_touches_nothing_and_names_no_job(
    seeded: m1.Owned, dispatched: bool, mismatch: str
) -> None:
    if dispatched:
        _opened_by_a_drain(seeded)
    else:
        _enqueue(seeded, command_id="cmd-gb05-open", text="open job")
    _another_conversation(seeded)
    before = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-open.sub"
    )
    before_counts = _counts(seeded)
    command = _cancel_command(
        command_id="cmd-gb05-cancel-foreign",
        queued_submission_id="cmd-gb05-open.sub",
        actor_id=ACTOR_ID if mismatch == "actor" else PRINCIPAL,
    )
    expected: dict[str, Any] = {
        "conversation_id": CONVERSATION_ID,
        "graph_revision": GRAPH_REVISION,
        "latest_conversation_sequence": SEEDED_SEQUENCE + (1 if dispatched else 0),
    }
    if mismatch == "conversation":
        # A real, current conversation the row does not belong to.
        command["conversationId"] = OTHER_CONVERSATION_ID
        expected = {
            "conversation_id": OTHER_CONVERSATION_ID,
            "graph_revision": GRAPH_REVISION,
            "latest_conversation_sequence": 1,
        }

    response = _dispatcher(seeded).dispatch(
        _request(
            command,
            command_name="CancelQueuedSubmission",
            idempotency_key="idem-gb05-cancel-foreign",
            request_id="req-gb05-cancel-foreign",
            expected_conversation=expected,
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert "generation" not in response.error.message
    assert _counts(seeded) == before_counts
    assert (
        chat.read_queued_submission(
            seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-open.sub"
        )
        == before
    )


def _a_same_keyed_job_on_a_fork(holder: m1.Owned) -> int:
    """A fork command that reused the pending row's command id: its job carries the
    row's key on the fork branch, so the claim can never take the row with it."""
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.append_branch(
            branch_id="branch-gb05-reused",
            conversation_id=CONVERSATION_ID,
            origin_kind="explicit_fork",
            initial_head_message_id=ROOT_MESSAGE_ID,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 30,
            created_conversation_sequence=SEEDED_SEQUENCE,
            schema_version=1,
        )
        writer.append_generation_job(
            generation_job_id="cmd-gb05-pending.gen",
            conversation_id=CONVERSATION_ID,
            branch_id="branch-gb05-reused",
            trigger_message_id=ROOT_MESSAGE_ID,
            graph_revision_observed=GRAPH_REVISION,
            idempotency_key="cmd-gb05-pending",
            schema_version=1,
            created_at_us=BASE_US + 31,
            updated_at_us=BASE_US + 31,
        )
    return SEEDED_SEQUENCE


@pytest.mark.parametrize("command_name", ["CancelQueuedSubmission", "UpdateQueuedSubmission"])
@pytest.mark.parametrize(
    "beside",
    [_another_rows_job, _a_same_keyed_job_elsewhere, _a_same_keyed_job_on_a_fork],
    ids=["other-row", "other-conversation", "fork-branch"],
)
def test_a_pending_row_is_cancelled_or_edited_beside_jobs_that_are_not_its_own(
    seeded: m1.Owned, beside: Any, command_name: str
) -> None:
    _enqueue(seeded, command_id="cmd-gb05-pending", text="not sent yet")
    sequence = beside(seeded)
    command = (
        _cancel_command(command_id="cmd-gb05-touch-pending", queued_submission_id="cmd-gb05-pending.sub")
        if command_name == "CancelQueuedSubmission"
        else _update_queue_command(
            command_id="cmd-gb05-touch-pending",
            queued_submission_id="cmd-gb05-pending.sub",
            expected_version=1,
            text="still not sent",
        )
    )

    response = _dispatcher(seeded).dispatch(
        _request(
            command,
            command_name=command_name,
            idempotency_key="idem-gb05-touch-pending",
            request_id="req-gb05-touch-pending",
            expected_sequence=sequence,
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    after = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-pending.sub"
    )
    assert after is not None
    if command_name == "UpdateQueuedSubmission":
        assert after.version == 2
        assert after.editable_parts[0]["payload"]["text"] == "still not sent"
        return
    assert after.state == "cancelled"
    # A cancelled row leaves the executable read, so a row the claim could never
    # take (the fork-branch case) no longer holds the worker up.
    executable = chat.read_next_executable_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID
    )
    assert executable is None or executable.queued_submission_id != "cmd-gb05-pending.sub"


# --- 4. Reorder never moves a cross-actor or terminal row ---------------------------


def test_reorder_never_moves_a_cross_actor_row(seeded: m1.Owned) -> None:
    _enqueue(seeded, command_id="cmd-gb05-mine-1", text="mine one")
    _enqueue(seeded, command_id="cmd-gb05-mine-2", text="mine two")
    _seed_foreign_row(seeded, queued_submission_id="cmd-gb05-foreign.sub", queue_position=3)

    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _reorder_command(
                command_id="cmd-gb05-reorder-onto-foreign",
                queued_submission_id="cmd-gb05-mine-1.sub",
                target_position=3,
                expected_version=1,
            ),
            command_name="ReorderQueuedSubmission",
            idempotency_key="idem-gb05-reorder-onto-foreign",
            request_id="req-gb05-reorder-onto-foreign",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before

    mine_1 = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-mine-1.sub"
    )
    foreign = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-foreign.sub"
    )
    assert mine_1 is not None and mine_1.queue_position == 1
    assert foreign is not None and foreign.queue_position == 3

    # Reordering within the caller's own active rows still works.
    ok = _dispatcher(seeded).dispatch(
        _request(
            _reorder_command(
                command_id="cmd-gb05-reorder-own",
                queued_submission_id="cmd-gb05-mine-2.sub",
                target_position=1,
                expected_version=1,
            ),
            command_name="ReorderQueuedSubmission",
            idempotency_key="idem-gb05-reorder-own",
            request_id="req-gb05-reorder-own",
        )
    )
    assert isinstance(ok, SuccessResponseEnvelope), ok
    mine_1_after = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-mine-1.sub"
    )
    mine_2_after = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-mine-2.sub"
    )
    foreign_after = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-foreign.sub"
    )
    assert mine_2_after is not None and mine_2_after.queue_position == 1
    assert mine_1_after is not None and mine_1_after.queue_position == 2
    assert foreign_after is not None and foreign_after.queue_position == 3


def test_reorder_between_own_positions_fails_closed_crossing_an_outsiders_position(
    seeded: m1.Owned,
) -> None:
    """Moving between two of the caller's own positions can still cross an
    outsider-held intermediate position; the shift must refuse closed rather
    than colliding with that position's storage-level uniqueness.
    """
    _enqueue(seeded, command_id="cmd-gb05-cross-1", text="cross one")
    _seed_foreign_row(seeded, queued_submission_id="cmd-gb05-cross-mid.sub", queue_position=2)
    _enqueue(seeded, command_id="cmd-gb05-cross-3", text="cross three")

    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _reorder_command(
                command_id="cmd-gb05-reorder-cross",
                queued_submission_id="cmd-gb05-cross-1.sub",
                target_position=3,
                expected_version=1,
            ),
            command_name="ReorderQueuedSubmission",
            idempotency_key="idem-gb05-reorder-cross",
            request_id="req-gb05-reorder-cross",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before

    one = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-cross-1.sub"
    )
    mid = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-cross-mid.sub"
    )
    three = chat.read_queue_order_projection(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-cross-3.sub"
    )
    assert one is not None and one.queue_position == 1 and one.version == 1
    assert mid is not None and mid.queue_position == 2 and mid.version == 1
    assert three is not None and three.queue_position == 3 and three.version == 1


# --- 5. Cancel removes the row from active snapshot/executable selection ------------


def test_cancel_removes_row_from_snapshot_without_deleting_it(seeded: m1.Owned) -> None:
    _enqueue(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _cancel_command(command_id="cmd-gb05-cancel", queued_submission_id="cmd-gb05-enqueue.sub"),
            command_name="CancelQueuedSubmission",
            idempotency_key="idem-gb05-cancel",
            request_id="req-gb05-cancel",
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response

    queued = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-enqueue.sub"
    )
    assert queued is not None  # never deleted
    assert queued.state == "cancelled"
    assert (
        chat.read_active_queue_for_actor(
            seeded.connection,
            workspace_id=WORKSPACE_ID,
            conversation_id=CONVERSATION_ID,
            actor_id=PRINCIPAL,
        )
        == ()
    )
    assert chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID) is None

    _give_principal_a_view_state(seeded)
    snapshot = _snapshot(seeded, request_id="req-gb05-cancel-snapshot")
    assert "queuedSubmissions" not in snapshot


# --- 6. Pre-submit rows survive reconstruction, appear FIFO, don't block drain -------


def _seed_restart_workspace(holder: m1.Owned) -> None:
    """The GB-01 conversation, message, branch and head event, written directly.

    `seeded` is connection-scoped, and these tests need a workspace file that
    outlives one connection, so the same rows are written here against a holder
    the caller owns.
    """
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.append_conversation(
            conversation_id=CONVERSATION_ID,
            state="active",
            graph_revision=GRAPH_REVISION,
            latest_conversation_sequence=0,
            schema_version=1,
            created_by_actor_id=PRINCIPAL,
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
            author_id=PRINCIPAL,
            conversation_sequence=SEEDED_SEQUENCE,
            schema_version=1,
            content_hash="sha256:" + "a" * 64,
            completion_status="complete",
            visibility="standard",
            created_at_us=BASE_US + 2,
            committed_at_us=BASE_US + 2,
        )
        writer.append_branch(
            branch_id=BRANCH_ID,
            conversation_id=CONVERSATION_ID,
            origin_kind="original",
            initial_head_message_id=ROOT_MESSAGE_ID,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 4,
            created_conversation_sequence=SEEDED_SEQUENCE,
            schema_version=1,
        )
        writer.append_branch_head_event(
            event_id="head-event-gb05-restart",
            conversation_id=CONVERSATION_ID,
            branch_id=BRANCH_ID,
            head_version=1,
            previous_head_message_id=None,
            new_head_message_id=ROOT_MESSAGE_ID,
            cause="branch_created",
            command_id="command-gb05-restart-seed",
            graph_revision=GRAPH_REVISION,
            conversation_sequence=SEEDED_SEQUENCE,
            actor_id=PRINCIPAL,
            occurred_at_us=BASE_US + 4,
            schema_version=1,
        )


def test_pre_submit_rows_survive_reconnection_and_dont_block_executable_work(tmp_path) -> None:
    path = tmp_path / "gb05-restart.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        _seed_restart_workspace(holder)
        _give_principal_a_view_state(holder)
        _enqueue(holder, command_id="cmd-gb05-restart-1", text="offline one")
        _enqueue(holder, command_id="cmd-gb05-restart-2", text="offline two")
        # No job exists for either row yet, so nothing is executable.
        assert chat.read_next_executable_queued_submission(holder.connection, workspace_id=WORKSPACE_ID) is None
    finally:
        holder.connection.close()

    # Simulate a process restart: close and reopen a connection to the same file.
    reopened = m1.take_ownership(path)
    try:
        entries = chat.read_active_queue_for_actor(
            reopened.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=PRINCIPAL
        )
        assert [entry.submission.queued_submission_id for entry in entries] == [
            "cmd-gb05-restart-1.sub",
            "cmd-gb05-restart-2.sub",
        ]
        assert [entry.order.queue_position for entry in entries] == [1, 2]
        for entry in entries:
            assert entry.submission.version == 1
            assert entry.order.version == 1

        snapshot = _snapshot(reopened, request_id="req-gb05-restart-snapshot")
        assert [item["queuedSubmissionId"] for item in snapshot["queuedSubmissions"]] == [
            "cmd-gb05-restart-1.sub",
            "cmd-gb05-restart-2.sub",
        ]

        # A later, unrelated eligible row (an ordinary direct SubmitMessage, which
        # opens its own job in the same transaction) is picked up by the
        # executable-queue read without erroring on the two pre-submit rows.
        _submit_queued(
            reopened,
            command_id="cmd-gb05-restart-direct",
            expected_head_message_id=ROOT_MESSAGE_ID,
            expected_head_version=1,
            expected_sequence=SEEDED_SEQUENCE,
        )
        executable = chat.read_next_executable_queued_submission(reopened.connection, workspace_id=WORKSPACE_ID)
        assert executable is not None
        assert executable.queued_submission_id == "cmd-gb05-restart-direct.sub"
    finally:
        reopened.connection.close()


# --- 7 & 8. SubmitMessage.fromQueuedSubmissionId drains exactly once ----------------


def test_submit_message_drains_a_queued_submission_exactly_once(seeded: m1.Owned) -> None:
    _enqueue(seeded, text="drain me")
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-drain",
                message_id="cmd-gb05-drain.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "drain me"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
            ),
            idempotency_key="idem-gb05-drain",
            request_id="req-gb05-drain",
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response

    after = _counts(seeded)
    delta = {table: after[table] - before[table] for table in before}
    assert delta["omnivia_chat_messages"] == 1
    assert delta["omnivia_chat_generation_jobs"] == 1
    assert delta["omnivia_chat_transactional_outbox"] == 1
    # No second queue or order row: the drain reused the existing pair.
    assert delta["omnivia_chat_queued_submissions"] == 0
    assert delta["omnivia_chat_queue_order_projection"] == 0

    queued = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-enqueue.sub"
    )
    assert queued is not None
    assert queued.state == "queued"  # left for the generation claimant to walk

    job_id = "cmd-gb05-enqueue.gen"
    job = chat.read_generation_job(seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id)
    assert job is not None
    assert job.trigger_message_id == "cmd-gb05-drain.msg"

    executable = chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID)
    assert executable is not None
    assert executable.queued_submission_id == "cmd-gb05-enqueue.sub"

    claimed = claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb05-enqueue.sub",
        generation_job_id=job_id,
        generation_attempt_id="cmd-gb05-enqueue.attempt1",
        trigger_message_id="cmd-gb05-drain.msg",
        lease_owner="runner-gb05-drain",
        now_us=BASE_US + 5_000_000,
    )
    assert claimed.submission.state == "submitted"
    assert claimed.submission.submitted_message_id == "cmd-gb05-drain.msg"
    assert claimed.job.state == "running"
    assert seeded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_queued_submission_keeps_its_enqueue_time_route_when_drained(
    seeded: m1.Owned,
) -> None:
    route = {
        "connectionId": "connection-anthropic",
        "modelId": "anthropic/claude-sonnet-4.6",
    }
    _enqueue(seeded, text="route me later", provider_route=route)

    queued = chat.read_queued_submission(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        queued_submission_id="cmd-gb05-enqueue.sub",
    )
    assert queued is not None
    assert (queued.provider_connection_id, queued.provider_model_id) == (
        "connection-anthropic",
        "anthropic/claude-sonnet-4.6",
    )

    # The drain intentionally does not inject the renderer's current selection.
    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-route-drain",
                message_id="cmd-gb05-route-drain.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "route me later"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
            ),
            idempotency_key="idem-gb05-route-drain",
            request_id="req-gb05-route-drain",
        )
    )
    assert isinstance(response, SuccessResponseEnvelope), response

    job = chat.read_generation_job(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        generation_job_id="cmd-gb05-enqueue.gen",
    )
    assert job is not None
    assert (job.provider_connection_id, job.provider_model_id) == (
        "connection-anthropic",
        "anthropic/claude-sonnet-4.6",
    )


def test_drain_refuses_to_replace_a_queued_submissions_provider_route(
    seeded: m1.Owned,
) -> None:
    _enqueue(
        seeded,
        text="keep route",
        provider_route={"connectionId": "connection-a", "modelId": "provider/model-a"},
    )
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-route-mismatch",
                message_id="cmd-gb05-route-mismatch.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "keep route"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
                providerRoute={"connectionId": "connection-b", "modelId": "provider/model-b"},
            ),
            idempotency_key="idem-gb05-route-mismatch",
            request_id="req-gb05-route-mismatch",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_drain_refuses_to_add_a_route_to_a_null_pinned_queued_submission(
    seeded: m1.Owned,
) -> None:
    _enqueue(seeded, text="keep startup route")
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-null-route-mismatch",
                message_id="cmd-gb05-null-route-mismatch.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "keep startup route"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
                providerRoute={"connectionId": "connection-new", "modelId": "provider/model-new"},
            ),
            idempotency_key="idem-gb05-null-route-mismatch",
            request_id="req-gb05-null-route-mismatch",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_drain_refuses_mismatched_content_without_writing(seeded: m1.Owned) -> None:
    _enqueue(seeded, text="original content")
    before = _counts(seeded)

    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-drain-mismatch",
                message_id="cmd-gb05-drain-mismatch.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "a stale renderer's content"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
            ),
            idempotency_key="idem-gb05-drain-mismatch",
            request_id="req-gb05-drain-mismatch",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_a_second_drain_of_an_already_drained_row_conflicts_without_a_second_job(
    seeded: m1.Owned,
) -> None:
    _enqueue(seeded, text="drain once")
    first = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-drain-first",
                message_id="cmd-gb05-drain-first.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "drain once"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
            ),
            idempotency_key="idem-gb05-drain-first",
            request_id="req-gb05-drain-first",
        )
    )
    assert isinstance(first, SuccessResponseEnvelope), first
    before = _counts(seeded)

    second = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-drain-second",
                message_id="cmd-gb05-drain-second.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "drain once"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
            ),
            idempotency_key="idem-gb05-drain-second",
            request_id="req-gb05-drain-second",
        )
    )
    assert isinstance(second, ErrorResponseEnvelope), second
    assert second.error.code == "conflict"
    assert _counts(seeded) == before

    # Exactly one job exists, addressable by the queue row's own correlation.
    job = chat.read_generation_job(
        seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id="cmd-gb05-enqueue.gen"
    )
    assert job is not None
    assert job.trigger_message_id == "cmd-gb05-drain-first.msg"


def test_repeated_submit_of_the_same_drain_replays_without_duplicating(seeded: m1.Owned) -> None:
    _enqueue(seeded, text="idempotent drain")
    command = _submit_command(
        command_id="cmd-gb05-drain-replay",
        message_id="cmd-gb05-drain-replay.msg",
        actorId=PRINCIPAL,
        editable_parts=({"type": "text", "payload": {"text": "idempotent drain"}},),
        fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
    )
    first = _dispatcher(seeded).dispatch(
        _request(command, idempotency_key="idem-gb05-drain-replay", request_id="req-gb05-drain-replay-1")
    )
    assert isinstance(first, SuccessResponseEnvelope), first
    before = _counts(seeded)

    replay = _dispatcher(seeded).dispatch(
        _request(command, idempotency_key="idem-gb05-drain-replay", request_id="req-gb05-drain-replay-2")
    )
    assert isinstance(replay, SuccessResponseEnvelope), replay
    assert replay.result == first.result
    assert _counts(seeded) == {**before, s0.EXECUTIONS_TABLE: before[s0.EXECUTIONS_TABLE] + 1}


def test_read_next_executable_queued_submission_skips_a_correlated_non_queued_job(
    seeded: m1.Owned,
) -> None:
    """A submission row stays `queued` only until a claim moves it and its job
    together, so a correlated job away from its freshly-opened state is a
    combination this build's own writers never produce -- exercised here as
    defence in depth on the join predicate itself, proving it neither selects
    the disqualified row nor starves a later, genuinely eligible one.
    """
    _enqueue(seeded, command_id="cmd-gb05-stale-job", text="stale job")
    drain = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-stale-job-drain",
                message_id="cmd-gb05-stale-job-drain.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "stale job"}},),
                fromQueuedSubmissionId="cmd-gb05-stale-job.sub",
            ),
            idempotency_key="idem-gb05-stale-job-drain",
            request_id="req-gb05-stale-job-drain",
        )
    )
    assert isinstance(drain, SuccessResponseEnvelope), drain

    job_id = "cmd-gb05-stale-job.gen"
    job = chat.read_generation_job(seeded.connection, workspace_id=WORKSPACE_ID, generation_job_id=job_id)
    assert job is not None
    assert job.state == "queued"
    assert chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID) is not None

    attempt_started_at_us = job.created_at_us + 100
    with chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        writer.append_generation_attempt(
            generation_attempt_id="cmd-gb05-stale-job.attempt1",
            conversation_id=CONVERSATION_ID,
            generation_job_id=job_id,
            attempt_number=1,
            state="running",
            schema_version=1,
            started_at_us=attempt_started_at_us,
        )
        writer.update_generation_job(
            generation_job_id=job_id,
            expected_state="queued",
            expected_lease_epoch=0,
            state="running",
            lease_epoch=1,
            current_attempt_id="cmd-gb05-stale-job.attempt1",
            lease_owner="runner-gb05-stale",
            lease_expires_at_us=attempt_started_at_us + 500,
            heartbeat_at_us=attempt_started_at_us,
            updated_at_us=attempt_started_at_us,
            started_at_us=attempt_started_at_us,
        )

    stale_submission = chat.read_queued_submission(
        seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id="cmd-gb05-stale-job.sub"
    )
    assert stale_submission is not None
    assert stale_submission.state == "queued"  # unaffected: only the job moved
    assert chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID) is None

    # The first drain already advanced the conversation's own
    # `latest_conversation_sequence` past the fixture baseline, so both remaining
    # dispatches must state that up-to-date sequence explicitly.
    fresh_enqueue = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(command_id="cmd-gb05-fresh-job", text="fresh job"),
            command_name="EnqueueMessage",
            idempotency_key="idem-cmd-gb05-fresh-job",
            request_id="req-cmd-gb05-fresh-job",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(fresh_enqueue, SuccessResponseEnvelope), fresh_enqueue
    fresh_drain = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-fresh-job-drain",
                message_id="cmd-gb05-fresh-job-drain.msg",
                actorId=PRINCIPAL,
                expected_head_message_id="cmd-gb05-stale-job-drain.msg",
                expected_head_version=2,
                editable_parts=({"type": "text", "payload": {"text": "fresh job"}},),
                fromQueuedSubmissionId="cmd-gb05-fresh-job.sub",
            ),
            idempotency_key="idem-gb05-fresh-job-drain",
            request_id="req-gb05-fresh-job-drain",
            expected_sequence=SEEDED_SEQUENCE + 1,
        )
    )
    assert isinstance(fresh_drain, SuccessResponseEnvelope), fresh_drain

    executable = chat.read_next_executable_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID)
    assert executable is not None
    assert executable.queued_submission_id == "cmd-gb05-fresh-job.sub"


# --- 9. Snapshot is actor/workspace isolated, deterministic and fails closed --------


def test_snapshot_shows_only_the_authenticated_actors_own_active_queue(seeded: m1.Owned) -> None:
    _enqueue(seeded, command_id="cmd-gb05-mine", text="mine")
    _seed_foreign_row(seeded, queued_submission_id="cmd-gb05-other.sub", queue_position=2)
    _give_principal_a_view_state(seeded)

    snapshot = _snapshot(seeded, request_id="req-gb05-isolated-snapshot")
    assert [item["queuedSubmissionId"] for item in snapshot["queuedSubmissions"]] == ["cmd-gb05-mine.sub"]
    assert _snapshot_schema_errors(snapshot) == []


def test_snapshot_fails_closed_when_the_active_queue_overflows_the_bound(seeded: m1.Owned) -> None:
    _give_principal_a_view_state(seeded)
    with chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        for index in range(1, 202):
            queued_submission_id = f"cmd-gb05-overflow-{index}.sub"
            writer.append_queued_submission(
                queued_submission_id=queued_submission_id,
                conversation_id=CONVERSATION_ID,
                actor_id=PRINCIPAL,
                queue_sequence=index,
                branch_id=BRANCH_ID,
                editable_parts=({"type": "text", "visibility": "standard", "payload": {"text": "x"}},),
                references=(),
                idempotency_key=f"cmd-gb05-overflow-{index}",
                created_at_us=BASE_US + index,
                updated_at_us=BASE_US + index,
            )
            writer.insert_queue_order_projection(
                queued_submission_id=queued_submission_id,
                conversation_id=CONVERSATION_ID,
                queue_position=index,
                updated_by_actor_id=PRINCIPAL,
                updated_at_us=BASE_US + index,
            )

    with pytest.raises(OperationError) as excinfo:
        resolve_chat_snapshot(
            seeded.connection,
            _snapshot_input("req-gb05-overflow"),
            _snapshot_context("req-gb05-overflow"),
        )
    assert excinfo.value.code == "size_limit_exceeded"


# --- 9a. R151.C4: a snapshot shows its selected path's queue, and only that ---------

ALT_BRANCH_ID = "branch-gb05-alt"


def _open_alt_path(holder: m1.Owned) -> None:
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.append_branch(
            branch_id=ALT_BRANCH_ID,
            conversation_id=CONVERSATION_ID,
            origin_kind="explicit_fork",
            initial_head_message_id=ROOT_MESSAGE_ID,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 40,
            created_conversation_sequence=SEEDED_SEQUENCE,
            schema_version=1,
        )


def _select_path(holder: m1.Owned, branch_id: str, *, expected_version: int) -> None:
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.update_view_state(
            conversation_id=CONVERSATION_ID,
            actor_id=PRINCIPAL,
            expected_version=expected_version,
            active_branch_id=branch_id,
            last_seen_graph_revision=GRAPH_REVISION,
            updated_at_us=BASE_US + 50 + expected_version,
        )


def _queue_ids(snapshot: Mapping[str, Any]) -> list[str]:
    return [row["queuedSubmissionId"] for row in snapshot.get("queuedSubmissions", [])]


def test_a_snapshot_shows_only_its_selected_paths_queue_and_a_switch_loses_nothing(
    seeded: m1.Owned,
) -> None:
    _give_principal_a_view_state(seeded)
    _open_alt_path(seeded)
    _enqueue(seeded, command_id="cmd-gb05-main-1", text="main one")
    alt = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(command_id="cmd-gb05-alt-1", branch_id=ALT_BRANCH_ID, text="alt one"),
            command_name="EnqueueMessage",
            idempotency_key="idem-cmd-gb05-alt-1",
            request_id="req-cmd-gb05-alt-1",
        )
    )
    assert isinstance(alt, SuccessResponseEnvelope), alt
    _enqueue(seeded, command_id="cmd-gb05-main-2", text="main two")
    ids = ("cmd-gb05-main-1.sub", "cmd-gb05-alt-1.sub", "cmd-gb05-main-2.sub")
    stored = {
        row: chat.read_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id=row)
        for row in ids
    }

    on_main = _snapshot(seeded, request_id="req-gb05-path-main")
    assert _queue_ids(on_main) == ["cmd-gb05-main-1.sub", "cmd-gb05-main-2.sub"]
    assert [row["position"] for row in on_main["queuedSubmissions"]] == [1, 3]  # conversation-wide
    assert {row["branchId"] for row in on_main["queuedSubmissions"]} == {BRANCH_ID}
    assert _snapshot_schema_errors(on_main) == []

    _select_path(seeded, ALT_BRANCH_ID, expected_version=1)
    on_alt = _snapshot(seeded, request_id="req-gb05-path-alt")
    assert _queue_ids(on_alt) == ["cmd-gb05-alt-1.sub"]
    assert on_alt["queuedSubmissions"][0]["branchId"] == ALT_BRANCH_ID
    assert on_alt["queuedSubmissions"][0]["editableParts"][0]["payload"]["text"] == "alt one"

    _select_path(seeded, BRANCH_ID, expected_version=2)
    back = _snapshot(seeded, request_id="req-gb05-path-back")
    assert back["queuedSubmissions"] == on_main["queuedSubmissions"]
    for row in ids:
        assert (
            chat.read_queued_submission(seeded.connection, workspace_id=WORKSPACE_ID, queued_submission_id=row)
            == stored[row]
        )


def test_a_reorder_on_one_path_moves_past_another_paths_row_without_losing_it(
    seeded: m1.Owned,
) -> None:
    """A client sees only its path's rows (gapped positions) and targets a visible
    neighbour's position. The move crosses the other path's row: that row is
    renumbered, never lost, and the visible order is the one the client asked for."""
    _give_principal_a_view_state(seeded)
    _open_alt_path(seeded)
    _enqueue(seeded, command_id="cmd-gb05-main-1", text="main one")
    alt = _dispatcher(seeded).dispatch(
        _request(
            _enqueue_command(command_id="cmd-gb05-alt-1", branch_id=ALT_BRANCH_ID, text="alt one"),
            command_name="EnqueueMessage",
            idempotency_key="idem-cmd-gb05-alt-1",
            request_id="req-cmd-gb05-alt-1",
        )
    )
    assert isinstance(alt, SuccessResponseEnvelope), alt
    _enqueue(seeded, command_id="cmd-gb05-main-2", text="main two")
    visible = _snapshot(seeded, request_id="req-gb05-reorder-before")["queuedSubmissions"]
    assert [row["position"] for row in visible] == [1, 3]

    moved = _dispatcher(seeded).dispatch(
        _request(
            _reorder_command(
                command_id="cmd-gb05-reorder-across",
                queued_submission_id="cmd-gb05-main-2.sub",
                target_position=visible[0]["position"],
                expected_version=visible[1]["orderVersion"],
            ),
            command_name="ReorderQueuedSubmission",
            idempotency_key="idem-gb05-reorder-across",
            request_id="req-gb05-reorder-across",
        )
    )
    assert isinstance(moved, SuccessResponseEnvelope), moved
    assert _queue_ids(_snapshot(seeded, request_id="req-gb05-reorder-after")) == [
        "cmd-gb05-main-2.sub",
        "cmd-gb05-main-1.sub",
    ]
    _select_path(seeded, ALT_BRANCH_ID, expected_version=1)
    assert _queue_ids(_snapshot(seeded, request_id="req-gb05-reorder-alt")) == ["cmd-gb05-alt-1.sub"]


def test_the_queue_bound_applies_to_the_selected_path_only(seeded: m1.Owned) -> None:
    _give_principal_a_view_state(seeded)
    _open_alt_path(seeded)
    _enqueue(seeded, command_id="cmd-gb05-main-only", text="main only")
    with chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        for index in range(2, 203):
            queued_submission_id = f"cmd-gb05-alt-overflow-{index}.sub"
            writer.append_queued_submission(
                queued_submission_id=queued_submission_id,
                conversation_id=CONVERSATION_ID,
                actor_id=PRINCIPAL,
                queue_sequence=index,
                branch_id=ALT_BRANCH_ID,
                editable_parts=({"type": "text", "visibility": "standard", "payload": {"text": "x"}},),
                references=(),
                idempotency_key=f"cmd-gb05-alt-overflow-{index}",
                created_at_us=BASE_US + 100 + index,
                updated_at_us=BASE_US + 100 + index,
            )
            writer.insert_queue_order_projection(
                queued_submission_id=queued_submission_id,
                conversation_id=CONVERSATION_ID,
                queue_position=index,
                updated_by_actor_id=PRINCIPAL,
                updated_at_us=BASE_US + 100 + index,
            )

    # 201 waiting rows on the other path do not overflow this one's snapshot.
    assert _queue_ids(_snapshot(seeded, request_id="req-gb05-bound-main")) == ["cmd-gb05-main-only.sub"]

    _select_path(seeded, ALT_BRANCH_ID, expected_version=1)
    with pytest.raises(OperationError) as excinfo:
        resolve_chat_snapshot(
            seeded.connection,
            _snapshot_input("req-gb05-bound-alt"),
            _snapshot_context("req-gb05-bound-alt"),
        )
    assert excinfo.value.code == "size_limit_exceeded"


# --- 9b. The queued projection carries its created job correlation ------------------


def test_an_enqueued_row_carries_no_job_correlation_until_one_exists(seeded: m1.Owned) -> None:
    _enqueue(seeded)
    _give_principal_a_view_state(seeded)

    entries = chat.read_active_queue_for_actor(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        conversation_id=CONVERSATION_ID,
        actor_id=PRINCIPAL,
    )
    assert [entry.generation_job_id for entry in entries] == [None]

    snapshot = _snapshot(seeded, request_id="req-gb05-precorrelation")
    row = snapshot["queuedSubmissions"][0]
    assert row["state"] == "queued"
    assert "generationJobId" not in row
    assert _snapshot_schema_errors(snapshot) == []


def test_a_drained_row_stays_queued_but_names_the_job_it_was_handed_to(seeded: m1.Owned) -> None:
    """The distinction the actor-facing queue could not previously state: a drained
    row is left `queued` for the generation claimant to walk, so without the
    correlation a reconnecting consumer cannot tell it from work still awaiting
    submission and risks a duplicate drain.
    """
    _enqueue(seeded, text="drain me")
    drain = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-gb05-correlated-drain",
                message_id="cmd-gb05-correlated-drain.msg",
                actorId=PRINCIPAL,
                editable_parts=({"type": "text", "payload": {"text": "drain me"}},),
                fromQueuedSubmissionId="cmd-gb05-enqueue.sub",
            ),
            idempotency_key="idem-gb05-correlated-drain",
            request_id="req-gb05-correlated-drain",
        )
    )
    assert isinstance(drain, SuccessResponseEnvelope), drain
    _give_principal_a_view_state(seeded)

    snapshot = _snapshot(seeded, request_id="req-gb05-correlated-snapshot")
    row = snapshot["queuedSubmissions"][0]
    assert row["queuedSubmissionId"] == "cmd-gb05-enqueue.sub"
    assert row["state"] == "queued"
    assert row["generationJobId"] == "cmd-gb05-enqueue.gen"
    assert _snapshot_schema_errors(snapshot) == []

    # And once the claimant takes the row, it leaves the active queue entirely --
    # unchanged by this correlation.
    claim_queued_generation(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
        queued_submission_id="cmd-gb05-enqueue.sub",
        generation_job_id="cmd-gb05-enqueue.gen",
        generation_attempt_id="cmd-gb05-enqueue.attempt1",
        trigger_message_id="cmd-gb05-correlated-drain.msg",
        lease_owner="runner-gb05-correlated",
        now_us=BASE_US + 6_000_000,
    )
    claimed_snapshot = _snapshot(seeded, request_id="req-gb05-correlated-claimed")
    assert "queuedSubmissions" not in claimed_snapshot


def test_the_job_correlation_survives_a_restart_so_a_consumer_can_skip_a_second_submit(
    tmp_path,
) -> None:
    path = tmp_path / "gb05-correlation-restart.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        _seed_restart_workspace(holder)
        _give_principal_a_view_state(holder)
        _enqueue(holder, command_id="cmd-gb05-restart-drained", text="drain across restart")
        _enqueue(holder, command_id="cmd-gb05-restart-waiting", text="still waiting")
        drain = _dispatcher(holder).dispatch(
            _request(
                _submit_command(
                    command_id="cmd-gb05-restart-drain",
                    message_id="cmd-gb05-restart-drain.msg",
                    actorId=PRINCIPAL,
                    expected_head_message_id=ROOT_MESSAGE_ID,
                    expected_head_version=1,
                    editable_parts=({"type": "text", "payload": {"text": "drain across restart"}},),
                    fromQueuedSubmissionId="cmd-gb05-restart-drained.sub",
                ),
                idempotency_key="idem-gb05-restart-drain",
                request_id="req-gb05-restart-drain",
            )
        )
        assert isinstance(drain, SuccessResponseEnvelope), drain
    finally:
        holder.connection.close()

    reopened = m1.take_ownership(path)
    try:
        snapshot = _snapshot(reopened, request_id="req-gb05-restart-correlation")
        rows = {row["queuedSubmissionId"]: row for row in snapshot["queuedSubmissions"]}
        # Both rows are still `queued`; only the drained one names a job, which is
        # what lets a reconnecting consumer submit the second and skip the first.
        assert set(rows) == {"cmd-gb05-restart-drained.sub", "cmd-gb05-restart-waiting.sub"}
        assert rows["cmd-gb05-restart-drained.sub"]["state"] == "queued"
        assert (
            rows["cmd-gb05-restart-drained.sub"]["generationJobId"]
            == "cmd-gb05-restart-drained.gen"
        )
        assert "generationJobId" not in rows["cmd-gb05-restart-waiting.sub"]
        assert _snapshot_schema_errors(snapshot) == []
    finally:
        reopened.connection.close()


def test_a_foreign_or_underivable_job_never_becomes_a_correlation(seeded: m1.Owned) -> None:
    """The correlation is the exact `.sub` -> `.gen` replacement, verified against a
    real job in the same workspace, conversation and branch. A job on another branch
    is not this row's job, and a queue id this convention did not derive names no
    job at all -- even where an id-shaped match happens to exist.
    """
    _enqueue(seeded, command_id="cmd-gb05-foreign", text="foreign branch job")
    _give_principal_a_view_state(seeded)
    with chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        # The derived id exists -- on another branch of the same conversation.
        writer.append_branch(
            branch_id="branch-gb05-fork",
            conversation_id=CONVERSATION_ID,
            origin_kind="explicit_fork",
            initial_head_message_id=ROOT_MESSAGE_ID,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US + 10,
            created_conversation_sequence=SEEDED_SEQUENCE,
            schema_version=1,
        )
        writer.append_generation_job(
            generation_job_id="cmd-gb05-foreign.gen",
            conversation_id=CONVERSATION_ID,
            branch_id="branch-gb05-fork",
            trigger_message_id=ROOT_MESSAGE_ID,
            graph_revision_observed=GRAPH_REVISION,
            idempotency_key="idem-gb05-foreign-branch-job",
            schema_version=1,
            created_at_us=BASE_US + 11,
            updated_at_us=BASE_US + 11,
        )
        # A queue id no `<source command id>.sub` derivation produced, beside a job
        # whose id merely looks like its continuation.
        writer.append_queued_submission(
            queued_submission_id="queue-gb05-underivable",
            conversation_id=CONVERSATION_ID,
            actor_id=PRINCIPAL,
            queue_sequence=2,
            branch_id=BRANCH_ID,
            editable_parts=({"type": "text", "visibility": "standard", "payload": {"text": "x"}},),
            references=(),
            idempotency_key="idem-gb05-underivable",
            created_at_us=BASE_US + 12,
            updated_at_us=BASE_US + 12,
        )
        writer.insert_queue_order_projection(
            queued_submission_id="queue-gb05-underivable",
            conversation_id=CONVERSATION_ID,
            queue_position=2,
            updated_by_actor_id=PRINCIPAL,
            updated_at_us=BASE_US + 12,
        )
        writer.append_generation_job(
            generation_job_id="queue-gb05-underivable.gen",
            conversation_id=CONVERSATION_ID,
            branch_id=BRANCH_ID,
            trigger_message_id=ROOT_MESSAGE_ID,
            graph_revision_observed=GRAPH_REVISION,
            idempotency_key="idem-gb05-underivable-job",
            schema_version=1,
            created_at_us=BASE_US + 13,
            updated_at_us=BASE_US + 13,
        )
        # A selected-branch job is only consistent durable state with its status pair.
        writer.insert_generation_job_status_projection(
            generation_job_id="queue-gb05-underivable.gen",
            conversation_id=CONVERSATION_ID,
            state="queued",
            updated_at_us=BASE_US + 13,
        )

    entries = chat.read_active_queue_for_actor(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        conversation_id=CONVERSATION_ID,
        actor_id=PRINCIPAL,
    )
    assert [entry.submission.queued_submission_id for entry in entries] == [
        "cmd-gb05-foreign.sub",
        "queue-gb05-underivable",
    ]
    assert [entry.generation_job_id for entry in entries] == [None, None]

    snapshot = _snapshot(seeded, request_id="req-gb05-foreign-correlation")
    assert all("generationJobId" not in row for row in snapshot["queuedSubmissions"])
    assert _snapshot_schema_errors(snapshot) == []


# --- 10. F2b accepts the exact queued_submission item and rejects the rest ----------


def _queued_submission_payload() -> dict[str, Any]:
    return {
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": PRINCIPAL,
        "queuedSubmissionId": "cmd-gb05-bridge.sub",
        "branchId": BRANCH_ID,
        "editableParts": [{"type": "text", "payload": {"text": "hello"}}],
        "attachmentReferences": [],
        "contextReferences": [],
        "state": "queued",
        "version": 1,
        "position": 1,
        "orderVersion": 1,
        "createdAt": "2026-08-20T10:00:00Z",
        "updatedAt": "2026-08-20T10:00:00Z",
    }


def test_f2b_snapshot_item_accepts_the_exact_queued_submission_payload() -> None:
    item = {"itemKind": "queued_submission", "payload": _queued_submission_payload()}
    assert _schema_errors(_BRIDGE_SNAPSHOT_ITEM_REF, item) == []


def test_f2b_snapshot_item_rejects_a_mismatched_payload_for_queued_submission() -> None:
    item = {
        "itemKind": "queued_submission",
        "payload": {
            "workspaceId": WORKSPACE_ID,
            "conversationId": CONVERSATION_ID,
            "messageId": ROOT_MESSAGE_ID,
            "role": "user",
            "authorType": "human",
            "conversationSequence": 1,
            "schemaVersion": 1,
            "contentHash": "a" * 64,
            "completionStatus": "complete",
            "visibility": "standard",
            "parts": [],
            "createdAt": "2026-08-20T10:00:00Z",
            "committedAt": "2026-08-20T10:00:00Z",
        },
    }
    assert _schema_errors(_BRIDGE_SNAPSHOT_ITEM_REF, item) != []


def test_f2b_snapshot_item_rejects_an_unknown_item_kind() -> None:
    item = {"itemKind": "not_a_real_kind", "payload": _queued_submission_payload()}
    assert _schema_errors(_BRIDGE_SNAPSHOT_ITEM_REF, item) != []


def test_f2b_snapshot_item_queued_submission_keeps_carrier_bounds() -> None:
    """A within-schema-maxItems payload still validates; the further F2b outer-carrier
    byte ceiling (freeze §12.0.2) is a transport-level check this widening does not
    touch, already exercised end-to-end by
    `tests/chat_contract/test_fixtures.py::test_every_fixture_meets_its_governed_expectation`
    (`f2b_encoded_envelope_within_carrier_bound`)."""
    payload = _queued_submission_payload()
    payload["editableParts"] = [{"type": "text", "payload": {"text": "x" * 200}} for _ in range(4096)]
    item = {"itemKind": "queued_submission", "payload": payload}
    assert _schema_errors(_BRIDGE_SNAPSHOT_ITEM_REF, item) == []
