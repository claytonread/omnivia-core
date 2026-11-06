"""The action reading of one effect's ledger state, and the coordinator store over it.

Reconciliation is receipt-only for now: `committed` is reached only through
:meth:`~omnivia_core_runtime.storage.agent_runtime.RuntimeWriter.link_effect_applied`,
from a retained receipt.

The states are :mod:`.material_dispatch_safety`'s, read the action way: every
`not_committed` head -- declined, expired or proven absent -- reads as
:data:`EFFECT_SETTLED_NOT_APPLIED`, which is terminal and never dispatchable. It is
never `proved_not_applied`: an action is not re-issued under the same intent, because
a second `unknown` after `not_committed` would read as branched for good. A retry is a
new intent.

:class:`ActionEffectStore` is `MaterialDispatchCoordinator`'s `AuthoritativeStore`
over 0023/0024 and 0090's Attempt latch (governed actions, slice 2b), bound to one
Attempt, and :func:`action_dispatch_coordinator` is the coordinator for that Attempt
while it is open, with the C05 stop gate always wired. Tests are the only callers:
nothing in production dispatches.

Three named limits, each with the rule a later slice must keep:

* R3, one unlinked settlement freezes a branch. 0024 needs a resulting settlement to
  exist before its link, so a trigger cannot tell a result about to be linked from one
  that never will be; a later settlement committed without its link leaves two ends,
  which 0090 then freezes (no later settlement or link for that intent) and stop
  obligations keep. Rule: every writer inserts a resulting settlement and its 0024 link
  in one transaction, as ``link_effect_applied`` does -- including any later slice
  that writes `NOT_APPLIED` or `PARTIAL`.
* R4, a late receipt after `NOT_APPLIED`. 0090 admits a receipt for any issued intent,
  so one observed after a `NOT_APPLIED` link is retained while the head stays
  `not_committed` and reads `settled_not_applied`. Nothing writes `NOT_APPLIED` for an
  action yet. Rule: the provider slice that first writes `NOT_APPLIED` from its
  verified status route decides, before it does, what a contradicting receipt means
  (packet §1 step 7, M2), and treats such an effect as an obligation until it has.
* P2, no coordinator reconciles after its Attempt closes. A coordinator is built only
  for an open Attempt and acts only on that Attempt's intents, so once the Attempt
  closes -- after a restart, say -- an uncertain effect it issued has no coordinator
  to reconcile it. Rule for slice 5: reconciliation after the Attempt closes goes
  through the writer (``link_effect_applied``, from the retained receipt), not the
  coordinator.
"""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from typing import Final

from omnivia_core.contracts.v1 import (
    EFFECT_OUTCOME_COMMITTED,
    EFFECT_OUTCOME_NOT_COMMITTED,
    EFFECT_OUTCOME_UNKNOWN,
)
from omnivia_core_runtime.ownership.fencing import StaleGeneration, fenced_transaction
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.material_dispatch_safety import (
    EFFECT_BRANCHED,
    EFFECT_ISSUED_UNKNOWN,
    EFFECT_PREDECLARED,
    EFFECT_SETTLED_APPLIED,
    EFFECT_SETTLED_NOT_APPLIED,
    AttemptLatch,
    CommitJournal,
    DispatchEffect,
    MaterialDispatchCoordinator,
    StaleFencingWrite,
)
from omnivia_core_runtime.storage.agent_runtime import (
    issue_effect,
    read_effect_intent,
    runtime_writer,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.runtime_effect_head import (
    EFFECT_HEAD_BRANCHED,
    read_effect_head,
)
from omnivia_core_runtime.storage.runtime_stop import read_unsettled_stop_request

#: Settled `not_committed`: terminal, and never dispatched again.
ACTION_EFFECT_SETTLED_NOT_APPLIED: Final = EFFECT_SETTLED_NOT_APPLIED

#: More than one end: an obligation that no reading resolves by choosing a side.
ACTION_EFFECT_BRANCHED: Final = EFFECT_BRANCHED

#: The only state an action may be issued from.
ACTION_DISPATCHABLE_EFFECT_STATES: Final = frozenset({EFFECT_PREDECLARED})

_ACTION_STATE_BY_HEAD_OUTCOME: Final[dict[str | None, str]] = {
    None: EFFECT_PREDECLARED,
    EFFECT_OUTCOME_UNKNOWN: EFFECT_ISSUED_UNKNOWN,
    EFFECT_OUTCOME_COMMITTED: EFFECT_SETTLED_APPLIED,
    EFFECT_OUTCOME_NOT_COMMITTED: ACTION_EFFECT_SETTLED_NOT_APPLIED,
}


def read_action_effect_state(
    connection: sqlite3.Connection, *, workspace_id: str, effect_intent_id: str
) -> str | None:
    """One action effect's state, or `None` when no such intent is declared."""
    if (
        read_effect_intent(
            connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
        )
        is None
    ):
        return None
    head = read_effect_head(
        connection, workspace_id=workspace_id, effect_intent_id=effect_intent_id
    )
    if head.resolution == EFFECT_HEAD_BRANCHED:
        return ACTION_EFFECT_BRANCHED
    if (
        head.outcome is None
        and connection.execute(
            "SELECT 1 FROM omnivia_runtime_effect_receipts "
            "WHERE workspace_id = ? AND effect_intent_id = ?",
            (workspace_id, effect_intent_id),
        ).fetchone()
        is not None
    ):
        # Observed with no issue record. 0023 admits that row and the writer never
        # writes it; the effect may be in the world, so it is never issued again.
        return EFFECT_ISSUED_UNKNOWN
    return _ACTION_STATE_BY_HEAD_OUTCOME[head.outcome]


#: The two transitions the coordinator asks an action ledger for: the issue (the
#: `unknown` written, and committed, before dispatch) and `committed` from the one
#: retained receipt. Nothing else -- `proved_not_applied` least of all -- is an action's.
_ACTION_TRANSITIONS: Final = frozenset(
    {
        (EFFECT_PREDECLARED, EFFECT_ISSUED_UNKNOWN),
        (EFFECT_ISSUED_UNKNOWN, EFFECT_SETTLED_APPLIED),
    }
)

#: Who the store's own APPLIED links are recorded as reconciled by.
_RECONCILED_BY: Final = "material-dispatch"


def _derived_id(kind: str, effect_intent_id: str) -> str:
    """A bounded settlement or link id, one per kind per intent.

    An intent is issued at most once and linked APPLIED at most once, so the id is
    derived rather than minted: a replay names the same row, and 0023's primary key
    refuses it as well.
    """
    return f"{kind}-{hashlib.sha256(effect_intent_id.encode('utf-8')).hexdigest()[:32]}"


class ActionEffectStore:
    """`MaterialDispatchCoordinator`'s authoritative store for one action Attempt.

    The effect ledger is 0023/0024 read through :func:`read_action_effect_state`,
    and the latch is 0090's `omnivia_runtime_attempt_latches`. It moves only intents
    its own Attempt declared, and reads and writes only its own Attempt's latch, so a
    coordinator built for any other Attempt is refused at its first decision. Every
    write is its own fenced transaction at the coordinator's fence; a stale one
    raises :class:`StaleFencingWrite`.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        identity: ServiceInstanceIdentity,
        *,
        workspace_id: str,
        attempt_id: str,
        audit_ref: str,
        clock_us: Callable[[], int],
    ) -> None:
        self.connection = connection
        self.identity = identity
        self.workspace_id = workspace_id
        self.attempt_id = attempt_id
        self.audit_ref = audit_ref
        self.clock_us = clock_us

    def read_effect_state(self, effect_id: str) -> str | None:
        return read_action_effect_state(
            self.connection, workspace_id=self.workspace_id, effect_intent_id=effect_id
        )

    def write_effect_state(self, effect_id: str, state: str, *, fence: int) -> None:
        """Refused: the ledger is append-only, and a state is only ever moved to."""
        raise StorageError(
            f"effect {effect_id!r}: an action's state is reached only by "
            "compare-and-set over the ledger, never written"
        )

    def compare_and_set_effect_state(
        self, effect_id: str, *, expected: str, desired: str, fence: int
    ) -> bool:
        """Issue, or settle `committed` from the retained receipt -- or report not moved.

        `False` whenever the ledger did not take the transition, and it rolled back
        unchanged: lost to a concurrent writer, a closed attempt, a run no longer
        running or under a stop, or -- for `committed` -- no single retained receipt.
        The coordinator then issues nothing, or latches with reconciliation owed.
        Any other transition is not an action's and raises, and so does an intent
        declared by another Attempt: only the Attempt that declared it acts on it.
        """
        if (expected, desired) not in _ACTION_TRANSITIONS:
            raise StorageError(
                f"effect {effect_id!r}: {expected!r} to {desired!r} is not an action "
                "transition; an action is issued once and committed only from its "
                "receipt, and never proved_not_applied"
            )
        if self.connection.in_transaction:
            raise StorageError(
                "an action effect is moved only in its own transaction; commit the "
                "caller's first"
            )
        intent = read_effect_intent(
            self.connection, workspace_id=self.workspace_id, effect_intent_id=effect_id
        )
        if intent is not None and intent.attempt_id != self.attempt_id:
            raise StorageError(
                f"effect {effect_id!r} was declared by attempt {intent.attempt_id!r}; "
                f"attempt {self.attempt_id!r} does not act on it"
            )
        try:
            if desired == EFFECT_ISSUED_UNKNOWN:
                issue_effect(
                    self.connection,
                    self.identity,
                    workspace_id=self.workspace_id,
                    fencing_generation=fence,
                    effect_intent_id=effect_id,
                    effect_settlement_id=_derived_id("issue", effect_id),
                    issued_at_us=self.clock_us(),
                    audit_ref=self.audit_ref,
                )
            else:
                with runtime_writer(
                    self.connection,
                    self.identity,
                    workspace_id=self.workspace_id,
                    fencing_generation=fence,
                ) as writer:
                    writer.link_effect_applied(
                        effect_intent_id=effect_id,
                        effect_settlement_id=_derived_id("applied", effect_id),
                        effect_reconciliation_id=_derived_id("link", effect_id),
                        reconciled_at_us=self.clock_us(),
                        reconciled_by=_RECONCILED_BY,
                        audit_ref=self.audit_ref,
                    )
        except StaleGeneration as error:
            raise StaleFencingWrite(str(error)) from error
        except (StorageError, sqlite3.IntegrityError):
            return False
        return True

    def read_latch(self, attempt_id: str) -> AttemptLatch | None:
        self._own_attempt(attempt_id)
        row = self.connection.execute(
            "SELECT stop_reason, reconciliation_required, effect_intent_id "
            "FROM omnivia_runtime_attempt_latches "
            "WHERE workspace_id = ? AND attempt_id = ?",
            (self.workspace_id, attempt_id),
        ).fetchone()
        if row is None:
            return None
        return AttemptLatch(
            attempt_id, str(row[0]), bool(row[1]), None if row[2] is None else str(row[2])
        )

    def write_latch(self, latch: AttemptLatch, *, fence: int) -> None:
        """Make an Attempt's stop durable. The first latch stands; 0090 clears none."""
        self._own_attempt(latch.attempt_id)
        try:
            with fenced_transaction(
                self.connection,
                self.identity,
                workspace_id=self.workspace_id,
                fencing_generation=fence,
            ):
                self.connection.execute(
                    "INSERT INTO omnivia_runtime_attempt_latches "
                    "(workspace_id, attempt_id, stop_reason, reconciliation_required, "
                    "effect_intent_id, latched_at_us) VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (workspace_id, attempt_id) DO NOTHING",
                    (
                        self.workspace_id,
                        latch.attempt_id,
                        latch.stop_reason,
                        int(latch.reconciliation_required),
                        latch.effect_id,
                        self.clock_us(),
                    ),
                )
        except StaleGeneration as error:
            raise StaleFencingWrite(str(error)) from error

    def _own_attempt(self, attempt_id: str) -> None:
        if attempt_id != self.attempt_id:
            raise StorageError(
                f"this store is attempt {self.attempt_id!r}'s; attempt {attempt_id!r} "
                "neither reads nor writes its latch"
            )


def action_dispatch_coordinator(
    store: ActionEffectStore,
    commit_journal: CommitJournal,
    dispatch_effect: DispatchEffect,
    *,
    fence: int,
    commit_retry_limit: int,
) -> MaterialDispatchCoordinator:
    """The coordinator for the store's action Attempt, with the C05 stop gate wired.

    Built only while that Attempt is open. For actions the gate is mandatory, so it is
    not a parameter: the stop intent is the Attempt's run's unsettled 0025 stop
    request, re-read at every decision. The ledger's issue checks the same request,
    and that the Attempt is still open, again inside its own transaction.
    """
    attempt_id = store.attempt_id
    row = store.connection.execute(
        "SELECT a.run_id, EXISTS (SELECT 1 FROM omnivia_runtime_attempt_outcomes o "
        "WHERE o.workspace_id = a.workspace_id AND o.attempt_id = a.attempt_id) "
        "FROM omnivia_runtime_attempts a WHERE a.workspace_id = ? AND a.attempt_id = ?",
        (store.workspace_id, attempt_id),
    ).fetchone()
    if row is None:
        raise StorageError(
            f"attempt {attempt_id!r} is not a runtime attempt of this workspace"
        )
    if row[1]:
        raise StorageError(
            f"attempt {attempt_id!r} is closed; an action coordinator is built only "
            "for an open attempt"
        )
    run_id = str(row[0])

    def stop_intent() -> bool:
        return (
            read_unsettled_stop_request(
                store.connection, workspace_id=store.workspace_id, run_id=run_id
            )
            is not None
        )

    return MaterialDispatchCoordinator(
        attempt_id,
        store,
        commit_journal,
        dispatch_effect,
        fence=fence,
        commit_retry_limit=commit_retry_limit,
        stop_intent=stop_intent,
    )


__all__ = [
    "ACTION_DISPATCHABLE_EFFECT_STATES",
    "ACTION_EFFECT_BRANCHED",
    "ACTION_EFFECT_SETTLED_NOT_APPLIED",
    "ActionEffectStore",
    "action_dispatch_coordinator",
    "read_action_effect_state",
]
