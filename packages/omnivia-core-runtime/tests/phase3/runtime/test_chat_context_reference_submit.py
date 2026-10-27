"""D6 slice 2: SubmitMessage resolves the records a message names as context.

SubmitMessage resolves each `{referenceId, sourceRevision}` under the author's
label-permission view at the submit instant, writes the Core-authored
`context.reference` part, and the generation pins exactly those records into the
turn's memory selection, with or without the "Use my memory" directive.
"""

from __future__ import annotations

from typing import Any

import pytest
import test_chat_memory_context as mc
import test_chat_submit_message_resolver as sm
from omnivia_core_runtime.service.chat_part_registry import (
    CONTEXT_REFERENCE_PART_TYPE,
    PartPayloadInvalid,
    validate_registered_payload,
)
from omnivia_core_runtime.storage import chat
from test_chat_submit_message_resolver import owned, seeded

from omnivia_core.contracts.v1 import ErrorResponseEnvelope, SuccessResponseEnvelope

__all__ = ["owned", "seeded"]


def _ref(identity: dict[str, Any]) -> dict[str, str]:
    return {"referenceId": identity["record_id"], "sourceRevision": identity["version"]}


@pytest.fixture
def chat_db(seeded: Any) -> Any:
    return seeded


@pytest.fixture
def ids(seeded: Any) -> dict[str, Any]:
    c = mc.Corpus(seeded, "d6b")
    roaster = c.canonical("My preferred espresso roaster is Ona Coffee in Canberra.")
    grinder = c.canonical("Espresso grinder settings: Niche Zero at 12 for a 36 g shot.")
    tea = c.canonical("I drink green tea in the afternoon.")
    old = c.canonical("Espresso roaster preference used to be Seven Seeds.")
    new = c.transition("record.supersede", old, replacement=mc.s2._memory_input("Roaster preference changed to Market Lane."))
    rejected = c.transition("candidate.reject", c.transition("knowledge.propose", c.create("A rejected rumour.")))
    pending = c.transition("knowledge.propose", c.create("A candidate never approved."))
    future = c.canonical("A plan that only starts in 2099.", assertion={"proposed_valid_from": "2099-01-01T00:00:00Z"})
    return {
        "roaster": roaster, "grinder": grinder, "tea": tea, "superseded_old": old, "superseded_new": new,
        "rejected": rejected, "pending": pending, "future": future,
    }


def _send(holder: Any, references: list[dict[str, str]], *, actor: str = sm.PRINCIPAL, **extra: Any) -> Any:
    return sm._dispatcher(holder).dispatch(
        sm._request(sm._submit_command(context_references=tuple(references), actorId=actor, **extra))
    )


def _message_parts(holder: Any) -> list[tuple[str, dict[str, Any], str]]:
    return [
        (part.part_type, dict(part.payload), part.visibility)
        for part in chat.read_message_parts(holder.connection, workspace_id=sm.WORKSPACE_ID, message_id="msg-gb01-submitted")
    ]


def _refused(response: Any, code: str) -> None:
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == code, response.error


def test_submit_resolves_named_records_into_a_core_authored_part(chat_db: Any, ids: dict[str, Any]) -> None:
    response = _send(chat_db, [_ref(ids["grinder"]), _ref(ids["roaster"])])
    assert isinstance(response, SuccessResponseEnvelope), response
    assert _message_parts(chat_db) == [
        ("text", {"text": "hello from GB-01"}, "standard"),
        (
            CONTEXT_REFERENCE_PART_TYPE,
            {
                "references": [
                    {
                        "id": "ref-1",
                        **_ref(ids["grinder"]),
                        "label": "Espresso grinder settings: Niche Zero at 12 for a 36 g shot.",
                    },
                    {
                        "id": "ref-2",
                        **_ref(ids["roaster"]),
                        "label": "My preferred espresso roaster is Ona Coffee in Canberra.",
                    },
                ]
            },
            "standard",
        ),
    ]
    part = chat.read_message_parts(chat_db.connection, workspace_id=sm.WORKSPACE_ID, message_id="msg-gb01-submitted")[1]
    assert part.provenance == "system"


@pytest.mark.parametrize("which", ["superseded_old", "rejected", "pending", "future"])
def test_a_record_outside_the_current_canonical_view_refuses_the_whole_submission(
    chat_db: Any, ids: dict[str, Any], which: str
) -> None:
    before = sm._counts(chat_db)
    _refused(_send(chat_db, [_ref(ids["roaster"]), _ref(ids[which])]), "conflict")
    assert sm._counts(chat_db) == before


def test_a_stale_revision_or_unknown_record_refuses_the_whole_submission(chat_db: Any, ids: dict[str, Any]) -> None:
    before = sm._counts(chat_db)
    stale = _ref(ids["superseded_new"]) | {"sourceRevision": ids["superseded_old"]["version"]}
    if stale["sourceRevision"] != ids["superseded_new"]["version"]:
        _refused(_send(chat_db, [stale]), "conflict")
    _refused(_send(chat_db, [_ref(ids["roaster"]) | {"sourceRevision": "999"}]), "conflict")
    _refused(_send(chat_db, [{"referenceId": "mem-nowhere", "sourceRevision": "1"}]), "conflict")
    assert sm._counts(chat_db) == before


@pytest.mark.parametrize(
    "references",
    [
        [{"referenceId": "mem-a"}],  # unpinned
        [{"referenceId": "mem-a", "sourceRevision": "1"}] * 2,  # duplicate
        [{"referenceId": f"mem-{n}", "sourceRevision": "1"} for n in range(9)],  # over eight
    ],
)
def test_malformed_context_references_are_invalid(chat_db: Any, references: list[dict[str, str]]) -> None:
    _refused(_send(chat_db, references), "invalid_request")


def test_another_actor_cannot_resolve_references(chat_db: Any, ids: dict[str, Any]) -> None:
    _refused(_send(chat_db, [_ref(ids["roaster"])], actor=sm.ACTOR_ID), "invalid_request")


def test_resolution_reads_the_author_label_permission_view(
    chat_db: Any, ids: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import omnivia_core_runtime.service.chat_memory_context as module

    grants: list[Any] = []
    real = module.read_authorized_memory_snapshot
    monkeypatch.setattr(
        module, "read_authorized_memory_snapshot", lambda connection, **kw: grants.append(kw) or real(connection, **kw)
    )
    assert isinstance(_send(chat_db, [_ref(ids["roaster"])]), SuccessResponseEnvelope)
    assert [(kw["label_grant"].principal_id, kw["view"], kw["resolution_instant_us"]) for kw in grants] == [
        (sm.PRINCIPAL, module.GOVERNED_RECORD_VIEW_CURRENT_CANONICAL, grants[0]["resolution_instant_us"])
    ]


def test_the_registry_refuses_a_part_core_would_not_write() -> None:
    good = {"id": "ref-1", "referenceId": "mem-a", "sourceRevision": "1", "label": "x"}
    validate_registered_payload(CONTEXT_REFERENCE_PART_TYPE, {"references": [good]})
    for payload in (
        {"references": []},
        {"references": [good | {"id": "ref-2"}]},
        {"references": [good | {"extra": 1}]},
        {"references": [good] * 9},
        {"references": [good | {"label": ""}]},
        {"references": [good], "more": 1},
    ):
        with pytest.raises(PartPayloadInvalid):
            validate_registered_payload(CONTEXT_REFERENCE_PART_TYPE, payload)


def test_a_client_cannot_write_the_part_itself(chat_db: Any, ids: dict[str, Any]) -> None:
    forged = {"type": CONTEXT_REFERENCE_PART_TYPE, "payload": {"references": [{"id": "ref-1", **_ref(ids["tea"]), "label": "x"}]}}
    _refused(
        sm._dispatcher(chat_db).dispatch(sm._request(sm._submit_command(editable_parts=(forged,), actorId=sm.PRINCIPAL))),
        "invalid_request",
    )
