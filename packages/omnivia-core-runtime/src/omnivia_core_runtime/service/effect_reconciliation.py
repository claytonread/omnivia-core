"""The action reading of one effect's ledger state (governed actions, slice 2a).

Reconciliation is receipt-only for now: `committed` is reached only through
:meth:`~omnivia_core_runtime.storage.agent_runtime.RuntimeWriter.link_effect_applied`,
from a retained receipt. Nothing here writes, and nothing dispatches.

The states are :mod:`.material_dispatch_safety`'s, with one difference for actions:
every `not_committed` head -- declined, expired or proven absent -- reads as
:data:`ACTION_EFFECT_SETTLED_NOT_APPLIED`, which is terminal and never dispatchable.
It is never `proved_not_applied`: an action is not re-issued under the same intent,
because a second `unknown` after `not_committed` would read as branched for good. A
retry is a new intent.
"""

from __future__ import annotations

import sqlite3
from typing import Final

from omnivia_core.contracts.v1 import (
    EFFECT_OUTCOME_COMMITTED,
    EFFECT_OUTCOME_NOT_COMMITTED,
    EFFECT_OUTCOME_UNKNOWN,
)
from omnivia_core_runtime.service.material_dispatch_safety import (
    EFFECT_ISSUED_UNKNOWN,
    EFFECT_PREDECLARED,
    EFFECT_SETTLED_APPLIED,
)
from omnivia_core_runtime.storage.agent_runtime import read_effect_intent
from omnivia_core_runtime.storage.runtime_effect_head import (
    EFFECT_HEAD_BRANCHED,
    read_effect_head,
)

#: Settled `not_committed`: terminal, and never dispatched again.
ACTION_EFFECT_SETTLED_NOT_APPLIED: Final = "settled_not_applied"

#: More than one end: an obligation that no reading resolves by choosing a side.
ACTION_EFFECT_BRANCHED: Final = "branched"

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


__all__ = [
    "ACTION_DISPATCHABLE_EFFECT_STATES",
    "ACTION_EFFECT_BRANCHED",
    "ACTION_EFFECT_SETTLED_NOT_APPLIED",
    "read_action_effect_state",
]
