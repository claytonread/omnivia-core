"""The disabled Workspace Activity Summary producer composition (R151 Q3/Q8, row 11).

What is proved here: migration 0105 records one append-only occurrence per scheduled slot
with the rolling 24-hour budget and zero catch-up; the schedule computes Monday 09:00
Australia/Sydney across DST boundaries and the occurrence id is deterministic; the
composition is off by default and refuses `activation_gate` until B2 step 6 and D15 are
present; its read scope is completed (`succeeded`/`partially_completed`) visible Workflow
Runs only; one occurrence produces at most one private summary artifact through the 0104
foundation and the injected custody writer; summariser failure/cancellation and an empty
summary map to failed/cancelled references with no 0019 row; replay resolves to the same
run and artifact; and the module is not wired to any route, registry, wire type or
provider.
"""

from __future__ import annotations

import ast
import hashlib
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import test_application_audit_idempotency_migration as m1
import test_rt102_agent_runtime_migration as m18
import test_rt203_effect_ledger_writer as l2a
from omnivia_core_runtime.service import chat_artifact_reference as artifact
from omnivia_core_runtime.service import chat_workspace_activity_summary as summary
from omnivia_core_runtime.storage.agent_runtime import append_artifact
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    open_database,
)
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    load_migrations,
    materialise_phase0_baseline,
)
from omnivia_core_runtime.storage.retrieval import CONFIGURED_LOCAL_OWNER

WORKSPACE_ID = m18.WORKSPACE_ID
BASE_US = m18.BASE_US
VIEWER = CONFIGURED_LOCAL_OWNER
OCCURRENCES = "chat_scheduled_occurrences"
ARTIFACTS = "omnivia_runtime_artifacts"
REFERENCES = "chat_artifact_references"
SYDNEY = ZoneInfo("Australia/Sydney")


def slot_us(year: int, month: int, day: int) -> int:
    """The UTC microsecond instant of Monday 09:00 Australia/Sydney on that date."""
    moment = datetime(year, month, day, 9, 0, tzinfo=SYDNEY).astimezone(UTC)
    return (moment - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)


DST_SLOT = slot_us(2026, 11, 9)  # AEDT, UTC+11
AEST_SLOT = slot_us(2026, 4, 6)  # AEST, UTC+10
NOW = DST_SLOT + 3_600_000_000  # one hour after the slot, inside the 24h window
#: Source runs complete a day before the slot, so they sit inside its reporting window.
COMPLETED_US = DST_SLOT - 86_400_000_000


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


def seed_run(
    holder: m1.Owned,
    *,
    run_id: str,
    definition_kind: str = "workflow",
    final_status: str = "succeeded",
    completed_at_us: int = COMPLETED_US,
) -> None:
    """One run with an admitted and a terminal event, in its own durable job.

    The terminal event lands exactly at `completed_at_us`.
    """
    job_id = f"job-{run_id}"
    m18.seed_job(holder, job_id=job_id)
    with m18.guarded(holder):
        m18.insert_run(
            holder,
            run_id=run_id,
            job_id=job_id,
            definition_kind=definition_kind,
            definition_id=(
                "workflow.workspace_activity_summary"
                if definition_kind == "workflow"
                else "component.triage"
            ),
            definition_version="1.0.0" if definition_kind == "workflow" else "1.4.0",
            created_at_us=completed_at_us - 2,
        )
        m18.insert_event(
            holder,
            run_id=run_id,
            sequence=0,
            runtime_event_id=f"evt-{run_id}-0",
            occurred_at_us=completed_at_us - 2,
            event_kind="run_admitted",
            run_status="admitted",
        )
        m18.insert_event(
            holder,
            run_id=run_id,
            sequence=1,
            runtime_event_id=f"evt-{run_id}-1",
            occurred_at_us=completed_at_us - 1,
            event_kind="run_started",
            run_status="running",
        )
        if final_status != "running":
            m18.insert_event(
                holder,
                run_id=run_id,
                sequence=2,
                runtime_event_id=f"evt-{run_id}-2",
                occurred_at_us=completed_at_us,
                event_kind=f"run_{final_status}",
                run_status=final_status,
            )


class FakeAdmission:
    """The injected run-admission port: seeds the B2 Run/step the composition names."""

    def __init__(
        self,
        holder: m1.Owned,
        *,
        run_id: str = "run-occurrence-0001",
        run_step_id: str = "step-write-summary-0001",
        step_title: str | None = "Weekly activity summary",
        scheduled_for_us: int = DST_SLOT,
        failed: bool = False,
        existing: summary.SummaryAdmission | None = None,
        conflict: bool = False,
        unprovable: bool = False,
    ) -> None:
        self.holder = holder
        self.run_id = run_id
        self.run_step_id = run_step_id
        self.step_title = step_title
        self.scheduled_for_us = scheduled_for_us
        self.failed = failed
        self.existing = existing
        self.conflict = conflict
        self.unprovable = unprovable
        self.calls = 0
        self.find_calls = 0

    def find_existing(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        occurrence_id: str,
    ) -> summary.SummaryAdmission | None:
        self.find_calls += 1
        if self.conflict:
            raise summary.AdmissionConflict("two runs for one occurrence")
        if self.unprovable:
            raise summary.AdmissionUnprovable("cannot prove whether a run exists")
        return self.existing

    def admit(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        occurrence_id: str,
        scheduled_for_us: int,
    ) -> summary.SummaryAdmission:
        self.calls += 1
        if self.failed:
            raise RuntimeError("admission failed")
        job_id = f"job-{self.run_id}"
        m18.seed_job(self.holder, job_id=job_id)
        with m18.guarded(self.holder):
            m18.insert_run(
                self.holder,
                run_id=self.run_id,
                job_id=job_id,
                definition_kind="workflow",
                definition_id="workflow.workspace_activity_summary",
                definition_version="1.0.0",
                created_at_us=self.scheduled_for_us,
            )
            m18.insert_event(
                self.holder,
                run_id=self.run_id,
                sequence=0,
                runtime_event_id=f"evt-{self.run_id}-0",
                occurred_at_us=self.scheduled_for_us,
                event_kind="run_admitted",
                run_status="admitted",
            )
            m18.insert_event(
                self.holder,
                run_id=self.run_id,
                sequence=1,
                runtime_event_id=f"evt-{self.run_id}-1",
                occurred_at_us=self.scheduled_for_us + 1,
                event_kind="run_started",
                run_status="running",
            )
            m18.insert_step(
                self.holder,
                run_step_id=self.run_step_id,
                run_id=self.run_id,
                ordinal=1,
                step_kind="write_summary_artifact",
                created_at_us=self.scheduled_for_us,
            )
            m18.insert_step_state(
                self.holder,
                run_step_id=self.run_step_id,
                state_sequence=0,
                status="running",
                observed_at_us=self.scheduled_for_us,
            )
        return summary.SummaryAdmission(
            run_id=self.run_id,
            run_step_id=self.run_step_id,
            step_title=self.step_title,
        )


class FakeRunState:
    """The injected run-state/exposure port for the previous-occurrence overlap rule."""

    def __init__(
        self,
        *,
        exposures: dict[str, str] | None = None,
        existing: dict[str, str] | None = None,
        unprovable: bool = False,
    ) -> None:
        self.exposures = exposures or {}
        self.existing = existing or {}
        self.unprovable = unprovable
        self.find_calls = 0
        self.exposure_calls = 0

    def find_run(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        occurrence_id: str,
    ) -> str | None:
        self.find_calls += 1
        if self.unprovable:
            raise RuntimeError("cannot prove whether the previous occurrence has a run")
        return self.existing.get(occurrence_id)

    def exposure(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        run_id: str,
    ) -> str:
        self.exposure_calls += 1
        if self.unprovable:
            raise RuntimeError("cannot prove whether the exposure ended")
        return self.exposures.get(run_id, "not_found")


class FakeSummariser:
    """The injected summariser port: deterministic text, or a bounded failure/cancel."""

    def __init__(self, text: str = "Alpha beta gamma.", raises: Exception | None = None) -> None:
        self.text = text
        self.raises = raises
        self.calls = 0
        self.seen_run_ids: tuple[str, ...] = ()

    def summarise(
        self,
        *,
        workspace_id: str,
        occurrence_id: str,
        completed_run_ids: tuple[str, ...],
    ) -> summary.SummaryContent:
        self.calls += 1
        self.seen_run_ids = completed_run_ids
        if self.raises is not None:
            raise self.raises
        return summary.SummaryContent(text=self.text)


class FakeWriter:
    """The injected 0019 artifact-writer port: appends one real artifact row."""

    def __init__(
        self,
        holder: m1.Owned,
        *,
        artifact_id: str = "artifact-summary-0001",
        failed: bool = False,
        produced_at_us: int = DST_SLOT + 2_000,
    ) -> None:
        self.holder = holder
        self.artifact_id = artifact_id
        self.failed = failed
        self.produced_at_us = produced_at_us
        self.calls = 0

    def write(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        run_id: str,
        run_step_id: str,
        content: summary.SummaryContent,
        title: str | None,
        words: int,
    ) -> str:
        self.calls += 1
        if self.failed:
            raise RuntimeError("custody writer failed")
        encoded = content.text.encode("utf-8")
        append_artifact(
            connection,
            self.holder.identity,
            workspace_id=workspace_id,
            fencing_generation=self.holder.generation,
            artifact_id=self.artifact_id,
            run_id=run_id,
            run_step_id=run_step_id,
            artifact_kind="chat.workspace_activity_summary",
            media_type="text/markdown",
            content_checksum="sha256:" + hashlib.sha256(encoded).hexdigest(),
            content_length_bytes=len(encoded),
            produced_at_us=self.produced_at_us,
        )
        return self.artifact_id


def occurrence_row(
    holder: m1.Owned, scheduled_for_us: int = DST_SLOT
) -> dict[str, Any]:
    occurrence_id = summary.scheduled_slot_for(WORKSPACE_ID, scheduled_for_us)
    return {
        "workspace_id": WORKSPACE_ID,
        "occurrence_id": occurrence_id.occurrence_id,
        "agent_id": summary.AGENT_ID,
        "scheduled_for_us": scheduled_for_us,
        "schedule_label": summary.SCHEDULE_LABEL,
        "time_zone": summary.TIME_ZONE,
        "run_id": None,
        "state": "pending",
        "created_at_us": scheduled_for_us,
        "admitted_at_us": None,
        "settled_at_us": None,
    }


def count(holder: m1.Owned, table: str) -> int:
    return int(
        holder.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    )


def run(
    holder: m1.Owned,
    *,
    now_us: int = NOW,
    scheduled_for_us: int | None = DST_SLOT,
    admission: FakeAdmission | None = None,
    summariser: FakeSummariser | None = None,
    writer: FakeWriter | None = None,
    previous_run_state: FakeRunState | None = None,
    viewer: str | None = VIEWER,
    gates: bool = True,
) -> summary.SummaryOutcome:
    return summary.run_summary_occurrence(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        viewer_id=viewer,
        now_us=now_us,
        run_admission=admission,
        summariser=summariser,
        artifact_writer=writer,
        previous_run_state=previous_run_state
        if previous_run_state is not None
        else FakeRunState(),
        b2_step6_enforced=gates,
        d15_profile_supported=gates,
        scheduled_for_us=scheduled_for_us,
    )


def ready_fixture(
    holder: m1.Owned,
    *,
    text: str = "Alpha beta gamma.",
    slot: int = DST_SLOT,
) -> tuple[FakeAdmission, FakeSummariser, FakeWriter]:
    seed_run(holder, run_id="run-completed-0001")
    return (
        FakeAdmission(holder, scheduled_for_us=slot),
        FakeSummariser(text=text),
        FakeWriter(holder, produced_at_us=slot + 2_000),
    )


PREVIOUS_SLOT = DST_SLOT - 7 * 86_400_000_000  # the Monday one week before


def seed_previous_admitted(
    holder: m1.Owned, *, slot: int = PREVIOUS_SLOT, run_id: str = "run-previous-0001"
) -> str:
    """One already-admitted previous occurrence, with its run row in 0018."""
    seed_run(holder, run_id=run_id, final_status="running")
    previous = occurrence_row(holder, slot)
    previous_id = previous["occurrence_id"]
    with m18.guarded(holder):
        m18._insert(holder, OCCURRENCES, previous)
    with m18.guarded(holder):
        holder.connection.execute(
            f"UPDATE {OCCURRENCES} SET state = 'admitted', run_id = ?, "
            "admitted_at_us = ? WHERE occurrence_id = ?",
            (run_id, slot + 1, previous_id),
        )
    return previous_id


# --- the migration ---------------------------------------------------------------------


def test_0098_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == 105]
    assert [m.name for m in found] == ["0105_chat_scheduled_occurrences.sql"]
    assert applied_migrations(owned.connection)[105] == found[0].checksum


def test_the_occurrence_table_carries_no_location_or_credential_columns(
    owned: m1.Owned,
) -> None:
    names = {
        str(row[1])
        for row in owned.connection.execute(f"PRAGMA table_info({OCCURRENCES})").fetchall()
    }
    for forbidden in ("path", "url", "uri", "credential", "provider", "token"):
        assert all(forbidden not in name for name in names), (forbidden, names)


def test_the_occurrence_row_is_append_only(owned: m1.Owned) -> None:
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, occurrence_row(owned))
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only; DELETE is never permitted"),
        m18.guarded(owned),
    ):
        owned.connection.execute(f"DELETE FROM {OCCURRENCES}")
    assert count(owned, OCCURRENCES) == 1


def test_a_committed_occurrence_is_frozen(owned: m1.Owned) -> None:
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, occurrence_row(owned))
    with (
        pytest.raises(sqlite3.IntegrityError, match="identity and schedule are never rewritten"),
        m18.guarded(owned),
    ):
        owned.connection.execute(f"UPDATE {OCCURRENCES} SET scheduled_for_us = scheduled_for_us + 1")
    assert count(owned, OCCURRENCES) == 1


def test_a_missed_occurrence_is_never_admitted_late(owned: m1.Owned) -> None:
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, occurrence_row(owned))
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="never admitted late; it is skipped"
        ),
        m18.guarded(owned),
    ):
        owned.connection.execute(
            f"UPDATE {OCCURRENCES} SET state = 'admitted', run_id = ?, "
            "admitted_at_us = ?",
            ("run-late-0001", DST_SLOT + summary.OCCURRENCE_WINDOW_US + 1),
        )


def test_admission_must_lie_inside_the_occurrence_window(owned: m1.Owned) -> None:
    seed_run(owned, run_id="run-admission-0001", final_status="running")
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, occurrence_row(owned))
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="never admitted before its scheduled instant"
        ),
        m18.guarded(owned),
    ):
        owned.connection.execute(
            f"UPDATE {OCCURRENCES} SET state = 'admitted', run_id = ?, "
            "admitted_at_us = ?",
            ("run-admission-0001", DST_SLOT - 1),
        )
    assert (
        owned.connection.execute(f"SELECT state FROM {OCCURRENCES}").fetchone()[0]
        == "pending"
    )
    with m18.guarded(owned):
        owned.connection.execute(
            f"UPDATE {OCCURRENCES} SET state = 'admitted', run_id = ?, "
            "admitted_at_us = ?",
            ("run-admission-0001", DST_SLOT + 3_600_000_000),
        )
    assert (
        owned.connection.execute(
            f"SELECT state, run_id FROM {OCCURRENCES}"
        ).fetchone()
        == ("admitted", "run-admission-0001")
    )


def test_the_rolling_24_hour_budget_is_enforced_at_the_schema(owned: m1.Owned) -> None:
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, occurrence_row(owned))
    within = {
        **occurrence_row(owned, DST_SLOT),
        "occurrence_id": "occ-" + "a" * 64,
        "scheduled_for_us": DST_SLOT + 12 * 3_600_000_000,
    }
    with (
        pytest.raises(sqlite3.IntegrityError, match="at most one scheduled occurrence per rolling 24 hours"),
        m18.guarded(owned),
    ):
        m18._insert(owned, OCCURRENCES, within)
    assert count(owned, OCCURRENCES) == 1


# --- the schedule ----------------------------------------------------------------------


def test_the_occurrence_id_is_deterministic_per_workspace_and_slot() -> None:
    first = summary.scheduled_slot_for(WORKSPACE_ID, DST_SLOT)
    assert first.occurrence_id.startswith("occ-") and len(first.occurrence_id) == 68
    assert summary.scheduled_slot_for(WORKSPACE_ID, DST_SLOT) == first
    other = summary.scheduled_slot_for("ws:other", DST_SLOT)
    assert other.occurrence_id != first.occurrence_id
    with pytest.raises(summary.SummaryRefused, match="^invalid_schedule_slot$"):
        summary.scheduled_slot_for(WORKSPACE_ID, DST_SLOT + 1)


def test_the_schedule_keeps_monday_0900_sydney_across_dst() -> None:
    # Summer (AEDT, UTC+11): Monday 9 Nov 2026 09:00 == 2026-11-08T22:00Z.
    assert summary.next_scheduled_slot(WORKSPACE_ID, DST_SLOT - 1).scheduled_for_us == DST_SLOT
    # Winter (AEST, UTC+10): Monday 6 Apr 2026 09:00 == 2026-04-05T23:00Z.
    assert summary.next_scheduled_slot(WORKSPACE_ID, AEST_SLOT - 1).scheduled_for_us == AEST_SLOT
    assert summary.next_scheduled_slot(WORKSPACE_ID, AEST_SLOT) == summary.scheduled_slot_for(
        WORKSPACE_ID, AEST_SLOT
    )
    # A Sunday maps forward to the next Monday; a Monday just after 09:00 maps back.
    sunday = DST_SLOT - 24 * 3_600_000_000
    assert summary.next_scheduled_slot(WORKSPACE_ID, sunday).scheduled_for_us == DST_SLOT
    assert summary.latest_scheduled_slot(WORKSPACE_ID, DST_SLOT + 1).scheduled_for_us == DST_SLOT
    assert summary.latest_scheduled_slot(WORKSPACE_ID, DST_SLOT - 1).scheduled_for_us == slot_us(
        2026, 11, 2
    )


def test_the_b2_pilot_ceilings_are_carried_unchanged() -> None:
    assert summary.B2_EXECUTION_WINDOW_MS == 300_000
    assert summary.B2_GENERATION_ATTEMPTS == 8
    assert summary.B2_GENERATED_CONTENT_BYTES == 262_144
    assert summary.B2_PROVIDER_TOKENS == 65_536
    assert summary.B2_WORKSPACE_EXECUTION_SLOTS == 1
    assert summary.activation_ready() is False
    assert summary.activation_ready(b2_step6_enforced=True, d15_profile_supported=True)


# --- disabled by default ---------------------------------------------------------------


def test_the_composition_is_a_no_op_without_its_ports(owned: m1.Owned) -> None:
    outcome = run(owned, admission=None, summariser=None, writer=None)
    assert (outcome.state, outcome.refusal) == ("disabled", "disabled")
    assert count(owned, OCCURRENCES) == 0
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


def test_the_activation_gates_are_required(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    outcome = run(
        owned, admission=admission, summariser=summariser, writer=writer, gates=False
    )
    assert (outcome.state, outcome.refusal) == ("disabled", "activation_gate")
    assert count(owned, OCCURRENCES) == 0


# --- the happy path and replay ---------------------------------------------------------


def test_one_occurrence_produces_one_private_summary_artifact(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert outcome.state == "admitted"
    assert outcome.run_id == admission.run_id
    assert outcome.reference_id == summary.scheduled_slot_for(
        WORKSPACE_ID, DST_SLOT
    ).occurrence_id
    assert (outcome.reference_state, outcome.words) == ("ready", 3)
    assert outcome.refusal is None
    assert admission.calls == 1
    assert summariser.seen_run_ids == ("run-completed-0001",)
    reference = artifact.read_artifact_reference(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        reference_id=outcome.reference_id,
        viewer_id=VIEWER,
    )
    # `words` is a generating-only measured fact: the committed view omits it.
    assert (reference.state, reference.revision, reference.words) == ("ready", 1, None)
    assert outcome.words == 3
    assert reference.title == "Weekly activity summary"
    assert reference.meta == "text/markdown · 17 B"
    assert outcome.meta == "text/markdown · 17 B"
    assert count(owned, OCCURRENCES) == 1
    assert count(owned, ARTIFACTS) == 1


def test_the_composition_meta_uses_the_frozen_d2_format(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned, text="x" * 1024)
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert outcome.meta == "text/markdown · 1024 B"
    reference = artifact.read_artifact_reference(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        reference_id=outcome.reference_id,
        viewer_id=VIEWER,
    )
    assert reference.meta == outcome.meta
    # The composition path uses the one shared Core formatter, not its own formatting.
    assert outcome.meta == artifact.format_artifact_meta("text/markdown", 1024)


def test_a_replay_resolves_to_the_same_run_and_artifact(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    first = run(owned, admission=admission, summariser=summariser, writer=writer)
    second = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert (second.run_id, second.reference_id) == (first.run_id, first.reference_id)
    assert (second.reference_state, second.revision) == ("ready", 1)
    assert admission.calls == 1
    assert summariser.calls == 1
    assert writer.calls == 1
    assert count(owned, ARTIFACTS) == 1
    assert count(owned, REFERENCES) == 1


def test_a_declared_none_step_title_reaches_the_empty_title_path(
    owned: m1.Owned,
) -> None:
    admission, summariser, writer = ready_fixture(owned)
    admission.step_title = None
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert outcome.reference_state == "ready"
    assert (
        artifact.read_artifact_reference(
            owned.connection,
            workspace_id=WORKSPACE_ID,
            reference_id=outcome.reference_id,
            viewer_id=VIEWER,
        ).title
        == ""
    )


# --- zero catch-up and the rolling budget ----------------------------------------------


def test_a_missed_occurrence_is_skipped_and_never_run(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    missed_slot = DST_SLOT
    now = missed_slot + summary.OCCURRENCE_WINDOW_US + 3_600_000_000
    outcome = run(
        owned,
        now_us=now,
        scheduled_for_us=missed_slot,
        admission=admission,
        summariser=summariser,
        writer=writer,
    )
    assert (outcome.state, outcome.refusal) == ("skipped", "catch_up_refused")
    assert admission.calls == 0
    assert count(owned, OCCURRENCES) == 1
    assert count(owned, ARTIFACTS) == 0
    replay = run(
        owned,
        now_us=now + 3_600_000_000,
        scheduled_for_us=missed_slot,
        admission=admission,
        summariser=summariser,
        writer=writer,
    )
    assert replay.state == "skipped"
    assert admission.calls == 0


def test_a_second_occurrence_inside_the_rolling_window_is_refused(
    owned: m1.Owned,
) -> None:
    # A recorded occurrence inside 24 hours of the next valid slot (the weekly schedule
    # cannot produce one; the record is written raw to exercise the budget guard).
    inside = {
        **occurrence_row(owned),
        "occurrence_id": "occ-" + "b" * 64,
        "scheduled_for_us": DST_SLOT + 12 * 3_600_000_000,
        "created_at_us": DST_SLOT + 12 * 3_600_000_000,
    }
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, inside)
    seed_run(owned, run_id="run-completed-0001")
    with pytest.raises(summary.SummaryRefused, match="occurrence_in_rolling_window"):
        run(
            owned,
            admission=FakeAdmission(owned),
            summariser=FakeSummariser(),
            writer=FakeWriter(owned),
        )
    assert count(owned, OCCURRENCES) == 1


# --- previous-occurrence overlap and idempotent admission -------------------------------


@pytest.mark.parametrize(
    "exposure",
    [
        pytest.param("active", id="pending_or_in_progress"),
        pytest.param("unresolved", id="uncertain_or_delivery_uncertain"),
        pytest.param("not_found", id="admitted_but_no_run_crash"),
    ],
)
def test_a_previous_unsettled_run_defers_dispatch(
    owned: m1.Owned, exposure: str
) -> None:
    seed_previous_admitted(owned)
    admission, summariser, writer = ready_fixture(owned)
    state = FakeRunState(exposures={"run-previous-0001": exposure})
    with pytest.raises(summary.SummaryRefused, match="automation_concurrency"):
        run(
            owned,
            admission=admission,
            summariser=summariser,
            writer=writer,
            previous_run_state=state,
        )
    assert admission.calls == 0
    # Only the previous occurrence exists: the deferred occurrence is not recorded as
    # skipped, because no durable dead-letter reason can be stored yet.
    assert count(owned, OCCURRENCES) == 1
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


def test_a_crashed_previous_occurrence_with_its_run_defers(owned: m1.Owned) -> None:
    previous = occurrence_row(owned, PREVIOUS_SLOT)
    previous_id = previous["occurrence_id"]
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, previous)
    seed_run(owned, run_id="run-previous-0001", final_status="running")
    admission, summariser, writer = ready_fixture(owned)
    state = FakeRunState(
        existing={previous_id: "run-previous-0001"},
        exposures={"run-previous-0001": "active"},
    )
    with pytest.raises(summary.SummaryRefused, match="automation_concurrency"):
        run(
            owned,
            admission=admission,
            summariser=summariser,
            writer=writer,
            previous_run_state=state,
        )
    assert admission.calls == 0
    assert state.find_calls == 1
    assert count(owned, OCCURRENCES) == 1


def test_a_pending_previous_occurrence_proved_to_have_no_run_proceeds(
    owned: m1.Owned,
) -> None:
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, occurrence_row(owned, PREVIOUS_SLOT))
    admission, summariser, writer = ready_fixture(owned)
    state = FakeRunState()
    outcome = run(
        owned,
        admission=admission,
        summariser=summariser,
        writer=writer,
        previous_run_state=state,
    )
    assert outcome.reference_state == "ready"
    assert state.find_calls == 1
    assert admission.calls == 1
    assert count(owned, ARTIFACTS) == 1


def test_a_conclusively_ended_previous_run_allows_dispatch(owned: m1.Owned) -> None:
    seed_previous_admitted(owned)
    admission, summariser, writer = ready_fixture(owned)
    state = FakeRunState(exposures={"run-previous-0001": "ended"})
    outcome = run(
        owned,
        admission=admission,
        summariser=summariser,
        writer=writer,
        previous_run_state=state,
    )
    assert outcome.reference_state == "ready"
    assert admission.calls == 1


def test_dispatch_fails_closed_without_the_run_state_port(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    with pytest.raises(summary.SummaryRefused, match="automation_concurrency"):
        summary.run_summary_occurrence(
            owned.connection,
            owned.identity,
            workspace_id=WORKSPACE_ID,
            fencing_generation=owned.generation,
            viewer_id=VIEWER,
            now_us=NOW,
            run_admission=admission,
            summariser=summariser,
            artifact_writer=writer,
            previous_run_state=None,
            b2_step6_enforced=True,
            d15_profile_supported=True,
            scheduled_for_us=DST_SLOT,
        )
    assert admission.calls == 0
    assert count(owned, OCCURRENCES) == 0


def test_crash_after_admission_recovers_the_existing_run(owned: m1.Owned) -> None:
    seed_run(owned, run_id="run-completed-0001")
    current = occurrence_row(owned)
    occurrence_id = current["occurrence_id"]
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, current)
    # The run the admission port had already created before the composition crashed.
    seeder = FakeAdmission(
        owned,
        run_id="run-recovered-0001",
        run_step_id="step-recovered-0001",
    )
    seeder.admit(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        occurrence_id=occurrence_id,
        scheduled_for_us=DST_SLOT,
    )
    recovered = summary.SummaryAdmission(
        run_id="run-recovered-0001",
        run_step_id="step-recovered-0001",
        step_title="Weekly activity summary",
    )
    admission = FakeAdmission(owned, existing=recovered)
    writer = FakeWriter(owned)
    outcome = run(
        owned,
        admission=admission,
        summariser=FakeSummariser(),
        writer=writer,
    )
    assert (outcome.state, outcome.run_id) == ("admitted", "run-recovered-0001")
    assert outcome.reference_state == "ready"
    assert admission.calls == 0
    assert admission.find_calls == 1
    assert count(owned, ARTIFACTS) == 1
    assert (
        owned.connection.execute(
            f"SELECT state, run_id FROM {OCCURRENCES} WHERE occurrence_id = ?",
            (occurrence_id,),
        ).fetchone()
        == ("admitted", "run-recovered-0001")
    )


def test_a_recovered_empty_step_title_is_a_bounded_refusal(owned: m1.Owned) -> None:
    seed_run(owned, run_id="run-completed-0001")
    current = occurrence_row(owned)
    occurrence_id = current["occurrence_id"]
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, current)
    seeder = FakeAdmission(
        owned, run_id="run-recovered-0001", run_step_id="step-recovered-0001"
    )
    seeder.admit(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        occurrence_id=occurrence_id,
        scheduled_for_us=DST_SLOT,
    )
    admission = FakeAdmission(
        owned,
        existing=summary.SummaryAdmission(
            run_id="run-recovered-0001",
            run_step_id="step-recovered-0001",
            step_title="",
        ),
    )
    with pytest.raises(summary.SummaryRefused, match="step_title_unavailable"):
        run(
            owned,
            admission=admission,
            summariser=FakeSummariser(),
            writer=FakeWriter(owned),
        )
    assert admission.calls == 0
    assert admission.find_calls == 1
    assert (
        owned.connection.execute(
            f"SELECT state, run_id, admitted_at_us FROM {OCCURRENCES} "
            "WHERE occurrence_id = ?",
            (occurrence_id,),
        ).fetchone()
        == ("pending", None, None)
    )
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


def test_duplicate_invoke_returns_the_same_run_and_artifact(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    first = run(owned, admission=admission, summariser=summariser, writer=writer)
    second = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert (second.run_id, second.reference_id) == (first.run_id, first.reference_id)
    assert second.revision == 1
    assert admission.calls == 1
    assert admission.find_calls == 1
    assert writer.calls == 1
    assert count(owned, ARTIFACTS) == 1
    assert count(owned, REFERENCES) == 1


def test_conflicting_run_ids_are_a_bounded_refusal(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    admission.conflict = True
    with pytest.raises(summary.SummaryRefused, match="admission_conflict"):
        run(owned, admission=admission, summariser=summariser, writer=writer)
    assert admission.calls == 0
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0
    assert (
        owned.connection.execute(f"SELECT state FROM {OCCURRENCES}").fetchone()[0]
        == "pending"
    )


def test_unprovable_admission_is_a_bounded_refusal(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    admission.unprovable = True
    with pytest.raises(summary.SummaryRefused, match="admission_unprovable"):
        run(owned, admission=admission, summariser=summariser, writer=writer)
    assert admission.calls == 0
    assert count(owned, ARTIFACTS) == 0
    assert (
        owned.connection.execute(f"SELECT state FROM {OCCURRENCES}").fetchone()[0]
        == "pending"
    )


def test_an_aborted_recovery_mark_leaves_the_occurrence_pending(
    owned: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_run(owned, run_id="run-completed-0001")
    current = occurrence_row(owned)
    occurrence_id = current["occurrence_id"]
    with m18.guarded(owned):
        m18._insert(owned, OCCURRENCES, current)
    seeder = FakeAdmission(
        owned, run_id="run-recovered-0001", run_step_id="step-recovered-0001"
    )
    seeder.admit(
        owned.connection,
        workspace_id=WORKSPACE_ID,
        occurrence_id=occurrence_id,
        scheduled_for_us=DST_SLOT,
    )
    admission = FakeAdmission(
        owned,
        existing=summary.SummaryAdmission(
            run_id="run-recovered-0001",
            run_step_id="step-recovered-0001",
            step_title="Weekly activity summary",
        ),
    )

    def boom() -> None:
        raise Injected("before commit")

    l2a.hook_before_commit(monkeypatch, boom)
    with pytest.raises(Injected):
        run(owned, admission=admission, summariser=FakeSummariser(), writer=FakeWriter(owned))
    monkeypatch.undo()
    assert (
        owned.connection.execute(
            f"SELECT state, run_id FROM {OCCURRENCES} WHERE occurrence_id = ?",
            (occurrence_id,),
        ).fetchone()
        == ("pending", None)
    )
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


# --- read scope ------------------------------------------------------------------------


def test_the_read_scope_is_completed_visible_workflow_runs_only(owned: m1.Owned) -> None:
    seed_run(owned, run_id="run-succeeded", final_status="succeeded")
    seed_run(owned, run_id="run-partial", final_status="partially_completed")
    seed_run(owned, run_id="run-running", final_status="running")
    seed_run(owned, run_id="run-failed", final_status="failed")
    seed_run(
        owned,
        run_id="run-agent-component",
        definition_kind="agent_component",
        final_status="succeeded",
    )
    assert summary.read_visible_completed_runs(
        owned.connection, workspace_id=WORKSPACE_ID, viewer_id=VIEWER
    ) == ("run-partial", "run-succeeded")
    with pytest.raises(summary.SummaryRefused, match="unauthorised"):
        summary.read_visible_completed_runs(
            owned.connection, workspace_id=WORKSPACE_ID, viewer_id="someone-else"
        )


def test_empty_activity_window_is_terminal_with_no_effect(owned: m1.Owned) -> None:
    """D1: a successful authorised query over zero Runs is terminal and effect-free."""
    admission = FakeAdmission(owned)
    summariser = FakeSummariser()
    writer = FakeWriter(owned)
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert (outcome.state, outcome.refusal) == ("skipped", "empty_activity_window")
    assert outcome.run_id is None
    assert outcome.reference_id is None
    # No admission, no provider call, no custody write and no content.
    assert admission.calls == 0
    assert summariser.calls == 0
    assert writer.calls == 0
    assert count(owned, OCCURRENCES) == 1
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0
    row = owned.connection.execute(
        f"SELECT state, run_id, admitted_at_us, settled_at_us FROM {OCCURRENCES}"
    ).fetchone()
    assert row == ("skipped", None, None, NOW)


def test_a_retry_after_empty_window_returns_the_same_terminal_result(
    owned: m1.Owned,
) -> None:
    admission = FakeAdmission(owned)
    summariser = FakeSummariser()
    writer = FakeWriter(owned)
    first = run(owned, admission=admission, summariser=summariser, writer=writer)
    second = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert second == first
    assert (second.state, second.refusal) == ("skipped", "empty_activity_window")
    assert admission.calls == 0
    assert summariser.calls == 0
    assert writer.calls == 0
    assert count(owned, OCCURRENCES) == 1
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(StorageError("the run query was incomplete"), id="incomplete"),
        pytest.param(RuntimeError("the run query failed"), id="failed"),
    ],
)
def test_a_failed_or_incomplete_query_cannot_establish_empty(
    owned: m1.Owned, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def fail_query(*args: object, **kwargs: object) -> tuple[str, ...]:
        raise error

    # The real windowed query, failing on a run it has to read.
    seed_run(owned, run_id="run-completed-0001")
    monkeypatch.setattr(summary.windows, "read_run", fail_query)
    admission = FakeAdmission(owned)
    summariser = FakeSummariser()
    writer = FakeWriter(owned)
    with pytest.raises(summary.SummaryRefused, match="read_scope_unavailable"):
        run(owned, admission=admission, summariser=summariser, writer=writer)
    assert admission.calls == 0
    assert summariser.calls == 0
    assert writer.calls == 0
    row = owned.connection.execute(
        f"SELECT state, run_id, settled_at_us FROM {OCCURRENCES}"
    ).fetchone()
    assert row[0] == "failed"
    assert row[1] is None
    assert row[2] == NOW
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


def test_an_unauthorised_query_cannot_establish_empty(owned: m1.Owned) -> None:
    admission = FakeAdmission(owned)
    summariser = FakeSummariser()
    writer = FakeWriter(owned)
    with pytest.raises(summary.SummaryRefused, match="unauthorised"):
        run(
            owned,
            admission=admission,
            summariser=summariser,
            writer=writer,
            viewer="someone-else",
        )
    assert admission.calls == 0
    assert summariser.calls == 0
    assert writer.calls == 0
    row = owned.connection.execute(
        f"SELECT state, run_id, settled_at_us FROM {OCCURRENCES}"
    ).fetchone()
    assert row == ("pending", None, None)
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


def test_an_unauthorised_viewer_creates_no_artifact(owned: m1.Owned) -> None:
    seed_run(owned, run_id="run-completed-0001")
    admission = FakeAdmission(owned)
    summariser = FakeSummariser()
    writer = FakeWriter(owned)
    with pytest.raises(summary.SummaryRefused, match="unauthorised"):
        run(
            owned,
            admission=admission,
            summariser=summariser,
            writer=writer,
            viewer="someone-else",
        )
    assert admission.calls == 0
    assert count(owned, ARTIFACTS) == 0


# --- failure, cancellation and no fabricated success -----------------------------------


def test_a_summariser_failure_records_a_failed_reference_with_no_row(
    owned: m1.Owned,
) -> None:
    admission, summariser, writer = ready_fixture(owned)
    summariser.raises = summary.SummarySourceFailed("model unavailable")
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert (outcome.state, outcome.reference_state) == ("admitted", "failed")
    assert outcome.words is None
    assert outcome.meta == ""  # no content: the existing unavailable path
    assert outcome.refusal == "summariser_failed"
    assert count(owned, ARTIFACTS) == 0
    replay = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert replay.reference_state == "failed"
    assert admission.calls == 1


def test_a_summariser_cancellation_records_a_cancelled_reference(
    owned: m1.Owned,
) -> None:
    admission, summariser, writer = ready_fixture(owned)
    summariser.raises = summary.SummarySourceCancelled("owner cancelled")
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert (outcome.state, outcome.reference_state) == ("admitted", "cancelled")
    assert outcome.refusal == "summariser_cancelled"
    assert count(owned, ARTIFACTS) == 0


def test_an_empty_summary_is_not_a_success(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned, text="   \n  ")
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert (outcome.reference_state, outcome.refusal) == ("failed", "empty_summary")
    assert count(owned, ARTIFACTS) == 0


def test_a_custody_writer_failure_leaves_no_artifact(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    writer.failed = True
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    assert (outcome.reference_state, outcome.refusal) == ("failed", "artifact_write_failed")
    assert count(owned, ARTIFACTS) == 0


def test_a_run_admission_failure_settles_the_occurrence_failed(owned: m1.Owned) -> None:
    seed_run(owned, run_id="run-completed-0001")
    admission = FakeAdmission(owned, failed=True)
    with pytest.raises(summary.SummaryRefused, match="run_admission_failed"):
        run(owned, admission=admission, summariser=FakeSummariser(), writer=FakeWriter(owned))
    assert count(owned, OCCURRENCES) == 1
    assert count(owned, ARTIFACTS) == 0
    assert count(owned, REFERENCES) == 0


class Injected(Exception):
    """A failure inside the occurrence write transaction."""


def test_an_aborted_occurrence_write_leaves_nothing(
    owned: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_run(owned, run_id="run-completed-0001")
    admission = FakeAdmission(owned)
    summariser = FakeSummariser()
    writer = FakeWriter(owned)

    def boom() -> None:
        raise Injected("before commit")

    l2a.hook_before_commit(monkeypatch, boom)
    with pytest.raises(Injected):
        run(owned, admission=admission, summariser=summariser, writer=writer)
    monkeypatch.undo()
    assert count(owned, OCCURRENCES) == 0
    assert count(owned, ARTIFACTS) == 0


def test_words_are_measured_from_the_produced_text() -> None:
    assert summary.measure_words("Alpha beta gamma.") == 3
    assert summary.measure_words("one\ntwo\tthree four") == 4
    assert summary.measure_words("") == 0


# --- disabled/wiring checks ------------------------------------------------------------


#: The disabled producer family, with its first-publication boundary. Members may import
#: the composition and each other; nothing outside may import any of them, so none of it
#: is wired.
DISABLED_SUMMARY_FAMILY = frozenset(
    {
        "chat_summary_artifact",
        "chat_workspace_activity_summary",
        "summary_execution_budget",
        "summary_producer_driver",
        "summary_reporting_window",
        "summary_release",
        "summary_runtime_worker",
        "summary_stop_settlement",
        "summary_text",
        "workspace_summary_workflow",
    }
)


def imported_names(source: str) -> Iterator[str]:
    """Every part of every dotted name the module's import statements bind."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or "", *(alias.name for alias in node.names)]
        else:
            continue
        for name in names:
            yield from name.split(".")


def test_the_composition_is_not_registered_or_wired() -> None:
    root = Path(__file__).resolve().parents[5]
    source_root = root / "packages/omnivia-core-runtime/src"
    outside = {
        path: path.read_text(encoding="utf-8")
        for path in source_root.rglob("*.py")
        if path.stem not in DISABLED_SUMMARY_FAMILY
    }
    hits = [
        path
        for path, source in outside.items()
        if "chat_workspace_activity_summary" in source
        or DISABLED_SUMMARY_FAMILY.intersection(imported_names(source))
    ]
    # The App-Release first-publication composition seam (owner disposition of 27
    # November) is the sanctioned exception: main.py imports exactly the two
    # delivery-boundary names and nothing else of the family, hands the host-supplied
    # carrier into the wrapper, and must never enable it itself -- the owner's
    # activation decision lives in the carrier's `enabled` field, so a literal
    # `enabled=True` in the wiring is the drift this guard exists to catch.
    composition = source_root / "omnivia_core_runtime/service/main.py"
    if composition in hits:
        composition_names = frozenset(imported_names(composition.read_text(encoding="utf-8")))
        assert composition_names & DISABLED_SUMMARY_FAMILY == {
            "summary_release"
        }, composition_names & DISABLED_SUMMARY_FAMILY
        wiring_source = composition.read_text(encoding="utf-8")
        # No family member's name (producer, driver, worker, artifact, workflow)
        # may reach the composition beyond the two boundary classes above.
        assert "chat_workspace_activity_summary" not in wiring_source
        # And the composition must never activate the first publication itself --
        # the owner's activation decision lives in the carrier's `enabled` field.
        # Proven on the syntax tree, not by substring: main.py's own comment
        # legitimately names `enabled=True` when describing the boundary.
        import ast as _ast

        wiring_ast = _ast.parse(wiring_source)
        wiring_function = next(
            node
            for node in wiring_ast.body
            if isinstance(node, _ast.FunctionDef)
            and node.name == "_build_production_application_surface"
        )
        for call in (n for n in ast.walk(wiring_function) if isinstance(n, ast.Call)):
            for keyword in call.keywords:
                if keyword.arg == "enabled" and isinstance(keyword.value, ast.Constant):
                    assert keyword.value.value is not True, (
                        "the composition must not activate the first publication itself"
                    )
        hits = [path for path in hits if path != composition]
    assert hits == []
    registry = source_root / "omnivia_core_runtime/service/chat_part_registry.py"
    registry_source = registry.read_text(encoding="utf-8")
    assert "PART_REGISTRY_VERSION: Final = 6" in registry_source
    module_source = (
        source_root / "omnivia_core_runtime/service/chat_workspace_activity_summary.py"
    ).read_text(encoding="utf-8")
    for forbidden in ("import requests", "import httpx", "import urllib", "import socket"):
        assert forbidden not in module_source


def test_a_reopen_read_resolves_the_committed_artifact(owned: m1.Owned) -> None:
    admission, summariser, writer = ready_fixture(owned)
    outcome = run(owned, admission=admission, summariser=summariser, writer=writer)
    owned.connection.close()
    with closing(open_database(owned.path, OpenMode.READ_ONLY)) as reopened:
        read = artifact.read_artifact_reference(
            reopened,
            workspace_id=WORKSPACE_ID,
            reference_id=outcome.reference_id,
            viewer_id=VIEWER,
        )
        assert read.state == "ready"
