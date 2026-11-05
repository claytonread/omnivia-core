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
    assert previews(seeded) == [  # citation order: B, A, wiki
        (LINK_PREVIEW_PART_TYPE, {"title": "Download Node.js", "siteName": "nodejs.org", "url": B}),
        (LINK_PREVIEW_PART_TYPE, {"title": "Node.js 24.0.0", "siteName": "nodejs.org", "url": A}),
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
    # 004 was committed unopened by the first search and opened by the second:
    # opened in any search counts, so it is the first opened-and-cited source.
    assert webs == [{"title": "T 004", "url": "https://a.example/004"}]


def test_link_previews_follow_citation_order_and_the_web_preview_is_the_first_cited_opened() -> None:
    sources = [cited(f"https://a.example/{n:03d}", opened=n in (1, 2)) for n in range(4)]
    text = "[x](https://a.example/002) [y](https://a.example/000) <https://a.example/001>"
    derived = source_preview_parts([search(*sources)], text)
    assert [payload["url"][-3:] for kind, payload in derived if kind == LINK_PREVIEW_PART_TYPE] == ["002", "000", "001", "003"]
    assert [payload["url"][-3:] for kind, payload in derived if kind == WEB_PREVIEW_PART_TYPE] == ["002"]


@pytest.mark.parametrize(
    "text",
    [
        f"<!-- [hidden]({A}) -->",
        f"![image]({A})",
        f"\\[escaped]({A})",
        f"`[code]({A})`",
        # Code spans of any backtick length; fences of either character and any length.
        f"``[code `x`]({A})``",
        f"\n~~~\n[code]({A})\n~~~",
        f"\n````\n```\n[code]({A})\n```\n````",
        # An odd run of backslashes escapes the bracket; escapes close nothing and open no autolink.
        f"\\\\\\[escaped]({A})",
        f"[escaped\\]({A})",
        f"\\<{A}>",
        # A reference link needs its definition, and a definition alone is no link.
        f"[text][nowhere]\n\n[ref]: {A}",
        f"\n\n[ref]: {A}",
    ],
)
def test_a_link_the_reader_never_sees_cites_nothing(seeded: Any, text: str) -> None:
    run(seeded, Scripted(search_stream({"sources": SOURCES}, f"Answer. {text}")))
    assert previews(seeded) == []


@pytest.mark.parametrize(
    "text",
    [
        # An even run of backslashes escapes only itself, so the link is seen.
        f"\\\\[seen]({A})",
        # A reference link with its definition, in each CommonMark form.
        f"[seen][ref]\n\n[ref]: {A}",
        f"[seen][REF]\n\n[ref]: <{A}> \"title\"",
        f"[ref][]\n\n[ref]: {A}",
        f"[ref]\n\n[ref]: {A}",
    ],
)
def test_a_link_the_reader_sees_cites_its_source(seeded: Any, text: str) -> None:
    run(seeded, Scripted(search_stream({"sources": SOURCES}, f"Answer. {text}")))
    assert previews(seeded) == [
        (LINK_PREVIEW_PART_TYPE, {"title": "Node.js 24.0.0", "siteName": "nodejs.org", "url": A}),
        (WEB_PREVIEW_PART_TYPE, {"title": "Node.js 24.0.0", "url": A}),
    ]


@pytest.mark.parametrize(
    "text",
    [
        # 31OCT-2: Markdown renders these as code, raw HTML or an unreferenced footnote, never a link.
        f"\n\n    [hidden]({A})\n",
        f"\n\n<div>\n[hidden]({A})\n</div>\n",
        f"\n\n- ```\n  [hidden]({A})\n  ```\n",
        f"\n\n[^1]: [hidden]({A})\n",
        # r2-link round 2: the three answers c94214c4 regressed against c6c38a06.
        f'\n\n| a | b |\n|---|---|\n| <span title="| `"> [x]({A}) ` | z |\n',
        f"\n\n-:\nx|<!--\n[x]({A})-->\n",
        f"\n\n:-\nx|`\n[x]({A})`\n",
        # r2-link round 2, second pass: a lone `|` is no table header, and a delimiter row on a
        # lazy line starts no table, so no cut drops the backtick that closes the code span.
        f"\n\n|\n-|\nx|`\n[x]({A})`\n",
        f"\n\n|\n-|\n`<{A}>|`\n",
        f"\n\n>`\n-|\n[x]({A})|`\n",
        f"\n\n-|\n`|[x]({A})\n|\n-|\n-|`\n",
    ],
)
def test_a_link_markdown_does_not_render_gives_no_preview(seeded: Any, text: str) -> None:
    run(seeded, Scripted(search_stream({"sources": SOURCES}, f"Answer.{text}")))
    assert status(seeded).state == "succeeded", status(seeded)
    assert previews(seeded) == []


def test_a_source_spelt_as_the_rendered_href_is_previewed(seeded: Any) -> None:
    # `[M](https://a.example/München)` renders with the href `https://a.example/M%C3%BCnchen`,
    # exactly this source's URL, so Open reaches the URL the link names.
    encoded = "https://a.example/M%C3%BCnchen"
    sources = [source(encoded, "München", "a.example", opened=True)]
    run(seeded, Scripted(search_stream({"sources": sources}, "See [M](https://a.example/München).")))
    assert previews(seeded) == [
        (LINK_PREVIEW_PART_TYPE, {"title": "München", "siteName": "a.example", "url": encoded}),
        (WEB_PREVIEW_PART_TYPE, {"title": "München", "url": encoded}),
    ]


def test_a_preview_is_the_url_the_rendered_link_names(seeded: Any) -> None:
    # Markdown renders `&amp;` in a destination as `&`. A source spelt with a literal
    # `&amp;` is not the rendered link's URL, however the answer writes it; the
    # source spelt with `&` is, so only it is cited and previewed.
    literal = "https://a.example/l?x=1&amp;y=2"
    decoded = "https://a.example/d?x=1&y=2"
    sources = [source(literal, "Literal", "a.example", opened=True), source(decoded, "Decoded", "a.example", opened=True)]
    text = "See [l](https://a.example/l?x=1&amp;y=2) and [d](https://a.example/d?x=1&amp;y=2)."
    run(seeded, Scripted(search_stream({"sources": sources}, text)))
    assert status(seeded).state == "succeeded", status(seeded)
    assert previews(seeded) == [
        (LINK_PREVIEW_PART_TYPE, {"title": "Decoded", "siteName": "a.example", "url": decoded}),
        (WEB_PREVIEW_PART_TYPE, {"title": "Decoded", "url": decoded}),
    ]


def test_a_source_markdown_would_re_encode_gives_no_preview() -> None:
    # WHATWG keeps these as written, but Markdown's href percent-encodes `|`, `[`,
    # `]` and a bare `%`, so Open would reach a URL the rendered link did not name.
    re_encoded = ["https://a.example/a|b", "https://a.example/?f[a]=1", "https://a.example/100%"]
    for url in re_encoded:
        validate_registered_payload(WEB_PREVIEW_PART_TYPE, {"title": "T", "url": url})
    kept = "https://a.example/a%7Cb"
    derived = source_preview_parts([search(*(cited(url, opened=True) for url in [*re_encoded, kept]))])
    assert derived == [
        (LINK_PREVIEW_PART_TYPE, {"title": "T 7Cb", "siteName": "a.example", "url": kept}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T 7Cb", "url": kept}),
    ]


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
        # Platform's WHATWG parser reads these as an IP or punycodes them.
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://127.1/x"}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://1.2.3/x"}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://bücher.example/"}),
        (LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": "bücher.example", "url": "https://bücher.example/"}),
    ],
)
def test_the_preview_validators_refuse(part_type: str, payload: dict[str, Any]) -> None:
    with pytest.raises(PartPayloadInvalid):
        validate_registered_payload(part_type, payload)


def test_the_preview_validators_accept_the_produced_shapes() -> None:
    validate_registered_payload(LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": "a.example", "url": "https://a.example/x"})
    validate_registered_payload(WEB_PREVIEW_PART_TYPE, {"title": "T", "url": "https://a.example/x"})


# Platform opens a preview only when its URL text is already its WHATWG href,
# drops any other spelling, and refuses the whole view when one does not parse.
@pytest.mark.parametrize(
    ("url", "canonical"),
    [
        # Upper-case hosts, which WHATWG lower-cases.
        ("https://EXAMPLE.com/x", False),
        ("https://Docs.Example.com/x", False),
        # An explicit port, even the default one, which WHATWG drops.
        ("https://a.example:443/x", False),
        ("https://a.example:/x", False),
        # Dot segments, plain or percent-encoded, which WHATWG resolves.
        ("https://a.example/a/%2e%2e/b", False),
        ("https://a.example/a/%2E/b", False),
        ("https://a.example/a/.%2e", False),
        ("https://a.example/a/../b", False),
        ("https://a.example/./b", False),
        ("https://a.example/a/.../b", True),
        # Percent-encoding: kept as written, but a character WHATWG would encode is refused.
        ("https://a.example/a%2fb%2Fc", True),
        ("https://exa%6dple.com/x", False),
        ('https://a.example/a"b', False),
        ("https://a.example/a<b>", False),
        ("https://a.example/a{b}", False),
        ("https://a.example/a`b", False),
        ("https://a.example/a^b", False),
        ("https://a.example/?q='x'", False),
        ("https://a.example/#a`b", False),
        ("https://a.example/ä", False),
        ("https://a.example/?q=ä", False),
        # Punycode: WHATWG encodes Unicode and lower-cases, and throws on a bad label;
        # Core has no UTS-46 tables, so it refuses every `xn--` label.
        ("https://bücher.example/", False),
        ("https://XN--BCHER-KVA.example/", False),
        ("https://xn--zz.example/", False),
        ("https://xn--bcher-kva.example/", False),
        # Trailing dots.
        ("https://example.com./x", False),
        # IPv6.
        ("https://[::1]/", False),
        ("https://[2001:db8::1]/x", False),
        # Decimal, octal and hex IPv4, and a host WHATWG would parse as one and throw.
        ("https://2130706433/", False),
        ("https://0177.0.0.1/", False),
        ("https://0x7f.0.0.1/", False),
        ("https://0x7f000001/", False),
        ("https://example.0xff/", False),
        ("https://example.0x/", False),
        ("https://0x7f.example/", True),
        ("https://a.0xg/", True),
        # No path, which WHATWG adds.
        ("https://a.example", False),
        ("https://a.example?q", False),
        ("https://a.example#f", False),
        # Query and fragment are kept.
        ("https://a.example/x?q=1&r=two#frag", True),
        ("https://a.example/?", True),
        ("https://a.example/#", True),
        ("https://a.example/x?q=%C3%A4#a?b#c", True),
    ],
)
def test_a_preview_url_is_already_its_whatwg_href(url: str, canonical: bool) -> None:
    host = url.split("/")[2].split(":")[0].lower()
    for part_type, payload in (
        (LINK_PREVIEW_PART_TYPE, {"title": "T", "siteName": host, "url": url}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T", "url": url}),
    ):
        if canonical:
            validate_registered_payload(part_type, payload)
        else:
            with pytest.raises(PartPayloadInvalid):
                validate_registered_payload(part_type, payload)


def test_a_preview_keeps_its_source_url_exactly() -> None:
    url = "https://a.example/x?q=1&r=two#frag"
    noncanonical = "https://A.example/y"
    derived = source_preview_parts([search(cited(url, opened=True), cited(noncanonical, opened=True))])
    assert derived == [
        (LINK_PREVIEW_PART_TYPE, {"title": "T rag", "siteName": "a.example", "url": url}),
        (WEB_PREVIEW_PART_TYPE, {"title": "T rag", "url": url}),
    ]
