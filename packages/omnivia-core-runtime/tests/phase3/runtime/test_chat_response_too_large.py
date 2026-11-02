"""R151.L8: an answer too large for the Chat provider route ends as `response-too-large`.

The route ends such a turn with the F2a error code `response-too-large`, which is never
retryable (a retryable one is refused at the append seam, as
`test_chat_generation_lifecycle.py` shows); the job ends `failed`, and the snapshot's
`GenerationJob.failureReason` states why, so a caller can say the answer was too large
rather than guess from a stream it no longer has. Answers come from the real executor against a scripted provider.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_offline_queue as gb05
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.connection import StorageError
from test_chat_offline_queue import owned, seeded
from test_chat_queue_pause import SENT_JOB, _answer, _error, _send, _status
from test_chat_submit_message_resolver import (
    BASE_US,
    CONVERSATION_ID,
    PRINCIPAL,
    ROOT_MESSAGE_ID,
    WORKSPACE_ID,
    _snapshot_schema_errors,
)

from omnivia_core.chat_contract.v1.generated import F2A_PROVIDER_ERROR_CODES

__all__ = ["owned", "seeded"]  # re-exported fixtures

_SCHEMAS = Path(__file__).resolve().parents[5] / "contracts" / "chat" / "v1" / "schemas"


def _job(holder: m1.Owned, request_id: str) -> dict[str, Any]:
    if chat.read_actor_view_state(
        holder.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=PRINCIPAL
    ) is None:
        gb05._give_principal_a_view_state(holder)
    snapshot = gb05._snapshot(holder, request_id=request_id)
    assert _snapshot_schema_errors(snapshot) == []
    (job,) = [job for job in snapshot["generationJobs"] if job["jobId"] == SENT_JOB]
    return job


def test_the_code_is_in_the_closed_vocabulary_and_never_retryable() -> None:
    assert "response-too-large" in F2A_PROVIDER_ERROR_CODES
    provider = json.loads((_SCHEMAS / "provider.schema.json").read_text(encoding="utf-8"))["$defs"]
    assert provider["ErrorEvent"]["if"]["properties"]["errorCode"]["const"] == "response-too-large"
    assert provider["ErrorEvent"]["then"]["properties"]["retryable"]["const"] is False


def test_a_response_too_large_answer_fails_the_job_and_the_snapshot_says_why(seeded: m1.Owned) -> None:
    _send(seeded)
    _answer(seeded, _error("response-too-large", retryable=False))
    status = _status(seeded)
    assert (status.state, status.sanitized_error_code) == ("failed", "response-too-large")
    job = _job(seeded, "req-l8-too-large")
    assert (job["state"], job["failureReason"]) == ("failed", "response-too-large")


def test_a_retryable_failure_states_its_reason_and_a_running_job_states_none(seeded: m1.Owned) -> None:
    _send(seeded)
    assert "failureReason" not in _job(seeded, "req-l8-queued")
    _answer(seeded, _error("provider-unavailable", retryable=True))
    assert _status(seeded).state == "retryable"
    job = _job(seeded, "req-l8-retryable-reason")
    assert (job["state"], job["failureReason"]) == ("failed", "provider-unavailable")


@pytest.mark.parametrize(("stored", "stated"), [("error", "error"), ("cancelled", "cancelled"), ("legacy.code", "unknown")])
def test_a_stored_reason_is_stated_from_the_vocabulary_or_as_unknown(
    seeded: m1.Owned, stored: str, stated: str
) -> None:
    _send(seeded)
    _answer(seeded, _error("invalid-request", retryable=False))
    with fenced_transaction(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ):
        seeded.connection.execute(
            "UPDATE omnivia_chat_generation_job_status_projection SET sanitized_error_code = ?, "
            "version = version + 1, control_revision = control_revision + 1 WHERE generation_job_id = ?",
            (stored, SENT_JOB),
        )
    assert _job(seeded, f"req-l8-{stored}")["failureReason"] == stated


def test_the_part_writer_refuses_a_payload_no_reply_can_carry(seeded: m1.Owned) -> None:
    """The one place every part is written, provider output included (L8 refute)."""
    with pytest.raises(StorageError), chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        writer.append_message_part(
            part_id="part-l8-inexact",
            message_id=ROOT_MESSAGE_ID,
            conversation_id=CONVERSATION_ID,
            part_index=99,
            part_type="x.probe",
            schema_version=1,
            visibility="standard",
            payload={"n": 2**53 + 1},
            content_hash="sha256:" + "0" * 64,
            created_at_us=BASE_US + 3,
            provenance="human",
        )
