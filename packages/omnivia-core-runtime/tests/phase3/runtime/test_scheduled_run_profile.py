"""A12: the scheduled-run profile is versioned, finite, and refuses at each of its limits.

The dispatcher's side of each limit (what is posted, recorded or withheld) is in
`test_schedule_dispatch.py`; these are the decisions themselves, at and either side of each
ceiling.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from omnivia_core_runtime.service.b2_pilot_budget import (
    REASON_ALLOWANCE_EXHAUSTED,
    REASON_RESERVATION_EXCEEDS_ALLOWANCE,
    REASON_UNRESOLVED_USAGE,
    BudgetState,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.scheduled_run_profile import (
    REASON_ATTEMPTS_EXHAUSTED,
    REASON_CONCURRENCY,
    REASON_CONTENT_EXHAUSTED,
    REASON_DAILY_LIMIT,
    REASON_PROFILE_INCOMPLETE,
    REASON_WINDOW_EXPIRED,
    SCHEDULED_RUN_PROFILE_ID,
    SCHEDULED_RUN_V1,
    RunUsage,
    ScheduledRunProfile,
    admit_occurrence,
    catch_up_us,
    may_dispatch_attempt,
)

COMPLETE = ScheduledRunProfile(runs_per_day=4, catch_up_window_ms=3_600_000)


def test_the_proposal_is_versioned_reuses_b2_and_leaves_the_two_owner_inputs_open() -> None:
    assert SCHEDULED_RUN_PROFILE_ID == "scheduled-run-v1"
    run = SCHEDULED_RUN_V1.run
    assert run is B2_PILOT_V1
    assert (
        run.execution_window_ms,
        run.generation_attempts,
        run.generated_content_bytes,
        run.provider_tokens,
        run.execution_slots,
    ) == (300_000, 8, 262_144, 65_536, 1)
    assert SCHEDULED_RUN_V1.open_owner_inputs() == ("runs_per_day", "catch_up_window_ms")
    assert COMPLETE.open_owner_inputs() == ()


def test_the_digest_names_every_ceiling() -> None:
    assert SCHEDULED_RUN_V1.digest() == ScheduledRunProfile().digest()
    variants = [
        SCHEDULED_RUN_V1,
        COMPLETE,
        replace(COMPLETE, runs_per_day=5),
        replace(COMPLETE, catch_up_window_ms=0),
        replace(COMPLETE, run=replace(B2_PILOT_V1, generation_attempts=1)),
    ]
    assert len({profile.digest() for profile in variants}) == len(variants)


@pytest.mark.parametrize(
    "fields",
    [{"runs_per_day": 0}, {"runs_per_day": -1}, {"runs_per_day": True}, {"catch_up_window_ms": -1},
     {"catch_up_window_ms": 1.5}, {"run": None}],
)
def test_a_ceiling_that_is_not_a_finite_count_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises((TypeError, ValueError)):
        ScheduledRunProfile(**fields)  # type: ignore[arg-type]


def test_an_incomplete_profile_admits_nothing() -> None:
    assert admit_occurrence(SCHEDULED_RUN_V1, unresolved_runs=0, posted_last_day=0) == REASON_PROFILE_INCOMPLETE
    usage = RunUsage(elapsed_ms=0, attempts=0, content_bytes=0, budget=BudgetState())
    decision = may_dispatch_attempt(SCHEDULED_RUN_V1, usage, requested_tokens=1)
    assert (decision.allowed, decision.reason) == (False, REASON_PROFILE_INCOMPLETE)


@pytest.mark.parametrize(
    ("unresolved", "posted", "reason"),
    [
        (0, 0, None),
        (0, 3, None),
        (0, 4, REASON_DAILY_LIMIT),  # the fourth post in 24 hours was the last
        (1, 0, REASON_CONCURRENCY),  # B2's one slot is held
        (1, 4, REASON_CONCURRENCY),
    ],
)
def test_an_occurrence_is_refused_at_each_workspace_limit(unresolved: int, posted: int, reason: str | None) -> None:
    assert admit_occurrence(COMPLETE, unresolved_runs=unresolved, posted_last_day=posted) == reason


def test_a_schedule_s_catch_up_counts_only_up_to_the_ceiling() -> None:
    assert catch_up_us(COMPLETE, 7_200_000_000) == 3_600_000_000
    assert catch_up_us(COMPLETE, 60_000_000) == 60_000_000
    assert catch_up_us(SCHEDULED_RUN_V1, 7_200_000_000) == 0


def _usage(**fields: object) -> RunUsage:
    values: dict[str, object] = {"elapsed_ms": 0, "attempts": 1, "content_bytes": 0, "budget": BudgetState()}
    values.update(fields)
    return RunUsage(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("usage", "requested", "allowed", "reason"),
    [
        (_usage(), 1_000, True, None),
        (_usage(elapsed_ms=299_999), 1_000, True, None),
        (_usage(elapsed_ms=300_000), 1_000, False, REASON_WINDOW_EXPIRED),
        (_usage(attempts=7), 1_000, True, None),
        (_usage(attempts=8), 1_000, False, REASON_ATTEMPTS_EXHAUSTED),
        (_usage(content_bytes=262_143), 1_000, True, None),
        (_usage(content_bytes=262_144), 1_000, False, REASON_CONTENT_EXHAUSTED),
        (_usage(budget=BudgetState(unresolved_invocations=1)), 1_000, False, REASON_UNRESOLVED_USAGE),
        (_usage(budget=BudgetState(consumed_tokens=65_536)), 1_000, False, REASON_ALLOWANCE_EXHAUSTED),
        (_usage(budget=BudgetState(consumed_tokens=65_000)), 537, False, REASON_RESERVATION_EXCEEDS_ALLOWANCE),
        (_usage(budget=BudgetState(consumed_tokens=65_000)), 536, True, None),
    ],
    ids=[
        "fresh", "window-1ms-left", "window-reached", "attempt-8-allowed", "attempts-reached",
        "content-1-byte-left", "content-reached", "usage-unreported", "tokens-spent",
        "reservation-over", "reservation-exact",
    ],
)
def test_a_run_is_refused_its_next_dispatch_at_each_per_run_limit(
    usage: RunUsage, requested: int, allowed: bool, reason: str | None
) -> None:
    decision = may_dispatch_attempt(COMPLETE, usage, requested_tokens=requested)
    assert (decision.allowed, decision.reason) == (allowed, reason)


def test_nothing_in_production_uses_the_profile_but_the_unwired_dispatcher() -> None:
    source = Path(__file__).resolve().parents[3] / "src" / "omnivia_core_runtime"
    users = sorted(
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if path.name != "scheduled_run_profile.py" and "scheduled_run_profile" in path.read_text()
    )
    assert users == ["service/trigger_dispatch.py"]
