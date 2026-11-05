"""B2 D2: the send commands admit their own Run, and dispatch refuses what nothing admitted.

The previous round proved the admission function; nothing called it. These tests are about
the CALLER, because that is what was missing and what the resolution's "execution without
valid admission must refuse" actually constrains:

* a `SubmitMessage` commits its Run in its own transaction, bound to that command's claim
  and audit event -- so the Run exists before anything can dispatch the job;
* two submissions in one workspace are two Runs, and two distinct bindings (a plan-derived
  binding id collided on the second one, which this pins);
* an execution whose job nothing admitted refuses before any provider call, and the refusal
  is durable: its one attempt ends as a non-retryable failure, so its queue moves on.

What is deliberately not here: the worker's own claim path, which the offline-queue and
worker suites exercise end to end, and the fork commands, which create their jobs and their
Runs in one transaction through the same function.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import test_chat_request_manifest as manifest
import test_chat_submit_message_resolver as harness
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.service.chat_generation_executor import (
    ChatGenerationExecutor,
    GenerationExecutorConfig,
)
from omnivia_core_runtime.service.chat_turn_admission import (
    chat_turn_policy_digest,
    chat_turn_profile,
)
from omnivia_core_runtime.service.chat_turn_run_admission import (
    ChatTurnUnadmitted,
    admit_chat_generation,
)
from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_plan
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WS = harness.WORKSPACE_ID
FIRST_SEND_JOB = f"{harness.FIRST_SEND_COMMAND_ID}.gen"


@pytest.fixture
def harness_owned(tmp_path: Path) -> Any:
    """The C10 resolver harness's workspace: migrated, owned, no conversation yet."""
    path = tmp_path / "ws.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path)
    holder = manifest.m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def seeded(tmp_path: Path) -> Any:
    """The chat manifest fixture's conversation, whose submission is admitted."""
    path = tmp_path / "ws.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=manifest.WORKSPACE_ID)
    holder = manifest.m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    yield holder
    holder.connection.close()


def _runs(holder: Any) -> list[tuple[Any, ...]]:
    return holder.connection.execute(
        "SELECT run_id, job_id, definition_kind, originating_operation "
        "FROM omnivia_runtime_runs ORDER BY job_id"
    ).fetchall()


def _binding_ids(holder: Any) -> list[str]:
    return [
        str(row[0])
        for row in holder.connection.execute(
            "SELECT binding_id FROM omnivia_workflow_runtime_bindings ORDER BY bound_at_us, binding_id"
        )
    ]


# --- the command admits ---------------------------------------------------------------


def test_a_first_send_admits_one_run_before_anything_can_dispatch_it(
    harness_owned: Any,
) -> None:
    harness._create_conversation(harness_owned)
    response = harness._dispatcher(harness_owned).dispatch(harness._first_send_request())
    assert response.__class__.__name__ == "SuccessResponseEnvelope", response

    runs = _runs(harness_owned)
    assert len(runs) == 1
    run_id, job_id, kind, operation = runs[0]
    assert (job_id, kind, operation) == (FIRST_SEND_JOB, "workflow", "chat.command")
    # ONE run, from one submission, and the workflow run is the same execution.
    assert harness_owned.connection.execute(
        "SELECT run_id FROM omnivia_workflow_runs"
    ).fetchall() == [(run_id,)]
    # 0018 requires the run to bind the application's own claim: the one this command wrote.
    claim = harness_owned.connection.execute(
        "SELECT claim_id, audit_ref FROM omnivia_idempotency_claims "
        "WHERE workspace_id = ? AND operation = 'chat.command' "
        "AND idempotency_key = 'idem-cold-first'",
        (WS,),
    ).fetchone()
    assert claim is not None
    assert harness_owned.connection.execute(
        "SELECT claim_id, audit_ref FROM omnivia_runtime_runs WHERE run_id = ?",
        (run_id,),
    ).fetchone() == claim
    # And the definition it dispatches under is sealed, against that same audit event.
    assert harness_owned.connection.execute(
        "SELECT audit_ref, plan_hash FROM omnivia_workflow_plans"
    ).fetchone() == (claim[1], chat_turn_plan().content_hash)
    # The run is admitted and has started nothing: the job is still `queued`.
    assert harness_owned.connection.execute(
        "SELECT state FROM omnivia_durable_jobs WHERE job_id = ?", (FIRST_SEND_JOB,)
    ).fetchone() == ("queued",)


def test_a_sent_turns_run_is_bound_to_the_observed_policy_not_the_b2_pilot(
    harness_owned: Any,
) -> None:
    """Resolution 4 Nov, sections 5 and 11: admission labels no chat Run an enforced pilot.

    a0fb439f bound every chat Run to `b2-pilot-v1` -- its policy, its profile and a resource
    snapshot of its bounds -- and recorded its attempt ceiling of 8, while nothing enforced
    any of the five ceilings.
    """
    harness._create_conversation(harness_owned)
    response = harness._dispatcher(harness_owned).dispatch(harness._first_send_request())
    assert response.__class__.__name__ == "SuccessResponseEnvelope", response

    (binding_json,) = harness_owned.connection.execute(
        "SELECT binding_json FROM omnivia_workflow_runtime_bindings"
    ).fetchone()
    binding = json.loads(binding_json)
    assert binding["effectivePolicyDigest"] == chat_turn_policy_digest()
    assert binding["executionProfileDigest"] == chat_turn_profile().content_hash
    assert binding["resourceBindingSnapshots"] == []
    assert "b2-pilot" not in binding_json
    assert harness_owned.connection.execute(
        "SELECT max_attempts FROM omnivia_job_application_metadata WHERE job_id = ?",
        (FIRST_SEND_JOB,),
    ).fetchone() == (1,)


def test_a_replayed_send_returns_the_same_run_and_admits_nothing_new(
    harness_owned: Any,
) -> None:
    harness._create_conversation(harness_owned)
    dispatcher = harness._dispatcher(harness_owned)
    first = dispatcher.dispatch(harness._first_send_request())
    assert first.__class__.__name__ == "SuccessResponseEnvelope", first
    before = _runs(harness_owned)
    replay = dispatcher.dispatch(harness._first_send_request())
    assert replay.__class__.__name__ == "SuccessResponseEnvelope", replay
    assert _runs(harness_owned) == before and len(before) == 1


def test_two_submissions_in_one_workspace_are_two_runs_with_two_bindings(
    seeded: Any,
) -> None:
    """A binding is ONE RUN's record, so its identity is the run's, not the plan's.

    The round-1 binding id was derived from (workflow, version), so the second chat turn
    admitted in a workspace collided on `omnivia_workflow_runtime_bindings`'
    (workspace_id, binding_id) uniqueness. A run-derived id cannot collide, and the second
    submission here is admitted through the same function the commands call.
    """
    manifest.seed_command_claim(seeded, key="key-two")
    with fenced_transaction(
        seeded.connection, seeded.identity, workspace_id=WS,
        fencing_generation=seeded.generation,
    ):
        second = admit_chat_generation(
            seeded.connection,
            workspace_id=WS,
            claim_id="claim-key-two",
            audit_ref="audit-key-two",
            generation_job_id="job-second-submission",
            conversation_id=manifest.CONVERSATION_ID,
            trigger_message_id=manifest.SIBLING_MESSAGE_ID,
            now_us=manifest.BASE_US + 20_000,
        )
    runs = _runs(seeded)
    assert len(runs) == 2
    assert {str(row[1]) for row in runs} == {manifest.JOB_ID, "job-second-submission"}
    assert second in {str(row[0]) for row in runs}
    assert len(set(_binding_ids(seeded))) == 2
    # Both bindings carry the same plan: they differ because they bind different runs.
    assert len(
        {
            row[1]
            for row in seeded.connection.execute(
                "SELECT run_id, plan_hash FROM omnivia_workflow_runs"
            )
        }
    ) == 1


def test_one_job_cannot_be_admitted_under_a_second_identity(seeded: Any) -> None:
    """One job, one execution: a second submission identity for the same job is refused."""
    with fenced_transaction(
        seeded.connection, seeded.identity, workspace_id=WS,
        fencing_generation=seeded.generation,
    ), pytest.raises(ChatTurnUnadmitted, match="one job admits one execution"):
        admit_chat_generation(
            seeded.connection,
            workspace_id=WS,
            claim_id="claim-key-two",
            audit_ref="audit-key-two",
            generation_job_id=manifest.JOB_ID,
            conversation_id=manifest.CONVERSATION_ID,
            trigger_message_id=manifest.SIBLING_MESSAGE_ID,
            now_us=manifest.BASE_US + 20_000,
        )


# --- dispatch refuses ----------------------------------------------------------------


def test_a_generation_nothing_admitted_is_refused_durably_before_any_provider_call(
    tmp_path: Path,
) -> None:
    """No admission, no provider call -- and the refusal ends the job instead of stalling it.

    It used to raise before the claim and write nothing, which left the queue row
    claimable for ever: every drain met it again and the queue behind it never moved.
    """
    path = tmp_path / "unadmitted.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = manifest.m1.take_ownership(path)
    try:
        # The queue row and the conversation, WITHOUT the command claim and Run, and a job
        # that exists and is queued -- the shape of a submission whose command never
        # admitted it (a migration, or a caller outside the application boundary).
        manifest.seed_conversation_and_queue(holder, admit=False)
        from omnivia_core_runtime.storage import chat as chat_storage

        with chat_storage.chat_writer(
            holder.connection, holder.identity, workspace_id=WS,
            fencing_generation=holder.generation,
        ) as writer:
            writer.append_generation_job(
                generation_job_id=manifest.JOB_ID,
                conversation_id=manifest.CONVERSATION_ID,
                branch_id=manifest.BRANCH_ID,
                trigger_message_id=manifest.TRIGGER_MESSAGE_ID,
                graph_revision_observed=1,
                idempotency_key=manifest.QUEUE_KEY,
                schema_version=1,
                created_at_us=manifest.BASE_US + 20,
                updated_at_us=manifest.BASE_US + 20,
            )
            writer.insert_generation_job_status_projection(
                generation_job_id=manifest.JOB_ID,
                conversation_id=manifest.CONVERSATION_ID,
                state="queued",
                updated_at_us=manifest.BASE_US + 20,
            )
        invoked: list[Any] = []

        def provider(request: Any) -> Any:
            invoked.append(request)
            raise AssertionError("an unadmitted generation must never reach the provider")

        executor = ChatGenerationExecutor(
            connection=holder.connection,
            identity=holder.identity,
            fencing_generation=holder.generation,
            workspace_id=WS,
            clock=manifest.FakeClock(wall=manifest.WALL),
            invoke=provider,
            config=GenerationExecutorConfig(
                connection_id="provider-connection-manifest-1",
                model_id="provider-model-manifest-1",
                policy_ref="policy-manifest-1",
                classification_ref="classification-manifest-1",
                residency_ref="residency-manifest-1",
                service_actor_id="actor-core-chat",
            ),
        )
        executor.execute_submission(
            queued_submission_id=manifest.QUEUE_ID,
            generation_job_id=manifest.JOB_ID,
            trigger_message_id=manifest.TRIGGER_MESSAGE_ID,
        )
        # Refused before any request existed: no provider call, no invocation, no Run.
        assert invoked == []
        assert holder.connection.execute(
            "SELECT COUNT(*) FROM omnivia_provider_invocations"
        ).fetchone() == (0,)
        assert _runs(holder) == []
        # ...and settled: one attempt, ended failed and not retryable, so nothing waits on it.
        assert holder.connection.execute(
            "SELECT state, ended_at_us IS NOT NULL FROM omnivia_chat_generation_attempts"
        ).fetchall() == [("failed", 1)]
        assert holder.connection.execute(
            "SELECT terminal_state, retryable, sanitized_error_code "
            "FROM omnivia_chat_generation_attempt_outcomes"
        ).fetchall() == [("failed", 0, "invalid-request")]
        assert holder.connection.execute(
            "SELECT state FROM omnivia_chat_generation_jobs WHERE generation_job_id = ?",
            (manifest.JOB_ID,),
        ).fetchone() == ("failed",)
        assert holder.connection.execute(
            "SELECT state FROM omnivia_chat_queued_submissions WHERE queued_submission_id = ?",
            (manifest.QUEUE_ID,),
        ).fetchone() == ("submitted",)
    finally:
        holder.connection.close()
