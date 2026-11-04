"""D2: the Run projection is bounded and says when it truncated."""

from __future__ import annotations

import pytest
from omnivia_core_runtime.service.chat_turn_run_projection import (
    MAX_ITEMS,
    RunAttempts,
    project_run_attempts,
)


def test_a_projection_cannot_exceed_its_bound() -> None:
    with pytest.raises(ValueError, match=str(MAX_ITEMS)):
        RunAttempts(run_id="r", items=tuple(("a", None) for _ in range(MAX_ITEMS + 1)), truncated=True)


def test_no_work_unavailable_and_truncated_are_three_different_things() -> None:
    empty = RunAttempts(run_id="r", items=(), truncated=False, state="empty")
    unavailable = RunAttempts(run_id="r", items=(), truncated=False, state="unavailable")
    # Both are empty, and the reader is told different things about them.
    assert empty.items == unavailable.items == ()
    assert (empty.state, unavailable.state) == ("empty", "unavailable")


def test_truncation_is_a_flag_not_an_inference() -> None:
    exact = RunAttempts(run_id="r", items=tuple(("a", None) for _ in range(MAX_ITEMS)), truncated=False)
    assert len(exact.items) == MAX_ITEMS and exact.truncated is False


def test_unavailable_history_is_not_read_at_all() -> None:
    """The absence of rows must not be turned into a claim about what happened."""
    import sqlite3

    view = project_run_attempts(
        sqlite3.connect(":memory:"), workspace_id="ws", run_id="run-1",
        history_available=False,
    )
    assert (view.state, view.items, view.truncated) == ("unavailable", (), False)


def test_a_state_that_cannot_be_interpreted_is_refused() -> None:
    with pytest.raises(ValueError, match="not a projection state"):
        RunAttempts(run_id="r", items=(), truncated=False, state="partial")


def test_covered_with_nothing_in_it_is_a_contradiction() -> None:
    with pytest.raises(ValueError, match="claims coverage it does not have"):
        RunAttempts(run_id="r", items=(), truncated=False, state="covered")


def test_a_projection_must_name_its_run() -> None:
    with pytest.raises(ValueError, match="must name the Run"):
        RunAttempts(run_id="", items=(), truncated=False, state="empty")
