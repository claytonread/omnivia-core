"""D5: `link.preview` and `web.preview`, derived only from committed `web.search` sources.

Both are written at the answer's own commit, from the same message's committed
sources and nothing else: never fetched, no description, presentation-only.
"""

from __future__ import annotations

from typing import Any

import pytest
from omnivia_core_runtime.service.chat_generation_executor import source_preview_parts
from omnivia_core_runtime.service.chat_part_registry import (
    LINK_PREVIEW_MAX_PER_MESSAGE,
    LINK_PREVIEW_PART_TYPE,
    WEB_PREVIEW_PART_TYPE,
    WEB_SEARCH_PART_TYPE,
    PartPayloadInvalid,
    validate_registered_payload,
)
from test_chat_direction_continuation import Scripted, assistant_messages, run, status
from test_chat_tool_call_part import (
    owned,
    parts,
    provider_context_through_assistant,
    seeded,
)
from test_chat_web_search_sources import SOURCES, WIKI, A, B, C, search_stream, source

__all__ = ["owned", "seeded"]


def committed(holder: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(part.part_type, dict(part.payload)) for part in parts(holder)]


def previews(holder: Any) -> list[tuple[str, dict[str, Any]]]:
    return [entry for entry in committed(holder) if entry[0] in {LINK_PREVIEW_PART_TYPE, WEB_PREVIEW_PART_TYPE}]


def test_previews_are_derived_from_the_committed_sources_at_the_answer_commit(seeded: Any) -> None:
    # B is cited but not opened; A is opened and cited; C is not cited.
    text = f"See [B]({B}), then [A]({A}) and [wiki]({WIKI})."
    run(seeded, Scripted(search_stream({"sources": SOURCES}, text)))
    assert status(seeded).state == "succeeded", status(seeded)
    assert previews(seeded) == [
        (LINK_PREVIEW_PART_TYPE, {"title": "Node.js 24.0.0", "siteName": "nodejs.org", "url": A}),
        (LINK_PREVIEW_PART_TYPE, {"title": "Download Node.js", "siteName": "nodejs.org", "url": B}),
        (LINK_PREVIEW_PART_TYPE, {"title": "Node.js (software)", "siteName": "en.wikipedia.org", "url": WIKI}),
        (WEB_PREVIEW_PART_TYPE, {"title": "Node.js 24.0.0", "url": A}),
    ]
    # Every preview field is a field of a committed source of the same message.
    search = next(payload for kind, payload in committed(seeded) if kind == WEB_SEARCH_PART_TYPE)
    committed_sources = {entry["url"]: entry for entry in search["sources"]}
    for _, payload in previews(seeded):
        entry = committed_sources[payload["url"]]
        assert entry["cited"] and payload["title"] == entry["title"]
        assert payload.get("siteName", entry["domain"]) == entry["domain"]
    # One commit: the hash covers them and the part ids are distinct.
    assert len({part.part_id for part in parts(seeded)}) == len(parts(seeded))


def test_an_uncited_source_gives_no_preview(seeded: Any) -> None:
    run(seeded, Scripted(search_stream({"sources": SOURCES}, f"Only [wiki]({WIKI}).")))
    assert previews(seeded) == [
        (LINK_PREVIEW_PART_TYPE, {"title": "Node.js (software)", "siteName": "en.wikipedia.org", "url": WIKI}),
    ]  # WIKI is cited but not opened, so no web preview; A, B, C are uncited.


def test_no_sources_or_no_citation_gives_no_preview(seeded: Any) -> None:
    run(seeded, Scripted(search_stream({}, f"See [it]({A}).")))
    assert previews(seeded) == []


def test_previews_never_reach_the_model(seeded: Any) -> None:
    run(seeded, Scripted(search_stream({"sources": SOURCES}, f"See [it]({A}).")))
    assert previews(seeded)
    context = provider_context_through_assistant(seeded)
    assert [ref["partType"] for ref in context.manifest_message_refs[-1]["parts"]] == ["text"]


def test_a_crash_replay_commits_the_same_previews_once(seeded: Any) -> None:
    script = search_stream({"sources": SOURCES}, f"See [it]({A}).")
    run(seeded, Scripted(script))
    first = (assistant_messages(seeded)[0].content_hash, previews(seeded))
    run(seeded, Scripted(script))
    assert (assistant_messages(seeded)[0].content_hash, previews(seeded)) == first
    assert len(assistant_messages(seeded)) == 1


def cited(url: str, *, opened: bool = False, domain: str = "a.example") -> dict[str, Any]:
    return {**source(url, f"T {url[-3:]}", domain, opened), "cited": True}


def search(*sources: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return (WEB_SEARCH_PART_TYPE, {"query": "q", "state": "complete", "sources": list(sources)})


def test_the_caps_hold_across_searches() -> None:
    first = [cited(f"https://a.example/{n:03d}") for n in range(6)]
    second = [cited(f"https://a.example/{n:03d}", opened=True) for n in range(4, 12)]
    derived = source_preview_parts([search(*first), search(*second)])
    links = [payload for kind, payload in derived if kind == LINK_PREVIEW_PART_TYPE]
    webs = [payload for kind, payload in derived if kind == WEB_PREVIEW_PART_TYPE]
    assert len(links) == LINK_PREVIEW_MAX_PER_MESSAGE == 8
    assert [link["url"][-3:] for link in links] == [f"{n:03d}" for n in range(8)]  # one per URL, source order
    # The first opened-and-cited source: 004 and 005 were committed unopened first,
    # so the first opened one is 006.
    assert webs == [{"title": "T 006", "url": "https://a.example/006"}]


def test_a_source_platform_would_refuse_gives_no_preview() -> None:
    long_host = ".".join(["a" * 63, "b" * 63, "c"]) + ".example"
    derived = source_preview_parts(
        [
            search(
                cited("https://docs.example.com:8443/x", opened=True, domain="docs.example.com"),
                cited(f"https://{long_host}/x", opened=True, domain=long_host),
                cited(C, domain="github.com"),
            )
        ]
    )
    # The port refuses both previews; the long host refuses only the link preview,
    # whose site name Platform bounds at 128 bytes (a web preview shows the origin).
    assert derived == [
        (LINK_PREVIEW_PART_TYPE, {"title": f"T {C[-3:]}", "siteName": "github.com", "url": C}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T e/x", "url": f"https://{long_host}/x"}),
    ]


@pytest.mark.parametrize(
    ("part_type", "payload"),
    [
        (LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": "a.example", "url": "https://a.example/", "description": "d"}),
        (LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": "b.example", "url": "https://a.example/"}),
        (LINK_PREVIEW_PART_TYPE, {"title": "T", "url": "https://a.example/"}),
        (LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": "a.example", "url": "http://a.example/"}),
        (LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": "127.0.0.1", "url": "https://127.0.0.1/"}),
        (LINK_PREVIEW_PART_TYPE, {"title": " T", "siteName": "a.example", "url": "https://a.example/"}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://a.example:444/"}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://user@a.example/"}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://localhost/"}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://a.example/", "description": "d"}),
        (WEB_PREVIEW_PART_TYPE, {"title": "x" * 257, "url": "https://a.example/"}),
    ],
)
def test_the_preview_validators_refuse(part_type: str, payload: dict[str, Any]) -> None:
    with pytest.raises(PartPayloadInvalid):
        validate_registered_payload(part_type, payload)


def test_the_preview_validators_accept_the_produced_shapes() -> None:
    validate_registered_payload(LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": "a.example", "url": "https://a.example:443/x"})
    validate_registered_payload(WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://a.example/x"})
