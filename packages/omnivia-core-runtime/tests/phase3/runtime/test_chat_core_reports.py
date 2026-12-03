"""Fixed Core reports: charts Core computes from its own chat records at submit.

A `core.report` directive makes Submit commit one `generative.ui` chart on the
user's turn, computed by Core (provenance `system`), never supplied by a client
and never by the model. Too little data refuses the submission before writing.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

import omnivia_core_runtime.service.chat_generation_executor as executor_module
import pytest
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service.chat_core_reports import (
    REPORT_DAYS,
    CoreReportUnavailable,
    core_report_chart,
)
from omnivia_core_runtime.service.chat_part_registry import (
    GENERATIVE_UI_PART_TYPE,
    PartPayloadInvalid,
    validate_registered_payload,
)
from omnivia_core_runtime.service.chat_submit import resolve_chat_command
from omnivia_core_runtime.storage import chat
from test_chat_submit_message_resolver import (
    BRANCH_ID,
    CONVERSATION_ID,
    WALL,
    WORKSPACE_ID,
    ErrorResponseEnvelope,
    SuccessResponseEnvelope,
    _counts,
    _dispatcher,
    _request,
    _submit_command,
    owned,
    seeded,
)

__all__ = ["owned", "seeded"]

DAY_US = 86_400_000_000
NOW_US = 1_793_000_000_000_000  # 2026-10-26 (UTC)


def report_directive(report: str) -> dict[str, Any]:
    return {"type": "core.report", "visibility": "internal", "payload": {"report": report}}


def submit(holder: Any, *parts: dict[str, Any], key: str = "idem-core-report") -> Any:
    return _dispatcher(holder).dispatch(
        _request(_submit_command(editable_parts=parts), idempotency_key=key, request_id=f"req-{key}")
    )


def user_parts(holder: Any) -> list[Any]:
    return list(chat.read_message_parts(holder.connection, workspace_id=WORKSPACE_ID, message_id="msg-gb01-submitted"))


@pytest.mark.parametrize("report", ["chat-activity", "answers-by-kind"])
def test_a_core_report_commits_one_core_computed_chart_on_the_user_turn(seeded: Any, report: str) -> None:
    response = submit(seeded, {"type": "text", "payload": {"text": "Show my report"}}, report_directive(report))
    assert isinstance(response, SuccessResponseEnvelope), response
    parts = user_parts(seeded)
    assert [(part.part_type, part.visibility) for part in parts] == [
        ("text", "standard"),
        ("core.report", "internal"),
        (GENERATIVE_UI_PART_TYPE, "standard"),
    ]
    chart = parts[2]
    assert chart.provenance == "system", "Core computed it, not the person"
    assert [part.provenance for part in parts[:2]] == ["human", "human"]
    validate_registered_payload(GENERATIVE_UI_PART_TYPE, chart.payload)
    expected = {"chat-activity": ("chart-area", REPORT_DAYS), "answers-by-kind": ("chart-bars", 4)}[report]
    assert (chart.payload["variant"], len(chart.payload["points"])) == expected


def test_too_little_data_refuses_the_whole_submission_before_writing(seeded: Any) -> None:
    before = _counts(seeded)
    response = submit(seeded, {"type": "text", "payload": {"text": "Response time?"}}, report_directive("response-time"))
    assert isinstance(response, ErrorResponseEnvelope), response
    assert "not available" in response.error.message
    assert _counts(seeded) == before


def view_event_payload(observed_at: str) -> dict[str, Any]:
    return {
        "variant": "view-event",
        "source": {
            "provider": "google-calendar",
            "calendarLabel": "OmniVia R151 Test",
        },
        "observedAt": observed_at,
        "visibilityCheckedAt": observed_at,
        "visibility": "private",
        "title": {"state": "present", "value": "Synthetic design review"},
        "timing": {
            "kind": "timed",
            "start": "2052-05-24T09:00:00+10:00",
            "end": "2052-05-24T09:30:00+10:00",
            "timeZone": "Australia/Sydney",
        },
        "location": {"state": "not_provided"},
        "attendees": {"state": "none"},
    }


def submit_view_event(dispatcher: Any, *, key: str) -> Any:
    return dispatcher.dispatch(
        _request(
            _submit_command(
                editable_parts=(
                    {"type": "text", "payload": {"text": "Show the test event"}},
                    report_directive("view-event"),
                )
            ),
            idempotency_key=f"idem-{key}",
            request_id=f"req-{key}",
        )
    )


def test_view_event_uses_only_the_injected_current_source_and_commits_system_provenance(
    seeded: Any,
) -> None:
    calls: list[tuple[str, str, int]] = []
    source_clock = FakeClock(wall=WALL)

    def source(report: str, workspace_id: str, now_us: int) -> dict[str, Any]:
        calls.append((report, workspace_id, now_us))
        source_clock.advance_wall(0.25)
        observed = source_clock.wall_time().isoformat().replace("+00:00", "Z")
        return view_event_payload(observed)

    response = submit_view_event(
        _dispatcher(seeded, clock=source_clock, core_report_source=source),
        key="view-event",
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    assert len(calls) == 1 and calls[0][:2] == ("view-event", WORKSPACE_ID)
    part = user_parts(seeded)[2]
    assert part.part_type == GENERATIVE_UI_PART_TYPE
    assert part.provenance == "system"
    assert part.payload["variant"] == "view-event"
    validate_registered_payload(GENERATIVE_UI_PART_TYPE, part.payload)


@pytest.mark.parametrize("source_result", [None, {"variant": "view-event"}])
def test_view_event_source_absence_or_malformed_output_writes_nothing(
    seeded: Any, source_result: Any
) -> None:
    before = _counts(seeded)
    response = submit_view_event(
        _dispatcher(
            seeded,
            core_report_source=lambda _report, _workspace, _now: source_result,
        ),
        key="view-event-refused",
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert "not available" in response.error.message
    assert _counts(seeded) == before


def test_view_event_accepts_a_current_millisecond_observation_after_microsecond_start(
    seeded: Any,
) -> None:
    source_clock = FakeClock(wall=WALL + timedelta(microseconds=500))

    def source(_report: str, _workspace: str, _now: int) -> dict[str, Any]:
        source_clock.advance_wall(0.0001)
        observed = source_clock.wall_time().isoformat(timespec="milliseconds").replace(
            "+00:00", "Z"
        )
        return view_event_payload(observed)

    response = submit_view_event(
        _dispatcher(seeded, clock=source_clock, core_report_source=source),
        key="view-event-millisecond",
    )
    assert isinstance(response, SuccessResponseEnvelope), response


@pytest.mark.parametrize("offset_seconds", [-1.0, 1.0])
def test_view_event_refuses_observations_outside_the_current_source_call(
    seeded: Any, offset_seconds: float
) -> None:
    before = _counts(seeded)
    source_clock = FakeClock(wall=WALL)

    def source(_report: str, _workspace: str, now_us: int) -> dict[str, Any]:
        observed = datetime.fromtimestamp(
            now_us / 1_000_000 + offset_seconds,
            tz=UTC,
        ).isoformat().replace("+00:00", "Z")
        return view_event_payload(observed)

    response = submit_view_event(
        _dispatcher(seeded, clock=source_clock, core_report_source=source),
        key=f"view-event-time-{offset_seconds}",
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert "not available" in response.error.message
    assert _counts(seeded) == before


def test_view_event_refuses_before_calling_a_source_without_a_core_clock(
    seeded: Any,
) -> None:
    called = False

    def source(_report: str, _workspace: str, _now: int) -> dict[str, Any]:
        nonlocal called
        called = True
        return view_event_payload("2052-05-23T23:00:00Z")

    response = submit_view_event(
        _dispatcher(
            seeded,
            resolve_command=lambda request, context: resolve_chat_command(
                request,
                context,
                core_report_source=source,
            ),
        ),
        key="view-event-no-clock",
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert called is False


@pytest.mark.parametrize(
    "parts",
    [
        # A client can never submit a chart as if Core had computed it.
        ({"type": "generative.ui", "payload": {"variant": "chart-line", "title": "Fake", "xLabel": "x", "yLabel": "y", "points": [{"label": "a", "value": 1}, {"label": "b", "value": 2}]}},),
        ({"type": "core.report", "payload": {"report": "chat-activity"}},),  # must be internal
        (report_directive("weather"),),
        (report_directive("chat-activity"), report_directive("answers-by-kind")),
        # Plan cards come only from the provider's reported plan, never a client.
        ({"type": "todo.list", "payload": {"title": "T", "items": [{"text": "a", "status": "done"}]}},),
        ({"type": "agent.plan", "payload": {"title": "T", "steps": [{"label": "a"}], "activeIndex": 0}},),
        ({"type": "job.progress", "payload": {"title": "T", "stages": [{"name": "a", "weight": 1}], "stageIndex": 0, "stageProgress": 0}},),
        ({"type": "plan.request", "payload": {"view": "todo-list"}},),  # must be internal
        (
            {"type": "plan.request", "visibility": "internal", "payload": {"view": "todo-list"}},
            {"type": "plan.request", "visibility": "internal", "payload": {"view": "agent-plan"}},
        ),
    ],
)
def test_forged_charts_and_malformed_or_repeated_directives_are_refused(seeded: Any, parts: tuple[dict[str, Any], ...]) -> None:
    before = _counts(seeded)
    response = submit(seeded, {"type": "text", "payload": {"text": "x"}}, *parts, key="idem-bad-core-report")
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_the_chart_reaches_follow_up_context_and_the_directive_does_not(seeded: Any) -> None:
    assert isinstance(submit(seeded, {"type": "text", "payload": {"text": "Report"}}, report_directive("chat-activity")), SuccessResponseEnvelope)
    context = executor_module._provider_context(
        seeded.connection,
        workspace_id=WORKSPACE_ID,
        conversation_id=CONVERSATION_ID,
        branch_id=BRANCH_ID,
        trigger_message_id="msg-gb01-submitted",
        blobs_root=None,
    )
    texts = [part["text"] for part in context.messages[-1]["parts"]]
    assert texts[0] == "Report"
    assert texts[1].startswith("OmniVia Core report (authored by Core from validated current authority):\n")
    assert '"variant":"chart-area"' in texts[1]
    assert len(texts) == 2, "the internal directive is not provider content"


def test_the_registry_admits_only_the_registered_generative_variants() -> None:
    ok = {"variant": "chart-bars", "title": "T", "xLabel": "x", "yLabel": "y", "points": [{"label": "a", "value": 1}, {"label": "b", "value": 2.5}]}
    validate_registered_payload(GENERATIVE_UI_PART_TYPE, ok)
    for bad in (
        {**ok, "variant": "weather-current"},
        {**ok, "extra": 1},
        {**ok, "title": " padded"},
        {**ok, "points": ok["points"][:1]},
        {**ok, "points": [{"label": "a", "value": 1}, {"label": "a", "value": 2}]},
        {**ok, "points": [{"label": "a", "value": True}, {"label": "b", "value": 2}]},
        {**ok, "points": [{"label": "a", "value": float("nan")}, {"label": "b", "value": 2}]},
        {**ok, "points": [{"label": "a", "value": 2e9}, {"label": "b", "value": 2}]},
        {**ok, "points": [{"label": f"p{n}", "value": n} for n in range(65)]},
    ):
        with pytest.raises(PartPayloadInvalid):
            validate_registered_payload(GENERATIVE_UI_PART_TYPE, bad)

    observed = "2052-05-23T23:00:00Z"
    event = view_event_payload(observed)
    validate_registered_payload(GENERATIVE_UI_PART_TYPE, event)
    for bad_event in (
        {**event, "providerId": "private"},
        {**event, "source": {**event["source"], "calendarLabel": "primary"}},
        {**event, "visibilityCheckedAt": "2052-05-23T23:00:01Z"},
        {**event, "title": {"state": "not_provided", "value": "invented"}},
        {**event, "timing": {**event["timing"], "end": event["timing"]["start"]}},
        {**event, "timing": {**event["timing"], "timeZone": "Not/A_Zone"}},
        {**event, "attendees": {"state": "present", "names": []}},
        {**event, "attendees": {"state": "present", "names": ["Alex", "Alex"]}},
    ):
        with pytest.raises(PartPayloadInvalid):
            validate_registered_payload(GENERATIVE_UI_PART_TYPE, bad_event)


def tables() -> sqlite3.Connection:
    """Only the columns the report queries read, so the arithmetic is tested exactly."""
    connection = sqlite3.connect(":memory:")
    connection.executescript(
        """
        CREATE TABLE omnivia_chat_messages (workspace_id TEXT, message_id TEXT, role TEXT, visibility TEXT,
          completion_status TEXT, tombstoned_at_us INTEGER, created_at_us INTEGER, committed_at_us INTEGER);
        CREATE TABLE omnivia_chat_message_parts (workspace_id TEXT, message_id TEXT, part_type TEXT);
        CREATE TABLE omnivia_chat_generation_jobs (workspace_id TEXT, generation_job_id TEXT, state TEXT,
          result_message_id TEXT, created_at_us INTEGER);
        """
    )
    return connection


def message(db: sqlite3.Connection, message_id: str, role: str, at_us: int, *part_types: str, workspace: str = "ws", **extra: Any) -> None:
    row = {"visibility": "standard", "completion_status": "complete", "tombstoned_at_us": None, **extra}
    db.execute(
        "INSERT INTO omnivia_chat_messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (workspace, message_id, role, row["visibility"], row["completion_status"], row["tombstoned_at_us"], at_us, at_us),
    )
    for part_type in part_types:
        db.execute("INSERT INTO omnivia_chat_message_parts VALUES (?, ?, ?)", (workspace, message_id, part_type))


def test_activity_counts_visible_messages_per_utc_day_in_this_workspace_only() -> None:
    db = tables()
    message(db, "today", "user", NOW_US - 1_000)
    message(db, "today-answer", "assistant", NOW_US - 500, "text")
    message(db, "two-days", "user", NOW_US - 2 * DAY_US)
    message(db, "too-old", "user", NOW_US - 20 * DAY_US)
    message(db, "other-ws", "user", NOW_US - 1_000, workspace="other")
    message(db, "hidden", "user", NOW_US - 1_000, visibility="internal")
    message(db, "deleted", "user", NOW_US - 1_000, tombstoned_at_us=1)
    chart = core_report_chart(db, workspace_id="ws", report="chat-activity", now_us=NOW_US)
    values = [point["value"] for point in chart["points"]]
    assert len(values) == REPORT_DAYS and values[-1] == 2 and values[-3] == 1 and sum(values) == 3
    assert chart["points"][-1]["label"] == "Oct 26"


def test_answers_by_kind_classifies_each_answer_once() -> None:
    db = tables()
    message(db, "a1", "assistant", NOW_US - 10, "text")
    message(db, "a2", "assistant", NOW_US - 20, "text", "web.search")
    message(db, "a3", "assistant", NOW_US - 30, "reasoning.summary", "timeline", "web.search")
    message(db, "a4", "assistant", NOW_US - 40, "text", "tool.call")
    message(db, "u1", "user", NOW_US - 50, "text")
    chart = core_report_chart(db, workspace_id="ws", report="answers-by-kind", now_us=NOW_US)
    assert chart["points"] == [
        {"label": "Text only", "value": 1},
        {"label": "Web search", "value": 1},
        {"label": "Structured card", "value": 1},
        {"label": "Tool call", "value": 1},
    ]


def test_response_time_is_submit_to_committed_answer_for_the_latest_answers() -> None:
    db = tables()
    for index, seconds in enumerate([4.0, 6.5, 10.25]):
        start = NOW_US - (10 - index) * 60_000_000
        db.execute("INSERT INTO omnivia_chat_generation_jobs VALUES ('ws', ?, 'succeeded', ?, ?)", (f"j{index}", f"m{index}", start))
        message(db, f"m{index}", "assistant", start + int(seconds * 1_000_000))
    db.execute("INSERT INTO omnivia_chat_generation_jobs VALUES ('ws', 'jf', 'failed', NULL, ?)", (NOW_US,))
    chart = core_report_chart(db, workspace_id="ws", report="response-time", now_us=NOW_US)
    assert chart["points"] == [{"label": "#1", "value": 4.0}, {"label": "#2", "value": 6.5}, {"label": "#3", "value": 10.2}]
    validate_registered_payload(GENERATIVE_UI_PART_TYPE, chart)
    single = tables()
    single.execute("INSERT INTO omnivia_chat_generation_jobs VALUES ('ws', 'j', 'succeeded', 'm', ?)", (NOW_US - 1,))
    message(single, "m", "assistant", NOW_US)
    with pytest.raises(CoreReportUnavailable):
        core_report_chart(single, workspace_id="ws", report="response-time", now_us=NOW_US)
