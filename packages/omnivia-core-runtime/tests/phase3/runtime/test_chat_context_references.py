"""D6 slice 2: governed records a user's message names as context.

SubmitMessage resolves each `{referenceId, sourceRevision}` under the author's
label-permission view at the submit instant, writes the Core-authored
`context.reference` part, and the generation pins exactly those records into the
turn's memory selection, with or without the "Use my memory" directive.
"""

from __future__ import annotations

import hashlib
from typing import Any

import test_chat_memory_context as mc
import test_chat_request_manifest as base
from omnivia_core_runtime.service.chat_memory_context import (
    MEMORY_PROMPT_HEADER,
    read_lineage,
    select_memory,
)
from omnivia_core_runtime.service.chat_part_registry import (
    CONTEXT_REFERENCE_PART_TYPE,
    MEMORY_REQUEST_PART_TYPE,
)
from test_chat_direction_continuation import Scripted, run, status
from test_chat_memory_context import corpus
from test_chat_tool_call_part import owned, seeded

__all__ = ["corpus", "owned", "seeded"]


def _ref(identity: dict[str, Any]) -> dict[str, str]:
    return {"referenceId": identity["record_id"], "sourceRevision": identity["version"]}



def _name(holder: Any, identities: list[dict[str, Any]], *, text: str, memory: bool = False) -> None:
    payload = {
        "references": [
            {"id": f"ref-{n}", **_ref(identity), "label": "named"} for n, identity in enumerate(identities, start=1)
        ]
    }
    rows = [("text", "standard", {"text": text}), (CONTEXT_REFERENCE_PART_TYPE, "standard", payload)]
    if memory:
        rows.insert(0, (MEMORY_REQUEST_PART_TYPE, "internal", {}))
    with base.writer(holder) as writer:
        for index, (part_type, visibility, part_payload) in enumerate(rows, start=1):
            writer.append_message_part(
                part_id=f"trigger-d6b-{index}",
                message_id=base.TRIGGER_MESSAGE_ID,
                conversation_id=base.CONVERSATION_ID,
                part_index=index,
                part_type=part_type,
                schema_version=1,
                visibility=visibility,
                payload=part_payload,
                provenance="system" if part_type == CONTEXT_REFERENCE_PART_TYPE else "human",
                content_hash="sha256:" + hashlib.sha256(f"d6b-{index}".encode()).hexdigest(),
                created_at_us=base.BASE_US + 150 + index,
            )


def _lineage(holder: Any) -> Any:
    return read_lineage(holder.connection, workspace_id=base.WORKSPACE_ID, generation_job_id=status(holder).generation_job_id)


def test_a_named_record_alone_reaches_the_provider_without_the_memory_toggle(
    seeded: Any, corpus: dict[str, Any]
) -> None:
    _name(seeded, [corpus["tea"]], text="Summarise this espresso note.")
    mc.SEEN.clear()
    run(seeded, Scripted(mc.answer_stream("Green tea in the afternoon.")))
    assert status(seeded).state == "succeeded", status(seeded)
    lineage = _lineage(seeded)
    # Only the named record: the espresso records match "espresso" but were not asked for.
    assert [record.record_id for record in lineage.selected] == [corpus["tea"]["record_id"]]
    block = [text for text in mc._prompt_texts(mc.SEEN[0]) if MEMORY_PROMPT_HEADER in text]
    assert len(block) == 1 and "green tea" in block[0] and "Ona Coffee" not in block[0]
    shown = [kind for kind, _ in mc.committed(seeded)]
    assert "memory.reference" in shown


def test_named_records_come_first_and_memory_matches_fill_the_rest(seeded: Any, corpus: dict[str, Any]) -> None:
    _name(seeded, [corpus["tea"]], text=mc.ASKED, memory=True)
    run(seeded, Scripted(mc.answer_stream()))
    selected = [record.record_id for record in _lineage(seeded).selected]
    assert selected[0] == corpus["tea"]["record_id"]
    assert corpus["roaster"]["record_id"] in selected and corpus["grinder"]["record_id"] in selected


def test_a_named_record_no_longer_current_is_dropped_not_substituted(seeded: Any, corpus: dict[str, Any]) -> None:
    _name(seeded, [corpus["superseded_old"]], text="What did I say about espresso?")
    run(seeded, Scripted(mc.answer_stream("Nothing named.")))
    assert _lineage(seeded).selected == ()


def test_select_memory_without_match_returns_only_pinned(seeded: Any, corpus: dict[str, Any]) -> None:
    pinned = ((corpus["tea"]["record_id"], corpus["tea"]["version"]),)
    picked = select_memory(
        seeded.connection,
        workspace_id=base.WORKSPACE_ID,
        principal_id=base.ACTOR_ID,
        resolution_instant_us=base.BASE_US + 10**12,
        terms=("espresso",),
        pinned=pinned,
        match=False,
    )
    assert [record.record_id for record in picked] == [corpus["tea"]["record_id"]]
    assert picked[0].score == 0.0
