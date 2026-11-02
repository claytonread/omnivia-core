"""R151.L8: a stored oversized turn never makes the conversation unreadable.

`chat.snapshot` keeps the newest path messages that fit one bounded reply -- measured as
the canonical JSON the OVC1 frame carries -- and says when older ones were left out;
`MessagePageQuery` (in `test_chat_query.py`) reads them back. A message is never
shortened: one too large for any reply is a typed `size_limit_exceeded`.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from omnivia_core_runtime.service import chat_snapshot, chat_submit
from omnivia_core_runtime.service.chat_snapshot import REPLY_BUDGET_BYTES
from omnivia_core_runtime.service.operations import OperationError
from omnivia_core_runtime.service.ovc1 import MAXIMUM_JSON_BYTES, encode_frame
from omnivia_core_runtime.storage.chat import MessageFeedback, frame_safe_payload
from test_chat_snapshot import (
    BASE_US,
    CONVERSATION_ID,
    PRINCIPAL,
    WORKSPACE_ID,
    _branch,
    _conforms,
    _inputs,
    _message,
    _part,
    _snapshot,
    _Store,
)

from omnivia_core.contracts.v1.canonical_json import canonical_bytes

_TEXT_BYTES = 300_000


def _chain(count: int, *, text_bytes: int = _TEXT_BYTES, first_parent: str | None = None) -> dict[str, Any]:
    """`count` messages, each one large text part, the last of them the branch head."""
    path, parts = [], {}
    parent = first_parent
    for index in range(count):
        message_id = f"msg-big-{index:03d}"
        path.append(_message(message_id, index + 1, parent_message_id=parent))
        parts[message_id] = (_part(message_id, 0, payload={"text": f"{index:03d}" + "x" * text_bytes}),)
        parent = message_id
    return {
        "path": tuple(path),
        "parts_by_message_id": parts,
        "branch": _branch(initial_head_message_id=path[0].message_id, current_head_message_id=parent),
        "generation_job_ids": (),
    }


def _ids(snapshot: dict[str, Any] | Any) -> list[str]:
    return [message["messageId"] for message in snapshot["path"]["messages"]]


def test_the_budget_is_the_frame_less_room_for_the_envelope() -> None:
    assert REPLY_BUDGET_BYTES == MAXIMUM_JSON_BYTES - 64 * 1024


def test_a_path_larger_than_one_reply_keeps_the_newest_messages_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = dict(_snapshot(monkeypatch, _Store({}), _inputs(**_chain(20))))
    kept = _ids(snapshot)
    # The newest, contiguous back from the head, as many as fit and not one more.
    assert kept == [f"msg-big-{index:03d}" for index in range(20 - len(kept), 20)]
    assert 1 < len(kept) < 20
    assert snapshot["pathTruncated"] is True
    assert snapshot["path"]["messages"][0]["parentMessageId"] == f"msg-big-{20 - len(kept) - 1:03d}"
    size = len(canonical_bytes(snapshot))
    assert size <= REPLY_BUDGET_BYTES
    one_more = len(canonical_bytes(snapshot["path"]["messages"][0])) + 1
    assert size + one_more > REPLY_BUDGET_BYTES
    # Every message kept whole, and the reply frame carries it.
    assert all(len(message["parts"][0]["payload"]["text"]) == 3 + _TEXT_BYTES for message in snapshot["path"]["messages"])
    encode_frame({"result": snapshot})
    _conforms(snapshot)


def test_a_path_that_fits_is_whole_and_states_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _snapshot(monkeypatch, _Store({}), _inputs(**_chain(3)))
    assert _ids(snapshot) == ["msg-big-000", "msg-big-001", "msg-big-002"]
    assert "pathTruncated" not in snapshot


def test_a_path_the_read_cut_short_is_stated_even_when_it_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    # The storage read stops at 1024 messages; its oldest then still names a parent.
    snapshot = _snapshot(monkeypatch, _Store({}), _inputs(**_chain(3, text_bytes=10, first_parent="msg-older")))
    assert _ids(snapshot) == ["msg-big-000", "msg-big-001", "msg-big-002"]
    assert snapshot["pathTruncated"] is True


def test_feedback_follows_the_messages_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    def feedback(message_id: str) -> MessageFeedback:
        return MessageFeedback(
            workspace_id=WORKSPACE_ID,
            conversation_id=CONVERSATION_ID,
            message_id=message_id,
            actor_id=PRINCIPAL,
            reaction="helpful",
            reasons=(),
            note=None,
            schema_version=1,
            version=1,
            created_at_us=BASE_US,
            updated_at_us=BASE_US,
        )

    chain = _chain(20)
    rows = (feedback("msg-big-000"), feedback("msg-big-019"))
    snapshot = _snapshot(monkeypatch, _Store({}), _inputs(**chain, message_feedback=rows))
    assert [row["messageId"] for row in snapshot["messageFeedback"]] == ["msg-big-019"]
    _conforms(snapshot)

    only_dropped = _snapshot(monkeypatch, _Store({}), _inputs(**chain, message_feedback=rows[:1]))
    assert "messageFeedback" not in only_dropped


def test_a_head_too_large_for_any_reply_is_a_typed_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_snapshot, "REPLY_BUDGET_BYTES", 200_000)
    with pytest.raises(OperationError) as refused:
        _snapshot(monkeypatch, _Store({}), _inputs(**_chain(2)))
    assert refused.value.code == "size_limit_exceeded"
    assert "select or create another branch" in refused.value.message


def test_a_snapshot_already_over_budget_without_messages_is_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chat_snapshot, "REPLY_BUDGET_BYTES", 100)
    with pytest.raises(OperationError) as refused:
        _snapshot(monkeypatch, _Store({}), _inputs(**_chain(1, text_bytes=1)))
    assert refused.value.code == "size_limit_exceeded"
    assert "before any message is added" in refused.value.message


# --- L8 refute: what the frame cannot encode is never stored, and never drops a reply ---


@pytest.mark.parametrize(
    "payload",
    [{"n": 2**53 + 1}, {"deep": json.loads("[" * 60 + "]" * 60)}],
    ids=["inexact-integer", "too-deep"],
)
def test_a_part_payload_a_reply_cannot_carry_is_refused_where_it_is_written(payload: dict[str, Any]) -> None:
    assert not frame_safe_payload(payload)
    with pytest.raises(OperationError) as refused:
        chat_submit._part({"type": "x.probe", "payload": payload}, 0)
    assert refused.value.code == "invalid_request"
    assert frame_safe_payload({"deep": json.loads("[" * 40 + "]" * 40)})


def test_a_stored_part_no_reply_can_encode_is_a_typed_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = _chain(2, text_bytes=1)
    head = chain["path"][-1].message_id
    chain["parts_by_message_id"][head] = (_part(head, 0, payload={"n": 2**53 + 1}),)
    with pytest.raises(OperationError) as refused:
        _snapshot(monkeypatch, _Store({}), _inputs(**chain))
    assert refused.value.code == "internal_non_recoverable"
