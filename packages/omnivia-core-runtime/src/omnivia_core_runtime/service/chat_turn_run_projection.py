"""The bounded view of one Run's attempts (D2's WorkProjection, first shape).

A projection has to be finite and say so. This reads at most `MAX_ITEMS` linked attempts for
a Run and reports `truncated` explicitly, so a reader can tell "this execution has four
attempts" from "this execution has at least sixty-four" -- a distinction the resolution
requires and that a bare list cannot make.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final, Literal

from omnivia_core_runtime.service.chat_turn_run_admission import links_for_run

#: The cap the resolution keeps for lifecycle records, reused here for one Run's attempts.
MAX_ITEMS: Final = 64


@dataclass(frozen=True, slots=True)
class RunAttempts:
    """One Run's attempts, bounded, with an honest statement about the bound."""

    run_id: str
    items: tuple[tuple[str, str | None], ...]
    truncated: bool
    #: ``covered`` -- the Run has linked attempts and all are here.
    #: ``empty`` -- the Run has none, and the link table is known to cover it.
    #: ``unavailable`` -- the Run's history predates the link, so nothing may be claimed.
    state: Literal["covered", "empty", "unavailable"] = "covered"

    def __post_init__(self) -> None:
        # `Literal` is not enforced at runtime, and this value crosses a boundary: a state
        # the reader cannot interpret must fail here rather than reach a consumer.
        if not isinstance(self.run_id, str) or not self.run_id:
            raise ValueError("a projection must name the Run it projects")
        if self.state not in ("covered", "empty", "unavailable"):
            raise ValueError(f"{self.state!r} is not a projection state")
        if self.state == "covered" and not self.items:
            raise ValueError("a covered projection with no items claims coverage it does not have")
        if len(self.items) > MAX_ITEMS:
            raise ValueError(f"a projection of at most {MAX_ITEMS} items was handed {len(self.items)}")


def project_run_attempts(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    history_available: bool,
) -> RunAttempts:
    """The attempts linked to `run_id`, capped, with `truncated` telling the truth.

    One extra row is read to distinguish "exactly the cap" from "more than the cap"; the
    extra row is never returned.
    """
    if not history_available:
        # No claim either way, and therefore no read: a Run admitted before the link existed
        # has no rows, and an empty list would say "no attempts" about history that was never
        # recorded. Querying would only invite somebody to treat the absence as a fact.
        return RunAttempts(run_id=run_id, items=(), truncated=False, state="unavailable")
    links = links_for_run(connection, workspace_id=workspace_id, run_id=run_id)
    if not links:
        state = "empty"
    else:
        state = "covered"
    return RunAttempts(
        run_id=run_id,
        items=links[:MAX_ITEMS],
        truncated=len(links) > MAX_ITEMS,
        state=state,
    )
