"""Authoritative persistence for the canonical Agent Runtime records (RT-102, RT-103, RT-202, RT-203).

Storage primitives for `Run`, `RunStep`, `Attempt`, `Wait`, `RuntimeEvent` (migration
0018), `Artifact`, `EvidenceItem` and `CleanupReceipt` (migration 0019),
`PolicySnapshot` and `BudgetSnapshot` (migration 0021), `Approval` and
`CapabilityGrant` (migration 0022), the effect ledger's writes (migrations 0023 and
0024: declare, issue as `unknown`, retain a receipt, settle as never issued, link
`APPLIED`), and nothing above them. There is
no command envelope, no `ResolveWait` handling, no admission decision and no status
machine here: RT-104 owns the command/event-append transaction, and this module gives it
the writes and reads to build one out of.

Every public write function opens its own `fenced_transaction` rather than assuming
the caller did, so a repository call is durable authority-checked on entry and again
immediately before commit. That differs deliberately from `storage/jobs.py`, whose
functions run inside a transaction the mutation seam already opened; the Runtime
records have no such seam yet, and a function that quietly required one would be a
rule enforced nowhere.

:class:`RuntimeWriter` is that seam, made explicit. RT-104 has to settle an
idempotency claim and append run history in one transaction -- a command that
committed its answer and lost its events, or the reverse, is exactly the divergence
the claim relations exist to prevent -- and it cannot get there by calling the
standalone functions, because `BEGIN IMMEDIATE` does not nest. So the writes live on
the writer, which issues them into a transaction somebody else opened, and the
standalone functions are thin wrappers that open one first. Two functions hand a
writer out and there is no third: :func:`runtime_writer` for a caller with no
transaction, which opens the fence itself, and :func:`transaction_local_writer` for
one already inside a fence somebody else opened -- which is where the mutation seam
puts RT-104's command. There is one copy of every statement and one fence per
composition either way.

Two boundary decisions, stated rather than papered over:

* Reads return the generated contract records -- `RunStep`, `Attempt`, `Wait`,
  `RuntimeEvent`, `Artifact`, `EvidenceItem`, `CleanupReceipt`, `PolicySnapshot`,
  `BudgetSnapshot`, `Approval`, `CapabilityGrant` -- because each can be materialised
  honestly from what 0018, 0019, 0021 and 0022 store.
* A whole `Run` still cannot be. 0022 gives `read_run` the run's approvals and
  capability grants on top of 0021's latest policy and budget, but the accepted
  aggregate also requires the effect family, whose store belongs to RT-203's successor.
  `read_run` therefore keeps returning :class:`RunSnapshot`, whose `policy` and `budget`
  are optional because a run admitted before 0021 -- or one whose decisions were never
  recorded -- has neither, rather than a `Run` with the remaining fields invented.

A policy or budget snapshot, and a capability grant, is stored as the complete canonical
v1 wire document plus the digest and byte length of exactly those bytes. The digest
addresses the document, the contract's own identifier included; it is not that
identifier and does not derive it. Every read recomputes both, requires the bytes to be
canonical, decodes through the generated contract, validates the semantics and checks
the columns the row is indexed by against the document itself, so a tampered row raises
`StorageError` rather than returning something that merely parses. A grant is validated
against the exact `PolicySnapshot` it names -- the historical one, not whichever
revision is latest now -- because a grant issued under a policy that has since narrowed
is still the grant that was issued, and re-checking it against a decision made
afterwards would make history unreadable.

An `Approval` is not stored as a document. It is one request and, later, one decision,
written as separate append-only facts and materialised by joining them: all four
decision fields absent is pending, all four present is decided, and 0022's own primary
key is what makes a second decision structurally impossible rather than merely refused.
`record_approval_decision` compares every immutable request fact with the one already
stored before it appends anything, so a decision that disagrees with its own request
inserts nothing at all.

An action approval (0092) is bound in its request to one declared intent, its exact
request digest and the target that intent declared, and is decided only through
:func:`record_broker_decision`: under B1 the native broker owns the decision, and a
verifier the B1-0 gate builds proves the attestation. A new action approval is refused
while any intent of the same kind on the same target is unresolved or branched.

An action intent declares its resolved target (`EffectIntent.target_key`) in 0092's
own table, not in a column of 0023's: a workspace stopped before 0092 declares and
reads exactly as before, so every target read first asks `sqlite_master` whether the
table is there -- the presence check `storage.governed` already makes for its later
tables -- and an intent with no target row is a legacy one that states none.

0102 adds one durable settlement path to an intent. `externally_dispatched` is the
generic declaration's default and keeps 0101's allowed dispatch-audit requirement;
`local_same_database` is written only by :meth:`RuntimeWriter.declare_local_effect_intent`
from the closed :data:`LOCAL_EFFECT_KINDS` allowlist, and is admitted by the successor
issue guard only with no dispatch-audit row. The path is immutable, and a workspace that
predates 0102 reads every intent as external and cannot declare a local one.

Two limits of accepted v1 are worth stating rather than papering over. It records no
requester identity, so this module stores none. And it gives an `Approval` no field
naming a grant it authorised, so no such edge is stored either -- inventing either
would be this module publishing a record the contract does not have. Who `decided_by`
may be remains the `WaitResolutionPolicy` seam's decision; what is checked here is the
shape of the identifier, the immutable correlation to the request and its wait, and the
deadlines a decision must fall inside.

A missing `omnivia_blob_objects` row for an artifact's content address is an
availability fact, not a reason to refuse or hide the artifact's own metadata:
:func:`read_blob_availability` reports it as unavailable, and every artifact read
still returns the row this module stores regardless of what the blob catalogue
currently holds.

Every read takes the caller's workspace and filters on it in SQL. A workspace that
arrives inside a record is never the one a query runs against: an identifier without
the workspace it was issued in cannot be resolved, and could be resolved against the
wrong one.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, Final, Protocol

from omnivia_core.contracts.v1 import (
    ATTEMPT_STATUS_RUNNING,
    EFFECT_OUTCOME_COMMITTED,
    EFFECT_OUTCOME_NOT_COMMITTED,
    EFFECT_OUTCOME_UNKNOWN,
    RUN_STATUS_RUNNING,
    RUN_TERMINAL_STATUSES,
    WAIT_STATUS_PENDING,
    ApiError,
    Approval,
    Artifact,
    Attempt,
    BudgetSnapshot,
    CapabilityGrant,
    CleanupReceipt,
    ContractDecodeError,
    ContractSemanticError,
    EffectIntent,
    EffectReceipt,
    EvidenceItem,
    ExternalReference,
    PolicySnapshot,
    RunDefinitionRef,
    RunStep,
    RuntimeEvent,
    Wait,
    to_canonical_json,
    validate_approval,
    validate_budget_snapshot,
    validate_budget_snapshot_progression,
    validate_capability_grant,
    validate_effect_intent,
    validate_effect_receipt,
    validate_policy_snapshot,
    validate_policy_snapshot_progression,
)
from omnivia_core_runtime.contracts.broker.v1.action_review import (
    ALGORITHM as _REVIEW_ALGORITHM,
)
from omnivia_core_runtime.contracts.broker.v1.action_review import (
    PROTOCOL as _REVIEW_PROTOCOL,
)
from omnivia_core_runtime.contracts.broker.v1.action_review import (
    TRUSTED_PRESENCE_RESULTS as _TRUSTED_PRESENCE_RESULTS,
)
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.runtime_effect_head import (
    read_effect_head,
    read_effect_heads,
)

_STEP_STATUS_WAITING: Final = "waiting"

#: The reasons this module's own effect settlements are recorded under: issued (the
#: `unknown` written before dispatch) and committed from a retained receipt.
_REASON_EFFECT_ISSUED: Final = "effect.issued"
_REASON_RECEIPT_OBSERVED: Final = "effect.receipt_observed"
_REASON_ACTION_DENIED: Final = "action.denied"
_ATTEMPT_STATUS_FAILED: Final = "failed"

#: The correlation kind a canonical run's durable job is recorded under. Correlation
#: only: the job substrate is where a run is admitted and claimed, never authority
#: over the run's own record.
_JOB_SOURCE_KIND: Final = "application_job"

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)

#: The columns of one stored snapshot row, in the order the row helpers read them. Both
#: 0021 tables have the same shape but not the same identifier name, so the identifier
#: column is the only part that varies.
_POLICY_SNAPSHOT_COLUMNS: Final = (
    "policy_snapshot_id, run_id, revision, pinned_at_us, snapshot_json, "
    "snapshot_digest, snapshot_byte_length"
)
_BUDGET_SNAPSHOT_COLUMNS: Final = (
    "budget_snapshot_id, run_id, revision, pinned_at_us, snapshot_json, "
    "snapshot_digest, snapshot_byte_length"
)

#: 0092's table of the resolved target an action intent declares. Absent before 0092.
_INTENT_TARGETS: Final = "omnivia_runtime_effect_intent_targets"
_ACTION_LIFECYCLE: Final = "omnivia_runtime_action_lifecycle"
#: 0102's column on `omnivia_runtime_effect_intents`. Absent before 0102.
_SETTLEMENT_PATHS_TABLE: Final = "omnivia_runtime_effect_intents"
_SETTLEMENT_PATH_COLUMN: Final = "settlement_path"
#: The two closed settlement paths (PM ADR-056 amendment, candidate A of the 10
#: November local-effect handoff). Every intent declares exactly one; the generic
#: declaration path can only write the external one, and the dedicated local
#: declarer below is the only way to write the local one.
EXTERNALLY_DISPATCHED: Final = "externally_dispatched"
LOCAL_SAME_DATABASE: Final = "local_same_database"
SETTLEMENT_PATHS: Final = (EXTERNALLY_DISPATCHED, LOCAL_SAME_DATABASE)
#: The closed allowlist of effect kinds the local settlement path admits (PM ADR-056
#: amendment 2, refute F5). Its first and only entry is `task.create`; a local
#: declaration of any other kind is refused, and adding an entry requires a reviewed
#: contract amendment rather than a schema change here.
LOCAL_EFFECT_KINDS: Final = frozenset({"task.create"})
#: 0101's dispatch-audit table; absent before 0101.
_DISPATCH_AUDIT: Final = "omnivia_runtime_action_dispatch_audit"
#: 0100's review challenge and its single consumption. Absent before 0100.
_REVIEW_CHALLENGES: Final = "omnivia_runtime_action_review_challenges"
_REVIEW_CONSUMPTIONS: Final = "omnivia_runtime_action_review_consumptions"
#: What a signed decision must repeat, field for field, from its registered challenge.
_REVIEW_FIELDS: Final = (
    "effect_intent_id",
    "request_digest",
    "target_key",
    "target_revision",
    "effect_fingerprint",
    "run_id",
    "attempt_id",
    "destination_id",
    "requesting_session_id",
    "broker_session_id",
    "nonce",
    "team_id",
    "broker_bundle_id",
    "broker_generation",
    "protocol",
    "algorithm",
)

_CAPABILITY_GRANT_COLUMNS: Final = (
    "capability_grant_id, run_id, policy_snapshot_id, granted_at_us, grant_json, "
    "grant_digest, grant_byte_length"
)

#: One `Approval`, joined from the request 0022 stores, the intent binding 0092 stores
#: with it, and the decision, broker decision and comment it may later receive. One
#: query of `LEFT JOIN`s rather than five reads, because pending and decided are the
#: same record read at two instants and one query says so. A workspace stopped before
#: 0092 has no binding or broker table, so there every approval reads unbound.
_APPROVAL_COLUMNS_0022: Final = (
    "a.approval_id, a.run_id, a.wait_id, a.requested_at_us, a.approver_role, "
    "a.assigned_to, a.escalated_to, a.expires_at_us, d.decision, d.decided_at_us, "
    "d.decided_by, d.audit_ref, c.comment"
)
_APPROVAL_SOURCE_0022: Final = (
    "omnivia_runtime_approvals a "
    "LEFT JOIN omnivia_runtime_approval_decisions d "
    "ON d.workspace_id = a.workspace_id AND d.approval_id = a.approval_id "
    "LEFT JOIN omnivia_runtime_approval_comments c "
    "ON c.workspace_id = a.workspace_id AND c.approval_id = a.approval_id"
)
_APPROVAL_SELECT: Final = (
    f"SELECT {_APPROVAL_COLUMNS_0022}, b.effect_intent_id, b.request_digest, "
    f"b.target_key, k.broker_decision_id FROM {_APPROVAL_SOURCE_0022} "
    "LEFT JOIN omnivia_runtime_approval_intents b "
    "ON b.workspace_id = a.workspace_id AND b.approval_id = a.approval_id "
    "LEFT JOIN omnivia_runtime_approval_broker_decisions k "
    "ON k.workspace_id = a.workspace_id AND k.approval_id = a.approval_id "
)
_APPROVAL_SELECT_PRE_0092: Final = (
    f"SELECT {_APPROVAL_COLUMNS_0022}, NULL, NULL, NULL, NULL "
    f"FROM {_APPROVAL_SOURCE_0022} "
)


def _approval_select(connection: sqlite3.Connection) -> str:
    return (
        _APPROVAL_SELECT
        if _declares_intent_targets(connection)
        else _APPROVAL_SELECT_PRE_0092
    )


def _timestamp(value: int) -> str:
    moment = datetime.fromtimestamp(value / 1_000_000, tz=UTC)
    milliseconds = moment.microsecond // 1000
    if milliseconds == 0:
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{milliseconds:03d}Z"


def _digest(document: str) -> str:
    return f"sha256:{sha256(document.encode('utf-8')).hexdigest()}"


def _stored_document(value: object) -> tuple[str, str, int]:
    """Canonical bytes, their digest and their length, for one nested document."""
    if not isinstance(value, dict):
        raise StorageError("a runtime document must be a JSON object")
    document = to_canonical_json(dict(value))
    return document, _digest(document), len(document.encode("utf-8"))


def _verified_document(
    text: object, digest: object, byte_length: object, label: str
) -> dict[str, Any]:
    """One stored nested document, recomputed before it is believed.

    The digest and the byte length are stored beside the bytes so that what was hashed
    is recorded next to the hash; a reader that returned the bytes without recomputing
    both would be treating the columns as decoration. The `CHECK` constraint holds the
    length only for writes that go through this database's own triggers -- a file
    edited offline reaches this function with whatever it was left holding, which is
    the case the recomputation exists for.

    Ordered digest, length, parse: a document whose digest is wrong is not this
    document, whatever it happens to decode to, so there is nothing to be gained by
    parsing it first.
    """
    document = str(text)
    encoded = document.encode("utf-8")
    if not isinstance(digest, str) or _digest(document) != digest:
        raise StorageError(f"a stored {label} does not match its recorded digest")
    if not isinstance(byte_length, int) or byte_length != len(encoded):
        raise StorageError(f"a stored {label} does not match its recorded byte length")
    try:
        decoded = json.loads(document)
    except json.JSONDecodeError as error:
        raise StorageError(f"a stored {label} is not valid JSON") from error
    if not isinstance(decoded, dict):
        raise StorageError(f"a stored {label} is not a JSON object")
    return decoded


def _verified_canonical_document(
    text: object, digest: object, byte_length: object, label: str
) -> dict[str, Any]:
    """One stored document that must be canonical bytes, not merely equivalent JSON.

    A snapshot is content-addressed, so the bytes are the record: a row that decodes to
    the right value out of a re-spaced or re-ordered spelling has a digest nobody else
    can reproduce, which is the same defect as a wrong digest arriving one step later.
    """
    decoded = _verified_document(text, digest, byte_length, label)
    if to_canonical_json(decoded) != str(text):
        raise StorageError(f"a stored {label} is not canonical JSON")
    return decoded


def _instant_us(value: str) -> int:
    """One validated RFC 3339 UTC timestamp as the microsecond column it is indexed by.

    Only ever called on a timestamp the contract validators have already parsed, on both
    the write and the read path, so the spelling is known good by the time it arrives.
    """
    return (datetime.fromisoformat(value) - _EPOCH) // timedelta(microseconds=1)


def _canonical_instant(value: str | None) -> str | None:
    """One timestamp respelled the way a stored microsecond column reads back.

    A record materialised from columns stores the instant, not the spelling, so
    `...:40.000Z` and `...:40Z` are one fact written two ways. Comparing the spellings
    would refuse a decision that restates its own request exactly, in a spelling this
    module itself never emits.
    """
    return None if value is None else _timestamp(_instant_us(value))


def _stored_failure(text: object, digest: object, byte_length: object) -> ApiError:
    """One stored attempt failure, verified and decoded as the contract's `ApiError`.

    A payload that survives the digest and still fails to decode is a corrupt record,
    not a caller error, so it leaves here as a `StorageError` like every other unusable
    stored value rather than as a contract decoding failure from three layers down.
    """
    payload = _verified_document(text, digest, byte_length, "attempt failure")
    try:
        return ApiError.from_wire(payload)
    except ContractDecodeError as error:
        raise StorageError("a stored attempt failure is not a valid ApiError") from error


@dataclass(frozen=True, slots=True)
class RunAdmission:
    """Everything a canonical run states at admission, and nothing it learns later.

    The run row is immutable, so this is the complete set of facts recorded once.
    `job_id` names the existing `omnivia_durable_jobs` row that carries the run:
    admission and claiming stay with the scheduler, and this is the edge that says
    which job is which run.

    `claim_id` names the existing `omnivia_idempotency_claims` row the command was
    admitted under. It is the run's binding to the application's own replay authority
    rather than a second one: the claim's operation, idempotency key and audit
    reference must be this run's, and the migration refuses the admission otherwise.
    The claim need not have settled -- settling it is what RT-104 does *after* the run
    it admitted has answered.
    """

    run_id: str
    job_id: str
    claim_id: str
    definition: RunDefinitionRef
    logical_key: str
    originating_operation: str
    audit_ref: str
    admitted_at_us: int
    runtime_event_id: str
    event_kind: str = "run_admitted"
    message: str | None = None


@dataclass(frozen=True, slots=True)
class StoredPolicySnapshot:
    """One accepted `PolicySnapshot` and the address of the bytes it was stored as.

    `content_address` is the `sha256:` digest of the complete canonical wire document,
    and `content_length_bytes` is that document's exact length. Both are properties of
    the storage, not of the accepted contract, which is why they live here rather than
    widening the public wire schema with two fields nobody publishes.
    """

    snapshot: PolicySnapshot
    content_address: str
    content_length_bytes: int


@dataclass(frozen=True, slots=True)
class StoredBudgetSnapshot:
    """One accepted `BudgetSnapshot` and the address of the bytes it was stored as."""

    snapshot: BudgetSnapshot
    content_address: str
    content_length_bytes: int


@dataclass(frozen=True, slots=True)
class StoredCapabilityGrant:
    """One issued `CapabilityGrant` and the address of the bytes it was stored as.

    The same shape, and for the same reason, as :class:`StoredPolicySnapshot`: the
    address and the length are properties of the storage rather than of the accepted
    contract, so they live here instead of widening the public wire schema.
    """

    grant: CapabilityGrant
    content_address: str
    content_length_bytes: int


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    """What RT-102, RT-103, RT-202 and RT-203 can honestly report about one canonical run.

    Deliberately not a `Run`. The contract's aggregate also requires the effect family,
    which has no store yet, and filling it in to satisfy a type would report data nobody
    recorded. `approvals` and `capability_grants` are what 0022 records and are empty
    tuples for a run that has neither, which is an answer rather than a gap.
    `policy` and `budget` are the run's latest
    stored revisions and are optional for the same reason: a run admitted before
    migration 0021, or one whose decisions were never recorded, has neither, and `None`
    says so rather than inventing an unbounded default. `status`, `updated_at` and
    `finished_at` are read from the event stream, which states the run status in force
    at every entry, so they are derived from stored facts rather than maintained beside
    them.
    """

    workspace_id: str
    run_id: str
    job_id: str
    claim_id: str
    definition: RunDefinitionRef
    status: str
    logical_key: str
    originating_operation: str
    audit_reference: str
    created_at: str
    updated_at: str
    finished_at: str | None
    steps: tuple[RunStep, ...]
    waits: tuple[Wait, ...]
    events: tuple[RuntimeEvent, ...]
    artifacts: tuple[Artifact, ...]
    evidence: tuple[EvidenceItem, ...]
    cleanup_receipts: tuple[CleanupReceipt, ...]
    approvals: tuple[Approval, ...]
    capability_grants: tuple[CapabilityGrant, ...]
    correlations: tuple[ExternalReference, ...]
    policy: PolicySnapshot | None = None
    budget: BudgetSnapshot | None = None


# --- writes -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RuntimeWriter:
    """Every runtime write, issued into a transaction that is already open.

    Not constructible usefully on its own: :func:`runtime_writer` and
    :func:`transaction_local_writer` are what hand one out, and neither issues a
    statement outside a fenced transaction -- the first opens one, and the second is
    for a caller that already holds one. That is the whole point of the type: the
    statements live somewhere a composition can reach them without any of them
    opening a second `BEGIN IMMEDIATE`.

    The workspace is bound at construction rather than passed per call, because a
    composition is one workspace's work: the two writes RT-104 has to commit together
    belong to the same run in the same workspace, and threading the identifier through
    each call would let a caller mix two.
    """

    connection: sqlite3.Connection
    workspace_id: str

    def admit_run(self, admission: RunAdmission) -> None:
        """Record one canonical run and open its event stream at sequence zero.

        Both statements land together. A run whose stream had no `admitted` entry would
        have no status at all, because the stream is where a run's status lives.
        """
        self.connection.execute(
            "INSERT INTO omnivia_runtime_runs "
            "(workspace_id, run_id, job_id, claim_id, definition_kind, definition_id, "
            "definition_version, logical_key, originating_operation, audit_ref, "
            "created_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                admission.run_id,
                admission.job_id,
                admission.claim_id,
                admission.definition.definition_kind,
                admission.definition.definition_id,
                admission.definition.definition_version,
                admission.logical_key,
                admission.originating_operation,
                admission.audit_ref,
                admission.admitted_at_us,
            ),
        )
        self.connection.execute(
            "INSERT INTO omnivia_runtime_events "
            "(workspace_id, run_id, sequence, runtime_event_id, occurred_at_us, "
            "event_kind, run_status, message) VALUES (?, ?, 0, ?, ?, ?, 'admitted', ?)",
            (
                self.workspace_id,
                admission.run_id,
                admission.runtime_event_id,
                admission.admitted_at_us,
                admission.event_kind,
                admission.message,
            ),
        )
        # RT-105's derived active-Run summary is part of this same transaction.
        # Import locally to keep the projection module independent of this repository
        # module while still giving RuntimeWriter the only incremental write seam.
        from omnivia_core_runtime.storage.projections.runtime_run_summary import (
            apply_runtime_run_summary_event,
        )

        apply_runtime_run_summary_event(
            self.connection,
            workspace_id=self.workspace_id,
            run_id=admission.run_id,
            runtime_event_id=admission.runtime_event_id,
        )

    def append_run_step(
        self,
        *,
        run_id: str,
        run_step_id: str,
        ordinal: int,
        step_kind: str,
        created_at_us: int,
        status: str = "pending",
    ) -> None:
        """Record one step of a run, with the status it starts in."""
        self.connection.execute(
            "INSERT INTO omnivia_runtime_run_steps "
            "(workspace_id, run_step_id, run_id, ordinal, step_kind, created_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (self.workspace_id, run_step_id, run_id, ordinal, step_kind, created_at_us),
        )
        self.connection.execute(
            "INSERT INTO omnivia_runtime_run_step_states "
            "(workspace_id, run_step_id, state_sequence, status, observed_at_us) "
            "VALUES (?, ?, 0, ?, ?)",
            (self.workspace_id, run_step_id, status, created_at_us),
        )

    def record_step_status(
        self, *, run_step_id: str, status: str, observed_at_us: int
    ) -> int:
        """Append one entry to a step's status history, and return its sequence."""
        sequence = self._next_sequence(
            "SELECT COALESCE(MAX(state_sequence), -1) + 1 "
            "FROM omnivia_runtime_run_step_states "
            "WHERE workspace_id = ? AND run_step_id = ?",
            (self.workspace_id, run_step_id),
        )
        self.connection.execute(
            "INSERT INTO omnivia_runtime_run_step_states "
            "(workspace_id, run_step_id, state_sequence, status, observed_at_us) "
            "VALUES (?, ?, ?, ?, ?)",
            (self.workspace_id, run_step_id, sequence, status, observed_at_us),
        )
        return sequence

    def start_attempt(
        self,
        *,
        attempt_id: str,
        run_id: str,
        run_step_id: str,
        attempt_number: int,
        started_at_us: int,
    ) -> None:
        """Record that one execution of one step started."""
        self.connection.execute(
            "INSERT INTO omnivia_runtime_attempts "
            "(workspace_id, attempt_id, run_id, run_step_id, attempt_number, "
            "started_at_us) VALUES (?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                attempt_id,
                run_id,
                run_step_id,
                attempt_number,
                started_at_us,
            ),
        )

    def finish_attempt(
        self,
        *,
        attempt_id: str,
        status: str,
        finished_at_us: int,
        failure: ApiError | None = None,
    ) -> None:
        """Terminalize one attempt, exactly once.

        A failure belongs to a `failed` attempt and to no other. An `uncertain` attempt
        carries none: uncertainty is not failure, and attaching an error to it would
        licence exactly the blind retry the uncertainty forbids. The schema refuses the
        mismatch either way; this raises before the statement so the caller sees which
        rule it broke.
        """
        if (failure is not None) != (status == _ATTEMPT_STATUS_FAILED):
            raise StorageError(
                f"a {status!r} attempt outcome does not carry a failure; "
                "only a failed one does"
            )
        document: str | None = None
        digest: str | None = None
        byte_length: int | None = None
        if failure is not None:
            document, digest, byte_length = _stored_document(failure.to_wire())
        self.connection.execute(
            "INSERT INTO omnivia_runtime_attempt_outcomes "
            "(workspace_id, attempt_id, status, finished_at_us, failure_json, "
            "failure_digest, failure_byte_length) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                attempt_id,
                status,
                finished_at_us,
                document,
                digest,
                byte_length,
            ),
        )

    def open_wait(
        self,
        *,
        wait_id: str,
        run_id: str,
        run_step_id: str,
        kind: str,
        created_at_us: int,
        resume_digest: str,
        expires_at_us: int | None = None,
    ) -> None:
        """Record one durable suspension of a run, bound to the state it resumes from."""
        self.connection.execute(
            "INSERT INTO omnivia_runtime_waits "
            "(workspace_id, wait_id, run_id, run_step_id, kind, created_at_us, "
            "expires_at_us, resume_digest) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                wait_id,
                run_id,
                run_step_id,
                kind,
                created_at_us,
                expires_at_us,
                resume_digest,
            ),
        )

    def close_wait(
        self,
        *,
        wait_id: str,
        status: str,
        resolved_at_us: int,
        resolution_reason: str,
        approval_id: str | None = None,
    ) -> None:
        """Record that one wait stopped being pending, exactly once.

        Storage only. Whether the resolution matches the wait's kind, and whether the
        quoted resume digest is the one the wait published, are decisions the
        `ResolveWait` command makes -- RT-104's, not this module's. What is enforced
        here is that a wait stops being pending once, never before it was created, and
        that only a resolved approval wait names an approval.
        """
        self.connection.execute(
            "INSERT INTO omnivia_runtime_wait_resolutions "
            "(workspace_id, wait_id, status, resolved_at_us, resolution_reason, "
            "approval_id) VALUES (?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                wait_id,
                status,
                resolved_at_us,
                resolution_reason,
                approval_id,
            ),
        )

    def append_run_event(
        self,
        *,
        run_id: str,
        runtime_event_id: str,
        occurred_at_us: int,
        event_kind: str,
        run_status: str,
        run_step_id: str | None = None,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> int:
        """Append one entry to a run's event stream, and return its sequence.

        The sequence is allocated from the stream inside the transaction rather than
        taken from the caller, so two concurrent appends cannot agree on a number the
        trigger would then have to reject.
        """
        document: str | None = None
        digest: str | None = None
        byte_length: int | None = None
        if details is not None:
            document, digest, byte_length = _stored_document(details)
        sequence = (
            read_run_sequence(
                self.connection, workspace_id=self.workspace_id, run_id=run_id
            )
            + 1
        )
        self.connection.execute(
            "INSERT INTO omnivia_runtime_events "
            "(workspace_id, run_id, sequence, runtime_event_id, occurred_at_us, "
            "event_kind, run_status, run_step_id, message, details_json, "
            "details_digest, details_byte_length) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                run_id,
                sequence,
                runtime_event_id,
                occurred_at_us,
                event_kind,
                run_status,
                run_step_id,
                message,
                document,
                digest,
                byte_length,
            ),
        )
        from omnivia_core_runtime.storage.projections.runtime_run_summary import (
            apply_runtime_run_summary_event,
        )

        apply_runtime_run_summary_event(
            self.connection,
            workspace_id=self.workspace_id,
            run_id=run_id,
            runtime_event_id=runtime_event_id,
        )
        return sequence

    def append_artifact(
        self,
        *,
        artifact_id: str,
        run_id: str,
        artifact_kind: str,
        media_type: str,
        content_checksum: str,
        content_length_bytes: int,
        produced_at_us: int,
        run_step_id: str | None = None,
    ) -> None:
        """Record one content-addressed output a run produced.

        Storage only, and independent of any physical blob: the content address and
        length are recorded whether or not `omnivia_blob_objects` currently holds a
        matching row. The migration's guard refuses only an outright contradiction --
        a verified blob of this same address whose length disagrees.
        """
        self.connection.execute(
            "INSERT INTO omnivia_runtime_artifacts "
            "(workspace_id, artifact_id, run_id, run_step_id, artifact_kind, "
            "media_type, content_checksum, content_length_bytes, produced_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                artifact_id,
                run_id,
                run_step_id,
                artifact_kind,
                media_type,
                content_checksum,
                content_length_bytes,
                produced_at_us,
            ),
        )

    def append_evidence_item(
        self,
        *,
        evidence_item_id: str,
        run_id: str,
        evidence_kind: str,
        source: ExternalReference,
        content_checksum: str,
        captured_at_us: int,
        authoritative: bool,
        retained: bool,
        run_step_id: str | None = None,
        artifact_id: str | None = None,
    ) -> None:
        """Record one piece of evidence a run captured, exactly once.

        `source` is stored as its three fields rather than a nested document, so it
        round-trips through the same columns a correlation's own `workspace_id`,
        `source_kind` and `source_id` are: nothing here re-encodes it as JSON. The
        migration refuses an authoritative claim from anything but the runtime's own
        record, and refuses an `artifact_id` that names an artifact of another run or
        a different checksum.
        """
        self.connection.execute(
            "INSERT INTO omnivia_runtime_evidence "
            "(workspace_id, evidence_item_id, run_id, run_step_id, evidence_kind, "
            "source_kind, source_id, source_workspace_id, content_checksum, "
            "artifact_id, captured_at_us, authoritative, retained) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                evidence_item_id,
                run_id,
                run_step_id,
                evidence_kind,
                source.source_kind,
                source.source_id,
                source.workspace_id,
                content_checksum,
                artifact_id,
                captured_at_us,
                1 if authoritative else 0,
                1 if retained else 0,
            ),
        )

    def append_cleanup_receipt(
        self,
        *,
        cleanup_receipt_id: str,
        run_id: str,
        resource_kind: str,
        outcome: str,
        reason: str,
        performed_at_us: int,
        audit_reference: str,
    ) -> None:
        """Record that cleanup was attempted for one run, and what it achieved.

        Written for the attempt, not for the success: a `failed` outcome is as
        storable as `released` or `not_required`, so a failed release is a row
        rather than silence indistinguishable from cleanup that never ran.
        """
        self.connection.execute(
            "INSERT INTO omnivia_runtime_cleanup_receipts "
            "(workspace_id, cleanup_receipt_id, run_id, resource_kind, outcome, "
            "reason, performed_at_us, audit_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                cleanup_receipt_id,
                run_id,
                resource_kind,
                outcome,
                reason,
                performed_at_us,
                audit_reference,
            ),
        )

    def append_policy_snapshot(self, snapshot: PolicySnapshot) -> None:
        """Record one accepted policy decision as the immutable successor of the last.

        Validated before a statement is issued, and validated against the run's latest
        stored revision when it already has one, so a widening leaves the previous
        decision exactly as it was and inserts nothing at all. The refusal is the
        contract's own :class:`ContractSemanticError`: the caller handed over a record
        the accepted rules refuse, which is not a database this module failed to read.

        The workspace checked against is the writer's, never the one inside the record.
        The run is the snapshot's own claim -- there is no second run to check it
        against here -- and the composite foreign key is what refuses a run this
        workspace does not hold.
        """
        validate_policy_snapshot(
            snapshot, run_id=snapshot.run_id, workspace_id=self.workspace_id
        )
        previous = _latest_policy_snapshot(
            self.connection, workspace_id=self.workspace_id, run_id=snapshot.run_id
        )
        if previous is not None:
            validate_policy_snapshot_progression(previous.snapshot, snapshot)
        document, digest, byte_length = _stored_document(snapshot.to_wire())
        self.connection.execute(
            "INSERT INTO omnivia_runtime_policy_snapshots "
            "(workspace_id, policy_snapshot_id, run_id, revision, pinned_at_us, "
            "snapshot_json, snapshot_digest, snapshot_byte_length) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                snapshot.policy_snapshot_id,
                snapshot.run_id,
                snapshot.revision,
                _instant_us(snapshot.pinned_at),
                document,
                digest,
                byte_length,
            ),
        )

    def append_budget_snapshot(self, snapshot: BudgetSnapshot) -> None:
        """Record one accepted budget decision as the immutable successor of the last.

        The same rule policy follows, in the direction budget monotonicity runs:
        ceilings may narrow and never widen, consumption never decreases, and a revision
        that breaks either leaves the previous decision intact and stores nothing.
        """
        validate_budget_snapshot(
            snapshot, run_id=snapshot.run_id, workspace_id=self.workspace_id
        )
        previous = _latest_budget_snapshot(
            self.connection, workspace_id=self.workspace_id, run_id=snapshot.run_id
        )
        if previous is not None:
            validate_budget_snapshot_progression(previous.snapshot, snapshot)
        document, digest, byte_length = _stored_document(snapshot.to_wire())
        self.connection.execute(
            "INSERT INTO omnivia_runtime_budget_snapshots "
            "(workspace_id, budget_snapshot_id, run_id, revision, pinned_at_us, "
            "snapshot_json, snapshot_digest, snapshot_byte_length) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                snapshot.budget_snapshot_id,
                snapshot.run_id,
                snapshot.revision,
                _instant_us(snapshot.pinned_at),
                document,
                digest,
                byte_length,
            ),
        )

    def request_approval(self, approval: Approval) -> None:
        """Record that one approval was asked for, and the comment it already carries.

        The request half only. A decided `Approval` is not a request that happens to
        know its own answer: :meth:`record_approval_decision` is what records one, and
        it is a separate append precisely so a second decision has nowhere to live.

        The workspace checked against is the writer's, never the one inside the record.
        Whether the wait is an approval wait of this same run, and whether it is still
        pending, are 0022's guards -- this module does not restate them in Python where
        a second copy could disagree.
        """
        validate_approval(
            approval, run_id=approval.run_id, workspace_id=self.workspace_id
        )
        if approval.decision is not None:
            raise StorageError(
                "a requested approval carries no decision; record_approval_decision is "
                "what records one"
            )
        if approval.effect_intent_id is not None:
            self._refuse_while_the_same_effect_is_unresolved(approval)
        self.connection.execute(
            "INSERT INTO omnivia_runtime_approvals "
            "(workspace_id, approval_id, run_id, wait_id, requested_at_us, "
            "approver_role, assigned_to, escalated_to, expires_at_us) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                approval.approval_id,
                approval.run_id,
                approval.wait_id,
                _instant_us(approval.requested_at),
                approval.approver_role,
                approval.assigned_to,
                approval.escalated_to,
                None if approval.expires_at is None else _instant_us(approval.expires_at),
            ),
        )
        if approval.effect_intent_id is not None:
            # 0092 holds the binding to the intent of this run and its exact digest,
            # and refuses one written after the decision.
            self.connection.execute(
                "INSERT INTO omnivia_runtime_approval_intents "
                "(workspace_id, approval_id, effect_intent_id, request_digest, "
                "target_key) VALUES (?, ?, ?, ?, ?)",
                (
                    self.workspace_id,
                    approval.approval_id,
                    approval.effect_intent_id,
                    approval.request_digest,
                    approval.target_key,
                ),
            )
        self._append_approval_comment(approval)

    def _refuse_while_the_same_effect_is_unresolved(self, approval: Approval) -> None:
        """Refuse a new action approval while the same effect may already be in the world.

        "A new approval alone does not resolve the duplicate-effect risk" (4 Nov D6), and
        a fresh model re-proposal carries no link to the one before it. So the rule is
        keyed on what the effect *is* -- its `effect_kind` and its declared target --
        across the workspace: while any other intent of that kind on that target has a
        head that is not settled (still predeclared, issued `unknown`, or branched), no
        new approval for it is admitted (packet N5; refuse rather than disclose). Every
        such intent counts, bound or not: an intent issued without ever being bound is
        the same effect in the world as one that was.

        A denied approval leaves its intent predeclared, so it keeps blocking here until
        that intent is settled; slice 5 appends its `not_committed`, not this slice.

        The read and the binding insert after it share the request's one fenced
        transaction (`BEGIN IMMEDIATE` on the service-owned connection, which holds
        the database in exclusive locking mode), so no other writer can declare, issue
        or bind between them; there is no second connection to race.

        The approval must state the very target its intent declared, and an intent that
        declared none (a legacy or non-action intent) is never bound; and the intent is
        bound only while it is still predeclared, never once it carries any settlement.
        0092's trigger holds all three again for any writer.
        """
        intent = read_effect_intent(
            self.connection,
            workspace_id=self.workspace_id,
            effect_intent_id=str(approval.effect_intent_id),
        )
        if intent is None:
            raise StorageError(
                f"effect intent {approval.effect_intent_id!r} is not declared in this "
                "workspace; an approval is bound only to a declared intent"
            )
        if intent.target_key is None:
            raise StorageError(
                f"effect intent {intent.effect_intent_id!r} declares no target; only an "
                "action intent, which declares its resolved target, is bound"
            )
        if approval.target_key != intent.target_key:
            raise StorageError(
                f"approval {approval.approval_id!r} names a target other than the one "
                f"effect intent {intent.effect_intent_id!r} declared"
            )
        if self._exists(
            "SELECT 1 FROM omnivia_runtime_effect_settlements "
            "WHERE workspace_id = ? AND effect_intent_id = ?",
            (self.workspace_id, intent.effect_intent_id),
        ):
            raise StorageError(
                f"effect intent {intent.effect_intent_id!r} is already issued or "
                "settled; an approval is bound to its intent only while it is predeclared"
            )
        same_effect = [
            str(row[0])
            for row in self.connection.execute(
                f"SELECT t.effect_intent_id FROM {_INTENT_TARGETS} t "
                "JOIN omnivia_runtime_effect_intents i "
                "ON i.workspace_id = t.workspace_id "
                "AND i.effect_intent_id = t.effect_intent_id "
                "WHERE t.workspace_id = ? AND t.target_key = ? AND i.effect_kind = ? "
                "AND t.effect_intent_id <> ?",
                (
                    self.workspace_id,
                    intent.target_key,
                    intent.effect_kind,
                    intent.effect_intent_id,
                ),
            )
        ]
        heads = read_effect_heads(
            self.connection,
            workspace_id=self.workspace_id,
            effect_intent_ids=same_effect,
        )
        if any(not head.settled for head in heads.values()):
            raise StorageError(
                f"an effect of kind {intent.effect_kind!r} on this target is unresolved "
                "or branched; a new approval for it waits until that effect settles"
            )

    def record_approval_decision(self, approval: Approval) -> None:
        """Record the one decision an already-requested approval ever receives.

        Takes the complete decided `Approval`, not a decision in isolation, because the
        accepted record is the request/decision pair and a caller holding half of it can
        state which half it thinks it has. Every immutable request fact is compared with
        the one already stored before a statement is issued, so a decision that
        disagrees with its own request -- a different wait, role, assignee, deadline or
        instant -- inserts nothing at all rather than appending a decision onto a
        request nobody made in those terms.

        Only the facts that are genuinely new are appended: the decision, and a comment
        the request did not already carry. A comment already recorded is never replaced,
        and a second decision is refused here and then refused again by 0022's primary
        key, which is what makes it structurally impossible rather than merely policed.

        Not an action approval: one bound to an effect intent is decided by the native
        broker, and :func:`record_broker_decision` is its only path (B1).
        """
        if (
            approval.effect_intent_id is not None
            or approval.broker_decision_id is not None
        ):
            raise StorageError(
                "an approval bound to an effect intent is decided only through the "
                "native broker; record_broker_decision records one"
            )
        self._record_approval_decision(approval)

    def _record_approval_decision(self, approval: Approval) -> None:
        validate_approval(
            approval, run_id=approval.run_id, workspace_id=self.workspace_id
        )
        decision = approval.decision
        decided_at = approval.decided_at
        decided_by = approval.decided_by
        audit_reference = approval.audit_reference
        if (
            decision is None
            or decided_at is None
            or decided_by is None
            or audit_reference is None
        ):
            raise StorageError(
                "a recorded approval decision states all of decision, decided_at, "
                "decided_by and audit_reference; a partial one is not a decision"
            )
        stored = read_approval(
            self.connection,
            workspace_id=self.workspace_id,
            approval_id=approval.approval_id,
        )
        if stored is None:
            raise StorageError(
                f"approval {approval.approval_id!r} was never requested in this workspace"
            )
        if stored.decision is not None:
            raise StorageError(
                f"approval {approval.approval_id!r} is already decided; a decision is "
                "recorded once and never re-decided"
            )
        # Comparing the whole record with its decision stripped and the stored comment
        # substituted checks every immutable request fact at once -- including any the
        # contract gains later -- rather than a hand-written field list that could fall
        # behind the record it claims to compare.
        requested = replace(
            approval,
            requested_at=_timestamp(_instant_us(approval.requested_at)),
            expires_at=_canonical_instant(approval.expires_at),
            decision=None,
            decided_at=None,
            decided_by=None,
            audit_reference=None,
            broker_decision_id=None,
            comment=stored.comment,
        )
        if requested != stored:
            raise StorageError(
                f"the decision offered for approval {approval.approval_id!r} disagrees "
                "with the request already recorded for it"
            )
        if stored.comment is not None and approval.comment != stored.comment:
            raise StorageError(
                f"approval {approval.approval_id!r} already carries a comment; a comment "
                "is recorded once and never replaced"
            )
        if stored.comment is None:
            self._append_approval_comment(approval)
        if approval.broker_decision_id is not None:
            # Before the decision: 0092 decides a bound approval only behind one.
            self.connection.execute(
                "INSERT INTO omnivia_runtime_approval_broker_decisions "
                "(workspace_id, approval_id, broker_decision_id) VALUES (?, ?, ?)",
                (self.workspace_id, approval.approval_id, approval.broker_decision_id),
            )
        self.connection.execute(
            "INSERT INTO omnivia_runtime_approval_decisions "
            "(workspace_id, approval_id, decision, decided_at_us, decided_by, audit_ref) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                approval.approval_id,
                decision,
                _instant_us(decided_at),
                decided_by,
                audit_reference,
            ),
        )

    def register_action_review_challenge(
        self, challenge: BrokerActionReviewChallenge
    ) -> None:
        """Durably register the one closed review challenge of a pending action approval.

        Every fact is checked against the approval and intent Core already stored, in
        this transaction, before the challenge becomes immutable: it must name the
        approval's own intent, digest, target, run and attempt, the approval must still
        be pending with no lifecycle fact, and its run must be running. 0100's trigger
        repeats those and adds what only a trigger can hold: the intent is still only
        predeclared, its attempt is open and the approval has not expired.
        """
        if not _has_action_review(self.connection):
            raise StorageError(
                "this workspace predates 0100 and stores no review challenge"
            )
        stored = read_approval(
            self.connection,
            workspace_id=self.workspace_id,
            approval_id=challenge.approval_id,
        )
        if stored is None or stored.effect_intent_id is None:
            raise StorageError(
                f"approval {challenge.approval_id!r} is not an action approval in this "
                "workspace; only a bound approval receives a review challenge"
            )
        if stored.decision is not None:
            raise StorageError(
                f"approval {challenge.approval_id!r} is already decided; it receives "
                "no review challenge"
            )
        intent = read_effect_intent(
            self.connection,
            workspace_id=self.workspace_id,
            effect_intent_id=stored.effect_intent_id,
        )
        if (
            intent is None
            or intent.run_id != stored.run_id
            or (
                challenge.effect_intent_id,
                challenge.request_digest,
                challenge.target_key,
                challenge.run_id,
                challenge.attempt_id,
            )
            != (
                stored.effect_intent_id,
                stored.request_digest,
                stored.target_key,
                stored.run_id,
                intent.attempt_id,
            )
        ):
            raise StorageError(
                f"the review challenge names an action other than the one approval "
                f"{challenge.approval_id!r} is bound to"
            )
        self._require_action_review_open(challenge.approval_id, challenge.run_id)
        self.connection.execute(
            f"INSERT INTO {_REVIEW_CHALLENGES} (workspace_id, approval_id, "
            + ", ".join(_REVIEW_FIELDS)
            + ", registered_at_us) VALUES (?, ?"
            + ", ?" * (len(_REVIEW_FIELDS) + 1)
            + ")",
            (
                self.workspace_id,
                challenge.approval_id,
                *(getattr(challenge, name) for name in _REVIEW_FIELDS),
                _instant_us(challenge.registered_at),
            ),
        )

    def _require_action_review_open(self, approval_id: str, run_id: str) -> None:
        if _has_action_lifecycle(self.connection) and self._exists(
            f"SELECT 1 FROM {_ACTION_LIFECYCLE} "
            "WHERE workspace_id = ? AND approval_id = ?",
            (self.workspace_id, approval_id),
        ):
            raise StorageError(
                f"approval {approval_id!r} already has an action lifecycle fact"
            )
        status = self.connection.execute(
            "SELECT run_status FROM omnivia_runtime_events "
            "WHERE workspace_id = ? AND run_id = ? ORDER BY sequence DESC LIMIT 1",
            (self.workspace_id, run_id),
        ).fetchone()
        if status is None or status[0] != RUN_STATUS_RUNNING:
            raise StorageError(
                f"run {run_id!r} is not running; its action is reviewed only while it is"
            )

    def _consume_action_review(
        self, decision: BrokerDecision, stored: Approval
    ) -> None:
        """Compare one attested decision with its registered challenge, then consume it.

        Runs inside the decision's transaction, so a mismatch or any later failure
        leaves neither the consumption nor the decision behind.
        """
        if stored.decision is not None:
            raise StorageError(
                f"approval {decision.approval_id!r} is already decided; a signed "
                "decision is replayed to no effect"
            )
        challenge = self.connection.execute(
            "SELECT " + ", ".join(_REVIEW_FIELDS) + f" FROM {_REVIEW_CHALLENGES} "
            "WHERE workspace_id = ? AND approval_id = ?",
            (self.workspace_id, decision.approval_id),
        ).fetchone()
        if challenge is None:
            raise StorageError(
                f"approval {decision.approval_id!r} has no registered review "
                "challenge; an attested decision answers only a challenge Core made"
            )
        if decision.workspace_id != self.workspace_id:
            raise StorageError("the attested decision names another workspace")
        for name, expected in zip(_REVIEW_FIELDS, challenge, strict=True):
            if getattr(decision, name) != expected:
                raise StorageError(
                    f"the attested decision's {name} is not the registered "
                    f"challenge's for approval {decision.approval_id!r}"
                )
        if decision.trusted_presence_result not in _TRUSTED_PRESENCE_RESULTS:
            raise StorageError("the attested decision carries no trusted presence")
        decided_us = _instant_us(decision.decided_at)
        verified_us = _instant_us(decision.verified_at or "")
        registered_us = self.connection.execute(
            f"SELECT registered_at_us FROM {_REVIEW_CHALLENGES} "
            "WHERE workspace_id = ? AND approval_id = ?",
            (self.workspace_id, decision.approval_id),
        ).fetchone()[0]
        if decided_us < registered_us:
            # A decision signed before Core asked cannot answer that challenge.
            raise StorageError(
                f"the attested decision for approval {decision.approval_id!r} was "
                "signed before its challenge was registered"
            )
        if (
            stored.expires_at is None
            or verified_us < decided_us
            or verified_us >= _instant_us(stored.expires_at)
        ):
            # decided_at is signed; verified_at is the verifier's own clock, so together
            # they prove the approval was unexpired when verified, not only when signed.
            raise StorageError(
                f"approval {decision.approval_id!r} had expired when it was verified"
            )
        self._require_action_review_open(decision.approval_id, decision.run_id or "")
        self.connection.execute(
            f"INSERT INTO {_REVIEW_CONSUMPTIONS} (workspace_id, approval_id, "
            "effect_intent_id, broker_decision_id, nonce, requesting_session_id, "
            "broker_session_id, decision, trusted_presence_result, decided_at_us, "
            "verified_at_us) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                decision.approval_id,
                decision.effect_intent_id,
                decision.broker_decision_id,
                decision.nonce,
                decision.requesting_session_id,
                decision.broker_session_id,
                decision.decision,
                decision.trusted_presence_result,
                decided_us,
                verified_us,
            ),
        )

    def _record_broker_decision(self, decision: BrokerDecision) -> None:
        """Record what the native broker decided for one action approval (B1).

        The decision is taken whole from the broker: who decided (`decided_by`, the
        principal the broker attested), what, when, and its audit reference. Only the
        approval it answers is read from here, and the broker must have decided exactly
        the action that approval is bound to -- the same intent, the same request
        digest and the same target -- or nothing is recorded: Chat showed that action,
        and an edit to it needs a fresh approval.

        Where 0100's tables exist, an action approval is decided only by a decision
        carrying the whole signed payload and the verifier's `verified_at`: every field
        is compared with the registered challenge and the challenge is consumed, in this
        same transaction, before the decision is appended, so a mismatch or any later
        failure rolls back both. The minimal decision is for a pre-0100 schema alone.
        """
        stored = read_approval(
            self.connection,
            workspace_id=self.workspace_id,
            approval_id=decision.approval_id,
        )
        if stored is None or stored.effect_intent_id is None:
            raise StorageError(
                f"approval {decision.approval_id!r} is not an action approval in this "
                "workspace; the broker decides only an approval bound to an intent"
            )
        if (
            decision.effect_intent_id,
            decision.request_digest,
            decision.target_key,
        ) != (stored.effect_intent_id, stored.request_digest, stored.target_key):
            raise StorageError(
                f"the broker decided an action other than the one approval "
                f"{decision.approval_id!r} is bound to; an edit needs a fresh approval"
            )
        if _has_action_lifecycle(self.connection) and self._exists(
            f"SELECT 1 FROM {_ACTION_LIFECYCLE} "
            "WHERE workspace_id = ? AND approval_id = ?",
            (self.workspace_id, decision.approval_id),
        ):
            raise StorageError(
                f"approval {decision.approval_id!r} already has an action lifecycle "
                "fact; a later broker decision cannot reopen it"
            )
        if _has_action_review(self.connection):
            # Under 0100 every action decision answers a registered challenge; the
            # minimal shape is only for a schema that predates the challenge tables.
            if decision.nonce is None:
                raise StorageError(
                    f"approval {decision.approval_id!r}: this workspace requires a "
                    "complete attested decision that answers a registered review "
                    "challenge"
                )
            self._consume_action_review(decision, stored)
        elif decision.nonce is not None:
            raise StorageError(
                "this workspace predates 0100 and cannot consume an attested decision"
            )
        self._record_approval_decision(
            replace(
                stored,
                decision=decision.decision,
                decided_at=decision.decided_at,
                decided_by=decision.decided_by,
                audit_reference=decision.audit_reference,
                broker_decision_id=decision.broker_decision_id,
            )
        )
        if decision.decision == "rejected":
            self.settle_effect_not_issued(
                effect_intent_id=decision.effect_intent_id,
                effect_settlement_id=_derived_action_id(
                    "denied", decision.broker_decision_id
                ),
                settled_at_us=_instant_us(decision.decided_at),
                reason=_REASON_ACTION_DENIED,
                audit_ref=decision.audit_reference,
            )

    def issue_capability_grant(self, grant: CapabilityGrant) -> None:
        """Issue one capability to one run, backed by the policy in force right now.

        *Discovery is not authority*, and neither is a policy the run has already moved
        past. The grant must name the run's latest stored `PolicySnapshot` -- pinning a
        grant to a superseded revision would let a narrowing be walked back by quoting
        the decision it replaced -- and the accepted contract's own
        `validate_capability_grant` is what proves the capability is in that policy's
        `granted_capabilities` rather than only in its `discovered_capabilities`. Both
        answers are settled before a statement is issued, so a refused grant leaves the
        database exactly as it found it.
        """
        policy = _latest_policy_snapshot(
            self.connection, workspace_id=self.workspace_id, run_id=grant.run_id
        )
        if policy is None:
            raise StorageError(
                f"run {grant.run_id!r} has no pinned policy for a capability grant to "
                "be backed by"
            )
        if policy.snapshot.policy_snapshot_id != grant.policy_snapshot_id:
            raise StorageError(
                "a grant names the policy in force when it is issued; run "
                f"{grant.run_id!r} is pinned to "
                f"{policy.snapshot.policy_snapshot_id!r}, not "
                f"{grant.policy_snapshot_id!r}"
            )
        validate_capability_grant(
            grant,
            run_id=grant.run_id,
            workspace_id=self.workspace_id,
            policy=policy.snapshot,
        )
        document, digest, byte_length = _stored_document(grant.to_wire())
        self.connection.execute(
            "INSERT INTO omnivia_runtime_capability_grants "
            "(workspace_id, capability_grant_id, run_id, policy_snapshot_id, "
            "granted_at_us, grant_json, grant_digest, grant_byte_length) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                grant.capability_grant_id,
                grant.run_id,
                grant.policy_snapshot_id,
                _instant_us(grant.granted_at),
                document,
                digest,
                byte_length,
            ),
        )

    def declare_effect_intent(self, intent: EffectIntent) -> None:
        """Declare one effect before anything acts on it: the predeclaration.

        0023 refuses an intent unless its run is running, its attempt is open and
        its grant was issued to the same run. Whether that grant grants this
        capability is the contract validator's, checked here against the stored
        grant before the statement is issued. An action intent's resolved target lands
        in 0092's table in the same transaction.

        This is the generic declaration path, and it declares the intent
        `externally_dispatched`: it takes no settlement path argument, so a caller
        cannot choose the Core-local path here. The one declared, closed alternative
        is :meth:`declare_local_effect_intent`, which only Core-internal local-effect
        composition and its tests use.
        """
        self._declare_effect_intent(intent, settlement_path=EXTERNALLY_DISPATCHED)

    def declare_local_effect_intent(self, intent: EffectIntent) -> None:
        """Declare one intent on the `local_same_database` settlement path.

        Core-internal: the effect is a write in this same Core database, so nothing is
        dispatched and no dispatch-audit row exists or is fabricated for it. The
        durable path declaration is the explicit successor control for 0101's issue
        guard on this path (0102). A workspace that predates 0102 records no path and
        cannot declare a local one, and the path is confined to the closed effect-kind
        allowlist: any other kind is refused here, so an external effect can never be
        mis-declared local to bypass the dispatch audit.
        """
        if intent.effect_kind not in LOCAL_EFFECT_KINDS:
            raise StorageError(
                "the local_same_database settlement path is confined to the "
                f"allowlisted effect kinds {sorted(LOCAL_EFFECT_KINDS)}"
            )
        self._declare_effect_intent(intent, settlement_path=LOCAL_SAME_DATABASE)

    def _declare_effect_intent(
        self, intent: EffectIntent, *, settlement_path: str
    ) -> None:
        """The one declaration statement, for the one path the caller is entitled to."""
        if settlement_path not in SETTLEMENT_PATHS:
            raise StorageError(f"an unknown effect settlement path {settlement_path!r}")
        grant = read_capability_grant(
            self.connection,
            workspace_id=self.workspace_id,
            capability_grant_id=intent.capability_grant_id,
        )
        validate_effect_intent(
            intent,
            run_id=intent.run_id,
            workspace_id=self.workspace_id,
            grants=() if grant is None else (grant.grant,),
        )
        if intent.target_key is not None and not _declares_intent_targets(
            self.connection
        ):
            raise StorageError(
                "this workspace predates 0092 and stores no intent target; an action "
                "intent is declared only once it can be stored whole"
            )
        stores_path = _declares_intent_settlement_path(self.connection)
        if not stores_path and settlement_path != EXTERNALLY_DISPATCHED:
            raise StorageError(
                "this workspace predates 0102 and records no settlement path; a "
                "local effect cannot be declared here"
            )
        columns = (
            "workspace_id, effect_intent_id, run_id, run_step_id, attempt_id, "
            "capability_id, capability_grant_id, effect_kind, idempotency_key, "
            "request_digest, declared_at_us"
        )
        values: tuple[object, ...] = (
            self.workspace_id,
            intent.effect_intent_id,
            intent.run_id,
            intent.run_step_id,
            intent.attempt_id,
            intent.capability_id,
            intent.capability_grant_id,
            intent.effect_kind,
            intent.idempotency_key,
            intent.request_digest,
            _instant_us(intent.declared_at),
        )
        if stores_path:
            columns += f", {_SETTLEMENT_PATH_COLUMN}"
            values += (settlement_path,)
        self.connection.execute(
            f"INSERT INTO {_SETTLEMENT_PATHS_TABLE} ({columns}) "
            f"VALUES ({', '.join('?' for _ in values)})",
            values,
        )
        if intent.target_key is not None:
            self.connection.execute(
                f"INSERT INTO {_INTENT_TARGETS} "
                "(workspace_id, effect_intent_id, target_key) VALUES (?, ?, ?)",
                (self.workspace_id, intent.effect_intent_id, intent.target_key),
            )

    def _issue_effect(
        self,
        *,
        effect_intent_id: str,
        effect_settlement_id: str,
        issued_at_us: int,
        audit_ref: str,
    ) -> None:
        """Mark one predeclared intent issued, by appending its `unknown` settlement.

        The compare-and-set from predeclared to issued: one statement that appends
        only while the intent carries no settlement and no receipt, so an intent is
        issued at most once and never after it was settled as not issued.

        Private, because nothing may be dispatched until the transaction this lands
        in has committed: the standalone :func:`issue_effect` is the only public issue
        path, and :func:`record_local_effect` the only other caller.

        Every issue also passes the stop gate here: the attempt must still be open,
        the run running, and no stop request unsettled. A stop that settled with no
        obligations must not be followed by an effect issued under the run it
        stopped.
        """
        # Local import: runtime_stop imports this module.
        from omnivia_core_runtime.storage.runtime_stop import (
            read_unsettled_stop_request,
        )

        intent = read_effect_intent(
            self.connection,
            workspace_id=self.workspace_id,
            effect_intent_id=effect_intent_id,
        )
        if intent is None:
            raise StorageError(
                f"effect intent {effect_intent_id!r} is not declared in this workspace"
            )
        if _has_action_lifecycle(self.connection):
            action = self.connection.execute(
                "SELECT a.approval_id, a.expires_at_us, d.decision, l.lifecycle_kind "
                "FROM omnivia_runtime_approval_intents b "
                "JOIN omnivia_runtime_approvals a "
                "ON a.workspace_id = b.workspace_id AND a.approval_id = b.approval_id "
                "LEFT JOIN omnivia_runtime_approval_decisions d "
                "ON d.workspace_id = b.workspace_id AND d.approval_id = b.approval_id "
                f"LEFT JOIN {_ACTION_LIFECYCLE} l "
                "ON l.workspace_id = b.workspace_id AND l.approval_id = b.approval_id "
                "WHERE b.workspace_id = ? AND b.effect_intent_id = ?",
                (self.workspace_id, effect_intent_id),
            ).fetchone()
            if action is not None:
                if action[2] != "approved":
                    raise StorageError(
                        f"action approval {action[0]!r} is not approved; its effect "
                        "cannot be issued"
                    )
                if action[1] is None or int(action[1]) <= issued_at_us:
                    raise StorageError(
                        f"action approval {action[0]!r} has expired; its effect cannot "
                        "be issued"
                    )
                if action[3] is not None:
                    raise StorageError(
                        f"action approval {action[0]!r} has lifecycle "
                        f"{action[3]!r}; its effect cannot be issued"
                    )
        if self._exists(
            "SELECT 1 FROM omnivia_runtime_attempt_outcomes "
            "WHERE workspace_id = ? AND attempt_id = ?",
            (self.workspace_id, intent.attempt_id),
        ):
            raise StorageError(
                f"attempt {intent.attempt_id!r} is closed; an effect is issued only "
                "while its attempt is open"
            )
        status = self.connection.execute(
            "SELECT run_status FROM omnivia_runtime_events "
            "WHERE workspace_id = ? AND run_id = ? ORDER BY sequence DESC LIMIT 1",
            (self.workspace_id, intent.run_id),
        ).fetchone()
        if status is None or status[0] != RUN_STATUS_RUNNING:
            raise StorageError(
                f"run {intent.run_id!r} is not running; an effect is issued only "
                "while its run is"
            )
        if (
            read_unsettled_stop_request(
                self.connection, workspace_id=self.workspace_id, run_id=intent.run_id
            )
            is not None
        ):
            raise StorageError(
                f"run {intent.run_id!r} has an unsettled stop request; nothing is "
                "issued under a stop"
            )
        self._append_first_settlement(
            effect_intent_id=effect_intent_id,
            effect_settlement_id=effect_settlement_id,
            outcome=EFFECT_OUTCOME_UNKNOWN,
            settled_at_us=issued_at_us,
            reason=_REASON_EFFECT_ISSUED,
            audit_ref=audit_ref,
        )

    def settle_effect_not_issued(
        self,
        *,
        effect_intent_id: str,
        effect_settlement_id: str,
        settled_at_us: int,
        reason: str,
        audit_ref: str,
    ) -> None:
        """Settle one intent that was never issued as `not_committed` (declined or expired).

        The same compare-and-set as :meth:`_issue_effect`, so it is refused once the
        intent was issued (that would be a second, unlinked settlement) and refused
        over a retained receipt.
        """
        self._append_first_settlement(
            effect_intent_id=effect_intent_id,
            effect_settlement_id=effect_settlement_id,
            outcome=EFFECT_OUTCOME_NOT_COMMITTED,
            settled_at_us=settled_at_us,
            reason=reason,
            audit_ref=audit_ref,
        )

    def retain_effect_receipt(self, receipt: EffectReceipt) -> None:
        """Retain the one observation of an issued effect.

        Refused unless the intent was issued (it carries an `unknown` settlement),
        and refused when the intent already has a receipt: one receipt per intent.
        """
        intent = read_effect_intent(
            self.connection,
            workspace_id=self.workspace_id,
            effect_intent_id=receipt.effect_intent_id,
        )
        validate_effect_receipt(
            receipt,
            run_id=receipt.run_id,
            workspace_id=self.workspace_id,
            intents=() if intent is None else (intent,),
        )
        facts = (self.workspace_id, receipt.effect_intent_id)
        if not self._exists(
            "SELECT 1 FROM omnivia_runtime_effect_settlements WHERE workspace_id = ? "
            "AND effect_intent_id = ? AND outcome = 'unknown'",
            facts,
        ):
            raise StorageError(
                f"effect intent {receipt.effect_intent_id!r} was never issued; a "
                "receipt is retained only for an issued effect"
            )
        if self._exists(
            "SELECT 1 FROM omnivia_runtime_effect_receipts "
            "WHERE workspace_id = ? AND effect_intent_id = ?",
            facts,
        ):
            raise StorageError(
                f"effect intent {receipt.effect_intent_id!r} already has a receipt; "
                "an intent retains one receipt"
            )
        reference: tuple[str | None, str | None, int | None] = (None, None, None)
        if receipt.external_reference is not None:
            reference = _stored_document(receipt.external_reference.to_wire())
        self.connection.execute(
            "INSERT INTO omnivia_runtime_effect_receipts "
            "(workspace_id, effect_receipt_id, run_id, effect_intent_id, "
            "observed_at_us, response_digest, external_reference_json, "
            "external_reference_digest, external_reference_byte_length) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                receipt.effect_receipt_id,
                receipt.run_id,
                receipt.effect_intent_id,
                _instant_us(receipt.observed_at),
                receipt.response_digest,
                *reference,
            ),
        )

    def link_effect_applied(
        self,
        *,
        effect_intent_id: str,
        effect_settlement_id: str,
        effect_reconciliation_id: str,
        reconciled_at_us: int,
        reconciled_by: str,
        audit_ref: str,
    ) -> None:
        """Settle one issued effect `committed` from its retained receipt, via 0024.

        The receipt is read, never supplied, and so is the source: the intent's
        current head, which must be its one unresolved `unknown` settlement. A
        branched, settled or never-issued intent is refused, and so is an issued
        one with no receipt -- it stays `unknown`.
        """
        intent = read_effect_intent(
            self.connection,
            workspace_id=self.workspace_id,
            effect_intent_id=effect_intent_id,
        )
        if intent is None:
            raise StorageError(
                f"effect intent {effect_intent_id!r} is not declared in this workspace"
            )
        head = read_effect_head(
            self.connection,
            workspace_id=self.workspace_id,
            effect_intent_id=effect_intent_id,
        )
        # The head reader names an `unknown` outcome only for a single, unresolved end.
        if head.outcome != EFFECT_OUTCOME_UNKNOWN:
            raise StorageError(
                f"effect intent {effect_intent_id!r} reads {head.resolution} "
                f"({head.outcome}); only an issued, unresolved effect is linked APPLIED"
            )
        receipts = self.connection.execute(
            "SELECT effect_receipt_id FROM omnivia_runtime_effect_receipts "
            "WHERE workspace_id = ? AND effect_intent_id = ?",
            (self.workspace_id, effect_intent_id),
        ).fetchall()
        if len(receipts) != 1:
            raise StorageError(
                f"effect intent {effect_intent_id!r} retains {len(receipts)} receipts; "
                "committed is reached only from exactly one, and without one it "
                "stays unknown"
            )
        receipt_id = str(receipts[0][0])
        self.connection.execute(
            "INSERT INTO omnivia_runtime_effect_settlements "
            "(workspace_id, effect_settlement_id, run_id, effect_intent_id, outcome, "
            "effect_receipt_id, settled_at_us, reason, audit_ref) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                effect_settlement_id,
                intent.run_id,
                effect_intent_id,
                EFFECT_OUTCOME_COMMITTED,
                receipt_id,
                reconciled_at_us,
                _REASON_RECEIPT_OBSERVED,
                audit_ref,
            ),
        )
        self.connection.execute(
            "INSERT INTO omnivia_runtime_effect_reconciliations "
            "(workspace_id, effect_reconciliation_id, run_id, effect_intent_id, "
            "source_effect_settlement_id, outcome, effect_receipt_id, "
            "resulting_effect_settlement_id, reconciled_at_us, reconciled_by, "
            "audit_ref) VALUES (?, ?, ?, ?, ?, 'APPLIED', ?, ?, ?, ?, ?)",
            (
                self.workspace_id,
                effect_reconciliation_id,
                intent.run_id,
                effect_intent_id,
                head.effect_settlement_id,
                receipt_id,
                effect_settlement_id,
                reconciled_at_us,
                reconciled_by,
                audit_ref,
            ),
        )

    def _append_first_settlement(
        self,
        *,
        effect_intent_id: str,
        effect_settlement_id: str,
        outcome: str,
        settled_at_us: int,
        reason: str,
        audit_ref: str,
    ) -> None:
        """Append an intent's first settlement, only while it has none and no receipt."""
        cursor = self.connection.execute(
            "INSERT INTO omnivia_runtime_effect_settlements "
            "(workspace_id, effect_settlement_id, run_id, effect_intent_id, outcome, "
            "effect_receipt_id, settled_at_us, reason, audit_ref) "
            "SELECT i.workspace_id, ?, i.run_id, i.effect_intent_id, ?, NULL, ?, ?, ? "
            "FROM omnivia_runtime_effect_intents i "
            "WHERE i.workspace_id = ? AND i.effect_intent_id = ? "
            "AND NOT EXISTS (SELECT 1 FROM omnivia_runtime_effect_settlements s "
            "WHERE s.workspace_id = i.workspace_id "
            "AND s.effect_intent_id = i.effect_intent_id) "
            "AND NOT EXISTS (SELECT 1 FROM omnivia_runtime_effect_receipts r "
            "WHERE r.workspace_id = i.workspace_id "
            "AND r.effect_intent_id = i.effect_intent_id)",
            (
                effect_settlement_id,
                outcome,
                settled_at_us,
                reason,
                audit_ref,
                self.workspace_id,
                effect_intent_id,
            ),
        )
        if cursor.rowcount == 1:
            return
        if (
            read_effect_intent(
                self.connection,
                workspace_id=self.workspace_id,
                effect_intent_id=effect_intent_id,
            )
            is None
        ):
            raise StorageError(
                f"effect intent {effect_intent_id!r} is not declared in this workspace"
            )
        raise StorageError(
            f"effect intent {effect_intent_id!r} already carries a settlement or a "
            f"receipt; it cannot be settled {outcome!r} as its first answer -- an "
            "intent is issued, or settled as never issued, at most once"
        )

    def _exists(self, query: str, parameters: tuple[object, ...]) -> bool:
        return self.connection.execute(query, parameters).fetchone() is not None

    def _append_approval_comment(self, approval: Approval) -> None:
        """The one comment fact an approval carries, when it carries one.

        A row of its own rather than a column on either half, because the accepted
        contract lets a *pending* approval carry a comment and lets a decision add one
        later, and a column on either half would need an UPDATE to represent the second
        of those. There is one authoritative copy and 0022's primary key refuses a
        replacement.
        """
        if approval.comment is None:
            return
        self.connection.execute(
            "INSERT INTO omnivia_runtime_approval_comments "
            "(workspace_id, approval_id, comment) VALUES (?, ?, ?)",
            (self.workspace_id, approval.approval_id, approval.comment),
        )

    def _next_sequence(self, query: str, parameters: tuple[object, ...]) -> int:
        row = self.connection.execute(query, parameters).fetchone()
        if row is None:  # pragma: no cover - an aggregate always returns one row
            raise StorageError("a sequence allocation returned no row")
        return int(row[0])


def transaction_local_writer(
    connection: sqlite3.Connection, *, workspace_id: str
) -> RuntimeWriter:
    """The runtime writes, for a caller that already holds a fenced transaction.

    The narrow companion to :func:`runtime_writer`, and the only other way to obtain
    a writer. `runtime_writer` opens the fence itself, which is right for a caller
    that has no transaction; a caller that already runs inside one -- RT-104's
    command seam, which settles a mutation's audit, claim and outcome around this --
    cannot use it, because `BEGIN IMMEDIATE` does not nest.

    This weakens no fencing. It opens no transaction and validates no authority, so
    everything it issues is issued into whatever transaction the caller opened and is
    covered by that transaction's entry and pre-commit validation. Calling it outside
    one is not a way past the guard: the persisted triggers refuse an unguarded
    insert on every runtime table regardless of which Python object issued it.
    """
    return RuntimeWriter(connection, workspace_id)


@contextmanager
def runtime_writer(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
) -> Iterator[RuntimeWriter]:
    """One fenced transaction, and the runtime writes that may be issued into it.

    The composition seam RT-104 needs and RT-102 does not use for anything more than
    single writes. A caller holding the writer may also issue its own statements on the
    same connection -- the claim settlement, the command's audit event -- and all of
    them commit or roll back as one, under authority validated on entry and again
    immediately before commit.

    Storage only. This opens a transaction and lends out the writes; it decides no
    command, settles no claim and knows no `ResolveWait`.
    """
    with fenced_transaction(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ):
        yield transaction_local_writer(connection, workspace_id=workspace_id)


def admit_run(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    admission: RunAdmission,
) -> None:
    """Record one canonical run and open its event stream, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.admit_run(admission)


def append_run_step(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_id: str,
    run_step_id: str,
    ordinal: int,
    step_kind: str,
    created_at_us: int,
    status: str = "pending",
) -> None:
    """Record one step of a run and its first status, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_run_step(
            run_id=run_id,
            run_step_id=run_step_id,
            ordinal=ordinal,
            step_kind=step_kind,
            created_at_us=created_at_us,
            status=status,
        )


def record_step_status(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_step_id: str,
    status: str,
    observed_at_us: int,
) -> int:
    """Append one entry to a step's status history, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        return writer.record_step_status(
            run_step_id=run_step_id, status=status, observed_at_us=observed_at_us
        )


def start_attempt(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    attempt_id: str,
    run_id: str,
    run_step_id: str,
    attempt_number: int,
    started_at_us: int,
) -> None:
    """Record that one execution of one step started, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.start_attempt(
            attempt_id=attempt_id,
            run_id=run_id,
            run_step_id=run_step_id,
            attempt_number=attempt_number,
            started_at_us=started_at_us,
        )


def finish_attempt(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    attempt_id: str,
    status: str,
    finished_at_us: int,
    failure: ApiError | None = None,
) -> None:
    """Terminalize one attempt, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.finish_attempt(
            attempt_id=attempt_id,
            status=status,
            finished_at_us=finished_at_us,
            failure=failure,
        )


def open_wait(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    wait_id: str,
    run_id: str,
    run_step_id: str,
    kind: str,
    created_at_us: int,
    resume_digest: str,
    expires_at_us: int | None = None,
) -> None:
    """Record one durable suspension of a run, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.open_wait(
            wait_id=wait_id,
            run_id=run_id,
            run_step_id=run_step_id,
            kind=kind,
            created_at_us=created_at_us,
            resume_digest=resume_digest,
            expires_at_us=expires_at_us,
        )


def close_wait(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    wait_id: str,
    status: str,
    resolved_at_us: int,
    resolution_reason: str,
    approval_id: str | None = None,
) -> None:
    """Record that one wait stopped being pending, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.close_wait(
            wait_id=wait_id,
            status=status,
            resolved_at_us=resolved_at_us,
            resolution_reason=resolution_reason,
            approval_id=approval_id,
        )


def append_run_event(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    run_id: str,
    runtime_event_id: str,
    occurred_at_us: int,
    event_kind: str,
    run_status: str,
    run_step_id: str | None = None,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> int:
    """Append one entry to a run's event stream, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        return writer.append_run_event(
            run_id=run_id,
            runtime_event_id=runtime_event_id,
            occurred_at_us=occurred_at_us,
            event_kind=event_kind,
            run_status=run_status,
            run_step_id=run_step_id,
            message=message,
            details=details,
        )


def append_artifact(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    artifact_id: str,
    run_id: str,
    artifact_kind: str,
    media_type: str,
    content_checksum: str,
    content_length_bytes: int,
    produced_at_us: int,
    run_step_id: str | None = None,
) -> None:
    """Record one content-addressed output a run produced, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_artifact(
            artifact_id=artifact_id,
            run_id=run_id,
            run_step_id=run_step_id,
            artifact_kind=artifact_kind,
            media_type=media_type,
            content_checksum=content_checksum,
            content_length_bytes=content_length_bytes,
            produced_at_us=produced_at_us,
        )


def append_evidence_item(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    evidence_item_id: str,
    run_id: str,
    evidence_kind: str,
    source: ExternalReference,
    content_checksum: str,
    captured_at_us: int,
    authoritative: bool,
    retained: bool,
    run_step_id: str | None = None,
    artifact_id: str | None = None,
) -> None:
    """Record one piece of evidence a run captured, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_evidence_item(
            evidence_item_id=evidence_item_id,
            run_id=run_id,
            run_step_id=run_step_id,
            evidence_kind=evidence_kind,
            source=source,
            content_checksum=content_checksum,
            artifact_id=artifact_id,
            captured_at_us=captured_at_us,
            authoritative=authoritative,
            retained=retained,
        )


def append_cleanup_receipt(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    cleanup_receipt_id: str,
    run_id: str,
    resource_kind: str,
    outcome: str,
    reason: str,
    performed_at_us: int,
    audit_reference: str,
) -> None:
    """Record that cleanup was attempted for one run, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_cleanup_receipt(
            cleanup_receipt_id=cleanup_receipt_id,
            run_id=run_id,
            resource_kind=resource_kind,
            outcome=outcome,
            reason=reason,
            performed_at_us=performed_at_us,
            audit_reference=audit_reference,
        )


def append_policy_snapshot(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    snapshot: PolicySnapshot,
) -> None:
    """Record one accepted policy decision, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_policy_snapshot(snapshot)


def append_budget_snapshot(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    snapshot: BudgetSnapshot,
) -> None:
    """Record one accepted budget decision, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.append_budget_snapshot(snapshot)


def request_approval(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    approval: Approval,
) -> None:
    """Record one approval request, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.request_approval(approval)


@dataclass(frozen=True, slots=True)
class BrokerDecision:
    """What the native broker attests it decided for one action approval (B1).

    The broker owns an action's permission prompt and its decision; this is the
    decision as Core receives it, after the broker's attestation was verified. It names
    the exact action decided -- intent, request digest, resolved target -- so Core can
    refuse a decision about anything other than what the approval is bound to.
    """

    broker_decision_id: str
    approval_id: str
    effect_intent_id: str
    request_digest: str
    target_key: str
    decision: str
    decided_by: str
    decided_at: str
    audit_reference: str
    # The rest of the verified signed payload plus `verified_at`. A decision answering a
    # registered review challenge carries all of it; one that carries none is the older
    # minimal shape, accepted only on a schema that predates 0100.
    target_revision: str | None = None
    effect_fingerprint: str | None = None
    workspace_id: str | None = None
    run_id: str | None = None
    attempt_id: str | None = None
    destination_id: str | None = None
    requesting_session_id: str | None = None
    broker_session_id: str | None = None
    nonce: str | None = None
    trusted_presence_result: str | None = None
    #: The instant the verifier ran (UTC `Z`). Not signed and not compared with the
    #: challenge; it is the trusted record-time fact that the approval was unexpired.
    verified_at: str | None = None
    team_id: str | None = None
    broker_bundle_id: str | None = None
    broker_generation: str | None = None
    protocol: str | None = None
    algorithm: str | None = None

    def __post_init__(self) -> None:
        carried = [getattr(self, name) is not None for name in _ATTESTED_FIELDS]
        if any(carried) and not all(carried):
            raise StorageError(
                "an attested broker decision carries every payload field"
            )


_ATTESTED_FIELDS: Final = (
    "target_revision",
    "effect_fingerprint",
    "workspace_id",
    "run_id",
    "attempt_id",
    "destination_id",
    "requesting_session_id",
    "broker_session_id",
    "nonce",
    "trusted_presence_result",
    "verified_at",
    "team_id",
    "broker_bundle_id",
    "broker_generation",
    "protocol",
    "algorithm",
)


@dataclass(frozen=True, slots=True)
class BrokerActionReviewChallenge:
    """The closed review challenge Core registers before the native broker is asked.

    Every field is a Core-owned fact fixed here and compared exactly with the signed
    response: the approval and the intent, digest and target it is bound to, the
    target revision and effect fingerprint the broker will show, the run and attempt,
    the destination, the two sessions, the nonce and the frozen broker identity.
    ``target_revision`` and ``effect_fingerprint`` are their own facts, not aliases of
    the digest or the target. ``registered_at`` is an RFC 3339 UTC instant.
    """

    approval_id: str
    effect_intent_id: str
    request_digest: str
    target_key: str
    target_revision: str
    effect_fingerprint: str
    run_id: str
    attempt_id: str
    destination_id: str
    requesting_session_id: str
    broker_session_id: str
    nonce: str
    team_id: str
    broker_bundle_id: str
    broker_generation: str
    registered_at: str
    protocol: str = _REVIEW_PROTOCOL
    algorithm: str = _REVIEW_ALGORITHM

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            if not isinstance(value, str) or not value:
                raise StorageError(f"{item.name}: non-empty string required")


class BrokerDecisionVerifier(Protocol):
    """Turns one broker attestation into the decision it attests, or raises.

    The seam the B1-0 gate fills: whatever proves an attestation came from the
    qualified native broker (its signing identity and entitlement) lives behind it. A
    production adapter exists (`BrokerActionReviewVerifier`) but is deliberately
    unwired and default-off, so no broker decision is recorded in production until a
    later, explicitly approved step wires it in.
    """

    def verify(self, attestation: bytes) -> BrokerDecision: ...


def register_broker_action_review_challenge(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    challenge: BrokerActionReviewChallenge,
) -> None:
    """Register one action approval's review challenge, in its own fenced transaction.

    Validated against the approval, intent, run and attempt Core already stored, and
    immutable from then on. Nothing is registered unless every check passes.
    """
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.register_action_review_challenge(challenge)


def record_broker_decision(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    attestation: bytes,
    verifier: BrokerDecisionVerifier,
) -> None:
    """Verify one broker attestation and record its decision, in its own transaction.

    The only path an action approval is decided by. Verification comes first and
    writes nothing; a verifier that raises, or answers with anything but a
    `BrokerDecision`, records nothing at all.
    """
    decision = verifier.verify(attestation)
    if type(decision) is not BrokerDecision:
        raise StorageError("a broker verifier answers with a BrokerDecision or raises")
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer._record_broker_decision(decision)


def record_approval_decision(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    approval: Approval,
) -> None:
    """Record the one decision an approval receives, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.record_approval_decision(approval)


def issue_capability_grant(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    grant: CapabilityGrant,
) -> None:
    """Issue one policy-backed capability grant, in its own fenced transaction."""
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.issue_capability_grant(grant)


def declare_local_effect_intent(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    intent: EffectIntent,
) -> None:
    """Declare one Core-local effect intent, in its own fenced transaction.

    Core-internal, and deliberately separate from the generic declaration path: this
    is the only seam that writes the `local_same_database` settlement path. It exists
    for the Core-local writer's composition and its tests; no route, command, renderer
    or proposal calls it, and nothing here activates the path.
    """
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer.declare_local_effect_intent(intent)


def issue_effect(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    effect_intent_id: str,
    effect_settlement_id: str,
    issued_at_us: int,
    audit_ref: str,
) -> None:
    """Issue one intent in its own fenced transaction, committed before this returns.

    The dispatch path. A caller still inside a transaction is refused rather than
    joined: an `unknown` that could still roll back is not a record that anything
    was issued, and an effect dispatched on it would be one nobody can reconcile.

    A `local_same_database` intent is refused here. It is issued only by the
    local-effect writer, in the same fenced transaction as the local write, its
    receipt and its APPLIED link; issuing it alone would expose an `unknown` the
    local path promises never to expose.
    """
    if connection.in_transaction:
        raise StorageError(
            "an effect is issued only in its own transaction; commit the caller's "
            "transaction first, then issue, then dispatch"
        )
    if (
        read_effect_intent_settlement_path(
            connection,
            workspace_id=workspace_id,
            effect_intent_id=effect_intent_id,
        )
        == LOCAL_SAME_DATABASE
    ):
        raise StorageError(
            "a local_same_database effect is issued only by the local-effect writer, "
            "in the same transaction as its local write"
        )
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        writer._issue_effect(
            effect_intent_id=effect_intent_id,
            effect_settlement_id=effect_settlement_id,
            issued_at_us=issued_at_us,
            audit_ref=audit_ref,
        )


def record_local_effect(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    receipt: EffectReceipt,
    issue_settlement_id: str,
    effect_settlement_id: str,
    effect_reconciliation_id: str,
    applied_at_us: int,
    reconciled_by: str,
    audit_ref: str,
    before_issue: Callable[[sqlite3.Connection], None] | None = None,
    local_write: Callable[[sqlite3.Connection], None] | None = None,
) -> None:
    """Issue, write the local fact, retain the receipt and link APPLIED in one transaction.

    For an effect whose write lands in this same Core database: nothing is
    dispatched, so the `unknown` it is issued as is never visible on its own --
    every fact commits together or none does. The intent is the receipt's, and it
    must be declared on the `local_same_database` settlement path: an externally
    dispatched intent is settled only through the governed dispatch path.

    `before_issue` runs inside the fenced transaction and before the issue fact, so a
    composition's approval, digest, freshness, revocation and stop rechecks happen
    under the write lock rather than beside it. `local_write` then runs after the
    issue fact and before the receipt, which is the one ordering ADR-056 section 6
    names for the local write. A callback that raises rolls the whole transaction
    back. Neither callback is a second transaction or a second settlement path; they
    are the two gaps the local composite had left for the local write and its
    rechecks.

    For an allowlisted local kind (`task.create`) both callbacks are required and the
    intent must also carry its 0092 approval binding: 0103 refuses the first `unknown`
    settlement of an unbound local intent at the schema, and this seam refuses it here
    before the transaction so the reason is visible. 0103's inverse guard likewise
    refuses a `committed` `task.create` without its task row and receipt, so a caller
    cannot use this composite for the allowlisted kind without writing the effect the
    settlement claims.
    """
    settlement_path = read_effect_intent_settlement_path(
        connection,
        workspace_id=workspace_id,
        effect_intent_id=receipt.effect_intent_id,
    )
    if settlement_path != LOCAL_SAME_DATABASE:
        raise StorageError(
            "an externally_dispatched effect intent is never settled by the "
            "local-effect writer; it is issued and dispatched through the governed "
            "dispatch path"
        )
    intent = read_effect_intent(
        connection,
        workspace_id=workspace_id,
        effect_intent_id=receipt.effect_intent_id,
    )
    if intent is None or intent.effect_kind not in LOCAL_EFFECT_KINDS:
        raise StorageError(
            "the local_same_database settlement path is confined to the allowlisted "
            f"effect kinds {sorted(LOCAL_EFFECT_KINDS)}"
        )
    if intent.effect_kind in LOCAL_EFFECT_KINDS:
        if before_issue is None or local_write is None:
            raise StorageError(
                "an allowlisted local effect requires its issue recheck and local "
                "write callbacks; the local composite does not write the effect itself"
            )
        if (
            connection.execute(
                "SELECT 1 FROM omnivia_runtime_approval_intents "
                "WHERE workspace_id = ? AND effect_intent_id = ?",
                (workspace_id, receipt.effect_intent_id),
            ).fetchone()
            is None
        ):
            raise StorageError(
                "an allowlisted local effect requires its approval binding; a local "
                "task.create is issued only for an approved governed action"
            )
    if _has_dispatch_audit(connection) and connection.execute(
        f"SELECT 1 FROM {_DISPATCH_AUDIT} WHERE workspace_id = ? "
        "AND effect_intent_id = ?",
        (workspace_id, receipt.effect_intent_id),
    ).fetchone():
        raise StorageError(
            "a local_same_database effect intent carries a dispatch audit; the two "
            "settlement paths are mutually exclusive"
        )
    with runtime_writer(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
    ) as writer:
        if before_issue is not None:
            before_issue(connection)
        writer._issue_effect(
            effect_intent_id=receipt.effect_intent_id,
            effect_settlement_id=issue_settlement_id,
            issued_at_us=applied_at_us,
            audit_ref=audit_ref,
        )
        if local_write is not None:
            local_write(connection)
        writer.retain_effect_receipt(receipt)
        writer.link_effect_applied(
            effect_intent_id=receipt.effect_intent_id,
            effect_settlement_id=effect_settlement_id,
            effect_reconciliation_id=effect_reconciliation_id,
            reconciled_at_us=applied_at_us,
            reconciled_by=reconciled_by,
            audit_ref=audit_ref,
        )


# --- reads --------------------------------------------------------------------


def read_run_id_by_logical_key(
    connection: sqlite3.Connection, *, workspace_id: str, logical_key: str
) -> str | None:
    """The run this logical key already names, when one exists.

    This is what makes a replay provable rather than assumed: equal keys are one
    run replayed, not two runs. It answers "which run" and nothing else -- whether
    a command is a replay, a conflict or a distinct request is decided by the
    existing scoped claim relations, which this module neither duplicates nor
    second-guesses.
    """
    row = connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs "
        "WHERE workspace_id = ? AND logical_key = ?",
        (workspace_id, logical_key),
    ).fetchone()
    return None if row is None else str(row[0])


def read_run_id_by_job(
    connection: sqlite3.Connection, *, workspace_id: str, job_id: str
) -> str | None:
    """The canonical run this durable job carries, when it carries one."""
    row = connection.execute(
        "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? AND job_id = ?",
        (workspace_id, job_id),
    ).fetchone()
    return None if row is None else str(row[0])


def read_run_sequence(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> int:
    """The sequence this run's stream is at, or `-1` when it holds no event yet.

    The aggregate version an optimistic command states its expectation against, and
    the number :meth:`RuntimeWriter.append_run_event` allocates its successor from --
    one statement serving both, because a check that read the stream differently from
    the allocation could pass on a number the trigger would then reject.

    `-1` is the empty stream, which is the same value the migration's own contiguity
    trigger starts from. A run always opens its stream at sequence zero in the same
    statement pair that records the run, so `-1` here means this workspace holds no
    such run rather than a run whose history is missing.
    """
    row = connection.execute(
        "SELECT COALESCE(MAX(sequence), -1) FROM omnivia_runtime_events "
        "WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    if row is None:  # pragma: no cover - an aggregate always returns one row
        raise StorageError("a run sequence read returned no row")
    return int(row[0])


def read_run_events(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    run_id: str,
    start_sequence: int = 0,
    limit: int | None = None,
) -> tuple[RuntimeEvent, ...]:
    """One run's event stream, in ascending sequence.

    Sequence order is the replay order. It is a total order over the stream that no
    two entries can share, which a timestamp is not: two events recorded in the same
    microsecond would otherwise be returned in whatever order the page came back in.
    """
    rows = connection.execute(
        "SELECT sequence, runtime_event_id, occurred_at_us, event_kind, run_status, "
        "run_step_id, message, details_json, details_digest, details_byte_length "
        "FROM omnivia_runtime_events "
        "WHERE workspace_id = ? AND run_id = ? AND sequence >= ? "
        "ORDER BY sequence LIMIT ?",
        (workspace_id, run_id, start_sequence, -1 if limit is None else limit),
    ).fetchall()
    return tuple(
        RuntimeEvent(
            workspace_id=workspace_id,
            runtime_event_id=str(row[1]),
            run_id=run_id,
            sequence=int(row[0]),
            occurred_at=_timestamp(int(row[2])),
            event_kind=str(row[3]),
            run_status=str(row[4]),
            run_step_id=None if row[5] is None else str(row[5]),
            message=None if row[6] is None else str(row[6]),
            details=(
                None
                if row[7] is None
                else _verified_document(row[7], row[8], row[9], "runtime event detail")
            ),
        )
        for row in rows
    )


def read_run_waits(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[Wait, ...]:
    """Every wait this run has entered, in creation order then identifier order."""
    rows = connection.execute(
        "SELECT w.wait_id, w.run_step_id, w.kind, w.created_at_us, w.expires_at_us, "
        "w.resume_digest, r.status, r.resolved_at_us, r.resolution_reason, "
        "r.approval_id FROM omnivia_runtime_waits w "
        "LEFT JOIN omnivia_runtime_wait_resolutions r "
        "ON r.workspace_id = w.workspace_id AND r.wait_id = w.wait_id "
        "WHERE w.workspace_id = ? AND w.run_id = ? "
        "ORDER BY w.created_at_us, w.wait_id",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(
        Wait(
            workspace_id=workspace_id,
            wait_id=str(row[0]),
            run_id=run_id,
            run_step_id=str(row[1]),
            kind=str(row[2]),
            status=WAIT_STATUS_PENDING if row[6] is None else str(row[6]),
            created_at=_timestamp(int(row[3])),
            expires_at=None if row[4] is None else _timestamp(int(row[4])),
            resolved_at=None if row[7] is None else _timestamp(int(row[7])),
            resolution_reason=None if row[8] is None else str(row[8]),
            approval_id=None if row[9] is None else str(row[9]),
            resume_digest=str(row[5]),
        )
        for row in rows
    )


def read_run_artifacts(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[Artifact, ...]:
    """Every artifact this run produced, in production order then identifier order."""
    rows = connection.execute(
        "SELECT artifact_id, run_step_id, artifact_kind, media_type, "
        "content_checksum, content_length_bytes, produced_at_us "
        "FROM omnivia_runtime_artifacts "
        "WHERE workspace_id = ? AND run_id = ? "
        "ORDER BY produced_at_us, artifact_id",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(
        Artifact(
            workspace_id=workspace_id,
            artifact_id=str(row[0]),
            run_id=run_id,
            run_step_id=None if row[1] is None else str(row[1]),
            artifact_kind=str(row[2]),
            media_type=str(row[3]),
            content_checksum=str(row[4]),
            content_length_bytes=int(row[5]),
            produced_at=_timestamp(int(row[6])),
        )
        for row in rows
    )


def read_artifact(
    connection: sqlite3.Connection, *, workspace_id: str, artifact_id: str
) -> Artifact | None:
    """One artifact by identifier, or `None` when this workspace holds no such artifact."""
    row = connection.execute(
        "SELECT run_id, run_step_id, artifact_kind, media_type, content_checksum, "
        "content_length_bytes, produced_at_us FROM omnivia_runtime_artifacts "
        "WHERE workspace_id = ? AND artifact_id = ?",
        (workspace_id, artifact_id),
    ).fetchone()
    if row is None:
        return None
    return Artifact(
        workspace_id=workspace_id,
        artifact_id=artifact_id,
        run_id=str(row[0]),
        run_step_id=None if row[1] is None else str(row[1]),
        artifact_kind=str(row[2]),
        media_type=str(row[3]),
        content_checksum=str(row[4]),
        content_length_bytes=int(row[5]),
        produced_at=_timestamp(int(row[6])),
    )


def read_run_evidence(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[EvidenceItem, ...]:
    """Every evidence item this run captured, in capture order then identifier order."""
    rows = connection.execute(
        "SELECT evidence_item_id, run_step_id, evidence_kind, source_kind, "
        "source_id, source_workspace_id, content_checksum, artifact_id, "
        "captured_at_us, authoritative, retained FROM omnivia_runtime_evidence "
        "WHERE workspace_id = ? AND run_id = ? "
        "ORDER BY captured_at_us, evidence_item_id",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(_evidence_item_from_row(run_id, row) for row in rows)


def read_evidence_item(
    connection: sqlite3.Connection, *, workspace_id: str, evidence_item_id: str
) -> EvidenceItem | None:
    """One evidence item by identifier, or `None` when this workspace holds no such item."""
    row = connection.execute(
        "SELECT run_id, run_step_id, evidence_kind, source_kind, source_id, "
        "source_workspace_id, content_checksum, artifact_id, captured_at_us, "
        "authoritative, retained FROM omnivia_runtime_evidence "
        "WHERE workspace_id = ? AND evidence_item_id = ?",
        (workspace_id, evidence_item_id),
    ).fetchone()
    if row is None:
        return None
    return _evidence_item_from_row(str(row[0]), (evidence_item_id, *row[1:]))


def _evidence_item_from_row(run_id: str, row: tuple[object, ...]) -> EvidenceItem:
    captured_at_us = row[8]
    if not isinstance(captured_at_us, int):
        raise StorageError("a stored evidence capture time is not an integer")
    return EvidenceItem(
        workspace_id=str(row[5]),
        evidence_item_id=str(row[0]),
        run_id=run_id,
        run_step_id=None if row[1] is None else str(row[1]),
        evidence_kind=str(row[2]),
        source=ExternalReference(
            source_kind=str(row[3]),
            source_id=str(row[4]),
            workspace_id=str(row[5]),
        ),
        content_checksum=str(row[6]),
        artifact_id=None if row[7] is None else str(row[7]),
        captured_at=_timestamp(captured_at_us),
        authoritative=bool(row[9]),
        retained=bool(row[10]),
    )


def read_run_cleanup_receipts(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[CleanupReceipt, ...]:
    """Every cleanup receipt of this run, in performance order then identifier order."""
    rows = connection.execute(
        "SELECT cleanup_receipt_id, resource_kind, outcome, reason, "
        "performed_at_us, audit_ref FROM omnivia_runtime_cleanup_receipts "
        "WHERE workspace_id = ? AND run_id = ? "
        "ORDER BY performed_at_us, cleanup_receipt_id",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(
        CleanupReceipt(
            workspace_id=workspace_id,
            cleanup_receipt_id=str(row[0]),
            run_id=run_id,
            resource_kind=str(row[1]),
            outcome=str(row[2]),
            reason=str(row[3]),
            performed_at=_timestamp(int(row[4])),
            audit_reference=str(row[5]),
        )
        for row in rows
    )


def read_cleanup_receipt(
    connection: sqlite3.Connection, *, workspace_id: str, cleanup_receipt_id: str
) -> CleanupReceipt | None:
    """One cleanup receipt by identifier, or `None` when this workspace holds no such receipt."""
    row = connection.execute(
        "SELECT run_id, resource_kind, outcome, reason, performed_at_us, audit_ref "
        "FROM omnivia_runtime_cleanup_receipts "
        "WHERE workspace_id = ? AND cleanup_receipt_id = ?",
        (workspace_id, cleanup_receipt_id),
    ).fetchone()
    if row is None:
        return None
    return CleanupReceipt(
        workspace_id=workspace_id,
        cleanup_receipt_id=cleanup_receipt_id,
        run_id=str(row[0]),
        resource_kind=str(row[1]),
        outcome=str(row[2]),
        reason=str(row[3]),
        performed_at=_timestamp(int(row[4])),
        audit_reference=str(row[5]),
    )


def _stored_policy_snapshot(
    row: tuple[Any, ...], *, workspace_id: str
) -> StoredPolicySnapshot:
    """One policy snapshot row, proven before any of it is believed.

    Ordered digest and length, canonical form, decode, semantics, then the columns the
    row is indexed by against the document itself. A row whose selectors disagree with
    its own bytes is not this snapshot however well it parses, so it leaves here as a
    `StorageError` rather than as data a caller could act on.
    """
    document = _verified_canonical_document(row[4], row[5], row[6], "policy snapshot")
    try:
        snapshot = PolicySnapshot.from_wire(document)
    except ContractDecodeError as error:
        raise StorageError(
            "a stored policy snapshot is not a valid PolicySnapshot"
        ) from error
    try:
        validate_policy_snapshot(
            snapshot, run_id=snapshot.run_id, workspace_id=workspace_id
        )
    except ContractSemanticError as error:
        raise StorageError(
            "a stored policy snapshot is not a valid PolicySnapshot"
        ) from error
    if (
        snapshot.policy_snapshot_id != str(row[0])
        or snapshot.run_id != str(row[1])
        or snapshot.revision != int(row[2])
        or _instant_us(snapshot.pinned_at) != int(row[3])
    ):
        raise StorageError(
            "a stored policy snapshot disagrees with the columns it is indexed by"
        )
    return StoredPolicySnapshot(
        snapshot=snapshot,
        content_address=str(row[5]),
        content_length_bytes=int(row[6]),
    )


def _stored_budget_snapshot(
    row: tuple[Any, ...], *, workspace_id: str
) -> StoredBudgetSnapshot:
    """One budget snapshot row, proven the same way a policy row is."""
    document = _verified_canonical_document(row[4], row[5], row[6], "budget snapshot")
    try:
        snapshot = BudgetSnapshot.from_wire(document)
    except ContractDecodeError as error:
        raise StorageError(
            "a stored budget snapshot is not a valid BudgetSnapshot"
        ) from error
    try:
        validate_budget_snapshot(
            snapshot, run_id=snapshot.run_id, workspace_id=workspace_id
        )
    except ContractSemanticError as error:
        raise StorageError(
            "a stored budget snapshot is not a valid BudgetSnapshot"
        ) from error
    if (
        snapshot.budget_snapshot_id != str(row[0])
        or snapshot.run_id != str(row[1])
        or snapshot.revision != int(row[2])
        or _instant_us(snapshot.pinned_at) != int(row[3])
    ):
        raise StorageError(
            "a stored budget snapshot disagrees with the columns it is indexed by"
        )
    return StoredBudgetSnapshot(
        snapshot=snapshot,
        content_address=str(row[5]),
        content_length_bytes=int(row[6]),
    )


def read_policy_snapshot(
    connection: sqlite3.Connection, *, workspace_id: str, policy_snapshot_id: str
) -> StoredPolicySnapshot | None:
    """One policy snapshot by identifier, or `None` when this workspace holds no such one."""
    row = connection.execute(
        f"SELECT {_POLICY_SNAPSHOT_COLUMNS} FROM omnivia_runtime_policy_snapshots "
        "WHERE workspace_id = ? AND policy_snapshot_id = ?",
        (workspace_id, policy_snapshot_id),
    ).fetchone()
    if row is None:
        return None
    return _stored_policy_snapshot(row, workspace_id=workspace_id)


def read_budget_snapshot(
    connection: sqlite3.Connection, *, workspace_id: str, budget_snapshot_id: str
) -> StoredBudgetSnapshot | None:
    """One budget snapshot by identifier, or `None` when this workspace holds no such one."""
    row = connection.execute(
        f"SELECT {_BUDGET_SNAPSHOT_COLUMNS} FROM omnivia_runtime_budget_snapshots "
        "WHERE workspace_id = ? AND budget_snapshot_id = ?",
        (workspace_id, budget_snapshot_id),
    ).fetchone()
    if row is None:
        return None
    return _stored_budget_snapshot(row, workspace_id=workspace_id)


def read_run_policy_snapshots(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[StoredPolicySnapshot, ...]:
    """Every policy decision this run was pinned to, oldest revision first.

    Revision order is the decision order, and it is a total order no two entries of one
    run can share, which the pinned instant is not: two revisions pinned in the same
    millisecond would otherwise come back in whatever order the page arrived in.
    """
    rows = connection.execute(
        f"SELECT {_POLICY_SNAPSHOT_COLUMNS} FROM omnivia_runtime_policy_snapshots "
        "WHERE workspace_id = ? AND run_id = ? ORDER BY revision",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(_stored_policy_snapshot(row, workspace_id=workspace_id) for row in rows)


def read_run_budget_snapshots(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[StoredBudgetSnapshot, ...]:
    """Every budget decision this run was pinned to, oldest revision first."""
    rows = connection.execute(
        f"SELECT {_BUDGET_SNAPSHOT_COLUMNS} FROM omnivia_runtime_budget_snapshots "
        "WHERE workspace_id = ? AND run_id = ? ORDER BY revision",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(_stored_budget_snapshot(row, workspace_id=workspace_id) for row in rows)


def _latest_policy_snapshot(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> StoredPolicySnapshot | None:
    row = connection.execute(
        f"SELECT {_POLICY_SNAPSHOT_COLUMNS} FROM omnivia_runtime_policy_snapshots "
        "WHERE workspace_id = ? AND run_id = ? ORDER BY revision DESC LIMIT 1",
        (workspace_id, run_id),
    ).fetchone()
    if row is None:
        return None
    return _stored_policy_snapshot(row, workspace_id=workspace_id)


def _latest_budget_snapshot(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> StoredBudgetSnapshot | None:
    row = connection.execute(
        f"SELECT {_BUDGET_SNAPSHOT_COLUMNS} FROM omnivia_runtime_budget_snapshots "
        "WHERE workspace_id = ? AND run_id = ? ORDER BY revision DESC LIMIT 1",
        (workspace_id, run_id),
    ).fetchone()
    if row is None:
        return None
    return _stored_budget_snapshot(row, workspace_id=workspace_id)


def _approval_from_row(workspace_id: str, row: tuple[Any, ...]) -> Approval:
    """One `Approval`, joined from the request and whatever has been recorded since.

    Pending and decided are the same record read at two instants: all four decision
    fields absent is pending, all four present is decided, and 0022 makes the partial
    state between them unrepresentable by keying the decision on the approval alone.
    """
    return Approval(
        workspace_id=workspace_id,
        approval_id=str(row[0]),
        run_id=str(row[1]),
        wait_id=str(row[2]),
        requested_at=_timestamp(int(row[3])),
        approver_role=str(row[4]),
        assigned_to=None if row[5] is None else str(row[5]),
        escalated_to=None if row[6] is None else str(row[6]),
        expires_at=None if row[7] is None else _timestamp(int(row[7])),
        decision=None if row[8] is None else str(row[8]),
        decided_at=None if row[9] is None else _timestamp(int(row[9])),
        decided_by=None if row[10] is None else str(row[10]),
        audit_reference=None if row[11] is None else str(row[11]),
        comment=None if row[12] is None else str(row[12]),
        effect_intent_id=None if row[13] is None else str(row[13]),
        request_digest=None if row[14] is None else str(row[14]),
        target_key=None if row[15] is None else str(row[15]),
        broker_decision_id=None if row[16] is None else str(row[16]),
    )


def read_approval(
    connection: sqlite3.Connection, *, workspace_id: str, approval_id: str
) -> Approval | None:
    """One approval by identifier, or `None` when this workspace holds no such request."""
    row = connection.execute(
        _approval_select(connection) + "WHERE a.workspace_id = ? AND a.approval_id = ?",
        (workspace_id, approval_id),
    ).fetchone()
    if row is None:
        return None
    return _approval_from_row(workspace_id, row)


def read_run_approvals(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[Approval, ...]:
    """Every approval this run asked for, in request order then identifier order."""
    rows = connection.execute(
        _approval_select(connection) + "WHERE a.workspace_id = ? AND a.run_id = ? "
        "ORDER BY a.requested_at_us, a.approval_id",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(_approval_from_row(workspace_id, row) for row in rows)


def _stored_capability_grant(
    connection: sqlite3.Connection, row: tuple[Any, ...], *, workspace_id: str
) -> StoredCapabilityGrant:
    """One capability grant row, proven before any of it is believed.

    The same order a snapshot row is proven in -- digest and length, canonical form,
    decode, then the columns the row is indexed by against the document itself -- with
    the semantics checked against the `PolicySnapshot` the grant *names* rather than
    whichever revision is latest now. A grant issued under a policy that has since
    narrowed is still the grant that was issued; re-checking it against a decision made
    afterwards would make a legal history unreadable, which is the opposite of what
    reading it is for.
    """
    document = _verified_canonical_document(row[4], row[5], row[6], "capability grant")
    try:
        grant = CapabilityGrant.from_wire(document)
    except ContractDecodeError as error:
        raise StorageError(
            "a stored capability grant is not a valid CapabilityGrant"
        ) from error
    if (
        grant.capability_grant_id != str(row[0])
        or grant.run_id != str(row[1])
        or grant.policy_snapshot_id != str(row[2])
        or _instant_us(grant.granted_at) != int(row[3])
    ):
        raise StorageError(
            "a stored capability grant disagrees with the columns it is indexed by"
        )
    policy = read_policy_snapshot(
        connection, workspace_id=workspace_id, policy_snapshot_id=grant.policy_snapshot_id
    )
    if policy is None:
        raise StorageError(
            "a stored capability grant names a policy snapshot this workspace does not hold"
        )
    try:
        validate_capability_grant(
            grant,
            run_id=grant.run_id,
            workspace_id=workspace_id,
            policy=policy.snapshot,
        )
    except ContractSemanticError as error:
        raise StorageError(
            "a stored capability grant is not a valid CapabilityGrant"
        ) from error
    return StoredCapabilityGrant(
        grant=grant,
        content_address=str(row[5]),
        content_length_bytes=int(row[6]),
    )


def read_capability_grant(
    connection: sqlite3.Connection, *, workspace_id: str, capability_grant_id: str
) -> StoredCapabilityGrant | None:
    """One capability grant by identifier, or `None` when this workspace holds no such one."""
    row = connection.execute(
        f"SELECT {_CAPABILITY_GRANT_COLUMNS} FROM omnivia_runtime_capability_grants "
        "WHERE workspace_id = ? AND capability_grant_id = ?",
        (workspace_id, capability_grant_id),
    ).fetchone()
    if row is None:
        return None
    return _stored_capability_grant(connection, row, workspace_id=workspace_id)


def read_run_capability_grants(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[StoredCapabilityGrant, ...]:
    """Every capability issued to this run, in issue order then identifier order."""
    rows = connection.execute(
        f"SELECT {_CAPABILITY_GRANT_COLUMNS} FROM omnivia_runtime_capability_grants "
        "WHERE workspace_id = ? AND run_id = ? "
        "ORDER BY granted_at_us, capability_grant_id",
        (workspace_id, run_id),
    ).fetchall()
    return tuple(
        _stored_capability_grant(connection, row, workspace_id=workspace_id)
        for row in rows
    )


def read_effect_intent(
    connection: sqlite3.Connection, *, workspace_id: str, effect_intent_id: str
) -> EffectIntent | None:
    """One declared effect intent, or `None` when this workspace declared no such one.

    Its target is read from 0092's table when the workspace has it; before 0092, and
    for an intent that declared none, `target_key` is `None`.
    """
    target = (
        f"(SELECT t.target_key FROM {_INTENT_TARGETS} t "
        "WHERE t.workspace_id = i.workspace_id "
        "AND t.effect_intent_id = i.effect_intent_id)"
        if _declares_intent_targets(connection)
        else "NULL"
    )
    row = connection.execute(
        "SELECT i.effect_intent_id, i.run_id, i.run_step_id, i.attempt_id, "
        "i.capability_id, i.capability_grant_id, i.effect_kind, i.idempotency_key, "
        f"i.request_digest, i.declared_at_us, {target} "
        "FROM omnivia_runtime_effect_intents i "
        "WHERE i.workspace_id = ? AND i.effect_intent_id = ?",
        (workspace_id, effect_intent_id),
    ).fetchone()
    if row is None:
        return None
    return EffectIntent(
        workspace_id=workspace_id,
        effect_intent_id=str(row[0]),
        run_id=str(row[1]),
        run_step_id=str(row[2]),
        attempt_id=str(row[3]),
        capability_id=str(row[4]),
        capability_grant_id=str(row[5]),
        effect_kind=str(row[6]),
        idempotency_key=str(row[7]),
        request_digest=str(row[8]),
        declared_at=_timestamp(int(row[9])),
        target_key=None if row[10] is None else str(row[10]),
    )


def _declares_intent_targets(connection: sqlite3.Connection) -> bool:
    """Whether this workspace has 0092's intent-target table (one stopped before has not)."""
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_INTENT_TARGETS,),
        ).fetchone()
        is not None
    )


def _declares_intent_settlement_path(connection: sqlite3.Connection) -> bool:
    """Whether this workspace has 0102's settlement-path column on intents.

    A workspace stopped before 0102 stores no path. Every intent it holds predates the
    successor control and is therefore externally dispatched, and it cannot declare a
    local one.
    """
    return any(
        str(row[1]) == _SETTLEMENT_PATH_COLUMN
        for row in connection.execute(
            f"PRAGMA table_info({_SETTLEMENT_PATHS_TABLE})"
        ).fetchall()
    )


def read_effect_intent_settlement_path(
    connection: sqlite3.Connection, *, workspace_id: str, effect_intent_id: str
) -> str:
    """The one closed settlement path an intent declared, or `StorageError`.

    A workspace stopped before 0102 reads every intent as `externally_dispatched`: that
    is what the successor control's default means for the intents it predates.
    """
    if not _declares_intent_settlement_path(connection):
        if (
            read_effect_intent(
                connection,
                workspace_id=workspace_id,
                effect_intent_id=effect_intent_id,
            )
            is None
        ):
            raise StorageError(
                f"effect intent {effect_intent_id!r} is not declared in this workspace"
            )
        return EXTERNALLY_DISPATCHED
    row = connection.execute(
        f"SELECT {_SETTLEMENT_PATH_COLUMN} FROM {_SETTLEMENT_PATHS_TABLE} "
        "WHERE workspace_id = ? AND effect_intent_id = ?",
        (workspace_id, effect_intent_id),
    ).fetchone()
    if row is None:
        raise StorageError(
            f"effect intent {effect_intent_id!r} is not declared in this workspace"
        )
    path = str(row[0])
    if path not in SETTLEMENT_PATHS:
        raise StorageError(
            f"effect intent {effect_intent_id!r} carries an unknown settlement path"
        )
    return path


def _has_dispatch_audit(connection: sqlite3.Connection) -> bool:
    """Whether this workspace has 0101's dispatch-audit table."""
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_DISPATCH_AUDIT,),
        ).fetchone()
        is not None
    )


def _has_action_lifecycle(connection: sqlite3.Connection) -> bool:
    """Whether this workspace has 0099's durable action-lifecycle table."""
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_ACTION_LIFECYCLE,),
        ).fetchone()
        is not None
    )


def _has_action_review(connection: sqlite3.Connection) -> bool:
    """Whether this workspace has 0100's review challenge and consumption tables."""
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (_REVIEW_CHALLENGES,),
        ).fetchone()
        is not None
    )


def _derived_action_id(kind: str, source_id: str) -> str:
    """A deterministic bounded settlement id for an immutable action event."""
    digest = sha256(f"{kind}:{source_id}".encode()).hexdigest()[:32]
    return f"action-{kind}-{digest}"


@dataclass(frozen=True, slots=True)
class BlobAvailability:
    """Whether `omnivia_blob_objects` currently holds the bytes an artifact addresses.

    An availability fact, never a permission or a corruption trigger: a `False` here
    says only that this workspace's blob catalogue has no verified row for this exact
    `(workspace_id, content_checksum)` pair right now. It fabricates no bytes and
    raises for nothing this repository can already tell apart from a database error --
    a missing blob is an ordinary, expected state for a Runtime record to outlive.
    """

    available: bool
    content_length_bytes: int | None = None


def read_blob_availability(
    connection: sqlite3.Connection, *, workspace_id: str, content_checksum: str
) -> BlobAvailability:
    """Report whether the blob catalogue currently holds this content address.

    Deliberately narrow: this is a read of the existing `omnivia_blob_objects`
    catalogue (migration 0008), which records verified identity rather than physical
    storage. It is not a second blob store, carries no filesystem path or URL, and an
    absent row is reported as unavailable rather than raised as an error -- reading an
    artifact's own metadata never depends on this answer.
    """
    row = connection.execute(
        "SELECT content_length_bytes FROM omnivia_blob_objects "
        "WHERE workspace_id = ? AND content_digest = ?",
        (workspace_id, content_checksum),
    ).fetchone()
    if row is None:
        return BlobAvailability(available=False)
    return BlobAvailability(available=True, content_length_bytes=int(row[0]))


def _attempts_by_step(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> dict[str, list[Attempt]]:
    rows = connection.execute(
        "SELECT a.run_step_id, a.attempt_id, a.attempt_number, a.started_at_us, "
        "o.status, o.finished_at_us, o.failure_json, o.failure_digest, "
        "o.failure_byte_length FROM omnivia_runtime_attempts a "
        "LEFT JOIN omnivia_runtime_attempt_outcomes o "
        "ON o.workspace_id = a.workspace_id AND o.attempt_id = a.attempt_id "
        "WHERE a.workspace_id = ? AND a.run_id = ? "
        "ORDER BY a.run_step_id, a.attempt_number",
        (workspace_id, run_id),
    ).fetchall()
    grouped: dict[str, list[Attempt]] = {}
    for row in rows:
        grouped.setdefault(str(row[0]), []).append(
            Attempt(
                workspace_id=workspace_id,
                attempt_id=str(row[1]),
                run_id=run_id,
                run_step_id=str(row[0]),
                attempt_number=int(row[2]),
                status=ATTEMPT_STATUS_RUNNING if row[4] is None else str(row[4]),
                started_at=_timestamp(int(row[3])),
                finished_at=None if row[5] is None else _timestamp(int(row[5])),
                failure=(
                    None if row[6] is None else _stored_failure(row[6], row[7], row[8])
                ),
            )
        )
    return grouped


def _unresolved_wait_by_step(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> dict[str, str]:
    rows = connection.execute(
        "SELECT w.run_step_id, w.wait_id FROM omnivia_runtime_waits w "
        "LEFT JOIN omnivia_runtime_wait_resolutions r "
        "ON r.workspace_id = w.workspace_id AND r.wait_id = w.wait_id "
        "WHERE w.workspace_id = ? AND w.run_id = ? AND r.wait_id IS NULL",
        (workspace_id, run_id),
    ).fetchall()
    return {str(row[0]): str(row[1]) for row in rows}


def read_run_steps(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> tuple[RunStep, ...]:
    """Every step of this run, in ascending ordinal, each with its attempt history.

    A step's status and `updated_at` come from the latest entry of its status
    history, and a `waiting` step names the wait still holding it. A step with no
    status history at all is a corrupt row rather than a pending step, and says so.
    """
    rows = connection.execute(
        "SELECT s.run_step_id, s.ordinal, s.step_kind, s.created_at_us, "
        "(SELECT status FROM omnivia_runtime_run_step_states "
        " WHERE workspace_id = s.workspace_id AND run_step_id = s.run_step_id "
        " ORDER BY state_sequence DESC LIMIT 1), "
        "(SELECT observed_at_us FROM omnivia_runtime_run_step_states "
        " WHERE workspace_id = s.workspace_id AND run_step_id = s.run_step_id "
        " ORDER BY state_sequence DESC LIMIT 1) "
        "FROM omnivia_runtime_run_steps s "
        "WHERE s.workspace_id = ? AND s.run_id = ? ORDER BY s.ordinal",
        (workspace_id, run_id),
    ).fetchall()
    attempts = _attempts_by_step(connection, workspace_id=workspace_id, run_id=run_id)
    holding = _unresolved_wait_by_step(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    steps: list[RunStep] = []
    for row in rows:
        run_step_id = str(row[0])
        if row[4] is None:
            raise StorageError(f"run step {run_step_id!r} has no recorded status")
        status = str(row[4])
        steps.append(
            RunStep(
                workspace_id=workspace_id,
                run_step_id=run_step_id,
                run_id=run_id,
                ordinal=int(row[1]),
                step_kind=str(row[2]),
                status=status,
                created_at=_timestamp(int(row[3])),
                updated_at=_timestamp(int(row[5])),
                attempts=tuple(attempts.get(run_step_id, ())),
                wait_id=(
                    holding.get(run_step_id)
                    if status == _STEP_STATUS_WAITING
                    else None
                ),
            )
        )
    return tuple(steps)


def read_run(
    connection: sqlite3.Connection, *, workspace_id: str, run_id: str
) -> RunSnapshot | None:
    """One run and the history RT-102 holds for it, or `None` when there is no such run."""
    row = connection.execute(
        "SELECT job_id, definition_kind, definition_id, definition_version, "
        "logical_key, originating_operation, audit_ref, created_at_us, claim_id "
        "FROM omnivia_runtime_runs WHERE workspace_id = ? AND run_id = ?",
        (workspace_id, run_id),
    ).fetchone()
    if row is None:
        return None
    events = read_run_events(connection, workspace_id=workspace_id, run_id=run_id)
    if not events:
        raise StorageError(f"run {run_id!r} has no event stream to read its status from")
    latest = events[-1]
    job_id = str(row[0])
    policy = _latest_policy_snapshot(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    budget = _latest_budget_snapshot(
        connection, workspace_id=workspace_id, run_id=run_id
    )
    return RunSnapshot(
        workspace_id=workspace_id,
        run_id=run_id,
        job_id=job_id,
        claim_id=str(row[8]),
        definition=RunDefinitionRef(
            definition_kind=str(row[1]),
            definition_id=str(row[2]),
            definition_version=str(row[3]),
        ),
        status=latest.run_status,
        logical_key=str(row[4]),
        originating_operation=str(row[5]),
        audit_reference=str(row[6]),
        created_at=_timestamp(int(row[7])),
        updated_at=latest.occurred_at,
        finished_at=(
            latest.occurred_at if latest.run_status in RUN_TERMINAL_STATUSES else None
        ),
        steps=read_run_steps(connection, workspace_id=workspace_id, run_id=run_id),
        waits=read_run_waits(connection, workspace_id=workspace_id, run_id=run_id),
        events=events,
        artifacts=read_run_artifacts(
            connection, workspace_id=workspace_id, run_id=run_id
        ),
        evidence=read_run_evidence(connection, workspace_id=workspace_id, run_id=run_id),
        cleanup_receipts=read_run_cleanup_receipts(
            connection, workspace_id=workspace_id, run_id=run_id
        ),
        approvals=read_run_approvals(
            connection, workspace_id=workspace_id, run_id=run_id
        ),
        capability_grants=tuple(
            issued.grant
            for issued in read_run_capability_grants(
                connection, workspace_id=workspace_id, run_id=run_id
            )
        ),
        correlations=(
            ExternalReference(
                source_kind=_JOB_SOURCE_KIND,
                source_id=job_id,
                workspace_id=workspace_id,
            ),
        ),
        policy=None if policy is None else policy.snapshot,
        budget=None if budget is None else budget.snapshot,
    )


def read_workspace_run_ids(
    connection: sqlite3.Connection, *, workspace_id: str
) -> tuple[str, ...]:
    """Every run in this workspace, oldest admission first then identifier order."""
    return tuple(
        str(row[0])
        for row in connection.execute(
            "SELECT run_id FROM omnivia_runtime_runs WHERE workspace_id = ? "
            "ORDER BY created_at_us, run_id",
            (workspace_id,),
        ).fetchall()
    )


__all__ = [
    "EXTERNALLY_DISPATCHED",
    "LOCAL_EFFECT_KINDS",
    "LOCAL_SAME_DATABASE",
    "SETTLEMENT_PATHS",
    "BlobAvailability",
    "BrokerActionReviewChallenge",
    "BrokerDecision",
    "BrokerDecisionVerifier",
    "RunAdmission",
    "RunSnapshot",
    "RuntimeWriter",
    "StoredBudgetSnapshot",
    "StoredCapabilityGrant",
    "StoredPolicySnapshot",
    "admit_run",
    "append_artifact",
    "append_budget_snapshot",
    "append_cleanup_receipt",
    "append_evidence_item",
    "append_policy_snapshot",
    "append_run_event",
    "append_run_step",
    "close_wait",
    "declare_local_effect_intent",
    "finish_attempt",
    "issue_capability_grant",
    "issue_effect",
    "open_wait",
    "read_approval",
    "read_artifact",
    "read_blob_availability",
    "read_budget_snapshot",
    "read_capability_grant",
    "read_cleanup_receipt",
    "read_effect_intent",
    "read_effect_intent_settlement_path",
    "read_evidence_item",
    "read_policy_snapshot",
    "read_run",
    "read_run_approvals",
    "read_run_artifacts",
    "read_run_budget_snapshots",
    "read_run_capability_grants",
    "read_run_cleanup_receipts",
    "read_run_events",
    "read_run_evidence",
    "read_run_id_by_job",
    "read_run_id_by_logical_key",
    "read_run_policy_snapshots",
    "read_run_sequence",
    "read_run_steps",
    "read_run_waits",
    "read_workspace_run_ids",
    "record_approval_decision",
    "record_broker_decision",
    "record_local_effect",
    "record_step_status",
    "register_broker_action_review_challenge",
    "request_approval",
    "runtime_writer",
    "start_attempt",
    "transaction_local_writer",
]
