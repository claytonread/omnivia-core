"""E6: `guardrail.notice` from a closed set of three provider guardrail reasons.

`content-filter` stays the provider's exact finish. `provider-refusal` and
`provider-policy` arrive as a `provider.guardrail` fact the App Shell read from
the provider's structured outcome, never from prose. Core writes only its own
fixed copy for each reason.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from omnivia_core_runtime.service.chat_generation_executor import (
    PROVIDER_GUARDRAIL_TOOL_NAME,
)
from omnivia_core_runtime.service.chat_part_registry import (
    GUARDRAIL_NOTICE_MESSAGES,
    GUARDRAIL_NOTICE_PART_TYPE,
    PartPayloadInvalid,
    validate_registered_payload,
)
from test_chat_direction_continuation import (
    Scripted,
    assistant_messages,
    run,
    status,
    wire,
)
from test_chat_tool_call_part import (
    owned,
    parts,
    provider_context_through_assistant,
    seeded,
)

__all__ = ["owned", "seeded"]

REFUSAL = "The provider declined to answer this request."
POLICY = "The provider's usage policy blocked this request."


def guardrail_stream(*facts: dict[str, Any], text: str = "") -> Any:
    def script(request: Any) -> Iterator[dict[str, Any]]:
        yield wire(request, 0, "stream-start")
        sequence = 1
        for index, fact in enumerate(facts):
            yield wire(
                request, sequence, "tool-call",
                toolCallId=f"guard-{index}", stepId=f"step-{index}", toolName=PROVIDER_GUARDRAIL_TOOL_NAME, input={},
            )
            yield wire(request, sequence + 1, "tool-result", toolCallId=f"guard-{index}", stepId=f"step-{index}", output=fact)
            sequence += 2
        if text:
            yield wire(request, sequence, "text-delta", delta=text, partId="part-1", stepId="step-text")
            sequence += 1
        yield wire(request, sequence, "finish", finishReason="stop")

    return script


def committed(holder: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(part.part_type, dict(part.payload)) for part in parts(holder)]


def notice(reason: str, message: str) -> tuple[str, dict[str, Any]]:
    return (GUARDRAIL_NOTICE_PART_TYPE, {"reasonCode": reason, "safeMessage": message})


@pytest.mark.parametrize(("reason", "message"), [("provider-refusal", REFUSAL), ("provider-policy", POLICY)])
def test_a_reported_guardrail_with_no_answer_commits_only_its_fixed_notice(seeded: Any, reason: str, message: str) -> None:
    run(seeded, Scripted(guardrail_stream({"reason": reason})))
    assert status(seeded).state == "succeeded", status(seeded)
    assert committed(seeded) == [notice(reason, message)]  # no tool part: the fact is not a tool card


def test_a_partial_answer_stays_before_the_notice(seeded: Any) -> None:
    run(seeded, Scripted(guardrail_stream({"reason": "provider-refusal"}, text="I can help with part of that.")))
    assert committed(seeded) == [("text", {"text": "I can help with part of that."}), notice("provider-refusal", REFUSAL)]


@pytest.mark.parametrize(
    "fact",
    [
        {"reason": "content-filter"},  # only the provider's exact finish states a filter
        {"reason": "refusal"},
        {"reason": "provider-refusal", "category": "cyber"},
        {"reason": 1},
        {},
    ],
)
def test_any_other_fact_gives_no_notice(seeded: Any, fact: dict[str, Any]) -> None:
    run(seeded, Scripted(guardrail_stream(fact, text="Answer.")))
    assert committed(seeded) == [("text", {"text": "Answer."})]


def test_the_notice_never_reaches_the_model(seeded: Any) -> None:
    run(seeded, Scripted(guardrail_stream({"reason": "provider-policy"}, text="Partial.")))
    context = provider_context_through_assistant(seeded)
    assert [ref["partType"] for ref in context.manifest_message_refs[-1]["parts"]] == ["text"]


def test_the_registry_admits_each_reason_only_with_its_own_copy() -> None:
    assert set(GUARDRAIL_NOTICE_MESSAGES) == {"content-filter", "provider-refusal", "provider-policy"}
    for reason, message in GUARDRAIL_NOTICE_MESSAGES.items():
        validate_registered_payload(GUARDRAIL_NOTICE_PART_TYPE, {"reasonCode": reason, "safeMessage": message})
    for bad in (
        {"reasonCode": "provider-refusal", "safeMessage": POLICY},
        {"reasonCode": "provider-policy", "safeMessage": "The model refused: cyber."},
        {"reasonCode": "harness-policy", "safeMessage": POLICY},
    ):
        with pytest.raises(PartPayloadInvalid):
            validate_registered_payload(GUARDRAIL_NOTICE_PART_TYPE, bad)


def test_an_unusable_fact_with_no_answer_fails_rather_than_committing_an_empty_success(seeded: Any) -> None:
    run(seeded, Scripted(guardrail_stream({"reason": "refusal"})))
    assert status(seeded).state != "succeeded", status(seeded)
    assert assistant_messages(seeded) == []


def test_the_fixed_copy_is_pinned_literally() -> None:
    # Platform matches these strings exactly; a copy change here must move both sides together.
    assert dict(GUARDRAIL_NOTICE_MESSAGES) == {
        "content-filter": "The provider filtered some or all of this response.",
        "provider-refusal": "The provider declined to answer this request.",
        "provider-policy": "The provider's usage policy blocked this request.",
    }
