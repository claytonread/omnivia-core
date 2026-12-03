"""Frozen reporting windows for the scheduled Workspace Activity Summary (0106).

Real governed scratch workspaces throughout. The predecessor/cutoff cases drive the B2
harness end to end -- signed release, `workflow.start`, the production scheduler, the
disabled worker with the Core formatter and the custody writer -- through the harness's
test-only admission adapter (`summary_run`); the bound cases seed exact event instants.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_workspace_activity_summary as c
import test_rt102_agent_runtime_migration as m18
import test_summary_producer_b2_harness as h
import test_t0693_workflow_application as app
import test_t0693_workflow_live_runtime as live
from omnivia_core_runtime.ownership.fencing import StaleGeneration
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service import chat_artifact_reference as art
from omnivia_core_runtime.service import chat_summary_artifact as summary_writer
from omnivia_core_runtime.service import chat_workspace_activity_summary as composition
from omnivia_core_runtime.service import summary_producer_driver as driver
from omnivia_core_runtime.service import summary_reporting_window as windows
from omnivia_core_runtime.service import summary_runtime_worker as worker_module
from omnivia_core_runtime.service import summary_text
from omnivia_core_runtime.service.runtime_scheduler import RuntimeClaim
from omnivia_core_runtime.service.summary_runtime_worker import (
    SummaryRuntimeWorker,
    summary_runtime_scheduler,
)
from omnivia_core_runtime.storage.connection import OpenMode, open_database
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    load_migrations,
    materialise_phase0_baseline,
)

WS = h.WS
VIEWER = h.VIEWER
HOUR_US = h.HOUR_US
WINDOWS = "chat_summary_reporting_windows"
SYDNEY = ZoneInfo("Australia/Sydney")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


def wall(instant_us: int) -> datetime:
    return _EPOCH + timedelta(microseconds=instant_us)


def slots_after(instant_us: int, count: int) -> list[int]:
    """Successive Monday 09:00 Sydney instants, computed by the schedule itself."""
    found: list[int] = []
    for _ in range(count):
        instant_us = composition.next_scheduled_slot(WS, instant_us).scheduled_for_us
        found.append(instant_us)
        instant_us += 1
    return found


def occurrence(slot_us: int) -> str:
    return composition.scheduled_slot_for(WS, slot_us).occurrence_id


def frozen(owned: m1.Owned, slot_us: int) -> windows.FrozenReportingWindow:
    found = windows.read_frozen_window(
        owned.connection, workspace_id=WS, occurrence_id=occurrence(slot_us)
    )
    assert found is not None
    return found


def freeze(
    owned: m1.Owned, slot_us: int, tmp_path: Path | None, *, at_us: int | None = None
) -> windows.FrozenReportingWindow:
    """Record the slot's pending occurrence (if new) and freeze its window."""
    slot = composition.scheduled_slot_for(WS, slot_us)
    if composition._read_occurrence(
        owned.connection, workspace_id=WS, occurrence_id=slot.occurrence_id
    ) is None:
        composition._insert_pending(
            owned.connection,
            owned.identity,
            workspace_id=WS,
            fencing_generation=owned.generation,
            slot=slot,
            created_at_us=slot_us,
        )
    return windows.freeze_reporting_window(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
        occurrence_id=slot.occurrence_id,
        blobs_root=None if tmp_path is None else tmp_path / "blobs",
        frozen_at_us=slot_us + HOUR_US if at_us is None else at_us,
    )


class Timeline:
    """One clock shared by the dispatcher, the source scheduler and the worker."""

    def __init__(self, owned: m1.Owned, tmp_path: Path) -> None:
        self.owned = owned
        self.tmp_path = tmp_path
        self.clock = FakeClock(wall=app.WALL)
        self.served = h.dispatcher(owned, clock=self.clock)
        self.keys = 0

    def key(self, tag: str) -> str:
        self.keys += 1
        return f"idem-window-{tag}-{self.keys}"

    def source(self, completed_us: int) -> str:
        """One ordinary Workflow Run that completes exactly at `completed_us`."""
        self.clock.set_wall_time(wall(completed_us))
        run_id = h.start(self.served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, self.key("src"))
        h.complete_both(self.owned, run_id, clock=self.clock)
        return run_id

    def admit(self, slot_us: int) -> str:
        self.clock.set_wall_time(wall(slot_us + 2 * HOUR_US))
        return h.summary_run(
            self.owned,
            self.served,
            self.key("summary"),
            slot_us=slot_us,
            blobs_root=self.tmp_path / "blobs",
        )

    def worker(self, **overrides: Any) -> SummaryRuntimeWorker:
        return replace(h.summary_worker(self.owned, self.tmp_path, clock=self.clock), **overrides)

    def produce(self, slot_us: int, **overrides: Any) -> tuple[str, str]:
        run_id = self.admit(slot_us)
        return run_id, self.worker(**overrides).run_once(
            self.owned.connection, self.owned.identity
        )


def produced_content(owned: m1.Owned, tmp_path: Path, slot_us: int) -> bytes:
    return driver.read_summary_through_step(
        owned.connection,
        tmp_path / "blobs",
        workspace_id=WS,
        reference_id=occurrence(slot_us),
        initiating_user_id=VIEWER,
    )


def broken(*args: Any, **kwargs: Any) -> str:
    raise RuntimeError("summariser failed")


# --- the migration ---------------------------------------------------------------------


def test_0099_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == 106]
    assert [m.name for m in found] == ["0106_chat_summary_reporting_windows.sql"]
    assert applied_migrations(owned.connection)[106] == found[0].checksum
    names = {
        str(row[1])
        for row in owned.connection.execute(f"PRAGMA table_info({WINDOWS})").fetchall()
    }
    for forbidden in ("path", "url", "uri", "credential", "provider", "token", "text"):
        assert all(forbidden not in name for name in names), (forbidden, names)


# --- bounds and the one windowed source query -----------------------------------------


@pytest.fixture
def seeded(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "seeded.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


def test_history_start_includes_pre_bootstrap_history_and_bounds_are_half_open(
    seeded: m1.Owned,
) -> None:
    start, end = c.AEST_SLOT, c.DST_SLOT
    instants = {
        "run-pre-bootstrap": 1_000_000,  # 1970: older than this workspace's bootstrap
        "run-before-start": start - 1,
        "run-at-start": start,
        "run-last-microsecond": end - 1,
        "run-at-end": end,
    }
    for run_id, completed_us in instants.items():
        c.seed_run(seeded, run_id=run_id, completed_at_us=completed_us)
    c.seed_run(seeded, run_id="run-failed-inside", final_status="failed", completed_at_us=end - 2)

    def rows(window: windows.ReportingWindow) -> list[str]:
        return [
            row.run_id
            for row in windows.read_window_rows(
                seeded.connection, workspace_id=c.WORKSPACE_ID, viewer_id=VIEWER, window=window
            )
        ]

    history = windows.ReportingWindow(start_us=None, end_us=end)
    assert rows(history) == [
        "run-last-microsecond",
        "run-at-start",
        "run-before-start",
        "run-pre-bootstrap",
    ]
    assert rows(windows.ReportingWindow(start_us=start, end_us=end)) == [
        "run-last-microsecond",
        "run-at-start",
    ]
    # Only older, out-of-window completions: a successful empty answer, no summary.
    later = windows.ReportingWindow(start_us=end + 1, end_us=end + 7 * 24 * HOUR_US)
    assert rows(later) == []
    assert summary_text.format_summary(later, ()) is None

    text = summary_text.summarise(
        seeded.connection, workspace_id=c.WORKSPACE_ID, viewer_id=VIEWER, window=history
    )
    assert text is not None and text.endswith("\n") and "\r" not in text
    lines = text.split("\n")
    assert lines[2] == (
        "Reporting window (UTC): beginning of workspace history to "
        + summary_text._instant(end)
    )
    assert lines[5] == f"- {summary_text._instant(end - 1)} | workflow.workspace_activity_summary"
    assert summary_text._instant(end - 1).endswith(".999999Z")
    assert lines[-2].startswith("- 1970-01-01T00:00:01.000000Z | ")


def test_an_unauthorised_or_unreadable_source_is_never_empty(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = windows.ReportingWindow(start_us=None, end_us=c.DST_SLOT)
    with pytest.raises(windows.ReportingWindowRefused, match="^unauthorised$"):
        windows.read_window_rows(
            seeded.connection, workspace_id=c.WORKSPACE_ID, viewer_id="someone-else", window=window
        )
    c.seed_run(seeded, run_id="run-completed-0001")

    def unreadable(*args: Any, **kwargs: Any) -> None:
        raise sqlite3.DatabaseError("the run could not be read")

    monkeypatch.setattr(windows, "read_run", unreadable)
    with pytest.raises(windows.ReportingWindowRefused, match="^source_unavailable$"):
        windows.read_window_rows(
            seeded.connection, workspace_id=c.WORKSPACE_ID, viewer_id=VIEWER, window=window
        )


def test_the_composition_refuses_an_unprovable_window_before_any_source(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    admission, summariser, writer = c.ready_fixture(seeded)

    def unprovable(*args: Any, **kwargs: Any) -> None:
        raise windows.ReportingWindowRefused("predecessor_unproved")

    monkeypatch.setattr(composition.windows, "freeze_reporting_window", unprovable)
    monkeypatch.setattr(composition.windows, "read_window_rows", broken)
    with pytest.raises(composition.SummaryRefused, match="^reporting_window_unprovable$"):
        c.run(seeded, admission=admission, summariser=summariser, writer=writer)
    assert (admission.calls, summariser.calls, writer.calls) == (0, 0, 0)
    row = seeded.connection.execute(
        "SELECT state FROM chat_scheduled_occurrences"
    ).fetchone()
    assert row == ("pending",)


def test_the_composition_freezes_history_start_before_its_source_query(
    seeded: m1.Owned,
) -> None:
    admission, summariser, writer = c.ready_fixture(seeded)
    c.seed_run(seeded, run_id="run-after-the-cutoff", completed_at_us=c.DST_SLOT + 1)
    outcome = c.run(seeded, admission=admission, summariser=summariser, writer=writer)
    assert outcome.state == "admitted"
    assert summariser.seen_run_ids == ("run-completed-0001",)
    stored = windows.read_frozen_window(
        seeded.connection, workspace_id=c.WORKSPACE_ID, occurrence_id=outcome.occurrence_id
    )
    assert stored is not None
    assert (stored.start_kind, stored.window, stored.frozen_at_us) == (
        windows.HISTORY_START,
        windows.ReportingWindow(start_us=None, end_us=c.DST_SLOT),
        c.NOW,
    )


# --- the cutoff: last SUCCESSFULLY produced summary, never anything else ----------------


def test_the_cutoff_advances_only_on_a_successfully_produced_summary(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = Timeline(owned, tmp_path)
    s = slots_after(live.WALL_US, 8)
    old_source = line.source(live.WALL_US)

    produced_run, result = line.produce(s[0])
    assert result == "succeeded"
    first = frozen(owned, s[0])
    assert (first.start_kind, first.window.start_us) == (windows.HISTORY_START, None)
    produced = art._read_revision(
        owned.connection, workspace_id=WS, reference_id=occurrence(s[0]), revision=1
    )
    assert produced is not None and produced.artifact_id is not None
    expected_predecessor = (occurrence(s[0]), produced_run, 1, produced.artifact_id)

    def predecessor(window: windows.FrozenReportingWindow) -> tuple[Any, ...]:
        return (
            window.predecessor_occurrence_id,
            window.predecessor_run_id,
            window.predecessor_revision,
            window.predecessor_artifact_id,
        )

    # Succeeded without an artifact (the formatter's empty answer).
    empty_run, result = line.produce(
        s[1], summariser=lambda *args, **kwargs: None
    )
    assert (result, live.run_status(owned, empty_run)) == ("empty", "succeeded")
    # Failed.
    _, result = line.produce(s[2], summariser=broken)
    assert result == "failed"
    # Ready bytes, then the producing run failed.
    failed_after_ready = line.admit(s[3])
    scheduler = summary_runtime_scheduler(live.scheduler(owned, clock=line.clock))
    claim = scheduler.claim_next()
    assert claim is not None and claim.run_id == failed_after_ready
    ready = driver.dispatch_summary_claim(
        owned.connection,
        owned.identity,
        claim=claim,
        blobs_root=tmp_path / "blobs",
        initiating_user_id=VIEWER,
        reference_id=None,
        title="Weekly activity summary",
        declared_at_us=claim.claimed_at_us,
    )
    assert ready.status == driver.OUTCOME_SUCCEEDED
    scheduler.fail(claim, failure=worker_module._failure())
    assert live.run_status(owned, failed_after_ready) == "failed"
    # Ready bytes, then the producing run was cancelled.
    cancelled_after_ready = line.admit(s[4])
    with monkeypatch.context() as patch:
        h.after(
            patch,
            driver,
            "write_activity_summary_artifact",
            lambda: app.result(app.cancel(line.served, cancelled_after_ready)),
        )
        assert line.worker().run_once(owned.connection, owned.identity) == "cancelled"
    assert live.run_status(owned, cancelled_after_ready) == "cancelled"
    for slot_us in (s[3], s[4]):
        view = art._read_current(owned.connection, workspace_id=WS, reference_id=occurrence(slot_us))
        assert view is not None and view.lifecycle == "ready"
    # Missed and cancelled occurrences: no run at all.
    for slot_us, state in ((s[5], "skipped"), (s[6], "cancelled")):
        record = composition._insert_pending(
            owned.connection,
            owned.identity,
            workspace_id=WS,
            fencing_generation=owned.generation,
            slot=composition.scheduled_slot_for(WS, slot_us),
            created_at_us=slot_us,
        )
        composition._mark_terminal(
            owned.connection,
            owned.identity,
            record=record,
            fencing_generation=owned.generation,
            state=state,
            settled_at_us=slot_us + 2 * composition.OCCURRENCE_WINDOW_US,
        )

    # Every window since starts at the first occurrence's scheduled cutoff: not the
    # immediately previous occurrence, and not the producing run's completion time.
    for slot_us in (s[1], s[2], s[3], s[4]):
        window = frozen(owned, slot_us)
        assert window.start_kind == windows.PREDECESSOR_CUTOFF
        assert window.window == windows.ReportingWindow(start_us=s[0], end_us=slot_us)
        assert predecessor(window) == expected_predecessor
    final_run, result = line.produce(s[7])
    assert result == "succeeded"
    last = frozen(owned, s[7])
    assert last.window == windows.ReportingWindow(start_us=s[0], end_us=s[7])
    assert predecessor(last) == expected_predecessor
    completed_us = owned.connection.execute(
        "SELECT MAX(occurred_at_us) FROM omnivia_runtime_events WHERE run_id = ?",
        (produced_run,),
    ).fetchone()[0]
    assert completed_us > s[0] and last.window.start_us != completed_us

    # The worker's persisted bytes are the Core formatter over exactly that window's rows.
    rows = windows.read_window_rows(
        owned.connection, workspace_id=WS, viewer_id=VIEWER, window=last.window
    )
    assert old_source not in {row.run_id for row in rows}
    assert {row.run_id for row in rows} == {produced_run, empty_run}
    expected = summary_text.format_summary(last.window, rows)
    assert expected is not None
    assert produced_content(owned, tmp_path, s[7]) == expected.encode("utf-8")
    assert live.run_status(owned, final_run) == "succeeded"


def test_a_frozen_window_survives_a_later_success_retries_and_a_reopen(
    owned: m1.Owned, tmp_path: Path
) -> None:
    line = Timeline(owned, tmp_path)
    s = slots_after(live.WALL_US, 3)
    line.source(live.WALL_US)
    queued = line.admit(s[0])
    # The next occurrence freezes while the earlier summary is still unproduced.
    before = freeze(owned, s[1], tmp_path)
    assert (before.start_kind, before.window.start_us) == (windows.HISTORY_START, None)
    assert line.worker().run_once(owned.connection, owned.identity) == "succeeded"
    assert live.run_status(owned, queued) == "succeeded"
    # Retries, with a later wall time, return the stored bound unchanged.
    assert freeze(owned, s[1], tmp_path, at_us=s[1] + 20 * HOUR_US) == before
    assert (
        windows.freeze_reporting_window(
            owned.connection,
            owned.identity,
            workspace_id=WS,
            fencing_generation=owned.generation,
            occurrence_id=occurrence(s[1]),
            blobs_root=tmp_path / "blobs",
            frozen_at_us=s[1] + 23 * HOUR_US,
        )
        == before
    )
    # The occurrence after them does see the late success.
    after = freeze(owned, s[2], tmp_path)
    assert after.window == windows.ReportingWindow(start_us=s[0], end_us=s[2])
    owned.connection.close()
    with closing(open_database(owned.path, OpenMode.READ_ONLY)) as reopened:
        assert windows.read_frozen_window(
            reopened, workspace_id=WS, occurrence_id=occurrence(s[1])
        ) == before
        assert windows.read_frozen_window(
            reopened, workspace_id=WS, occurrence_id=occurrence(s[2])
        ) == after


def test_a_later_revision_on_a_produced_reference_never_rewinds_the_cutoff(
    owned: m1.Owned, tmp_path: Path
) -> None:
    line = Timeline(owned, tmp_path)
    s = slots_after(live.WALL_US, 3)
    line.source(live.WALL_US)
    produced_run, result = line.produce(s[0])
    assert result == "succeeded"
    # An unrelated run's open step declares revision 2 on that reference.
    unrelated = h.start(line.served, app.WORKFLOW_ID, app.WORKFLOW_VERSION, line.key("other"))
    step = owned.connection.execute(
        "SELECT run_step_id, created_at_us FROM omnivia_runtime_run_steps "
        "WHERE workspace_id = ? AND run_id = ? ORDER BY ordinal LIMIT 1",
        (WS, unrelated),
    ).fetchone()
    superseding = art.declare_artifact_reference(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
        reference_id=occurrence(s[0]),
        run_id=unrelated,
        run_step_id=str(step[0]),
        title=None,
        declared_at_us=int(step[1]),
        words=None,
    )
    assert (superseding.revision, superseding.lifecycle) == (2, "generating")
    # The reader's scope is untouched: the current revision is the generating one.
    assert art.read_artifact_reference(
        owned.connection, workspace_id=WS, reference_id=occurrence(s[0]), viewer_id=VIEWER
    ).revision == 2
    window = freeze(owned, s[1], tmp_path)
    assert window.window == windows.ReportingWindow(start_us=s[0], end_us=s[1])
    assert (window.predecessor_run_id, window.predecessor_revision) == (produced_run, 1)
    # The schema refuses the rewind too.
    composition._insert_pending(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
        slot=composition.scheduled_slot_for(WS, s[2]),
        created_at_us=s[2],
    )
    with (
        pytest.raises(sqlite3.IntegrityError, match="history-start window is refused"),
        m18.guarded(owned, workspace_id=WS),
    ):
        m18._insert(owned, WINDOWS, raw_window(s[2]))


def raw_window(end_us: int, **values: Any) -> dict[str, Any]:
    return {
        "workspace_id": WS,
        "occurrence_id": occurrence(end_us),
        "agent_id": composition.AGENT_ID,
        "start_kind": windows.HISTORY_START,
        "start_us": None,
        "end_us": end_us,
        "predecessor_occurrence_id": None,
        "predecessor_run_id": None,
        "predecessor_revision": None,
        "predecessor_artifact_id": None,
        "frozen_at_us": end_us + HOUR_US,
        **values,
    }


def test_an_unprovable_predecessor_refuses_instead_of_falling_back(
    owned: m1.Owned, tmp_path: Path
) -> None:
    line = Timeline(owned, tmp_path)
    s = slots_after(live.WALL_US, 2)
    line.source(live.WALL_US)
    assert line.produce(s[0])[1] == "succeeded"
    run_id, run_step_id = owned.connection.execute(
        "SELECT run_id, run_step_id FROM chat_artifact_references WHERE reference_id = ?",
        (occurrence(s[0]),),
    ).fetchone()
    receipt = summary_writer.read_step_receipt(
        owned.connection,
        tmp_path / "blobs",
        workspace_id=WS,
        reference_id=occurrence(s[0]),
        run_id=str(run_id),
        run_step_id=str(run_step_id),
        title="Weekly activity summary",
    )
    assert receipt is not None
    # No blob root to rehash with.
    with pytest.raises(windows.ReportingWindowRefused, match="^predecessor_unproved$"):
        freeze(owned, s[1], None)
    # Bytes on disk no longer match the catalogue.
    original = receipt.blob_path.read_bytes()
    os.chmod(receipt.blob_path, 0o600)
    receipt.blob_path.write_bytes(b"X" * len(original))
    with pytest.raises(windows.ReportingWindowRefused, match="^predecessor_unproved$"):
        freeze(owned, s[1], tmp_path)
    assert windows.read_frozen_window(
        owned.connection, workspace_id=WS, occurrence_id=occurrence(s[1])
    ) is None
    receipt.blob_path.write_bytes(original)
    restored = freeze(owned, s[1], tmp_path)
    assert restored.window == windows.ReportingWindow(start_us=s[0], end_us=s[1])


@pytest.mark.parametrize("stale", ["history_start", "older_cutoff"])
def test_a_success_landing_between_the_proof_and_the_insert_is_refused_then_adopted(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stale: str
) -> None:
    """The predecessor is proved outside the transaction; 0106 re-proves it at INSERT."""
    line = Timeline(owned, tmp_path)
    s = slots_after(live.WALL_US, 3)
    line.source(live.WALL_US)
    if stale == "older_cutoff":
        assert line.produce(s[0])[1] == "succeeded"
        late, target = s[1], s[2]
    else:
        late, target = s[0], s[1]
    late_run = line.admit(late)  # admitted and queued, not yet produced
    real = windows._proved_predecessor
    landed: list[str] = []

    def proof_then_success(*args: Any, **kwargs: Any) -> Any:
        proved = real(*args, **kwargs)
        if not landed:
            landed.append(line.worker().run_once(owned.connection, owned.identity))
        return proved

    monkeypatch.setattr(windows, "_proved_predecessor", proof_then_success)
    with pytest.raises(windows.ReportingWindowRefused, match="^window_conflict$"):
        freeze(owned, target, tmp_path)
    assert landed == ["succeeded"] and live.run_status(owned, late_run) == "succeeded"
    assert windows.read_frozen_window(
        owned.connection, workspace_id=WS, occurrence_id=occurrence(target)
    ) is None
    retried = freeze(owned, target, tmp_path)
    assert retried.start_kind == windows.PREDECESSOR_CUTOFF
    assert retried.window == windows.ReportingWindow(start_us=late, end_us=target)
    assert retried.predecessor_run_id == late_run


def test_both_sydney_dst_transitions_keep_monday_0900_local(
    owned: m1.Owned, tmp_path: Path
) -> None:
    line = Timeline(owned, tmp_path)
    before_start = c.slot_us(2026, 9, 28)  # AEST, the Monday before DST begins
    after_start = c.slot_us(2026, 10, 5)  # AEDT
    before_end = c.slot_us(2027, 3, 29)  # AEDT, the Monday before DST ends
    after_end = c.slot_us(2027, 4, 5)  # AEST
    week = 7 * 24 * HOUR_US
    for earlier, later, length in (
        (before_start, after_start, week - HOUR_US),
        (before_end, after_end, week + HOUR_US),
    ):
        line.source(earlier - HOUR_US)
        assert line.produce(earlier)[1] == "succeeded"
        window = freeze(owned, later, tmp_path)
        assert window.window == windows.ReportingWindow(start_us=earlier, end_us=later)
        assert later - earlier == length
        for instant in (earlier, later):
            local = wall(instant).astimezone(SYDNEY)
            assert (local.weekday(), local.hour, local.minute) == (0, 9, 0)


# --- schema guards ----------------------------------------------------------------------


def test_the_window_table_is_guarded_fenced_and_immutable(
    owned: m1.Owned, tmp_path: Path
) -> None:
    from omnivia_core_runtime.ownership.fencing import close_guard
    from omnivia_core_runtime.storage.connection import authorised

    line = Timeline(owned, tmp_path)
    s = slots_after(live.WALL_US, 4)
    line.source(live.WALL_US)
    first_run, _ = line.produce(s[0])
    second_run, _ = line.produce(s[1])
    second = frozen(owned, s[1])
    assert second.predecessor_run_id == first_run
    composition._insert_pending(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
        slot=composition.scheduled_slot_for(WS, s[2]),
        created_at_us=s[2],
    )
    first_artifact, second_artifact = (
        art._read_current(owned.connection, workspace_id=WS, reference_id=occurrence(slot_us))
        for slot_us in (s[0], s[1])
    )
    assert first_artifact is not None and second_artifact is not None
    cutoff = {
        "start_kind": windows.PREDECESSOR_CUTOFF,
        "start_us": s[1],
        "predecessor_occurrence_id": occurrence(s[1]),
        "predecessor_run_id": second_run,
        "predecessor_revision": 1,
        "predecessor_artifact_id": second_artifact.artifact_id,
    }
    refusals = [
        (raw_window(s[2]), "history-start window is refused"),
        (
            raw_window(
                s[2],
                start_kind=windows.PREDECESSOR_CUTOFF,
                start_us=s[0],
                predecessor_occurrence_id=occurrence(s[0]),
                predecessor_run_id=first_run,
                predecessor_revision=1,
                predecessor_artifact_id=first_artifact.artifact_id,
            ),
            "is the last successfully produced summary",
        ),
        (raw_window(s[2], **{**cutoff, "predecessor_run_id": first_run}), "names a successfully"),
        (
            raw_window(s[2], **{**cutoff, "predecessor_artifact_id": "artifact-other"}),
            "names a successfully",
        ),
        (raw_window(s[2], **cutoff, frozen_at_us=s[2] - 1), "frozen for its own pending"),
        ({**raw_window(s[2], **cutoff), "end_us": s[2] + 1}, "frozen for its own pending"),
        (raw_window(s[1], **cutoff), "frozen for its own pending"),
        (raw_window(s[2], **cutoff, workspace_id="ws-foreign"), "unguarded INSERT"),
    ]
    for values, message in refusals:
        with (
            pytest.raises(sqlite3.IntegrityError, match=message),
            m18.guarded(owned, workspace_id=WS),
        ):
            m18._insert(owned, WINDOWS, values)
    # A stale fence refuses before anything is written.
    with pytest.raises(StaleGeneration):
        windows.freeze_reporting_window(
            owned.connection,
            owned.identity,
            workspace_id=WS,
            fencing_generation=owned.generation - 1,
            occurrence_id=occurrence(s[2]),
            blobs_root=tmp_path / "blobs",
            frozen_at_us=s[2] + HOUR_US,
        )
    with (
        pytest.raises(sqlite3.IntegrityError, match="never rewritten"),
        m18.guarded(owned, workspace_id=WS),
    ):
        owned.connection.execute(f"UPDATE {WINDOWS} SET end_us = end_us + 1")
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only; DELETE is never permitted"),
        m18.guarded(owned, workspace_id=WS),
    ):
        owned.connection.execute(f"DELETE FROM {WINDOWS}")
    # The exact last-produced cutoff is accepted once.
    with m18.guarded(owned, workspace_id=WS):
        m18._insert(owned, WINDOWS, raw_window(s[2], **cutoff))
    assert frozen(owned, s[2]).window == windows.ReportingWindow(start_us=s[1], end_us=s[2])
    # Unowned: no open guard.
    composition._insert_pending(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
        slot=composition.scheduled_slot_for(WS, s[3]),
        created_at_us=s[3],
    )
    close_guard(owned.connection)
    with (
        authorised(owned.connection, mutations=True),
        pytest.raises(sqlite3.DatabaseError, match=f"unguarded INSERT on {WINDOWS}"),
    ):
        m18._insert(owned, WINDOWS, raw_window(s[3]))
    assert owned.connection.execute(f"SELECT COUNT(*) FROM {WINDOWS}").fetchone() == (3,)


# --- the producer path ------------------------------------------------------------------


def claim_for(owned: m1.Owned, run_id: str, clock: FakeClock | None = None) -> RuntimeClaim:
    claim = summary_runtime_scheduler(live.scheduler(owned, clock=clock)).claim_next()
    assert claim is not None and claim.run_id == run_id
    return claim


def dispatch(owned: m1.Owned, claim: RuntimeClaim, tmp_path: Path, **overrides: Any) -> Any:
    named: dict[str, Any] = {
        "blobs_root": tmp_path / "blobs",
        "initiating_user_id": VIEWER,
        "reference_id": None,
        "title": "Weekly activity summary",
        "declared_at_us": claim.claimed_at_us,
        **overrides,
    }
    return driver.dispatch_summary_claim(owned.connection, owned.identity, claim=claim, **named)


def test_new_work_without_its_occurrence_or_window_is_refused_before_any_source(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = Timeline(owned, tmp_path)
    line.source(live.WALL_US)
    monkeypatch.setattr(driver.windows, "read_window_rows", h.forbidden)
    # A summary Run no occurrence admitted: never all visible history.
    unscheduled = h.start(
        line.served, h.plan.WORKSPACE_SUMMARY_WORKFLOW_ID, h.plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        line.key("unscheduled"),
    )
    claim = claim_for(owned, unscheduled)
    with pytest.raises(driver.SummaryProducerRefused, match="^unscheduled_run$"):
        dispatch(owned, claim, tmp_path, summariser=h.forbidden)
    with pytest.raises(driver.SummaryProducerRefused, match="^unscheduled_run$"):
        dispatch(owned, claim, tmp_path, summariser=h.forbidden, reference_id="artifact-ref-legacy")
    assert h.app.count(owned, "chat_artifact_references") == 0


def test_an_admitted_occurrence_without_a_frozen_window_is_refused(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    line = Timeline(owned, tmp_path)
    line.source(live.WALL_US)
    slot_us = slots_after(live.WALL_US, 1)[0]
    record = composition._insert_pending(
        owned.connection,
        owned.identity,
        workspace_id=WS,
        fencing_generation=owned.generation,
        slot=composition.scheduled_slot_for(WS, slot_us),
        created_at_us=slot_us,
    )
    run_id = h.start(
        line.served, h.plan.WORKSPACE_SUMMARY_WORKFLOW_ID, h.plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
        line.key("windowless"),
    )
    composition._mark_admitted(
        owned.connection,
        owned.identity,
        record=record,
        fencing_generation=owned.generation,
        run_id=run_id,
        admitted_at_us=slot_us + HOUR_US,
    )
    monkeypatch.setattr(driver.windows, "read_window_rows", h.forbidden)
    with pytest.raises(driver.SummaryProducerRefused, match="^window_missing$"):
        dispatch(owned, claim_for(owned, run_id), tmp_path, summariser=h.forbidden)
    assert h.app.count(owned, "chat_artifact_references") == 0


def test_output_over_the_byte_ceiling_is_refused_never_truncated(
    owned: m1.Owned, tmp_path: Path
) -> None:
    line = Timeline(owned, tmp_path)
    line.source(live.WALL_US)
    ceiling = composition.B2_GENERATED_CONTENT_BYTES
    run_id, result = line.produce(
        slots_after(live.WALL_US, 1)[0],
        summariser=lambda *args, **kwargs: "x" * (ceiling + 1),
    )
    assert (result, live.run_status(owned, run_id)) == ("failed", "failed")
    assert h.app.count(owned, "chat_artifact_references") == 0
    assert h.artifact_rows(owned) == 0


def test_the_core_formatter_over_full_history_past_the_ceiling_is_refused(
    owned: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default formatter, history-start window. The source rows are a fixture only for
    scale; the bytes are counted as UTF-8, not characters, and nothing is truncated."""
    line = Timeline(owned, tmp_path)
    slot_us = slots_after(live.WALL_US, 1)[0]
    run_id = line.admit(slot_us)
    window = frozen(owned, slot_us).window
    assert window.start_us is None
    rows = tuple(
        windows.SummaryRow(
            run_id=f"run-history-{index:04d}",
            completed_at_us=slot_us - 1 - index,
            display_name="é" * 1000,
        )
        for index in range(200)
    )
    text = summary_text.format_summary(window, rows)
    ceiling = composition.B2_GENERATED_CONTENT_BYTES
    assert text is not None and len(text) <= ceiling < len(text.encode("utf-8"))
    seen: list[windows.ReportingWindow] = []

    def fixture_rows(*args: Any, window: windows.ReportingWindow, **kwargs: Any) -> Any:
        seen.append(window)
        return rows

    monkeypatch.setattr(driver.windows, "read_window_rows", fixture_rows)
    with pytest.raises(driver.SummaryProducerRefused, match="^content_budget_exceeded$"):
        dispatch(owned, claim_for(owned, run_id, line.clock), tmp_path)
    assert seen == [window]
    assert h.app.count(owned, "chat_artifact_references") == 0
    assert h.artifact_rows(owned) == 0
    assert not (tmp_path / "blobs").exists()


def test_the_producer_stays_disabled_by_default() -> None:
    defaults = {
        field.name: field.default
        for field in SummaryRuntimeWorker.__dataclass_fields__.values()
    }
    assert defaults["enabled"] is False
    assert defaults["summariser"] is summary_text.summarise_rows
    assert composition.activation_ready() is False
    assert "summary_reporting_window" in c.DISABLED_SUMMARY_FAMILY
