"""Durable race ordering for one exact governed action.

The service records the first expiry, revocation or cancellation beside the
approval-to-intent binding and serializes it with the effect head in one fenced
transaction. It never derives action identity from renderer state and never
rewrites an issued or settled effect answer.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Final

from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.storage.agent_runtime import read_approval, runtime_writer
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.runtime_effect_head import (
    EFFECT_HEAD_BRANCHED,
    EFFECT_HEAD_SETTLED,
    EFFECT_HEAD_UNRESOLVED,
    read_effect_head,
)

ACTION_LIFECYCLE_KINDS: Final = frozenset({"expired", "revoked", "cancelled"})
ACTION_LIFECYCLE_DISPOSITIONS: Final = frozenset(
    {"prevented_before_issue", "requested_after_issue", "terminal_unchanged"}
)
_TABLE: Final = "omnivia_runtime_action_lifecycle"
_ID_CHARS: Final = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._:-"
)


@dataclass(frozen=True, slots=True)
class ActionLifecycleCommand:
    lifecycle_event_id: str
    approval_id: str
    effect_intent_id: str
    request_digest: str
    target_key: str
    lifecycle_kind: str
    actor_reference: str
    recorded_at_us: int
    audit_reference: str


@dataclass(frozen=True, slots=True)
class ActionLifecycleRecord:
    workspace_id: str
    lifecycle_event_id: str
    approval_id: str
    effect_intent_id: str
    request_digest: str
    target_key: str
    lifecycle_kind: str
    disposition: str
    actor_reference: str
    recorded_at_us: int
    audit_reference: str


class ActionLifecycleService:
    """Record and read lifecycle facts using Core's fenced runtime writer."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        identity: ServiceInstanceIdentity,
        *,
        workspace_id: str,
        fencing_generation: int,
    ) -> None:
        self.connection = connection
        self.identity = identity
        self.workspace_id = workspace_id
        self.fencing_generation = fencing_generation

    def record(
        self, command: ActionLifecycleCommand, *, core_now_us: int
    ) -> ActionLifecycleRecord:
        """Record one lifecycle race result, idempotently for an exact replay."""
        _validate(command, core_now_us=core_now_us)
        with runtime_writer(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
        ) as writer:
            approval = read_approval(
                self.connection,
                workspace_id=self.workspace_id,
                approval_id=command.approval_id,
            )
            if approval is None or approval.effect_intent_id is None:
                raise StorageError(
                    f"approval {command.approval_id!r} is not an action approval in "
                    "this workspace"
                )
            if (
                approval.effect_intent_id,
                approval.request_digest,
                approval.target_key,
            ) != (
                command.effect_intent_id,
                command.request_digest,
                command.target_key,
            ):
                raise StorageError(
                    f"lifecycle event {command.lifecycle_event_id!r} names an action "
                    "other than the approval's immutable binding"
                )
            existing = _read_existing(
                self.connection,
                workspace_id=self.workspace_id,
                approval_id=command.approval_id,
                lifecycle_event_id=command.lifecycle_event_id,
            )
            if existing is not None:
                if _same_command(existing, command):
                    return existing
                raise StorageError(
                    "an action lifecycle or lifecycle event already exists with a "
                    "different immutable identity"
                )
            if command.lifecycle_kind == "expired":
                if approval.expires_at is None:
                    raise StorageError(
                        "an action with no owner deadline cannot record deadline expiry"
                    )
                if _instant_us(approval.expires_at) > core_now_us:
                    raise StorageError(
                        f"approval {command.approval_id!r} has not expired at the "
                        "supplied Core clock instant"
                    )

            head = read_effect_head(
                self.connection,
                workspace_id=self.workspace_id,
                effect_intent_id=command.effect_intent_id,
            )
            if head.resolution == EFFECT_HEAD_BRANCHED:
                raise StorageError(
                    f"effect intent {command.effect_intent_id!r} has a branched "
                    "settlement chain; no lifecycle outcome can be chosen"
                )
            if head.effect_settlement_id is None and head.outcome is None:
                disposition = "prevented_before_issue"
            elif head.resolution == EFFECT_HEAD_UNRESOLVED and head.outcome == "unknown":
                disposition = "requested_after_issue"
            elif head.resolution == EFFECT_HEAD_SETTLED:
                disposition = "terminal_unchanged"
            else:
                raise StorageError(
                    f"effect intent {command.effect_intent_id!r} has a malformed "
                    "settlement head"
                )

            self.connection.execute(
                f"INSERT INTO {_TABLE} "
                "(workspace_id, approval_id, effect_intent_id, request_digest, "
                "target_key, lifecycle_event_id, lifecycle_kind, disposition, "
                "actor_reference, recorded_at_us, audit_reference) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.workspace_id,
                    command.approval_id,
                    command.effect_intent_id,
                    command.request_digest,
                    command.target_key,
                    command.lifecycle_event_id,
                    command.lifecycle_kind,
                    disposition,
                    command.actor_reference,
                    command.recorded_at_us,
                    command.audit_reference,
                ),
            )
            if disposition == "prevented_before_issue":
                writer.settle_effect_not_issued(
                    effect_intent_id=command.effect_intent_id,
                    effect_settlement_id=_settlement_id(command.lifecycle_event_id),
                    settled_at_us=command.recorded_at_us,
                    reason=f"action.{command.lifecycle_kind}",
                    audit_ref=command.audit_reference,
                )
            return ActionLifecycleRecord(
                workspace_id=self.workspace_id,
                lifecycle_event_id=command.lifecycle_event_id,
                approval_id=command.approval_id,
                effect_intent_id=command.effect_intent_id,
                request_digest=command.request_digest,
                target_key=command.target_key,
                lifecycle_kind=command.lifecycle_kind,
                disposition=disposition,
                actor_reference=command.actor_reference,
                recorded_at_us=command.recorded_at_us,
                audit_reference=command.audit_reference,
            )

    def read(self, *, approval_id: str) -> ActionLifecycleRecord | None:
        return read_action_lifecycle(
            self.connection,
            workspace_id=self.workspace_id,
            approval_id=approval_id,
        )


def read_action_lifecycle(
    connection: sqlite3.Connection, *, workspace_id: str, approval_id: str
) -> ActionLifecycleRecord | None:
    row = connection.execute(
        f"SELECT lifecycle_event_id, approval_id, effect_intent_id, request_digest, "
        f"target_key, lifecycle_kind, disposition, actor_reference, recorded_at_us, "
        f"audit_reference FROM {_TABLE} WHERE workspace_id = ? AND approval_id = ?",
        (workspace_id, approval_id),
    ).fetchone()
    return None if row is None else _record(workspace_id, row)


def _read_existing(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    approval_id: str,
    lifecycle_event_id: str,
) -> ActionLifecycleRecord | None:
    row = connection.execute(
        f"SELECT lifecycle_event_id, approval_id, effect_intent_id, request_digest, "
        f"target_key, lifecycle_kind, disposition, actor_reference, recorded_at_us, "
        f"audit_reference FROM {_TABLE} WHERE workspace_id = ? "
        "AND (approval_id = ? OR lifecycle_event_id = ?)",
        (workspace_id, approval_id, lifecycle_event_id),
    ).fetchone()
    return None if row is None else _record(workspace_id, row)


def _record(workspace_id: str, row: tuple[object, ...]) -> ActionLifecycleRecord:
    disposition = str(row[6])
    if disposition not in ACTION_LIFECYCLE_DISPOSITIONS:
        raise StorageError("a stored action lifecycle has an unknown disposition")
    recorded_at_us = row[8]
    if not isinstance(recorded_at_us, int) or isinstance(recorded_at_us, bool):
        raise StorageError("a stored action lifecycle has an invalid recorded instant")
    return ActionLifecycleRecord(
        workspace_id=workspace_id,
        lifecycle_event_id=str(row[0]),
        approval_id=str(row[1]),
        effect_intent_id=str(row[2]),
        request_digest=str(row[3]),
        target_key=str(row[4]),
        lifecycle_kind=str(row[5]),
        disposition=disposition,
        actor_reference=str(row[7]),
        recorded_at_us=recorded_at_us,
        audit_reference=str(row[9]),
    )


def _same_command(
    record: ActionLifecycleRecord, command: ActionLifecycleCommand
) -> bool:
    return (
        record.lifecycle_event_id,
        record.approval_id,
        record.effect_intent_id,
        record.request_digest,
        record.target_key,
        record.lifecycle_kind,
        record.actor_reference,
        record.recorded_at_us,
        record.audit_reference,
    ) == (
        command.lifecycle_event_id,
        command.approval_id,
        command.effect_intent_id,
        command.request_digest,
        command.target_key,
        command.lifecycle_kind,
        command.actor_reference,
        command.recorded_at_us,
        command.audit_reference,
    )


def _validate(command: ActionLifecycleCommand, *, core_now_us: int) -> None:
    if type(command) is not ActionLifecycleCommand:
        raise StorageError("an action lifecycle command has the exact typed shape")
    for label, value in (
        ("lifecycle event", command.lifecycle_event_id),
        ("approval", command.approval_id),
        ("effect intent", command.effect_intent_id),
        ("target", command.target_key),
    ):
        if not _bounded_id(value):
            raise StorageError(f"the {label} identifier is not bounded")
    if (
        len(command.request_digest) != 71
        or not command.request_digest.startswith("sha256:")
        or any(character not in "0123456789abcdef" for character in command.request_digest[7:])
    ):
        raise StorageError("the action lifecycle request digest is not canonical sha256")
    if command.lifecycle_kind not in ACTION_LIFECYCLE_KINDS:
        raise StorageError("an action lifecycle kind is expired, revoked or cancelled")
    for label, value in (
        ("actor reference", command.actor_reference),
        ("audit reference", command.audit_reference),
    ):
        if not isinstance(value, str) or not 1 <= len(value) <= 256 or any(
            ord(character) < 32 or ord(character) == 127 for character in value
        ):
            raise StorageError(f"the action lifecycle {label} is not bounded")
    if (
        not isinstance(command.recorded_at_us, int)
        or isinstance(command.recorded_at_us, bool)
        or command.recorded_at_us < 0
        or not isinstance(core_now_us, int)
        or isinstance(core_now_us, bool)
        or core_now_us < 0
    ):
        raise StorageError("action lifecycle instants are non-negative integer microseconds")


def _bounded_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value[0].isalnum()
        and all(character in _ID_CHARS for character in value)
    )


def _instant_us(value: str) -> int:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as error:
        raise StorageError("an action approval has an invalid owner deadline") from error
    if moment.tzinfo is None:
        raise StorageError("an action approval owner deadline has no timezone")
    return int(moment.timestamp() * 1_000_000)


def _settlement_id(lifecycle_event_id: str) -> str:
    digest = sha256(f"lifecycle:{lifecycle_event_id}".encode()).hexdigest()[:32]
    return f"action-lifecycle-{digest}"


__all__ = [
    "ACTION_LIFECYCLE_DISPOSITIONS",
    "ACTION_LIFECYCLE_KINDS",
    "ActionLifecycleCommand",
    "ActionLifecycleRecord",
    "ActionLifecycleService",
    "read_action_lifecycle",
]
