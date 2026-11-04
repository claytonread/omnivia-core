"""Token allowance arithmetic for the pilot, with "unknown" as a first-class answer (D4).

The resolution is specific about what may be claimed: final usage reporting is an
after-response guard, a hard cap needs pre-dispatch reservation, and **missing usage is not
zero** -- it is an unresolved reservation that blocks new dispatch until conservative
remaining capacity can be proved. So this module does not return a number when it cannot
prove one; it returns `None`, and callers must treat that as "refuse", not "plenty left".
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from omnivia_core_runtime.service.b2_pilot_policy import PilotPolicy


@dataclass(frozen=True, slots=True)
class BudgetState:
    """What is known about one Run's token allowance.

    `unresolved_invocations` counts invocations whose usage was never reported. One of them
    is enough to make the remaining allowance unprovable, because the allowance is an
    aggregate and an unknown term cannot be subtracted.
    """

    consumed_tokens: int = 0
    reserved_tokens: int = 0
    unresolved_invocations: int = 0

    def __post_init__(self) -> None:
        for name in ("consumed_tokens", "reserved_tokens", "unresolved_invocations"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ValueError(f"budget {name} must be a non-negative integer, found {value!r}")


def remaining_tokens(policy: PilotPolicy, state: BudgetState) -> int | None:
    """The tokens still dispatchable, or `None` when that cannot be proved.

    `None` is the honest answer whenever an invocation's usage is unresolved: subtracting
    an unknown is not arithmetic, and treating it as zero would report allowance that may
    already have been spent.
    """
    if state.unresolved_invocations > 0:
        return None
    return max(policy.provider_tokens - state.consumed_tokens - state.reserved_tokens, 0)


@dataclass(frozen=True, slots=True)
class DispatchDecision:
    """Whether a new invocation may be dispatched, and why not when it may not."""

    allowed: bool
    remaining_tokens: int | None
    reason: str | None = None


#: Refusal reasons, frozen so a log line and a wire error cannot disagree.
REASON_UNRESOLVED_USAGE: Final = "usage_unresolved"
REASON_ALLOWANCE_EXHAUSTED: Final = "allowance_exhausted"
REASON_RESERVATION_EXCEEDS_ALLOWANCE: Final = "reservation_exceeds_allowance"


def may_dispatch(policy: PilotPolicy, state: BudgetState, *, requested_tokens: int) -> DispatchDecision:
    """Decide whether one invocation of `requested_tokens` may go out now.

    A reservation that would take the total past the allowance is refused rather than
    clamped: silently shrinking an invocation's budget would dispatch a request nobody
    authorised.
    """
    if not isinstance(requested_tokens, int) or isinstance(requested_tokens, bool) or requested_tokens <= 0:
        raise ValueError(f"requested_tokens must be a positive integer, found {requested_tokens!r}")
    remaining = remaining_tokens(policy, state)
    if remaining is None:
        return DispatchDecision(False, None, REASON_UNRESOLVED_USAGE)
    if remaining == 0:
        return DispatchDecision(False, 0, REASON_ALLOWANCE_EXHAUSTED)
    if requested_tokens > remaining:
        return DispatchDecision(False, remaining, REASON_RESERVATION_EXCEEDS_ALLOWANCE)
    return DispatchDecision(True, remaining - requested_tokens, None)
