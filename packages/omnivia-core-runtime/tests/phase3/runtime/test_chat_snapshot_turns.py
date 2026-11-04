"""B1 (R151.D9): a snapshot states which Message each Turn produced.

The relation exists in storage -- a turn and the message it produced share a generation
job -- and is published so a reader can attribute a turn's tool calls to that message.
"""

from __future__ import annotations

from types import SimpleNamespace

from omnivia_core_runtime.service.chat_snapshot import TOOL_TURN_LINK_MAX, _turns


def _message(message_id: str, job_id: str | None) -> SimpleNamespace:
    return SimpleNamespace(message_id=message_id, generation_job_id=job_id)


def _turn(turn_id: str, job_id: str) -> SimpleNamespace:
    return SimpleNamespace(turn_id=turn_id, generation_job_id=job_id, generation_attempt_id=f"{job_id}.attempt-1")


def test_each_turn_names_the_message_it_produced() -> None:
    path = [_message("msg-user", None), _message("msg-assistant", "job-1")]
    assert _turns([_turn("turn-1", "job-1")], path) == [
        {
            "turnId": "turn-1",
            "messageId": "msg-assistant",
            "generationJobId": "job-1",
            "generationAttemptId": "job-1.attempt-1",
        }
    ]


def test_a_turn_whose_message_is_not_on_the_path_states_nothing() -> None:
    # An older attempt's turn, whose message was superseded: absent, never attributed
    # to whichever message happens to be there.
    path = [_message("msg-assistant", "job-1")]
    assert _turns([_turn("turn-old", "job-other")], path) == []


def test_two_attempts_of_one_job_name_the_same_message_and_say_so() -> None:
    # A retry re-runs under the SAME job, so this is job-level attribution: both turns
    # are stated, and neither is presented as the attempt that survived.
    path = [_message("msg-assistant", "job-1")]
    assert [entry["turnId"] for entry in _turns([_turn("turn-a", "job-1"), _turn("turn-b", "job-1")], path)] == [
        "turn-a",
        "turn-b",
    ]


def test_no_turns_states_no_member_and_the_bound_is_enforced() -> None:
    assert _turns((), [_message("msg-assistant", "job-1")]) == []
    path = [_message("msg-assistant", "job-1")]
    turns = [_turn(f"turn-{index}", "job-1") for index in range(TOOL_TURN_LINK_MAX + 5)]
    assert len(_turns(turns, path)) == TOOL_TURN_LINK_MAX


def test_the_attempt_is_the_turns_own_and_never_claimed_for_the_message() -> None:
    # A3: expose attempt precision only where Core records it. The turn records its
    # attempt; the MESSAGE records only its job, so publishing the turn's attempt must
    # not be read as the message belonging to that attempt.
    path = [_message("msg-assistant", "job-1")]
    [entry] = _turns([_turn("turn-a", "job-1")], path)
    assert entry["generationAttemptId"] == "job-1.attempt-1"
    assert entry["generationJobId"] == "job-1"


def test_the_bound_keeps_the_newest_turns_on_the_path() -> None:
    """A long conversation keeps its newest visible turns, not its oldest turns anywhere.

    The bound used to be taken over every turn of the conversation BEFORE the path filter,
    so once 256 older turns existed -- on other branches, or superseded -- the turns the
    reader can actually see were cut.
    """
    path = [_message("msg-old", "job-old"), _message("msg-new", "job-new")]
    turns = [_turn(f"turn-off-path-{index}", "job-elsewhere") for index in range(TOOL_TURN_LINK_MAX)]
    turns += [_turn(f"turn-old-{index}", "job-old") for index in range(TOOL_TURN_LINK_MAX)]
    turns.append(_turn("turn-newest", "job-new"))
    linked = _turns(turns, path)
    assert len(linked) == TOOL_TURN_LINK_MAX
    assert linked[-1]["turnId"] == "turn-newest"
    assert linked[0]["turnId"] == "turn-old-1"  # the oldest one on the path is the one cut
    assert all(entry["generationJobId"] != "job-elsewhere" for entry in linked)
