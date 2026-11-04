"""Admit a chat turn as one canonical Run (D2, final piece).

Uses the operation the catalogue already declares -- `chat.command` -- so no contract change
is involved, and admits the six rows 0027 requires in ONE fenced transaction. Every write
below has a producer in this repository; this module only sequences them.
"""

from __future__ import annotations

import sqlite3
from typing import Final

from omnivia_core.contracts.v1 import RunDefinitionRef
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1, PilotPolicy
from omnivia_core_runtime.service.chat_turn_admission import (
    admission_identity,
    chat_turn_binding,
)
from omnivia_core_runtime.service.chat_turn_workflow import chat_turn_plan
from omnivia_core_runtime.storage.agent_runtime import (
    RunAdmission,
    transaction_local_writer,
)
from omnivia_core_runtime.storage.workflow_runs import transaction_local_workflow_writer
from omnivia_core_runtime.storage.workflow_runtime_hardening import BoundRunAdmission

CHAT_TURN_JOB_TYPE: Final = "chat.generation"
#: The operation the catalogue already declares; it is the claim's operation, not a new one.
CHAT_TURN_ORIGINATING_OPERATION: Final = "chat.command"


def _whole_millisecond(microseconds: int) -> int:
    """The first whole millisecond at or after `microseconds`.

    A runtime binding's `boundAt` is a contract Timestamp in MILLISECONDS, so a
    microsecond-precision clock would round it down and the binding would predate the run it
    binds -- which 0035 refuses outright. Rounding UP keeps the run and its binding on one
    instant instead of inventing a later admission, and it is the same value 0027 compares.
    """
    return -(-microseconds // 1000) * 1000


def _timestamp(microseconds: int) -> str:
    """The jobs tables' TEXT timestamp, in the same rendering the jobs machinery uses."""
    from datetime import UTC, datetime

    moment = datetime.fromtimestamp(microseconds / 1_000_000, tz=UTC)
    return moment.isoformat(timespec="microseconds")


class ChatTurnUnadmitted(Exception):
    """A chat Generation Job reached execution with no admitted submission behind it.

    Raised at the claim boundary, inside the claim's own transaction, so the refusal writes
    nothing: the submission stays claimable and no attempt, turn or provider call exists.
    The cause is always one of two things, and both are refusals rather than bugs to route
    around -- no recorded `chat.command` claim names this job's idempotency key, or that key
    names more than one, which is a submission identity this workspace cannot resolve.
    """


def _admit_job_as_run(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    job_id: str,
    claim_id: str,
    audit_ref: str,
    now_us: int,
    plan,
    policy: PilotPolicy,
    job_state: str,
    fencing_generation: int | None = None,
    claimed_by_service_instance: str | None = None,
) -> None:
    """The four writes that make a claimed job a Run, in the caller's open transaction.

    Order matters twice. The durable job and its application metadata come first because
    0018 refuses a runtime run whose job has neither, and the workflow run comes last
    because 0027 refuses a run that does not bind an already-admitted workflow run.
    """
    moment = _timestamp(now_us)
    connection.execute(
        "INSERT INTO omnivia_durable_jobs "
        "(job_id, job_type, state, payload_json, created_at, updated_at, "
        "fencing_generation, claimed_by_service_instance) "
        "VALUES (?, ?, ?, '{}', ?, ?, ?, ?)",
        (
            job_id,
            CHAT_TURN_JOB_TYPE,
            job_state,
            moment,
            moment,
            fencing_generation,
            claimed_by_service_instance,
        ),
    )
    connection.execute(
        "INSERT INTO omnivia_job_application_metadata "
        "(workspace_id, job_id, job_kind, originating_operation, audit_ref, "
        "created_at_us, terminal_result_kind, supports_checkpoint_resume, max_attempts) "
        "VALUES (?, ?, ?, ?, ?, ?, 'chat.completion', 1, ?)",
        (
            workspace_id,
            job_id,
            CHAT_TURN_JOB_TYPE,
            CHAT_TURN_ORIGINATING_OPERATION,
            audit_ref,
            now_us,
            policy.generation_attempts,
        ),
    )
    transaction_local_writer(connection, workspace_id=workspace_id).admit_run(
        RunAdmission(
            run_id=run_id,
            job_id=job_id,
            claim_id=claim_id,
            definition=RunDefinitionRef(
                definition_kind="workflow",
                definition_id=plan.workflow_id,
                definition_version=plan.version,
            ),
            logical_key=_logical_key_for(connection, workspace_id=workspace_id, claim_id=claim_id),
            originating_operation=CHAT_TURN_ORIGINATING_OPERATION,
            audit_ref=audit_ref,
            admitted_at_us=now_us,
            # The run's event stream opens at sequence zero with this entry; its identity is
            # derived from the run so a replay cannot open a second one.
            runtime_event_id=f"runtime-event-{run_id}",
        )
    )
    # The runtime run keeps the caller's instant, so events recorded microseconds later
    # still follow it. The BINDING's `boundAt` is a contract Timestamp in milliseconds,
    # though, and it must not round down below the run it binds -- 0035 refuses exactly
    # that. One value on the millisecond grid, at or after the admission, satisfies both.
    bound_at_us = _whole_millisecond(now_us)
    transaction_local_workflow_writer(connection, workspace_id=workspace_id).admit_run(
        BoundRunAdmission(
            run_id=run_id,
            workflow_id=plan.workflow_id,
            workflow_version=plan.version,
            plan_hash=plan.content_hash,
            bound_at_us=bound_at_us,
            binding=chat_turn_binding(
                plan, run_id=run_id, bound_at_us=bound_at_us, policy=policy
            ),
        )
    )


def _logical_key_for(
    connection: sqlite3.Connection, *, workspace_id: str, claim_id: str
) -> str:
    """The claim's own idempotency key: 0018 requires the run's `logical_key` to be it."""
    row = connection.execute(
        "SELECT idempotency_key FROM omnivia_idempotency_claims "
        "WHERE claim_id = ? AND workspace_id = ?",
        (claim_id, workspace_id),
    ).fetchone()
    if row is None:  # pragma: no cover - the caller just read the same claim
        raise ChatTurnUnadmitted("the admitting claim does not exist")
    return str(row[0])


def admit_chat_turn_run(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    conversation_id: str,
    trigger_message_id: str,
    job_id: str,
    claim_id: str,
    principal_id: str,
    idempotency_key: str,
    request_digest: str,
    audit_ref: str,
    now_us: int,
    plan,
    policy: PilotPolicy = B2_PILOT_V1,
) -> str:
    """Admit the turn and return its Run id. Replaying the same request returns the same id."""
    run_id = admission_identity(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        trigger_message_id=trigger_message_id,
        generation_job_id=job_id,
        plan_hash=plan.content_hash,
    )
    # A replay is decided on the identity alone, before any write: the six rows are
    # append-only, so re-inserting them would fail on their primary keys rather than
    # returning the Run the first admission created.
    existing = connection.execute(
        "SELECT job_id, claim_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    if existing is not None:
        # Same identity means the same request -- so the job and claim must be the stored
        # ones. A different pair under one identity is a second submission wearing the
        # first one's name, and returning the first Run for it would hide that.
        if (existing[0], existing[1]) != (job_id, claim_id):
            raise ValueError(
                f"run {run_id!r} was admitted for job {existing[0]!r} and claim "
                f"{existing[1]!r}; refusing to re-admit it for {job_id!r}/{claim_id!r}"
            )
        return run_id
    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        connection.execute(
            "INSERT INTO omnivia_idempotency_claims "
            "(claim_id, workspace_id, principal_id, operation, idempotency_key, "
            "request_digest, audit_ref, claimed_at_us) "
            "VALUES (?, ?, ?, 'chat.command', ?, ?, ?, ?)",
            (claim_id, workspace_id, principal_id, idempotency_key, request_digest,
             audit_ref, now_us),
        )
        _admit_job_as_run(
            connection,
            workspace_id=workspace_id,
            run_id=run_id,
            job_id=job_id,
            claim_id=claim_id,
            audit_ref=audit_ref,
            now_us=now_us,
            plan=plan,
            policy=policy,
            job_state="claimed",
            fencing_generation=fencing_generation,
            claimed_by_service_instance=identity.service_instance_id,
        )
    return run_id


def admit_chat_generation(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    claim_id: str,
    audit_ref: str,
    generation_job_id: str,
    conversation_id: str,
    trigger_message_id: str,
    now_us: int,
    job_state: str = "queued",
    claimed_by_service_instance: str | None = None,
    policy: PilotPolicy = B2_PILOT_V1,
) -> str:
    """Admit the submission that produced this chat Generation Job, and return its Run.

    THE JUNCTION, and why it is the command that calls it: the mutation seam writes the
    command's audit event and idempotency claim BEFORE its domain callback precisely so a
    domain write can admit a Run, and every chat job is created inside exactly one such
    callback -- a `SubmitMessage` (directly, or draining an `EnqueueMessage` row), a
    `RegenerateResponse` or a `CommitMessageAmendment`. The callback holds `claim_id` and
    `audit_ref` already, and it derives the job id from its own `commandId`, so admission
    needs no lookup, no second claim and no second scheduling authority: 0018's requirement
    that a run bind the application's own claim is satisfied by the claim the command is
    already running under.

    MUST run inside the caller's open transaction. The claim, the job and its Run are then
    one commit, so an execution cannot exist without its admission and an admission cannot
    exist without the rows it admits. Called again for the same submission it finds the same
    Run and writes nothing; a different job under the same submission identity is the
    conflict, not a replay.

    `job_state` is the durable job's state at admission, and it is the caller's to state:
    a command-created job is `queued` (the claim comes later, with its lease), and only a
    job admitted by a claiming worker is `claimed`.
    """
    if job_state not in {"queued", "claimed"}:
        raise ValueError(f"{job_state!r} is not a job state an admission may leave")
    plan = chat_turn_plan()
    run_id = admission_identity(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        trigger_message_id=trigger_message_id,
        generation_job_id=generation_job_id,
        plan_hash=plan.content_hash,
    )
    existing = connection.execute(
        "SELECT job_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    if existing is not None:
        return run_id
    # ONE job, ONE execution. The identity includes the job, so a second plan for the same
    # job would otherwise look like a new submission; 0018 refuses it at the table, and this
    # names it before the write instead of surfacing a constraint as an unexpected error.
    already = connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND job_id = ?",
        (workspace_id, generation_job_id),
    ).fetchone()
    if already is not None:
        raise ChatTurnUnadmitted(
            f"generation job {generation_job_id!r} already carries run {already[0]!r}; "
            "one job admits one execution"
        )
    # The definition this execution dispatches under is sealed once per workspace from the
    # command's own audit event -- a plan sealed against a made-up reference is exactly the
    # artifact 0027's guard exists to refuse, and re-sealing identical content is a replay.
    transaction_local_workflow_writer(connection, workspace_id=workspace_id).seal_plan(
        plan, sealed_at_us=now_us, audit_ref=audit_ref
    )
    _admit_job_as_run(
        connection,
        workspace_id=workspace_id,
        run_id=run_id,
        job_id=generation_job_id,
        claim_id=claim_id,
        audit_ref=audit_ref,
        now_us=now_us,
        plan=plan,
        policy=policy,
        job_state=job_state,
        claimed_by_service_instance=claimed_by_service_instance,
    )
    return run_id


def link_attempt_to_run(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    turn_id: str | None,
    linked_at_us: int,
) -> None:
    """Link one attempt (and its turn, when it has one) to the Run it ran under.

    Append-only and one row per attempt: an attempt cannot belong to two Runs, so a second
    link is a conflict at the primary key rather than a reassignment. `turn_id` is optional
    because an attempt that never reached a provider has no turn -- and inventing one to
    fill the column is what the resolution forbids.
    """
    connection.execute(
        "INSERT INTO omnivia_chat_turn_run_links "
        "(workspace_id, run_id, generation_job_id, generation_attempt_id, turn_id, "
        "linked_at_us, schema_version) VALUES (?, ?, ?, ?, ?, ?, 1)",
        (
            workspace_id,
            run_id,
            generation_job_id,
            generation_attempt_id,
            turn_id,
            linked_at_us,
        ),
    )


def run_for_generation_job(
    connection: sqlite3.Connection, *, workspace_id: str, generation_job_id: str
) -> str | None:
    """The one Workflow Run admitted for this chat Generation Job, or `None`.

    The JOB identity is authoritative -- admission names it (`RunAdmission.job_id`), and one
    submission admits one Run -- so the relationship can be reconstructed from durable state
    at the boundary that needs it rather than carried through every call between admission
    and continuation. That is derivation from a recorded identity, not invention: a job with
    no admitted Run answers `None` and nothing is written for it, because the linkage
    invariant is prospective and a Run the admission never recorded must not appear.

    More than one Run for one job is a state that disagrees with the admission model, and
    picking either would be guessing which execution the attempt belonged to.
    """
    rows = connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs "
        "WHERE workspace_id = ? AND job_id = ? AND definition_kind = 'workflow'",
        (workspace_id, generation_job_id),
    ).fetchall()
    if len(rows) > 1:
        raise ValueError(
            f"generation job {generation_job_id!r} names {len(rows)} workflow Runs; "
            "which one an attempt ran under is ambiguous"
        )
    return None if not rows else str(rows[0][0])


def link_attempt_to_run_once(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    turn_id: str | None,
    linked_at_us: int,
) -> str | None:
    """Link this attempt to the Run its job was admitted under, if it has one.

    Returns the Run id the attempt is linked to, or `None` when the job was never admitted.

    Idempotent by construction: an attempt already linked to the SAME Run is a replay and
    writes nothing, so the two boundaries that call it (the attempt's turn opening, and the
    settlement that ends it) converge rather than conflict. A link that names a different
    Run is a conflict, never a reassignment -- and a job with no admitted Run is not given
    one here.
    """
    run_id = run_for_generation_job(
        connection, workspace_id=workspace_id, generation_job_id=generation_job_id
    )
    if run_id is None:
        return None
    existing = connection.execute(
        "SELECT run_id FROM omnivia_chat_turn_run_links "
        "WHERE workspace_id = ? AND generation_attempt_id = ?",
        (workspace_id, generation_attempt_id),
    ).fetchone()
    if existing is not None:
        if str(existing[0]) != run_id:
            raise ValueError(
                f"generation attempt {generation_attempt_id!r} is linked to Run "
                f"{existing[0]!r}; refusing to relink it to {run_id!r}"
            )
        return run_id
    link_attempt_to_run(
        connection,
        workspace_id=workspace_id,
        run_id=run_id,
        generation_job_id=generation_job_id,
        generation_attempt_id=generation_attempt_id,
        turn_id=turn_id,
        linked_at_us=linked_at_us,
    )
    return run_id


def links_for_run(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    limit: int | None = None,
) -> tuple[tuple[str, str | None], ...]:
    """The (attempt, turn) pairs linked to one Run, in link order.

    The read side of the invariant, and the source a projection will use: an execution's
    attempts come from here, not from a second query that could disagree about membership.
    `limit` bounds the READ, not only the answer, so a bounded projection cannot be made
    unbounded by a Run with a long chain.
    """
    sql = (
        "SELECT generation_attempt_id, turn_id FROM omnivia_chat_turn_run_links "
        "WHERE workspace_id = ? AND run_id = ? ORDER BY linked_at_us, generation_attempt_id"
    )
    parameters: tuple[object, ...] = (workspace_id, run_id)
    if limit is not None:
        sql += " LIMIT ?"
        parameters = (*parameters, limit)
    return tuple(
        (str(row[0]), None if row[1] is None else str(row[1]))
        for row in connection.execute(sql, parameters)
    )

