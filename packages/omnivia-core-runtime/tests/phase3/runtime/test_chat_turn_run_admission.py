"""D2: one chat turn admits one canonical Run, and a replay returns it.

Every test drives `admit_chat_generation`, the function the send commands call, inside a
fenced transaction the way the command's callback holds one.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.service.chat_turn_admission import admission_identity
from omnivia_core_runtime.service.chat_turn_run_admission import (
    ChatTurnUnadmitted,
    admit_chat_generation,
    link_attempt_to_run,
    links_for_run,
)
from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_plan
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

WS = manifest.WORKSPACE_ID
CONV = manifest.CONVERSATION_ID
MSG = manifest.TRIGGER_MESSAGE_ID


@pytest.fixture
def sealed(tmp_path: Path) -> Iterator[manifest.m1.Owned]:
    path = tmp_path / "ws.sqlite"
    materialise_phase0_baseline(path)
    manifest.m1.bootstrap_and_migrate(path, workspace_id=WS)
    holder = manifest.m1.take_ownership(path)
    # A real attempt to link: the link's foreign key is the attempt row itself. The
    # submission is deliberately NOT admitted here -- this suite is what tests admission.
    manifest.seed_running_attempt(holder, admit=False)
    yield holder
    holder.connection.close()


def admit(holder, *, job_id="job-run-1", key="run-1"):
    """Admit `job_id` under the command claim `key` names, writing that claim once."""
    claim_id, audit_ref = f"claim-{key}", f"audit-{key}"
    if holder.connection.execute(
        "SELECT 1 FROM omnivia_idempotency_claims WHERE claim_id = ?", (claim_id,)
    ).fetchone() is None:
        manifest.seed_command_claim(holder, key=key)
    with fenced_transaction(
        holder.connection, holder.identity, workspace_id=WS,
        fencing_generation=holder.generation,
    ):
        return admit_chat_generation(
            holder.connection, workspace_id=WS, claim_id=claim_id, audit_ref=audit_ref,
            generation_job_id=job_id, conversation_id=CONV, trigger_message_id=MSG,
            now_us=manifest.BASE_US + 15,
        )


def test_one_turn_admits_one_run_and_a_replay_returns_it(sealed) -> None:
    run_id = admit(sealed)
    assert run_id == admission_identity(
        workspace_id=WS, conversation_id=CONV, trigger_message_id=MSG,
        generation_job_id="job-run-1", plan_hash=chat_turn_plan().content_hash,
    )
    assert sealed.connection.execute(
        "SELECT run_id, definition_kind FROM omnivia_runtime_runs"
    ).fetchall() == [(run_id, "workflow")]
    assert sealed.connection.execute(
        "SELECT run_id FROM omnivia_workflow_runs"
    ).fetchall() == [(run_id,)]


def test_a_replay_returns_the_same_run_and_writes_nothing(sealed) -> None:
    first = admit(sealed)
    second = admit(sealed)
    assert second == first
    assert sealed.connection.execute(
        "SELECT COUNT(*) FROM omnivia_runtime_runs"
    ).fetchone() == (1,)
    assert sealed.connection.execute(
        "SELECT COUNT(*) FROM omnivia_workflow_runs"
    ).fetchone() == (1,)


def test_a_different_job_is_a_different_execution_and_keeps_its_own_run(sealed) -> None:
    """The job is the submission's identity, so another job is another Run.

    This used to refuse, and refused for the wrong reason: a regeneration is submitted
    against the same trigger message as the generation it replaces, so an identity built
    from the message alone made every regeneration a conflict with its own predecessor. The
    resolution's word is "under its actual generation-job identity", and this is it.
    """
    first = admit(sealed)
    second = admit(sealed, job_id="job-run-2", key="run-2")
    assert first != second
    assert sealed.connection.execute(
        "SELECT COUNT(DISTINCT run_id) FROM omnivia_runtime_runs"
    ).fetchone() == (2,)


def test_a_second_claim_under_one_identity_is_refused(sealed) -> None:
    """Same identity, different claim: a different submission wearing the first one's name."""
    admit(sealed)
    with pytest.raises(ChatTurnUnadmitted, match="refusing to re-admit"):
        admit(sealed, key="second-claim")
    assert sealed.connection.execute(
        "SELECT COUNT(*) FROM omnivia_runtime_runs"
    ).fetchone() == (1,)


def test_a_retry_shares_the_runs_identity_with_the_attempt_it_retried(sealed) -> None:
    """The invariant: every attempt of one admitted execution links to the SAME Run."""
    from omnivia_core_runtime.storage import chat as chat_storage

    run_id = admit(sealed)
    with chat_storage.chat_writer(
        sealed.connection, sealed.identity, workspace_id=WS,
        fencing_generation=sealed.generation,
    ) as writer:
        writer.append_generation_attempt(
            generation_attempt_id="attempt-retry-1",
            conversation_id=manifest.CONVERSATION_ID,
            generation_job_id=manifest.JOB_ID,
            attempt_number=2,
            state="running",
            schema_version=1,
            started_at_us=manifest.BASE_US + 50,
            retry_of_attempt_id=manifest.ATTEMPT_ID,
        )
        # A successor of the successor: the same shape a continuation stages, which is
        # why one Run must cover the whole chain and not merely one retry.
        writer.append_generation_attempt(
            generation_attempt_id="attempt-continue-1",
            conversation_id=manifest.CONVERSATION_ID,
            generation_job_id=manifest.JOB_ID,
            attempt_number=3,
            state="running",
            schema_version=1,
            started_at_us=manifest.BASE_US + 90,
            retry_of_attempt_id="attempt-retry-1",
        )
    for attempt_id in (manifest.ATTEMPT_ID, "attempt-retry-1", "attempt-continue-1"):
        with fenced_transaction(
            sealed.connection, sealed.identity, workspace_id=WS,
            fencing_generation=sealed.generation,
        ):
            link_attempt_to_run(
                sealed.connection, workspace_id=WS, run_id=run_id,
                generation_job_id=manifest.JOB_ID, generation_attempt_id=attempt_id,
                turn_id=None, linked_at_us=manifest.BASE_US,
            )
    assert sealed.connection.execute(
        "SELECT COUNT(DISTINCT run_id), COUNT(*) FROM omnivia_chat_turn_run_links"
    ).fetchone() == (1, 3)
    # The read side returns the same membership, in link order.
    assert set(links_for_run(sealed.connection, workspace_id=WS, run_id=run_id)) == {
        (manifest.ATTEMPT_ID, None),
        ("attempt-retry-1", None),
        ("attempt-continue-1", None),
    }


def test_an_attempt_links_to_its_run_once_and_cannot_be_relinked(sealed) -> None:
    run_id = admit(sealed)
    with fenced_transaction(
        sealed.connection, sealed.identity, workspace_id=WS,
        fencing_generation=sealed.generation,
    ):
        link_attempt_to_run(
            sealed.connection, workspace_id=WS, run_id=run_id,
            generation_job_id=manifest.JOB_ID,
            generation_attempt_id=manifest.ATTEMPT_ID,
            turn_id=None, linked_at_us=manifest.BASE_US,
        )
    assert sealed.connection.execute(
        "SELECT run_id, turn_id FROM omnivia_chat_turn_run_links"
    ).fetchall() == [(run_id, None)]
    # One row per attempt: a second link is a conflict, not a reassignment.
    import sqlite3 as _sqlite3

    with pytest.raises(_sqlite3.IntegrityError), fenced_transaction(
        sealed.connection, sealed.identity, workspace_id=WS,
        fencing_generation=sealed.generation,
    ):
        link_attempt_to_run(
            sealed.connection, workspace_id=WS, run_id=run_id,
            generation_job_id=manifest.JOB_ID,
            generation_attempt_id=manifest.ATTEMPT_ID,
            turn_id=None, linked_at_us=manifest.BASE_US + 1,
        )
