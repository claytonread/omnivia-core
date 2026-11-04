"""A terminal generation settles the Attempt and the Turn it named (A4 finding 1).

The A4 extractor found both rows claiming to describe an end they never recorded: the
attempt's `ended_at_us` had no writer at all (0029's guard refused every update), and a
turn, once the tool-call path opened one, stayed `running` after its attempt's outcome said
otherwise. These tests hold the settlement to three rules -- the real state and time, once,
and no turn where none was opened -- and they exercise the two production terminal paths
(a provider stream's terminal event, and the stop command) rather than the helper alone.

The mapping test drives `settle_terminal_attempt` directly for the states the fixture cannot
reach through a provider stream. That is the helper's contract; the wiring is proved by the
provider and stop-command tests.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.service.chat_generation import (
    append_provider_generation_event,
)
from omnivia_core_runtime.service.chat_tool_lifecycle import open_chat_turn
from omnivia_core_runtime.service.chat_turn_settlement import settle_terminal_attempt
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WORKSPACE_ID = manifest.WORKSPACE_ID
BASE_US = manifest.BASE_US
TURN_ID = "turn-settlement-1"

#: When the generation's terminal fact is recorded. Later than the attempt's start and
#: later than the turn's own creation, which is what both rows' CHECKs require.
SETTLED_US = BASE_US + 60

RESULT_MESSAGE_ID = "msg-settlement-result"


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[manifest.m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = manifest.m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    yield holder
    holder.connection.close()


def open_turn(holder: manifest.m1.Owned) -> chat.ChatTurn:
    return open_chat_turn(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        generation_job_id=manifest.JOB_ID,
        generation_attempt_id=manifest.ATTEMPT_ID,
        turn_id=TURN_ID,
        now_us=BASE_US + 40,
    )


def provider_event(event_type: str, **fields: object) -> dict[str, object]:
    wire: dict[str, object] = {
        "invocationId": "provider-invocation-settlement-1",
        "attemptId": "provider-attempt-settlement-1",
        "ordinal": fields.pop("ordinal", 0),
        "eventType": event_type,
        "schemaVersion": 1,
        "occurredAt": "2049-04-01T00:00:00Z",
        "receivedAt": "2049-04-01T00:00:00Z",
    }
    wire.update(fields)
    return wire


STREAM_START = provider_event(
    "stream-start", providerEventId="provider-event-settlement-1"
)
FINISH = provider_event(
    "finish",
    ordinal=2,
    providerEventId="provider-event-settlement-2",
    finishReason="stop",
    usage={"inputTokens": 1, "outputTokens": 1},
    responseMetadata={},
    cancellationState="not_cancelled",
)
ERROR = provider_event(
    "error",
    ordinal=2,
    providerEventId="provider-event-settlement-3",
    errorCode="invalid-request",
    safeMessage="the provider refused this request",
    retryable=False,
    statusClass="client_error",
)


def commit_result_message(
    holder: manifest.m1.Owned, *, now_us: int = BASE_US + 25
) -> str:
    """The assistant message a succeeded generation names. 0029 requires one to exist.

    The seeded conversation already holds three messages, so this advances the
    conversation's own sequence first: 0029 refuses a message that points behind it.
    """
    with manifest.writer(holder) as w:
        w.update_conversation(
            conversation_id=manifest.CONVERSATION_ID,
            expected_graph_revision=1,
            graph_revision=1,
            latest_conversation_sequence=4,
            state="active",
            updated_at_us=now_us - 1,
        )
        w.append_message(
            message_id=RESULT_MESSAGE_ID,
            conversation_id=manifest.CONVERSATION_ID,
            role="assistant",
            author_type="provider",
            parent_message_id=manifest.TRIGGER_MESSAGE_ID,
            conversation_sequence=4,
            schema_version=1,
            content_hash="sha256:" + "d" * 64,
            completion_status="complete",
            visibility="standard",
            created_on_branch_id=manifest.BRANCH_ID,
            generation_job_id=manifest.JOB_ID,
            created_at_us=now_us,
            committed_at_us=now_us,
        )
    return RESULT_MESSAGE_ID


def append(
    holder: manifest.m1.Owned,
    wire: dict[str, object],
    *,
    now_us: int,
    result_message_id: str | None = None,
) -> chat.GenerationEvent | None:
    return append_provider_generation_event(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        generation_job_id=manifest.JOB_ID,
        generation_attempt_id=manifest.ATTEMPT_ID,
        provider_event=wire,
        result_message_id=result_message_id,
        now_us=now_us,
        lease_owner=manifest.LEASE_OWNER,
    )


def attempt_row(holder: manifest.m1.Owned) -> tuple[str, int | None]:
    row = holder.connection.execute(
        "SELECT state, ended_at_us FROM omnivia_chat_generation_attempts "
        "WHERE workspace_id = ? AND generation_attempt_id = ?",
        (WORKSPACE_ID, manifest.ATTEMPT_ID),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def turn_row(holder: manifest.m1.Owned) -> chat.ChatTurn:
    turn = chat.read_chat_turn(
        holder.connection, workspace_id=WORKSPACE_ID, turn_id=TURN_ID
    )
    assert turn is not None
    return turn


def turn_count(holder: manifest.m1.Owned) -> int:
    return holder.connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_turns WHERE workspace_id = ?",
        (WORKSPACE_ID,),
    ).fetchone()[0]


def test_a_succeeded_generation_settles_its_attempt_and_turn(
    owned: manifest.m1.Owned,
) -> None:
    """The provider's own finish writes both ends, in the transaction that records it."""
    opened = open_turn(owned)
    assert opened.state == "running" and opened.finished_at_us is None
    commit_result_message(owned)
    append(owned, STREAM_START, now_us=BASE_US + 50)

    append(owned, FINISH, now_us=SETTLED_US, result_message_id=RESULT_MESSAGE_ID)

    assert attempt_row(owned) == ("succeeded", SETTLED_US)
    settled = turn_row(owned)
    assert (settled.state, settled.finished_at_us) == ("succeeded", SETTLED_US)
    assert settled.updated_at_us == SETTLED_US
    # One transition, so exactly one version step from the row the test opened.
    assert settled.version == opened.version + 1
    assert owned.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_failed_generation_settles_its_attempt_and_turn(
    owned: manifest.m1.Owned,
) -> None:
    open_turn(owned)
    append(owned, STREAM_START, now_us=BASE_US + 50)

    append(owned, ERROR, now_us=SETTLED_US)

    assert attempt_row(owned) == ("failed", SETTLED_US)
    settled = turn_row(owned)
    assert (settled.state, settled.finished_at_us) == ("failed", SETTLED_US)


def test_a_turn_waiting_on_a_review_settles_from_waiting(
    owned: manifest.m1.Owned,
) -> None:
    """A turn in `waiting` is a live state, so 0032 admits it into a terminal one."""
    opened = open_turn(owned)
    with manifest.writer(owned) as w:
        w.update_chat_turn(
            turn_id=opened.turn_id,
            expected_version=opened.version,
            state="waiting",
            current_step_id=None,
            updated_at_us=BASE_US + 45,
        )

    append(owned, ERROR, now_us=SETTLED_US)

    settled = turn_row(owned)
    assert (settled.state, settled.finished_at_us) == ("failed", SETTLED_US)


@pytest.mark.parametrize("terminal_state", ["succeeded", "failed", "cancelled"])
def test_every_terminal_state_reaches_both_rows(
    owned: manifest.m1.Owned, terminal_state: str
) -> None:
    """The three states a generation can end in are the three a turn can be settled to."""
    opened = open_turn(owned)

    with chat.chat_writer(
        owned.connection,
        owned.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=owned.generation,
    ) as writer:
        settled = settle_terminal_attempt(
            owned.connection,
            writer,
            generation_job_id=manifest.JOB_ID,
            generation_attempt_id=manifest.ATTEMPT_ID,
            terminal_state=terminal_state,
            now_us=SETTLED_US,
        )

    assert settled is not None
    assert attempt_row(owned) == (terminal_state, SETTLED_US)
    assert (settled.state, settled.finished_at_us) == (terminal_state, SETTLED_US)
    assert settled.version == opened.version + 1


def test_a_replayed_settlement_moves_nothing_twice(owned: manifest.m1.Owned) -> None:
    """A second settlement is a no-op in both rows: same end, same version, no new rows."""
    open_turn(owned)
    append(owned, ERROR, now_us=SETTLED_US)
    first_attempt = attempt_row(owned)
    first_turn = turn_row(owned)
    counts = {
        table: owned.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in (
            "omnivia_chat_turns",
            "omnivia_chat_generation_attempts",
            "omnivia_chat_generation_attempt_outcomes",
        )
    }

    with chat.chat_writer(
        owned.connection,
        owned.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=owned.generation,
    ) as writer:
        replayed = settle_terminal_attempt(
            owned.connection,
            writer,
            generation_job_id=manifest.JOB_ID,
            generation_attempt_id=manifest.ATTEMPT_ID,
            terminal_state="failed",
            now_us=SETTLED_US + 1_000,
        )

    assert replayed == first_turn
    assert attempt_row(owned) == first_attempt
    assert {
        table: owned.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in counts
    } == counts


def test_a_terminal_generation_authors_no_turn_it_did_not_open(
    owned: manifest.m1.Owned,
) -> None:
    """Settlement settles a turn; it never manufactures one for a historic attempt."""
    assert turn_count(owned) == 0

    append(owned, ERROR, now_us=SETTLED_US)

    assert attempt_row(owned) == ("failed", SETTLED_US)
    assert turn_count(owned) == 0


def test_a_terminal_stamp_behind_the_start_settles_without_failing(
    owned: manifest.m1.Owned,
) -> None:
    """A clock behind the attempt's own start may not leave it running.

    0029 refuses an end before a start, so a stamped-before-it-started terminal fact settles
    at the start. The alternative -- refusing the write -- is the defect this slice removes:
    an attempt that never ends. The state is the fact; the duration reads zero.
    """
    opened = open_turn(owned)
    with chat.chat_writer(
        owned.connection,
        owned.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=owned.generation,
    ) as writer:
        settled = settle_terminal_attempt(
            owned.connection,
            writer,
            generation_job_id=manifest.JOB_ID,
            generation_attempt_id=manifest.ATTEMPT_ID,
            terminal_state="failed",
            now_us=BASE_US + 1,
        )

    assert attempt_row(owned) == ("failed", BASE_US + 20), "the attempt's own start is the floor"
    assert settled is not None
    assert (settled.state, settled.finished_at_us) == ("failed", opened.updated_at_us), (
        "the turn's last recorded time is its floor"
    )


_GUARD_REFUSALS = (
    pytest.param(
        (
            "UPDATE omnivia_chat_generation_attempts SET state = 'running', ended_at_us = NULL "
            "WHERE generation_attempt_id = :attempt_id"
        ),
        "settles once, from running",
        id="back-to-running",
    ),
    pytest.param(
        (
            "UPDATE omnivia_chat_generation_attempts SET state = 'cancelled', "
            "ended_at_us = :ended_at_us WHERE generation_attempt_id = :attempt_id"
        ),
        "settles once, from running",
        id="a-second-settlement",
    ),
    pytest.param(
        (
            "UPDATE omnivia_chat_generation_attempts SET attempt_number = 9 "
            "WHERE generation_attempt_id = :attempt_id"
        ),
        "identity is immutable",
        id="a-moved-attempt-number",
    ),
    pytest.param(
        (
            "UPDATE omnivia_chat_generation_attempts SET started_at_us = started_at_us + 1 "
            "WHERE generation_attempt_id = :attempt_id"
        ),
        "identity is immutable",
        id="a-moved-start-time",
    ),
)


@pytest.mark.parametrize(("sql", "message"), _GUARD_REFUSALS)
def test_the_attempt_guard_admits_settlement_and_nothing_else(
    owned: manifest.m1.Owned, sql: str, message: str
) -> None:
    """0083 replaces 0029's blanket append-only guard with a one-way settlement guard."""
    open_turn(owned)
    append(owned, ERROR, now_us=SETTLED_US)
    with (
        chat.chat_writer(
            owned.connection,
            owned.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=owned.generation,
        ) as writer,
        pytest.raises(sqlite3.IntegrityError, match=message),
    ):
        writer.connection.execute(
            sql,
            {"attempt_id": manifest.ATTEMPT_ID, "ended_at_us": SETTLED_US + 5},
        )

    # The refused statement wrote nothing: the row is exactly what settlement left.
    assert attempt_row(owned) == ("failed", SETTLED_US)


# --- B2 D2: a settlement is where an attempt without a turn joins its Run ----------------


def test_a_settled_attempt_without_a_turn_is_linked_with_none(
    tmp_path: Path,
) -> None:
    """Coverage for the attempt a provider never saw: no turn exists, the link still does.

    The executor links a running attempt when its turn opens, so an attempt that never
    reached a provider -- no request sent, no assistant turn, no turn row to link to --
    would otherwise never join the Run its job was admitted under, and the projection would
    report that Run `unavailable` for ever. The settlement is the last fact the attempt has,
    so it is where the link is completed, with the absence stated rather than filled in.
    """
    from omnivia_core_runtime.service.chat_turn_run_projection import project_job_run
    from test_chat_turn_run_admission import WS

    path = tmp_path / "ws.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = manifest.m1.take_ownership(path)
    try:
        # The shared fixture admits the seeded submission the way its command would, so the
        # Run exists before the attempt does -- which is the state this test needs.
        manifest.seed_running_attempt(holder)
        rows = holder.connection.execute(
            "SELECT run_id FROM omnivia_runtime_runs"
        ).fetchall()
        assert len(rows) == 1
        run_id = str(rows[0][0])
        with chat.chat_writer(
            holder.connection, holder.identity, workspace_id=WORKSPACE_ID,
            fencing_generation=holder.generation,
        ) as writer:
            settle_terminal_attempt(
                holder.connection,
                writer,
                generation_job_id=manifest.JOB_ID,
                generation_attempt_id=manifest.ATTEMPT_ID,
                terminal_state="failed",
                now_us=SETTLED_US,
            )
        # No turn was opened, so the link names the attempt and no turn.
        assert holder.connection.execute(
            "SELECT run_id, generation_attempt_id, turn_id "
            "FROM omnivia_chat_turn_run_links"
        ).fetchall() == [(run_id, manifest.ATTEMPT_ID, None)]
        # And the read side can now attest complete coverage instead of `unavailable`.
        projected = project_job_run(
            holder.connection, workspace_id=WS, generation_job_id=manifest.JOB_ID
        )
        assert projected is not None
        assert projected[1].state == "covered"
        assert projected[1].items == ((manifest.ATTEMPT_ID, None),)
    finally:
        holder.connection.close()
