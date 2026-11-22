"""Deterministic Core summariser for the C11 Workspace Activity Summary.

Owner format (22 November 2026): UTF-8 Markdown, LF, trailing newline, ISO 8601 UTC.
Reads only completed Workflow Runs in the admitted occurrence's reporting window
(inclusive start, exclusive end), most recent completion first with stable Run ID as the
tie-breaker. No prompt, conversation, provider output or inferred business outcome is
read or emitted.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from omnivia_core_runtime.service.chat_workspace_activity_summary import (
    read_visible_completed_runs,
)
from omnivia_core_runtime.storage.agent_runtime import read_run

SUMMARY_HEADER: Final = "# Workspace Activity Summary"
MISSING_DISPLAY_NAME: Final = "Workflow Run"
_COMPLETED_STATUSES: Final = frozenset({"succeeded", "partially_completed"})


class SummaryIncomplete(Exception):
    """The authorised query failed/incomplete; it cannot establish an empty summary."""


@dataclass(frozen=True, slots=True)
class ReportingWindow:
    start_us: int
    end_us: int

    def __post_init__(self) -> None:
        if type(self.start_us) is not int or type(self.end_us) is not int:
            raise SummaryIncomplete("reporting window must be integer instants")
        if self.start_us >= self.end_us:
            raise SummaryIncomplete("reporting window is empty or inverted")


@dataclass(frozen=True, slots=True)
class SummaryRow:
    run_id: str
    completed_at_us: int
    display_name: str


def _instant(instant_us: int) -> str:
    moment = datetime.fromtimestamp(instant_us / 1_000_000, tz=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond:06d}Z"


def _single_line(text: str) -> str:
    normalized = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    normalized = " ".join(normalized.split())
    return normalized or MISSING_DISPLAY_NAME


def _display_name(definition_id: str) -> str:
    return _single_line(definition_id) if definition_id.strip() else MISSING_DISPLAY_NAME


def collect_rows(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    viewer_id: str | None,
    window: ReportingWindow,
) -> tuple[SummaryRow, ...]:
    """Read the authorised completed Runs in the window, or raise if incomplete."""
    try:
        completed = read_visible_completed_runs(
            connection, workspace_id=workspace_id, viewer_id=viewer_id
        )
        rows: list[SummaryRow] = []
        for run_id in completed:
            run = read_run(connection, workspace_id=workspace_id, run_id=run_id)
            if run is None or run.status not in _COMPLETED_STATUSES:
                continue
            if run.finished_at is None:
                continue
            finished_us = int(
                datetime.fromisoformat(
                    run.finished_at
                ).timestamp()
                * 1_000_000
            )
            if not window.start_us <= finished_us < window.end_us:
                continue
            rows.append(
                SummaryRow(
                    run_id=run_id,
                    completed_at_us=finished_us,
                    display_name=_display_name(run.definition.definition_id),
                )
            )
    except SummaryIncomplete:
        raise
    except Exception as error:
        raise SummaryIncomplete(str(error)) from error
    rows.sort(key=lambda row: (-row.completed_at_us, row.run_id))
    return tuple(rows)


def format_summary(window: ReportingWindow, rows: tuple[SummaryRow, ...]) -> str | None:
    """The owner-format summary; `None` for a successful query with zero eligible Runs."""
    if not rows:
        return None
    lines = [
        SUMMARY_HEADER,
        "",
        f"Reporting window (UTC): {_instant(window.start_us)} to {_instant(window.end_us)}",
        f"Completed workflow runs: {len(rows)}",
        "",
    ]
    lines.extend(
        f"- {_instant(row.completed_at_us)} | {_single_line(row.display_name)}"
        for row in rows
    )
    return "\n".join(lines) + "\n"


def summarise(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    viewer_id: str | None,
    window: ReportingWindow,
) -> str | None:
    return format_summary(
        window,
        collect_rows(
            connection, workspace_id=workspace_id, viewer_id=viewer_id, window=window
        ),
    )
