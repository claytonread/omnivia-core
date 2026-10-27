"""D2 ADR §3.2: `research.report`, counted by Core from committed facts.

A `research.request` on the trigger turn adds fixed Core copy asking for a
researched, sectioned answer. At the answer's commit, Core builds the report
from the committed answer's level-2 headings and the same message's committed
`web.search` sources: per-section cited-source counts and the distinct sources
read. No number is one the model stated, and no report is inferred from a
prompt.
"""

from __future__ import annotations

import hashlib
from typing import Any

import omnivia_core_runtime.service.chat_generation_executor as executor_module
import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.service.chat_generation_executor import (
    RESEARCH_REQUEST_INSTRUCTION,
    research_report_part,
)
from omnivia_core_runtime.service.chat_part_registry import (
    RESEARCH_REPORT_PART_TYPE,
    RESEARCH_REQUEST_PART_TYPE,
    WEB_SEARCH_PART_TYPE,
    PartPayloadInvalid,
    validate_registered_payload,
)
from test_chat_direction_continuation import Scripted, run, status
from test_chat_tool_call_part import (
    owned,
    parts,
    provider_context_through_assistant,
    seeded,
)
from test_chat_web_search_sources import SOURCES, WIKI, A, B, C, search_stream

__all__ = ["owned", "seeded"]

ANSWER = (
    "Intro line.\n\n"
    f"## Release status\nNode 24 is current ([notes]({A})); see also [downloads]({B}).\n\n"
    "```\n## not a heading inside code\n```\n"
    f"## Where to get it\nUse the [download page]({B}) or [GitHub]({C}).\n\n"
    "## Caveats\nNo sources here."
)


def request_research(holder: Any) -> None:
    with base.writer(holder) as writer:
        writer.append_message_part(
            part_id="trigger-research-request",
            message_id=base.TRIGGER_MESSAGE_ID,
            conversation_id=base.CONVERSATION_ID,
            part_index=1,
            part_type=RESEARCH_REQUEST_PART_TYPE,
            schema_version=1,
            visibility="internal",
            payload={},
            provenance="human",
            content_hash="sha256:" + hashlib.sha256(b"research-request").hexdigest(),
            created_at_us=base.BASE_US + 150,
        )


def committed(holder: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(part.part_type, dict(part.payload)) for part in parts(holder)]


def report(holder: Any) -> dict[str, Any] | None:
    found = [payload for kind, payload in committed(holder) if kind == RESEARCH_REPORT_PART_TYPE]
    assert len(found) <= 1
    return found[0] if found else None


def test_a_requested_researched_answer_commits_core_counted_sections(seeded: Any) -> None:
    request_research(seeded)
    run(seeded, Scripted(search_stream({"sources": SOURCES}, ANSWER)))
    assert status(seeded).state == "succeeded", status(seeded)
    assert report(seeded) == {
        "title": "Research report",
        "sections": [
            {
                "id": "section-1",
                "heading": "Release status",
                "state": "done",
                "sources": 2,
                "preview": "Node 24 is current (notes); see also downloads.",
            },
            {
                "id": "section-2",
                "heading": "Where to get it",
                "state": "done",
                "sources": 2,
                "preview": "Use the download page or GitHub.",
            },
            {"id": "section-3", "heading": "Caveats", "state": "done", "sources": 0, "preview": "No sources here."},
        ],
        "sourcesRead": len({source["url"] for source in SOURCES}),
    }
    kinds = [kind for kind, _ in committed(seeded)]
    assert kinds.index("text") < kinds.index(WEB_SEARCH_PART_TYPE) < kinds.index(RESEARCH_REPORT_PART_TYPE)


def test_without_the_directive_there_is_never_a_report(seeded: Any) -> None:
    run(seeded, Scripted(search_stream({"sources": SOURCES}, ANSWER + "\nPlease make this a research report.")))
    assert report(seeded) is None


def test_a_request_with_no_committed_sources_or_no_sections_has_no_report(seeded: Any) -> None:
    request_research(seeded)
    run(seeded, Scripted(search_stream({}, ANSWER)))
    assert report(seeded) is None
    search = (WEB_SEARCH_PART_TYPE, {"query": "q", "state": "complete", "sources": [{"url": A}]})
    assert research_report_part("No headings at all.\n### Only level three", [search]) is None


def test_counts_are_cited_committed_sources_only_and_bounded() -> None:
    search = (WEB_SEARCH_PART_TYPE, {"query": "q", "state": "complete", "sources": [{"url": A}, {"url": WIKI}]})
    text = (
        f"## One\n[a]({A}) [a again]({A}) [not committed](https://other.example/x) <!-- [hidden]({WIKI}) -->\n"
        + "".join(f"## H{n}\nbody\n" for n in range(2, 20))
    )
    built = research_report_part(text, [search])
    assert built is not None
    _, payload = built
    assert payload["sections"][0]["sources"] == 1  # distinct, committed, visible links only
    assert len(payload["sections"]) == 12
    assert payload["sourcesRead"] == 2


def test_headings_and_previews_are_plain_bounded_text() -> None:
    search = (WEB_SEARCH_PART_TYPE, {"query": "q", "state": "complete", "sources": [{"url": A}]})
    long_heading = "Ä" * 200
    _, payload = research_report_part(f"## **Bold** `code` heading ##\n{'word ' * 200}\n## {long_heading}\n", [search]) or (None, {})
    first, second = payload["sections"]
    assert first["heading"] == "Bold code heading"
    assert len(first["preview"].encode()) <= 240 and "word" in first["preview"]
    assert len(second["heading"].encode()) <= 160
    validate_registered_payload(RESEARCH_REPORT_PART_TYPE, payload)


def test_the_request_adds_fixed_core_copy_only_on_the_asking_turn(seeded: Any) -> None:
    request_research(seeded)
    run(seeded, Scripted(search_stream({"sources": SOURCES}, ANSWER)))
    asking = executor_module._provider_context(
        seeded.connection,
        workspace_id=base.WORKSPACE_ID,
        conversation_id=base.CONVERSATION_ID,
        branch_id=base.BRANCH_ID,
        trigger_message_id=base.TRIGGER_MESSAGE_ID,
        blobs_root=None,
    )
    assert asking.messages[-1]["parts"][-1] == {"kind": "text", "text": RESEARCH_REQUEST_INSTRUCTION}
    context = provider_context_through_assistant(seeded)
    assert RESEARCH_REQUEST_INSTRUCTION not in str(context.messages)
    assert "Research report" not in str(context.messages)  # the report never reaches the model


@pytest.mark.parametrize(
    "change",
    [
        {"title": "Model-chosen title"},
        {"sections": []},
        {"sourcesRead": 201},
        {"sources": 21},
        {"state": "writing"},
        {"id": "section-9"},
        {"heading": " padded"},
        {"heading": "a\u0085b"},
        {"preview": ""},
        {"extra": 1},
    ],
)
def test_the_registry_refuses_anything_core_would_not_produce(change: dict[str, Any]) -> None:
    section = {"id": "section-1", "heading": "H", "state": "done", "sources": 1, "preview": "p"}
    payload: dict[str, Any] = {"title": "Research report", "sections": [section], "sourcesRead": 1}
    validate_registered_payload(RESEARCH_REPORT_PART_TYPE, payload)
    if set(change) & {"title", "sections", "sourcesRead"}:
        payload = payload | change
    else:
        payload = payload | {"sections": [section | change]}
    with pytest.raises(PartPayloadInvalid):
        validate_registered_payload(RESEARCH_REPORT_PART_TYPE, payload)
    validate_registered_payload(RESEARCH_REQUEST_PART_TYPE, {})
    with pytest.raises(PartPayloadInvalid):
        validate_registered_payload(RESEARCH_REQUEST_PART_TYPE, {"title": "x"})


def test_a_preview_keeps_inline_code_words_and_clips_at_a_word_with_an_ellipsis() -> None:
    search = (WEB_SEARCH_PART_TYPE, {"query": "q", "state": "complete", "sources": [{"url": A}]})
    body = "V8 13.6 adds `Float16Array` and `RegExp.escape`.\n```\nnot this\n```\n" + "upgrade " * 60
    built = research_report_part(f"## Changes\n{body}", [search])
    assert built is not None
    preview = built[1]["sections"][0]["preview"]
    assert preview.startswith("V8 13.6 adds Float16Array and RegExp.escape. upgrade")
    assert "not this" not in preview
    assert preview.endswith("upgrade\u2026") and len(preview.encode()) <= 240
