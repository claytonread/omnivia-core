"""R151 schedule slices 3 and 6: the schedule store, the dispatcher pass and its enqueue seam.

Owner decisions A10 (the design and the missed rule: skip by default, at most one coalesced
catch-up inside a declared window, never run-all) and A11 (a scheduled chat turn with no
external effects, posted by Core as a `service` author with `human` text provenance).

Everything runs over a real migrated workspace, through the real trigger and chat front
doors. The dispatcher is built and unwired: the last test proves nothing in production
constructs it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_submit_message_resolver as chat_harness
import test_chat_text_transport_migration as t34
import test_t0693_workflow_application as t0693
import test_v06_5_s0_mutation_foundation as s0
from omnivia_core_runtime.ownership.fencing import (
    StaleGeneration,
    fenced_transaction,
    open_guard,
)
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.ownership.lease import acquire_lease
from omnivia_core_runtime.service import scheduled_run_profile
from omnivia_core_runtime.service.application import (
    TRIGGER_FAMILY_PURPOSES,
    build_chat_application_dispatcher,
    build_trigger_application_dispatcher,
    chat_family_session,
)
from omnivia_core_runtime.service.authorization import AuthenticatedSession
from omnivia_core_runtime.service.chat_generation import claim_queued_generation
from omnivia_core_runtime.service.chat_run_lifecycle import record_run_terminal
from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_plan
from omnivia_core_runtime.service.installed_mcp import AUTHORING_POLICY
from omnivia_core_runtime.service.runtime_recovery import (
    CLASSIFICATION_NO_OPEN_ATTEMPT,
    recover_runtime_startup,
)
from omnivia_core_runtime.service.runtime_scheduler import RuntimeScheduler
from omnivia_core_runtime.service.scheduled_run_profile import (
    SCHEDULED_RUN_V1,
    ProfileNotApproved,
    ScheduledRunProfile,
)
from omnivia_core_runtime.service.trigger_dispatch import (
    ScheduleDispatcher,
    ScheduleInvalid,
    _scheduled_resolver,
    holds_next_occurrence,
    occurrence_key,
    occurrences,
    parse_schedule,
    schedule_digest,
)
from omnivia_core_runtime.service.workflow_release import (
    WorkspaceWorkflowReleaseAuthority,
)
from omnivia_core_runtime.storage.chat import read_conversation
from omnivia_core_runtime.storage.installation_store import McpGrantKind
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.trigger_telemetry import (
    MAX_SCHEDULE_JSON_BYTES,
    ObservationView,
    list_current_schedules,
)

from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION
from omnivia_core.contracts.v1 import (
    CapabilityRef,
    ErrorResponseEnvelope,
    SuccessResponseEnvelope,
    TriggerSchedule,
    get_operation_metadata,
    to_canonical_json,
)

WS = m1.WORKSPACE_ID
PRINCIPAL = s0.PRINCIPAL
INSTALLATION_ID = s0.INSTALLATION_ID
TRIGGER_ID = "morning-brief"
PROJECT_ID = "project-sched"
CONVERSATION_ID = "cmd-sched-create.conv"
EVENT_TYPE = "schedule.due"
SCHEDULES = "omnivia_runtime_trigger_schedules"
RECORDS = "omnivia_runtime_trigger_dispatch_records"
OBSERVATIONS = "omnivia_runtime_trigger_observations"
ON_TIME_US = 60_000_000
#: A complete profile for these tests only: its two owner inputs set wide enough to bound
#: nothing here. The proposal itself leaves both open (`SCHEDULED_RUN_V1`).
PROFILE = ScheduledRunProfile(runs_per_day=1_000, catch_up_window_ms=86_400_000)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
#: Sydney is on AEDT (+11) in November: 09:00 local is 22:00 UTC the day before.
DECLARED = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
D1 = datetime(2026, 11, 6, 22, 0, tzinfo=UTC)
DAY = timedelta(days=1)
#: The most JSON-escaped text a post's one text part holds: 0029 stores the parts array of a
#: submission in at most 262144 bytes.
MAX_TEXT = 262_144 - len("[" + to_canonical_json({"payload": {"text": ""}, "type": "text", "visibility": "standard"}) + "]")
#: A 256-character rrule, the schema's bound, that Core evaluates.
LONG_RRULE = "FREQ=DAILY;BYMINUTE=00" + ",0" * 117


def us(moment: datetime) -> int:
    return (moment - EPOCH) // timedelta(microseconds=1)


def spec(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        "time_zone": "Australia/Sydney",
        "start": "2026-11-01T09:00:00",
        "conversation_id": CONVERSATION_ID,
        "message_text": "Summarise what changed overnight.",
    }
    values.update(overrides)
    return values


def parsed(**overrides: Any) -> Any:
    return parse_schedule(TriggerSchedule.from_wire(spec(**overrides)))


def utc(*instants: int) -> list[str]:
    return [(EPOCH + timedelta(microseconds=value)).strftime("%Y-%m-%dT%H:%M") for value in instants]


# --- due time: zones and daylight saving (RFC 5545) -------------------------------------


def test_a_daily_rule_follows_its_zone_across_a_daylight_saving_start() -> None:
    # Sydney leaves AEST (+10) for AEDT (+11) on Sunday 4 October 2026.
    schedule = parsed(start="2026-10-01T09:00:00")
    due = occurrences(
        schedule, after_us=us(datetime(2026, 10, 2, tzinfo=UTC)), until_us=us(datetime(2026, 10, 5, tzinfo=UTC))
    )
    assert utc(*due) == ["2026-10-02T23:00", "2026-10-03T22:00", "2026-10-04T22:00"]


def test_a_time_in_the_spring_gap_takes_the_offset_before_it_and_is_posted_once() -> None:
    # New York skips 02:00-03:00 on 8 March 2026. 02:30 is read at EST, which is the same
    # instant as 03:30 EDT, so a rule naming both hours posts that instant once.
    schedule = parsed(
        time_zone="America/New_York", start="2026-03-07T02:30:00", rrule="FREQ=DAILY;BYHOUR=2,3;BYMINUTE=30"
    )
    due = occurrences(
        schedule, after_us=us(datetime(2026, 3, 7, tzinfo=UTC)), until_us=us(datetime(2026, 3, 9, 12, tzinfo=UTC))
    )
    assert utc(*due) == [
        "2026-03-07T07:30",
        "2026-03-07T08:30",
        "2026-03-08T07:30",
        "2026-03-09T06:30",
        "2026-03-09T07:30",
    ]


def test_a_repeated_autumn_time_names_its_first_occurrence_only() -> None:
    # New York repeats 01:00-02:00 on 1 November 2026: 01:30 EDT, then 01:30 EST.
    schedule = parsed(time_zone="America/New_York", start="2026-10-31T01:30:00", rrule="FREQ=DAILY")
    due = occurrences(
        schedule, after_us=us(datetime(2026, 10, 31, tzinfo=UTC)), until_us=us(datetime(2026, 11, 2, 12, tzinfo=UTC))
    )
    assert utc(*due) == ["2026-10-31T05:30", "2026-11-01T05:30", "2026-11-02T06:30"]


def test_a_weekly_rule_counts_weeks_from_its_start_and_keeps_its_days() -> None:
    schedule = parsed(
        time_zone="UTC", start="2026-11-02T08:15:00", rrule="FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,FR"
    )
    due = occurrences(
        schedule, after_us=us(datetime(2026, 11, 1, tzinfo=UTC)), until_us=us(datetime(2026, 11, 30, tzinfo=UTC))
    )
    assert utc(*due) == ["2026-11-02T08:15", "2026-11-06T08:15", "2026-11-16T08:15", "2026-11-20T08:15"]


def test_nothing_precedes_the_start_and_the_window_is_half_open() -> None:
    schedule = parsed(start="2026-11-05T09:00:00")
    start = us(datetime(2026, 11, 4, 22, tzinfo=UTC))
    assert occurrences(schedule, after_us=0, until_us=start + 3 * 86_400_000_000) == [
        start,
        start + 86_400_000_000,
        start + 2 * 86_400_000_000,
        start + 3 * 86_400_000_000,
    ]
    assert occurrences(schedule, after_us=start, until_us=start) == []


@pytest.mark.parametrize(
    ("overrides", "refusal"),
    [
        ({"rrule": "FREQ=HOURLY"}, "FREQ"),
        ({"rrule": "FREQ=DAILY;COUNT=3"}, "COUNT"),
        ({"rrule": "FREQ=DAILY;BYHOUR=24"}, "BYHOUR"),
        ({"rrule": "FREQ=WEEKLY;BYDAY=1MO"}, "BYDAY"),
        ({"rrule": "FREQ=DAILY;INTERVAL=0"}, "INTERVAL"),
        ({"rrule": "FREQ=DAILY;FREQ=DAILY"}, "NAME=VALUE"),
        ({"time_zone": "Mars/Olympus"}, "time_zone"),
        ({"time_zone": "../etc/passwd"}, "time_zone"),
        ({"start": "2026-02-30T09:00:00"}, "start"),
        ({"catch_up_window_ms": 86_400_001}, "catch_up_window_ms"),
        ({"message_text": "a\ud800b"}, "message_text"),
    ],
)
def test_a_schedule_core_cannot_evaluate_is_refused(overrides: dict[str, Any], refusal: str) -> None:
    with pytest.raises(ScheduleInvalid, match=refusal):
        parsed(**overrides)


def _schema(name: str = "runtime") -> Any:
    path = Path(__file__).resolve().parents[5] / f"contracts/application/v1/schemas/{name}.schema.json"
    return json.loads(path.read_text())["$defs"]


def test_message_text_has_the_bound_chat_stores_a_text_part_in() -> None:
    at_bound = "a" * MAX_TEXT
    assert parsed(message_text=at_bound).message_text == at_bound
    for over in (at_bound + "a", '"' * (MAX_TEXT // 2 + 1)):  # an escaped quote takes two bytes
        with pytest.raises(ScheduleInvalid, match="message_text"):
            parsed(message_text=over)
    # The schema counts characters, so it states the escaped-byte bound, never a tighter one.
    assert _schema()["TriggerSchedule"]["properties"]["message_text"]["maxLength"] == MAX_TEXT


def test_the_stored_schedule_bound_is_the_largest_schedule_core_admits() -> None:
    # Each field at its own bound: the text fills chat's stored part, and every other field
    # is ASCII that JSON never escapes, at its schema maxLength or maximum.
    common, fields = _schema("common"), _schema()["TriggerSchedule"]["properties"]
    largest = {
        "catch_up_window_ms": common["DurationMs"]["maximum"],
        "conversation_id": "c" * common["Identifier"]["maxLength"],
        "message_text": "a" * MAX_TEXT,
        "rrule": "r" * fields["rrule"]["maxLength"],
        "start": "s" * fields["start"]["maxLength"],
        "time_zone": "z" * fields["time_zone"]["maxLength"],
    }
    assert len(to_canonical_json(largest).encode("utf-8")) == MAX_SCHEDULE_JSON_BYTES
    migration = Path(__file__).resolve().parents[3] / "src/omnivia_core_runtime/storage/migration_files"
    assert f"BETWEEN 2 AND {MAX_SCHEDULE_JSON_BYTES}\n" in (migration / "0091_runtime_trigger_schedules.sql").read_text()
    assert len(LONG_RRULE) == fields["rrule"]["maxLength"]
    parsed(message_text="a" * MAX_TEXT, rrule=LONG_RRULE, catch_up_window_ms=86_400_000)
    with pytest.raises(ScheduleInvalid, match="larger than"):
        parsed(message_text="a" * MAX_TEXT, rrule=LONG_RRULE + ",0" * 200)


@pytest.mark.parametrize(
    ("processing", "holds"),
    [
        ("pending", True),
        ("in_progress", True),
        ("uncertain", True),
        ("unknown", True),
        ("unlinked", False),
        ("succeeded", False),
        ("partially_completed", False),
        ("failed", False),
        ("cancelled", False),
    ],
)
def test_only_an_unresolved_earlier_run_holds_the_next_occurrence(processing: str, holds: bool) -> None:
    view = ObservationView(observation=None, processing=processing, job_state=None, run_status=None, uncertainty=())  # type: ignore[arg-type]
    assert holds_next_occurrence(view) is holds
    assert holds_next_occurrence(None) is False


# --- the workspace ----------------------------------------------------------------------


class Workspace:
    """One migrated workspace, its conversation, its chat and trigger front doors, one clock."""

    def __init__(self, holder: m1.Owned) -> None:
        self.holder = holder
        self.clock = FakeClock(wall=DECLARED)
        self.woken: list[Mapping[str, Any]] = []
        self.keys = iter(range(1, 10_000))

    @property
    def connection(self) -> sqlite3.Connection:
        return self.holder.connection

    def chat(self, resolve: Any = None, *, holder: m1.Owned | None = None) -> Any:
        fields: dict[str, Any] = {
            "service": holder or self.holder,
            "principal_id": PRINCIPAL,
            "installation_id": INSTALLATION_ID,
            "workspace_id": WS,
            "fallback": chat_harness._fallback(),
            "clock": self.clock,
            "execute_generation": lambda **wake: self.woken.append(wake),
        }
        if resolve is not None:
            fields["resolve_command"] = resolve
        return build_chat_application_dispatcher(**fields)

    def triggers(self) -> Any:
        return build_trigger_application_dispatcher(
            service=self.holder,
            principal_id=PRINCIPAL,
            installation_id=INSTALLATION_ID,
            workspace_id=WS,
            fallback=chat_harness._fallback(),
            clock=self.clock,
            resolve_release=WorkspaceWorkflowReleaseAuthority(service=self.holder, workspace_id=WS),
        )

    def trigger_call(
        self, operation: str, operation_input: Mapping[str, Any], session: Any = None
    ) -> Any:
        """One trigger call under the family's own grant, or under `session` as a transport resolves it."""
        key = f"k-sched-{next(self.keys)}"
        entry = get_operation_metadata(operation)
        door = self.triggers()
        dispatch = door.dispatch if session is None else lambda request: door.dispatch_for_session(request, session)
        return dispatch(
            s0.envelope_for(
                entry,
                operation_input=operation_input,
                request_id=f"req-{key}",
                correlation_id=f"cor-{key}",
                trace_id=f"trc-{key}",
                idempotency_key=key if entry.idempotency.supports_idempotency_key else None,
                purpose=TRIGGER_FAMILY_PURPOSES[operation],
                workspace_id=WS,
            )
        )

    def declare(
        self,
        schedule: Mapping[str, Any] | None = None,
        *,
        carried: bool = True,
        session: Any = None,
        **overrides: Any,
    ) -> Any:
        schedule = spec() if schedule is None else schedule
        values: dict[str, Any] = {
            "project_id": PROJECT_ID,
            "workflow_id": "chat.turn",
            "trigger_id": TRIGGER_ID,
            "trigger_kind": "schedule",
            "workflow_version": chat_turn_plan().version,
            "plan_hash": chat_turn_plan().content_hash,
            "event_type": EVENT_TYPE,
            "event_contract_digest": "sha256:" + "c" * 64,
            "configuration_digest": overrides.pop("configuration_digest", None)
            or schedule_digest(TriggerSchedule.from_wire(schedule)),
            "subscription_state": "active",
            "subscription_reason": "subscription.created",
            "schedule": dict(schedule),
        }
        if not carried:
            del values["schedule"]
        values.update(overrides)
        return self.trigger_call("trigger.declare", values, session)

    def move(self, state: str) -> None:
        response = self.trigger_call(
            "trigger.lifecycle",
            {
                "project_id": PROJECT_ID,
                "workflow_id": "chat.turn",
                "trigger_id": TRIGGER_ID,
                "subscription_state": state,
                "reason": f"subscription.{state}",
            },
        )
        assert isinstance(response, SuccessResponseEnvelope), response

    def dispatcher(
        self,
        *,
        holder: m1.Owned | None = None,
        session: Callable[[str], Any] | None = None,
        chat: Callable[[Any], Any] | None = None,
        profile: ScheduledRunProfile = PROFILE,
    ) -> ScheduleDispatcher:
        # The owner has approved no profile (A12), so the test approves the one it builds under,
        # for this construction only.
        approved = frozenset({profile.digest()})
        with patch.object(scheduled_run_profile, "APPROVED_PROFILE_DIGESTS", approved):
            return ScheduleDispatcher(
                service=holder or self.holder,
                workspace_id=WS,
                clock=self.clock,
                chat=chat or (lambda resolve: self.chat(resolve, holder=holder)),
                current_session=session
                or (
                    lambda principal: chat_family_session(
                        principal_id=principal, installation_id=INSTALLATION_ID, workspace_id=WS
                    )
                ),
                on_time_us=ON_TIME_US,
                profile=profile,
            )

    def at(self, moment: datetime) -> None:
        self.clock.set_wall_time(moment)

    def rows(self, sql: str, *parameters: object) -> list[tuple[Any, ...]]:
        return self.connection.execute(sql, parameters).fetchall()

    def posted(self) -> list[tuple[Any, ...]]:
        """The scheduled posts: (author type, author, text, text provenance), oldest first."""
        return self.rows(
            "SELECT m.author_type, m.author_id, json_extract(p.payload_json, '$.text'), p.provenance "
            "FROM omnivia_chat_messages m JOIN omnivia_chat_message_parts p "
            "ON p.workspace_id = m.workspace_id AND p.message_id = m.message_id "
            "WHERE m.author_type = 'service' ORDER BY m.conversation_sequence"
        )

    def observations(self) -> list[tuple[Any, ...]]:
        return self.rows(
            f"SELECT occurred_at_us, delivery_status, delivery_reason, job_id IS NOT NULL, "
            f"run_id IS NOT NULL FROM {OBSERVATIONS} WHERE trigger_id = ? ORDER BY observation_sequence",
            TRIGGER_ID,
        )

    def records(self) -> list[tuple[Any, ...]]:
        return self.rows(
            f"SELECT record_kind, first_due_at_us, last_due_at_us, occurrence_count, reason "
            f"FROM {RECORDS} ORDER BY last_due_at_us"
        )

    def runs(self) -> int:
        return int(self.rows("SELECT COUNT(*) FROM omnivia_workflow_runs")[0][0])


@pytest.fixture
def ws(tmp_path: Path) -> Iterator[Workspace]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = m1.take_ownership(path, workspace_id=WS)
    workspace = Workspace(holder)
    _open_conversation(workspace)
    yield workspace
    holder.connection.close()


def _open_conversation(workspace: Workspace) -> None:
    """A conversation with one human send, whose chat turn is the release a schedule binds."""
    door = workspace.chat()
    created = door.dispatch(
        chat_harness._request(
            chat_harness._create_conversation_command(
                command_id="cmd-sched-create", actor_id=PRINCIPAL, requestedAt="2026-11-06T12:00:00Z"
            ),
            command_name="CreateConversation",
            idempotency_key="cmd-sched-create",
            request_id="req-sched-create",
            expected_conversation=None,
        )
    )
    assert isinstance(created, SuccessResponseEnvelope), created
    sent = door.dispatch(
        chat_harness._request(
            chat_harness._first_send_command(
                command_id="cmd-sched-first", conversation_id=CONVERSATION_ID, actor_id=PRINCIPAL
            ),
            idempotency_key="idem-sched-first",
            request_id="req-sched-first",
            expected_conversation=None,
        )
    )
    assert isinstance(sent, SuccessResponseEnvelope), sent
    workspace.woken.clear()


@pytest.fixture
def declared(ws: Workspace) -> Workspace:
    response = ws.declare()
    assert isinstance(response, SuccessResponseEnvelope), response
    return ws


def _takeover(holder: m1.Owned, instance: str) -> m1.Owned:
    identity = m1.make_identity(instance, pid=4545)
    lease = acquire_lease(
        holder.connection, identity, clock=FakeClock(), workspace_id=WS,
        holds_storage_lock=True, lock_mechanism="flock",
    )
    open_guard(
        holder.connection, identity, clock=FakeClock(), workspace_id=WS,
        fencing_generation=lease.fencing_generation,
    )
    return m1.Owned(
        connection=holder.connection, identity=identity, generation=lease.fencing_generation, path=holder.path
    )


def _key(workspace: Workspace, due: datetime) -> str:
    """The real occurrence key, from the schedule row's nonce, which only a test reads."""
    (nonce,) = workspace.rows(
        f"SELECT occurrence_nonce FROM {SCHEDULES} WHERE trigger_id = ? "
        "ORDER BY declaration_sequence DESC LIMIT 1",
        TRIGGER_ID,
    )[0]
    return occurrence_key(WS, TRIGGER_ID, nonce, us(due))


def _squatted_key(due: datetime) -> str:
    """What a caller who knows the schedule can compute: the key as it was before the nonce."""
    return "sched-" + sha256(f"{WS}\0{TRIGGER_ID}\0{us(due)}".encode()).hexdigest()[:40]


# --- slice 6: the schedule store and trigger.declare ------------------------------------


def test_a_declared_schedule_is_recorded_with_its_principal_in_the_declarations_write(
    declared: Workspace,
) -> None:
    (row,) = declared.rows(
        f"SELECT s.principal_id, s.schedule_json, s.audit_ref = d.audit_ref, "
        f"s.recorded_at_us = d.declared_at_us FROM {SCHEDULES} s "
        "JOIN omnivia_runtime_trigger_declarations d USING (workspace_id, trigger_id, declaration_sequence)"
    )
    principal, stored, same_audit, same_instant = row
    assert (principal, same_audit, same_instant) == (PRINCIPAL, 1, 1)
    assert TriggerSchedule.from_wire(json.loads(stored)).to_wire() == spec()


@pytest.mark.parametrize(
    ("overrides", "schedule", "code"),
    [
        ({"trigger_kind": "manual"}, None, "invalid_request"),
        ({"configuration_digest": "sha256:" + "d" * 64}, None, "invalid_request"),
        ({}, spec(rrule="FREQ=MINUTELY"), "invalid_request"),
        ({}, {**spec(), "count": 3}, "invalid_request"),
        ({}, spec(conversation_id="conv-nobody"), "not_found"),
        ({}, spec(message_text="a" * MAX_TEXT, rrule=LONG_RRULE + ",0" * 200), "invalid_request"),
        ({"configuration_digest": "sha256:" + "b" * 64}, spec(message_text="a\ud800b"), "invalid_request"),
    ],
)
def test_a_schedule_core_cannot_run_is_refused_at_declaration_and_writes_nothing(
    ws: Workspace, overrides: dict[str, Any], schedule: dict[str, Any] | None, code: str
) -> None:
    response = ws.declare(schedule, **overrides)
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == code
    assert ws.rows(f"SELECT COUNT(*) FROM {SCHEDULES}") == [(0,)]
    assert ws.rows("SELECT COUNT(*) FROM omnivia_runtime_trigger_declarations") == [(0,)]


def test_the_largest_schedule_core_admits_is_declared_stored_and_posted(ws: Workspace) -> None:
    schedule = spec(message_text="a" * MAX_TEXT, rrule=LONG_RRULE, catch_up_window_ms=86_400_000)
    response = ws.declare(schedule)
    assert isinstance(response, SuccessResponseEnvelope), response
    (stored,) = ws.rows(f"SELECT schedule_json FROM {SCHEDULES}")[0]
    assert TriggerSchedule.from_wire(json.loads(stored)).to_wire() == schedule
    ws.at(D1 + timedelta(seconds=5))
    assert ws.dispatcher().run_pass() == ()
    assert ws.posted() == [("service", PRINCIPAL, schedule["message_text"], "human")]  # chat admits it


def test_the_schedule_tables_are_append_only_and_fenced(declared: Workspace) -> None:
    declared.at(D1 + timedelta(hours=2))
    declared.dispatcher().run_pass()  # one missed record, so both tables hold a row
    assert len(declared.records()) == 1
    connection = declared.connection
    with pytest.raises(sqlite3.DatabaseError):
        connection.execute(f"UPDATE {SCHEDULES} SET principal_id = 'someone-else'")
    holder = declared.holder
    for table in (SCHEDULES, RECORDS):
        for statement in (f"UPDATE {table} SET workspace_id = workspace_id", f"DELETE FROM {table}"):
            with fenced_transaction(
                connection, holder.identity, workspace_id=WS, fencing_generation=holder.generation
            ), pytest.raises(sqlite3.IntegrityError, match="append-only"):
                connection.execute(statement)


def test_0091_upgrades_a_0088_workspace_and_its_trigger_then_takes_a_schedule(tmp_path: Path) -> None:
    path = tmp_path / "workspace-through-0090.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(90):
        m1.bootstrap_and_migrate(path, workspace_id=WS)
        holder = m1.take_ownership(path, workspace_id=WS)
        try:
            before = Workspace(holder)
            _open_conversation(before)
            # A schedule trigger as 0043 could hold one: a description with no schedule.
            described = before.declare(carried=False, configuration_digest="sha256:" + "a" * 64)
            assert isinstance(described, SuccessResponseEnvelope), described
        finally:
            holder.connection.close()

    # 0091 and every later migration in the directory, stated literally.
    assert [migration.version for migration in t34.apply_remaining_migrations(path)] == [
        91, 92, 93, 94, 95, 96, 97, 98, 99, 100, 101, 102,
    ]
    upgraded = m1.take_ownership(path, workspace_id=WS)
    try:
        after = Workspace(upgraded)
        after.keys = iter(range(100, 10_000))  # this workspace's trigger calls so far used 1..99
        assert read_conversation(upgraded.connection, workspace_id=WS, conversation_id=CONVERSATION_ID)
        after.at(D1 - timedelta(hours=1))
        after.dispatcher().run_pass()  # the upgraded description carries no schedule: nothing
        assert after.rows(f"SELECT COUNT(*) FROM {SCHEDULES}") == [(0,)]
        response = after.declare()
        assert isinstance(response, SuccessResponseEnvelope), response
        assert response.result["declaration_sequence"] == 2
        after.at(D1 + timedelta(seconds=5))
        after.dispatcher().run_pass()
        assert after.posted() == [("service", PRINCIPAL, spec()["message_text"], "human")]
    finally:
        upgraded.connection.close()


# --- slice 3: the enqueue seam ----------------------------------------------------------


def test_a_due_occurrence_posts_one_service_authored_turn_linked_to_its_run(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()

    assert declared.posted() == [("service", PRINCIPAL, spec()["message_text"], "human")]
    assert declared.observations() == [(us(D1), "accepted", None, 1, 1)]
    key = _key(declared, D1)
    # One key per occurrence: the command, the chat claim and the observation all carry it.
    assert declared.rows(
        "SELECT COUNT(*) FROM omnivia_idempotency_claims WHERE operation = 'chat.command' "
        "AND idempotency_key = ?", key
    ) == [(1,)]
    (job, run) = declared.rows(f"SELECT job_id, run_id FROM {OBSERVATIONS}")[0]
    assert job == f"{key}.gen"
    assert declared.rows(
        "SELECT r.job_id, w.workflow_id, r.originating_operation FROM omnivia_runtime_runs r "
        "JOIN omnivia_workflow_runs w USING (workspace_id, run_id) WHERE r.run_id = ?", run
    ) == [(job, "chat.turn", "chat.command")]
    # Acceptance is not success: processing reads from the run's ledger.
    health = declared.trigger_call(
        "trigger.health", {"project_id": PROJECT_ID, "workflow_id": "chat.turn", "trigger_id": TRIGGER_ID}
    )
    assert health.result["items"][0]["last_observation"]["processing"] == "pending"
    # And the turn was handed to the generation worker, once.
    assert [wake["generation_job_id"] for wake in declared.woken] == [job]


def test_two_passes_and_two_instances_give_one_run(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    runs = declared.runs()
    declared.dispatcher().run_pass()

    taken = _takeover(declared.holder, "svc-sched-second")
    declared.at(D1 + timedelta(seconds=9))
    declared.dispatcher(holder=taken).run_pass()
    assert declared.runs() == runs
    assert len(declared.posted()) == 1

    # The superseded instance cannot dispatch at all once the lease moved.
    declared.at(D1 + DAY + timedelta(seconds=1))
    with pytest.raises(StaleGeneration):
        declared.dispatcher().run_pass()
    assert declared.runs() == runs and len(declared.posted()) == 1


def test_a_second_dispatch_of_one_occurrence_starts_nothing(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))
    dispatcher = declared.dispatcher()
    # The head the first post states: the human send's message, on its branch.
    first_head = dispatcher._head(CONVERSATION_ID)
    assert first_head == {
        "branchId": "cmd-sched-first.br",
        "expectedHeadMessageId": "cmd-sched-first.msg",
        "expectedHeadVersion": 1,
    }
    dispatcher.run_pass()
    counted = (declared.runs(), declared.rows("SELECT COUNT(*) FROM omnivia_idempotency_claims"))
    woken = len(declared.woken)

    # Re-issue the same occurrence as a pass that crashed before reading its progress would.
    ((declaration, _record),) = list_current_schedules(declared.connection, workspace_id=WS)
    schedule = parse_schedule(TriggerSchedule.from_wire(spec()))
    session = chat_family_session(principal_id=PRINCIPAL, installation_id=INSTALLATION_ID, workspace_id=WS)
    door = declared.chat(_scheduled_resolver(declaration, us(D1), _key(declared, D1)))
    replay = door.dispatch_for_session(dispatcher._request(_key(declared, D1), PRINCIPAL, schedule, first_head), session)
    assert isinstance(replay, SuccessResponseEnvelope), replay  # the seam's own replay
    later_head = dispatcher._head(CONVERSATION_ID)
    assert later_head is not None and later_head != first_head
    altered = door.dispatch_for_session(dispatcher._request(_key(declared, D1), PRINCIPAL, schedule, later_head), session)
    assert isinstance(altered, ErrorResponseEnvelope) and altered.error.code == "idempotency_conflict"

    assert (declared.runs(), declared.rows("SELECT COUNT(*) FROM omnivia_idempotency_claims")) == counted
    assert len(declared.observations()) == 1 and len(declared.posted()) == 1
    assert len(declared.woken) == woken


# --- slice 6: the missed rule -----------------------------------------------------------


def test_missed_occurrences_are_skipped_and_recorded_once_by_default(declared: Workspace) -> None:
    declared.at(D1 + 2 * DAY + timedelta(hours=2))  # asleep across three occurrences
    declared.dispatcher().run_pass()
    declared.dispatcher().run_pass()

    assert declared.posted() == []
    assert declared.records() == [("missed", us(D1), us(D1 + 2 * DAY), 3, None)]
    # The next occurrence is posted normally.
    declared.at(D1 + 3 * DAY + timedelta(seconds=2))
    declared.dispatcher().run_pass()
    assert len(declared.posted()) == 1
    assert declared.observations() == [(us(D1 + 3 * DAY), "accepted", None, 1, 1)]


def test_one_coalesced_catch_up_inside_the_declared_window_and_never_run_all(ws: Workspace) -> None:
    response = ws.declare(spec(catch_up_window_ms=3 * 3_600_000))
    assert isinstance(response, SuccessResponseEnvelope), response
    ws.at(D1 + 2 * DAY + timedelta(hours=2))
    ws.dispatcher().run_pass()

    assert len(ws.posted()) == 1 and ws.runs() == 2  # the human send, and one catch-up
    assert ws.observations() == [(us(D1 + 2 * DAY), "accepted", None, 1, 1)]
    assert ws.records() == [("missed", us(D1), us(D1 + DAY), 2, None)]


def test_a_catch_up_outside_its_window_is_missed(ws: Workspace) -> None:
    assert isinstance(ws.declare(spec(catch_up_window_ms=3_600_000)), SuccessResponseEnvelope)
    ws.at(D1 + timedelta(hours=2))
    ws.dispatcher().run_pass()
    assert ws.posted() == []
    assert ws.records() == [("missed", us(D1), us(D1), 1, None)]


# --- A12: the scheduled-run profile at each of its limits -----------------------------------


def _end_run(workspace: Workspace, due: datetime) -> None:
    """The occurrence's turn is claimed and its Run ends: its exposure is over."""
    (run,) = workspace.rows(
        f"SELECT run_id FROM {OBSERVATIONS} WHERE occurred_at_us = ? AND run_id IS NOT NULL", us(due)
    )[0]
    _claim(workspace, workspace.holder, due)
    with fenced_transaction(
        workspace.connection, workspace.holder.identity, workspace_id=WS,
        fencing_generation=workspace.holder.generation,
    ):
        assert record_run_terminal(
            workspace.connection, workspace_id=WS, run_id=run, attempt_id=f"{_key(workspace, due)}.att1",
            terminal_state="succeeded", now_us=us(workspace.clock.wall_time()),
        )


def test_an_incomplete_profile_posts_and_records_nothing_and_the_occurrence_is_missed(
    declared: Workspace,
) -> None:
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher(profile=SCHEDULED_RUN_V1).run_pass()
    assert declared.posted() == [] and declared.observations() == [] and declared.records() == []

    declared.at(D1 + timedelta(hours=2))  # too late to post: the missed rule records it
    declared.dispatcher(profile=SCHEDULED_RUN_V1).run_pass()
    assert declared.posted() == []
    assert declared.records() == [("missed", us(D1), us(D1), 1, None)]


def test_the_daily_ceiling_withholds_the_next_post_until_24_hours_have_passed(ws: Workspace) -> None:
    assert isinstance(ws.declare(spec(rrule="FREQ=DAILY;BYHOUR=9,10;BYMINUTE=0")), SuccessResponseEnvelope)
    one_a_day = replace(PROFILE, runs_per_day=1)
    ws.at(D1 + timedelta(seconds=5))
    ws.dispatcher(profile=one_a_day).run_pass()
    _end_run(ws, D1)  # so the slot is free and only the daily ceiling can hold the 10:00 post

    ten = D1 + timedelta(hours=1)
    ws.at(ten + timedelta(seconds=5))
    ws.dispatcher(profile=one_a_day).run_pass()
    assert len(ws.posted()) == 1 and ws.records() == []  # withheld, nothing recorded yet
    ws.at(ten + timedelta(minutes=30))
    ws.dispatcher(profile=one_a_day).run_pass()
    assert ws.records() == [("missed", us(ten), us(ten), 1, None)]  # never caught up

    ws.at(D1 + DAY + timedelta(seconds=6))  # the first post is now more than 24 hours old
    ws.dispatcher(profile=one_a_day).run_pass()
    assert len(ws.posted()) == 2
    assert ws.observations()[-1] == (us(D1 + DAY), "accepted", None, 1, 1)


def test_one_execution_slot_holds_another_schedule_s_occurrence(declared: Workspace) -> None:
    assert isinstance(declared.declare(trigger_id="evening-brief"), SuccessResponseEnvelope)
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()  # `evening-brief` sorts first, posts, and holds the slot

    assert len(declared.posted()) == 1
    assert declared.observations() == [(us(D1), "dead_lettered", "automation_concurrency", 0, 0)]


def test_a_trigger_re_declared_without_its_schedule_still_holds_the_slot(declared: Workspace) -> None:
    """Its last post's run is still unresolved, so another schedule's occurrence waits."""
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()  # `morning-brief` posts; its run stays `admitted`
    assert isinstance(
        declared.declare(carried=False, configuration_digest="sha256:" + "d" * 64), SuccessResponseEnvelope
    )
    assert [declaration.trigger_id for declaration, _ in list_current_schedules(
        declared.connection, workspace_id=WS
    )] == [], "the premise: no current schedule names morning-brief"
    assert isinstance(declared.declare(trigger_id="evening-brief"), SuccessResponseEnvelope)

    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert len(declared.posted()) == 1
    assert declared.rows(
        f"SELECT delivery_status, delivery_reason FROM {OBSERVATIONS} WHERE trigger_id = 'evening-brief'"
    ) == [("dead_lettered", "automation_concurrency")]


def test_a_schedule_s_catch_up_window_counts_only_up_to_the_profile_ceiling(ws: Workspace) -> None:
    assert isinstance(ws.declare(spec(catch_up_window_ms=3 * 3_600_000)), SuccessResponseEnvelope)
    ws.at(D1 + timedelta(hours=2))  # inside the declared 3 hours, past the profile's 1 hour
    ws.dispatcher(profile=replace(PROFILE, catch_up_window_ms=3_600_000)).run_pass()
    assert ws.posted() == []
    assert ws.records() == [("missed", us(D1), us(D1), 1, None)]


def test_the_dispatcher_is_not_built_under_a_profile_whose_digest_is_not_approved() -> None:
    """A12: the owner approves the ceilings before activation, and none is approved yet."""

    def build(profile: ScheduledRunProfile) -> ScheduleDispatcher:
        return ScheduleDispatcher(
            service=None,
            workspace_id=WS,
            clock=FakeClock(),
            chat=lambda _resolve: None,
            current_session=lambda _principal: None,
            on_time_us=ON_TIME_US,
            profile=profile,
        )

    for profile in (SCHEDULED_RUN_V1, PROFILE):
        with pytest.raises(ProfileNotApproved, match=profile.digest()):
            build(profile)
    # The same construction, with only the approval changed, is built; approving one digest
    # approves no other.
    with patch.object(scheduled_run_profile, "APPROVED_PROFILE_DIGESTS", frozenset({PROFILE.digest()})):
        assert build(PROFILE).profile is PROFILE
        with pytest.raises(ProfileNotApproved):
            build(SCHEDULED_RUN_V1)


# --- slice 6: cancellation ----------------------------------------------------------------


def test_a_pause_committed_before_the_post_wins_and_is_never_caught_up(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))

    def pause_then_build(resolve: Any) -> Any:
        declared.move("paused")  # commits after the pass read `active`, before the post
        return declared.chat(resolve)

    declared.dispatcher(chat=pause_then_build).run_pass()
    assert declared.posted() == [] and declared.observations() == []

    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()  # still paused: nothing
    declared.at(D1 + DAY + timedelta(hours=1))
    declared.move("active")
    declared.dispatcher().run_pass()
    assert declared.posted() == [] and declared.records() == []

    declared.at(D1 + 2 * DAY + timedelta(seconds=1))
    declared.dispatcher().run_pass()
    assert declared.observations() == [(us(D1 + 2 * DAY), "accepted", None, 1, 1)]


def test_a_declaration_committed_before_the_post_wins_over_the_old_schedule(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))

    def redeclare_then_build(resolve: Any) -> Any:
        assert isinstance(declared.declare(spec(message_text="A different message.")), SuccessResponseEnvelope)
        return declared.chat(resolve)

    declared.dispatcher(chat=redeclare_then_build).run_pass()
    assert declared.posted() == [] and declared.observations() == []
    # The new declaration counts from its own instant: D1 preceded it.
    declared.dispatcher().run_pass()
    assert declared.posted() == []
    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert [text for _type, _author, text, _provenance in declared.posted()] == ["A different message."]


def test_one_schedule_failing_mid_pass_is_returned_and_skips_no_other(declared: Workspace) -> None:
    assert isinstance(declared.declare(trigger_id="night-brief"), SuccessResponseEnvelope)
    declared.at(D1 + DAY + timedelta(seconds=5))  # for both: D1 missed, D1 + 1 day on time
    first = [True]  # morning-brief sorts first

    def redeclare_first(principal: str) -> Any:
        if first:
            first.clear()  # mid-pass: morning-brief's missed record now has no schedule to name
            unscheduled = declared.declare(carried=False, configuration_digest="sha256:" + "a" * 64)
            assert isinstance(unscheduled, SuccessResponseEnvelope), unscheduled
        return chat_family_session(principal_id=principal, installation_id=INSTALLATION_ID, workspace_id=WS)

    failed = declared.dispatcher(session=redeclare_first).run_pass()
    assert [(trigger, type(error)) for trigger, error in failed] == [(TRIGGER_ID, sqlite3.IntegrityError)]
    assert declared.rows(f"SELECT trigger_id, record_kind FROM {RECORDS}") == [("night-brief", "missed")]
    assert len(declared.posted()) == 1 and declared.observations() == []


def test_a_disabled_schedule_dispatches_nothing_again(declared: Workspace) -> None:
    declared.move("disabled")
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert declared.posted() == [] and declared.observations() == [] and declared.records() == []


# --- slice 6: current authorisation -------------------------------------------------------


def test_revoked_authority_refuses_the_occurrence_once_and_posts_nothing(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher(session=lambda _principal: None).run_pass()
    declared.at(D1 + DAY + timedelta(seconds=5))

    def no_chat_command(principal: str) -> Any:
        granted = chat_family_session(principal_id=principal, installation_id=INSTALLATION_ID, workspace_id=WS)
        return replace(granted, operations=frozenset({"chat.events"}))

    declared.dispatcher(session=no_chat_command).run_pass()
    declared.dispatcher(session=no_chat_command).run_pass()

    assert declared.posted() == []
    assert declared.records() == [
        ("refused", us(D1), us(D1), 1, "authority_not_current"),
        ("refused", us(D1 + DAY), us(D1 + DAY), 1, "authority_not_current"),
    ]
    # Authority restored, the next occurrence posts.
    declared.at(D1 + 2 * DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert len(declared.posted()) == 1


def test_a_lost_conversation_refuses_the_occurrence(declared: Workspace) -> None:
    archived = declared.chat().dispatch(
        chat_harness._request(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "commandId": "cmd-sched-archive",
                "workspaceId": WS,
                "conversationId": CONVERSATION_ID,
                "actorId": PRINCIPAL,
            },
            command_name="ArchiveConversation",
            idempotency_key="cmd-sched-archive",
            request_id="req-sched-archive",
            expected_conversation=None,
        )
    )
    assert isinstance(archived, SuccessResponseEnvelope), archived
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert declared.posted() == []
    assert declared.records() == [("refused", us(D1), us(D1), 1, "conversation_unavailable")]


# --- trigger.ingest cannot reach a schedule -------------------------------------------------


def _ingest(workspace: Workspace, key: str, *, occurred_at: str | None = None) -> Any:
    values: dict[str, Any] = {
        "project_id": PROJECT_ID,
        "workflow_id": "chat.turn",
        "trigger_id": TRIGGER_ID,
        "event_id": f"evt-{key}",
        "event_idempotency_key": key,
        "event_type": EVENT_TYPE,
        "envelope_digest": "sha256:" + "e" * 64,
    }
    if occurred_at is not None:
        values["occurred_at"] = occurred_at
    return workspace.trigger_call("trigger.ingest", values)


def _refused(response: Any) -> bool:
    return isinstance(response, ErrorResponseEnvelope) and response.error.code == "invalid_request"


def test_a_scheduled_trigger_admits_no_ingested_stimulus(declared: Workspace) -> None:
    # Each would release the overlap hold, silence the schedule, or take D1's key and abort
    # the pass. Each is refused and writes nothing.
    declared.at(D1 - timedelta(hours=1))
    assert _refused(_ingest(declared, "external-stimulus-1"))
    assert _refused(_ingest(declared, "sched-poison", occurred_at="2099-01-01T00:00:00Z"))
    assert _refused(_ingest(declared, _key(declared, D1)))
    assert declared.observations() == []

    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert declared.observations() == [(us(D1), "accepted", None, 1, 1)]
    declared.at(D1 + timedelta(minutes=10))
    assert _refused(_ingest(declared, "external-stimulus-2"))
    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert len(declared.posted()) == 1
    assert declared.observations()[-1] == (us(D1 + DAY), "dead_lettered", "automation_concurrency", 0, 0)


def test_a_key_admitted_before_a_schedule_is_declared_cannot_silence_it(ws: Workspace) -> None:
    unscheduled = ws.declare(carried=False, configuration_digest="sha256:" + "a" * 64)
    assert isinstance(unscheduled, SuccessResponseEnvelope), unscheduled
    assert _refused(_ingest(ws, "sched-poison", occurred_at="2099-01-01T00:00:00Z"))
    assert _refused(_ingest(ws, _squatted_key(D1)))
    assert isinstance(ws.declare(), SuccessResponseEnvelope)

    ws.at(D1 + timedelta(seconds=5))
    ws.dispatcher().run_pass()
    assert len(ws.posted()) == 1 and ws.observations() == [(us(D1), "accepted", None, 1, 1)]


def test_a_stimulus_ingested_between_declarations_does_not_release_the_hold(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()  # D1's run is pending
    declared.at(D1 + timedelta(minutes=10))
    assert isinstance(
        declared.declare(carried=False, configuration_digest="sha256:" + "a" * 64), SuccessResponseEnvelope
    )
    accepted = _ingest(declared, "external-stimulus-1")
    assert isinstance(accepted, SuccessResponseEnvelope) and accepted.result["delivery_status"] == "accepted"
    assert isinstance(declared.declare(), SuccessResponseEnvelope)

    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert len(declared.posted()) == 1
    assert declared.observations()[-1] == (us(D1 + DAY), "dead_lettered", "automation_concurrency", 0, 0)


def test_no_chat_caller_can_take_an_occurrences_key(declared: Workspace) -> None:
    # Were an occurrence key ever known ahead of its post (it is a digest over a secret nonce),
    # taken as a command id (here or in another Conversation), a new message id or an
    # idempotency key it would make the post fail on a unique id or answer
    # idempotency_conflict, and the occurrence go missed. The door reserves the prefix too.
    key = _key(declared, D1)
    declared.at(D1 - timedelta(hours=1))
    probe = declared.dispatcher()
    schedule = parse_schedule(TriggerSchedule.from_wire(spec(message_text="human text")))
    head = probe._head(CONVERSATION_ID)
    door = declared.chat()

    def human(command_id: str, idempotency_key: str, **fields: Any) -> Any:
        request = probe._request(command_id, PRINCIPAL, schedule, head)
        command = {**request.input["command"], **fields}
        return door.dispatch(
            replace(
                request,
                metadata=replace(request.metadata, idempotency_key=idempotency_key),
                input={**request.input, "command": command},
            )
        )

    created = door.dispatch(
        chat_harness._request(
            chat_harness._create_conversation_command(
                command_id="cmd-other-create", actor_id=PRINCIPAL, requestedAt="2026-11-06T12:00:00Z"
            ),
            command_name="CreateConversation",
            idempotency_key="cmd-other-create",
            request_id="req-other-create",
            expected_conversation=None,
        )
    )
    assert isinstance(created, SuccessResponseEnvelope), created
    refused = [
        human(key, "idem-human-1"),
        human("cmd-human-2", key),
        human("cmd-human-3", "idem-human-3", newMessageId=f"{key}.msg"),
        door.dispatch(
            chat_harness._request(
                chat_harness._first_send_command(
                    command_id=key, conversation_id="cmd-other-create.conv", actor_id=PRINCIPAL
                ),
                idempotency_key="idem-other-first",
                request_id="req-other-first",
                expected_conversation=None,
            )
        ),
        door.dispatch(  # not only SubmitMessage: every command's id is reserved
            chat_harness._request(
                chat_harness._create_conversation_command(
                    command_id="sched-other-create", actor_id=PRINCIPAL, requestedAt="2026-11-06T12:00:00Z"
                ),
                command_name="CreateConversation",
                idempotency_key="idem-sched-create",
                request_id="req-sched-create-2",
                expected_conversation=None,
            )
        ),
    ]
    assert [response.error.code for response in refused if isinstance(response, ErrorResponseEnvelope)] == [
        "invalid_request"
    ] * len(refused)

    declared.at(D1 + timedelta(seconds=5))
    assert declared.dispatcher().run_pass() == ()
    assert declared.posted() == [("service", PRINCIPAL, spec()["message_text"], "human")]
    assert declared.observations() == [(us(D1), "accepted", None, 1, 1)]


def test_a_caller_who_knows_the_schedule_cannot_compute_an_occurrences_key(ws: Workspace) -> None:
    # The two squats a nonce-less key allowed: the branch a first post opens, and the Run
    # logical key, which 0018 holds unique across the workspace.
    squat = _squatted_key(D1)
    door = ws.chat()
    created = door.dispatch(
        chat_harness._request(
            chat_harness._create_conversation_command(
                command_id="cmd-unopened", actor_id=PRINCIPAL, requestedAt="2026-11-06T12:00:00Z"
            ),
            command_name="CreateConversation",
            idempotency_key="cmd-unopened",
            request_id="req-unopened",
            expected_conversation=None,
        )
    )
    assert isinstance(created, SuccessResponseEnvelope), created
    # Its post is the Conversation's first send, so it opens the branch `<key>.br`.
    assert isinstance(ws.declare(spec(conversation_id="cmd-unopened.conv")), SuccessResponseEnvelope)
    conversation = read_conversation(ws.connection, workspace_id=WS, conversation_id=CONVERSATION_ID)
    assert conversation is not None
    amended = door.dispatch(
        chat_harness._request(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "commandId": "cmd-squat-branch",
                "workspaceId": WS,
                "conversationId": CONVERSATION_ID,
                "actorId": PRINCIPAL,
                "sourceMessageId": "cmd-sched-first.msg",
                "newMessageId": "msg-squat-branch",
                "newBranchId": f"{squat}.br",
                "editableParts": [{"type": "text", "payload": {"text": "squatting"}}],
                "attachmentReferences": [],
                "contextReferences": [],
                "requestedAt": "2026-11-06T13:00:00Z",
            },
            command_name="CommitMessageAmendment",
            idempotency_key="cmd-squat-branch",
            request_id="req-squat-branch",
            expected_conversation={
                "conversation_id": CONVERSATION_ID,
                "graph_revision": conversation.graph_revision,
                "latest_conversation_sequence": 1,
            },
        )
    )
    assert isinstance(amended, SuccessResponseEnvelope), amended
    workflows = t0693.dispatcher(ws.holder, releases=(t0693.release(),), workspace_id=WS)
    started = t0693.start(workflows, idempotency_key=squat, workspace_id=WS)
    assert isinstance(started, SuccessResponseEnvelope), started

    ws.at(D1 + timedelta(seconds=5))
    assert ws.dispatcher().run_pass() == ()
    assert len(ws.posted()) == 1 and ws.observations() == [(us(D1), "accepted", None, 1, 1)]
    assert _key(ws, D1) != squat


def test_each_declaration_draws_its_own_secret_nonce(ws: Workspace, tmp_path: Path) -> None:
    # A twin workspace: the same workspace id, trigger, schedule and due instant. Only the
    # nonce can tell the two occurrence keys apart.
    path = tmp_path / "twin.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WS)
    twin = Workspace(m1.take_ownership(path, workspace_id=WS))
    try:
        _open_conversation(twin)
        keys = []
        for workspace in (ws, twin):
            assert isinstance(workspace.declare(), SuccessResponseEnvelope)
            workspace.at(D1 + timedelta(seconds=5))
            assert workspace.dispatcher().run_pass() == ()
            keys += [key for (key,) in workspace.rows(f"SELECT idempotency_key FROM {OBSERVATIONS}")]
    finally:
        twin.connection.close()
    assert len(keys) == 2 and keys[0] != keys[1]
    # A declaration that changes the schedule draws a new one.
    assert isinstance(ws.declare(spec(message_text="A different message.")), SuccessResponseEnvelope)
    nonces = [nonce for (nonce,) in ws.rows(f"SELECT occurrence_nonce FROM {SCHEDULES}")]
    assert len(nonces) == 2 and nonces[0] != nonces[1]


def test_no_read_projects_the_nonce(declared: Workspace) -> None:
    """Every trigger read and result, and every other stored value, lacks every nonce.

    The trigger CLI and MCP tools render these same results (the trigger parity suites), and
    every other read is built from rows this scans, so none of them can carry it either.
    """
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()  # an accepted post
    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()  # a dead letter, since D1's run is pending
    binding = {"project_id": PROJECT_ID, "workflow_id": "chat.turn"}
    answers = [
        declared.declare(spec(message_text="A different message.")),
        declared.trigger_call(
            "trigger.lifecycle",
            {**binding, "trigger_id": TRIGGER_ID, "subscription_state": "paused", "reason": "subscription.paused"},
        ),
        declared.trigger_call("trigger.health", {**binding, "trigger_id": TRIGGER_ID, "observation_limit": 50}),
        declared.trigger_call("trigger.health", {**binding, "observation_limit": 50}),
        _ingest(declared, "external-stimulus-1"),
    ]
    nonces = [nonce for (nonce,) in declared.rows(f"SELECT occurrence_nonce FROM {SCHEDULES}")]
    assert len(nonces) == 2
    for answer in answers:
        shown = json.dumps(answer.result if isinstance(answer, SuccessResponseEnvelope) else answer.error.to_wire())
        assert not any(nonce in shown for nonce in nonces), shown
    for (table,) in declared.rows("SELECT name FROM sqlite_master WHERE type = 'table'"):
        columns = [
            column
            for _cid, column, *_rest in declared.rows(f'PRAGMA table_info("{table}")')
            if (table, column) != (SCHEDULES, "occurrence_nonce")
        ]
        selected = ", ".join(f'"{column}"' for column in columns)
        for row in declared.rows(f'SELECT {selected} FROM "{table}"'):
            assert not any(nonce in repr(row) for nonce in nonces), table
    ((_declaration, record),) = list_current_schedules(declared.connection, workspace_id=WS)
    assert record.occurrence_nonce == nonces[-1] and nonces[-1] not in repr(record)


def _mcp_authoring_session(principal: str) -> AuthenticatedSession:
    """An installed MCP authoring principal's grant, as `InstalledMcpAuthority.authenticate` builds it."""
    held = {kind: frozenset(g.value for g in AUTHORING_POLICY if g.kind is kind) for kind in McpGrantKind}
    return AuthenticatedSession(
        principal_id=principal,
        roles=held[McpGrantKind.ROLE],
        installations=frozenset(),
        workspaces=frozenset({WS}),
        operations=held[McpGrantKind.OPERATION],
        scopes=held[McpGrantKind.SCOPE],
        purposes=held[McpGrantKind.PURPOSE],
        capabilities=tuple(
            CapabilityRef(id=g.value, version=str(g.version))
            for g in AUTHORING_POLICY
            if g.kind is McpGrantKind.CAPABILITY
        ),
    )


def test_a_schedule_an_mcp_principal_declares_is_refused_and_recorded_at_every_dispatch(ws: Workspace) -> None:
    # The declaring grant is the trigger family's, which never carries chat authority, so the
    # check cannot sit at declaration: every dispatch refuses it, visibly, instead.
    mcp = _mcp_authoring_session("mcp-authoring-principal")
    assert "trigger.declare" in mcp.operations and "chat.command" not in mcp.operations
    declared = ws.declare(session=mcp)
    assert isinstance(declared, SuccessResponseEnvelope), declared
    assert ws.rows(f"SELECT principal_id FROM {SCHEDULES}") == [("mcp-authoring-principal",)]

    ws.at(D1 + timedelta(seconds=5))
    ws.dispatcher(session=_mcp_authoring_session).run_pass()  # its own current grant
    ws.at(D1 + DAY + timedelta(seconds=5))
    ws.dispatcher(session=lambda _principal: None).run_pass()  # or none at all
    assert ws.posted() == [] and ws.observations() == []
    assert ws.records() == [
        ("refused", us(D1), us(D1), 1, "authority_not_current"),
        ("refused", us(D1 + DAY), us(D1 + DAY), 1, "authority_not_current"),
    ]


# --- slice 6: restart and overlap ---------------------------------------------------------


def _claim(workspace: Workspace, holder: m1.Owned, due: datetime) -> None:
    """The generation worker takes the scheduled turn: its Run is `running`."""
    key = _key(workspace, due)
    claim_queued_generation(
        workspace.connection, holder.identity, workspace_id=WS, fencing_generation=holder.generation,
        queued_submission_id=f"{key}.sub", generation_job_id=f"{key}.gen",
        generation_attempt_id=f"{key}.att1", trigger_message_id=f"{key}.msg",
        lease_owner="worker-before-restart", now_us=us(workspace.clock.wall_time()),
    )


def test_an_unresolved_earlier_run_holds_the_next_occurrence(declared: Workspace) -> None:
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()  # the first run is still `admitted`: pending

    assert len(declared.posted()) == 1
    assert declared.observations() == [
        (us(D1), "accepted", None, 1, 1),
        (us(D1 + DAY), "dead_lettered", "automation_concurrency", 0, 0),
    ]
    # Once the earlier run has ended, the next occurrence posts.
    (run,) = declared.rows(f"SELECT run_id FROM {OBSERVATIONS} WHERE run_id IS NOT NULL")[0]
    _claim(declared, declared.holder, D1)
    with fenced_transaction(
        declared.connection, declared.holder.identity, workspace_id=WS,
        fencing_generation=declared.holder.generation,
    ):
        assert record_run_terminal(
            declared.connection, workspace_id=WS, run_id=run, attempt_id=f"{_key(declared, D1)}.att1",
            terminal_state="succeeded", now_us=us(declared.clock.wall_time()),
        )
    declared.at(D1 + 2 * DAY + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    assert len(declared.posted()) == 2
    assert declared.observations()[-1] == (us(D1 + 2 * DAY), "accepted", None, 1, 1)


def test_a_restart_leaves_an_in_flight_turn_running_never_reruns_it_and_it_holds_the_next(
    declared: Workspace,
) -> None:
    declared.at(D1 + timedelta(seconds=5))
    declared.dispatcher().run_pass()
    declared.at(D1 + timedelta(seconds=6))
    _claim(declared, declared.holder, D1)  # mid-stream when the process dies

    restarted = _takeover(declared.holder, "svc-sched-restarted")
    recovery = recover_runtime_startup(
        RuntimeScheduler(declared.connection, restarted.identity, WS, restarted.generation, declared.clock)
    )
    job = f"{_key(declared, D1)}.gen"
    assert [(item.job_id, item.classification) for item in recovery.jobs if item.job_id == job] == [
        (job, CLASSIFICATION_NO_OPEN_ATTEMPT)
    ]
    assert declared.rows(
        "SELECT state FROM omnivia_chat_generation_jobs WHERE generation_job_id = ?", job
    ) == [("running",)]
    assert declared.rows("SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", job) == [("queued",)]

    declared.dispatcher(holder=restarted).run_pass()  # the same occurrence is not re-posted
    declared.at(D1 + DAY + timedelta(seconds=5))
    declared.dispatcher(holder=restarted).run_pass()

    assert len(declared.posted()) == 1
    assert declared.observations()[-1] == (us(D1 + DAY), "dead_lettered", "automation_concurrency", 0, 0)
    assert declared.rows(
        "SELECT state FROM omnivia_chat_generation_jobs WHERE generation_job_id = ?", job
    ) == [("running",)]


def test_a_clock_moved_back_dispatches_nothing_until_it_passes_the_last_record(declared: Workspace) -> None:
    # D1 is missed; D1 + 1 day is on time, but its post fails (no generation executor), so
    # the pass leaves the gap record and nothing for D1 + 1 day.
    def no_executor(resolve: Any) -> Any:
        return build_chat_application_dispatcher(
            service=declared.holder, principal_id=PRINCIPAL, installation_id=INSTALLATION_ID,
            workspace_id=WS, fallback=chat_harness._fallback(), clock=declared.clock,
            resolve_command=resolve, execute_generation=None,
        )

    declared.at(D1 + DAY + timedelta(seconds=30))
    declared.dispatcher(chat=no_executor).run_pass()
    assert declared.records() == [("missed", us(D1), us(D1), 1, None)]
    assert declared.observations() == []

    # The clock steps back, still after D1 + 1 day and inside its on-time window.
    declared.at(D1 + DAY + timedelta(seconds=10))
    declared.dispatcher().run_pass()
    declared.at(D1 - timedelta(hours=30))
    declared.dispatcher().run_pass()
    assert declared.posted() == [] and declared.observations() == []

    # Once it passes the last record, the occurrence is posted.
    declared.at(D1 + DAY + timedelta(seconds=31))
    declared.dispatcher().run_pass()
    assert declared.observations() == [(us(D1 + DAY), "accepted", None, 1, 1)]


# --- activation is out of scope -----------------------------------------------------------


def test_nothing_in_production_constructs_or_runs_the_dispatcher() -> None:
    source = Path(__file__).resolve().parents[3] / "src" / "omnivia_core_runtime"
    callers = sorted(
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if path.name != "trigger_dispatch.py"
        and any(name in path.read_text() for name in ("ScheduleDispatcher", "run_pass", "_scheduled_resolver"))
    )
    assert callers == []
