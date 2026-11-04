"""D4: the token allowance refuses rather than guesses."""

import pytest
from omnivia_core_runtime.service.b2_pilot_budget import (
    REASON_ALLOWANCE_EXHAUSTED,
    REASON_RESERVATION_EXCEEDS_ALLOWANCE,
    REASON_UNRESOLVED_USAGE,
    BudgetState,
    may_dispatch,
    remaining_tokens,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1


def test_the_allowance_is_what_is_left_after_consumed_and_reserved() -> None:
    state = BudgetState(consumed_tokens=10_000, reserved_tokens=5_000)
    assert remaining_tokens(B2_PILOT_V1, state) == 65_536 - 15_000


def test_missing_usage_makes_the_allowance_unprovable_not_full() -> None:
    state = BudgetState(consumed_tokens=10_000, unresolved_invocations=1)
    assert remaining_tokens(B2_PILOT_V1, state) is None
    decision = may_dispatch(B2_PILOT_V1, state, requested_tokens=100)
    assert (decision.allowed, decision.reason) == (False, REASON_UNRESOLVED_USAGE)


def test_an_exhausted_allowance_refuses() -> None:
    state = BudgetState(consumed_tokens=B2_PILOT_V1.provider_tokens)
    decision = may_dispatch(B2_PILOT_V1, state, requested_tokens=1)
    assert (decision.allowed, decision.reason) == (False, REASON_ALLOWANCE_EXHAUSTED)


def test_a_reservation_past_the_allowance_is_refused_not_clamped() -> None:
    state = BudgetState(consumed_tokens=B2_PILOT_V1.provider_tokens - 10)
    decision = may_dispatch(B2_PILOT_V1, state, requested_tokens=11)
    assert (decision.allowed, decision.remaining_tokens, decision.reason) == (
        False,
        10,
        REASON_RESERVATION_EXCEEDS_ALLOWANCE,
    )


def test_an_authorised_reservation_leaves_the_remainder() -> None:
    decision = may_dispatch(B2_PILOT_V1, BudgetState(), requested_tokens=1_000)
    assert (decision.allowed, decision.reason) == (True, None)
    assert decision.remaining_tokens == B2_PILOT_V1.provider_tokens - 1_000


@pytest.mark.parametrize("field", ["consumed_tokens", "reserved_tokens", "unresolved_invocations"])
def test_budget_fields_are_non_negative_integers(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        BudgetState(**{field: -1})
