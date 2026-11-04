"""The bounded view of one Run's attempts (D2's WorkProjection, first shape).

A projection has to be finite and say so. This reads at most `MAX_ITEMS` linked attempts for
a Run and reports `truncated` explicitly, so a reader can tell "this execution has four
attempts" from "this execution has at least sixty-four" -- a distinction the resolution
requires and that a bare list cannot make.

**Three states, because "nothing to show" is three different facts.** `empty` is a Run that
is admitted and has started nothing; `unavailable` is a Run whose Generation Job recorded
attempts the link does not cover, so nothing may be claimed about what ran; `covered` is a
Run whose attempts are all here. The distinction is computed from two durable counts rather
than assumed from an empty list: the job's own attempt rows, and the Run's links. A reader
that treated the second as the first would report an unrecorded execution as a finished
one -- the defect this state exists to prevent.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final, Literal

from omnivia_core_runtime.service.chat_turn_run_admission import (
    links_for_run,
    run_for_generation_job,
)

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
    extra row is never returned, and the read itself is bounded -- a projection that
    fetched every row to then slice 64 of them would be bounded only in its answer.
    """
    if not history_available:
        # No claim either way, and therefore no read: a Run admitted before the link existed
        # has no rows, and an empty list would say "no attempts" about history that was never
        # recorded. Querying would only invite somebody to treat the absence as a fact.
        return RunAttempts(run_id=run_id, items=(), truncated=False, state="unavailable")
    links = links_for_run(
        connection, workspace_id=workspace_id, run_id=run_id, limit=MAX_ITEMS + 1
    )
    state: Literal["covered", "empty"] = "covered" if links else "empty"
    return RunAttempts(
        run_id=run_id,
        items=links[:MAX_ITEMS],
        truncated=len(links) > MAX_ITEMS,
        state=state,
    )


def _count(connection: sqlite3.Connection, sql: str, parameters: tuple[object, ...]) -> int:
    return int(connection.execute(sql, parameters).fetchone()[0])


def project_job_run(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    generation_job_id: str,
) -> tuple[str, RunAttempts] | None:
    """The Run admitted for one Generation Job and its projection, or `None` if it has none.

    Coverage is measured, not assumed: the job's own attempt rows are the denominator and
    the Run's links are the numerator. Equal counts mean every attempt this job recorded is
    linked, which is what `covered`/`empty` may then be read as. A Run that is short of its
    job's attempts is `unavailable` -- its history is not covered, and its item list is empty
    rather than a partial one.
    """
    run_id = run_for_generation_job(
        connection, workspace_id=workspace_id, generation_job_id=generation_job_id
    )
    if run_id is None:
        return None
    recorded = _count(
        connection,
        "SELECT COUNT(*) FROM omnivia_chat_generation_attempts "
        "WHERE workspace_id = ? AND generation_job_id = ?",
        (workspace_id, generation_job_id),
    )
    linked = _count(
        connection,
        "SELECT COUNT(*) FROM omnivia_chat_turn_run_links "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    )
    # More links than attempts is not more coverage: it is state that disagrees with
    # itself, and neither the item list nor its absence may be published as fact.
    available = linked == recorded
    return generation_job_id, project_run_attempts(
        connection,
        workspace_id=workspace_id,
        run_id=run_id,
        history_available=available,
    )
