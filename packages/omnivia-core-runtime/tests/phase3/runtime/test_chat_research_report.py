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
import json
import random
import re
import subprocess
import sys
import time
import unicodedata
from collections.abc import Callable
from typing import Any

import omnivia_core_runtime.service.chat_generation_executor as executor_module
import pytest
import test_chat_request_manifest as base
from omnivia_core_runtime.service.chat_generation_executor import (
    MAX_RESPONSE_TEXT_BYTES,
    RESEARCH_REQUEST_INSTRUCTION,
    research_report_part,
    source_preview_parts,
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


def _sections(text: str, urls: tuple[str, ...] = (A, B)) -> list[dict[str, Any]] | None:
    search = (WEB_SEARCH_PART_TYPE, {"query": "q", "state": "complete", "sources": [{"url": url} for url in urls]})
    built = research_report_part(text, [search])
    return None if built is None else built[1]["sections"]


def test_fences_close_only_on_their_own_kind_and_indented_code_is_not_a_fence() -> None:
    mixed = f"## One\n```\n~~~\n## Inside code\n```\n## Two\n[a]({A})\n## Three\n[b]({B})"
    assert [(s["heading"], s["sources"]) for s in _sections(mixed) or []] == [("One", 0), ("Two", 1), ("Three", 1)]
    indented = "## One\n    ```\n## Two\n## Three"
    assert [s["heading"] for s in _sections(indented) or []] == ["One", "Two", "Three"]
    assert _sections("## One\n```\n[a](" + A + ")\n```")[0]["sources"] == 0  # type: ignore[index]


def test_a_reference_link_counts_in_its_own_section_wherever_its_definition_is() -> None:
    text = f"## One\nSee [notes][1].\n## Two\nNone here.\n\n[1]: {A}"
    assert [(s["heading"], s["sources"]) for s in _sections(text) or []] == [("One", 1), ("Two", 0)]


def test_a_heading_or_link_inside_an_html_comment_is_neither_a_section_nor_a_citation() -> None:
    text = f"## Visible\nx\n<!--\n## Hidden\nsee [a]({A})\n-->"
    assert [(s["heading"], s["sources"]) for s in _sections(text) or []] == [("Visible", 0)]


@pytest.mark.parametrize(
    ("line", "heading"),
    [("## Notes on C#", "Notes on C#"), ("##\tTabbed", "Tabbed"), ("   ## Indented", "Indented"), ("## Closed ##", "Closed")],
)
def test_headings_follow_commonmark_atx_level_two(line: str, heading: str) -> None:
    assert [s["heading"] for s in _sections(f"{line}\nbody") or []] == [heading]


def test_only_newlines_end_lines_and_bom_never_reaches_the_payload() -> None:
    assert _sections("see this ## Fake\nx") is None
    sections = _sections("## ﻿Title\n﻿Body text")
    assert sections is not None and sections[0]["heading"] == "Title" and sections[0]["preview"] == "Body text"
    with pytest.raises(PartPayloadInvalid):
        validate_registered_payload(
            RESEARCH_REPORT_PART_TYPE,
            {"title": "Research report", "sections": [{"id": "section-1", "heading": "a﻿b", "state": "done", "sources": 0}], "sourcesRead": 1},
        )


def test_a_preview_carries_no_url_html_or_reference_definition() -> None:
    body = (
        "See <https://evil.example/p> or https://bare.example and www.w.example "
        '<a href="https://h.example">h</a> [ref][1] and [Foo](https://en.wikipedia.org/wiki/Foo_(bar)).\n\n'
        "[1]: https://ref.example"
    )
    preview = (_sections(f"## S\n{body}") or [{}])[0]["preview"]
    assert "http" not in preview and "www." not in preview and "<" not in preview and ")" not in preview.replace("(", "")
    assert "ref" in preview and "Foo" in preview


def test_a_count_past_its_bound_gives_no_report_rather_than_a_false_number() -> None:
    urls = tuple(f"https://a.example/{n}" for n in range(21))
    assert _sections("## Many\n" + " ".join(f"[x]({u})" for u in urls), urls) is None


def test_clipping_a_very_long_section_is_linear() -> None:
    import time

    started = time.monotonic()
    sections = _sections("## Long\n" + "é" * 1_000_000)
    assert sections is not None and len(sections[0]["preview"].encode()) <= 240
    assert time.monotonic() - started < 2.0


#: The report scan before T11, verbatim, kept only as the oracle for short text. It is
#: quadratic in a line three ways: the lazy heading rescanned its spaces at every
#: character, every `[` rescanned to its line's `]`, and CPython's NFC reorders a run of
#: combining marks by insertion sort. A 64 KiB answer took over 20 s at commit.
_QUADRATIC_HEADING = re.compile(r"^ {0,3}##(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
_QUADRATIC_LINK = re.compile(r"!?\[([^\]\n]*)\](?:\((?:[^()\n]|\([^()\n]*\))*\)|\[[^\]\n]*\])")
_QUADRATIC_DEFINITION = re.compile(r"^ {0,3}\[[^\]\n]+\]:.*$", re.MULTILINE)
_QUADRATIC_URL_OR_TAG = re.compile(r"<[^<>\n]*>|\b(?:https?|ftp)://\S+|\bwww\.\S+")
_QUADRATIC_CONTROL = re.compile("[\\u0000-\\u001f\\u007f-\\u009f\\ufeff]")
_SEARCH = (
    WEB_SEARCH_PART_TYPE,
    {"query": "q", "state": "complete", "sources": [{**source, "cited": True} for source in SOURCES]},
)
_HEADED = "## S\n"
#: Answers no larger than `n` bytes. The first two are the shapes found on 31 Oct; the
#: last eight are the citation scanner's own worst cases.
_SHAPES: dict[str, Callable[[int], str]] = {
    "a `[` run": lambda n: _HEADED + "[" * (n - 5),
    "a heading with a space run": lambda n: "## a" + " " * (n - 11) + "b\nbody",
    "a heading with a tab run": lambda n: "## a" + "\t" * (n - 11) + "b\nbody",
    "a heading closed after a space run": lambda n: "## a" + " " * (n - 11) + "#\nbody",
    "a heading of `[`": lambda n: "## " + "[" * (n - 8) + "\nbody",
    "an `![` run": lambda n: _HEADED + "![" * ((n - 5) // 2),
    "unclosed references": lambda n: _HEADED + "[a][" + "[" * (n - 9),
    "unclosed destinations": lambda n: _HEADED + "[a](" * ((n - 5) // 4),
    "links inside an unclosed destination": lambda n: _HEADED + "[](" + "[](x)" * ((n - 8) // 5),
    "`](` runs": lambda n: _HEADED + "[" * ((n - 5) // 3) + "](" * ((n - 5) // 3),
    "unclosed titles": lambda n: _HEADED + "[a](x (" * ((n - 5) // 7),
    "`]` runs": lambda n: _HEADED + "[" * ((n - 5) // 2) + "]" * ((n - 5) // 2),
    "unclosed comments": lambda n: _HEADED + "x" + "<!--" * ((n - 6) // 4),
    "inline comments": lambda n: _HEADED + "x" + "<!--" * ((n - 9) // 4) + "-->",
    "a backslash run": lambda n: _HEADED + "\\" * (n - 5),
    "space before a title": lambda n: _HEADED + "[a](u" + " " * (n - 11) + "x",
    "space before a definition's title": lambda n: _HEADED + "[a]: u" + " " * (n - 12) + "x",
    # NFC's own worst cases: runs of marks out of class order, inside the text and at its
    # end, and Tibetan vowel signs, starters that decompose into such a run.
    "combining marks out of class order": lambda n: _HEADED + "a" + "\u0301" * ((n - 7) // 4) + "\u0316" * ((n - 7) // 4) + "z",
    "low-class marks out of order": lambda n: _HEADED + "a" + "\u05b1" * ((n - 7) // 4) + "\u05b0" * ((n - 7) // 4) + "z",
    "a heading of combining marks out of order": lambda n: "## a" + "\u0301" * ((n - 9) // 4) + "\u0316" * ((n - 9) // 4) + "\nbody",
    "Tibetan vowel signs": lambda n: _HEADED + "\u0f73\u0f71" * ((n - 5) // 6),
    # The block reader's and the GFM scans' own: containers, raw HTML, bare URLs, tables.
    "nested list markers": lambda n: _HEADED + "- * " * ((n - 6) // 4) + "x",
    "nested block quotes": lambda n: _HEADED + "> " * ((n - 6) // 2) + "x",
    "blank lines in deep list items": lambda n: _HEADED + "- " * 30 + "x" + "\n" * (n - 66),
    "list items one a line": lambda n: _HEADED + "- x\n" * ((n - 5) // 4),
    "a tab run before text": lambda n: _HEADED + "\t" * (n - 6) + "x",
    "unclosed tag attributes": lambda n: _HEADED + "<a" + " b" * ((n - 7) // 2),
    "unclosed attribute values": lambda n: _HEADED + "<a b='" * ((n - 5) // 6),
    "raw HTML openers": lambda n: _HEADED + "x" + "<?<![CDATA[<!X" * ((n - 6) // 14),
    "bare URLs": lambda n: _HEADED + "www." * ((n - 5) // 4),
    "bare URLs with brackets": lambda n: _HEADED + "x www.a[" * ((n - 5) // 8),
    "table rows": lambda n: _HEADED + "|a|\n|-|\n" + "|[a](u)|b|\n" * ((n - 13) // 11),
    "fences in list items": lambda n: _HEADED + "- ```\n  x\n" * ((n - 5) // 12),
}
#: Short enough for the quadratic oracle, and long enough that each shape commits the same
#: parts here as at every larger size, which the timing test checks.
_ORACLE_SIZE = 2_048
_SIZES = (16_384, 65_536, MAX_RESPONSE_TEXT_BYTES)
#: A scan's budget, as a multiple of the same scans of an ordinary research answer of the
#: same size, both measured in one child. On the development Mac the slowest linear shape
#: measured 29x (unclosed destinations walk micromark's 32-paren cap), and the quadratic
#: scan of a 64 KiB `[` run 1,400x.
_BUDGET_RATIO = 300
#: A linear scan grows about 16x from 16 KiB to 256 KiB, a quadratic one about 256x. This
#: limit is 16 ** 1.5: it refuses quadratic growth, not every growth faster than linear.
_GROWTH_LIMIT = 64
#: The budget for the child's start: its imports and the ordinary answers' timing. It is
#: no part of any scan's budget.
_CHILD_START_ALLOWANCE_SECONDS = 120
#: The scans run in a process of their own, each under a faulthandler watchdog: a C
#: thread that needs no GIL, so it stops a regex stuck in C. Past its budget the child
#: prints every thread's stack and exits, failing the test rather than hanging the suite.
_TIMING_CHILD = r"""
import faulthandler, json, sys, time

job = json.load(sys.stdin)
faulthandler.dump_traceback_later(job["start"], exit=True)
from omnivia_core_runtime.service.chat_generation_executor import research_report_part, source_preview_parts

def scans(text, budget):
    best = float("inf")
    for _ in range(job["reps"]):
        if budget is not None:
            faulthandler.dump_traceback_later(budget, exit=True)
        started = time.perf_counter()
        parts = [("text", {"text": text}), tuple(job["search"])]
        report = research_report_part(text, parts)
        previews = source_preview_parts([*parts, *([report] if report else [])], text)
        best = min(best, time.perf_counter() - started)
        if budget is not None:
            faulthandler.cancel_dump_traceback_later()
    return best, [report, previews]

ordinary = [scans(text, None)[0] for text in job["ordinary"]]
faulthandler.cancel_dump_traceback_later()
shapes = {
    name: [scans(text, job["ratio"] * ordinary[size]) for size, text in enumerate(texts)]
    for name, texts in job["shapes"].items()
}
print(json.dumps({"ordinary": ordinary, "shapes": shapes}))
"""


def _ordinary(n: int) -> str:
    """A valid research answer, repeated to at most `n` bytes."""
    return (ANSWER + "\n\n") * (n // (len(ANSWER) + 2))


def _committed_scans(text: str) -> Any:
    """What the commit derives from an answer's text: its report, then its previews."""
    parts = [("text", {"text": text}), _SEARCH]
    report = research_report_part(text, parts)
    return json.loads(json.dumps([report, source_preview_parts([*parts, *([report] if report else [])], text)]))


def _quadratic_heading(line: str) -> str | None:
    match = _QUADRATIC_HEADING.match(line)
    return None if match is None else match.group(1) or ""


def _quadratic_plain(text: str, maximum: int) -> str:
    text = _QUADRATIC_DEFINITION.sub(" ", text)
    text = _QUADRATIC_LINK.sub(lambda match: match.group(1), text)
    text = _QUADRATIC_URL_OR_TAG.sub(" ", text)
    text = re.sub(r"^\s{0,3}(?:[#>]+|[-*+]|\d+[.)])\s+", "", text, flags=re.MULTILINE)
    text = unicodedata.normalize("NFC", " ".join(_QUADRATIC_CONTROL.sub(" ", text.replace("*", "").replace("`", "")).split()))
    if len(text.encode("utf-8")) <= maximum:
        return text
    room = maximum - len("…".encode())
    clipped = text.encode("utf-8")[:room].decode("utf-8", errors="ignore")
    cut = clipped.rsplit(" ", 1)[0] if " " in clipped else clipped
    return unicodedata.normalize("NFC", cut.rstrip(" ,;:") + "…")


def _quadratic_sections(text: str) -> list[tuple[str, list[str]]]:
    found: list[tuple[str, list[str]]] = []
    for line in executor_module._prose_lines(text):
        heading = _quadratic_heading(line)
        if heading is not None:
            found.append((heading, []))
        elif found:
            found[-1][1].append(line)
    return found


@pytest.fixture
def quadratic(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], Any]:
    """The commit's scans of a text as they ran before T11: none of T11's code runs."""

    def scans(text: str) -> Any:
        with monkeypatch.context() as patched:
            patched.setattr(executor_module, "_report_plain", _quadratic_plain)
            patched.setattr(executor_module, "_report_sections", _quadratic_sections)
            return _committed_scans(text)

    return scans


def test_the_linear_scans_commit_exactly_what_the_quadratic_ones_did(quadratic: Callable[[str], Any]) -> None:
    alphabet = (
        *"[]()!#\t\n<>:*`\\xa ",
        *("](", "![", "##", "## ", " #", "    ", "    ##", "\u00a0", "\x0b", "\u00e9", "e\u0301"),
        *("\u0301", "\u0316", "\u0344", "\u0f73", "\u0f71", "\u1100\u1161", "[a](u)", "[r]: u"),
        *("((", "))", "(y)", "][", "[[", "]:", "\n[", "\n]", ": ", ". ", ", ", "; "),
        *("\n- ", "\n> ", "\n1. ", "<b>", "</b>", "https://u.example/p ", "www.w.example "),
    )
    rng = random.Random(20261101)
    fuzzed = ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 48))) for _ in range(3_000)]
    headings = [
        f"{indent}##{gap}{text}{close}\nbody"
        for indent in ("", " ", "   ", "    ")
        for gap in ("", " ", "\t", "  ")
        for text in ("", "a", "C#", "a b", "#", "a #", "a\\#")
        for close in ("", " ##", "\t#", "##", " # ", " #a")
    ]
    edges = [
        "[a](x((y)))",
        "[a][\nb]",
        "[[a](u)]: u",
        "x" * 240,  # exactly a preview's bound
        "<b>- x\n<i>> y",  # a tag is removed before a list or quote marker is
        *(f"{'ab' + mark + ' '}" * 80 for mark in (":", ".", ",", ";")),  # clipped after punctuation
    ]
    texts = [
        _ordinary(_ORACLE_SIZE),
        "## " + "y" * 160 + "\nbody",  # exactly a heading's bound
        *(_HEADED + edge for edge in edges),
        *(shape(_ORACLE_SIZE) for shape in _SHAPES.values()),
        *headings,
        *fuzzed,
        *(_HEADED + text for text in fuzzed),
    ]
    assert sum(_committed_scans(text)[0] is not None for text in texts) > 3_000  # most build a report
    for text in texts:
        assert _committed_scans(text) == quadratic(text), text
        for line in text.split("\n"):
            assert executor_module._report_heading(line) == _quadratic_heading(line), line


def test_nfc_is_cpythons_nfc() -> None:
    alphabet = (*"ae ", "\u00e9", "\u1e09", "\u0301", "\u0316", "\u0323", "\u0302", "\u0344", "\u0345", "\u034f")
    alphabet += ("\u05b0", "\u05b1", "\u05bc", "\u093c", "\u0958", "\u0b47", "\u0b3e", "\u0b57", "\u0cc6", "\u0cd5", "\u0dd9", "\u0dcf")
    alphabet += ("\u0f71", "\u0f72", "\u0f73", "\u0f74", "\u0f75", "\u0f77", "\u0f79", "\u0f80", "\u0f81")
    alphabet += ("\u1100", "\u1161", "\u1176", "\u11a7", "\u11a8", "\uac00")
    rng = random.Random(20261101)
    texts = ["a\u0301\u034f\u0316", "\u0b47\u0301\u0b3e", "\u0f77", "\u0f79"]
    texts += ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 24))) for _ in range(30_000)]
    for text in texts:
        assert executor_module._nfc(text) == unicodedata.normalize("NFC", text), ascii(text)


def test_only_the_tibetan_signs_lead_with_a_mark_and_no_mark_decomposes_across_classes() -> None:
    """What `_nfc` rests on, over this Python's whole Unicode database. A starter whose
    decomposition leads with a mark and is not in `_MARK_STARTERS` would cost time only.
    A mark decomposing across classes could change answers: sorting by the mark's own
    class could then reorder two parts of one class.
    """
    leading, across = set(), set()
    for code in range(0x110000):
        character = chr(code)
        decomposed = unicodedata.normalize("NFD", character)
        if decomposed == character:
            continue
        mark = unicodedata.combining(character)
        if not mark and unicodedata.combining(decomposed[0]):
            leading.add(character)
        if mark and any(unicodedata.combining(part) != mark for part in decomposed):
            across.add(character)
    assert leading == set("\u0f73\u0f75\u0f81") and not across
    assert executor_module._MARK_STARTERS == str.maketrans({c: unicodedata.normalize("NFD", c) for c in leading})


def test_the_commit_scans_a_maximal_adversarial_answer_in_linear_time_under_a_watchdog(
    quadratic: Callable[[str], Any],
) -> None:
    job = {
        "search": list(_SEARCH),
        "reps": 3,
        "ratio": _BUDGET_RATIO,
        "start": _CHILD_START_ALLOWANCE_SECONDS,
        "ordinary": [_ordinary(n) for n in _SIZES],
        "shapes": {name: [shape(n) for n in _SIZES] for name, shape in _SHAPES.items()},
    }
    assert all(len(text.encode()) <= MAX_RESPONSE_TEXT_BYTES for texts in job["shapes"].values() for text in texts)
    started = time.perf_counter()
    _committed_scans(job["ordinary"][-1])
    runs = job["reps"] * len(_SIZES) * (len(_SHAPES) + 1)
    backstop = _CHILD_START_ALLOWANCE_SECONDS + runs * _BUDGET_RATIO * (time.perf_counter() - started)
    child = subprocess.run(
        [sys.executable, "-c", _TIMING_CHILD], input=json.dumps(job), capture_output=True, text=True, timeout=backstop, check=False
    )
    assert child.returncode == 0, f"a scan overran its measured budget:\n{child.stderr[-4000:]}"
    measured = json.loads(child.stdout)
    report, previews = _committed_scans(job["ordinary"][-1])
    assert len(report[1]["sections"]) == 12 and [part[0] for part in previews] == ["link.preview"] * 4 + ["web.preview"]
    for name, shape in _SHAPES.items():
        seconds = [best for best, _ in measured["shapes"][name]]
        assert seconds[-1] <= _GROWTH_LIMIT * seconds[0], (name, seconds)
        # Every size commits what the quadratic scan committed for the shortest.
        expected = quadratic(shape(_ORACLE_SIZE))
        assert expected[0] is not None, name
        assert all(output == expected for _, output in measured["shapes"][name]), name
