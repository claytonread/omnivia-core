"""The bounded local route for a Platform-owned current-source Chat report."""

from __future__ import annotations

import json
from typing import ClassVar

import omnivia_core_runtime.service.chat_core_report_route as route
import pytest

EVENT = {
    "variant": "view-event",
    "source": {
        "provider": "google-calendar",
        "calendarLabel": "OmniVia R151 Test",
    },
}


class _FakeResponse:
    def __init__(self, body: bytes, *, status: int = 200) -> None:
        self.body = body
        self.status = status

    def read(self, size: int = -1) -> bytes:
        return self.body if size < 0 else self.body[:size]


class _RecordingConnection:
    instances: ClassVar[list[_RecordingConnection]] = []
    next_response: ClassVar[_FakeResponse] = _FakeResponse(b"{}")
    request_error: ClassVar[BaseException | None] = None

    def __init__(self, host: str, port: int, *, timeout: float) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.method: str | None = None
        self.path: str | None = None
        self.body: bytes | None = None
        self.headers: dict[str, str] | None = None
        self.closed = False
        self.__class__.instances.append(self)

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes,
        headers: dict[str, str],
    ) -> None:
        if self.__class__.request_error is not None:
            raise self.__class__.request_error
        self.method = method
        self.path = path
        self.body = body
        self.headers = headers

    def getresponse(self) -> _FakeResponse:
        return self.__class__.next_response

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def reset_connection() -> None:
    _RecordingConnection.instances = []
    _RecordingConnection.next_response = _FakeResponse(b"{}")
    _RecordingConnection.request_error = None


def configured_env(**overrides: str) -> dict[str, str]:
    return {
        route.ENDPOINT_ENV: "http://127.0.0.1:49153/local/chat/core-report",
        route.TOKEN_ENV: "core-report-route-token",
        **overrides,
    }


def test_route_is_default_off_and_refuses_non_local_endpoints() -> None:
    assert route.core_report_route_from_env({}) is None
    for endpoint in (
        "https://127.0.0.1:49153/local/chat/core-report",
        "http://localhost:49153/local/chat/core-report",
        "http://192.0.2.10:49153/local/chat/core-report",
        "http://127.0.0.1/local/chat/core-report",
        "http://user@127.0.0.1:49153/local/chat/core-report",
        "http://127.0.0.1:49153/local/chat/core-report?token=nope",
    ):
        assert route.core_report_route_from_env(
            configured_env(**{route.ENDPOINT_ENV: endpoint})
        ) is None


def test_route_posts_only_core_owned_fields_and_returns_only_the_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _RecordingConnection.next_response = _FakeResponse(
        json.dumps({"ok": True, "event": EVENT}).encode("utf-8")
    )
    monkeypatch.setattr(route, "HTTPConnection", _RecordingConnection)
    source = route.core_report_route_from_env(configured_env())
    assert source is not None

    assert source("view-event", "workspace-r151", 1_793_000_000_000_000) == EVENT

    connection = _RecordingConnection.instances[0]
    assert (connection.host, connection.port, connection.path) == (
        "127.0.0.1",
        49153,
        "/local/chat/core-report",
    )
    assert connection.timeout == 3.0
    assert connection.closed is True
    assert connection.method == "POST"
    assert connection.headers == {
        "Accept": "application/json",
        "Authorization": "Bearer core-report-route-token",
        "Content-Type": "application/json",
    }
    assert connection.body is not None
    request = json.loads(connection.body.decode("utf-8"))
    assert request == {
        "report": "view-event",
        "requestStartedAtUs": 1_793_000_000_000_000,
        "workspaceId": "workspace-r151",
    }
    serialized = connection.body.decode("utf-8")
    for forbidden in ("calendarId", "eventId", "connectionId", "account", "primary"):
        assert forbidden not in serialized


@pytest.mark.parametrize(
    ("body", "status"),
    (
        (b"not-json", 200),
        (json.dumps({"ok": False, "error": "core_report_unavailable"}).encode(), 200),
        (json.dumps({"ok": True, "event": EVENT, "extra": True}).encode(), 200),
        (json.dumps({"ok": True, "event": "wrong"}).encode(), 200),
        (json.dumps({"ok": True, "event": EVENT}).encode(), 401),
        (b"x" * 65_538, 200),
    ),
)
def test_route_fails_closed_for_status_size_or_shape(
    body: bytes,
    status: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _RecordingConnection.next_response = _FakeResponse(body, status=status)
    monkeypatch.setattr(route, "HTTPConnection", _RecordingConnection)
    source = route.core_report_route_from_env(configured_env())
    assert source is not None

    assert source("view-event", "workspace-r151", 1_793_000_000_000_000) is None


def test_route_rejects_non_view_event_or_invalid_core_facts_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(route, "HTTPConnection", _RecordingConnection)
    source = route.core_report_route_from_env(configured_env())
    assert source is not None

    assert source("chat-activity", "workspace-r151", 1) is None
    assert source("view-event", "not a workspace", 1) is None
    assert source("view-event", "workspace-r151", 0) is None
    assert source("view-event", "workspace-r151", True) is None
    assert _RecordingConnection.instances == []


def test_transport_failure_is_sanitized_to_absence(monkeypatch: pytest.MonkeyPatch) -> None:
    _RecordingConnection.request_error = OSError("raw local path and token must not escape")
    monkeypatch.setattr(route, "HTTPConnection", _RecordingConnection)
    source = route.core_report_route_from_env(configured_env())
    assert source is not None

    assert source("view-event", "workspace-r151", 1_793_000_000_000_000) is None
