"""Provider usage, recorded as the provider reported it -- and never guessed (D4).

The resolution is exact about this: usage must not be inferred from elapsed time, response
length or a provider's silence, and missing usage is not zero. Before this module existed
Core recorded none at all -- the F2a wire carries `usage.reported`, `_durable_event` builds
the finish payload field by field and never copied it, and `omnivia_provider_invocations` is
written before the finish and append-only. So the pilot's allowance had nothing to subtract.

Two rules decide every row here:

* **`reported` means the provider's own counts for both legs.** The allowance is an
  aggregate of input plus output; a category the provider omitted is not a zero, and one
  reported leg is not a total. A partial report is recorded as `unavailable`, which is the
  truth about the aggregate even where it is pessimistic about the part.
* **`estimated` is not recorded.** The contract lets a caller supply an OmniVia-computed
  approximation beside the provider's own numbers; the pilot's allowance is a measurement,
  and folding an estimate into it would be the "measurement" this record exists to avoid.

`read_budget_state` assembles the arithmetic's input from the rows, so a caller cannot
accidentally sum a nullable column or forget that an unresolved invocation makes the
remaining allowance unprovable. Migration 0094 adds pre-dispatch reservations: a reported
observation replaces its reservation with actual usage, while missing or unavailable usage
retains the full reserved exposure.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from omnivia_core_runtime.service.b2_pilot_budget import BudgetState

__all__ = ["ReportedUsage", "provider_usage_from_event", "read_budget_state"]

#: The two states 0085 admits. There is no third: a value is a report or it is unknown.
REPORTED: Final = "reported"
UNAVAILABLE: Final = "unavailable"

_MAX_TOKENS: Final = 100_000_000


@dataclass(frozen=True, slots=True)
class ReportedUsage:
    """One invocation's usage, in the table's own shape."""

    state: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None

    def __post_init__(self) -> None:
        if self.state not in (REPORTED, UNAVAILABLE):
            raise ValueError(f"{self.state!r} is not a usage state")
        legs = (self.input_tokens, self.output_tokens)
        if self.state == UNAVAILABLE and legs != (None, None):
            raise ValueError("an unavailable observation carries no counts")
        if self.state == REPORTED and None in legs:
            raise ValueError("a reported observation carries both legs")


def _count(value: Any) -> int | None:
    """A provider-reported token count, or `None` for anything that is not one."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > _MAX_TOKENS:
        return None
    return value


def provider_usage_from_event(provider_event: Mapping[str, Any]) -> ReportedUsage:
    """What one terminal provider event reported about its own invocation."""
    usage = provider_event.get("usage")
    if not isinstance(usage, Mapping):
        return ReportedUsage(UNAVAILABLE)
    reported = usage.get("reported")
    if not isinstance(reported, Mapping):
        # `estimated` alone is not a measurement, and the table has no state for one.
        return ReportedUsage(UNAVAILABLE)
    input_tokens = _count(reported.get("inputTokens"))
    output_tokens = _count(reported.get("outputTokens"))
    if input_tokens is None or output_tokens is None:
        return ReportedUsage(UNAVAILABLE)
    return ReportedUsage(
        REPORTED,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        # Kept beside the totals, never summed into them: a provider that reports cached
        # input reports it as part of the input total it also states.
        cached_input_tokens=_count(reported.get("cachedInputTokens")),
        reasoning_tokens=_count(reported.get("reasoningTokens")),
    )


def read_budget_state(
    connection: sqlite3.Connection, *, workspace_id: str, workflow_run_id: str
) -> BudgetState:
    """What one Run's invocations say about its token allowance.

    `consumed_tokens` is the sum of every REPORTED invocation's two legs.
    `reserved_tokens` is the full reservation for every invocation without a reported
    observation; an `unavailable` observation deliberately does not release it.
    `unresolved_invocations` counts invocations that have neither a reported observation nor
    a reservation. Those are legacy or otherwise unqualified exposures, so one makes the
    remaining allowance unprovable rather than restoring capacity.
    """
    row = connection.execute(
        "SELECT COALESCE(SUM(CASE WHEN u.usage_state = 'reported' "
        "THEN u.input_tokens + u.output_tokens ELSE 0 END), 0), "
        "COALESCE(SUM(CASE WHEN u.usage_state = 'reported' THEN 0 "
        "ELSE COALESCE(rsv.total_tokens, 0) END), 0), "
        "COALESCE(SUM(CASE WHEN u.usage_state = 'reported' OR rsv.reservation_id IS NOT NULL "
        "THEN 0 ELSE 1 END), 0) "
        "FROM omnivia_provider_invocations i "
        "JOIN omnivia_runtime_runs r ON r.workspace_id = i.workspace_id AND r.job_id = i.job_id "
        "LEFT JOIN omnivia_provider_usage_observations u "
        "ON u.workspace_id = i.workspace_id AND u.provider_invocation_id = i.invocation_id "
        "LEFT JOIN omnivia_provider_token_reservations rsv "
        "ON rsv.workspace_id = i.workspace_id "
        "AND rsv.provider_invocation_id = i.invocation_id "
        "WHERE i.workspace_id = ? AND r.run_id = ?",
        (workspace_id, workflow_run_id),
    ).fetchone()
    return BudgetState(
        consumed_tokens=int(row[0]),
        reserved_tokens=int(row[1]),
        unresolved_invocations=int(row[2]),
    )
