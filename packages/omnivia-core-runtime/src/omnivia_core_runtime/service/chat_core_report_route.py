"""Default-off local client for current-source Chat reports.

Core owns the report token, Workspace and request-start instant.  Platform owns
connector credentials and private source bindings.  This module is the narrow
loopback transport between those authorities: it never accepts or returns a
provider calendar id, account id, event id, credential or generic connector
input.

The route is absent unless both environment values are present and the endpoint
is a numeric loopback HTTP URL.  Every transport, status, size or shape failure
collapses to ``None`` so Chat's existing report refusal writes nothing and does
not expose local route detail.

Standard library only.
"""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from typing import Any, Final
from urllib.parse import urlsplit

from omnivia_core_runtime.service.chat_submit import CoreReportSource

__all__ = [
    "ENDPOINT_ENV",
    "TOKEN_ENV",
    "LocalCoreReportRouteClient",
    "core_report_route_from_env",
]

ENDPOINT_ENV: Final = "OMNIVIA_CHAT_CORE_REPORT_ENDPOINT"
TOKEN_ENV: Final = "OMNIVIA_CHAT_CORE_REPORT_TOKEN"

_VIEW_EVENT_REPORT: Final = "view-event"
_WORKSPACE_ID: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_TIMEOUT_SECONDS: Final = 3.0
_MAX_REQUEST_BYTES: Final = 4_096
_MAX_RESPONSE_BYTES: Final = 65_536


@dataclass(frozen=True, slots=True)
class _LocalEndpoint:
    host: str
    port: int
    path: str


def _local_endpoint(endpoint: str) -> _LocalEndpoint | None:
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        return None
    if parts.scheme != "http":
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if parts.query or parts.fragment:
        return None
    try:
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if host is None or port is None:
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if not address.is_loopback:
        return None
    return _LocalEndpoint(host=host, port=port, path=parts.path or "/")


def _decode_event(response: Any) -> Mapping[str, Any] | None:
    try:
        body = response.read(_MAX_RESPONSE_BYTES + 1)
    except (OSError, HTTPException):
        return None
    if len(body) > _MAX_RESPONSE_BYTES:
        return None
    try:
        decoded = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(decoded, Mapping) or set(decoded) != {"ok", "event"}:
        return None
    event = decoded.get("event")
    return event if decoded.get("ok") is True and isinstance(event, Mapping) else None


@dataclass(frozen=True, slots=True)
class LocalCoreReportRouteClient:
    """One exact current-source report request in, one minimised event out."""

    host: str
    port: int
    path: str
    token: str
    timeout_seconds: float = _TIMEOUT_SECONDS

    def __call__(
        self,
        report: str,
        workspace_id: str,
        request_started_at_us: int,
    ) -> Mapping[str, Any] | None:
        if report != _VIEW_EVENT_REPORT or not _WORKSPACE_ID.fullmatch(workspace_id):
            return None
        if (
            isinstance(request_started_at_us, bool)
            or not isinstance(request_started_at_us, int)
            or request_started_at_us <= 0
        ):
            return None
        body = json.dumps(
            {
                "report": report,
                "requestStartedAtUs": request_started_at_us,
                "workspaceId": workspace_id,
            },
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        if len(body) > _MAX_REQUEST_BYTES:
            return None
        connection = HTTPConnection(self.host, self.port, timeout=self.timeout_seconds)
        try:
            try:
                connection.request(
                    "POST",
                    self.path,
                    body=body,
                    headers={
                        "Accept": "application/json",
                        "Authorization": f"Bearer {self.token}",
                        "Content-Type": "application/json",
                    },
                )
                response = connection.getresponse()
            except (OSError, HTTPException):
                return None
            if response.status != 200:
                return None
            return _decode_event(response)
        finally:
            connection.close()


def core_report_route_from_env(env: Mapping[str, str]) -> CoreReportSource | None:
    """Resolve the exact local report route, or leave the producer default-off."""

    endpoint_value = (env.get(ENDPOINT_ENV, "") or "").strip()
    token = (env.get(TOKEN_ENV, "") or "").strip()
    if not endpoint_value or not token:
        return None
    endpoint = _local_endpoint(endpoint_value)
    if endpoint is None:
        return None
    return LocalCoreReportRouteClient(
        host=endpoint.host,
        port=endpoint.port,
        path=endpoint.path,
        token=token,
    )
