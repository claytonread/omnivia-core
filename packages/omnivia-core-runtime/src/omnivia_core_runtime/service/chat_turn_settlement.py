"""The one place a terminal generation settles the attempt and turn it named.

Two rows claim to describe how a generation attempt ended. 0029 keeps the attempt's own
`state` and `ended_at_us`; 0032 keeps a durable turn per attempt with its own `state` and
`finished_at_us`. Nothing wrote the end of either. The attempt was inserted `running` and
0029's guard refused every update; the turn was opened only when a provider tool call
arrived and nothing settled it afterwards. The A4 extractor measured the result: in a
seeded fixture all seven turns read `running` while the attempt outcomes said three
succeeded, three failed and one cancelled, and `ended_at_us` was a column no writer touched.

A terminal generation fact is recorded in two places -- the provider stream's terminal
event, and a stop request -- and both must settle the same rows the same way. This module
is that single choke point, for the same reason `chat_tool_ledger` is one: the two callers
live in modules that must not depend on each other, and a settlement each wrote for itself
would be two accounts of one end.

What settlement deliberately does not do:

* **It creates no turn.** A turn that was never opened is not manufactured here; a historic
  attempt with no turn stays without one, and the returned ``None`` says so. The A4 report
  treats a turn row as evidence that a turn existed, so inventing one at settlement time
  would turn "the tool-call path opened a turn" into "every attempt had a turn".
* **It rewrites no call.** Unresolved tool calls keep their own ledger state. Settling a
  turn says the generation ended, not that a call was denied, executed or undone -- the
  cancellation categories (requested, acknowledged, observed) are not modelled yet, and a
  settlement is not the place to invent them.
* **It moves nothing twice.** Both writes are one-way: the attempt only ever leaves
  `running`, and a turn already terminal is returned unchanged rather than advanced again.
* **It never records an end before a start.** Both rows forbid that, and a terminal fact
  stamped by a caller whose clock is behind the row it settles would otherwise fail the
  whole generation. The end is recorded at the row's own floor, so such a skew reads as a
  zero-length tail instead of an attempt or turn that never settles.
"""

from __future__ import annotations

import sqlite3
from typing import Final

from omnivia_core_runtime.service.chat_run_lifecycle import record_run_terminal
from omnivia_core_runtime.service.chat_turn_run_admission import (
    link_attempt_to_run_once,
)
from omnivia_core_runtime.storage import chat

__all__ = ["settle_terminal_attempt"]

#: The states that END an attempt and its turn. Shared, because 0032's turn CHECK and 0084's
#: attempt CHECK use the same words for the same fact. `continued` (0084) is one of them: a
#: predecessor attempt ends at the boundary that continues the same work in a successor, and
#: reporting it `running` for ever is the defect that state exists to remove. It is not
#: `succeeded` -- the Run is still going.
_TERMINAL_STATES: Final = frozenset({"succeeded", "failed", "cancelled", "continued"})



def settle_terminal_attempt(
    connection: sqlite3.Connection,
    writer: chat.ChatWriter,
    *,
    generation_job_id: str,
    generation_attempt_id: str,
    terminal_state: str,
    now_us: int,
    retryable: bool = False,
) -> chat.ChatTurn | None:
    """Record the attempt's end and settle its turn, in the caller's transaction.

    Call this from the transaction that writes the terminal generation fact, never after
    it: an attempt that ended and a turn that still says `running` is exactly the state
    this exists to prevent.

    Idempotent in both rows. A replayed settlement finds the attempt already terminal (the
    guarded update matches no row) and a turn already settled (returned unchanged, with its
    version and recorded end untouched).

    `retryable` says the Generation did NOT end here: a retryable failure ends this attempt,
    and RetryGeneration continues the same job -- and so the same Run -- in another one.
    """
    if terminal_state not in _TERMINAL_STATES:
        raise ValueError(f"{terminal_state!r} is not a terminal attempt state")

    writer.settle_generation_attempt(
        generation_attempt_id=generation_attempt_id,
        state=terminal_state,
        ended_at_us=now_us,
    )
    turn = chat.read_chat_turn_by_attempt(
        connection,
        workspace_id=writer.workspace_id,
        generation_job_id=generation_job_id,
        generation_attempt_id=generation_attempt_id,
    )
    # B2 D2: an attempt that reached an end is also the moment its Run membership is known
    # for certain -- and, for a CONTINUATION boundary, the call the resolution names: the
    # predecessor ends inside the transaction that stages and applies its successor, so the
    # attempt that was running before the successor existed is linked here with the turn the
    # settlement just ended. An attempt that already linked when its turn opened is a replay
    # (same Run, nothing written); a job with no admitted Run leaves nothing to link and
    # nothing is invented for it. Both live in the caller's transaction, so a crash cannot
    # leave an attempt ended and unlinked.
    linked_run_id = link_attempt_to_run_once(
        connection,
        workspace_id=writer.workspace_id,
        generation_job_id=generation_job_id,
        generation_attempt_id=generation_attempt_id,
        turn_id=None if turn is None else turn.turn_id,
        linked_at_us=now_us,
    )
    # D2: the Run's own end, from the settlement that ends the Generation. `continued`
    # records nothing -- the work goes on in the successor, and a Run that ended there
    # would make the projection say a live execution had finished. A retryable failure
    # records nothing either, for the same reason: the status projection reads
    # `retryable`, not ended, and a retry runs under this same Run -- which, once ended
    # `failed`, could never become the `succeeded` the retry earns.
    if linked_run_id is not None and not (terminal_state == "failed" and retryable):
        record_run_terminal(
            connection,
            workspace_id=writer.workspace_id,
            run_id=linked_run_id,
            attempt_id=generation_attempt_id,
            terminal_state=terminal_state,
            now_us=now_us,
        )
    if turn is None or turn.state in _TERMINAL_STATES:
        return turn
    # A turn's own CHECKs refuse an end before what the row already recorded, so the end is
    # recorded at the later of the terminal stamp and the turn's last update. That is the
    # same rule, for the same reason, as the attempt's: a skewed caller clock reads as a
    # zero-length tail instead of leaving the turn `running` forever.
    settled_at_us = max(now_us, turn.updated_at_us)
    writer.update_chat_turn(
        turn_id=turn.turn_id,
        expected_version=turn.version,
        state=terminal_state,
        current_step_id=turn.current_step_id,
        updated_at_us=settled_at_us,
        finished_at_us=settled_at_us,
    )
    return chat.read_chat_turn(
        connection, workspace_id=writer.workspace_id, turn_id=turn.turn_id
    )
