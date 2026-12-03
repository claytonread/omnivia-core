"""Frozen reporting windows for the scheduled Workspace Activity Summary (R151 Q3; 0099).

Owner rule (27 November 2026): each Monday 09:00 Australia/Sydney occurrence reports
``[cutoff of the last SUCCESSFULLY produced summary, this occurrence's scheduled cutoff)``.
The first summary starts at the beginning of workspace history. A cutoff is always a
scheduled instant, never a run's completion wall time.

**Successfully produced.** An earlier occurrence of the same workspace and agent that
admitted a run, whose run's latest status is ``succeeded``, and whose reference (its id is
the occurrence id) holds a ``ready`` revision produced by that same run. An empty,
skipped, failed, cancelled or missed occurrence, ready bytes followed by a failed or
cancelled run, and a succeeded run without a ready artifact never qualify. A later
revision on that reference never un-produces a summary, so it cannot rewind the cutoff.

**Freezing.** :func:`freeze_reporting_window` runs once per occurrence, while it is still
``pending``, before its source query and admission, and returns the stored window
unchanged on every replay. It finds the last qualifying occurrence and proves, outside any
transaction, that its run is ``succeeded`` through the verifying run reader, that it has a
frozen window of its own, and that the exact ready revision's 0019 row, blob catalogue and
rehashed bytes agree (the custody writer's own proof; no viewer read). Then one fenced
insert writes the window, and 0099's insert guard re-proves the owner rule on the
committed rows. A predecessor that qualifies but cannot be proved -- no blob root, broken
custody, an ambiguous mapping, no window of its own -- refuses the freeze; it never falls
back to an older predecessor or to history start.

**History start** is stored as a NULL lower bound and read here as ``start_us=None``: the
beginning of workspace history, imported or pre-bootstrap history included. It is never a
bootstrap instant, epoch 0 or a minimum row time. A window bounds the query by instants;
source rows are not snapshotted, so nothing here claims a stable source set across retries.

**Source rows.** :func:`read_window_rows` is the one windowed query: completed
(``succeeded``/``partially_completed``) Workflow Runs of this workspace, visible to the
viewer, whose terminal event's exact microsecond instant lies in ``[start, end)``; most
recent first, Run ID breaking ties. An unauthorised viewer or an unreadable run refuses;
neither is ever an empty result.

Disabled like the rest of the summary family: nothing outside it imports this module.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from omnivia_core.contracts.v1 import (
    RUN_STATUS_PARTIALLY_COMPLETED,
    RUN_STATUS_SUCCEEDED,
)
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import chat_artifact_reference as artifact
from omnivia_core_runtime.service.chat_summary_artifact import (
    SummaryArtifactRefused,
    _ready_receipt,
)
from omnivia_core_runtime.storage.agent_runtime import read_run, runtime_writer
from omnivia_core_runtime.storage.connection import StorageError

#: The fixed agent; 0098/0099 pin the same literal.
AGENT_ID: Final = "workspace-activity-summary"
HISTORY_START: Final = "history_start"
PREDECESSOR_CUTOFF: Final = "predecessor_cutoff"
#: What the formatter prints for an unbounded start, instead of inventing an instant.
HISTORY_START_DISPLAY: Final = "beginning of workspace history"

REFUSALS: Final = (
    "unauthorised",
    "source_unavailable",
    "occurrence_not_pending",
    "unscheduled_run",
    "reference_mismatch",
    "window_missing",
    "predecessor_unproved",
    "window_conflict",
)

_WINDOWS: Final = "chat_summary_reporting_windows"
_WINDOW_COLUMNS: Final = (
    "workspace_id, occurrence_id, start_kind, start_us, end_us, "
    "predecessor_occurrence_id, predecessor_run_id, predecessor_revision, "
    "predecessor_artifact_id, frozen_at_us"
)
_COMPLETED: Final = frozenset({RUN_STATUS_SUCCEEDED, RUN_STATUS_PARTIALLY_COMPLETED})
#: Every ready revision a qualifying earlier occurrence's own run produced, latest
#: occurrence first. The same predicate 0099's insert guard re-proves.
_PRODUCED_SQL: Final = (
    "SELECT o.occurrence_id, o.run_id, o.scheduled_for_us, a.revision, a.artifact_id "
    "FROM chat_scheduled_occurrences o "
    "JOIN chat_artifact_references a ON a.workspace_id = o.workspace_id "
    "AND a.reference_id = o.occurrence_id AND a.run_id = o.run_id "
    "AND a.lifecycle = 'ready' "
    "WHERE o.workspace_id = ? AND o.agent_id = ? AND o.state = 'admitted' "
    "AND o.scheduled_for_us < ? "
    "AND (SELECT e.run_status FROM omnivia_runtime_events e "
    "WHERE e.workspace_id = o.workspace_id AND e.run_id = o.run_id "
    "ORDER BY e.sequence DESC LIMIT 1) = 'succeeded' "
    "ORDER BY o.scheduled_for_us DESC, a.revision DESC"
)


class ReportingWindowRefused(Exception):
    """One bounded refusal; no window, bound or empty result is claimed."""

    def __init__(self, reason: str) -> None:
        if reason not in REFUSALS:
            raise ValueError("a reporting-window refusal is one of the closed words")
        super().__init__(reason)
        self.reason: str = reason


@dataclass(frozen=True, slots=True)
class ReportingWindow:
    """``[start_us, end_us)`` in UTC microseconds; ``start_us=None`` is history start."""

    start_us: int | None
    end_us: int

    def __post_init__(self) -> None:
        if type(self.end_us) is not int or self.end_us <= 0:
            raise ValueError("a reporting window ends at a positive integer instant")
        if self.start_us is not None and (
            type(self.start_us) is not int
            or self.start_us <= 0
            or self.start_us >= self.end_us
        ):
            raise ValueError("a reporting window starts before it ends")

    def contains(self, instant_us: int) -> bool:
        return (
            self.start_us is None or self.start_us <= instant_us
        ) and instant_us < self.end_us


@dataclass(frozen=True, slots=True)
class FrozenReportingWindow:
    """One stored 0099 row."""

    workspace_id: str
    occurrence_id: str
    start_kind: str
    window: ReportingWindow
    predecessor_occurrence_id: str | None
    predecessor_run_id: str | None
    predecessor_revision: int | None
    predecessor_artifact_id: str | None
    frozen_at_us: int


@dataclass(frozen=True, slots=True)
class SummaryRow:
    run_id: str
    completed_at_us: int
    display_name: str


def read_frozen_window(
    connection: sqlite3.Connection, *, workspace_id: str, occurrence_id: str
) -> FrozenReportingWindow | None:
    row = connection.execute(
        f"SELECT {_WINDOW_COLUMNS} FROM {_WINDOWS} "
        "WHERE workspace_id = ? AND occurrence_id = ?",
        (workspace_id, occurrence_id),
    ).fetchone()
    if row is None:
        return None
    return FrozenReportingWindow(
        workspace_id=str(row[0]),
        occurrence_id=str(row[1]),
        start_kind=str(row[2]),
        window=ReportingWindow(
            start_us=None if row[3] is None else int(row[3]), end_us=int(row[4])
        ),
        predecessor_occurrence_id=None if row[5] is None else str(row[5]),
        predecessor_run_id=None if row[6] is None else str(row[6]),
        predecessor_revision=None if row[7] is None else int(row[7]),
        predecessor_artifact_id=None if row[8] is None else str(row[8]),
        frozen_at_us=int(row[9]),
    )


def _proved_predecessor(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    end_us: int,
    blobs_root: Path | None,
) -> tuple[str, str, int, int, str] | None:
    """The last successfully produced summary before `end_us`, proved; `None` if none.

    Refuses, never skips, a qualifying occurrence it cannot prove.
    """
    rows = connection.execute(_PRODUCED_SQL, (workspace_id, AGENT_ID, end_us)).fetchall()
    if not rows:
        return None
    latest = [row for row in rows if str(row[0]) == str(rows[0][0])]
    if len(latest) != 1 or blobs_root is None:
        raise ReportingWindowRefused("predecessor_unproved")
    occurrence_id, run_id = str(latest[0][0]), str(latest[0][1])
    scheduled_us, revision, artifact_id = int(latest[0][2]), int(latest[0][3]), str(latest[0][4])
    try:
        run = read_run(connection, workspace_id=workspace_id, run_id=run_id)
        reference = artifact._read_revision(
            connection,
            workspace_id=workspace_id,
            reference_id=occurrence_id,
            revision=revision,
        )
        own = read_frozen_window(
            connection, workspace_id=workspace_id, occurrence_id=occurrence_id
        )
        if (
            run is None
            or run.status != RUN_STATUS_SUCCEEDED
            or reference is None
            or own is None
            or own.window.end_us != scheduled_us
        ):
            raise ReportingWindowRefused("predecessor_unproved")
        receipt = _ready_receipt(connection, reference, blobs_root=blobs_root)
    except (SummaryArtifactRefused, StorageError) as error:
        raise ReportingWindowRefused("predecessor_unproved") from error
    if receipt.artifact_id != artifact_id:
        raise ReportingWindowRefused("predecessor_unproved")
    return occurrence_id, run_id, scheduled_us, revision, artifact_id


def freeze_reporting_window(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    occurrence_id: str,
    blobs_root: Path | None,
    frozen_at_us: int,
) -> FrozenReportingWindow:
    """This pending occurrence's window: the stored one, or the one frozen now."""
    existing = read_frozen_window(
        connection, workspace_id=workspace_id, occurrence_id=occurrence_id
    )
    if existing is not None:
        return existing
    occurrence = connection.execute(
        "SELECT agent_id, scheduled_for_us, state FROM chat_scheduled_occurrences "
        "WHERE workspace_id = ? AND occurrence_id = ?",
        (workspace_id, occurrence_id),
    ).fetchone()
    if occurrence is None or (str(occurrence[0]), str(occurrence[2])) != (
        AGENT_ID,
        "pending",
    ):
        raise ReportingWindowRefused("occurrence_not_pending")
    end_us = int(occurrence[1])
    predecessor = _proved_predecessor(
        connection, workspace_id=workspace_id, end_us=end_us, blobs_root=blobs_root
    )
    values = (
        (HISTORY_START, None, None, None, None, None)
        if predecessor is None
        else (
            PREDECESSOR_CUTOFF,
            predecessor[2],
            predecessor[0],
            predecessor[1],
            predecessor[3],
            predecessor[4],
        )
    )
    try:
        with runtime_writer(
            connection,
            identity,
            workspace_id=workspace_id,
            fencing_generation=fencing_generation,
        ):
            if (
                read_frozen_window(
                    connection, workspace_id=workspace_id, occurrence_id=occurrence_id
                )
                is None
            ):
                connection.execute(
                    f"INSERT INTO {_WINDOWS} ({_WINDOW_COLUMNS}, agent_id) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        workspace_id,
                        occurrence_id,
                        values[0],
                        values[1],
                        end_us,
                        *values[2:],
                        frozen_at_us,
                        AGENT_ID,
                    ),
                )
    except sqlite3.IntegrityError as error:
        raise ReportingWindowRefused("window_conflict") from error
    frozen = read_frozen_window(
        connection, workspace_id=workspace_id, occurrence_id=occurrence_id
    )
    if frozen is None:  # pragma: no cover - committed by this call or a concurrent one
        raise ReportingWindowRefused("window_missing")
    return frozen


def occurrence_for_run(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> str | None:
    """The summary occurrence that admitted this run, if any. Read-only; no window."""
    row = connection.execute(
        "SELECT occurrence_id FROM chat_scheduled_occurrences "
        "WHERE workspace_id = ? AND run_id = ? AND agent_id = ?",
        (workspace_id, run_id, AGENT_ID),
    ).fetchone()
    return None if row is None else str(row[0])


def scheduled_window_for_run(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> FrozenReportingWindow:
    """The frozen window of the admitted occurrence that owns this run, or refuse.

    A run no occurrence admitted is `unscheduled_run`; an occurrence with no frozen
    window is `window_missing`. Neither ever falls back to all visible history.
    """
    row = connection.execute(
        "SELECT occurrence_id, agent_id, state, scheduled_for_us "
        "FROM chat_scheduled_occurrences WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    if row is None or (str(row[1]), str(row[2])) != (AGENT_ID, "admitted"):
        raise ReportingWindowRefused("unscheduled_run")
    frozen = read_frozen_window(
        connection, workspace_id=workspace_id, occurrence_id=str(row[0])
    )
    if frozen is None:
        raise ReportingWindowRefused("window_missing")
    if frozen.window.end_us != int(row[3]):  # pragma: no cover - 0099 forbids it
        raise ReportingWindowRefused("window_conflict")
    return frozen


def read_window_rows(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    viewer_id: str | None,
    window: ReportingWindow,
) -> tuple[SummaryRow, ...]:
    """The authorised completed Workflow Runs that finished inside `window`."""
    try:
        artifact._viewer_authorised(workspace_id=workspace_id, viewer_id=viewer_id)
    except artifact.ArtifactReferenceRefused as error:
        raise ReportingWindowRefused("unauthorised") from error
    rows: list[SummaryRow] = []
    try:
        for (run_id,) in connection.execute(
            "SELECT run_id FROM omnivia_runtime_runs "
            "WHERE workspace_id = ? AND definition_kind = 'workflow' ORDER BY run_id",
            (workspace_id,),
        ).fetchall():
            run = read_run(connection, workspace_id=workspace_id, run_id=str(run_id))
            if run is None:
                raise StorageError(f"run {run_id!r} vanished while it was read")
            if run.status not in _COMPLETED:
                continue
            latest = connection.execute(
                "SELECT run_status, occurred_at_us FROM omnivia_runtime_events "
                "WHERE workspace_id = ? AND run_id = ? ORDER BY sequence DESC LIMIT 1",
                (workspace_id, str(run_id)),
            ).fetchone()
            if latest is None or str(latest[0]) != run.status:
                raise StorageError(f"run {run_id!r} has no stable terminal event")
            if window.contains(int(latest[1])):
                rows.append(
                    SummaryRow(
                        run_id=str(run_id),
                        completed_at_us=int(latest[1]),
                        display_name=run.definition.definition_id,
                    )
                )
    except Exception as error:
        raise ReportingWindowRefused("source_unavailable") from error
    rows.sort(key=lambda row: (-row.completed_at_us, row.run_id))
    return tuple(rows)
