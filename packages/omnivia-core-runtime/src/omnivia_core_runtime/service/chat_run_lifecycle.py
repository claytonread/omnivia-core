"""The Run's own lifecycle, advanced by the facts that actually move it (D2).

Admission opens a Run's event stream at sequence zero with `run_admitted`; nothing advanced
it afterwards, so every chat Run's summary read `admitted` for ever -- including one whose
generation had succeeded minutes earlier. That is the same defect class the A4 extractor
found in `ended_at_us`, one layer up: a column no writer moves.

Two facts move it, and each is recorded where it becomes true, in the transaction that
records it:

* **started** -- the first attempt that actually runs. The execution clock starts at first
  dispatch, not at admission, so the transition is written by the claim that opens attempt
  one. A retry or continuation does not re-open it.
* **terminal** -- the settlement of the attempt that ends the Generation. `continued` is not
  a terminal Run state: the same work continues in a successor, so the Run stays `running`.

Both are idempotent and conservative: a Run with no summary (one nothing admitted) is left
alone rather than given a lifecycle it never had, and a Run already past a transition is
never moved backwards.

The Run's DURABLE JOB ends with it. Admission writes that row because 0018 refuses a run
without one, and startup recovery (RT-109) reads the pair as facts written in one
transaction: a terminal run beside a `queued` job is `contradictory_history`. So the
terminal fact moves both, here. The job stays `queued` while the Run runs -- the chat
executor, not the canonical scheduler, owns this execution, so it never claims the row.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from typing import Final

from omnivia_core_runtime.storage.agent_runtime import transaction_local_writer
from omnivia_core_runtime.storage.projections.runtime_run_summary import (
    read_runtime_run_summary,
)

__all__ = ["record_run_started", "record_run_terminal"]

#: Attempt terminal states that also END the Run. `continued` is deliberately absent: the
#: Run goes on, in the successor attempt the same boundary staged.
_RUN_TERMINAL_STATES: Final = {
    "succeeded": ("run_succeeded", "succeeded"),
    "failed": ("run_failed", "failed"),
    "cancelled": ("run_cancelled", "cancelled"),
}

#: States a Run can be in once something terminal befell it; never moved again.
_TERMINAL_RUN_STATES: Final = frozenset(
    {"succeeded", "partially_completed", "failed", "cancelled"}
)


def _event_id(run_id: str, attempt_id: str, kind: str) -> str:
    """A bounded, deterministic event identity: a long run id plus an attempt id overflows."""
    digest = hashlib.sha256(f"{run_id}:{attempt_id}:{kind}".encode()).hexdigest()
    return f"runtime-event-{digest[:40]}"


def _advance(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    attempt_id: str,
    event_kind: str,
    run_status: str,
    now_us: int,
    only_from: frozenset[str],
) -> bool:
    summary = read_runtime_run_summary(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    if summary is None or summary.status not in only_from:
        return False
    # A run event cannot predate its run and cannot regress its stream (0018 refuses both),
    # and the caller's clock is not always monotonic with the rows it is settling: a
    # settlement stamped behind the attempt's own start is a fact this repository already
    # handles that way ("the end is recorded at the row's own floor"). The same floor here.
    created_at_us = connection.execute(
        "SELECT created_at_us FROM omnivia_runtime_runs "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    last_event_us = connection.execute(
        "SELECT COALESCE(MAX(occurred_at_us), 0) FROM omnivia_runtime_events "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    occurred_at_us = max(
        now_us,
        0 if created_at_us is None else int(created_at_us[0]),
        0 if last_event_us is None else int(last_event_us[0]),
    )
    transaction_local_writer(connection, workspace_id=workspace_id).append_run_event(
        run_id=run_id,
        runtime_event_id=_event_id(run_id, attempt_id, event_kind),
        occurred_at_us=occurred_at_us,
        event_kind=event_kind,
        run_status=run_status,
    )
    return True


def record_run_started(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str, attempt_id: str,
    now_us: int,
) -> bool:
    """`admitted` -> `running`, once, at the first attempt that actually runs."""
    return _advance(
        connection,
        workspace_id=workspace_id,
        run_id=run_id,
        attempt_id=attempt_id,
        event_kind="run_started",
        run_status="running",
        now_us=now_us,
        only_from=frozenset({"admitted"}),
    )


def record_run_terminal(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str, attempt_id: str,
    terminal_state: str, now_us: int,
) -> bool:
    """The Run's end, from the attempt settlement that ended the Generation.

    `continued` records nothing: the work continues in the successor the same boundary
    staged, and a Run that ended there would be a lie the projection would publish.
    """
    mapped = _RUN_TERMINAL_STATES.get(terminal_state)
    if mapped is None:
        return False
    event_kind, run_status = mapped
    advanced = _advance(
        connection,
        workspace_id=workspace_id,
        run_id=run_id,
        attempt_id=attempt_id,
        event_kind=event_kind,
        run_status=run_status,
        now_us=now_us,
        # A Run already terminal -- or already waiting on a human -- keeps its status: the
        # first terminal fact wins, and settlement of a second attempt cannot rewrite it.
        only_from=frozenset({"admitted", "running", "waiting"}),
    )
    if advanced:
        connection.execute(
            "UPDATE omnivia_durable_jobs SET state = ?, updated_at = ? "
            "WHERE job_id = (SELECT job_id FROM omnivia_runtime_runs "
            "WHERE workspace_id = ? AND run_id = ?) AND state IN ('queued', 'claimed')",
            (
                run_status,
                datetime.fromtimestamp(now_us / 1_000_000, tz=UTC).isoformat(
                    timespec="microseconds"
                ),
                workspace_id,
                run_id,
            ),
        )
    return advanced
