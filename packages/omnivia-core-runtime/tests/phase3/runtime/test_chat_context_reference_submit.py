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
import test_chat_offline_queue as gb05
import test_chat_submit_message_resolver as sm
from omnivia_core_runtime.service.chat_part_registry import (
    CONTEXT_REFERENCE_PART_TYPE,
    PartPayloadInvalid,
    validate_registered_payload,
)
from omnivia_core_runtime.service.chat_part_registry import (
    MEMORY_REQUEST_PART_TYPE as MEMORY_REQUEST,
)
from omnivia_core_runtime.service.operations import OperationError
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.chat_attachments import queued_submission_references
from omnivia_core_runtime.storage.connection import StorageError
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
    sent = chat.read_message(
        chat_db.connection, workspace_id=sm.WORKSPACE_ID, conversation_id=sm.CONVERSATION_ID, message_id="msg-gb01-submitted"
    )
    assert sent is not None
    # Resolved at the submit instant: the same instant the user message is committed at.
    assert [(kw["label_grant"].principal_id, kw["view"], kw["resolution_instant_us"]) for kw in grants] == [
        (sm.PRINCIPAL, module.GOVERNED_RECORD_VIEW_CURRENT_CANONICAL, sent.created_at_us)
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


# --- review fixes (F1, F2, F6) ---------------------------------------------------------------


@pytest.mark.parametrize("fact", ["\ufeff", "\x01", " \ufeff\x01 "])
def test_a_record_whose_text_clips_to_nothing_is_a_refusal_not_a_crash(chat_db: Any, fact: str) -> None:
    identity = mc.Corpus(chat_db, "d6c").canonical(fact)
    before = sm._counts(chat_db)
    _refused(_send(chat_db, [_ref(identity)]), "conflict")
    assert sm._counts(chat_db) == before


def test_a_memory_request_for_another_actor_is_refused(chat_db: Any) -> None:
    parts = (
        {"type": "text", "payload": {"text": "what do I prefer?"}},
        {"type": MEMORY_REQUEST, "visibility": "internal", "payload": {}},
    )
    response = sm._dispatcher(chat_db).dispatch(
        sm._request(sm._submit_command(editable_parts=parts, actorId=sm.ACTOR_ID))
    )
    _refused(response, "invalid_request")


# --- the offline queue: enqueue pins, the drain restates and re-resolves ---------------------

_QUEUED_TEXT = "queued with context"
_QUEUED_ID = "cmd-d6q-enqueue.sub"


def _enqueue(holder: Any, references: list[dict[str, str]], *, command_id: str = "cmd-d6q-enqueue") -> Any:
    command = gb05._enqueue_command(command_id=command_id, text=_QUEUED_TEXT, contextReferences=references)
    return sm._dispatcher(holder).dispatch(
        sm._request(command, command_name="EnqueueMessage", idempotency_key=f"idem-{command_id}", request_id=f"req-{command_id}")
    )


def _drain(holder: Any, references: list[dict[str, str]], *, command_id: str = "cmd-d6q-drain") -> Any:
    command = sm._submit_command(
        command_id=command_id,
        message_id=f"{command_id}.msg",
        actorId=sm.PRINCIPAL,
        editable_parts=({"type": "text", "payload": {"text": _QUEUED_TEXT}},),
        context_references=tuple(references),
        fromQueuedSubmissionId=_QUEUED_ID,
    )
    return sm._dispatcher(holder).dispatch(sm._request(command, idempotency_key=f"idem-{command_id}", request_id=f"req-{command_id}"))


def _queued(holder: Any) -> Any:
    return chat.read_queued_submission(holder.connection, workspace_id=sm.WORKSPACE_ID, queued_submission_id=_QUEUED_ID)


def test_enqueue_pins_current_references_and_the_snapshot_projects_them(chat_db: Any, ids: dict[str, Any]) -> None:
    named = [_ref(ids["grinder"]), _ref(ids["roaster"])]
    assert isinstance(_enqueue(chat_db, named), SuccessResponseEnvelope)
    row = _queued(chat_db)
    assert row is not None
    assert [dict(entry) for entry in row.references] == [{"kind": "context", **item} for item in named]  # no label
    gb05._give_principal_a_view_state(chat_db)
    snapshot = gb05._snapshot(chat_db, request_id="req-d6q-snapshot")
    assert snapshot["queuedSubmissions"][0]["contextReferences"] == named
    assert sm._snapshot_schema_errors(snapshot) == []


@pytest.mark.parametrize("which", ["superseded_old", "rejected", "pending", "future", "stale", "unknown"])
def test_enqueue_naming_a_record_it_cannot_pin_is_refused_and_writes_nothing(
    chat_db: Any, ids: dict[str, Any], which: str
) -> None:
    reference = {
        "stale": _ref(ids["roaster"]) | {"sourceRevision": "999"},
        "unknown": {"referenceId": "mem-nowhere", "sourceRevision": "1"},
    }.get(which) or _ref(ids[which])
    before = sm._counts(chat_db)
    response = _enqueue(chat_db, [_ref(ids["grinder"]), reference])
    _refused(response, "conflict")
    assert "context reference" in response.error.message
    assert sm._counts(chat_db) == before


def test_a_drain_restating_the_references_resolves_them_at_the_drain_instant(
    chat_db: Any, ids: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import omnivia_core_runtime.service.chat_memory_context as module
    from omnivia_core_runtime.service.chat_generation_executor import _trigger_memory

    instants: list[int] = []
    real = module.read_authorized_memory_snapshot
    monkeypatch.setattr(
        module,
        "read_authorized_memory_snapshot",
        lambda connection, **kw: instants.append(kw["resolution_instant_us"]) or real(connection, **kw),
    )
    named = [_ref(ids["grinder"]), _ref(ids["roaster"])]
    assert isinstance(_enqueue(chat_db, named), SuccessResponseEnvelope)
    response = _drain(chat_db, named)
    assert isinstance(response, SuccessResponseEnvelope), response

    parts = chat.read_message_parts(chat_db.connection, workspace_id=sm.WORKSPACE_ID, message_id="cmd-d6q-drain.msg")
    assert [(part.part_type, part.provenance) for part in parts] == [("text", "human"), (CONTEXT_REFERENCE_PART_TYPE, "system")]
    assert [item["label"] for item in parts[1].payload["references"]] == [
        "Espresso grinder settings: Niche Zero at 12 for a 36 g shot.",
        "My preferred espresso roaster is Ona Coffee in Canberra.",
    ]
    job = chat.read_generation_job(chat_db.connection, workspace_id=sm.WORKSPACE_ID, generation_job_id="cmd-d6q-enqueue.gen")
    assert job is not None and job.trigger_message_id == "cmd-d6q-drain.msg"
    # Resolved once at enqueue and again at the drain, the instant the job is opened at.
    assert len(instants) == 2 and instants[1] == job.created_at_us == parts[1].created_at_us
    # What the executor pins first in the turn's lineage, read off the drained message.
    assert _trigger_memory(chat_db.connection, workspace_id=sm.WORKSPACE_ID, trigger_message_id=job.trigger_message_id) == (
        False,
        tuple((item["referenceId"], item["sourceRevision"]) for item in named),
    )


def test_a_drain_after_the_record_was_superseded_is_refused_and_the_row_stays_queued(
    chat_db: Any, ids: dict[str, Any]
) -> None:
    named = [_ref(ids["roaster"])]
    assert isinstance(_enqueue(chat_db, named), SuccessResponseEnvelope)
    mc.Corpus(chat_db, "d6q").transition(
        "record.supersede", ids["roaster"], replacement=mc.s2._memory_input("Roaster preference is now Proud Mary.")
    )
    before = sm._counts(chat_db)
    response = _drain(chat_db, named)
    _refused(response, "conflict")
    assert "context reference" in response.error.message
    assert sm._counts(chat_db) == before
    row = _queued(chat_db)
    assert row is not None and row.state == "queued"


@pytest.mark.parametrize("stated", ["omitted", "dropped", "reordered", "substituted", "re-pinned"])
def test_a_drain_that_does_not_restate_the_stored_references_exactly_is_refused(
    chat_db: Any, ids: dict[str, Any], stated: str
) -> None:
    grinder, roaster = _ref(ids["grinder"]), _ref(ids["roaster"])
    assert isinstance(_enqueue(chat_db, [grinder, roaster]), SuccessResponseEnvelope)
    references = {
        "omitted": [],
        "dropped": [grinder],
        "reordered": [roaster, grinder],
        "substituted": [grinder, _ref(ids["tea"])],
        "re-pinned": [grinder, roaster | {"sourceRevision": ids["grinder"]["version"]}],
    }[stated]
    before = sm._counts(chat_db)
    response = _drain(chat_db, references)
    _refused(response, "conflict")
    assert "does not exactly match" in response.error.message
    assert sm._counts(chat_db) == before


def test_a_stored_entry_of_an_unknown_kind_fails_closed(chat_db: Any) -> None:
    good = {"kind": "context", "referenceId": "mem-a", "sourceRevision": "1"}
    for entries in (
        [good | {"kind": "memory"}],
        [{k: v for k, v in good.items() if k != "sourceRevision"}],
        [good | {"label": "x"}],
        [good | {"sourceRevision": 1}],
    ):
        with pytest.raises(StorageError):
            queued_submission_references(entries)
    assert queued_submission_references([good]) == ((), ({"referenceId": "mem-a", "sourceRevision": "1"},))

    # A row this build did not write: the principal's own, holding an entry of an unknown kind.
    _assert_stored_row_fails_closed(chat_db, (good | {"kind": "memory"},))


@pytest.mark.parametrize("stored", ["duplicate", "nine"])
def test_a_stored_row_breaking_enqueues_context_rules_fails_closed(chat_db: Any, stored: str) -> None:
    """Each entry well formed; together they break Enqueue's distinct, at-most-eight rule.

    Falsifier: drop the decoder's distinct-and-bounded check and the snapshot projects the row.
    """
    good = {"kind": "context", "referenceId": "mem-a", "sourceRevision": "1"}
    entries = {
        "duplicate": (good, good),
        "nine": tuple(good | {"referenceId": f"mem-{index}"} for index in range(9)),
    }[stored]
    with pytest.raises(StorageError):
        queued_submission_references(entries)
    _assert_stored_row_fails_closed(chat_db, entries)


def _assert_stored_row_fails_closed(holder: Any, references: tuple[dict[str, str], ...]) -> None:
    """Store `references` on the principal's own queued row; the snapshot and a drain refuse."""
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=sm.WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.append_queued_submission(
            queued_submission_id=_QUEUED_ID,
            conversation_id=sm.CONVERSATION_ID,
            actor_id=sm.PRINCIPAL,
            queue_sequence=1,
            branch_id=sm.BRANCH_ID,
            editable_parts=({"type": "text", "visibility": "standard", "payload": {"text": _QUEUED_TEXT}},),
            references=references,
            idempotency_key="cmd-d6q-enqueue",
            created_at_us=sm.BASE_US + 1,
            updated_at_us=sm.BASE_US + 1,
        )
        writer.insert_queue_order_projection(
            queued_submission_id=_QUEUED_ID,
            conversation_id=sm.CONVERSATION_ID,
            queue_position=1,
            updated_by_actor_id=sm.PRINCIPAL,
            updated_at_us=sm.BASE_US + 1,
        )
    gb05._give_principal_a_view_state(holder)
    with pytest.raises(OperationError) as refusal:
        gb05._snapshot(holder, request_id="req-d6q-stored-row")
    assert refusal.value.code == "internal_non_recoverable"
    before = sm._counts(holder)
    _refused(_drain(holder, [{"referenceId": "mem-a", "sourceRevision": "1"}]), "conflict")
    assert sm._counts(holder) == before


@pytest.mark.parametrize("part_type", [MEMORY_REQUEST, CONTEXT_REFERENCE_PART_TYPE])
def test_only_the_author_may_regenerate_a_turn_that_uses_memory(chat_db: Any, part_type: str) -> None:
    from test_chat_rename_conversation import _regenerate, _seed_assistant_reply

    _seed_assistant_reply(chat_db)
    payload: dict[str, Any] = (
        {}
        if part_type == MEMORY_REQUEST
        else {"references": [{"id": "ref-1", "referenceId": "mem-a", "sourceRevision": "1", "label": "x"}]}
    )
    with chat.chat_writer(
        chat_db.connection, chat_db.identity, workspace_id=sm.WORKSPACE_ID, fencing_generation=chat_db.generation
    ) as writer:
        writer.append_message_part(
            part_id="part-gb01-root-1",
            message_id=sm.ROOT_MESSAGE_ID,
            conversation_id=sm.CONVERSATION_ID,
            part_index=1,
            part_type=part_type,
            schema_version=1,
            visibility="internal" if part_type == MEMORY_REQUEST else "standard",
            payload=payload,
            content_hash=sm._digest("c"),
            created_at_us=sm.BASE_US + 5,
            provenance="human",
        )
    # The root's author is ACTOR_ID; the regenerating principal is not.
    _refused(_regenerate(chat_db), "conflict")



def _regenerate_reply(holder: Any, sequence: int) -> Any:
    """`RegenerateResponse` of the reply `_reply_to_the_sent_turn` wrote, by the principal."""
    from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION

    command = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": "cmd-d6r-regen",
        "workspaceId": sm.WORKSPACE_ID,
        "conversationId": sm.CONVERSATION_ID,
        "actorId": sm.PRINCIPAL,
        "sourceMessageId": "msg-d6r-assistant",
        "newBranchId": "branch-d6r-regen",
    }
    return sm._dispatcher(holder).dispatch(
        sm._request(
            command,
            command_name="RegenerateResponse",
            idempotency_key="cmd-d6r-regen",
            request_id="req-cmd-d6r-regen",
            expected_sequence=sequence,
        )
    )


def _reply_to_the_sent_turn(holder: Any) -> int:
    """An assistant reply to the turn `_send` wrote, so that turn can be regenerated; its sequence."""
    sent = chat.read_message(
        holder.connection, workspace_id=sm.WORKSPACE_ID, conversation_id=sm.CONVERSATION_ID, message_id="msg-gb01-submitted"
    )
    conversation = chat.read_conversation(holder.connection, workspace_id=sm.WORKSPACE_ID, conversation_id=sm.CONVERSATION_ID)
    assert sent is not None and conversation is not None
    at = conversation.updated_at_us + 10
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=sm.WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.update_conversation(
            conversation_id=sm.CONVERSATION_ID,
            expected_graph_revision=conversation.graph_revision,
            graph_revision=conversation.graph_revision,
            latest_conversation_sequence=conversation.latest_conversation_sequence + 1,
            state="active",
            default_branch_id=conversation.default_branch_id,
            updated_at_us=at,
        )
        writer.append_message(
            message_id="msg-d6r-assistant",
            conversation_id=sm.CONVERSATION_ID,
            parent_message_id="msg-gb01-submitted",
            role="assistant",
            author_type="provider",
            author_id="core.chat.generation",
            conversation_sequence=conversation.latest_conversation_sequence + 1,
            schema_version=1,
            content_hash=f"sha256:{'d' * 64}",
            completion_status="complete",
            visibility="standard",
            created_on_branch_id=sent.created_on_branch_id,
            generation_job_id="cmd-gb01-submit.gen",
            created_at_us=at,
            committed_at_us=at,
        )
    return conversation.latest_conversation_sequence + 1


def test_regenerating_a_turn_re_pins_its_records_as_of_now(chat_db: Any, ids: dict[str, Any]) -> None:
    assert isinstance(_send(chat_db, [_ref(ids["roaster"])]), SuccessResponseEnvelope)
    sequence = _reply_to_the_sent_turn(chat_db)
    response = _regenerate_reply(chat_db, sequence)
    assert isinstance(response, SuccessResponseEnvelope), response


def test_regenerating_a_turn_whose_record_was_superseded_since_is_refused(chat_db: Any, ids: dict[str, Any]) -> None:
    assert isinstance(_send(chat_db, [_ref(ids["roaster"])]), SuccessResponseEnvelope)
    sequence = _reply_to_the_sent_turn(chat_db)
    mc.Corpus(chat_db, "d6r").transition(
        "record.supersede", ids["roaster"], replacement=mc.s2._memory_input("Roaster preference is now Proud Mary.")
    )
    response = _regenerate_reply(chat_db, sequence)
    _refused(response, "conflict")
    assert "context reference" in response.error.message
