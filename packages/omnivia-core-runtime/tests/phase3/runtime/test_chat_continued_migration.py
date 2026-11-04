"""0084: a predecessor attempt and its turn end as `continued` at the boundary.

The owner's 4 November resolution selects a terminal `continued` for an attempt that ends
by continuing the same work in an identified successor. These tests hold the three things
that decision needs: the schema admits the word and nothing else moved, the guard stays
one-way, and the boundary that writes it is the continuation's own transaction.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

m1 = manifest.m1
WORKSPACE_ID = manifest.WORKSPACE_ID


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    yield holder
    holder.connection.close()


def table_sql(holder: m1.Owned, name: str) -> str:
    row = holder.connection.execute(
        "SELECT sql FROM sqlite_master WHERE name = ?", (name,)
    ).fetchone()
    assert row is not None and row[0] is not None
    return str(row[0])


def trigger_sql(holder: m1.Owned, name: str) -> str:
    row = holder.connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = ?", (name,)
    ).fetchone()
    assert row is not None, f"trigger {name} is missing"
    return str(row[0])


def test_0084_widens_both_state_vocabularies_by_exactly_one_word(
    owned: m1.Owned,
) -> None:
    attempts = table_sql(owned, "omnivia_chat_generation_attempts")
    turns = table_sql(owned, "omnivia_chat_turns")
    assert "CHECK (state IN ('running', 'succeeded', 'failed', 'cancelled', 'continued'))" in attempts
    assert (
        "CHECK (state IN ('running', 'waiting', 'succeeded', 'failed', 'cancelled', 'continued'))"
        in turns
    )
    # The end rule follows the state: `continued` is terminal, so it carries an end.
    assert "state NOT IN ('succeeded', 'failed', 'cancelled', 'continued')" in turns
    # Nothing else about either definition moved.
    assert "UNIQUE (workspace_id, generation_job_id, attempt_number)" in attempts
    assert "UNIQUE (workspace_id, conversation_id, turn_id)" in turns


def test_0084_carries_every_guard_across_the_rebuild(owned: m1.Owned) -> None:
    """A rebuild that lost a guard would be a rewrite wearing a widening's name."""
    names = {
        (row[0], row[1])
        for row in owned.connection.execute(
            "SELECT name, tbl_name FROM sqlite_master WHERE type = 'trigger'"
        )
    }
    for name in (
        "omnivia_guard_chat_generation_attempts_insert",
        "omnivia_guard_chat_generation_attempts_update",
        "omnivia_guard_chat_generation_attempts_delete",
        "omnivia_guard_chat_turns_insert",
        "omnivia_guard_chat_turns_update",
        "omnivia_guard_chat_turns_delete",
    ):
        assert any(trigger == name for trigger, _ in names), name
    # The two triggers on OTHER tables that name these tables in their bodies are lifted
    # by the migration and must come back.
    assert any(trigger == "omnivia_guard_chat_directions_update" for trigger, _ in names)
    assert any(
        trigger == "omnivia_guard_chat_generation_continuations_insert"
        for trigger, _ in names
    )
    assert trigger_sql(owned, "omnivia_guard_chat_generation_attempts_update").find(
        "IN ('succeeded', 'failed', 'cancelled', 'continued')"
    ) >= 0
    assert trigger_sql(owned, "omnivia_guard_chat_turns_update").find("'continued'") >= 0


def test_the_settlement_guard_admits_continued_from_running_and_nothing_else(
    owned: m1.Owned,
) -> None:
    """One way, once: a settled attempt cannot reopen, and `continued` is not a reopen."""
    attempt_id = manifest.ATTEMPT_ID
    assert owned.connection.execute(
        "SELECT state FROM omnivia_chat_generation_attempts WHERE generation_attempt_id = ?",
        (attempt_id,),
    ).fetchone() == ("running",)

    with chat.chat_writer(
        owned.connection,
        owned.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=owned.generation,
    ) as writer:
        assert writer.settle_generation_attempt(
            generation_attempt_id=attempt_id,
            state="continued",
            ended_at_us=manifest.BASE_US + 60,
        )

    # A second settlement of any kind is refused by 0083's guard, `continued` included.
    with chat.chat_writer(
        owned.connection,
        owned.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=owned.generation,
    ) as writer:
        assert not writer.settle_generation_attempt(
            generation_attempt_id=attempt_id,
            state="succeeded",
            ended_at_us=manifest.BASE_US + 70,
        )
    assert owned.connection.execute(
        "SELECT state, ended_at_us FROM omnivia_chat_generation_attempts "
        "WHERE generation_attempt_id = ?",
        (attempt_id,),
    ).fetchone() == ("continued", manifest.BASE_US + 60)
    assert owned.connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert owned.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
