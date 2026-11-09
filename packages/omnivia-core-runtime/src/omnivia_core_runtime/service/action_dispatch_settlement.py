"""Admit Platform's dispatch report, settle from an exact receipt, project from Core rows
(R151 B1 finding 6; default-unwired, no route, no provider, no migration).

**Approval is not success.** `authorize_governed_action_dispatch` already commits the
`unknown` issue before a permit exists, so an action is durably `unknown` before Platform
dispatches anything. This module is what happens after: it admits the report Platform
returns, and it rebuilds what a reader may be told, from Core's own rows only.

**The report is a closed, untrusted wire union** -- `receipt`, `no_receipt`,
`not_dispatched` or `refused` -- decoded by :func:`decode_dispatch_report`. Anything
extra, missing, mistyped or malformed is refused before any state is read or written.

**Only an exact observed receipt settles.** :func:`admit_dispatch_report` re-reads the
approval, the broker decision and its consumed challenge, the allowed dispatch audit row,
the intent, and the effect head, and requires the action to be the one immutable binding
the caller named and its head to be durably issued-`unknown` (or already `committed`,
for a replay). A receipt then retains the canonical `EffectReceipt` and links it
`committed` through the existing fenced writer in one transaction, whether or not the
originating Attempt is still open (0090 admits a receipt for any issued intent). An exact
replay of the retained receipt converges to the same answer and writes nothing; any
different receipt for the intent, or a receipt id owned by another intent, fails closed
and rolls back.

**Everything else leaves the ledger alone.** `no_receipt` (the effect may have crossed),
`refused` (whatever the reason -- `intent_already_issued` and `decision_already_used`
say a dispatch may already have happened) and `not_dispatched/effect_not_sent` write
nothing and read back as `unknown`. Conservative limit for `effect_not_sent`: Platform's
word that nothing was sent is a claim, not a Core fact, and `not_committed` after an
issued `unknown` is a 0024 `NOT_APPLIED` link -- the one transition
`effect_reconciliation` (R4) forbids writing until it is decided what a later
contradicting receipt means. No retry or resend happens here either way.

**The projection** (:func:`project_governed_action`) is a pure read of the approval and
its decision, the broker decision, the 0099 lifecycle, the effect head and the retained
receipt. It carries no comment, secret, provider datum, destination or credential
reference, and derives nothing from approval, broker prose, C8 or renderer input: a
terminal outcome appears only from the effect head. `committed`/`receipt_observed` means
exactly "a receipt was retained and the ledger committed" -- the receipt contract carries
no provider success or failure, so none is called `succeeded` or inferred from its digest.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import astuple, dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from omnivia_core.contracts.v1 import (
    CONTENT_CHECKSUM_PATTERN,
    EFFECT_OUTCOME_COMMITTED,
    EFFECT_OUTCOME_NOT_COMMITTED,
    EFFECT_OUTCOME_UNKNOWN,
    IDENTIFIER_PATTERN,
    TIMESTAMP_PATTERN,
    EffectReceipt,
)
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.action_lifecycle import read_action_lifecycle
from omnivia_core_runtime.storage.agent_runtime import (
    read_approval,
    read_effect_intent,
    runtime_writer,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.runtime_effect_head import (
    EFFECT_HEAD_BRANCHED,
    EffectHead,
    read_effect_head,
)

REPORT_RECEIPT: Final = "receipt"
REPORT_NO_RECEIPT: Final = "no_receipt"
REPORT_NOT_DISPATCHED: Final = "not_dispatched"
REPORT_REFUSED: Final = "refused"

#: The closed `reason` literal each reason-bearing status admits.
_NO_RECEIPT_REASON: Final = "dispatched_without_receipt"
_NOT_DISPATCHED_REASON: Final = "effect_not_sent"
_REFUSED_REASONS: Final = frozenset(
    {
        "malformed_permit",
        "permit_not_current",
        "intent_already_issued",
        "decision_already_used",
        "no_route",
    }
)
_RECEIPT_FIELDS: Final = (
    "workspace_id",
    "effect_receipt_id",
    "run_id",
    "effect_intent_id",
    "observed_at",
    "response_digest",
)

PROJECTION_SCHEMA_VERSION: Final = "omnivia.governed-action.v1"
PROJECTION_FIELDS: Final = (
    "schema_version",
    "workspace_id",
    "run_id",
    "approval_id",
    "effect_intent_id",
    "request_digest",
    "target_key",
    "review_state",
    "lifecycle",
    "outcome",
)
PROJECTION_OPTIONAL_FIELDS: Final = (
    "lifecycle_kind",
    "lifecycle_disposition",
    "effect_receipt_id",
)
PROJECTION_REVIEW_STATES: Final = ("awaiting_review", "approved", "denied")
PROJECTION_LIFECYCLES: Final = (
    "awaiting_review",
    "denied",
    "approved_not_issued",
    "interrupted_before_issue",
    "issued",
    "receipt_observed",
)
PROJECTION_OUTCOMES: Final = ("none", "not_committed", "outcome_unknown", "committed")

_IDENTIFIER: Final = re.compile(IDENTIFIER_PATTERN)
_CHECKSUM: Final = re.compile(CONTENT_CHECKSUM_PATTERN)
_TIMESTAMP: Final = re.compile(TIMESTAMP_PATTERN)
_RECONCILED_BY: Final = "action-dispatch-settlement"
_AUDIT: Final = "omnivia_runtime_action_dispatch_audit"
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)


def _instant_us(value: str) -> int:
    """A receipt `observed_at` already matched by `_TIMESTAMP`, as exact microseconds."""
    return (datetime.fromisoformat(value) - _EPOCH) // timedelta(microseconds=1)


def _derived_id(kind: str, effect_intent_id: str) -> str:
    """A bounded settlement or link id, one per kind per intent (same ids as before)."""
    return f"{kind}-{hashlib.sha256(effect_intent_id.encode('utf-8')).hexdigest()[:32]}"


class DispatchReportRefused(StorageError):
    """The report, or the action it is admitted against, is refused; nothing was written."""


# --- the closed report --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DispatchReport:
    status: str
    reason: str | None = None
    receipt: EffectReceipt | None = None


def decode_dispatch_report(wire: object) -> DispatchReport:
    """Decode Platform's closed report union, or raise :class:`DispatchReportRefused`."""
    mapping = _mapping(wire, "the dispatch report")
    status = mapping.get("status")
    if status == REPORT_RECEIPT:
        _exact(mapping, ("status", "receipt"))
        return DispatchReport(REPORT_RECEIPT, receipt=_decode_receipt(mapping["receipt"]))
    admitted = {
        REPORT_NO_RECEIPT: frozenset({_NO_RECEIPT_REASON}),
        REPORT_NOT_DISPATCHED: frozenset({_NOT_DISPATCHED_REASON}),
        REPORT_REFUSED: _REFUSED_REASONS,
    }
    if type(status) is not str or status not in admitted:
        raise DispatchReportRefused("the dispatch report status is not in the closed union")
    _exact(mapping, ("status", "reason"))
    reason = mapping["reason"]
    if type(reason) is not str or reason not in admitted[status]:
        raise DispatchReportRefused(f"the {status} report reason is not in its closed set")
    return DispatchReport(status, reason=reason)


def _decode_receipt(wire: object) -> EffectReceipt:
    mapping = _mapping(wire, "the dispatch receipt")
    _exact(mapping, _RECEIPT_FIELDS)
    if any(type(mapping[name]) is not str for name in _RECEIPT_FIELDS):
        raise DispatchReportRefused("every dispatch receipt field is a string")
    values = {name: str(mapping[name]) for name in _RECEIPT_FIELDS}
    for name in ("workspace_id", "effect_receipt_id", "run_id", "effect_intent_id"):
        if len(values[name]) > 128 or not _IDENTIFIER.fullmatch(values[name]):
            raise DispatchReportRefused(f"the receipt {name} is not a bounded identifier")
    if not _CHECKSUM.fullmatch(values["response_digest"]):
        raise DispatchReportRefused("the receipt response digest is not canonical sha256")
    try:
        if not _TIMESTAMP.fullmatch(values["observed_at"]):
            raise ValueError
        datetime.fromisoformat(values["observed_at"])
    except ValueError:
        raise DispatchReportRefused(
            "the receipt observed_at is not a canonical UTC instant"
        ) from None
    return EffectReceipt(
        workspace_id=values["workspace_id"],
        effect_receipt_id=values["effect_receipt_id"],
        run_id=values["run_id"],
        effect_intent_id=values["effect_intent_id"],
        observed_at=values["observed_at"],
        response_digest=values["response_digest"],
    )


def _mapping(value: object, label: str) -> dict[str, object]:
    # Exact plain dict, as a JSON decoder yields: a subclass or custom Mapping can lie on read.
    if type(value) is not dict or any(type(key) is not str for key in value):
        raise DispatchReportRefused(f"{label} is a plain string-keyed object")
    return value


def _exact(mapping: dict[str, object], names: tuple[str, ...]) -> None:
    if set(mapping) != set(names):
        raise DispatchReportRefused(
            f"the report carries exactly {sorted(names)}; extra or missing fields are refused"
        )


# --- admission ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionIdentity:
    """The one approved action a report is admitted against, named by the caller."""

    workspace_id: str
    approval_id: str
    effect_intent_id: str
    request_digest: str
    target_key: str
    broker_decision_id: str
    run_id: str


@dataclass(frozen=True, slots=True)
class DispatchSettlement:
    """What the ledger says after admission: `committed`, or still `unknown`."""

    outcome: str
    effect_receipt_id: str | None
    replayed: bool


def admit_dispatch_report(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    fencing_generation: int,
    action: ActionIdentity,
    report: object,
    core_now_us: int,
    audit_ref: str,
) -> DispatchSettlement:
    """Admit one Platform report for one action; only an exact receipt writes.

    Raises (writing nothing) for a malformed report, a substituted identity, an action
    that is not the approved, review-consumed, dispatch-audited, issued binding, a
    receipt that conflicts with the one retained, or a stale fence.
    """
    decoded = decode_dispatch_report(report)
    if type(core_now_us) is not int or core_now_us < 0:
        raise DispatchReportRefused("core_now_us is not a non-negative integer")
    if connection.in_transaction:
        raise DispatchReportRefused(
            "a dispatch report is admitted in its own transaction; commit the caller's first"
        )
    receipt = decoded.receipt
    if receipt is not None and (
        receipt.workspace_id,
        receipt.run_id,
        receipt.effect_intent_id,
    ) != (action.workspace_id, action.run_id, action.effect_intent_id):
        raise DispatchReportRefused("the receipt names another workspace, run or effect")
    head = _prove(connection, action)
    if receipt is None:
        # Absence, refusal and 'not sent' are never an answer: the head is reported as read.
        return _settlement(connection, action, head, replayed=False)

    wanted = (receipt.effect_receipt_id, _instant_us(receipt.observed_at), receipt.response_digest)
    with runtime_writer(
        connection,
        identity,
        workspace_id=action.workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        head = _prove(connection, action)  # again, under the write lock
        stored = _stored_receipt(connection, action)
        if stored is not None and stored != wanted:
            raise DispatchReportRefused(
                "the effect already retains a different receipt; it is never replaced"
            )
        if head.outcome == EFFECT_OUTCOME_COMMITTED and stored is not None:
            return _settlement(connection, action, head, replayed=True)
        # The schema only bars a receipt older than the intent; it must follow the issue.
        issued_us = connection.execute(
            "SELECT MIN(settled_at_us) FROM omnivia_runtime_effect_settlements "
            "WHERE workspace_id = ? AND effect_intent_id = ? AND outcome = 'unknown'",
            (action.workspace_id, action.effect_intent_id),
        ).fetchone()[0]
        if issued_us is None or wanted[1] < issued_us:
            raise DispatchReportRefused("the receipt was observed before the effect was issued")
        if head.outcome != EFFECT_OUTCOME_UNKNOWN or head.resolution == EFFECT_HEAD_BRANCHED:
            raise DispatchReportRefused("the effect is not issued and unresolved")
        try:
            if stored is None:
                writer.retain_effect_receipt(receipt)
            writer.link_effect_applied(
                effect_intent_id=action.effect_intent_id,
                effect_settlement_id=_derived_id("applied", action.effect_intent_id),
                effect_reconciliation_id=_derived_id("link", action.effect_intent_id),
                reconciled_at_us=core_now_us,
                reconciled_by=_RECONCILED_BY,
                audit_ref=audit_ref,
            )
        except sqlite3.IntegrityError as error:
            raise DispatchReportRefused("the receipt conflicts with durable state") from error
    return DispatchSettlement(EFFECT_OUTCOME_COMMITTED, receipt.effect_receipt_id, False)


def _prove(connection: sqlite3.Connection, action: ActionIdentity) -> EffectHead:
    """Re-read Core's rows: the exact immutable binding, and an issued head or a committed one."""
    for value in astuple(action):
        if type(value) is not str or not value or len(value) > 256:
            raise DispatchReportRefused("the action identity is not bounded strings")
    workspace_id = action.workspace_id
    approval = read_approval(
        connection, workspace_id=workspace_id, approval_id=action.approval_id
    )
    if (
        approval is None
        or approval.decision != "approved"
        or approval.broker_decision_id != action.broker_decision_id
        or approval.run_id != action.run_id
        or (approval.effect_intent_id, approval.request_digest, approval.target_key)
        != (action.effect_intent_id, action.request_digest, action.target_key)
    ):
        raise DispatchReportRefused("the approval is not an approved binding of this action")
    intent = read_effect_intent(
        connection, workspace_id=workspace_id, effect_intent_id=action.effect_intent_id
    )
    if intent is None or (intent.run_id, intent.request_digest, intent.target_key) != (
        action.run_id,
        action.request_digest,
        action.target_key,
    ):
        raise DispatchReportRefused("the declared intent is not this action")
    consumed = connection.execute(
        "SELECT 1 FROM omnivia_runtime_approval_broker_decisions b "
        "JOIN omnivia_runtime_action_review_consumptions k "
        "ON k.workspace_id = b.workspace_id AND k.approval_id = b.approval_id "
        "AND k.broker_decision_id = b.broker_decision_id "
        "WHERE b.workspace_id = ? AND b.approval_id = ? AND b.broker_decision_id = ? "
        "AND k.decision = 'approved' AND k.effect_intent_id = ?",
        (
            workspace_id,
            action.approval_id,
            action.broker_decision_id,
            action.effect_intent_id,
        ),
    ).fetchone()
    dispatched = connection.execute(
        f"SELECT 1 FROM {_AUDIT} WHERE workspace_id = ? AND allowed = 1 "
        "AND approval_id = ? AND effect_intent_id = ? AND decision_id = ? "
        "AND run_id = ? AND request_digest = ? AND target_key = ?",
        (
            workspace_id,
            action.approval_id,
            action.effect_intent_id,
            action.broker_decision_id,
            action.run_id,
            action.request_digest,
            action.target_key,
        ),
    ).fetchone()
    if consumed is None or dispatched is None:
        raise DispatchReportRefused("the action has no consumed review and allowed dispatch")
    head = read_effect_head(
        connection, workspace_id=workspace_id, effect_intent_id=action.effect_intent_id
    )
    if head.resolution == EFFECT_HEAD_BRANCHED or head.outcome not in (
        EFFECT_OUTCOME_UNKNOWN,
        EFFECT_OUTCOME_COMMITTED,
    ):
        raise DispatchReportRefused("the effect is not durably issued")
    return head


def _stored_receipt(
    connection: sqlite3.Connection, action: ActionIdentity
) -> tuple[str, int, str] | None:
    rows = connection.execute(
        "SELECT effect_receipt_id, observed_at_us, response_digest "
        "FROM omnivia_runtime_effect_receipts WHERE workspace_id = ? AND effect_intent_id = ?",
        (action.workspace_id, action.effect_intent_id),
    ).fetchall()
    if len(rows) > 1:
        raise DispatchReportRefused("the effect retains more than one receipt")
    return None if not rows else (str(rows[0][0]), int(rows[0][1]), str(rows[0][2]))


def _settlement(
    connection: sqlite3.Connection,
    action: ActionIdentity,
    head: EffectHead,
    *,
    replayed: bool,
) -> DispatchSettlement:
    if head.outcome != EFFECT_OUTCOME_COMMITTED:
        return DispatchSettlement(EFFECT_OUTCOME_UNKNOWN, None, False)
    return DispatchSettlement(
        EFFECT_OUTCOME_COMMITTED,
        _committed_receipt_id(connection, action.workspace_id, head),
        replayed,
    )


def _committed_receipt_id(
    connection: sqlite3.Connection, workspace_id: str, head: EffectHead
) -> str:
    row = connection.execute(
        "SELECT s.effect_receipt_id FROM omnivia_runtime_effect_settlements s "
        "JOIN omnivia_runtime_effect_receipts r ON r.workspace_id = s.workspace_id "
        "AND r.effect_receipt_id = s.effect_receipt_id "
        "AND r.effect_intent_id = s.effect_intent_id "
        "WHERE s.workspace_id = ? AND s.effect_settlement_id = ? AND s.outcome = 'committed'",
        (workspace_id, head.effect_settlement_id),
    ).fetchone()
    if row is None:
        raise StorageError("a committed effect has no retained receipt")
    return str(row[0])


# --- the projection -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionProjection:
    """One action as Core's rows say it is. Equal rows give an equal, byte-identical wire."""

    workspace_id: str
    run_id: str
    approval_id: str
    effect_intent_id: str
    request_digest: str
    target_key: str
    review_state: str
    lifecycle: str
    outcome: str
    lifecycle_kind: str | None = None
    lifecycle_disposition: str | None = None
    effect_receipt_id: str | None = None

    def to_wire(self) -> dict[str, object]:
        wire: dict[str, object] = {
            "schema_version": PROJECTION_SCHEMA_VERSION,
            "workspace_id": self.workspace_id,
            "run_id": self.run_id,
            "approval_id": self.approval_id,
            "effect_intent_id": self.effect_intent_id,
            "request_digest": self.request_digest,
            "target_key": self.target_key,
            "review_state": self.review_state,
            "lifecycle": self.lifecycle,
            "outcome": self.outcome,
        }
        for name in PROJECTION_OPTIONAL_FIELDS:
            if getattr(self, name) is not None:
                wire[name] = getattr(self, name)
        return wire


def project_governed_action(
    connection: sqlite3.Connection, *, workspace_id: str, approval_id: str
) -> ActionProjection | None:
    """Rebuild one action's projection from durable rows only, or `None` if there is none.

    Review state comes from the approval's decision; the outcome comes from the effect
    head alone, so neither approval nor a lifecycle request ever reads as terminal.

    Every read happens in one SQLite snapshot: a transaction opened here is committed or
    rolled back here; one the caller already owns is left untouched.
    """
    owns_transaction = not connection.in_transaction
    if owns_transaction:
        connection.execute("BEGIN")
    try:
        projection = _project(connection, workspace_id, approval_id)
    except BaseException:
        if owns_transaction:
            connection.execute("ROLLBACK")
        raise
    if owns_transaction:
        connection.execute("COMMIT")
    return projection


def _project(
    connection: sqlite3.Connection, workspace_id: str, approval_id: str
) -> ActionProjection | None:
    approval = read_approval(connection, workspace_id=workspace_id, approval_id=approval_id)
    if (
        approval is None
        or approval.effect_intent_id is None
        or approval.request_digest is None
        or approval.target_key is None
    ):
        return None
    intent_id = approval.effect_intent_id
    lifecycle = read_action_lifecycle(
        connection, workspace_id=workspace_id, approval_id=approval_id
    )
    head = read_effect_head(connection, workspace_id=workspace_id, effect_intent_id=intent_id)
    review = (
        "awaiting_review"
        if approval.decision is None
        else "approved"
        if approval.decision == "approved"
        else "denied"
    )
    receipt_id: str | None = None
    if head.resolution == EFFECT_HEAD_BRANCHED:
        raise StorageError("the effect head is branched or malformed")
    if head.outcome == EFFECT_OUTCOME_UNKNOWN:
        stage, outcome = "issued", "outcome_unknown"
    elif head.outcome == EFFECT_OUTCOME_COMMITTED:
        stage, outcome = "receipt_observed", "committed"
        receipt_id = _committed_receipt_id(connection, workspace_id, head)
    elif head.outcome == EFFECT_OUTCOME_NOT_COMMITTED:
        outcome = "not_committed"
        if review == "denied":
            stage = "denied"
        elif lifecycle is not None and lifecycle.disposition == "prevented_before_issue":
            stage = "interrupted_before_issue"
        else:
            raise StorageError("a not_committed effect has no denial or lifecycle")
    elif review == "awaiting_review":
        stage, outcome = "awaiting_review", "none"
    elif review == "approved":
        stage, outcome = "approved_not_issued", "none"
    else:
        raise StorageError("a denied action has no settlement")
    return ActionProjection(
        workspace_id=workspace_id,
        run_id=approval.run_id,
        approval_id=approval_id,
        effect_intent_id=intent_id,
        request_digest=approval.request_digest,
        target_key=approval.target_key,
        review_state=review,
        lifecycle=stage,
        outcome=outcome,
        lifecycle_kind=None if lifecycle is None else lifecycle.lifecycle_kind,
        lifecycle_disposition=None if lifecycle is None else lifecycle.disposition,
        effect_receipt_id=receipt_id,
    )


__all__ = [
    "PROJECTION_FIELDS",
    "PROJECTION_LIFECYCLES",
    "PROJECTION_OPTIONAL_FIELDS",
    "PROJECTION_OUTCOMES",
    "PROJECTION_REVIEW_STATES",
    "PROJECTION_SCHEMA_VERSION",
    "REPORT_NOT_DISPATCHED",
    "REPORT_NO_RECEIPT",
    "REPORT_RECEIPT",
    "REPORT_REFUSED",
    "ActionIdentity",
    "ActionProjection",
    "DispatchReport",
    "DispatchReportRefused",
    "DispatchSettlement",
    "admit_dispatch_report",
    "decode_dispatch_report",
    "project_governed_action",
]
