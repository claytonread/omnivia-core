"""A12: the scheduled-run profile is versioned, finite, and refuses at each of its limits.

The dispatcher's side of each limit (what is posted, recorded or withheld) is in
`test_schedule_dispatch.py`; these are the decisions themselves, at and either side of each
ceiling.
"""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path

import pytest
from omnivia_core_runtime.service import scheduled_run_profile
from omnivia_core_runtime.service.b2_pilot_budget import (
    REASON_ALLOWANCE_EXHAUSTED,
    REASON_RESERVATION_EXCEEDS_ALLOWANCE,
    REASON_UNRESOLVED_USAGE,
    BudgetState,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_pilot_profile import b2_pilot_profile
from omnivia_core_runtime.service.scheduled_run_profile import (
    APPROVED_PROFILE_DIGESTS,
    DAY_US,
    REASON_ATTEMPTS_EXHAUSTED,
    REASON_CONCURRENCY,
    REASON_CONTENT_EXHAUSTED,
    REASON_DAILY_LIMIT,
    REASON_PROFILE_INCOMPLETE,
    REASON_WINDOW_EXPIRED,
    SCHEDULED_RUN_PROFILE_ID,
    SCHEDULED_RUN_V1,
    SCHEDULED_RUN_V2,
    ProfileNotApproved,
    RunUsage,
    ScheduledRunProfile,
    admit_occurrence,
    catch_up_us,
    may_dispatch_attempt,
    require_approved_profile,
)

COMPLETE = ScheduledRunProfile(runs_per_day=4, catch_up_window_ms=3_600_000)

#: The real digests, as literals. A digest computed in the test could never disagree with the
#: code it checks, so a changed ceiling, field or window would pass unnoticed. The first two are
#: the ones the proposal document quotes.
B2_POLICY_DIGEST = "23f6a0a85827160d330f16b0d3a513e00b37f475c18825997d771ded9f446935"
#: The proposal as published: B2's per-Run policy, the 24-hour window, both owner inputs open.
PROPOSAL_DIGEST = "7a5b32028e61ba30d1060f6fe4389e8970d51cad5a256fe4d27de3dc4f990bd0"
#: `COMPLETE` above: this file's own two inputs. Not a proposed value, and not an approval.
COMPLETE_DIGEST = "51412fa4e5b5382a73a6966043ce0c983c08b98be27d2ec6273e6fde394d1f1c"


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


def test_the_real_digests_are_pinned_as_literals() -> None:
    # B2's policy, and the sealed pilot profile that names it: the basis this profile reuses whole.
    assert B2_PILOT_V1.digest() == B2_POLICY_DIGEST
    assert b2_pilot_profile().policy_defaults_ref == f"sha256:{B2_POLICY_DIGEST}"
    assert SCHEDULED_RUN_V1.run.digest() == B2_POLICY_DIGEST
    assert SCHEDULED_RUN_V1.digest() == PROPOSAL_DIGEST
    assert COMPLETE.digest() == COMPLETE_DIGEST


def test_the_24_hour_window_the_daily_ceiling_counts_over_is_part_of_the_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert DAY_US == 24 * 60 * 60 * 1_000_000
    proposal, complete = SCHEDULED_RUN_V1.digest(), COMPLETE.digest()
    monkeypatch.setattr(scheduled_run_profile, "DAY_US", DAY_US - 1)
    assert SCHEDULED_RUN_V1.digest() != proposal
    assert COMPLETE.digest() != complete


def test_no_digest_is_approved_until_the_owner_sets_the_two_open_inputs() -> None:
    # A12: the owner approves the ceilings before activation. With both inputs open there is no
    # complete profile to approve, and Core invents no value for them to make one.
    assert SCHEDULED_RUN_V1.open_owner_inputs() == ("runs_per_day", "catch_up_window_ms")
    assert APPROVED_PROFILE_DIGESTS == frozenset()


@pytest.mark.parametrize(
    "profile",
    [SCHEDULED_RUN_V1, COMPLETE, replace(COMPLETE, run=replace(B2_PILOT_V1, generation_attempts=1))],
    ids=["the-proposal", "a-complete-profile", "another-per-run-policy"],
)
def test_a_profile_whose_digest_is_not_approved_is_refused(profile: ScheduledRunProfile) -> None:
    with pytest.raises(ProfileNotApproved, match=profile.digest()):
        require_approved_profile(profile)


def test_only_a_profile_with_an_approved_digest_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    # The approval is the literal digest, as the owner's will be, not one computed from the profile.
    monkeypatch.setattr(scheduled_run_profile, "APPROVED_PROFILE_DIGESTS", frozenset({COMPLETE_DIGEST}))
    require_approved_profile(COMPLETE)
    require_approved_profile(ScheduledRunProfile(runs_per_day=4, catch_up_window_ms=3_600_000))
    for changed in (
        SCHEDULED_RUN_V1,
        replace(COMPLETE, runs_per_day=5),
        replace(COMPLETE, catch_up_window_ms=0),
        replace(COMPLETE, run=replace(B2_PILOT_V1, generation_attempts=1)),
    ):
        with pytest.raises(ProfileNotApproved):
            require_approved_profile(changed)
    monkeypatch.setattr(scheduled_run_profile, "DAY_US", DAY_US - 1)  # the window was approved too
    with pytest.raises(ProfileNotApproved):
        require_approved_profile(COMPLETE)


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
    """The unwired dispatcher may use the module; the disabled summary candidate may read
    only the decided v2 values from it, and nothing approves or activates either."""
    source = Path(__file__).resolve().parents[3] / "src" / "omnivia_core_runtime"
    users = sorted(
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if path.name != "scheduled_run_profile.py" and "scheduled_run_profile" in path.read_text()
    )
    candidate_only = ["service/summary_execution_budget.py", "service/workspace_summary_workflow.py"]
    assert users == sorted([*candidate_only, "service/trigger_dispatch.py"])
    for user in candidate_only:
        imported = [
            (node.module, tuple(alias.name for alias in node.names))
            for node in ast.walk(ast.parse((source / user).read_text()))
            if isinstance(node, ast.ImportFrom)
            and node.module is not None
            and "scheduled_run_profile" in node.module
        ]
        assert imported == [
            ("omnivia_core_runtime.service.scheduled_run_profile", ("SCHEDULED_RUN_V2",))
        ], user
    # Still nothing approved, so the dispatcher refuses to be built under either profile.
    assert APPROVED_PROFILE_DIGESTS == frozenset()
    for profile in (SCHEDULED_RUN_V1, SCHEDULED_RUN_V2):
        with pytest.raises(ProfileNotApproved):
            require_approved_profile(profile)


#: The v2 candidate's digest, as a literal: one occurrence per rolling 24 hours, zero
#: automatic catch-up, B2's per-Run policy (owner 4 Nov §5 and 11 Nov Q3). Not an approval.
CANDIDATE_DIGEST = "148e59de1c7c6e72e55ef38887b606053da076625ed455f3191f71419911dfa1"


def test_the_v1_proposal_digest_is_unchanged_by_the_versioned_profile_id() -> None:
    assert SCHEDULED_RUN_V1.profile_id == SCHEDULED_RUN_PROFILE_ID == "scheduled-run-v1"
    assert SCHEDULED_RUN_V1.digest() == PROPOSAL_DIGEST
    assert SCHEDULED_RUN_V1.open_owner_inputs() == ("runs_per_day", "catch_up_window_ms")


def test_the_v2_candidate_carries_the_owner_values_and_is_not_approved() -> None:
    assert SCHEDULED_RUN_V2.profile_id == "scheduled-run-v2"
    assert (SCHEDULED_RUN_V2.runs_per_day, SCHEDULED_RUN_V2.catch_up_window_ms) == (1, 0)
    assert SCHEDULED_RUN_V2.run is B2_PILOT_V1
    assert (
        B2_PILOT_V1.execution_window_ms,
        B2_PILOT_V1.generation_attempts,
        B2_PILOT_V1.generated_content_bytes,
        B2_PILOT_V1.provider_tokens,
        B2_PILOT_V1.execution_slots,
    ) == (300_000, 8, 262_144, 65_536, 1)
    assert SCHEDULED_RUN_V2.open_owner_inputs() == ()
    assert SCHEDULED_RUN_V2.digest() == CANDIDATE_DIGEST
    assert CANDIDATE_DIGEST not in APPROVED_PROFILE_DIGESTS
    # Zero catch-up: however long a schedule declares, nothing late is posted.
    assert catch_up_us(SCHEDULED_RUN_V2, 3_600_000_000) == 0
