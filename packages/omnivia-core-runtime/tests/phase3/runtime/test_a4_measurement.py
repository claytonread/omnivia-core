"""A4 measurement extractor: numbers, zeros, censoring and read-only behaviour.

The fixture is a real migrated workspace, built through the runtime's own
migrator and the Chat writer, then seeded with a deliberately small workload so
every reported number can be checked by hand. The workload is:

- seven turn rows, all left in the ``running`` state on purpose, because current
  Core settlement records the terminal fact on the attempt outcome and the
  retry-aware job projection, not on the turn row;
- eight generation jobs, one of which retries (two attempts) and one of which
  never starts;
- seven attempts with a recorded terminal outcome plus one still open;
- five committed assistant messages, one of which has no parts (a genuine
  observed zero) and one with no message at all (missing, not zero);
- seven tool calls, five with a terminal lifecycle event, one still open and one
  belonging to a run cut off by a recorded limit code.

The read-only test hashes the database file before and after extraction and
also proves that SQLite refuses a write on the connection the extractor opens.
The no-data test asserts zero counts and an explicit unmeasured list rather than
invented values.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_request_manifest as manifest
from omnivia_core_runtime.measurement.a4 import (
    EXPECTED_TABLES,
    REPORT_KIND,
    MeasurementError,
    extract_a4_report,
    main,
    open_read_only,
)
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

from omnivia_core.chat_contract.v1 import to_canonical_json

WORKSPACE_ID = manifest.WORKSPACE_ID
CONVERSATION_ID = manifest.CONVERSATION_ID
BRANCH_ID = manifest.BRANCH_ID
TRIGGER_MESSAGE_ID = manifest.TRIGGER_MESSAGE_ID

SECOND_US = 1_000_000
T0 = manifest.BASE_US

EXPECTED_DIMENSIONS = {
    "turn_elapsed_us",
    "attempt_active_us",
    "queue_wait_us",
    "output_bytes",
    "tool_calls_per_turn",
    "tool_calls_per_attempt",
    "tool_call_duration_us",
    "attempts_per_job",
    "turns_per_job",
}

JOB_1 = "job-a4-1"
JOB_2 = "job-a4-2"
JOB_3 = "job-a4-3"
JOB_4 = "job-a4-4"
JOB_5 = "job-a4-5"
JOB_6 = "job-a4-6"
JOB_7 = "job-a4-7"
JOB_8 = "job-a4-8"


def _digest(character: str) -> str:
    return "sha256:" + character * 64


def _message(
    writer: chat.ChatWriter,
    *,
    message_id: str,
    sequence: int,
    job_id: str,
    created_us: int,
    completion_status: str = "complete",
    parts: Sequence[Mapping[str, Any]] = (),
) -> None:
    writer.append_message(
        message_id=message_id,
        conversation_id=CONVERSATION_ID,
        role="assistant",
        author_type="provider",
        parent_message_id=TRIGGER_MESSAGE_ID,
        conversation_sequence=sequence,
        schema_version=1,
        content_hash=_digest("c"),
        completion_status=completion_status,
        visibility="standard",
        created_on_branch_id=BRANCH_ID,
        generation_job_id=job_id,
        created_at_us=created_us,
        committed_at_us=created_us,
    )
    for index, payload in enumerate(parts):
        writer.append_message_part(
            part_id=f"part-{message_id}-{index}",
            message_id=message_id,
            conversation_id=CONVERSATION_ID,
            part_index=index,
            part_type="text",
            schema_version=1,
            visibility="standard",
            payload=payload,
            provenance="ai",
            content_hash=_digest("d"),
            created_at_us=created_us,
        )


def _open_job(writer: chat.ChatWriter, *, job_id: str, created_us: int) -> None:
    writer.append_generation_job(
        generation_job_id=job_id,
        conversation_id=CONVERSATION_ID,
        branch_id=BRANCH_ID,
        trigger_message_id=TRIGGER_MESSAGE_ID,
        graph_revision_observed=1,
        idempotency_key=f"idem-{job_id}",
        schema_version=1,
        created_at_us=created_us,
        updated_at_us=created_us,
    )


def _run_first_attempt(
    writer: chat.ChatWriter, *, job_id: str, attempt_id: str, started_us: int
) -> None:
    writer.update_generation_job(
        generation_job_id=job_id,
        expected_state="queued",
        expected_lease_epoch=0,
        state="running",
        lease_epoch=1,
        current_attempt_id=attempt_id,
        lease_owner="worker-a4",
        lease_expires_at_us=started_us + 60 * SECOND_US,
        heartbeat_at_us=started_us,
        updated_at_us=started_us,
        started_at_us=started_us,
    )
    writer.append_generation_attempt(
        generation_attempt_id=attempt_id,
        conversation_id=CONVERSATION_ID,
        generation_job_id=job_id,
        attempt_number=1,
        state="running",
        schema_version=1,
        started_at_us=started_us,
    )


def _append_retry_attempt(
    writer: chat.ChatWriter,
    *,
    job_id: str,
    attempt_id: str,
    retry_of_attempt_id: str,
    started_us: int,
) -> None:
    writer.append_generation_attempt(
        generation_attempt_id=attempt_id,
        conversation_id=CONVERSATION_ID,
        generation_job_id=job_id,
        attempt_number=2,
        retry_of_attempt_id=retry_of_attempt_id,
        state="running",
        schema_version=1,
        started_at_us=started_us,
    )


def _settle_job_row(
    writer: chat.ChatWriter,
    *,
    job_id: str,
    state: str,
    attempt_id: str,
    started_us: int,
    ended_us: int,
    error_code: str | None = None,
    result_message_id: str | None = None,
) -> None:
    writer.update_generation_job(
        generation_job_id=job_id,
        expected_state="running",
        expected_lease_epoch=1,
        state=state,
        lease_epoch=1,
        current_attempt_id=attempt_id,
        result_message_id=result_message_id,
        lease_owner="worker-a4",
        lease_expires_at_us=None,
        heartbeat_at_us=None,
        sanitized_error_code=error_code,
        updated_at_us=ended_us,
        started_at_us=started_us,
        finished_at_us=ended_us,
    )


def _outcome(
    writer: chat.ChatWriter,
    *,
    job_id: str,
    attempt_id: str,
    terminal_state: str,
    occurred_us: int,
    error_code: str | None = None,
    result_message_id: str | None = None,
    retryable: bool = False,
) -> None:
    writer.append_generation_attempt_outcome(
        conversation_id=CONVERSATION_ID,
        generation_job_id=job_id,
        generation_attempt_id=attempt_id,
        terminal_state=terminal_state,
        result_message_id=result_message_id,
        retryable=retryable,
        sanitized_error_code=error_code,
        occurred_at_us=occurred_us,
    )


def _projection(
    writer: chat.ChatWriter,
    *,
    job_id: str,
    state: str,
    attempt_id: str,
    updated_us: int,
    finished_us: int | None = None,
    error_code: str | None = None,
    result_message_id: str | None = None,
    version: int = 2,
) -> None:
    writer.insert_generation_job_status_projection(
        generation_job_id=job_id,
        conversation_id=CONVERSATION_ID,
        state=state,
        current_attempt_id=attempt_id,
        result_message_id=result_message_id,
        sanitized_error_code=error_code,
        version=version,
        updated_at_us=updated_us,
        finished_at_us=finished_us,
    )


def _update_projection(
    writer: chat.ChatWriter,
    *,
    job_id: str,
    state: str,
    attempt_id: str,
    expected_version: int,
    updated_us: int,
    finished_us: int | None = None,
    error_code: str | None = None,
    result_message_id: str | None = None,
) -> None:
    writer.update_generation_job_status_projection(
        generation_job_id=job_id,
        expected_version=expected_version,
        state=state,
        current_attempt_id=attempt_id,
        result_message_id=result_message_id,
        sanitized_error_code=error_code,
        updated_at_us=updated_us,
        finished_at_us=finished_us,
    )


def _turn(
    writer: chat.ChatWriter,
    *,
    turn_id: str,
    job_id: str,
    attempt_id: str,
    created_us: int,
) -> None:
    writer.append_chat_turn(
        conversation_id=CONVERSATION_ID,
        branch_id=BRANCH_ID,
        generation_job_id=job_id,
        generation_attempt_id=attempt_id,
        turn_id=turn_id,
        created_at_us=created_us,
        updated_at_us=created_us,
    )


def _call(
    writer: chat.ChatWriter,
    *,
    call_id: str,
    job_id: str,
    attempt_id: str,
    turn_id: str,
    ordinal: int,
    events: Sequence[tuple[str, int, str | None]],
    failure_code: str = "tool_failed",
) -> None:
    """Seed one call, its step, result (when succeeded) and lifecycle ledger.

    ``events`` is the ordered ledger; its last state is the call's terminal
    state, or ``proposed`` when the call is still open.
    """
    first_us = events[0][1]
    last_us = events[-1][1]
    terminal = events[-1][0]
    open_call = terminal not in {"succeeded", "failed", "cancelled"}
    state = "proposed" if open_call else terminal
    result_id = f"result-{call_id}" if terminal == "succeeded" else None
    step_id = f"step-{call_id}"
    writer.append_chat_turn_step(
        conversation_id=CONVERSATION_ID,
        turn_id=turn_id,
        step_id=step_id,
        generation_job_id=job_id,
        generation_attempt_id=attempt_id,
        step_ordinal=ordinal,
        step_kind="tool_call",
        state=state,
        created_at_us=first_us,
        updated_at_us=last_us,
        finished_at_us=None if open_call else last_us,
    )
    writer.append_chat_tool_call(
        conversation_id=CONVERSATION_ID,
        turn_id=turn_id,
        step_id=step_id,
        generation_job_id=job_id,
        generation_attempt_id=attempt_id,
        tool_call_id=call_id,
        tool_name="chat.echo",
        tool_version="1",
        registry_ref="registry-a4-v1",
        proposed_arguments={"ordinal": ordinal},
        created_at_us=first_us,
        updated_at_us=last_us,
        state=state,
        policy_state="pending" if open_call else "approved",
        post_policy_arguments=None if open_call else {"approved": True, "ordinal": ordinal},
        executed_arguments_digest=_digest("e") if terminal == "succeeded" else None,
        result_id=result_id,
        failure_code=failure_code if terminal == "failed" else None,
        finished_at_us=None if open_call else last_us,
    )
    if result_id is not None:
        writer.append_chat_tool_result(
            conversation_id=CONVERSATION_ID,
            turn_id=turn_id,
            step_id=step_id,
            generation_job_id=job_id,
            generation_attempt_id=attempt_id,
            tool_call_id=call_id,
            result_id=result_id,
            status="succeeded",
            result_payload={"ok": True},
            created_at_us=last_us,
        )
    for sequence, (ledger_state, occurred_us, reason_code) in enumerate(events, start=1):
        writer.append_chat_tool_lifecycle_event(
            tool_call_id=call_id,
            lifecycle_sequence=sequence,
            state=ledger_state,
            occurred_at_us=occurred_us,
            reason_code=reason_code,
            result_id=result_id if ledger_state == "succeeded" else None,
        )


def _seed_workload(holder: m1.Owned) -> None:
    with manifest.writer(holder) as writer:
        # The seeded conversation stops at sequence 3; an assistant answer sits
        # after its trigger, so raise the recorded high-water mark first.
        writer.update_conversation(
            conversation_id=CONVERSATION_ID,
            expected_graph_revision=1,
            graph_revision=1,
            latest_conversation_sequence=8,
            state="active",
            updated_at_us=T0,
        )
        # Messages first: the job row and projection both reference the result
        # message, so it has to exist before those rows can be written.
        _message(
            writer,
            message_id="msg-a4-1",
            sequence=4,
            job_id=JOB_1,
            created_us=T0 + 6 * SECOND_US,
            parts=({"text": "ok"}, {"text": "done"}),
        )
        _message(
            writer,
            message_id="msg-a4-2",
            sequence=5,
            job_id=JOB_2,
            created_us=T0 + 3 * SECOND_US,
            completion_status="failed_partial",
            parts=({"text": "partial"},),
        )
        _message(
            writer,
            message_id="msg-a4-3",
            sequence=6,
            job_id=JOB_3,
            created_us=T0 + 5 * SECOND_US,
            completion_status="interrupted",
            parts=({"text": "cut"},),
        )
        _message(
            writer,
            message_id="msg-a4-4",
            sequence=7,
            job_id=JOB_4,
            created_us=T0 + 7 * SECOND_US,
            parts=({"text": "retry-ok"},),
        )
        _message(
            writer,
            message_id="msg-a4-6",
            sequence=8,
            job_id=JOB_6,
            created_us=T0 + 16 * SECOND_US,
        )

        # Job 1: succeeded in one attempt, two calls, output 28 bytes.
        _open_job(writer, job_id=JOB_1, created_us=T0 - 10 * SECOND_US)
        _run_first_attempt(writer, job_id=JOB_1, attempt_id="attempt-a4-1", started_us=T0)
        _outcome(
            writer,
            job_id=JOB_1,
            attempt_id="attempt-a4-1",
            terminal_state="succeeded",
            occurred_us=T0 + 7 * SECOND_US,
            result_message_id="msg-a4-1",
        )
        _settle_job_row(
            writer,
            job_id=JOB_1,
            state="succeeded",
            attempt_id="attempt-a4-1",
            started_us=T0,
            ended_us=T0 + 7 * SECOND_US,
            result_message_id="msg-a4-1",
        )
        _projection(
            writer,
            job_id=JOB_1,
            state="succeeded",
            attempt_id="attempt-a4-1",
            updated_us=T0 + 7 * SECOND_US,
            finished_us=T0 + 7 * SECOND_US,
            result_message_id="msg-a4-1",
        )
        _turn(writer, turn_id="turn-a4-1", job_id=JOB_1, attempt_id="attempt-a4-1", created_us=T0 + SECOND_US)
        _call(
            writer,
            call_id="toolcall-a4-1",
            job_id=JOB_1,
            attempt_id="attempt-a4-1",
            turn_id="turn-a4-1",
            ordinal=0,
            events=(
                ("prepared", T0 + SECOND_US, None),
                ("policy_checking", T0 + SECOND_US + 50_000, None),
                ("running", T0 + SECOND_US + 100_000, None),
                ("succeeded", T0 + SECOND_US + 500_000, None),
            ),
        )
        _call(
            writer,
            call_id="toolcall-a4-2",
            job_id=JOB_1,
            attempt_id="attempt-a4-1",
            turn_id="turn-a4-1",
            ordinal=1,
            events=(
                ("prepared", T0 + 2 * SECOND_US, None),
                ("policy_checking", T0 + 2 * SECOND_US + 50_000, None),
                ("running", T0 + 2 * SECOND_US + 100_000, None),
                ("succeeded", T0 + 2 * SECOND_US + 300_000, None),
            ),
        )

        # Job 2: failed in one attempt, one failed call, partial output.
        _open_job(writer, job_id=JOB_2, created_us=T0 - 11 * SECOND_US)
        _run_first_attempt(writer, job_id=JOB_2, attempt_id="attempt-a4-2", started_us=T0 + SECOND_US)
        _outcome(
            writer,
            job_id=JOB_2,
            attempt_id="attempt-a4-2",
            terminal_state="failed",
            occurred_us=T0 + 4 * SECOND_US,
            error_code="provider_error",
        )
        _settle_job_row(
            writer,
            job_id=JOB_2,
            state="failed",
            attempt_id="attempt-a4-2",
            started_us=T0 + SECOND_US,
            ended_us=T0 + 4 * SECOND_US,
            error_code="provider_error",
        )
        _projection(
            writer,
            job_id=JOB_2,
            state="failed",
            attempt_id="attempt-a4-2",
            updated_us=T0 + 4 * SECOND_US,
            finished_us=T0 + 4 * SECOND_US,
            error_code="provider_error",
        )
        _turn(writer, turn_id="turn-a4-2", job_id=JOB_2, attempt_id="attempt-a4-2", created_us=T0 + 2 * SECOND_US)
        _call(
            writer,
            call_id="toolcall-a4-3",
            job_id=JOB_2,
            attempt_id="attempt-a4-2",
            turn_id="turn-a4-2",
            ordinal=0,
            events=(
                ("prepared", T0 + 2 * SECOND_US, None),
                ("policy_checking", T0 + 2 * SECOND_US + 50_000, None),
                ("failed", T0 + 2 * SECOND_US + 250_000, "tool_failed"),
            ),
        )

        # Job 3: cancelled in one attempt, one cancelled call.
        _open_job(writer, job_id=JOB_3, created_us=T0 - 6 * SECOND_US)
        _run_first_attempt(writer, job_id=JOB_3, attempt_id="attempt-a4-3", started_us=T0 + 2 * SECOND_US)
        _outcome(
            writer,
            job_id=JOB_3,
            attempt_id="attempt-a4-3",
            terminal_state="cancelled",
            occurred_us=T0 + 6 * SECOND_US,
            error_code="cancelled",
        )
        _settle_job_row(
            writer,
            job_id=JOB_3,
            state="cancelled",
            attempt_id="attempt-a4-3",
            started_us=T0 + 2 * SECOND_US,
            ended_us=T0 + 6 * SECOND_US,
            error_code="cancelled",
        )
        _projection(
            writer,
            job_id=JOB_3,
            state="cancelled",
            attempt_id="attempt-a4-3",
            updated_us=T0 + 6 * SECOND_US,
            finished_us=T0 + 6 * SECOND_US,
            error_code="cancelled",
        )
        _turn(writer, turn_id="turn-a4-3", job_id=JOB_3, attempt_id="attempt-a4-3", created_us=T0 + 3 * SECOND_US)
        _call(
            writer,
            call_id="toolcall-a4-4",
            job_id=JOB_3,
            attempt_id="attempt-a4-3",
            turn_id="turn-a4-3",
            ordinal=0,
            events=(
                ("prepared", T0 + 3 * SECOND_US, None),
                ("cancelled", T0 + 3 * SECOND_US + 100_000, "turn_cancelled"),
            ),
        )

        # Job 4: retried. The 0029 row keeps its first failure; the projection
        # carries the retry-aware success. Output belongs to the job.
        _open_job(writer, job_id=JOB_4, created_us=T0 - 15 * SECOND_US)
        _run_first_attempt(writer, job_id=JOB_4, attempt_id="attempt-a4-4a", started_us=T0)
        _outcome(
            writer,
            job_id=JOB_4,
            attempt_id="attempt-a4-4a",
            terminal_state="failed",
            occurred_us=T0 + 2 * SECOND_US,
            error_code="provider_error",
            retryable=True,
        )
        _settle_job_row(
            writer,
            job_id=JOB_4,
            state="failed",
            attempt_id="attempt-a4-4a",
            started_us=T0,
            ended_us=T0 + 2 * SECOND_US,
            error_code="provider_error",
        )
        _projection(
            writer,
            job_id=JOB_4,
            state="retryable",
            attempt_id="attempt-a4-4a",
            updated_us=T0 + 2 * SECOND_US,
            error_code="provider_error",
        )
        _append_retry_attempt(
            writer,
            job_id=JOB_4,
            attempt_id="attempt-a4-4b",
            retry_of_attempt_id="attempt-a4-4a",
            started_us=T0 + 3 * SECOND_US,
        )
        _update_projection(
            writer,
            job_id=JOB_4,
            state="running",
            attempt_id="attempt-a4-4b",
            expected_version=2,
            updated_us=T0 + 3 * SECOND_US,
        )
        _outcome(
            writer,
            job_id=JOB_4,
            attempt_id="attempt-a4-4b",
            terminal_state="succeeded",
            occurred_us=T0 + 8 * SECOND_US,
            result_message_id="msg-a4-4",
        )
        _update_projection(
            writer,
            job_id=JOB_4,
            state="succeeded",
            attempt_id="attempt-a4-4b",
            expected_version=3,
            updated_us=T0 + 8 * SECOND_US,
            finished_us=T0 + 8 * SECOND_US,
            result_message_id="msg-a4-4",
        )
        _turn(writer, turn_id="turn-a4-4", job_id=JOB_4, attempt_id="attempt-a4-4b", created_us=T0 + 4 * SECOND_US)
        _call(
            writer,
            call_id="toolcall-a4-5",
            job_id=JOB_4,
            attempt_id="attempt-a4-4b",
            turn_id="turn-a4-4",
            ordinal=0,
            events=(
                ("prepared", T0 + 4 * SECOND_US, None),
                ("policy_checking", T0 + 4 * SECOND_US + 50_000, None),
                ("running", T0 + 4 * SECOND_US + 100_000, None),
                ("succeeded", T0 + 4 * SECOND_US + 400_000, None),
            ),
        )

        # Job 5: still running, its call still open.
        _open_job(writer, job_id=JOB_5, created_us=T0 + 7 * SECOND_US)
        _run_first_attempt(writer, job_id=JOB_5, attempt_id="attempt-a4-5", started_us=T0 + 12 * SECOND_US)
        _projection(
            writer,
            job_id=JOB_5,
            state="running",
            attempt_id="attempt-a4-5",
            updated_us=T0 + 12 * SECOND_US,
        )
        _turn(writer, turn_id="turn-a4-5", job_id=JOB_5, attempt_id="attempt-a4-5", created_us=T0 + 13 * SECOND_US)
        _call(
            writer,
            call_id="toolcall-a4-6",
            job_id=JOB_5,
            attempt_id="attempt-a4-5",
            turn_id="turn-a4-5",
            ordinal=0,
            events=(("prepared", T0 + 13 * SECOND_US + 200_000, None),),
        )

        # Job 6: a settled turn with no tool calls (observed zero).
        _open_job(writer, job_id=JOB_6, created_us=T0 - 12 * SECOND_US)
        _run_first_attempt(writer, job_id=JOB_6, attempt_id="attempt-a4-6", started_us=T0 + 8 * SECOND_US)
        _outcome(
            writer,
            job_id=JOB_6,
            attempt_id="attempt-a4-6",
            terminal_state="succeeded",
            occurred_us=T0 + 17 * SECOND_US,
            result_message_id="msg-a4-6",
        )
        _settle_job_row(
            writer,
            job_id=JOB_6,
            state="succeeded",
            attempt_id="attempt-a4-6",
            started_us=T0 + 8 * SECOND_US,
            ended_us=T0 + 17 * SECOND_US,
            result_message_id="msg-a4-6",
        )
        _projection(
            writer,
            job_id=JOB_6,
            state="succeeded",
            attempt_id="attempt-a4-6",
            updated_us=T0 + 17 * SECOND_US,
            finished_us=T0 + 17 * SECOND_US,
            result_message_id="msg-a4-6",
        )
        _turn(writer, turn_id="turn-a4-6", job_id=JOB_6, attempt_id="attempt-a4-6", created_us=T0 + 9 * SECOND_US)

        # Job 7: cut off by a recorded limit code. Every code names the same run.
        _open_job(writer, job_id=JOB_7, created_us=T0 - 7 * SECOND_US)
        _run_first_attempt(writer, job_id=JOB_7, attempt_id="attempt-a4-7", started_us=T0 + 2 * SECOND_US)
        _outcome(
            writer,
            job_id=JOB_7,
            attempt_id="attempt-a4-7",
            terminal_state="failed",
            occurred_us=T0 + 4 * SECOND_US,
            error_code="budget_exceeded",
        )
        _settle_job_row(
            writer,
            job_id=JOB_7,
            state="failed",
            attempt_id="attempt-a4-7",
            started_us=T0 + 2 * SECOND_US,
            ended_us=T0 + 4 * SECOND_US,
            error_code="budget_exceeded",
        )
        _projection(
            writer,
            job_id=JOB_7,
            state="failed",
            attempt_id="attempt-a4-7",
            updated_us=T0 + 4 * SECOND_US,
            finished_us=T0 + 4 * SECOND_US,
            error_code="budget_exceeded",
        )
        _turn(writer, turn_id="turn-a4-7", job_id=JOB_7, attempt_id="attempt-a4-7", created_us=T0 + 3 * SECOND_US)
        _call(
            writer,
            call_id="toolcall-a4-7",
            job_id=JOB_7,
            attempt_id="attempt-a4-7",
            turn_id="turn-a4-7",
            ordinal=0,
            events=(
                ("prepared", T0 + 3 * SECOND_US, None),
                ("policy_checking", T0 + 3 * SECOND_US + 50_000, None),
                ("failed", T0 + 3 * SECOND_US + 200_000, "budget_exceeded"),
            ),
            failure_code="budget_exceeded",
        )

        # Job 8: queued and never started.
        _open_job(writer, job_id=JOB_8, created_us=T0 + 20 * SECOND_US)


def build_seeded_workspace(path: Path) -> None:
    """Build and seed the fixture workspace at ``path`` (used by the sample run)."""
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    try:
        manifest.seed_conversation_and_queue(holder)
        _seed_workload(holder)
    finally:
        holder.connection.close()


@pytest.fixture(scope="module")
def baseline(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A fully migrated, empty workspace: the no-data case."""
    path = tmp_path_factory.mktemp("a4-baseline") / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    return path


@pytest.fixture(scope="module")
def seeded(baseline: Path, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A copy of the baseline with the known workload seeded into it."""
    path = tmp_path_factory.mktemp("a4-seeded") / "workspace.sqlite"
    shutil.copyfile(baseline, path)
    holder = m1.take_ownership(path)
    try:
        manifest.seed_conversation_and_queue(holder)
        _seed_workload(holder)
    finally:
        holder.connection.close()
    yield path


def _distribution(report: Mapping[str, Any], dimension: str) -> Mapping[str, Any]:
    value = report["dimensions"][dimension]["distribution"]
    assert isinstance(value, Mapping), report["dimensions"][dimension]
    return value


def test_reports_the_seeded_workload_numbers(seeded: Path) -> None:
    report = extract_a4_report(seeded, generated_at_us=1_760_000_000_000_000)

    assert report["report"] == REPORT_KIND
    assert report["report_version"] == 1
    assert report["generated_at_us"] == 1_760_000_000_000_000
    assert report["source"]["database"] == "workspace.sqlite"
    assert report["source"]["read_only"] is True
    assert report["scope"] == {"workspace_id": WORKSPACE_ID, "conversation_id": None}
    assert report["parameters"]["min_samples_for_distribution"] == 5
    assert set(report["dimensions"]) == EXPECTED_DIMENSIONS

    coverage = report["coverage"]
    assert coverage["turns"] == 7
    assert coverage["generation_jobs"] == 8
    assert coverage["generation_job_status_projections"] == 7
    assert coverage["generation_attempts"] == 8
    assert coverage["attempt_outcomes"] == 7
    assert coverage["assistant_messages"] == 5
    assert coverage["assistant_message_parts"] == 5
    assert coverage["tool_calls"] == 7
    assert coverage["tool_lifecycle_events"] == 21
    assert coverage["queued_submissions"] == 1
    assert coverage["distinct_conversations"] == 1
    assert coverage["attempts_with_turn"] == 7
    assert coverage["attempts_without_turn"] == 1
    assert coverage["missing_tables"] == []
    assert coverage["job_settlement_basis"] == {
        "job_status_projection": 7,
        "unsettled": 1,
    }

    # The layered terminal states are reported separately and do not agree.
    states = report["recorded_terminal_states"]
    assert states["turn_rows"] == {"running": 7}
    assert states["generation_attempt_rows"] == {"running": 8}
    assert states["attempt_outcomes"] == {"cancelled": 1, "failed": 3, "succeeded": 3}
    assert states["generation_job_rows"] == {
        "cancelled": 1,
        "failed": 3,
        "queued": 1,
        "running": 1,
        "succeeded": 2,
    }
    assert states["generation_job_status_projections"] == {
        "cancelled": 1,
        "failed": 2,
        "running": 1,
        "succeeded": 3,
    }
    assert states["tool_call_ledger_final"] == {
        "cancelled": 1,
        "failed": 2,
        "open": 1,
        "succeeded": 3,
    }
    assert states["queued_submissions"] == {"queued": 1}

    turn_elapsed = report["dimensions"]["turn_elapsed_us"]
    assert turn_elapsed["sample_count"] == 5
    assert turn_elapsed["zero_count"] == 0
    assert turn_elapsed["status"] == "measured"
    assert turn_elapsed["distribution"] == {
        "min": 2 * SECOND_US,
        "p50": 4 * SECOND_US,
        "p90": 8 * SECOND_US,
        "p99": 8 * SECOND_US,
        "max": 8 * SECOND_US,
    }
    assert turn_elapsed["excluded"] == {
        "count": 2,
        "reasons": {"limit_hit_censored": 1, "no_recorded_end": 1},
    }
    assert turn_elapsed["end_basis_counts"] == {
        "attempt.ended_at_us": 0,
        "attempt_outcome.occurred_at_us": 5,
        "turn.finished_at_us": 0,
    }
    assert turn_elapsed["outliers"][0] == {"subject_id": "turn-a4-6", "value": 8 * SECOND_US}
    assert turn_elapsed["outliers"][1] == {"subject_id": "turn-a4-1", "value": 6 * SECOND_US}
    assert turn_elapsed["strata"]["outcome.succeeded"]["sample_count"] == 3
    assert turn_elapsed["strata"]["outcome.succeeded"]["status"] == "insufficient_samples"
    assert turn_elapsed["strata"]["attempt.retry"]["sample_count"] == 1
    assert turn_elapsed["strata"]["tools.none"]["sample_count"] == 1
    assert turn_elapsed["strata"]["tools.some"]["sample_count"] == 4

    attempt_active = report["dimensions"]["attempt_active_us"]
    assert attempt_active["sample_count"] == 6
    assert attempt_active["distribution"] == {
        "min": 2 * SECOND_US,
        "p50": 4 * SECOND_US,
        "p90": 9 * SECOND_US,
        "p99": 9 * SECOND_US,
        "max": 9 * SECOND_US,
    }
    assert attempt_active["excluded"] == {
        "count": 2,
        "reasons": {"limit_hit_censored": 1, "no_recorded_end": 1},
    }
    assert attempt_active["end_basis_counts"]["attempt_outcome.occurred_at_us"] == 6
    assert attempt_active["strata"]["attempt.first"]["sample_count"] == 5
    assert attempt_active["strata"]["attempt.retry"]["sample_count"] == 1

    queue_wait = report["dimensions"]["queue_wait_us"]
    assert queue_wait["sample_count"] == 6
    assert queue_wait["distribution"] == {
        "min": 5 * SECOND_US,
        "p50": 10 * SECOND_US,
        "p90": 20 * SECOND_US,
        "p99": 20 * SECOND_US,
        "max": 20 * SECOND_US,
    }
    assert queue_wait["excluded"] == {
        "count": 2,
        "reasons": {"job_not_started": 1, "limit_hit_censored": 1},
    }

    output_bytes = report["dimensions"]["output_bytes"]
    expected_output = sorted(
        [
            len(to_canonical_json({"text": "ok"}).encode("utf-8"))
            + len(to_canonical_json({"text": "done"}).encode("utf-8")),
            len(to_canonical_json({"text": "partial"}).encode("utf-8")),
            len(to_canonical_json({"text": "cut"}).encode("utf-8")),
            len(to_canonical_json({"text": "retry-ok"}).encode("utf-8")),
            0,
        ]
    )
    assert output_bytes["sample_count"] == 5
    assert output_bytes["zero_count"] == 1
    assert output_bytes["distribution"] == {
        "min": expected_output[0],
        "p50": expected_output[2],
        "p90": expected_output[4],
        "p99": expected_output[4],
        "max": expected_output[4],
    }
    assert output_bytes["excluded"] == {
        "count": 3,
        "reasons": {"job_not_settled": 2, "limit_hit_censored": 1},
    }
    assert output_bytes["outliers"][-1] == {"subject_id": "job-a4-6", "value": 0}

    per_turn = report["dimensions"]["tool_calls_per_turn"]
    assert per_turn["sample_count"] == 5
    assert per_turn["zero_count"] == 1
    assert per_turn["distribution"] == {
        "min": 0,
        "p50": 1,
        "p90": 2,
        "p99": 2,
        "max": 2,
    }
    assert per_turn["excluded"] == {
        "count": 2,
        "reasons": {"attempt_unsettled": 1, "limit_hit_censored": 1},
    }

    per_attempt = report["dimensions"]["tool_calls_per_attempt"]
    assert per_attempt["sample_count"] == 6
    assert per_attempt["zero_count"] == 2
    assert per_attempt["distribution"] == {
        "min": 0,
        "p50": 1,
        "p90": 2,
        "p99": 2,
        "max": 2,
    }
    assert per_attempt["excluded"] == {
        "count": 2,
        "reasons": {"attempt_unsettled": 1, "limit_hit_censored": 1},
    }

    duration = report["dimensions"]["tool_call_duration_us"]
    assert duration["sample_count"] == 5
    assert duration["distribution"] == {
        "min": 100_000,
        "p50": 300_000,
        "p90": 500_000,
        "p99": 500_000,
        "max": 500_000,
    }
    assert duration["excluded"] == {
        "count": 2,
        "reasons": {"limit_hit_censored": 1, "open_tool_call": 1},
    }
    assert duration["strata"]["ledger.succeeded"]["sample_count"] == 3
    assert duration["strata"]["ledger.failed"]["sample_count"] == 1
    assert duration["strata"]["ledger.cancelled"]["sample_count"] == 1

    attempts_per_job = report["dimensions"]["attempts_per_job"]
    assert attempts_per_job["sample_count"] == 5
    assert attempts_per_job["distribution"] == {
        "min": 1,
        "p50": 1,
        "p90": 2,
        "p99": 2,
        "max": 2,
    }
    assert attempts_per_job["excluded"]["reasons"] == {
        "job_not_settled": 2,
        "limit_hit_censored": 1,
    }

    turns_per_job = report["dimensions"]["turns_per_job"]
    assert turns_per_job["sample_count"] == 5
    assert turns_per_job["distribution"] == {
        "min": 1,
        "p50": 1,
        "p90": 1,
        "p99": 1,
        "max": 1,
    }

    assert report["retries"] == {
        "generation_jobs": 8,
        "generation_attempts": 8,
        "jobs_with_retry": 1,
        "retry_attempts": 1,
        "outcomes_marked_retryable": 1,
        "jobs_without_attempt": 1,
    }

    concurrency = report["concurrency"]
    assert concurrency["settled_attempts_considered"] == 7
    assert concurrency["open_attempts_excluded"] == 1
    assert concurrency["max_concurrent_attempts"] == 5
    assert concurrency["max_concurrency_at_us"] == [T0 + 3 * SECOND_US]
    assert concurrency["overlapping_attempt_pairs"] == 12
    assert concurrency["attempts_with_overlap"] == 6

    limit_hits = report["limit_hits"]
    assert limit_hits["count"] == 1
    assert limit_hits["codes"] == ["budget_exceeded"]
    assert limit_hits["affected_jobs"] == [JOB_7]
    assert limit_hits["affected_attempts"] == ["attempt-a4-7"]
    assert limit_hits["affected_turns"] == ["turn-a4-7"]
    assert limit_hits["excluded_from_completed_distributions"] is True
    assert {
        entry["source"] for entry in limit_hits["cases"][0]["codes"]
    } == {
        "attempt_outcome",
        "generation_job",
        "job_status_projection",
        "tool_call",
        "tool_call_lifecycle",
    }

    censoring = report["censoring"]
    assert censoring["open_attempts"]["count"] == 1
    assert censoring["open_attempts"]["cases"] == [
        {"attempt_id": "attempt-a4-5", "lower_bound_active_us": 1_200_000}
    ]
    assert censoring["unstarted_jobs"]["count"] == 1
    assert censoring["unstarted_jobs"]["cases"] == [
        {"job_id": JOB_8, "lower_bound_queue_wait_us": 0}
    ]
    assert censoring["unsettled_turns"]["count"] == 1
    assert censoring["unsettled_turns"]["cases"] == [
        {"turn_id": "turn-a4-5", "lower_bound_elapsed_us": 200_000}
    ]
    assert censoring["tool_calls_without_recorded_end"]["count"] == 1
    assert censoring["tool_calls_without_recorded_end"]["cases"] == [
        {
            "tool_call_id": "toolcall-a4-6",
            "ledger_state": "prepared",
            "lower_bound_duration_us": 0,
        }
    ]
    assert censoring["limit_hit_runs"]["count"] == 1

    # Memory, CPU, child processes and context size are not recorded at all.
    unmeasured = {entry["dimension"]: entry for entry in report["unmeasured"]}
    assert set(unmeasured) == {"memory", "cpu", "child_process_count", "context_size"}
    assert all(
        entry["reason_code"] == "not_recorded_by_core" for entry in unmeasured.values()
    )

    # The report is JSON, and nothing in it is a float or NaN.
    json.dumps(report)


def test_an_empty_workspace_reports_zeros_and_unmeasured_dimensions(baseline: Path) -> None:
    report = extract_a4_report(baseline, generated_at_us=1)

    coverage = report["coverage"]
    assert coverage["turns"] == 0
    assert coverage["generation_jobs"] == 0
    assert coverage["generation_attempts"] == 0
    assert coverage["attempt_outcomes"] == 0
    assert coverage["assistant_messages"] == 0
    assert coverage["tool_calls"] == 0
    assert coverage["tool_lifecycle_events"] == 0
    assert coverage["queued_submissions"] == 0
    assert coverage["missing_tables"] == []
    assert coverage["job_settlement_basis"] == {}

    for name, dimension in report["dimensions"].items():
        assert dimension["status"] == "no_observations", name
        assert dimension["sample_count"] == 0, name
        assert dimension["zero_count"] == 0, name
        assert dimension["distribution"] is None, name
        assert dimension["outliers"] == [], name
        assert dimension["excluded"] == {"count": 0, "reasons": {}}, name
        for stratum_name, stratum in dimension["strata"].items():
            assert stratum["status"] == "no_observations", (name, stratum_name)
            assert stratum["sample_count"] == 0, (name, stratum_name)
            assert stratum["distribution"] is None, (name, stratum_name)

    assert report["retries"] == {
        "generation_jobs": 0,
        "generation_attempts": 0,
        "jobs_with_retry": 0,
        "retry_attempts": 0,
        "outcomes_marked_retryable": 0,
        "jobs_without_attempt": 0,
    }
    assert report["concurrency"]["max_concurrent_attempts"] == 0
    assert report["concurrency"]["overlapping_attempt_pairs"] == 0
    assert report["limit_hits"]["count"] == 0
    assert report["censoring"]["open_attempts"]["count"] == 0
    assert report["censoring"]["unstarted_jobs"]["count"] == 0
    assert report["censoring"]["unsettled_turns"]["count"] == 0
    assert report["censoring"]["tool_calls_without_recorded_end"]["count"] == 0

    unmeasured = {entry["dimension"]: entry for entry in report["unmeasured"]}
    assert set(unmeasured) == {
        "memory",
        "cpu",
        "child_process_count",
        "context_size",
        *EXPECTED_DIMENSIONS,
    }
    assert unmeasured["memory"]["reason_code"] == "not_recorded_by_core"
    assert unmeasured["cpu"]["reason_code"] == "not_recorded_by_core"
    assert unmeasured["child_process_count"]["reason_code"] == "not_recorded_by_core"
    for name in EXPECTED_DIMENSIONS:
        assert unmeasured[name]["reason_code"] == "no_observations_in_scope"
    json.dumps(report)


def test_extraction_never_writes_the_database(seeded: Path) -> None:
    before = seeded.read_bytes()

    report = extract_a4_report(seeded, generated_at_us=1)
    assert report["source"]["read_only"] is True
    assert seeded.read_bytes() == before

    with open_read_only(seeded) as connection:
        assert connection.execute("PRAGMA query_only").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM omnivia_chat_turns")
    assert seeded.read_bytes() == before


def test_the_cli_writes_json_to_stdout_and_not_to_the_database(
    seeded: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = seeded.read_bytes()

    assert main(["--database", str(seeded), "--generated-at-us", "7"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["report"] == REPORT_KIND
    assert parsed["generated_at_us"] == 7
    assert seeded.read_bytes() == before


def test_a_schema_without_chat_tables_is_unmeasured_not_zero(tmp_path: Path) -> None:
    path = tmp_path / "unrelated.sqlite"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE unrelated (value INTEGER)")
    connection.commit()
    connection.close()

    report = extract_a4_report(path)
    assert report["coverage"]["turns"] == 0
    assert report["coverage"]["missing_tables"] == list(EXPECTED_TABLES)
    for name, dimension in report["dimensions"].items():
        assert dimension["status"] == "unmeasured", name
        assert dimension["reason_code"] == "schema_missing", name
        assert dimension["sample_count"] == 0, name
        assert dimension["distribution"] is None, name
        assert dimension["strata"] == {}, name
    unmeasured = {entry["dimension"]: entry["reason_code"] for entry in report["unmeasured"]}
    assert unmeasured["memory"] == "not_recorded_by_core"
    for name in EXPECTED_DIMENSIONS:
        assert unmeasured[name] == "schema_missing"


def test_a_file_that_is_not_a_workspace_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "not-a-database.sqlite"
    path.write_bytes(b"this is not a sqlite database")
    with pytest.raises(MeasurementError):
        extract_a4_report(path)
    with pytest.raises(MeasurementError):
        extract_a4_report(tmp_path / "missing.sqlite")
