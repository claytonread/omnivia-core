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
from omnivia_core_runtime.storage.agent_runtime import (
    RunAdmission,
    transaction_local_writer,
)
from omnivia_core_runtime.storage.workflow_runs import transaction_local_workflow_writer
from omnivia_core_runtime.storage.workflow_runtime_hardening import BoundRunAdmission

CHAT_TURN_JOB_TYPE: Final = "chat.generation"
#: The operation the catalogue already declares; it is the claim's operation, not a new one.
CHAT_TURN_ORIGINATING_OPERATION: Final = "chat.command"


def _timestamp(microseconds: int) -> str:
    """The jobs tables' TEXT timestamp, in the same rendering the jobs machinery uses."""
    from datetime import UTC, datetime

    moment = datetime.fromtimestamp(microseconds / 1_000_000, tz=UTC)
    return moment.isoformat(timespec="microseconds")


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
    moment = _timestamp(now_us)
    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        connection.execute(
            "INSERT INTO omnivia_durable_jobs "
            "(job_id, job_type, state, payload_json, created_at, updated_at, "
            "fencing_generation, claimed_by_service_instance) "
            "VALUES (?, ?, 'claimed', '{}', ?, ?, ?, ?)",
            (job_id, CHAT_TURN_JOB_TYPE, moment, moment, fencing_generation,
             identity.service_instance_id),
        )
        connection.execute(
            "INSERT INTO omnivia_job_application_metadata "
            "(workspace_id, job_id, job_kind, originating_operation, audit_ref, "
            "created_at_us, terminal_result_kind, supports_checkpoint_resume, max_attempts) "
            "VALUES (?, ?, ?, ?, ?, ?, 'chat.completion', 1, ?)",
            (workspace_id, job_id, CHAT_TURN_JOB_TYPE, CHAT_TURN_ORIGINATING_OPERATION,
             audit_ref, now_us, policy.generation_attempts),
        )
        connection.execute(
            "INSERT INTO omnivia_idempotency_claims "
            "(claim_id, workspace_id, principal_id, operation, idempotency_key, "
            "request_digest, audit_ref, claimed_at_us) "
            "VALUES (?, ?, ?, 'chat.command', ?, ?, ?, ?)",
            (claim_id, workspace_id, principal_id, idempotency_key, request_digest,
             audit_ref, now_us),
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
                logical_key=idempotency_key,
                originating_operation=CHAT_TURN_ORIGINATING_OPERATION,
                audit_ref=audit_ref,
                admitted_at_us=now_us,
                # The run's event stream opens at sequence zero with this entry; its
                # identity is derived from the run so a replay cannot open a second one.
                runtime_event_id=f"runtime-event-{run_id}",
            )
        )
        transaction_local_workflow_writer(connection, workspace_id=workspace_id).admit_run(
            BoundRunAdmission(
                run_id=run_id,
                workflow_id=plan.workflow_id,
                workflow_version=plan.version,
                plan_hash=plan.content_hash,
                bound_at_us=now_us,
                binding=chat_turn_binding(plan, bound_at_us=now_us, policy=policy),
            )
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

