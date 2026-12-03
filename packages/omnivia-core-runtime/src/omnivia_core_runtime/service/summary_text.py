"""Deterministic Core summariser for the C11 Workspace Activity Summary.

Owner format (22 November 2026): UTF-8 Markdown, LF, trailing newline, ISO 8601 UTC.
Reads only completed Workflow Runs in the admitted occurrence's frozen reporting window
(inclusive start, exclusive end; :mod:`summary_reporting_window` owns the one query),
most recent completion first with stable Run ID as the tie-breaker. A history-start
window prints "beginning of workspace history" rather than a fabricated instant. No
prompt, conversation, provider output or inferred business outcome is read or emitted.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Final

from omnivia_core_runtime.service.summary_reporting_window import (
    HISTORY_START_DISPLAY,
    ReportingWindow,
    ReportingWindowRefused,
    SummaryRow,
    read_window_rows,
)

SUMMARY_HEADER: Final = "# Workspace Activity Summary"
MISSING_DISPLAY_NAME: Final = "Workflow Run"

__all__ = [
    "MISSING_DISPLAY_NAME",
    "SUMMARY_HEADER",
    "ReportingWindow",
    "SummaryIncomplete",
    "SummaryRow",
    "collect_rows",
    "format_summary",
    "summarise",
    "summarise_rows",
]


class SummaryIncomplete(Exception):
    """The authorised query failed/incomplete; it cannot establish an empty summary."""


def _instant(instant_us: int) -> str:
    moment = datetime.fromtimestamp(instant_us / 1_000_000, tz=UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond:06d}Z"


def _single_line(text: str) -> str:
    normalized = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    normalized = " ".join(normalized.split())
    return normalized or MISSING_DISPLAY_NAME


def collect_rows(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    viewer_id: str | None,
    window: ReportingWindow,
) -> tuple[SummaryRow, ...]:
    """Read the authorised completed Runs in the window, or raise if incomplete."""
    try:
        return read_window_rows(
            connection, workspace_id=workspace_id, viewer_id=viewer_id, window=window
        )
    except ReportingWindowRefused as error:
        raise SummaryIncomplete(error.reason) from error


def format_summary(window: ReportingWindow, rows: tuple[SummaryRow, ...]) -> str | None:
    """The owner-format summary; `None` for a successful query with zero eligible Runs."""
    if not rows:
        return None
    start = (
        HISTORY_START_DISPLAY if window.start_us is None else _instant(window.start_us)
    )
    lines = [
        SUMMARY_HEADER,
        "",
        f"Reporting window (UTC): {start} to {_instant(window.end_us)}",
        f"Completed workflow runs: {len(rows)}",
        "",
    ]
    lines.extend(
        f"- {_instant(row.completed_at_us)} | {_single_line(row.display_name)}"
        for row in rows
    )
    return "\n".join(lines) + "\n"


def summarise_rows(
    window: ReportingWindow, rows: tuple[SummaryRow, ...], *, initiating_user_id: str
) -> str | None:
    """The deterministic Core summariser in the producer driver's `Summariser` shape."""
    return format_summary(window, rows)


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
