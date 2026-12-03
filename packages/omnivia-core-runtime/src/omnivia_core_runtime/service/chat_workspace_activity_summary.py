"""The Workspace Activity Summary producer composition (R151 Q3/P0.9, Q8/P0.4).

This is the **Core composition only, disabled by default**: nothing here is wired to a
route, an IPC channel, a command, a Chat part registry entry, a producer registration, a
scheduler or an activation flag. It adds no Chat wire type, no `PART_REGISTRY_VERSION`
bump, no Platform change and no provider call; its only callers are its tests until the
later B2 producer-first change supplies the real Run step, custody writer and summariser.

**What it composes.** One occurrence of the frozen schedule (Monday 09:00
`Australia/Sydney`, owner resolution Q3) is one recorded `chat_scheduled_occurrences` row
and at most one private summary artifact:

1. the occurrence is recorded from the schedule, with zero automatic catch-up -- a missed
   window is recorded `skipped` and never run later;
2. the schedule packet's previous-occurrence Overlap/N5 rule is applied first: an injected
   run-state port reports the immediately preceding occurrence's exposure, and a run that
   is still active or whose outcome is unresolved defers this occurrence with the bounded
   `automation_concurrency` outcome. The occurrence stays `pending` rather than being
   mislabelled `skipped`, because no durable dead-letter reason exists in 0098 yet; that
   durable reason belongs to the real dispatcher/B2 and may need a later migration;
3. the occurrence's reporting window is frozen (0099, :mod:`summary_reporting_window`)
   before any source query or admission: from the cutoff of the last successfully
   produced summary (or the beginning of workspace history) to this occurrence's
   scheduled instant. A replay reuses the stored window unchanged; a predecessor that
   cannot be proved refuses `reporting_window_unprovable` and leaves the occurrence
   pending. The read scope is then only completed (`succeeded`/`partially_completed`)
   Workflow Runs visible to the initiating user in that Workspace that finished inside
   that window, rechecked here, with no other data source;
4. a run-admission port admits the occurrence's B2 step (a port only; no real B2 wiring).
   The boundary is idempotent per deterministic occurrence id: a pending occurrence whose
   port reports an existing run (a crash after admission) adopts that run and proceeds, so
   no second run is created; conflicting or unprovable port answers are bounded refusals
   that leave the pending occurrence uncorrupted;
5. a summariser port produces the summary text (a port only; this module never calls a
   provider and makes no network request). It is a **legacy test seam**: it is handed only
   the window-filtered Run ids, not the window or the rows, so this composition makes no
   claim that its text is the deterministic owner-format summary. Only the B2 producer
   driver/worker path (`summary_producer_driver`, `summary_text.summarise_rows`) formats
   the frozen window's rows. Every returned meta is the owner-frozen D2 string from the
   foundation's one `format_artifact_meta` formatter -- never a second Core-side
   formatting;
6. the produced text is written as the one 0019 artifact row through an artifact-writer
   port (custody remains open; the port is not implemented here);
7. the 0097 reference declares the revision with the named step's authoritative title and
   the measured word count, then completes to `ready`. Summariser failure or cancellation
   records a `failed`/`cancelled` reference with no 0019 row; no content, title, word
   count or success is fabricated.

**Revision and replay.** The artifact reference id is the deterministic occurrence id, so
a replay of the same occurrence resolves to the same stored run and artifact -- the
foundation's own same-binding replay refuses a second revision and the occurrence's one
run is enforced by `UNIQUE (workspace_id, run_id)`. A missed occurrence is terminal
`skipped`; it is never admitted by a later pass.

**Read scope and authority.** The Core runtime in this base has one recognised principal
per Workspace -- the configured Personal-mode local owner -- so visibility is re-proved on
every call with `local_owner_label_grant` and Run records are filtered to Workflow Runs
whose current status is completed. A future authenticated multi-principal authority
replaces that one check, not the refusal shape.

**Owner decision D1 (11 November 2026).** A successful authorised read-scope query that
finds zero completed visible Workflow Runs is a terminal outcome: the occurrence is
recorded `skipped` (the only terminal 0098 state meaning no run and no content), settled
inside its occurrence window, and nothing else is created — no 0097 reference, no 0019
artifact row, no summary text, no provider call, no execution slot. The occurrence table
has no durable reason column, so a replay derives the empty-window meaning from the
stored instants (settled inside the window vs a missed occurrence settled outside it); a
future dispatcher that adds another `skipped` source needs that reason column. A failed,
incomplete or unauthorised read-scope query is never classified as empty: unauthorised
stays the existing bounded refusal and a failed/incomplete query is a bounded failure.

**Activation.** The producer is off by default and refuses with `activation_gate` unless
B2 step 6 (enforced budget) and D15 (supported execution profile) are both present. The
five frozen B2 pilot ceilings are carried unchanged from the 4 November resolution
(300,000 ms execution window, 8 generation attempts, 262,144 bytes generated content,
65,536 provider tokens, 1 Workspace execution slot) and are not re-invented here; a
scheduled run needs its own accepted profile (O5), so these pilot values are documented
carried limits, not a claim that scheduling is qualified.

Residuals owned outside this module:

- real B2 step admission and run driver (including the producing step's own terminal write),
  artifact custody/byte writer, the provider summariser, producer-first registration and
  decoder parity, empty-window presentation/parity (D1 is accepted and its Core terminal
  no-effect outcome is implemented below; the UI parity evidence is still owed),
  title-emptiness parity with the display/wire, and live evidence;
- multi-transaction crash and idempotent admission: the occurrence row, run admission, the
  reference declaration and the 0019 row are separate fenced transactions, so a crash after
  admission can leave the occurrence `pending` and a retry re-asks the admission port. That
  port must be idempotent for the deterministic occurrence id, which is what the later B2
  composition must guarantee;
- the Overlap/N5 rule is implemented as a deferral with the bounded `automation_concurrency`
  outcome and a `pending` occurrence, not as a durable dead-letter: 0098 has no reason
  column, so the durable reason (and any operator-visible dead-letter) belongs to the real
  dispatcher/B2 and would need a later migration before it can be claimed;
- a crash *inside* the artifact effect (after the custody writer wrote the 0019 row but
  before the reference completed) is not recovered here beyond idempotent reference
  declaration; the custody writer port must be write-idempotent for the deterministic
  artifact identity, which the later B2/custody contract must guarantee.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol
from zoneinfo import ZoneInfo

from omnivia_core.contracts.v1 import (
    RUN_STATUS_PARTIALLY_COMPLETED,
    RUN_STATUS_SUCCEEDED,
)
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service import chat_artifact_reference as artifact
from omnivia_core_runtime.service import summary_reporting_window as windows
from omnivia_core_runtime.storage.agent_runtime import read_run, runtime_writer
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.retrieval import local_owner_label_grant

# --- the frozen schedule facts (owner resolution Q3, 11 November 2026) -----------------

AGENT_ID: Final = "workspace-activity-summary"
TIME_ZONE: Final = "Australia/Sydney"
SCHEDULE_LABEL: Final = "MON 09:00"

#: One rolling occurrence budget: two occurrences of this agent are at least this far
#: apart, and an admission later than this window is a missed occurrence, not a catch-up.
OCCURRENCE_WINDOW_US: Final = 86_400_000_000

#: The five frozen B2 pilot ceilings (4 November 2026 resolution section 5). Carried
#: unchanged, not re-invented; a scheduled run additionally needs its own accepted O5
#: profile, so these are documentation of the carried values, not an activation claim.
B2_EXECUTION_WINDOW_MS: Final = 300_000
B2_GENERATION_ATTEMPTS: Final = 8
B2_GENERATED_CONTENT_BYTES: Final = 262_144
B2_PROVIDER_TOKENS: Final = 65_536
B2_WORKSPACE_EXECUTION_SLOTS: Final = 1

#: The two activation gates a real producer needs before any call. Both absent => off.
ACTIVATION_GATES: Final = ("b2_step6_enforced", "d15_profile_supported")

OCCURRENCE_STATES: Final = ("pending", "admitted", "skipped", "failed", "cancelled")
OCCURRENCE_TERMINAL_STATES: Final = ("skipped", "failed", "cancelled")

#: Every bounded result this composition can return or refuse with; each is a value, never
#: a success claim and never a card state.
SUMMARY_REFUSALS: Final = (
    "disabled",
    "activation_gate",
    "invalid_schedule_slot",
    "occurrence_in_rolling_window",
    "catch_up_refused",
    "empty_activity_window",
    "read_scope_unavailable",
    "unauthorised",
    "step_title_unavailable",
    "run_admission_failed",
    "summariser_failed",
    "summariser_cancelled",
    "empty_summary",
    "artifact_write_failed",
    "artifact_mapping_failed",
    "automation_concurrency",
    "admission_conflict",
    "admission_unprovable",
    "reporting_window_unprovable",
)

_OCCURRENCES: Final = "chat_scheduled_occurrences"
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_ZONE: Final = ZoneInfo(TIME_ZONE)
_IDENTIFIER: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_OCCURRENCE_COLUMNS: Final = (
    "workspace_id, occurrence_id, agent_id, scheduled_for_us, schedule_label, "
    "time_zone, run_id, state, created_at_us, admitted_at_us, settled_at_us"
)


class SummaryRefused(Exception):
    """The composition refuses with one bounded word; nothing usable is claimed."""

    def __init__(self, reason: str) -> None:
        if reason not in SUMMARY_REFUSALS:
            raise ValueError("a summary refusal is one of the closed words")
        super().__init__(reason)
        self.reason: str = reason


class SummarySourceFailed(Exception):
    """The injected summariser reported a failure; the revision becomes `failed`."""


class SummarySourceCancelled(Exception):
    """The injected summariser reported a Core-visible cancellation; the revision cancels."""


# --- the ports (no implementation of any of them lives in this module) -----------------


@dataclass(frozen=True, slots=True)
class SummaryAdmission:
    """One admitted B2 step for the occurrence: its run, step and authoritative title."""

    run_id: str
    run_step_id: str
    step_title: str | None


@dataclass(frozen=True, slots=True)
class SummaryContent:
    """The produced summary text. Bytes/custody are the artifact writer's concern."""

    text: str


class AdmissionConflict(Exception):
    """The admission port reports conflicting run ids for one deterministic occurrence."""


class AdmissionUnprovable(Exception):
    """The admission port cannot prove whether the occurrence already has a run."""


#: The closed exposure vocabulary the previous-occurrence overlap rule reads. `ended` means
#: terminal *and* no unresolved external exposure; `not_found` is an admitted occurrence
#: whose run row the port does not hold (a crash before the run was durable) and therefore
#: an unresolved fact, never a licence to run.
RUN_EXPOSURES: Final = ("ended", "active", "unresolved", "not_found")


class RunAdmissionPort(Protocol):
    """Admits the occurrence's named B2 Run step. Implemented by B2 composition, not here.

    The boundary is idempotent per deterministic occurrence id: `find_existing` is the
    recovery probe a crash-restarted composition uses before admitting anything, and a
    port that cannot prove whether a run exists raises :class:`AdmissionUnprovable`; one
    that finds conflicting runs for one occurrence raises :class:`AdmissionConflict`.
    Neither is guessed at here.
    """

    def find_existing(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        occurrence_id: str,
    ) -> SummaryAdmission | None: ...

    def admit(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        occurrence_id: str,
        scheduled_for_us: int,
    ) -> SummaryAdmission: ...


class RunStatePort(Protocol):
    """The owning authority's exposure reading for one run (schedules packet Overlap/N5).

    `exposure` is the closed :data:`RUN_EXPOSURES` answer: a terminal local run status
    alone is not proof the exposure ended, so the authority that owns the dispatch must say
    `ended`. `find_run` is the deterministic-occurrence lookup used only for a previous
    occurrence left `pending` by a crash, so a run admitted before the local row was marked
    cannot be mistaken for "never admitted".
    """

    def find_run(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        occurrence_id: str,
    ) -> str | None: ...

    def exposure(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        run_id: str,
    ) -> str: ...


class SummariserPort(Protocol):
    """Legacy test seam: text from the window-filtered completed Run ids only.

    Not a provider call, and not the deterministic owner-format summariser; the B2
    producer driver formats the frozen window's rows itself.
    """

    def summarise(
        self,
        *,
        workspace_id: str,
        occurrence_id: str,
        completed_run_ids: tuple[str, ...],
    ) -> SummaryContent: ...


class ArtifactWriterPort(Protocol):
    """Writes the one 0019 artifact row for the summary. Custody remains open."""

    def write(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        run_id: str,
        run_step_id: str,
        content: SummaryContent,
        title: str | None,
        words: int,
    ) -> str: ...


# --- the schedule ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScheduledSlot:
    """One computed Monday 09:00 Australia/Sydney occurrence slot, stored as UTC µs."""

    occurrence_id: str
    scheduled_for_us: int
    schedule_label: str
    time_zone: str


@dataclass(frozen=True, slots=True)
class SummaryOutcome:
    """What one composition call did: an occurrence state plus at most one artifact fact."""

    occurrence_id: str | None
    scheduled_for_us: int | None
    state: str
    run_id: str | None = None
    reference_id: str | None = None
    revision: int | None = None
    reference_state: str | None = None
    #: The owner-frozen D2 meta string from the foundation's one formatter; "" is the
    #: existing unavailable path (no content, failed/cancelled or invalid meta input).
    meta: str | None = None
    words: int | None = None
    refusal: str | None = None


@dataclass(frozen=True, slots=True)
class OccurrenceRecord:
    """One stored occurrence row."""

    workspace_id: str
    occurrence_id: str
    scheduled_for_us: int
    run_id: str | None
    state: str
    created_at_us: int
    admitted_at_us: int | None
    settled_at_us: int | None


def _instant_us(value: str) -> int:
    return (datetime.fromisoformat(value) - _EPOCH) // timedelta(microseconds=1)


def _local(instant_us: int) -> datetime:
    return (_EPOCH + timedelta(microseconds=instant_us)).astimezone(_ZONE)


def _to_utc_us(local: datetime) -> int:
    return (local.astimezone(UTC) - _EPOCH) // timedelta(microseconds=1)


def _monday_0900(day: datetime) -> datetime:
    """Monday 09:00 local for the week containing `day`.

    Sydney's DST transitions happen in the early hours of a Sunday, so the scheduled
    Monday 09:00 wall time always exists; the round trip asserts that rather than assuming
    it silently, and a future zone/schedule change must resolve gaps under RFC 5545 rules.
    """
    monday = day - timedelta(days=day.weekday())
    candidate = monday.replace(hour=9, minute=0, second=0, microsecond=0)
    round_trip = candidate.astimezone(UTC).astimezone(_ZONE)
    if round_trip.replace(tzinfo=None) != candidate.replace(tzinfo=None):
        raise SummaryRefused("invalid_schedule_slot")
    return candidate


def latest_scheduled_slot(workspace_id: str, now_us: int) -> ScheduledSlot:
    """The most recent Monday 09:00 Australia/Sydney occurrence at or before `now`."""
    _timestamp(now_us)
    local = _local(now_us)
    candidate = _monday_0900(local)
    if candidate > local:
        candidate -= timedelta(days=7)
    instant = _to_utc_us(candidate)
    return ScheduledSlot(
        occurrence_id=_occurrence_id_for(workspace_id, instant),
        scheduled_for_us=instant,
        schedule_label=SCHEDULE_LABEL,
        time_zone=TIME_ZONE,
    )


def _slot(workspace_id: str, now_us: int) -> ScheduledSlot:
    _timestamp(now_us)
    local = _local(now_us)
    candidate = _monday_0900(local)
    if candidate > local:
        candidate -= timedelta(days=7)
    instant = _to_utc_us(candidate)
    return ScheduledSlot(
        occurrence_id=_occurrence_id_for(workspace_id, instant),
        scheduled_for_us=instant,
        schedule_label=SCHEDULE_LABEL,
        time_zone=TIME_ZONE,
    )


def _occurrence_id_for(workspace_id: str, scheduled_for_us: int) -> str:
    digest = hashlib.sha256(
        f"{workspace_id}\x1f{AGENT_ID}\x1f{scheduled_for_us}".encode()
    ).hexdigest()
    return f"occ-{digest}"


def scheduled_slot_for(workspace_id: str, scheduled_for_us: int) -> ScheduledSlot:
    """One explicit slot, if it is the frozen Monday 09:00 schedule instant."""
    _timestamp(scheduled_for_us)
    local = _local(scheduled_for_us)
    if local.weekday() != 0 or (local.hour, local.minute, local.second, local.microsecond) != (
        9,
        0,
        0,
        0,
    ):
        raise SummaryRefused("invalid_schedule_slot")
    return ScheduledSlot(
        occurrence_id=_occurrence_id_for(workspace_id, scheduled_for_us),
        scheduled_for_us=scheduled_for_us,
        schedule_label=SCHEDULE_LABEL,
        time_zone=TIME_ZONE,
    )


def next_scheduled_slot(workspace_id: str, now_us: int) -> ScheduledSlot:
    """The first scheduled occurrence at or after `now`."""
    _timestamp(now_us)
    local = _local(now_us)
    candidate = _monday_0900(local)
    if candidate < local:
        candidate += timedelta(days=7)
    instant = _to_utc_us(candidate)
    return ScheduledSlot(
        occurrence_id=_occurrence_id_for(workspace_id, instant),
        scheduled_for_us=instant,
        schedule_label=SCHEDULE_LABEL,
        time_zone=TIME_ZONE,
    )


def _timestamp(value: object) -> int:
    if type(value) is not int or isinstance(value, bool) or value <= 0:
        raise SummaryRefused("invalid_schedule_slot")
    return value


def measure_words(text: str) -> int:
    """The measured word count of produced summary text: whitespace-separated tokens.

    Measured from the produced text only; never estimated from length, never inferred,
    and never a fabricated progress value. Zero is a real measurement of an empty text,
    which the composition separately refuses as an empty summary.
    """
    if type(text) is not str:
        raise SummaryRefused("summariser_failed")
    return len(text.split())


# --- read scope ------------------------------------------------------------------------


def _viewer_authorised(*, workspace_id: str, viewer_id: object) -> None:
    if type(viewer_id) is not str or not viewer_id:
        raise SummaryRefused("unauthorised")
    grant = local_owner_label_grant(
        principal_id=viewer_id,
        workspace_id=workspace_id,
        granted_workspace=workspace_id,
    )
    if not grant.all_labels:
        raise SummaryRefused("unauthorised")


def read_visible_completed_runs(
    connection: sqlite3.Connection, *, workspace_id: str, viewer_id: str | None
) -> tuple[str, ...]:
    """The completed Workflow Runs already visible to the initiating user.

    Unwindowed, and used by no scheduled path: the composition and the producer driver
    read :func:`summary_reporting_window.read_window_rows` instead. Kept as the legacy
    read-scope helper its tests pin.

    Only `succeeded` and `partially_completed` Workflow Runs are read; pending, running,
    waiting, failed, cancelled and uncertain Runs are excluded, and only rows in this
    Workspace are considered. Visibility is re-proved here (configured local owner in this
    base); no Chat message, file, provider, other user's run or other Workspace is read.
    """
    workspace = _identifier(workspace_id, "invalid_schedule_slot")
    _viewer_authorised(workspace_id=workspace, viewer_id=viewer_id)
    rows = connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? ORDER BY run_id",
        (workspace,),
    ).fetchall()
    completed: list[str] = []
    for row in rows:
        run_id = str(row[0])
        snapshot = read_run(connection, workspace_id=workspace, run_id=run_id)
        if snapshot is None:  # pragma: no cover - selected by run id from the same table
            continue
        if snapshot.definition.definition_kind != "workflow":
            continue
        if snapshot.status in (RUN_STATUS_SUCCEEDED, RUN_STATUS_PARTIALLY_COMPLETED):
            completed.append(run_id)
    return tuple(completed)


def _identifier(value: object, reason: str) -> str:
    if type(value) is not str or _IDENTIFIER.fullmatch(value) is None:
        raise SummaryRefused(reason)
    return value


# --- occurrence rows -------------------------------------------------------------------


def _occurrence_row(row: tuple[Any, ...]) -> OccurrenceRecord:
    return OccurrenceRecord(
        workspace_id=str(row[0]),
        occurrence_id=str(row[1]),
        scheduled_for_us=int(row[3]),
        run_id=None if row[6] is None else str(row[6]),
        state=str(row[7]),
        created_at_us=int(row[8]),
        admitted_at_us=None if row[9] is None else int(row[9]),
        settled_at_us=None if row[10] is None else int(row[10]),
    )


def _read_occurrence(
    connection: sqlite3.Connection, *, workspace_id: str, occurrence_id: str
) -> OccurrenceRecord | None:
    row = connection.execute(
        f"SELECT {_OCCURRENCE_COLUMNS} FROM {_OCCURRENCES} "
        "WHERE workspace_id = ? AND occurrence_id = ?",
        (workspace_id, occurrence_id),
    ).fetchone()
    return None if row is None else _occurrence_row(tuple(row))


def _insert_pending(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    slot: ScheduledSlot,
    created_at_us: int,
) -> OccurrenceRecord:
    try:
        with runtime_writer(
            connection,
            identity,
            workspace_id=workspace_id,
            fencing_generation=fencing_generation,
        ):
            connection.execute(
                f"INSERT INTO {_OCCURRENCES} "
                "(workspace_id, occurrence_id, agent_id, scheduled_for_us, "
                "schedule_label, time_zone, run_id, state, created_at_us, "
                "admitted_at_us, settled_at_us) "
                "VALUES (?, ?, ?, ?, ?, ?, NULL, 'pending', ?, NULL, NULL)",
                (
                    workspace_id,
                    slot.occurrence_id,
                    AGENT_ID,
                    slot.scheduled_for_us,
                    slot.schedule_label,
                    slot.time_zone,
                    created_at_us,
                ),
            )
    except sqlite3.IntegrityError as error:
        if "rolling 24 hours" in str(error):
            raise SummaryRefused("occurrence_in_rolling_window") from error
        raise SummaryRefused("occurrence_in_rolling_window") from error
    record = _read_occurrence(
        connection, workspace_id=workspace_id, occurrence_id=slot.occurrence_id
    )
    if record is None:  # pragma: no cover - the committed row is this write's own
        raise StorageError("a recorded scheduled occurrence could not be read back")
    return record


def _mark_admitted(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    record: OccurrenceRecord,
    fencing_generation: int,
    run_id: str,
    admitted_at_us: int,
) -> OccurrenceRecord:
    with runtime_writer(
        connection,
        identity,
        workspace_id=record.workspace_id,
        fencing_generation=fencing_generation,
    ):
        connection.execute(
            f"UPDATE {_OCCURRENCES} SET state = 'admitted', run_id = ?, "
            "admitted_at_us = ? WHERE workspace_id = ? AND occurrence_id = ?",
            (run_id, admitted_at_us, record.workspace_id, record.occurrence_id),
        )
    updated = _read_occurrence(
        connection, workspace_id=record.workspace_id, occurrence_id=record.occurrence_id
    )
    if updated is None:  # pragma: no cover - the committed row is this write's own
        raise StorageError("an admitted scheduled occurrence could not be read back")
    return updated


def _mark_terminal(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    record: OccurrenceRecord,
    fencing_generation: int,
    state: str,
    settled_at_us: int,
) -> OccurrenceRecord:
    with runtime_writer(
        connection,
        identity,
        workspace_id=record.workspace_id,
        fencing_generation=fencing_generation,
    ):
        connection.execute(
            f"UPDATE {_OCCURRENCES} SET state = ?, settled_at_us = ? "
            "WHERE workspace_id = ? AND occurrence_id = ?",
            (state, settled_at_us, record.workspace_id, record.occurrence_id),
        )
    updated = _read_occurrence(
        connection, workspace_id=record.workspace_id, occurrence_id=record.occurrence_id
    )
    if updated is None:  # pragma: no cover - the committed row is this write's own
        raise StorageError("a settled scheduled occurrence could not be read back")
    return updated


def _within_rolling_window(
    connection: sqlite3.Connection, *, workspace_id: str, scheduled_for_us: int
) -> bool:
    row = connection.execute(
        f"SELECT 1 FROM {_OCCURRENCES} WHERE workspace_id = ? "
        "AND scheduled_for_us > ? AND scheduled_for_us < ? LIMIT 1",
        (
            workspace_id,
            scheduled_for_us - OCCURRENCE_WINDOW_US,
            scheduled_for_us + OCCURRENCE_WINDOW_US,
        ),
    ).fetchone()
    return row is not None


# --- the artifact effect ---------------------------------------------------------------


def _settle_producing_step(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_step_id: str,
    status: str,
    observed_at_us: int,
) -> None:
    """Record the producing step's terminal status before its failed/cancelled revision.

    The composition is the producing B2 step's driver in this foundation, and the 0097
    foundation truthfully derives a failed/cancelled revision only from a Core terminal
    fact. No real B2 driver exists yet; this write is the smallest honest fact and is one
    of the things the later B2 wiring owns end to end.
    """
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.record_step_status(
            run_step_id=run_step_id, status=status, observed_at_us=observed_at_us
        )


def _declare_and_terminal(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    occurrence_id: str,
    admission: SummaryAdmission,
    title: str | None,
    lifecycle: str,
    occurred_at_us: int,
) -> artifact.StoredArtifactReference:
    """Record a truthful failed/cancelled revision with no 0019 row.

    The revision is declared `generating` with the named step's authoritative title and no
    words (none were measured because no summary was produced), then immediately reaches
    its terminal state. No artifact row is fabricated and no success is claimed.
    """
    declared = artifact.declare_artifact_reference(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        reference_id=occurrence_id,
        run_id=admission.run_id,
        run_step_id=admission.run_step_id,
        title=title,
        declared_at_us=occurred_at_us,
        words=None,
    )
    _settle_producing_step(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        run_step_id=admission.run_step_id,
        status=lifecycle,
        observed_at_us=max(occurred_at_us, declared.declared_at_us),
    )
    operation = (
        artifact.fail_artifact_reference
        if lifecycle == "failed"
        else artifact.cancel_artifact_reference
    )
    return operation(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        reference_id=occurrence_id,
        revision=declared.revision,
        completed_at_us=max(occurred_at_us, declared.declared_at_us),
    )


def _replay(
    connection: sqlite3.Connection,
    *,
    record: OccurrenceRecord,
    workspace_id: str,
    viewer_id: str | None,
) -> SummaryOutcome:
    if record.state == "admitted":
        reference_state: str | None = None
        revision: int | None = None
        meta: str | None = None
        words: int | None = None
        try:
            view = artifact.read_artifact_reference(
                connection,
                workspace_id=workspace_id,
                reference_id=record.occurrence_id,
                viewer_id=viewer_id,
            )
            reference_state = view.state
            revision = view.revision
            meta = view.meta
            words = view.words
        except artifact.ArtifactReferenceRefused as error:
            if error.reason in ("unauthorised", "invalid_reference"):
                raise SummaryRefused("unauthorised") from error
            reference_state = error.reason
        return SummaryOutcome(
            occurrence_id=record.occurrence_id,
            scheduled_for_us=record.scheduled_for_us,
            state=record.state,
            run_id=record.run_id,
            reference_id=record.occurrence_id,
            revision=revision,
            reference_state=reference_state,
            meta=meta,
            words=words,
        )
    if record.state == "skipped":
        # 0098 has no durable reason column. The composition writes exactly two `skipped`
        # sources, distinguishable from the stored instants: a missed occurrence is settled
        # after its occurrence window (or outside it), while D1's empty-window terminal is
        # settled inside the window by a successful authorised query. A future dispatcher
        # that adds another skip source needs the durable reason column; this derivation is
        # exact for the states this composition itself writes.
        inside_window = (
            record.settled_at_us is not None
            and record.settled_at_us - record.scheduled_for_us
            <= OCCURRENCE_WINDOW_US
        )
        return SummaryOutcome(
            occurrence_id=record.occurrence_id,
            scheduled_for_us=record.scheduled_for_us,
            state=record.state,
            refusal="empty_activity_window" if inside_window else "catch_up_refused",
        )
    return SummaryOutcome(
        occurrence_id=record.occurrence_id,
        scheduled_for_us=record.scheduled_for_us,
        state=record.state,
        refusal=None,
    )


# --- previous-occurrence overlap ---------------------------------------------------------


def _previous_occurrence(
    connection: sqlite3.Connection, *, workspace_id: str, scheduled_for_us: int
) -> OccurrenceRecord | None:
    """The immediately preceding occurrence of the fixed agent, if one is recorded."""
    row = connection.execute(
        f"SELECT {_OCCURRENCE_COLUMNS} FROM {_OCCURRENCES} "
        "WHERE workspace_id = ? AND agent_id = ? AND scheduled_for_us < ? "
        "ORDER BY scheduled_for_us DESC LIMIT 1",
        (workspace_id, AGENT_ID, scheduled_for_us),
    ).fetchone()
    return None if row is None else _occurrence_row(tuple(row))


def _previous_exposure(
    connection: sqlite3.Connection,
    port: RunStatePort,
    previous: OccurrenceRecord,
) -> str:
    """The previous occurrence's run exposure, in the closed vocabulary.

    An admitted occurrence with no recorded run, a pending occurrence whose deterministic
    id the port cannot resolve to a run or cannot resolve at all, and a port answer outside
    the closed vocabulary are all treated as unresolved: the composition only proceeds when
    the owning authority says the exposure `ended`, or when the previous occurrence
    provably never admitted a run (a terminal occurrence, or a pending one the port proves
    has no run). A skipped/failed/cancelled occurrence has no run by schema.
    """
    run_id: str | None
    if previous.state == "admitted":
        if previous.run_id is None:  # pragma: no cover - the schema CHECK forbids it
            return "not_found"
        run_id = previous.run_id
    elif previous.state == "pending":
        try:
            run_id = port.find_run(
                connection,
                workspace_id=previous.workspace_id,
                occurrence_id=previous.occurrence_id,
            )
        except Exception:  # noqa: BLE001 - an unprovable port answer is unresolved
            return "unresolved"
        if run_id is None:
            return "ended"
    else:
        # skipped/failed/cancelled recorded no run, so there was no exposure.
        return "ended"
    if type(run_id) is not str or _IDENTIFIER.fullmatch(run_id) is None:
        return "unresolved"
    try:
        exposure = port.exposure(
            connection, workspace_id=previous.workspace_id, run_id=run_id
        )
    except Exception:  # noqa: BLE001 - an unprovable port answer is unresolved
        return "unresolved"
    if exposure not in RUN_EXPOSURES:
        return "unresolved"
    return exposure


# --- the composition -------------------------------------------------------------------


def _valid_admission(value: object, *, require_title: bool = False) -> bool:
    """One usable admission from the port: run, step and title provenance.

    The structural check and the title check are one validator so the fresh and recovered
    paths agree. `step_title is None` is the declared-none provenance; an empty string is
    never a usable title, on either path.
    """
    if type(value) is not SummaryAdmission:
        return False
    assert isinstance(value, SummaryAdmission)
    if type(value.run_id) is not str or _IDENTIFIER.fullmatch(value.run_id) is None:
        return False
    if (
        type(value.run_step_id) is not str
        or _IDENTIFIER.fullmatch(value.run_step_id) is None
    ):
        return False
    if value.step_title is None:
        return True
    if type(value.step_title) is not str:
        return False
    return not (require_title and value.step_title == "")


def run_summary_occurrence(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    viewer_id: str | None,
    now_us: int,
    run_admission: RunAdmissionPort | None,
    summariser: SummariserPort | None,
    artifact_writer: ArtifactWriterPort | None,
    previous_run_state: RunStatePort | None = None,
    b2_step6_enforced: bool = False,
    d15_profile_supported: bool = False,
    scheduled_for_us: int | None = None,
    blobs_root: Path | None = None,
) -> SummaryOutcome:
    """Run one Workspace Activity Summary occurrence, or refuse/record it truthfully.

    This function is disabled by default: without all three injected ports it does nothing
    and claims nothing; without both activation gates it refuses `activation_gate`. It
    never calls a provider or a network transport, and the artifact foundation is the only
    path to the summary effect. See the module docstring for the ordered steps, the replay
    rule and the open residuals. `blobs_root` is where a predecessor summary's bytes are
    rehashed; without it only a history-start window can be frozen.
    """
    workspace = _identifier(workspace_id, "invalid_schedule_slot")
    now = _timestamp(now_us)
    if run_admission is None or summariser is None or artifact_writer is None:
        return SummaryOutcome(
            occurrence_id=None, scheduled_for_us=None, state="disabled", refusal="disabled"
        )
    if not (b2_step6_enforced and d15_profile_supported):
        return SummaryOutcome(
            occurrence_id=None,
            scheduled_for_us=None,
            state="disabled",
            refusal="activation_gate",
        )
    if previous_run_state is None:
        # Fail closed: without the owning authority's exposure reading the overlap rule
        # cannot be proved, and "cannot prove the previous run ended" never means "run".
        raise SummaryRefused("automation_concurrency")
    slot = (
        _slot(workspace, now)
        if scheduled_for_us is None
        else scheduled_slot_for(workspace, scheduled_for_us)
    )
    existing = _read_occurrence(
        connection, workspace_id=workspace, occurrence_id=slot.occurrence_id
    )
    if existing is not None and existing.state != "pending":
        return _replay(
            connection, record=existing, workspace_id=workspace, viewer_id=viewer_id
        )
    if existing is None and _within_rolling_window(
        connection, workspace_id=workspace, scheduled_for_us=slot.scheduled_for_us
    ):
        raise SummaryRefused("occurrence_in_rolling_window")
    if now - slot.scheduled_for_us > OCCURRENCE_WINDOW_US:
        record = existing or _insert_pending(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            slot=slot,
            created_at_us=now,
        )
        settled = _mark_terminal(
            connection,
            identity,
            record=record,
            fencing_generation=fencing_generation,
            state="skipped",
            settled_at_us=now,
        )
        return SummaryOutcome(
            occurrence_id=settled.occurrence_id,
            scheduled_for_us=settled.scheduled_for_us,
            state=settled.state,
            refusal="catch_up_refused",
        )
    previous = _previous_occurrence(
        connection, workspace_id=workspace, scheduled_for_us=slot.scheduled_for_us
    )
    if previous is not None and _previous_exposure(
        connection, previous_run_state, previous
    ) in ("active", "unresolved", "not_found"):
        # The packet's Overlap/N5 rule. No durable dead-letter reason exists in 0098 yet,
        # so the occurrence is left pending rather than mislabelled skipped: this is a
        # deferral, and a later pass inside the occurrence window may proceed once the
        # owning authority reports the exposure ended. A missed window still becomes
        # `skipped` above and is never retro-run.
        raise SummaryRefused("automation_concurrency")
    record = existing or _insert_pending(
        connection,
        identity,
        workspace_id=workspace,
        fencing_generation=fencing_generation,
        slot=slot,
        created_at_us=now,
    )
    try:
        frozen = windows.freeze_reporting_window(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            occurrence_id=record.occurrence_id,
            blobs_root=blobs_root,
            frozen_at_us=now,
        )
    except windows.ReportingWindowRefused as error:
        raise SummaryRefused("reporting_window_unprovable") from error
    try:
        visible = tuple(
            row.run_id
            for row in windows.read_window_rows(
                connection,
                workspace_id=workspace,
                viewer_id=viewer_id,
                window=frozen.window,
            )
        )
    except windows.ReportingWindowRefused as error:
        if error.reason == "unauthorised":
            # Unauthorised stays the existing bounded refusal (the occurrence is not
            # terminal).
            raise SummaryRefused("unauthorised") from error
        _mark_terminal(
            connection,
            identity,
            record=record,
            fencing_generation=fencing_generation,
            state="failed",
            settled_at_us=now,
        )
        raise SummaryRefused("read_scope_unavailable") from error
    except Exception as error:
        # Owner decision D1: a failed or incomplete query cannot establish an empty window,
        # so it is a bounded failure and never becomes the terminal empty outcome.
        _mark_terminal(
            connection,
            identity,
            record=record,
            fencing_generation=fencing_generation,
            state="failed",
            settled_at_us=now,
        )
        raise SummaryRefused("read_scope_unavailable") from error
    if not visible:
        # Owner decision D1 (11 November 2026): a successful authorised query that finds
        # zero completed visible Workflow Runs records the occurrence as terminal with no
        # content or artifact effect. `skipped` is the only terminal 0098 state that means
        # "no run was admitted and no content exists"; there is no durable reason column,
        # so the empty-window meaning is derived on replay from the settlement instant
        # falling inside the occurrence window. No reference, artifact row, summary text,
        # provider call or execution slot is created or consumed beyond the bounded query.
        settled = _mark_terminal(
            connection,
            identity,
            record=record,
            fencing_generation=fencing_generation,
            state="skipped",
            settled_at_us=now,
        )
        return SummaryOutcome(
            occurrence_id=settled.occurrence_id,
            scheduled_for_us=settled.scheduled_for_us,
            state=settled.state,
            refusal="empty_activity_window",
        )
    try:
        recovered = run_admission.find_existing(
            connection,
            workspace_id=workspace,
            occurrence_id=record.occurrence_id,
        )
    except AdmissionConflict as error:
        raise SummaryRefused("admission_conflict") from error
    except AdmissionUnprovable as error:
        raise SummaryRefused("admission_unprovable") from error
    except Exception as error:
        raise SummaryRefused("admission_unprovable") from error
    if recovered is not None:
        # Crash-after-admission recovery: the deterministic occurrence id already owns a
        # run, so this pass adopts it and never asks for a second run or artifact.
        if not _valid_admission(recovered):
            raise SummaryRefused("admission_conflict")
        assert isinstance(recovered, SummaryAdmission)
        if not _valid_admission(recovered, require_title=True):
            raise SummaryRefused("step_title_unavailable")
        if now - slot.scheduled_for_us > OCCURRENCE_WINDOW_US:
            # Recovery outside the occurrence window would be a late admission; 0098
            # forbids it and zero catch-up means the real dispatcher must settle it.
            raise SummaryRefused("catch_up_refused")
        admission = recovered
        try:
            record = _mark_admitted(
                connection,
                identity,
                record=record,
                fencing_generation=fencing_generation,
                run_id=admission.run_id,
                admitted_at_us=now,
            )
        except sqlite3.IntegrityError as error:
            raise SummaryRefused("admission_conflict") from error
    else:
        try:
            admission = run_admission.admit(
                connection,
                workspace_id=workspace,
                occurrence_id=record.occurrence_id,
                scheduled_for_us=record.scheduled_for_us,
            )
        except Exception as error:
            _mark_terminal(
                connection,
                identity,
                record=record,
                fencing_generation=fencing_generation,
                state="failed",
                settled_at_us=now,
            )
            raise SummaryRefused("run_admission_failed") from error
        if not _valid_admission(admission, require_title=True):
            _mark_terminal(
                connection,
                identity,
                record=record,
                fencing_generation=fencing_generation,
                state="failed",
                settled_at_us=now,
            )
            raise SummaryRefused("step_title_unavailable")
        assert isinstance(admission, SummaryAdmission)
        record = _mark_admitted(
            connection,
            identity,
            record=record,
            fencing_generation=fencing_generation,
            run_id=admission.run_id,
            admitted_at_us=now,
        )
    try:
        content = summariser.summarise(
            workspace_id=workspace,
            occurrence_id=record.occurrence_id,
            completed_run_ids=visible,
        )
    except SummarySourceCancelled:
        reference = _declare_and_terminal(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            occurrence_id=record.occurrence_id,
            admission=admission,
            title=admission.step_title,
            lifecycle="cancelled",
            occurred_at_us=now,
        )
        return _admitted_outcome(record, reference, refusal="summariser_cancelled")
    except Exception:  # noqa: BLE001 - the injected summariser is a port; any failure is bounded
        reference = _declare_and_terminal(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            occurrence_id=record.occurrence_id,
            admission=admission,
            title=admission.step_title,
            lifecycle="failed",
            occurred_at_us=now,
        )
        return _admitted_outcome(record, reference, refusal="summariser_failed")
    if type(content) is not SummaryContent or type(content.text) is not str:
        reference = _declare_and_terminal(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            occurrence_id=record.occurrence_id,
            admission=admission,
            title=admission.step_title,
            lifecycle="failed",
            occurred_at_us=now,
        )
        return _admitted_outcome(record, reference, refusal="summariser_failed")
    if not content.text.strip():
        reference = _declare_and_terminal(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            occurrence_id=record.occurrence_id,
            admission=admission,
            title=admission.step_title,
            lifecycle="failed",
            occurred_at_us=now,
        )
        return _admitted_outcome(record, reference, refusal="empty_summary")
    words = measure_words(content.text)
    declared = artifact.declare_artifact_reference(
        connection,
        identity,
        workspace_id=workspace,
        fencing_generation=fencing_generation,
        reference_id=record.occurrence_id,
        run_id=admission.run_id,
        run_step_id=admission.run_step_id,
        title=admission.step_title,
        declared_at_us=now,
        words=words,
    )
    try:
        artifact_id = artifact_writer.write(
            connection,
            workspace_id=workspace,
            run_id=admission.run_id,
            run_step_id=admission.run_step_id,
            content=content,
            title=admission.step_title,
            words=words,
        )
    except Exception:  # noqa: BLE001 - the injected custody writer is a port; bound it
        _settle_producing_step(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            run_step_id=admission.run_step_id,
            status="failed",
            observed_at_us=now,
        )
        failed = artifact.fail_artifact_reference(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            reference_id=record.occurrence_id,
            revision=declared.revision,
            completed_at_us=now,
        )
        return _admitted_outcome(record, failed, refusal="artifact_write_failed")
    if type(artifact_id) is not str or _IDENTIFIER.fullmatch(artifact_id) is None:
        failed = artifact.fail_artifact_reference(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            reference_id=record.occurrence_id,
            revision=declared.revision,
            completed_at_us=now,
        )
        return _admitted_outcome(record, failed, refusal="artifact_write_failed")
    try:
        completed = artifact.complete_artifact_reference(
            connection,
            identity,
            workspace_id=workspace,
            fencing_generation=fencing_generation,
            reference_id=record.occurrence_id,
            revision=declared.revision,
            artifact_id=artifact_id,
            completed_at_us=now,
        )
    except artifact.ArtifactReferenceRefused as error:
        raise SummaryRefused("artifact_mapping_failed") from error
    return _admitted_outcome(record, completed, words=words)


def _admitted_outcome(
    record: OccurrenceRecord,
    reference: artifact.StoredArtifactReference,
    *,
    refusal: str | None = None,
    words: int | None = None,
) -> SummaryOutcome:
    return SummaryOutcome(
        occurrence_id=record.occurrence_id,
        scheduled_for_us=record.scheduled_for_us,
        state=record.state,
        run_id=record.run_id,
        reference_id=reference.reference_id,
        revision=reference.revision,
        reference_state=reference.lifecycle,
        meta=artifact.format_artifact_meta(
            reference.media_type, reference.content_length_bytes
        ),
        words=words,
        refusal=refusal,
    )


def activation_ready(
    *, b2_step6_enforced: bool = False, d15_profile_supported: bool = False
) -> bool:
    """The two activation gates a real producer needs; both false by default.

    B2 step 6 (enforced budget) and D15 (supported execution profile) are both still open.
    A scheduled run also needs its own accepted O5 profile, so even a true pair here is a
    wiring precondition, not an activation.
    """
    return bool(b2_step6_enforced and d15_profile_supported)


__all__ = [
    "ACTIVATION_GATES",
    "AGENT_ID",
    "B2_EXECUTION_WINDOW_MS",
    "B2_GENERATED_CONTENT_BYTES",
    "B2_GENERATION_ATTEMPTS",
    "B2_PROVIDER_TOKENS",
    "B2_WORKSPACE_EXECUTION_SLOTS",
    "OCCURRENCE_STATES",
    "OCCURRENCE_TERMINAL_STATES",
    "OCCURRENCE_WINDOW_US",
    "RUN_EXPOSURES",
    "SCHEDULE_LABEL",
    "SUMMARY_REFUSALS",
    "TIME_ZONE",
    "AdmissionConflict",
    "AdmissionUnprovable",
    "ArtifactWriterPort",
    "RunAdmissionPort",
    "RunStatePort",
    "ScheduledSlot",
    "SummariserPort",
    "SummaryAdmission",
    "SummaryContent",
    "SummaryOutcome",
    "SummaryRefused",
    "SummarySourceCancelled",
    "SummarySourceFailed",
    "activation_ready",
    "latest_scheduled_slot",
    "measure_words",
    "next_scheduled_slot",
    "read_visible_completed_runs",
    "run_summary_occurrence",
    "scheduled_slot_for",
]
