"""The Core-local task record, its closed validator and its one atomic create.

PM ADR-056 section 2 fixes the record; sections 3-4 fix the due and assignment
vocabularies; section 6 fixes the transaction; and the 10 November amendment (owner
candidate A of `2026-11-10-HANDOFF-r151-local-effect-settlement-0101.md`) fixes how the
local effect's issue fact is admitted for an intent on the `local_same_database`
settlement path. This module is the disabled-by-default implementation of that slice.

**The record.** One insert-only `omnivia_core_local_tasks` row per approved intent, with
exactly the workspace, the Core-minted `task_id`, the one `effect_intent_id`, the reviewed
title, the closed due union, the closed assignment union and Core's commit instant. There
is no description, external destination, arbitrary metadata, free-text due value or
free-text assignee, and :func:`decode_task_content` refuses any payload spelling extra,
missing or mixed fields rather than ignoring them.

**The validator.** The title is trimmed, NFC-normalised and bounded at 1-256 UTF-8 bytes,
with control characters refused. Due is exactly `none`, or `date` with a real calendar date
plus a resolvable IANA zone, or `date_time` with a real RFC3339 instant plus a resolvable
IANA zone; a date is never coerced to midnight UTC, and an instant is stored in its UTC
canonical spelling while the reviewed zone stays part of the content. Assignment is exactly
`unassigned` or `approving_owner`. For `approving_owner` the principal comes from the
approval decision's `decided_by` fact and nowhere else; a payload that carries a display
name or principal is refused as an extra field, and :func:`resolve_task_assignee` refuses
the option when that fact cannot be bound while `unassigned` stays valid.

**Replay and the request digest.** One digest binds a revision, and it is the governed-
actions packet section 5.2.2 eight-member envelope digest -- not a task-content digest.
`payloadDigest` is the 64-hex SHA-256 over the canonical JSON of the closed payload
(`{assignee, due, title}`); `requestDigest` is the SHA-256 over the canonical JSON of
exactly `{conversationId, effectKind, payloadDigest, proposalId, revision, targetRef,
targetRevision, workspaceId}`, stored in Core's columns as `sha256:` plus 64 lowercase hex.
Both reuse the repository's sorted compact JSON helper (`to_canonical_json`): sorted member
names, fixed `,`/`:` separators, no insignificant whitespace, and `NaN`/`Infinity` refused.
That helper is not a full RFC 8785 implementation and is not by itself the packet's closed
canonical form: it renders finite floats, arbitrary integers, integer member names (coerced
by `json`) and lone surrogates (until a later UTF-8 encode fails). The packet's remaining
rules are enforced before hashing by this module's validators: `_mapping`/`_exact` accept
only a plain string-keyed object with exactly the closed member set (so no member name is
coerced and Python mappings cannot carry a duplicate key), every payload leaf is a closed
tag, string or `null` so no float can be reached, the title's UTF-8 encode refuses a lone
surrogate, and the instant is validated and canonicalised before it enters the document. The same intent and digest return the existing
task; a changed proposal identity, revision, conversation, target or payload changes the
digest and conflicts, which needs a new intent and a fresh approval; one intent creates at
most one task. The task row stores no second content digest: its reviewed content is bound
through `payloadDigest` inside the envelope digest.

**The transaction.** :func:`create_local_task` rechecks the approval-to-intent binding,
digest and issue-time freshness, the absence of a lifecycle (revocation) fact and of an
unsettled stop, all inside the one fenced `runtime_writer` transaction owned by
:func:`omnivia_core_runtime.storage.agent_runtime.record_local_effect`. That composite
appends the intent's `unknown` issue fact, calls back to insert the task row, retains the
receipt naming the task, links the `0024` APPLIED reconciliation, and commits once. Any
refusal or failure rolls back every step, so no task, settlement, receipt or APPLIED fact
is independently visible and the local path never exposes `unknown`.

Nothing here is wired to a route, IPC, command, effect registration, producer registration
or activation flag: it is default-off because no production caller exists, and this module
is imported only by its tests until the later governed-command slice.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from typing import Final, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from omnivia_core.contracts.v1 import EffectReceipt, to_canonical_json
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.action_lifecycle import read_action_lifecycle
from omnivia_core_runtime.storage.agent_runtime import (
    LOCAL_SAME_DATABASE,
    read_approval,
    read_effect_intent,
    read_effect_intent_settlement_path,
    record_local_effect,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.runtime_effect_head import read_effect_head
from omnivia_core_runtime.storage.runtime_stop import read_unsettled_stop_request

#: The one effect kind this record serves. A local task row names an intent of this
#: kind on the local settlement path and nothing else.
TASK_CREATE_EFFECT_KIND: Final = "task.create"

#: The closed due union's discriminators (ADR-056 section 3).
DUE_NONE: Final = "none"
DUE_DATE: Final = "date"
DUE_DATE_TIME: Final = "date_time"
DUE_KINDS: Final = (DUE_NONE, DUE_DATE, DUE_DATE_TIME)

#: The closed assignment union's discriminators (ADR-056 section 4).
ASSIGNEE_UNASSIGNED: Final = "unassigned"
ASSIGNEE_APPROVING_OWNER: Final = "approving_owner"
ASSIGNEE_KINDS: Final = (ASSIGNEE_UNASSIGNED, ASSIGNEE_APPROVING_OWNER)

#: The receipt's `reconciled_by` fact. A fixed literal, not caller prose.
RECONCILED_BY: Final = "core-local-task-writer"

#: Row 15's fixed Workspace-local destination token (packet section 5.2.1/5.9, refute
#: F8). It is the N5 target key; the reviewed content is bound by the request digest.
WORKSPACE_TASK_DESTINATION: Final = "workspace-task-store"

_TASK_ID_PREFIX: Final = "tsk-"
_RECEIPT_ID_PREFIX: Final = "receipt-"
_CONTENT_FIELDS: Final = ("title", "due", "assignee")
_ENVELOPE_FIELDS: Final = (
    "conversationId",
    "effectKind",
    "payloadDigest",
    "proposalId",
    "revision",
    "targetRef",
    "targetRevision",
    "workspaceId",
)
_CHECKSUM: Final = re.compile(r"^sha256:[0-9a-f]{64}$")
_PAYLOAD_DIGEST: Final = re.compile(r"^[0-9a-f]{64}$")
_PROPOSAL_ID: Final = re.compile(r"^prop:[A-Za-z0-9][A-Za-z0-9._:-]{0,122}$")
_MAX_REVISION: Final = 2_147_483_647
_IDENTIFIER: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_DATE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ZONE: Final = re.compile(r"^[A-Za-z0-9_+./-]{1,64}$")
_RFC3339: Final = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(\.\d{1,9})?([Zz]|[+-]\d{2}:\d{2})$"
)
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MAX_TITLE_BYTES: Final = 256


class TaskRecordRefused(StorageError):
    """The task content or its create is refused; nothing was written."""


@dataclass(frozen=True, slots=True)
class TaskDue:
    """One closed due value. Absent sub-fields are exactly what its kind permits."""

    kind: str
    date: str | None = None
    instant: str | None = None
    time_zone: str | None = None

    def to_wire(self) -> dict[str, object]:
        wire: dict[str, object] = {"kind": self.kind}
        if self.kind == DUE_DATE:
            wire["date"] = self.date
            wire["timeZone"] = self.time_zone
        elif self.kind == DUE_DATE_TIME:
            wire["instant"] = self.instant
            wire["timeZone"] = self.time_zone
        return wire


@dataclass(frozen=True, slots=True)
class TaskAssignee:
    """One closed assignment choice. The principal is Core's binding, not a payload field."""

    kind: str

    def to_wire(self) -> dict[str, object]:
        return {"kind": self.kind}


@dataclass(frozen=True, slots=True)
class TaskContent:
    """The reviewed task content: exactly the title and the two closed unions."""

    title: str
    due: TaskDue
    assignee: TaskAssignee


@dataclass(frozen=True, slots=True)
class ReviewedTaskEnvelope:
    """The reviewed revision identity packet section 5.2.2 digests, for row 15.

    Constructed from the reviewed action's exact envelope identity. It is not proposal
    content and not renderer text: it is the private tuple Core's review, approval,
    intent, permit and replay all bind, and the writer re-proves its digest against the
    declared intent and the approval.
    """

    conversation_id: str
    effect_kind: str
    payload_digest: str
    proposal_id: str
    revision: int
    target_ref: str
    target_revision: str | None
    workspace_id: str


@dataclass(frozen=True, slots=True)
class LocalTask:
    """One committed Core-local task row, materialised from its columns."""

    workspace_id: str
    task_id: str
    effect_intent_id: str
    title: str
    due: TaskDue
    assignee: TaskAssignee
    assignee_principal: str | None
    created_at_us: int
    payload_digest: str


@dataclass(frozen=True, slots=True)
class LocalTaskResult:
    """The task a create returns, and whether it was this call that created it."""

    task: LocalTask
    replayed: bool


class _LocalTaskReplay(Exception):
    """Raised inside the transaction when a concurrent call already committed the task."""

    def __init__(self, task: LocalTask) -> None:
        super().__init__("the intent already created its Core-local task")
        self.task = task


# --- the closed validator -------------------------------------------------------------


def _mapping(value: object, label: str) -> dict[str, object]:
    """A plain string-keyed object, as a JSON decoder yields.

    A subclass or custom mapping can lie on read; the record accepts only the plain
    object type, so every field is read from a mapping with no behaviour of its own.
    """
    if type(value) is not dict or any(type(key) is not str for key in value):
        raise TaskRecordRefused(f"{label} is a plain string-keyed object")
    return cast(dict[str, object], value)


def _exact(mapping: dict[str, object], names: tuple[str, ...], label: str) -> None:
    """Refuse anything but exactly `names`: extra, missing and mixed are all refused."""
    if set(mapping) != set(names):
        raise TaskRecordRefused(
            f"{label} carries exactly {sorted(names)}; extra, missing or mixed "
            "fields are refused"
        )


def _text(value: object, label: str) -> str:
    if type(value) is not str:
        raise TaskRecordRefused(f"{label} is a string")
    return value


def _title(value: object) -> str:
    """Trimmed NFC UTF-8, 1-256 bytes, with control characters refused."""
    text = _text(value, "the task title").strip()
    normalized = unicodedata.normalize("NFC", text)
    if any(unicodedata.category(character) == "Cc" for character in normalized):
        raise TaskRecordRefused("the task title carries a control character")
    try:
        encoded = normalized.encode("utf-8")
    except UnicodeEncodeError as error:
        raise TaskRecordRefused("the task title is not valid UTF-8 text") from error
    if not 1 <= len(encoded) <= _MAX_TITLE_BYTES:
        raise TaskRecordRefused(
            f"the task title is {len(encoded)} UTF-8 bytes; it is 1-{_MAX_TITLE_BYTES}"
        )
    return normalized


def _zone(value: object) -> str:
    """A resolvable IANA zone name, never a fixed offset or a clock instant."""
    text = _text(value, "the due time zone")
    if _ZONE.fullmatch(text) is None:
        raise TaskRecordRefused("the due time zone is not a bounded IANA zone name")
    try:
        ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise TaskRecordRefused(
            "the due time zone is not an IANA zone this build can resolve"
        ) from error
    return text


def _date(value: object) -> str:
    """A real calendar date, preserving calendar meaning; never coerced to an instant."""
    text = _text(value, "the due date")
    if _DATE.fullmatch(text) is None:
        raise TaskRecordRefused("the due date is not YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(text)
    except ValueError as error:
        raise TaskRecordRefused("the due date is not a real calendar date") from error
    if parsed.isoformat() != text:
        raise TaskRecordRefused("the due date is not a real calendar date")
    return text


def _canonical_instant(moment: datetime) -> str:
    """The UTC RFC3339 spelling this record stores and digests."""
    utc = moment.astimezone(UTC)
    seconds = utc.strftime("%Y-%m-%dT%H:%M:%S")
    if utc.microsecond:
        return f"{seconds}.{utc.microsecond:06d}Z"
    return seconds + "Z"


def _instant(value: object) -> str:
    """A valid RFC3339 instant, stored in its canonical UTC spelling.

    An instant is absolute, so its reviewed zone is presentation and DST context: the
    wall-clock expression of an instant that falls in a repeated or skipped local hour
    is still a valid instant, and neither changes the instant stored.
    """
    text = _text(value, "the due instant")
    if _RFC3339.fullmatch(text) is None:
        raise TaskRecordRefused(
            "the due instant is not an RFC3339 instant with an offset"
        )
    try:
        parsed = datetime.fromisoformat(text.replace("t", "T").replace("z", "Z"))
    except ValueError as error:
        raise TaskRecordRefused(
            "the due instant is not a real RFC3339 instant"
        ) from error
    if parsed.tzinfo is None:
        raise TaskRecordRefused("the due instant is not an absolute instant")
    return _canonical_instant(parsed)


def _due(value: object) -> TaskDue:
    """Decode one closed due value: exactly none, date or date_time."""
    mapping = _mapping(value, "the task due value")
    kind = _text(mapping.get("kind"), "the due kind")
    if kind == DUE_NONE:
        _exact(mapping, ("kind",), "the none due value")
        return TaskDue(DUE_NONE)
    if kind == DUE_DATE:
        _exact(mapping, ("kind", "date", "timeZone"), "the date due value")
        return TaskDue(
            DUE_DATE,
            date=_date(mapping["date"]),
            time_zone=_zone(mapping["timeZone"]),
        )
    if kind == DUE_DATE_TIME:
        _exact(mapping, ("kind", "instant", "timeZone"), "the date_time due value")
        return TaskDue(
            DUE_DATE_TIME,
            instant=_instant(mapping["instant"]),
            time_zone=_zone(mapping["timeZone"]),
        )
    raise TaskRecordRefused("the due kind is not one of none, date or date_time")


def _assignee(value: object) -> TaskAssignee:
    """Decode one closed assignment choice: exactly unassigned or approving_owner."""
    mapping = _mapping(value, "the task assignee")
    _exact(mapping, ("kind",), "the task assignee")
    kind = _text(mapping["kind"], "the assignee kind")
    if kind not in ASSIGNEE_KINDS:
        raise TaskRecordRefused(
            "the assignee kind is not one of unassigned or approving_owner"
        )
    return TaskAssignee(kind)


def decode_task_content(payload: object) -> TaskContent:
    """Decode one reviewed task payload, or raise :class:`TaskRecordRefused`.

    The payload carries exactly `title`, `due` and `assignee`. Display names, principal
    identifiers and every other extra field are refused rather than ignored, because a
    field the record does not store must not be read as if it authorised anything.
    """
    mapping = _mapping(payload, "the task payload")
    _exact(mapping, _CONTENT_FIELDS, "the task payload")
    return TaskContent(
        title=_title(mapping["title"]),
        due=_due(mapping["due"]),
        assignee=_assignee(mapping["assignee"]),
    )


def _payload_digest(content: TaskContent) -> str:
    """`payloadDigest` over one already-decoded closed payload."""
    document = to_canonical_json(
        {
            "assignee": content.assignee.to_wire(),
            "due": content.due.to_wire(),
            "title": content.title,
        }
    )
    return sha256(document.encode("utf-8")).hexdigest()


def payload_digest(payload: object) -> str:
    """`payloadDigest`: 64-hex SHA-256 over the canonical closed payload (packet 5.2.2).

    The canonical form is the repository's sorted compact JSON helper: sorted members,
    fixed separators, no insignificant whitespace, and `NaN`/`Infinity` refused. The packet's
    closed-input rules (no floats, closed member set, no duplicate members, valid UTF-8) are
    enforced by :func:`decode_task_content` before anything is serialised, so an unnormalised
    float or lone surrogate cannot reach the digest. The payload is hashed in its normalised
    closed form, so a trim/NFC-equivalent title and an equivalent RFC3339 spelling of one
    instant hash the same.
    """
    return _payload_digest(decode_task_content(payload))


def _hex_text(value: object, label: str, pattern: re.Pattern[str]) -> str:
    text = _text(value, label)
    if pattern.fullmatch(text) is None:
        raise TaskRecordRefused(f"{label} does not have its closed form")
    return text


def decode_reviewed_envelope(envelope: object) -> ReviewedTaskEnvelope:
    """Decode the exact reviewed revision identity packet section 5.2.2 digests.

    Exactly the eight members are accepted. Row 15 is `task.create`, its `targetRef` is
    the fixed Workspace-local destination token, and its `targetRevision` is `null`: the
    reviewed content is bound by `payloadDigest` inside the request digest, not by the
    target key (refute F8).
    """
    mapping = _mapping(envelope, "the reviewed envelope")
    _exact(mapping, _ENVELOPE_FIELDS, "the reviewed envelope")
    conversation_id = _identifier(mapping["conversationId"], "the conversation")
    effect_kind = _text(mapping["effectKind"], "the effect kind")
    if effect_kind != TASK_CREATE_EFFECT_KIND:
        raise TaskRecordRefused(
            "the reviewed envelope is not a task.create revision"
        )
    payload_hex = _hex_text(
        mapping["payloadDigest"], "the reviewed payload digest", _PAYLOAD_DIGEST
    )
    proposal_id = _text(mapping["proposalId"], "the proposal")
    if _PROPOSAL_ID.fullmatch(proposal_id) is None:
        raise TaskRecordRefused("the proposal is not a Core prop: identity")
    revision = mapping["revision"]
    if (
        type(revision) is not int
        or isinstance(revision, bool)
        or not 1 <= revision <= _MAX_REVISION
    ):
        raise TaskRecordRefused("the reviewed revision is an integer in 1..2147483647")
    target_ref = _text(mapping["targetRef"], "the reviewed target")
    if target_ref != WORKSPACE_TASK_DESTINATION:
        raise TaskRecordRefused(
            "the reviewed target is not the fixed Workspace-local destination token"
        )
    if mapping["targetRevision"] is not None:
        raise TaskRecordRefused(
            "a task.create revision states no external target revision"
        )
    workspace_id = _identifier(mapping["workspaceId"], "the reviewed workspace")
    return ReviewedTaskEnvelope(
        conversation_id=conversation_id,
        effect_kind=effect_kind,
        payload_digest=payload_hex,
        proposal_id=proposal_id,
        revision=revision,
        target_ref=target_ref,
        target_revision=None,
        workspace_id=workspace_id,
    )


def request_digest(envelope: object, payload: object) -> str:
    """`requestDigest` in Core's stored form: `sha256:` + 64 lowercase hex.

    The digest is over exactly the eight members packet section 5.2.2 names, and the
    envelope's own `payloadDigest` must be the payload's digest -- a reviewed revision
    whose digest names different content is refused before it can be declared.
    """
    reviewed = decode_reviewed_envelope(envelope)
    recomputed = payload_digest(payload)
    if reviewed.payload_digest != recomputed:
        raise TaskRecordRefused(
            "the reviewed payload digest does not match the reviewed payload"
        )
    document = to_canonical_json(
        {
            "conversationId": reviewed.conversation_id,
            "effectKind": reviewed.effect_kind,
            "payloadDigest": reviewed.payload_digest,
            "proposalId": reviewed.proposal_id,
            "revision": reviewed.revision,
            "targetRef": reviewed.target_ref,
            "targetRevision": reviewed.target_revision,
            "workspaceId": reviewed.workspace_id,
        }
    )
    return "sha256:" + sha256(document.encode("utf-8")).hexdigest()


# --- the approval fact ----------------------------------------------------------------


def _identifier(value: object, label: str) -> str:
    text = _text(value, label)
    if _IDENTIFIER.fullmatch(text) is None:
        raise TaskRecordRefused(f"{label} is a bounded identifier")
    return text


def _decision_principal(
    connection: sqlite3.Connection, *, workspace_id: str, approval_id: str
) -> str:
    """The approving owner's principal, bound from the approval decision's `decided_by`."""
    row = connection.execute(
        "SELECT d.decided_by FROM omnivia_runtime_approval_decisions d "
        "WHERE d.workspace_id = ? AND d.approval_id = ? AND d.decision = 'approved'",
        (workspace_id, approval_id),
    ).fetchone()
    if row is None or type(row[0]) is not str or _IDENTIFIER.fullmatch(str(row[0])) is None:
        raise TaskRecordRefused(
            "the approving principal cannot be bound from an approved decision"
        )
    return str(row[0])


def resolve_task_assignee(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    approval_id: str,
    assignee: TaskAssignee,
) -> str | None:
    """The durable principal `approving_owner` binds to, or `None` for `unassigned`.

    `unassigned` is always valid: the local record permits no assignee. The
    `approving_owner` option is refused when the approval decision's `decided_by` fact
    cannot be bound -- the display text or identifier a proposal might carry is never a
    substitute and is not even accepted as a payload field.
    """
    if assignee.kind == ASSIGNEE_UNASSIGNED:
        return None
    if assignee.kind != ASSIGNEE_APPROVING_OWNER:
        raise TaskRecordRefused("the assignee kind is not a closed assignment choice")
    return _decision_principal(
        connection, workspace_id=workspace_id, approval_id=approval_id
    )


# --- the record -----------------------------------------------------------------------


_TASK_COLUMNS: Final = (
    "workspace_id, task_id, effect_intent_id, title, due_kind, due_date, "
    "due_instant, due_time_zone, assignee_kind, assignee_principal, created_at_us"
)
_TASK_TABLE: Final = "omnivia_core_local_tasks"


def _has_local_task_record(connection: sqlite3.Connection) -> bool:
    """Whether this workspace has 0102's Core-local task table."""
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_TASK_TABLE,),
        ).fetchone()
        is not None
    )


def _stored_due(row: tuple[object, ...]) -> TaskDue:
    """Re-validate one stored due row; a tampered row raises rather than reads."""
    kind, date, instant, time_zone = row
    if kind == DUE_NONE:
        return _due({"kind": DUE_NONE})
    if kind == DUE_DATE:
        return _due({"kind": DUE_DATE, "date": date, "timeZone": time_zone})
    if kind == DUE_DATE_TIME:
        return _due(
            {"kind": DUE_DATE_TIME, "instant": instant, "timeZone": time_zone}
        )
    raise StorageError("a stored Core-local task has an unknown due kind")


def _stored_assignee(kind: object, principal: object) -> tuple[TaskAssignee, str | None]:
    assignee = _assignee({"kind": kind})
    if assignee.kind == ASSIGNEE_UNASSIGNED:
        if principal is not None:
            raise StorageError("a stored unassigned task carries a principal")
        return assignee, None
    if type(principal) is not str or _IDENTIFIER.fullmatch(principal) is None:
        raise StorageError("a stored approving-owner task carries no bound principal")
    return assignee, principal


def _task_from_row(workspace_id: str, row: tuple[object, ...]) -> LocalTask:
    title = _title(row[3])
    created_at_us = row[10]
    if type(created_at_us) is not int or isinstance(created_at_us, bool):
        raise StorageError("a stored Core-local task has no commit instant")
    due = _stored_due((row[4], row[5], row[6], row[7]))
    assignee, principal = _stored_assignee(row[8], row[9])
    content = TaskContent(title=title, due=due, assignee=assignee)
    return LocalTask(
        workspace_id=workspace_id,
        task_id=str(row[1]),
        effect_intent_id=str(row[2]),
        title=title,
        due=due,
        assignee=assignee,
        assignee_principal=principal,
        created_at_us=created_at_us,
        payload_digest=_payload_digest(content),
    )


def read_local_task(
    connection: sqlite3.Connection, *, workspace_id: str, effect_intent_id: str
) -> LocalTask | None:
    """The one committed task an intent created, rebuilt from its own columns."""
    row = connection.execute(
        f"SELECT {_TASK_COLUMNS} FROM omnivia_core_local_tasks "
        "WHERE workspace_id = ? AND effect_intent_id = ?",
        (workspace_id, effect_intent_id),
    ).fetchone()
    if row is None:
        return None
    return _task_from_row(workspace_id, tuple(row))


def _insert_task(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    task_id: str,
    effect_intent_id: str,
    content: TaskContent,
    assignee_principal: str | None,
    created_at_us: int,
) -> None:
    """Insert the one task row, between the issue fact and the receipt (ADR-056 order)."""
    connection.execute(
        f"INSERT INTO omnivia_core_local_tasks ({_TASK_COLUMNS}) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            workspace_id,
            task_id,
            effect_intent_id,
            content.title,
            content.due.kind,
            content.due.date,
            content.due.instant,
            content.due.time_zone,
            content.assignee.kind,
            assignee_principal,
            created_at_us,
        ),
    )


# --- the one fenced create ------------------------------------------------------------


def _instant_us(value: str) -> int:
    """One Core canonical timestamp as the microsecond instant it states."""
    return (datetime.fromisoformat(value) - _EPOCH) // timedelta(microseconds=1)


def _timestamp_us(value: int) -> str:
    """One Core microsecond instant in the RFC3339 spelling receipts store."""
    return _canonical_instant(_EPOCH + timedelta(microseconds=value))


def _digest(value: object, label: str) -> str:
    text = _text(value, label)
    if _CHECKSUM.fullmatch(text) is None:
        raise TaskRecordRefused(f"{label} is a canonical sha256 content digest")
    return text


def _minted_ids(workspace_id: str, effect_intent_id: str) -> tuple[str, str, str, str]:
    """The Core-minted task id and the derived receipt and settlement identifiers.

    The task id is a governed identifier derived from the immutable binding (workspace
    and intent), so one intent has one task however many times the create is retried, and
    a renderer or proposal never supplies it. The receipt names the task.
    """
    digest = sha256(
        f"core-local-task\x1f{workspace_id}\x1f{effect_intent_id}".encode()
    ).hexdigest()[:32]
    return (
        f"{_TASK_ID_PREFIX}{digest}",
        f"{_RECEIPT_ID_PREFIX}{_TASK_ID_PREFIX}{digest}",
        f"local-issue-{digest}",
        f"local-applied-{digest}",
    )


def _recheck(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    approval_id: str,
    effect_intent_id: str,
    envelope: ReviewedTaskEnvelope,
    request_digest: str,
    content: TaskContent,
    core_now_us: int,
) -> str | None:
    """Prove the exact approved binding and the local path, under the write lock.

    Returns the approver principal to store for `approving_owner`, or `None`. Every read
    is a Core row; nothing here trusts the caller's view of the approval, the intent or
    the ledger.
    """
    intent = read_effect_intent(
        connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
    )
    if intent is None:
        raise TaskRecordRefused("the reviewed intent is not declared in this workspace")
    if intent.effect_kind != TASK_CREATE_EFFECT_KIND:
        raise TaskRecordRefused("the intent is not a task.create effect")
    if intent.target_key != WORKSPACE_TASK_DESTINATION:
        raise TaskRecordRefused(
            "the intent is not bound to the fixed Workspace-local destination token"
        )
    if (
        read_effect_intent_settlement_path(
            connection,
            workspace_id=workspace_id,
            effect_intent_id=effect_intent_id,
        )
        != LOCAL_SAME_DATABASE
    ):
        raise TaskRecordRefused(
            "the intent is not on the local_same_database settlement path"
        )
    if intent.request_digest != request_digest:
        raise TaskRecordRefused(
            "the request digest conflicts with the declared intent; a changed "
            "envelope revision needs a new intent and a fresh approval"
        )
    recomputed = _payload_digest(content)
    if recomputed != envelope.payload_digest:
        raise TaskRecordRefused(
            "the reviewed payload does not match the reviewed payload digest"
        )
    existing = read_local_task(
        connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
    )
    if existing is not None:
        raise _LocalTaskReplay(existing)
    approval = read_approval(
        connection, workspace_id=workspace_id, approval_id=approval_id
    )
    if approval is None:
        raise TaskRecordRefused("the approval is not in this workspace")
    if approval.decision != "approved":
        raise TaskRecordRefused("the approval has not been approved")
    if (
        approval.effect_intent_id,
        approval.request_digest,
        approval.target_key,
    ) != (effect_intent_id, request_digest, intent.target_key):
        raise TaskRecordRefused(
            "the approval is not bound to this exact reviewed action"
        )
    if approval.run_id != intent.run_id:
        raise TaskRecordRefused("the approval and the intent name different runs")
    if approval.expires_at is None:
        raise TaskRecordRefused(
            "the approval states no deadline, so issue-time freshness cannot be proved"
        )
    if core_now_us >= _instant_us(approval.expires_at):
        raise TaskRecordRefused("the approval has expired at issue time")
    if (
        read_action_lifecycle(
            connection, workspace_id=workspace_id, approval_id=approval_id
        )
        is not None
    ):
        raise TaskRecordRefused(
            "the action carries a lifecycle fact; a revoked or cancelled approval "
            "creates nothing"
        )
    if (
        read_unsettled_stop_request(
            connection, workspace_id=workspace_id, run_id=intent.run_id
        )
        is not None
    ):
        raise TaskRecordRefused(
            "the run carries an unsettled stop request; nothing is created under a stop"
        )
    head = read_effect_head(
        connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
    )
    if head.effect_settlement_id is not None or head.outcome is not None:
        raise TaskRecordRefused(
            "the intent already carries an effect answer; a local task is created "
            "only for a still-predeclared intent"
        )
    if content.assignee.kind == ASSIGNEE_APPROVING_OWNER:
        return _decision_principal(
            connection, workspace_id=workspace_id, approval_id=approval_id
        )
    return None


def create_local_task(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    approval_id: str,
    effect_intent_id: str,
    envelope: object,
    payload: object,
    core_now_us: int,
    audit_ref: str,
) -> LocalTaskResult:
    """Create one Core-local task atomically, or refuse with nothing visible.

    `envelope` is the reviewed revision identity from which packet section 5.2.2's
    `requestDigest` is recomputed; `payload` is the reviewed closed content whose
    `payloadDigest` sits inside it. See the module docstring for the record, the checks
    and the transaction. The call owns its transaction: a caller already inside one is
    refused rather than joined, so a create that fails cannot be committed by someone
    else's later success.
    """
    _identifier(workspace_id, "the task workspace")
    _identifier(approval_id, "the approval")
    _identifier(effect_intent_id, "the effect intent")
    _identifier(audit_ref, "the audit reference")
    reviewed = decode_reviewed_envelope(envelope)
    if reviewed.workspace_id != workspace_id:
        raise TaskRecordRefused(
            "the reviewed envelope names another workspace; a proposal is never moved"
        )
    content = decode_task_content(payload)
    digest = request_digest(envelope, payload)
    if type(core_now_us) is not int or isinstance(core_now_us, bool) or core_now_us <= 0:
        raise TaskRecordRefused("the Core clock instant is a positive integer")
    if type(fencing_generation) is not int or isinstance(fencing_generation, bool):
        raise TaskRecordRefused("the fencing generation is an integer")
    if connection.in_transaction:
        raise TaskRecordRefused(
            "a local task is created in its own fenced transaction; commit the "
            "caller's transaction first"
        )
    if not _has_local_task_record(connection):
        raise TaskRecordRefused(
            "this workspace predates 0102 and records no Core-local tasks"
        )
    intent = read_effect_intent(
        connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
    )
    if intent is None:
        raise TaskRecordRefused("the reviewed intent is not declared in this workspace")
    if intent.effect_kind != TASK_CREATE_EFFECT_KIND:
        raise TaskRecordRefused("the intent is not a task.create effect")
    if intent.request_digest != digest:
        raise TaskRecordRefused(
            "the request digest conflicts with the declared intent; a changed "
            "envelope revision needs a new intent and a fresh approval"
        )
    existing = read_local_task(
        connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
    )
    if existing is not None:
        if existing.payload_digest != reviewed.payload_digest:
            raise TaskRecordRefused(
                "the stored task does not match the replayed payload digest; this is "
                "an idempotency conflict"
            )
        return LocalTaskResult(task=existing, replayed=True)

    task_id, receipt_id, issue_settlement_id, applied_settlement_id = _minted_ids(
        workspace_id, effect_intent_id
    )
    reconciliation_id = f"local-link-{task_id[len(_TASK_ID_PREFIX):]}"
    receipt = EffectReceipt(
        workspace_id=workspace_id,
        effect_receipt_id=receipt_id,
        run_id=intent.run_id,
        effect_intent_id=effect_intent_id,
        observed_at=_timestamp_us(core_now_us),
        response_digest=digest,
    )
    resolved: list[str | None] = [None]

    def before_issue(candidate: sqlite3.Connection) -> None:
        resolved[0] = _recheck(
            candidate,
            workspace_id=workspace_id,
            approval_id=approval_id,
            effect_intent_id=effect_intent_id,
            envelope=reviewed,
            request_digest=digest,
            content=content,
            core_now_us=core_now_us,
        )

    def local_write(candidate: sqlite3.Connection) -> None:
        _insert_task(
            candidate,
            workspace_id=workspace_id,
            task_id=task_id,
            effect_intent_id=effect_intent_id,
            content=content,
            assignee_principal=resolved[0],
            created_at_us=core_now_us,
        )

    replayed_task: LocalTask | None = None
    replay_conflict = False
    try:
        record_local_effect(
            connection,
            identity,
            workspace_id=workspace_id,
            fencing_generation=fencing_generation,
            receipt=receipt,
            issue_settlement_id=issue_settlement_id,
            effect_settlement_id=applied_settlement_id,
            effect_reconciliation_id=reconciliation_id,
            applied_at_us=core_now_us,
            reconciled_by=RECONCILED_BY,
            audit_ref=audit_ref,
            before_issue=before_issue,
            local_write=local_write,
        )
    except _LocalTaskReplay as replay:
        # A concurrent call committed first. Raise after the handler so nothing is
        # chained into the refusal; the transaction has already rolled back empty.
        replayed_task = replay.task
        replay_conflict = replay.task.payload_digest != reviewed.payload_digest
    if replay_conflict:
        raise TaskRecordRefused(
            "the stored task does not match the replayed payload digest; this is an "
            "idempotency conflict"
        )
    if replayed_task is not None:
        return LocalTaskResult(task=replayed_task, replayed=True)
    task = read_local_task(
        connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
    )
    if task is None:  # pragma: no cover - the committed row is the create's own write
        raise StorageError("a committed Core-local task could not be read back")
    return LocalTaskResult(task=task, replayed=False)


__all__ = [
    "ASSIGNEE_APPROVING_OWNER",
    "ASSIGNEE_KINDS",
    "ASSIGNEE_UNASSIGNED",
    "DUE_DATE",
    "DUE_DATE_TIME",
    "DUE_KINDS",
    "DUE_NONE",
    "RECONCILED_BY",
    "TASK_CREATE_EFFECT_KIND",
    "WORKSPACE_TASK_DESTINATION",
    "LocalTask",
    "LocalTaskResult",
    "TaskAssignee",
    "TaskContent",
    "TaskDue",
    "TaskRecordRefused",
    "create_local_task",
    "decode_reviewed_envelope",
    "decode_task_content",
    "payload_digest",
    "read_local_task",
    "request_digest",
    "resolve_task_assignee",
]
