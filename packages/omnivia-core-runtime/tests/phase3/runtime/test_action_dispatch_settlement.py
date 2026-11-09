"""Admit Platform's dispatch report, settle from an exact receipt, project from Core rows.

What is proved: an exact observed receipt is retained and linked `committed` in one fenced
transaction (also after the Attempt closed), and the projection then carries its id; any
other report leaves the issued action `unknown`, writes nothing and is never resent; a
replay converges and a conflicting receipt, a substituted identity or a malformed report
fails closed with no state change; the projection is rebuilt from durable rows only and is
identical after a restart.
"""

from __future__ import annotations

import json
from collections import UserDict
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import test_action_dispatch_authority as d
import test_application_audit_idempotency_migration as m1
import test_governed_action_approval as a
import test_governed_action_lifecycle as lc
import test_rt203_approval_capability_grant_repository as r203
from omnivia_core_runtime.service import action_dispatch_settlement as settlement_module
from omnivia_core_runtime.service.action_dispatch_settlement import (
    PROJECTION_FIELDS,
    PROJECTION_LIFECYCLES,
    PROJECTION_OPTIONAL_FIELDS,
    PROJECTION_OUTCOMES,
    PROJECTION_REVIEW_STATES,
    PROJECTION_SCHEMA_VERSION,
    ActionIdentity,
    DispatchReportRefused,
    admit_dispatch_report,
    decode_dispatch_report,
    project_governed_action,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.runtime_effect_head import EFFECT_HEAD_BRANCHED

ACTION = ActionIdentity(
    workspace_id=a.WORKSPACE_ID,
    approval_id="apr-0001",
    effect_intent_id=a.iid(1),
    request_digest=a.DIGEST,
    target_key=a.TARGET,
    broker_decision_id="broker-0001",
    run_id=a.RUN_ID,
)
LEDGER = (
    "omnivia_runtime_effect_settlements",
    "omnivia_runtime_effect_receipts",
    "omnivia_runtime_effect_reconciliations",
    "omnivia_runtime_action_dispatch_audit",
    "omnivia_runtime_action_lifecycle",
)
OTHER_DIGEST = "sha256:" + "e" * 64


def new_holder(path: Path) -> m1.Owned:
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    a.l2a.seed(holder)
    a.declare(holder, 1)
    a.ask(holder)
    return holder


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    holder = new_holder(tmp_path / "workspace.sqlite")
    yield holder
    holder.connection.close()


def issue(holder: m1.Owned) -> None:
    """Approve, then let the existing dispatch authority commit the `unknown` issue."""
    d.approve(holder)
    d.dispatch(holder)


def wire(**overrides: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "workspace_id": a.WORKSPACE_ID,
        "effect_receipt_id": "effect-receipt-0001",
        "run_id": a.RUN_ID,
        "effect_intent_id": a.iid(1),
        "observed_at": r203.at(20),
        "response_digest": a.DIGEST,
    }
    receipt.update(overrides)
    return {"status": "receipt", "receipt": receipt}


def admit(holder: m1.Owned, report: object, action: ActionIdentity = ACTION) -> Any:
    return admit_dispatch_report(
        holder.connection,
        holder.identity,
        fencing_generation=holder.generation,
        action=action,
        report=report,
        core_now_us=a.BASE_US + 30_000,
        audit_ref=d.AUDIT_REF,
    )


def snapshot(holder: m1.Owned) -> dict[str, list[tuple[Any, ...]]]:
    return {
        table: holder.connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
        for table in LEDGER
    }


def projection(holder: m1.Owned) -> dict[str, Any]:
    found = project_governed_action(
        holder.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-0001"
    )
    assert found is not None
    return found.to_wire()


def refused_unchanged(holder: m1.Owned, report: object) -> None:
    before = snapshot(holder)
    with pytest.raises(StorageError):
        admit(holder, report)
    assert snapshot(holder) == before


# --- exact receipt ------------------------------------------------------------------


def test_exact_receipt_is_retained_and_committed_and_projected(owned: m1.Owned) -> None:
    issue(owned)
    assert projection(owned)["lifecycle"] == "issued"
    assert "effect_receipt_id" not in projection(owned)
    result = admit(owned, wire())
    assert (result.outcome, result.effect_receipt_id, result.replayed) == (
        "committed",
        "effect-receipt-0001",
        False,
    )
    settled = projection(owned)
    assert (settled["lifecycle"], settled["outcome"], settled["effect_receipt_id"]) == (
        "receipt_observed",
        "committed",
        "effect-receipt-0001",
    )


def test_a_different_response_digest_is_observed_not_judged(owned: m1.Owned) -> None:
    issue(owned)
    admit(owned, wire(response_digest=OTHER_DIGEST))
    settled = projection(owned)
    # The receipt contract carries no provider outcome, so none is inferred from the digest.
    assert (settled["lifecycle"], settled["outcome"]) == ("receipt_observed", "committed")
    assert owned.connection.execute(
        "SELECT response_digest FROM omnivia_runtime_effect_receipts"
    ).fetchone() == (OTHER_DIGEST,)
    assert OTHER_DIGEST not in json.dumps(settled)  # the response digest is never projected


def test_late_receipt_settles_after_the_attempt_closed(owned: m1.Owned) -> None:
    issue(owned)
    a.l2a.close_attempt(owned)
    assert admit(owned, wire()).outcome == "committed"
    assert projection(owned)["lifecycle"] == "receipt_observed"


# --- everything else stays unknown --------------------------------------------------


@pytest.mark.parametrize(
    "report",
    [
        {"status": "no_receipt", "reason": "dispatched_without_receipt"},
        {"status": "not_dispatched", "reason": "effect_not_sent"},
        *(
            {"status": "refused", "reason": reason}
            for reason in (
                "malformed_permit",
                "permit_not_current",
                "intent_already_issued",
                "decision_already_used",
                "no_route",
            )
        ),
    ],
    ids=lambda report: f"{report['status']}-{report['reason']}",
)
def test_no_receipt_report_leaves_the_action_unknown_and_writes_nothing(
    owned: m1.Owned, report: dict[str, str]
) -> None:
    issue(owned)
    before = snapshot(owned)
    result = admit(owned, report)
    assert (result.outcome, result.effect_receipt_id) == ("unknown", None)
    assert snapshot(owned) == before
    assert (projection(owned)["lifecycle"], projection(owned)["outcome"]) == (
        "issued",
        "outcome_unknown",
    )
    assert d.allowed_count(owned) == 1  # nothing was resent


def test_a_report_for_an_action_that_was_never_issued_is_refused(owned: m1.Owned) -> None:
    d.approve(owned)  # approved and review-consumed, but no dispatch authority ran
    refused_unchanged(owned, wire())
    refused_unchanged(owned, {"status": "no_receipt", "reason": "dispatched_without_receipt"})
    assert projection(owned)["lifecycle"] == "approved_not_issued"


# --- lifecycle ----------------------------------------------------------------------


def test_cancellation_before_issue_is_not_committed(owned: m1.Owned) -> None:
    d.approve(owned)
    lc.service(owned).record(lc.command("cancelled"), core_now_us=a.BASE_US + 3_000)
    cancelled = projection(owned)
    assert (cancelled["lifecycle"], cancelled["outcome"]) == (
        "interrupted_before_issue",
        "not_committed",
    )
    assert (cancelled["lifecycle_kind"], cancelled["lifecycle_disposition"]) == (
        "cancelled",
        "prevented_before_issue",
    )
    refused_unchanged(owned, wire())


def test_cancellation_after_issue_stays_unknown_until_a_late_receipt_settles(
    owned: m1.Owned,
) -> None:
    issue(owned)
    lc.service(owned).record(
        lc.command("cancelled", recorded_at_us=a.BASE_US + 12_000),
        core_now_us=a.BASE_US + 12_000,
    )
    requested = projection(owned)
    assert (requested["lifecycle"], requested["outcome"]) == ("issued", "outcome_unknown")
    assert requested["lifecycle_disposition"] == "requested_after_issue"
    admit(owned, wire())
    settled = projection(owned)
    assert (settled["lifecycle"], settled["effect_receipt_id"]) == (
        "receipt_observed",
        "effect-receipt-0001",
    )
    assert settled["lifecycle_kind"] == "cancelled"


# --- replay, conflict, restart ------------------------------------------------------


def test_exact_duplicate_report_converges_without_writing(owned: m1.Owned) -> None:
    issue(owned)
    first = admit(owned, wire())
    before = snapshot(owned)
    again = admit(owned, wire())
    assert (again.outcome, again.effect_receipt_id, again.replayed) == (
        first.outcome,
        first.effect_receipt_id,
        True,
    )
    assert snapshot(owned) == before


@pytest.mark.parametrize(
    "overrides",
    [
        {"effect_receipt_id": "effect-receipt-0002"},
        {"response_digest": OTHER_DIGEST},
        {"observed_at": r203.at(21)},
    ],
)
def test_conflicting_receipt_replacement_refuses_and_changes_nothing(
    owned: m1.Owned, overrides: dict[str, str]
) -> None:
    issue(owned)
    admit(owned, wire())
    refused_unchanged(owned, wire(**overrides))
    assert projection(owned)["effect_receipt_id"] == "effect-receipt-0001"


def test_restart_reconstructs_an_identical_projection(tmp_path: Path) -> None:
    path = tmp_path / "workspace.sqlite"
    holder = new_holder(path)
    issue(holder)
    admit(holder, wire())
    before = project_governed_action(
        holder.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-0001"
    )
    holder.connection.close()
    reopened = m1.take_ownership(path)
    try:
        after = project_governed_action(
            reopened.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-0001"
        )
    finally:
        reopened.connection.close()
    assert before is not None and after == before
    assert after.to_wire() == before.to_wire()


# --- hostile reports ----------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"workspace_id": "workspace-other"},
        {"run_id": "run-other"},
        {"effect_intent_id": a.iid(2)},
        {"effect_receipt_id": "bad id"},
        {"response_digest": "sha256:short"},
        {"observed_at": "2026-02-30T00:00:00Z"},
        {"observed_at": "2026-01-01T00:00:00+11:00"},
    ],
)
def test_substituted_or_malformed_receipt_refuses_with_no_state_change(
    owned: m1.Owned, overrides: dict[str, str]
) -> None:
    issue(owned)
    refused_unchanged(owned, wire(**overrides))
    assert projection(owned)["lifecycle"] == "issued"


def hostile_reports() -> list[object]:
    good = wire()
    class Sub(dict):  # type: ignore[type-arg]
        pass

    return [
        Sub(good),
        UserDict(good),
        {"status": "receipt", "receipt": Sub(good["receipt"])},
        None,
        [],
        "receipt",
        {},
        {**good, "extra": 1},
        {"status": "receipt"},
        {"status": "receipt", "receipt": {**good["receipt"], "extra": "x"}},
        {"status": "receipt", "receipt": {k: v for k, v in good["receipt"].items() if k != "run_id"}},
        {"status": "receipt", "receipt": {**good["receipt"], "run_id": 7}},
        {"status": "receipt", "receipt": None},
        {"status": "receipt", "reason": "x", "receipt": good["receipt"]},
        {"status": "no_receipt"},
        {"status": "no_receipt", "reason": "effect_not_sent"},
        {"status": "no_receipt", "reason": "dispatched_without_receipt", "receipt": good["receipt"]},
        {"status": "not_dispatched", "reason": "dispatched_without_receipt"},
        {"status": "refused", "reason": "success"},
        {"status": "refused", "reason": ["no_route"]},
        {"status": "committed", "reason": "no_route"},
        {"status": "success", "receipt": good["receipt"]},
        {"status": ["receipt"], "receipt": good["receipt"]},
        {1: "x"},
    ]


@pytest.mark.parametrize("report", hostile_reports())
def test_hostile_report_shapes_are_refused_at_decode_and_admission(
    owned: m1.Owned, report: object
) -> None:
    with pytest.raises(DispatchReportRefused):
        decode_dispatch_report(report)
    issue(owned)
    refused_unchanged(owned, report)


@pytest.mark.parametrize(
    "overrides",
    [
        {"approval_id": "apr-0002"},
        {"effect_intent_id": a.iid(2)},
        {"request_digest": a.OTHER_DIGEST},
        {"target_key": a.OTHER_TARGET},
        {"broker_decision_id": "broker-9999"},
        {"run_id": "run-other"},
        {"workspace_id": "workspace-other"},
    ],
)
def test_a_substituted_action_identity_is_refused(
    owned: m1.Owned, overrides: dict[str, str]
) -> None:
    issue(owned)
    action = replace(ACTION, **overrides)
    before = snapshot(owned)
    with pytest.raises(StorageError):
        admit(owned, wire(), action)
    assert snapshot(owned) == before


# --- the projection derives from durable rows only ---------------------------------


def test_projection_never_derives_success_from_approval_or_prose(owned: m1.Owned) -> None:
    assert projection(owned)["lifecycle"] == "awaiting_review"
    assert projection(owned)["outcome"] == "none"
    d.approve(owned)
    approved = projection(owned)
    assert (approved["review_state"], approved["lifecycle"], approved["outcome"]) == (
        "approved",
        "approved_not_issued",
        "none",
    )
    d.dispatch(owned)
    issued = projection(owned)
    assert (issued["lifecycle"], issued["outcome"]) == ("issued", "outcome_unknown")
    # Nothing but the head can move it: not a report that was refused, not a retained
    # receipt that was never linked.
    admit(owned, {"status": "no_receipt", "reason": "dispatched_without_receipt"})
    assert projection(owned) == issued


def test_projection_wire_is_closed_and_secret_free(owned: m1.Owned) -> None:
    issue(owned)
    shown = projection(owned)
    assert tuple(shown) == PROJECTION_FIELDS
    assert shown["review_state"] in PROJECTION_REVIEW_STATES
    assert shown["lifecycle"] in PROJECTION_LIFECYCLES
    assert shown["outcome"] in PROJECTION_OUTCOMES
    assert set(PROJECTION_OPTIONAL_FIELDS).isdisjoint(shown)
    assert shown["schema_version"] == PROJECTION_SCHEMA_VERSION
    text = json.dumps(shown)
    for forbidden in (d.ORIGIN, d.SECRET, "destination-1", "binding-1", "nonce", "comment"):
        assert forbidden not in text


def test_denied_action_projects_not_committed(owned: m1.Owned) -> None:
    a.broker_decides(owned, a.broker_decision(decision="rejected"))
    denied = projection(owned)
    assert (denied["review_state"], denied["lifecycle"], denied["outcome"]) == (
        "denied",
        "denied",
        "not_committed",
    )


def test_an_unknown_approval_has_no_projection(owned: m1.Owned) -> None:
    assert (
        project_governed_action(
            owned.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-missing"
        )
        is None
    )


# --- review repairs -----------------------------------------------------------------


def test_a_receipt_observed_before_the_issue_is_refused_without_mutation(
    owned: m1.Owned,
) -> None:
    issue(owned)  # issued at at(10)
    before = snapshot(owned)
    with pytest.raises(DispatchReportRefused, match="before the effect was issued"):
        admit(owned, wire(observed_at=r203.at(5)))
    assert snapshot(owned) == before
    assert admit(owned, wire(observed_at=r203.at(10))).outcome == "committed"
    assert admit(owned, wire(observed_at=r203.at(10))).replayed is True  # replay still safe


@pytest.mark.parametrize("bad", [-1, True, 1.5, "7", None])
def test_core_now_us_must_be_a_non_negative_integer(owned: m1.Owned, bad: Any) -> None:
    issue(owned)
    before = snapshot(owned)
    with pytest.raises(DispatchReportRefused):
        admit_dispatch_report(
            owned.connection,
            owned.identity,
            fencing_generation=owned.generation,
            action=ACTION,
            report=wire(),
            core_now_us=bad,
            audit_ref=d.AUDIT_REF,
        )
    assert snapshot(owned) == before


def test_a_branched_effect_head_is_not_projected_as_unknown(
    owned: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    issue(owned)
    real = settlement_module.read_effect_head
    monkeypatch.setattr(
        settlement_module,
        "read_effect_head",
        lambda *args, **kwargs: replace(
            real(*args, **kwargs), resolution=EFFECT_HEAD_BRANCHED, effect_settlement_id=None,
            outcome=None,
        ),
    )
    with pytest.raises(StorageError, match="branched"):
        project_governed_action(
            owned.connection, workspace_id=a.WORKSPACE_ID, approval_id="apr-0001"
        )


# --- one read boundary -----------------------------------------------------------------


def _record_in_transaction(
    monkeypatch: pytest.MonkeyPatch, seen: list[bool], names: tuple[str, ...]
) -> None:
    for name in names:
        real = getattr(settlement_module, name)

        def spy(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
            seen.append(args[0].in_transaction)
            return _real(*args, **kwargs)

        monkeypatch.setattr(settlement_module, name, spy)


READS = ("read_approval", "read_action_lifecycle", "read_effect_head")


def test_projection_reads_share_one_transaction_it_opens_and_commits(
    owned: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    issue(owned)
    seen: list[bool] = []
    _record_in_transaction(monkeypatch, seen, READS)
    assert not owned.connection.in_transaction
    projection(owned)
    assert seen == [True, True, True]
    assert not owned.connection.in_transaction


def test_a_caller_owned_transaction_is_left_open(owned: m1.Owned) -> None:
    issue(owned)
    owned.connection.execute("BEGIN")
    assert projection(owned)["outcome"] == "outcome_unknown"
    assert owned.connection.in_transaction


def test_a_failure_rolls_back_only_a_transaction_the_projection_opened(
    owned: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    issue(owned)

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise KeyboardInterrupt

    monkeypatch.setattr(settlement_module, "read_effect_head", boom)
    with pytest.raises(KeyboardInterrupt):
        projection(owned)
    assert not owned.connection.in_transaction

    owned.connection.execute("BEGIN")
    with pytest.raises(KeyboardInterrupt):
        projection(owned)
    assert owned.connection.in_transaction
