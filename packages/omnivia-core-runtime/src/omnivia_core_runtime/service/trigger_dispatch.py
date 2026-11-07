"""The schedule dispatcher and its enqueue seam (R151 schedule slices 3 and 6).

Owner decisions A10 (the scheduling design and its missed rule) and A11 (the first
schedule is a chat turn with no external effects, posted by Core as a `service` author
with `human` text provenance, into the Conversation chosen when the schedule was made).

**Built, not switched on.** Nothing in production constructs a :class:`ScheduleDispatcher`
or calls :meth:`ScheduleDispatcher.run_pass`: no poll, no `main.py` hook, no caller.
Activation is slice 8, after B2 step 6 and the scheduled-run profile, and it is refused under a
profile whose digest the owner has not approved (`ProfileNotApproved`, at construction): none is
approved yet. `trigger.declare` imports only :func:`parse_schedule` and :func:`schedule_digest`
from here, to refuse a schedule this dispatcher could not evaluate.

**Choices A10 and A11 left to Core**, named here and in the trigger telemetry design note:

- *Branch.* The post goes to the Conversation's default branch, stated at its current head
  (`expectedHeadMessageId`, `expectedHeadVersion`), so a send that moved the head first
  refuses the post; a Conversation with no default branch yet has it opened by the post.
- *Author.* The message's `authorType` is `service` and its `authorId` is the declaring
  human principal's id (the command's `actorId`): Core posts, on that person's behalf,
  under that person's current authority. The text's provenance stays `human`.
- *Audit principal.* The dispatcher's own `missed` and `refused` writes are audited as
  `core-service`, the actor Core's ingestion, import and legacy import already write as,
  under an operation outside the catalogue. The post itself is audited as the
  `chat.command` it is, for the declaring principal.

One pass, per schedule whose subscription is `active`:

1. **Due time.** Each occurrence is identified by its due instant, computed in the
   schedule's zone with RFC 5545's rules (a gap time takes the offset before the gap; a
   repeated time names its first occurrence) and kept as UTC microseconds.
   :func:`occurrences` yields each instant once.
2. **Which occurrences.** Those after the latest one already handled and not before the
   later of the declaration and the subscription's last move to `active`, so nothing due
   during a pause is caught up. A clock that reads earlier than the trigger's last record
   dispatches nothing until it passes it (0043 and 0091 refuse a regression).
3. **Missed rule (A10).** Only the latest due occurrence can be posted, and only while it
   is at most `on_time_us` late, or at most the schedule's own `catch_up_window_ms` (the
   one coalesced catch-up). Every other due occurrence is skipped and recorded once, as
   one `missed` gap. Never run-all.
4. **Current authority, at every dispatch.** The chat-turn release must still be the one
   declared, `current_session` must still hold authority for the declaring principal (and
   the chat front door re-checks it, `chat.command` grant included), and the Conversation
   must be active with an open default branch. A failure is one `refused` record.
5. **Overlap.** While the trigger's previous accepted run is unresolved (`pending`,
   `in_progress`, `uncertain` or `unknown`), the occurrence is dead-lettered as
   `automation_concurrency`: an earlier run whose exposure has not ended holds the next.
   **The scheduled-run profile (A12)** bounds the rest: while the workspace's unresolved
   scheduled runs fill its execution slots the occurrence is dead-lettered the same way; while
   the profile is incomplete, or the workspace posted its daily ceiling in the last 24 hours,
   it is withheld, records nothing, and is missed once it is too late; and a schedule's
   catch-up window counts only up to the profile's ceiling.
6. **The enqueue seam (slice 3).** One `chat.command` `SubmitMessage` for the principal,
   keyed by one key per (declaration, due instant), used as the command id, the request's
   idempotency key and the observation's event key. The key is a digest over the schedule
   row's secret nonce (0091), which no read projects, so nobody can compute it before the
   post and take its ids, branch, idempotency claim or Run logical key. Its callback re-reads the
   subscription inside the command's own fenced transaction (a committed pause wins),
   posts the message as a `service` author, admits the chat turn's Run, and records the
   accepted observation linked to that generation job and Run -- all one commit, so no
   crash can leave a posted occurrence unrecorded. A second dispatch of the same
   occurrence is the seam's replay, or an idempotency refusal, and starts nothing.

**Isolation.** One schedule's failure (a declaration committed mid-pass, say, that leaves its
next record no schedule to name) ends only its own dispatch: :meth:`ScheduleDispatcher.run_pass`
returns it with its error and goes on, and the next pass decides it again. Only a fencing
failure ends the pass.

**Restart.** Nothing is held in memory: the next pass reads how far it got from its own
durable records, so a re-run is a no-op for every handled occurrence. A scheduled chat turn
committed but not yet claimed is picked up once by the next generation worker (its claim is
a compare-and-set). One that was mid-stream stays `running`: startup recovery classifies its
carrying job `no_open_attempt` and leaves it, no production caller recovers its lease, and a
chat-turn job has `max_attempts` 1, so it is never re-run. Its Run stays unresolved and so
holds every later occurrence (step 5) until it is reconciled.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from typing import Any, Final
from zoneinfo import ZoneInfo

import pytz  # type: ignore[import-untyped,unused-ignore]

from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION
from omnivia_core.contracts.v1 import (
    CONTRACT_VERSION,
    ERROR_CODE_AUTHENTICATION_REQUIRED,
    ERROR_CODE_AUTHORIZATION_DENIED,
    ERROR_CODE_CAPABILITY_NOT_GRANTED,
    ERROR_CODE_CONFLICT,
    ERROR_CODE_INVALID_PURPOSE,
    ERROR_CODE_WORKSPACE_NOT_GRANTED,
    CapabilityRequirement,
    ClientIdentity,
    ErrorResponseEnvelope,
    PrincipalClaim,
    RequestEnvelope,
    RequestMetadata,
    TriggerSchedule,
    get_operation_metadata,
    to_canonical_json,
)
from omnivia_core_runtime.ownership.fencing import FencingError, fenced_transaction
from omnivia_core_runtime.ownership.identity import Clock
from omnivia_core_runtime.service.authorization import AuthenticatedSession
from omnivia_core_runtime.service.chat_command import ChatCommand
from omnivia_core_runtime.service.chat_submit import (
    SUBMIT_MESSAGE_COMMAND,
    resolve_chat_command,
)
from omnivia_core_runtime.service.chat_turn_run_admission import run_for_generation_job
from omnivia_core_runtime.service.chat_turn_workflow import (
    CHAT_TURN_WORKFLOW_ID,
    chat_turn_plan,
)
from omnivia_core_runtime.service.mutation import (
    MUTATION_PURPOSES,
    MutationSettlementContext,
)
from omnivia_core_runtime.service.operations import (
    OperationContext,
    application_refusal,
)
from omnivia_core_runtime.service.scheduled_run_profile import (
    DAY_US,
    REASON_CONCURRENCY,
    ScheduledRunProfile,
    admit_occurrence,
    catch_up_us,
    require_approved_profile,
)
from omnivia_core_runtime.storage.chat import (
    MAX_EDITABLE_PARTS_JSON_BYTES,
    ChatWriter,
    read_branch,
    read_conversation,
    storable_editable_parts,
)
from omnivia_core_runtime.storage.trigger_telemetry import (
    MAX_SCHEDULE_JSON_BYTES,
    SCHEDULE_OCCURRENCE_KEY_PREFIX,
    ObservationView,
    TriggerDeclaration,
    TriggerScheduleRecord,
    count_posted_occurrences,
    list_current_schedules,
    read_latest_accepted_view,
    read_latest_scheduled_views,
    read_schedule_progress,
    read_trigger_telemetry,
    transaction_local_telemetry_writer,
)

__all__ = [
    "Schedule",
    "ScheduleDispatcher",
    "ScheduleInvalid",
    "holds_next_occurrence",
    "occurrence_key",
    "occurrences",
    "parse_schedule",
    "schedule_digest",
]

_CHAT_COMMAND: Final = "chat.command"
#: The dispatcher's own audit events, as `source_capture` writes Core's: a Core actor and
#: an operation outside the catalogue, because no caller asked for them.
_AUDIT_PRINCIPAL: Final = "core-service"
_AUDIT_OPERATION: Final = "trigger.schedule.dispatch"
_AUDIT_PURPOSE: Final = "trigger.schedule"
_CLIENT: Final = ClientIdentity(id="omnivia-core-schedule", version="1.0.0")
#: A response that says the principal no longer holds the authority the post needs.
_AUTHORITY_CODES: Final = frozenset(
    {
        ERROR_CODE_AUTHENTICATION_REQUIRED,
        ERROR_CODE_AUTHORIZATION_DENIED,
        ERROR_CODE_CAPABILITY_NOT_GRANTED,
        ERROR_CODE_INVALID_PURPOSE,
        ERROR_CODE_WORKSPACE_NOT_GRANTED,
    }
)
#: Processing readings whose run may still be having its effect (4 Nov §5): they hold the
#: next occurrence. `unlinked` started nothing, so it holds nothing.
_UNRESOLVED: Final = frozenset({"pending", "in_progress", "uncertain", "unknown"})

_FREQUENCIES: Final = ("DAILY", "WEEKLY")
_RULE_PARTS: Final = frozenset({"FREQ", "INTERVAL", "BYDAY", "BYHOUR", "BYMINUTE"})
_WEEKDAYS: Final = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_NUMBER: Final = re.compile(r"[0-9]{1,4}")
_START: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}")
_IDENTIFIER: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_DAY: Final = timedelta(days=1)

_MESSAGE_NOT_ACTIVE: Final = (
    "the schedule is no longer active, or was declared again, so this occurrence is not posted"
)


class ScheduleInvalid(ValueError):
    """A schedule this dispatcher cannot evaluate, refused at declaration."""


@dataclass(frozen=True, slots=True)
class Schedule:
    """A parsed `TriggerSchedule`: the rule, its zone and start, and what it posts."""

    frequency: str
    interval: int
    by_day: frozenset[int]
    by_hour: tuple[int, ...]
    by_minute: tuple[int, ...]
    zone: ZoneInfo
    start: datetime
    catch_up_us: int
    conversation_id: str
    message_text: str


def _numbers(value: str, ceiling: int, part: str) -> tuple[int, ...]:
    items = value.split(",")
    if not all(_NUMBER.fullmatch(item) and int(item) <= ceiling for item in items):
        raise ScheduleInvalid(f"{part} must list numbers from 0 to {ceiling}")
    return tuple(sorted({int(item) for item in items}))


def _zone(name: str) -> ZoneInfo:
    """The IANA zone from pytz's bundled database, so no platform needs its own."""
    if name not in pytz.all_timezones_set:
        raise ScheduleInvalid("time_zone is not an IANA time zone")
    with pytz.open_resource(name) as handle:
        return ZoneInfo.from_file(handle, key=name)


def parse_schedule(schedule: TriggerSchedule) -> Schedule:
    """The schedule, or :class:`ScheduleInvalid` naming the first thing refused."""
    parts: dict[str, str] = {}
    for item in schedule.rrule.split(";"):
        name, separator, value = item.partition("=")
        if not separator or not value or name in parts:
            raise ScheduleInvalid("rrule is not a list of NAME=VALUE parts")
        parts[name] = value
    unknown = sorted(set(parts) - _RULE_PARTS)
    if unknown:
        raise ScheduleInvalid(f"rrule part {unknown[0]} is not evaluated by Core")
    if parts.get("FREQ") not in _FREQUENCIES:
        raise ScheduleInvalid("rrule FREQ must be DAILY or WEEKLY")
    interval = _numbers(parts.get("INTERVAL", "1"), 9999, "INTERVAL")
    if len(interval) != 1 or interval[0] < 1:
        raise ScheduleInvalid("INTERVAL must be one positive number")
    days = parts["BYDAY"].split(",") if "BYDAY" in parts else []
    if any(day not in _WEEKDAYS for day in days):
        raise ScheduleInvalid("BYDAY must list weekdays from MO to SU")
    if _START.fullmatch(schedule.start) is None:
        raise ScheduleInvalid("start is not a local date and time")
    try:
        # Naive on purpose: DTSTART is a wall time in the zone, attached per occurrence.
        start = datetime.strptime(schedule.start, "%Y-%m-%dT%H:%M:%S")  # noqa: DTZ007
    except ValueError as error:
        raise ScheduleInvalid("start is not a calendar date and time") from error
    window = schedule.catch_up_window_ms or 0
    if isinstance(window, bool) or not 0 <= window <= 86_400_000:
        raise ScheduleInvalid("catch_up_window_ms is not a duration")
    if _IDENTIFIER.fullmatch(schedule.conversation_id) is None:
        raise ScheduleInvalid("conversation_id is malformed")
    # The post's one text part is stored in a queued submission's parts array, which 0029
    # bounds: the tightest of chat's bounds on a submitted text, checked as chat checks it.
    text = schedule.message_text
    try:
        storable = bool(text) and storable_editable_parts([_text_part(text)])
    except UnicodeEncodeError:  # a lone surrogate: not text UTF-8 can carry at all
        storable = False
    if not storable:
        raise ScheduleInvalid(
            "message_text must be text whose posted part fits the "
            f"{MAX_EDITABLE_PARTS_JSON_BYTES} bytes of canonical JSON a queued submission stores"
        )
    if len(to_canonical_json(schedule.to_wire()).encode("utf-8")) > MAX_SCHEDULE_JSON_BYTES:
        raise ScheduleInvalid(
            f"the schedule is larger than the {MAX_SCHEDULE_JSON_BYTES} bytes of canonical JSON "
            "Core stores"
        )
    return Schedule(
        frequency=parts["FREQ"],
        interval=interval[0],
        by_day=frozenset(_WEEKDAYS.index(day) for day in days),
        by_hour=_numbers(parts["BYHOUR"], 23, "BYHOUR") if "BYHOUR" in parts else (),
        by_minute=_numbers(parts["BYMINUTE"], 59, "BYMINUTE") if "BYMINUTE" in parts else (),
        zone=_zone(schedule.time_zone),
        start=start,
        catch_up_us=window * 1000,
        conversation_id=schedule.conversation_id,
        message_text=schedule.message_text,
    )


def _text_part(text: str) -> dict[str, Any]:
    """The post's one text part, as chat stores it."""
    return {"type": "text", "visibility": "standard", "payload": {"text": text}}


def schedule_digest(schedule: TriggerSchedule) -> str:
    """The `configuration_digest` a declaration carrying `schedule` must state."""
    return "sha256:" + sha256(to_canonical_json(schedule.to_wire()).encode("utf-8")).hexdigest()


def _instant_us(local: datetime, zone: ZoneInfo) -> int:
    # fold=0: in a gap, the offset before it; in a repeat, the first (RFC 5545 §3.3.5).
    return (local.replace(tzinfo=zone, fold=0) - _EPOCH) // timedelta(microseconds=1)


def _local_date(instant_us: int, zone: ZoneInfo) -> date:
    return (_EPOCH + timedelta(microseconds=instant_us)).astimezone(zone).date()


def _in_period(schedule: Schedule, day: date) -> bool:
    if schedule.frequency == "DAILY":
        return (day - schedule.start.date()).days % schedule.interval == 0
    first = schedule.start.date() - timedelta(days=schedule.start.weekday())
    week = (day - timedelta(days=day.weekday()) - first).days // 7
    return week % schedule.interval == 0


def occurrences(schedule: Schedule, *, after_us: int, until_us: int) -> list[int]:
    """Every due instant in `(after_us, until_us]`, ascending, each once.

    ponytail: walks the local days of the window, so a window of a year walks a year;
    fine for a pass that runs every few seconds, bound it if a pass ever spans far more.
    """
    days = schedule.by_day
    if not days and schedule.frequency == "WEEKLY":
        days = frozenset({schedule.start.weekday()})
    hours = schedule.by_hour or (schedule.start.hour,)
    minutes = schedule.by_minute or (schedule.start.minute,)
    found: set[int] = set()
    day = max(_local_date(after_us, schedule.zone) - _DAY, schedule.start.date())
    last = _local_date(until_us, schedule.zone) + _DAY
    while day <= last:
        if _in_period(schedule, day) and (not days or day.weekday() in days):
            for hour in hours:
                for minute in minutes:
                    local = datetime.combine(day, time(hour, minute, schedule.start.second))
                    due = _instant_us(local, schedule.zone)
                    if local >= schedule.start and after_us < due <= until_us:
                        found.add(due)
        day += _DAY
    return sorted(found)


def occurrence_key(workspace_id: str, trigger_id: str, nonce: str, due_us: int) -> str:
    """The one key of one occurrence: its command id, idempotency key and event key.

    A digest over the schedule row's secret `nonce` (0091), so nobody who knows only the
    schedule can compute it before the post, and no other caller can take the post's ids,
    branch, idempotency claim or Run logical key.
    """
    digest = sha256(f"{workspace_id}\0{trigger_id}\0{nonce}\0{due_us}".encode()).hexdigest()
    return f"{SCHEDULE_OCCURRENCE_KEY_PREFIX}{digest[:40]}"


def holds_next_occurrence(previous: ObservationView | None) -> bool:
    """Whether the trigger's previous accepted run still holds the next occurrence."""
    return previous is not None and previous.processing in _UNRESOLVED


def _envelope_digest(key: str) -> str:
    return "sha256:" + sha256(key.encode("utf-8")).hexdigest()


#: How one `chat.command` becomes its domain mutation: `handlers.chat.ChatCommandResolver`.
_Resolver = Callable[[Any, OperationContext], ChatCommand | None]


def _scheduled_resolver(
    declaration: TriggerDeclaration, due_us: int, key: str
) -> _Resolver:
    """The enqueue seam: the service-authored post and its accepted observation, in one commit."""

    def resolve(request: Any, context: OperationContext) -> ChatCommand | None:
        if request.command_name != SUBMIT_MESSAGE_COMMAND:
            return None
        command = resolve_chat_command(request, context, author_type="service")
        if command is None:
            return None

        def scheduled(writer: ChatWriter, settlement: MutationSettlementContext) -> Mapping[str, Any]:
            connection, workspace_id = writer.connection, writer.workspace_id
            # Re-read inside the command's fenced transaction: a pause, or a new declaration,
            # committed before this point wins over the dispatch.
            current = read_trigger_telemetry(
                connection,
                workspace_id=workspace_id,
                project_id=declaration.project_id,
                workflow_id=declaration.workflow_id,
                trigger_id=declaration.trigger_id,
                observation_limit=1,
            )
            if (
                current is None
                or current.declaration.declaration_sequence != declaration.declaration_sequence
                or current.subscription.state != "active"
            ):
                raise application_refusal(ERROR_CODE_CONFLICT, _MESSAGE_NOT_ACTIVE)
            result = command(writer, settlement)
            job_id = f"{key}.gen"
            transaction_local_telemetry_writer(connection, workspace_id=workspace_id).record_observation(
                trigger_observation_id=f"tobs-{settlement.claim_id}",
                trigger_id=declaration.trigger_id,
                event_id=key,
                idempotency_key=key,
                event_type=declaration.event_type,
                envelope_digest=_envelope_digest(key),
                occurred_at_us=due_us,
                observed_at_us=settlement.settled_at_us,
                delivery_status="accepted",
                job_id=job_id,
                run_id=run_for_generation_job(
                    connection, workspace_id=workspace_id, generation_job_id=job_id
                ),
                audit_ref=settlement.audit_ref,
            )
            return result

        return scheduled

    return resolve


@dataclass(frozen=True)
class ScheduleDispatcher:
    """One bounded dispatcher pass over a workspace's schedules. Not wired anywhere.

    `service` is the workspace-owning service (its `connection`, `identity` and
    `generation`). `chat` builds the chat front door around a resolver, as
    `build_chat_application_dispatcher` does, so the post is authorised, granted, fenced,
    audited and woken exactly as any `chat.command` is. `current_session` answers the
    declaring principal's authority now, or `None` when it holds none. `on_time_us` is how
    late a pass may find an occurrence and still post it on time: the caller's own cadence,
    which slice 8 sets with the poll (1 Nov §13: no numeric limit is invented here).
    `profile` is the scheduled-run profile every post is admitted under (A12). Building one
    under a profile whose digest is not in `APPROVED_PROFILE_DIGESTS` raises `ProfileNotApproved`.
    """

    service: Any
    workspace_id: str
    clock: Clock
    chat: Callable[[_Resolver], Any]
    current_session: Callable[[str], AuthenticatedSession | None]
    on_time_us: int
    profile: ScheduledRunProfile

    def __post_init__(self) -> None:
        require_approved_profile(self.profile)

    def run_pass(self) -> tuple[tuple[str, Exception], ...]:
        """Dispatch every current schedule once, and return each that failed, with its error.

        One schedule's failure never skips the others: it is returned rather than raised, its
        writes roll back with their transaction, and the next pass decides it again from its
        durable records. A fencing failure ends the pass: this instance no longer owns the
        workspace, so no schedule of it may be dispatched here.
        """
        failed: list[tuple[str, Exception]] = []
        for declaration, record in list_current_schedules(
            self.service.connection, workspace_id=self.workspace_id
        ):
            try:
                self._dispatch(declaration, record)
            except FencingError:
                raise
            except Exception as error:  # noqa: BLE001 - one schedule's fault is its own
                failed.append((declaration.trigger_id, error))
        return tuple(failed)

    def _dispatch(self, declaration: TriggerDeclaration, record: TriggerScheduleRecord) -> None:
        connection = self.service.connection
        if (
            "sha256:" + sha256(record.schedule_json.encode("utf-8")).hexdigest()
            != declaration.configuration_digest
        ):
            return  # not the configuration that was declared: refuse it, every pass
        try:
            schedule = parse_schedule(TriggerSchedule.from_wire(json.loads(record.schedule_json)))
        except ValueError:  # a decode, JSON or schedule refusal: refuse it, every pass
            return
        telemetry = read_trigger_telemetry(
            connection,
            workspace_id=self.workspace_id,
            project_id=declaration.project_id,
            workflow_id=declaration.workflow_id,
            trigger_id=declaration.trigger_id,
            observation_limit=1,
        )
        if telemetry is None or telemetry.subscription.state != "active":
            return
        now = int(self.clock.wall_time().timestamp() * 1_000_000)
        progress = read_schedule_progress(
            connection, workspace_id=self.workspace_id, trigger_id=declaration.trigger_id
        )
        if progress.last_written_at_us is not None and now < progress.last_written_at_us:
            return  # the clock moved back: nothing until it passes the last record
        since = max(declaration.declared_at_us, telemetry.subscription.observed_at_us or 0)
        after = max(progress.handled_through_us or 0, since - 1)
        due = occurrences(schedule, after_us=after, until_us=now)
        if not due:
            return
        latest = due[-1]
        key = occurrence_key(self.workspace_id, declaration.trigger_id, record.occurrence_nonce, latest)
        post = now - latest <= max(self.on_time_us, catch_up_us(self.profile, schedule.catch_up_us))
        missed = due[:-1] if post else due
        refusal: str | None = None
        concurrent = withheld = False
        session: AuthenticatedSession | None = None
        head: dict[str, Any] | None = None
        if post:
            session = self.current_session(record.principal_id)
            head = self._head(schedule.conversation_id)
            refusal = self._refusal(declaration, record.principal_id, session, head)
            if refusal is None:
                limit = admit_occurrence(
                    self.profile,
                    unresolved_runs=self._unresolved_runs(),
                    posted_last_day=count_posted_occurrences(
                        connection, workspace_id=self.workspace_id, since_us=now - DAY_US
                    ),
                )
                concurrent = limit == REASON_CONCURRENCY or (
                    limit is None
                    and holds_next_occurrence(
                        read_latest_accepted_view(
                            connection, workspace_id=self.workspace_id, declaration=declaration
                        )
                    )
                )
                withheld = limit is not None and not concurrent
        if missed or refusal is not None or concurrent:
            self._record(
                declaration,
                now=now,
                missed=missed,
                latest=latest,
                key=key,
                refusal=refusal,
                concurrent=concurrent,
            )
        if not post or refusal is not None or concurrent or withheld:
            return
        assert session is not None and head is not None  # refused above otherwise
        response = self.chat(_scheduled_resolver(declaration, latest, key)).dispatch_for_session(
            self._request(key, record.principal_id, schedule, head), session
        )
        if isinstance(response, ErrorResponseEnvelope) and response.error.code in _AUTHORITY_CODES:
            self._record(
                declaration,
                now=now,
                missed=[],
                latest=latest,
                key=key,
                refusal="authority_not_current",
                concurrent=False,
            )
        # Any other refusal records nothing: the next pass decides again, and the
        # occurrence becomes missed once it is too late to post.

    def _unresolved_runs(self) -> int:
        """The workspace's scheduled runs whose exposure has not ended: one per trigger at most.

        Every trigger that ever posted, not only the current schedules: a trigger re-declared
        without a schedule still has the run its last post started. That latest post is the
        only one that can be unresolved, because an unresolved run holds its trigger's next
        occurrence (step 5).
        """
        # ponytail: one view read per posting trigger per post; a count query if that grows.
        return sum(
            holds_next_occurrence(view)
            for view in read_latest_scheduled_views(
                self.service.connection, workspace_id=self.workspace_id
            )
        )

    def _head(self, conversation_id: str) -> dict[str, Any] | None:
        """The expected-head group of the post, or `None` if the Conversation is unavailable."""
        connection = self.service.connection
        conversation = read_conversation(
            connection, workspace_id=self.workspace_id, conversation_id=conversation_id
        )
        if conversation is None or conversation.state != "active":
            return None
        if conversation.default_branch_id is None:
            return {}  # its first send opens the branch
        branch = read_branch(
            connection, workspace_id=self.workspace_id, branch_id=conversation.default_branch_id
        )
        if branch is None or branch.conversation_id != conversation_id or branch.state != "open":
            return None
        return {
            "branchId": branch.branch_id,
            "expectedHeadMessageId": branch.current_head_message_id,
            "expectedHeadVersion": branch.head_version,
        }

    @staticmethod
    def _refusal(
        declaration: TriggerDeclaration,
        principal_id: str,
        session: AuthenticatedSession | None,
        head: Mapping[str, Any] | None,
    ) -> str | None:
        plan = chat_turn_plan()
        if (
            declaration.workflow_id != CHAT_TURN_WORKFLOW_ID
            or declaration.workflow_version != plan.version
            or declaration.plan_hash != plan.content_hash
        ):
            return "release_not_current"
        if session is None or session.principal_id != principal_id:
            return "authority_not_current"
        if head is None:
            return "conversation_unavailable"
        return None

    def _request(
        self, key: str, principal_id: str, schedule: Schedule, head: Mapping[str, Any]
    ) -> RequestEnvelope:
        entry = get_operation_metadata(_CHAT_COMMAND)
        command: dict[str, Any] = {
            "protocolVersion": PROTOCOL_VERSION,
            "commandId": key,
            "workspaceId": self.workspace_id,
            "conversationId": schedule.conversation_id,
            "actorId": principal_id,
            "editableParts": [_text_part(schedule.message_text)],
            "attachmentReferences": [],
            "contextReferences": [],
            **head,
        }
        return RequestEnvelope(
            operation=_CHAT_COMMAND,
            metadata=RequestMetadata(
                request_id=f"req-{key}",
                correlation_id=f"cor-{key}",
                trace_id=f"trc-{key}",
                api_version=CONTRACT_VERSION,
                client=_CLIENT,
                workspace_id=self.workspace_id,
                scopes=tuple(entry.scope.required_scopes),
                purpose=MUTATION_PURPOSES[_CHAT_COMMAND],
                required_capabilities=(
                    CapabilityRequirement(
                        id=entry.required_capability.id,
                        minimum_version=entry.required_capability.minimum_version,
                        required=True,
                    ),
                ),
                idempotency_key=key,
                principal_claim=PrincipalClaim(claimed_principal_id=principal_id),
            ),
            input={"command_name": SUBMIT_MESSAGE_COMMAND, "command": command},
        )

    def _record(
        self,
        declaration: TriggerDeclaration,
        *,
        now: int,
        missed: list[int],
        latest: int,
        key: str,
        refusal: str | None,
        concurrent: bool,
    ) -> None:
        """The missed gap, and the refusal or dead letter of `latest` (keyed `key`), in one write."""
        connection = self.service.connection
        audit_ref = f"aud-sched-{uuid.uuid4().hex}"
        with fenced_transaction(
            connection,
            self.service.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.service.generation,
        ):
            connection.execute(
                "INSERT INTO omnivia_application_audit_events "
                "(audit_ref, workspace_id, principal_id, operation, purpose, request_id, "
                "correlation_id, trace_id, granted_authority_json, outcome_class, error_code, "
                "recorded_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}', 'succeeded', NULL, ?)",
                (
                    audit_ref,
                    self.workspace_id,
                    _AUDIT_PRINCIPAL,
                    _AUDIT_OPERATION,
                    _AUDIT_PURPOSE,
                    audit_ref,
                    audit_ref,
                    audit_ref,
                    now,
                ),
            )
            writer = transaction_local_telemetry_writer(connection, workspace_id=self.workspace_id)
            if missed:
                writer.record_dispatch(
                    dispatch_record_id=f"tdisp-{uuid.uuid4().hex}",
                    trigger_id=declaration.trigger_id,
                    record_kind="missed",
                    first_due_at_us=missed[0],
                    last_due_at_us=missed[-1],
                    occurrence_count=len(missed),
                    reason=None,
                    recorded_at_us=now,
                    audit_ref=audit_ref,
                )
            if refusal is not None:
                writer.record_dispatch(
                    dispatch_record_id=f"tdisp-{uuid.uuid4().hex}",
                    trigger_id=declaration.trigger_id,
                    record_kind="refused",
                    first_due_at_us=latest,
                    last_due_at_us=latest,
                    occurrence_count=1,
                    reason=refusal,
                    recorded_at_us=now,
                    audit_ref=audit_ref,
                )
            if concurrent:
                writer.record_observation(
                    trigger_observation_id=f"tobs-{uuid.uuid4().hex}",
                    trigger_id=declaration.trigger_id,
                    event_id=key,
                    idempotency_key=key,
                    event_type=declaration.event_type,
                    envelope_digest=_envelope_digest(key),
                    occurred_at_us=latest,
                    observed_at_us=now,
                    delivery_status="dead_lettered",
                    delivery_reason="automation_concurrency",
                    audit_ref=audit_ref,
                )
