"""D6: requester provenance, revocation as its own fact, and outcome independent of it.

Three properties, and they are separate on purpose.

* **Requester.** The party that asked is recorded and published, and an old row keeps its
  actor id with `unrecorded` provenance rather than being backfilled from whoever is looking.
* **Revocation.** A denial refuses a pending request; a revocation withdraws an approval that
  was already given. It is a second append-only fact, never a rewrite of the decision, and
  the dispatch boundary re-evaluates it in the transaction that would authorise the effect.
* **Uncertain outcome.** Permission and execution result are independent: a call whose effect
  was never confirmed keeps both its recorded approval and its uncertainty, and neither
  erases the other.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.service import chat_snapshot
from omnivia_core_runtime.service.chat_interactions import read_chat_wait
from omnivia_core_runtime.service.chat_tool_lifecycle import (
    GovernedTool,
    ToolActionSummary,
    open_chat_turn,
    record_tool_proposal,
)
from omnivia_core_runtime.service.chat_tool_review import (
    ChatToolReviewRevoked,
    ChatToolReviewStale,
    ChatWaitConflict,
    ChatWaitUnauthorized,
    begin_policy_check,
    decide_tool_review,
    read_tool_review_revocation,
    replay_tool_call,
    request_tool_review,
    revoke_tool_review,
    settle_running_tool_call,
    start_tool_run,
)
from omnivia_core_runtime.storage.chat import (
    read_chat_wait_decision_by_wait,
    read_conversation_snapshot_inputs,
)
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WS = manifest.WORKSPACE_ID
T = manifest.BASE_US
CALL_ID = "toolcall-d6-revoke"
TURN_ID = "turn-d6-revoke"
WAIT_ID = "wait-d6-revoke"
REVIEWER = "actor-reviewer-d6"
BYSTANDER = "actor-bystander-d6"
RESOURCE = "resource:notes.md"
ARGS = {"resource": "notes.md", "path": "notes.md", "text": "body"}
TOOL = GovernedTool(
    "notes.append",
    "1",
    "registry-d6-v1",
    lambda _arguments: {},
    ToolActionSummary("Append", "resource"),
)


@pytest.fixture
def owned(tmp_path: Path) -> Any:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = manifest.m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    yield holder
    holder.connection.close()


def _kw(holder: Any) -> dict[str, Any]:
    return {"workspace_id": WS, "fencing_generation": holder.generation}


def _awaiting_review(holder: Any, *, policy: dict[str, Any] | None = None,
                     requester_kind: str = "agent") -> None:
    open_chat_turn(
        holder.connection, holder.identity,
        generation_job_id=manifest.JOB_ID,
        generation_attempt_id=manifest.ATTEMPT_ID,
        turn_id=TURN_ID, now_us=T + 40, **_kw(holder),
    )
    record_tool_proposal(
        holder.connection, holder.identity,
        turn_id=TURN_ID, step_id="step-d6", step_ordinal=0, tool_call_id=CALL_ID,
        tool_name="notes.append", tool_version="1", registry_ref="registry-d6-v1",
        proposed_arguments=ARGS, now_us=T + 41, **_kw(holder),
    )
    begin_policy_check(
        holder.connection, holder.identity, tool_call_id=CALL_ID, now_us=T + 50,
        **_kw(holder),
    )
    request_tool_review(
        holder.connection, holder.identity,
        tool_call_id=CALL_ID, post_policy_arguments=ARGS, tool=TOOL, wait_id=WAIT_ID,
        requester_actor_id="actor-core-chat", requester_kind=requester_kind,
        authorised_responder_policy=policy or {"actorId": REVIEWER},
        resume_token=f"resume-{WAIT_ID}", target_resource_ref=RESOURCE,
        target_resource_revision=7, expires_at_us=T + 600_000_000, now_us=T + 60,
        **_kw(holder),
    )


def _wait(holder: Any) -> Any:
    wait = read_chat_wait(holder.connection, workspace_id=WS, wait_id=WAIT_ID)
    assert wait is not None
    return wait


def _approve(holder: Any, actor: str = REVIEWER) -> Any:
    wait = _wait(holder)
    return decide_tool_review(
        holder.connection, holder.identity,
        command_id=f"decide-{WAIT_ID}", wait_id=WAIT_ID, actor_id=actor,
        decision="approved", expected_request_version=wait.version,
        target_action_digest=wait.target_action_digest,
        target_resource_revision=wait.target_resource_revision,
        now_us=T + 100, **_kw(holder),
    )


def _approved(holder: Any) -> Any:
    """The case every revocation test starts from: a real wait, really approved."""
    _awaiting_review(holder)
    return _approve(holder)


def _authorised_version(holder: Any) -> int:
    """The request version the recorded approval was made against."""
    decision = read_chat_wait_decision_by_wait(
        holder.connection, workspace_id=WS, wait_id=WAIT_ID
    )
    assert decision is not None
    return decision.request_version


def _revoke(holder: Any, *, command_id: str = "revoke-1", actor: str = REVIEWER,
            version: int | None = None,
            reason: str | None = "context_changed") -> Any:
    return revoke_tool_review(
        holder.connection, holder.identity,
        command_id=command_id, wait_id=WAIT_ID, actor_id=actor,
        expected_authorised_version=(
            _authorised_version(holder) if version is None else version
        ),
        reason_code=reason, now_us=T + 200, **_kw(holder),
    )


def _project(holder: Any, actor: str = REVIEWER) -> dict[str, Any]:
    inputs = read_conversation_snapshot_inputs(
        holder.connection, workspace_id=WS,
        conversation_id=manifest.CONVERSATION_ID, actor_id=actor,
    )
    assert inputs is not None
    [call] = [call for call in inputs.tool_calls if call.tool_call_id == CALL_ID]
    replay = replay_tool_call(holder.connection, workspace_id=WS, tool_call_id=CALL_ID)
    return dict(
        chat_snapshot._tool_call(
            call, replay.wait, actor, replay.events, connection=holder.connection
        )
    )


# --- 0087: the schema the fact lives in ------------------------------------------------


def test_0087_widens_the_wait_by_one_guarded_column(owned: Any) -> None:
    columns = {
        row[1] for row in owned.connection.execute(
            "PRAGMA table_info(omnivia_chat_wait_interactions)"
        )
    }
    assert "requester_kind" in columns
    # NULL is allowed (a row from before provenance), and a kind outside the closed
    # vocabulary is not.
    _awaiting_review(owned)
    assert owned.connection.execute(
        "SELECT requester_kind FROM omnivia_chat_wait_interactions WHERE wait_id = ?",
        (WAIT_ID,),
    ).fetchone() == ("agent",)
    # Inside a fenced transaction the refusal is the TABLE's own guard, not the mutation
    # guard in front of it -- the same distinction 0085's assertions make.
    from omnivia_core_runtime.ownership.fencing import fenced_transaction

    with pytest.raises(Exception, match="immutable"), fenced_transaction(
        owned.connection, owned.identity, workspace_id=WS,
        fencing_generation=owned.generation,
    ):
        owned.connection.execute(
            "UPDATE omnivia_chat_wait_interactions SET requester_kind = NULL "
            "WHERE workspace_id = ? AND wait_id = ?",
            (WS, WAIT_ID),
        )


def test_the_revocation_table_is_append_only_and_guarded(owned: Any) -> None:
    from omnivia_core_runtime.ownership.fencing import fenced_transaction

    _approved(owned)
    _revoke(owned)
    for statement in (
        "UPDATE omnivia_chat_tool_review_revocations SET reason_code = 'other'",
        "DELETE FROM omnivia_chat_tool_review_revocations",
    ):
        with pytest.raises(Exception, match="append-only"), fenced_transaction(
            owned.connection, owned.identity, workspace_id=WS,
            fencing_generation=owned.generation,
        ):
            owned.connection.execute(statement)


# --- requester -------------------------------------------------------------------------


def test_the_requester_is_published_with_its_provenance(owned: Any) -> None:
    _awaiting_review(owned)
    review = _project(owned)["review"]
    assert review["requester"] == {"kind": "agent", "actorId": "actor-core-chat"}


def test_a_row_without_provenance_says_unrecorded_and_is_not_backfilled(owned: Any) -> None:
    """A pre-0087 wait keeps its actor id and gains no kind -- and is never rewritten."""
    from omnivia_core_runtime.ownership.fencing import fenced_transaction

    _awaiting_review(owned)
    # The shape a pre-0087 row has: the actor id and no kind. Written directly because the
    # producer no longer writes one, which is exactly what makes it historical. It cannot be
    # made by UPDATE -- 0087's guard refuses that, which the test above proves.
    with fenced_transaction(
        owned.connection, owned.identity, workspace_id=WS,
        fencing_generation=owned.generation,
    ):
        owned.connection.execute(
            "INSERT INTO omnivia_chat_wait_interactions "
            "(workspace_id, conversation_id, wait_id, kind, state, requester_actor_id, "
            "authorised_responder_policy_json, prompt_json, resume_token_digest, "
            "version, schema_version, created_at_us, updated_at_us, expires_at_us, "
            "target_action_digest, target_resource_ref, target_resource_revision) "
            "VALUES (?, ?, 'wait-d6-historic', 'approval', 'asked', 'actor-core-chat', "
            "?, '{}', ?, 1, 1, ?, ?, ?, NULL, NULL, NULL)",
            (
                WS, manifest.CONVERSATION_ID, '{"actorId": "actor-reviewer-d6"}',
                "sha256:" + "a" * 64, T + 60, T + 60, T + 600_000_000,
            ),
        )
    historic = read_chat_wait(
        owned.connection, workspace_id=WS, wait_id="wait-d6-historic"
    )
    assert historic is not None and historic.requester_kind is None
    inputs = read_conversation_snapshot_inputs(
        owned.connection, workspace_id=WS,
        conversation_id=manifest.CONVERSATION_ID, actor_id=REVIEWER,
    )
    assert inputs is not None
    [call] = [call for call in inputs.tool_calls if call.tool_call_id == CALL_ID]
    projected = chat_snapshot._tool_call(
        call, historic, REVIEWER, (), connection=owned.connection
    )
    assert projected["review"]["requester"] == {
        "kind": "unrecorded",
        "actorId": "actor-core-chat",
    }


def test_the_viewer_is_never_substituted_for_the_requester(owned: Any) -> None:
    _awaiting_review(owned, policy={"anyActor": True})
    # The requester reading its own wait still sees the RECORDED requester, with the kind
    # that was stored -- not itself, and not "whoever asked" inferred from who is looking.
    assert _project(owned, actor="actor-core-chat")["review"]["requester"] == {
        "kind": "agent",
        "actorId": "actor-core-chat",
    }


def test_a_reader_the_policy_does_not_admit_learns_nothing_about_the_wait(owned: Any) -> None:
    _awaiting_review(owned, policy={"actorId": REVIEWER})
    assert "review" not in _project(owned, actor=BYSTANDER)


# --- revocation ------------------------------------------------------------------------


def test_revocation_is_its_own_fact_beside_an_unchanged_approval(owned: Any) -> None:
    _approved(owned)
    revocation = _revoke(owned)
    # The approval is untouched: same decision, same actor, same time.
    wait = _wait(owned)
    assert wait.state == "decided" and wait.decision == "approved"
    assert revocation.revocation_scope == "call"
    assert revocation.authorised_actor_id == REVIEWER
    assert revocation.revoked_by_actor_id == REVIEWER
    review = _project(owned)["review"]
    assert review["decision"]["outcome"] == "approved"
    assert review["validity"] == "revoked"
    assert review["revocation"]["revocationId"] == revocation.revocation_id
    assert review["revocation"]["scope"] == "call"
    assert review["revocation"]["reasonCode"] == "context_changed"


def test_a_revoked_authorisation_is_not_presented_as_current_or_stale(owned: Any) -> None:
    """The three words mean three different things and are never interchangeable."""
    _approved(owned)
    _revoke(owned)
    assert _project(owned)["review"]["validity"] == "revoked"


def test_a_replayed_revocation_returns_the_recorded_fact(owned: Any) -> None:
    _approved(owned)
    first = _revoke(owned)
    second = revoke_tool_review(
        owned.connection, owned.identity,
        command_id="revoke-1", wait_id=WAIT_ID, actor_id=REVIEWER,
        expected_authorised_version=first.authorised_version,
        reason_code="context_changed", now_us=T + 300, **_kw(owned),
    )
    assert second == first
    assert owned.connection.execute(
        "SELECT COUNT(*) FROM omnivia_chat_tool_review_revocations"
    ).fetchone() == (1,)


def test_a_second_revocation_of_one_authorisation_is_refused(owned: Any) -> None:
    _approved(owned)
    _revoke(owned)
    with pytest.raises(ChatWaitConflict, match="already been revoked"):
        revoke_tool_review(
            owned.connection, owned.identity,
            command_id="revoke-2", wait_id=WAIT_ID, actor_id=REVIEWER,
            expected_authorised_version=1, reason_code=None, now_us=T + 300,
            **_kw(owned),
        )


def test_a_pending_request_is_denied_not_revoked(owned: Any) -> None:
    """Nothing was approved, so there is no authorisation to withdraw."""
    _awaiting_review(owned)
    with pytest.raises(ChatWaitConflict, match="denial refuses a pending request"):
        revoke_tool_review(
            owned.connection, owned.identity,
            command_id="revoke-1", wait_id=WAIT_ID, actor_id=REVIEWER,
            expected_authorised_version=1, now_us=T + 200, **_kw(owned),
        )


def test_only_an_actor_the_responder_policy_admits_may_revoke(owned: Any) -> None:
    _awaiting_review(owned)
    _approve(owned)
    with pytest.raises(ChatWaitUnauthorized):
        revoke_tool_review(
            owned.connection, owned.identity,
            command_id="revoke-1", wait_id=WAIT_ID, actor_id=BYSTANDER,
            expected_authorised_version=1, now_us=T + 200, **_kw(owned),
        )


def test_a_withdrawal_aimed_at_another_revision_is_stale(owned: Any) -> None:
    _awaiting_review(owned)
    decision = _approve(owned)
    with pytest.raises(ChatToolReviewStale):
        revoke_tool_review(
            owned.connection, owned.identity,
            command_id="revoke-1", wait_id=WAIT_ID, actor_id=REVIEWER,
            expected_authorised_version=decision.request_version + 1,
            now_us=T + 200, **_kw(owned),
        )


def test_a_reason_that_is_prose_is_refused(owned: Any) -> None:
    _awaiting_review(owned)
    _approve(owned)
    with pytest.raises(ChatWaitConflict, match="lower-case code"):
        revoke_tool_review(
            owned.connection, owned.identity,
            command_id="revoke-1", wait_id=WAIT_ID, actor_id=REVIEWER,
            expected_authorised_version=1, reason_code="I changed my mind",
            now_us=T + 200, **_kw(owned),
        )


# --- the dispatch race -----------------------------------------------------------------


def test_a_revocation_that_wins_the_race_refuses_the_effect(owned: Any) -> None:
    _approved(owned)
    _revoke(owned)
    with pytest.raises(ChatToolReviewRevoked):
        start_tool_run(
            owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 300,
            current_resource_revision=7, **_kw(owned),
        )
    # The call was cancelled by its own reason -- a revocation is not a denial.
    replay = replay_tool_call(owned.connection, workspace_id=WS, tool_call_id=CALL_ID)
    assert replay.state == "cancelled"
    assert replay.events[-1].reason_code == "authorisation_revoked"


def test_a_dispatch_that_wins_the_race_keeps_its_outcome(owned: Any) -> None:
    """Revocation after consumption cannot claim the operation was prevented."""
    _approved(owned)
    started = start_tool_run(
        owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 150,
        current_resource_revision=7, **_kw(owned),
    )
    assert started.state in {"approved", "executing", "running"}
    revocation = _revoke(owned, command_id="revoke-late")
    assert read_tool_review_revocation(
        owned.connection, workspace_id=WS, wait_id=WAIT_ID
    ) == revocation
    # The call's own recorded state is untouched by the withdrawal.
    assert replay_tool_call(
        owned.connection, workspace_id=WS, tool_call_id=CALL_ID
    ).state == "running"


# --- uncertain outcome is independent of permission ------------------------------------


def test_an_unconfirmed_outcome_keeps_its_permission_and_its_uncertainty(owned: Any) -> None:
    """D6: the two are separate facts, and neither is allowed to erase the other."""
    _approved(owned)
    start_tool_run(
        owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 150,
        current_resource_revision=7, **_kw(owned),
    )
    settle_running_tool_call(
        owned.connection, owned.identity, tool_call_id=CALL_ID,
        state="outcome_unknown", reason_code="effect_unconfirmed", now_us=T + 250,
        **_kw(owned),
    )
    projected = _project(owned)
    # The execution result is unconfirmed and stays that way...
    assert projected["state"] == "outcome_unknown"
    # ... the permission that authorised it is still recorded, exactly as approved ...
    assert projected["review"]["decision"]["outcome"] == "approved"
    assert projected["review"]["validity"] == "current"
    # ... and nothing turned the uncertainty into a denial or a fresh authorisation.
    assert "revocation" not in projected["review"]


def test_an_unconfirmed_outcome_is_not_silently_retryable(owned: Any) -> None:
    """A possibly effective action is never re-driven by a new approval."""
    _awaiting_review(owned)
    _approve(owned)
    start_tool_run(
        owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 150,
        current_resource_revision=7, **_kw(owned),
    )
    settle_running_tool_call(
        owned.connection, owned.identity, tool_call_id=CALL_ID,
        state="outcome_unknown", reason_code="effect_unconfirmed", now_us=T + 250,
        **_kw(owned),
    )
    from omnivia_core_runtime.service.chat_tool_lifecycle import (
        ChatToolLifecycleConflict,
    )

    with pytest.raises(ChatToolLifecycleConflict):
        start_tool_run(
            owned.connection, owned.identity, tool_call_id=CALL_ID, now_us=T + 300,
            current_resource_revision=7, **_kw(owned),
        )
