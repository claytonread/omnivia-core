"""C5A: durable draft commands behind the public `chat.command` seam.

Reuses the GB-01/GB-05 harnesses for their dispatcher, workspace fixtures and
`seeded` conversation rather than re-deriving them, so a fixture drift between
these suites is impossible. The slice is the C0 plan's focused one: stale
versions, duplicate command IDs, same ID with different content, discard
replay, and the identity-continuity save-after-discard cycle.
"""

# Pytest fixtures must be re-exported into this module under the names requested
# by the tests below; Ruff otherwise treats those fixture parameters as ordinary
# redefinitions of the imported symbols.
# ruff: noqa: F811

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_direction_admission as steer
import test_chat_offline_queue as gb05
import test_v06_5_s0_mutation_foundation as s0
from omnivia_core_runtime.service.chat_snapshot import resolve_chat_snapshot
from omnivia_core_runtime.storage import chat
from test_chat_offline_queue import owned, seeded  # noqa: F401  (pytest fixtures)
from test_chat_submit_message_resolver import (
    ACTOR_ID,
    BASE_US,
    BRANCH_ID,
    CHAT_TABLES,
    CONVERSATION_ID,
    GRAPH_REVISION,
    PRINCIPAL,
    ROOT_MESSAGE_ID,
    WORKSPACE_ID,
    _counts,
    _dispatcher,
    _request,
    _submit_command,
)

from omnivia_core.chat_contract.v1 import PROTOCOL_VERSION
from omnivia_core.contracts.v1 import (
    ErrorResponseEnvelope,
    SuccessResponseEnvelope,
)
from omnivia_core.contracts.v1.generated import ChatSnapshotInput

SAVE_COMMAND_ID = "cmd-c5a-save"
DISCARD_COMMAND_ID = "cmd-c5a-discard"


def _save_command(
    *,
    command_id: str = SAVE_COMMAND_ID,
    actor_id: str = PRINCIPAL,
    text: str = "a composition worth keeping",
    mode: str = "normal",
    source_message_id: str | None = None,
    draft_id: str | None = None,
    expected_version: int | None = None,
    attachment_references: Any = None,
    context_references: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    command: dict[str, Any] = {
        "protocolVersion": PROTOCOL_VERSION,
        "commandId": command_id,
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": actor_id,
        "mode": mode,
        "text": text,
        "attachmentReferences": []
        if attachment_references is None
        else attachment_references,
        "contextReferences": [] if context_references is None else context_references,
    }
    if source_message_id is not None:
        command["sourceMessageId"] = source_message_id
    if draft_id is not None:
        command["draftId"] = draft_id
    if expected_version is not None:
        command["expectedVersion"] = expected_version
    command.update(extra)
    return command


def _save(
    holder: m1.Owned,
    command: Mapping[str, Any],
    *,
    idempotency_key: str = f"idem-{SAVE_COMMAND_ID}",
    request_id: str = f"req-{SAVE_COMMAND_ID}",
) -> Any:
    return _dispatcher(holder).dispatch(
        _request(
            command,
            command_name="SaveDraft",
            idempotency_key=idempotency_key,
            request_id=request_id,
        )
    )


def _discard(
    holder: m1.Owned,
    *,
    draft_id: str,
    command_id: str = DISCARD_COMMAND_ID,
    idempotency_key: str = f"idem-{DISCARD_COMMAND_ID}",
    request_id: str = f"req-{DISCARD_COMMAND_ID}",
    actor_id: str = PRINCIPAL,
    expected_version: int = 1,
) -> Any:
    return _dispatcher(holder).dispatch(
        _request(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "commandId": command_id,
                "workspaceId": WORKSPACE_ID,
                "conversationId": CONVERSATION_ID,
                "actorId": actor_id,
                "draftId": draft_id,
                "expectedVersion": expected_version,
            },
            command_name="DiscardDraft",
            idempotency_key=idempotency_key,
            request_id=request_id,
        )
    )


def _draft(
    holder: m1.Owned, draft_id: str
) -> chat.Draft | None:
    return chat.read_draft(
        holder.connection, workspace_id=WORKSPACE_ID, draft_id=draft_id
    )


def _slot(holder: m1.Owned) -> chat.Draft | None:
    return chat.read_active_draft(
        holder.connection,
        workspace_id=WORKSPACE_ID,
        conversation_id=CONVERSATION_ID,
        actor_id=PRINCIPAL,
    )


# --- 1. SaveDraft into an empty slot, and its idempotent replay ----------------------


def test_save_into_an_empty_slot_inserts_one_draft_and_replays_idempotently(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    response = _save(seeded, _save_command())
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["command_result"]["resultRef"] == "draft:cmd-c5a-save.draft"

    after = _counts(seeded)
    delta = {table: after[table] - before[table] for table in CHAT_TABLES}
    assert {table: n for table, n in delta.items() if n} == {"omnivia_chat_drafts": 1}

    draft = _draft(seeded, "cmd-c5a-save.draft")
    assert draft is not None
    assert draft.version == 1
    assert draft.text_content == "a composition worth keeping"
    assert draft.references == ()
    assert draft.target is None
    assert draft.mode == "normal"
    assert draft.actor_id == PRINCIPAL

    replay_before = _counts(seeded)
    replay = _save(seeded, _save_command())
    assert isinstance(replay, SuccessResponseEnvelope), replay
    assert replay.result == response.result
    assert _counts(seeded) == {
        **replay_before,
        s0.EXECUTIONS_TABLE: replay_before[s0.EXECUTIONS_TABLE] + 1,
    }


# --- 2. A second save advances the slot's own row; a stale expectation conflicts -----


def test_a_second_save_advances_the_slot_row_in_place(seeded: m1.Owned) -> None:
    _save(seeded, _save_command())
    first = _draft(seeded, "cmd-c5a-save.draft")
    assert first is not None

    response = _save(
        seeded,
        _save_command(command_id="cmd-c5a-save-2", text="revised while typing", expected_version=1),
        idempotency_key="idem-cmd-c5a-save-2",
        request_id="req-cmd-c5a-save-2",
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    # R151.D2: the result names the draft and the version it now holds.
    assert response.result["command_result"] == {
        "commandId": "cmd-c5a-save-2",
        "status": "completed",
        "resultRef": "draft:cmd-c5a-save.draft",
        "currentVersion": 2,
    }

    after = _draft(seeded, "cmd-c5a-save.draft")
    assert after is not None
    assert after.version == first.version + 1
    assert after.text_content == "revised while typing"


def test_a_stale_expected_version_conflicts_without_writing(seeded: m1.Owned) -> None:
    _save(seeded, _save_command())
    _save(
        seeded,
        _save_command(command_id="cmd-c5a-save-2", text="revised", expected_version=1),
        idempotency_key="idem-cmd-c5a-save-2",
        request_id="req-cmd-c5a-save-2",
    )
    before = _counts(seeded)

    response = _save(
        seeded,
        _save_command(
            command_id="cmd-c5a-save-stale",
            text="typed against yesterday",
            expected_version=1,
        ),
        idempotency_key="idem-cmd-c5a-save-stale",
        request_id="req-cmd-c5a-save-stale",
    )
    # R151.D2: settled, naming the draft it lost to and that draft's version.
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["command_result"] == {
        "commandId": "cmd-c5a-save-stale",
        "status": "conflict",
        "resultRef": "draft:cmd-c5a-save.draft",
        "currentVersion": 2,
    }
    after = _counts(seeded)
    assert {t: after[t] for t in CHAT_TABLES} == {t: before[t] for t in CHAT_TABLES}
    draft = _draft(seeded, "cmd-c5a-save.draft")
    assert draft is not None and draft.version == 2


# --- 3. Duplicate command IDs and fingerprint conflicts ------------------------------


def test_the_same_command_id_with_different_content_conflicts(seeded: m1.Owned) -> None:
    response = _save(seeded, _save_command(text="first composition"))
    assert isinstance(response, SuccessResponseEnvelope), response

    conflicting = _save(
        seeded,
        _save_command(text="a different composition"),
        idempotency_key="idem-cmd-c5a-save",  # same key, different body
        request_id="req-cmd-c5a-save-other",
    )
    assert isinstance(conflicting, ErrorResponseEnvelope), conflicting
    # The seam's own vocabulary for a same-key/different-fingerprint request.
    assert conflicting.error.code == "idempotency_conflict"

    draft = _draft(seeded, "cmd-c5a-save.draft")
    assert draft is not None
    assert draft.text_content == "first composition"


# --- 4. Refusals that write nothing ---------------------------------------------------


def test_a_foreign_actor_is_refused_before_writing(seeded: m1.Owned) -> None:
    before = _counts(seeded)
    response = _save(
        seeded, _save_command(actor_id=ACTOR_ID), idempotency_key="idem-c5a-foreign"
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_a_mode_source_pairing_the_table_would_refuse_is_refused_before_writing(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    malformed = (
        (_save_command(mode="edit_message"), "invalid_request"),  # no sourceMessageId
        (
            _save_command(source_message_id=ROOT_MESSAGE_ID),
            "invalid_request",
        ),  # normal mode with a source
    )
    for command, expected_code in malformed:
        response = _save(
            seeded,
            command,
            idempotency_key=f"idem-{command['commandId']}",
            request_id=f"req-{command['commandId']}",
        )
        assert isinstance(response, ErrorResponseEnvelope), response
        assert response.error.code == expected_code
    assert _counts(seeded) == before

    # An unknown source message is a conflict inside the transaction, not a decode
    # refusal: the identity is well-formed, it just names nothing this
    # conversation holds.
    before = _counts(seeded)
    response = _save(
        seeded,
        _save_command(mode="edit_message", source_message_id="msg-not-here"),
        idempotency_key="idem-c5a-unknown-source",
        request_id="req-c5a-unknown-source",
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


def test_a_well_formed_but_unimplemented_reference_is_dependency_unavailable(
    seeded: m1.Owned,
) -> None:
    """The same Gate-B posture every other command in this build holds."""
    before = _counts(seeded)
    for command in (
        _save_command(attachment_references=[{"referenceId": "att-c5a-1"}]),
        _save_command(context_references=[{"referenceId": "ctx-c5a-1"}]),
    ):
        response = _save(
            seeded,
            command,
            idempotency_key=f"idem-{command['commandId']}",
            request_id=f"req-{command['commandId']}",
        )
        assert isinstance(response, ErrorResponseEnvelope), response
        assert response.error.code == "dependency_unavailable"
    assert _counts(seeded) == before


def test_a_malformed_reference_is_refused_before_writing(seeded: m1.Owned) -> None:
    before = _counts(seeded)
    response = _save(
        seeded,
        _save_command(
            attachment_references=[{"referenceId": "att-1", "path": "/etc/passwd"}]
        ),
        idempotency_key="idem-c5a-bad-ref",
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


# --- 5. DiscardDraft: empty in place, replay idempotently, save again in place --------


def test_discard_empties_the_draft_in_place_and_replays_idempotently(
    seeded: m1.Owned,
) -> None:
    _save(seeded, _save_command())
    draft = _draft(seeded, "cmd-c5a-save.draft")
    assert draft is not None and draft.version == 1

    response = _discard(seeded, draft_id="cmd-c5a-save.draft")
    assert isinstance(response, SuccessResponseEnvelope), response

    discarded = _draft(seeded, "cmd-c5a-save.draft")
    assert discarded is not None
    assert discarded.text_content == ""
    assert discarded.references == ()
    assert discarded.target is None
    assert discarded.version == draft.version + 1

    replay_before = _counts(seeded)
    replay = _discard(seeded, draft_id="cmd-c5a-save.draft")
    assert isinstance(replay, SuccessResponseEnvelope), replay
    assert replay.result == response.result
    assert _counts(seeded) == {
        **replay_before,
        s0.EXECUTIONS_TABLE: replay_before[s0.EXECUTIONS_TABLE] + 1,
    }


def test_a_save_after_a_discard_overwrites_the_same_row_in_place(
    seeded: m1.Owned,
) -> None:
    _save(seeded, _save_command())
    _discard(seeded, draft_id="cmd-c5a-save.draft")

    response = _save(
        seeded,
        _save_command(command_id="cmd-c5a-save-3", text="started again", expected_version=2),
        idempotency_key="idem-cmd-c5a-save-3",
        request_id="req-cmd-c5a-save-3",
    )
    assert isinstance(response, SuccessResponseEnvelope), response

    after = _draft(seeded, "cmd-c5a-save.draft")
    assert after is not None
    assert after.text_content == "started again"
    assert after.version == 3


def test_discarding_a_draft_that_is_not_this_actor_s_is_a_conflict(
    seeded: m1.Owned,
) -> None:
    before = _counts(seeded)
    response = _discard(
        seeded,
        draft_id="draft-that-does-not-exist",
        idempotency_key="idem-c5a-discard-missing",
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "conflict"
    assert _counts(seeded) == before


# --- 7. The snapshot carries the actor's active drafts ------------------------------


def _snapshot(holder: m1.Owned, *, request_id: str) -> Mapping[str, Any]:
    return gb05._snapshot(holder, request_id=request_id)


def _draft_projection_errors(document: Any) -> list[str]:
    return gb05._snapshot_schema_errors(document)


def test_the_snapshot_carries_the_actor_s_active_drafts_and_conforms_to_the_contract(
    seeded: m1.Owned,
) -> None:
    _save(seeded, _save_command())
    gb05._give_principal_a_view_state(seeded)
    snapshot = _snapshot(seeded, request_id="req-c5a-snapshot-1")

    drafts = snapshot["composerDrafts"]
    assert [draft["draftId"] for draft in drafts] == ["cmd-c5a-save.draft"]
    assert drafts[0]["mode"] == "normal"
    assert drafts[0]["text"] == "a composition worth keeping"
    assert drafts[0]["version"] == 1
    assert drafts[0]["attachmentReferences"] == []
    assert drafts[0]["contextReferences"] == []
    assert "sourceMessageId" not in drafts[0]
    assert _draft_projection_errors(snapshot) == []

    # Another actor's draft never leaks into this snapshot.
    with chat.chat_writer(
        seeded.connection,
        seeded.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=seeded.generation,
    ) as writer:
        writer.insert_draft(
            draft_id="draft-c5a-foreign",
            conversation_id=CONVERSATION_ID,
            actor_id=ACTOR_ID,
            mode="normal",
            text_content="someone else's composition",
            references=(),
            schema_version=1,
            updated_at_us=BASE_US + 9,
        )
    snapshot2 = _snapshot(seeded, request_id="req-c5a-snapshot-2")
    assert [draft["draftId"] for draft in snapshot2["composerDrafts"]] == [
        "cmd-c5a-save.draft"
    ]


def test_a_discarded_draft_reads_back_emptied_with_its_advanced_version(
    seeded: m1.Owned,
) -> None:
    _save(seeded, _save_command())
    _discard(seeded, draft_id="cmd-c5a-save.draft")
    gb05._give_principal_a_view_state(seeded)

    drafts = _snapshot(seeded, request_id="req-c5a-snapshot-3")["composerDrafts"]
    assert [draft["draftId"] for draft in drafts] == ["cmd-c5a-save.draft"]
    assert drafts[0]["text"] == ""
    assert drafts[0]["version"] == 2


def test_a_snapshot_without_drafts_names_no_draft_member(seeded: m1.Owned) -> None:
    gb05._give_principal_a_view_state(seeded)
    snapshot = _snapshot(seeded, request_id="req-c5a-snapshot-4")
    assert "composerDrafts" not in snapshot
    assert _draft_projection_errors(snapshot) == []


# --- 8. Restart: the draft survives a fresh connection to the same database ----------


def test_a_saved_draft_survives_a_restart_and_replays_against_it(
    tmp_path: Any,
) -> None:
    """A real restart, the way GB-05's own restart test simulates one.

    Full bootstrap on a fresh file, a seeded conversation, one save through the
    seam, the connection closed and the workspace re-owned on a fresh connection
    -- the same state a graceful service restart hands the next reader -- then:
    the draft is read back with its identity, text and version intact, and the
    SAME request dispatched again is answered from the seam's stored outcome
    (durable in the database), writing no second row.
    """
    path = tmp_path / "c5a-restart.sqlite"
    s0.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        gb05._seed_restart_workspace(holder)
        gb05._give_principal_a_view_state(holder)
        response = _save(holder, _save_command())
        assert isinstance(response, SuccessResponseEnvelope), response
    finally:
        holder.connection.close()

    reopened = m1.take_ownership(path)
    try:
        draft = chat.read_draft(
            reopened.connection, workspace_id=WORKSPACE_ID, draft_id="cmd-c5a-save.draft"
        )
        assert draft is not None
        assert draft.conversation_id == CONVERSATION_ID
        assert draft.actor_id == PRINCIPAL
        assert draft.text_content == "a composition worth keeping"
        assert draft.version == 1

        before = _counts(reopened)
        replay = _save(reopened, _save_command())
        assert isinstance(replay, SuccessResponseEnvelope), replay
        assert replay.result == response.result
        after = _counts(reopened)
        assert after["omnivia_chat_drafts"] == before["omnivia_chat_drafts"]
    finally:
        reopened.connection.close()


# --- R151.D2: Core owns the draft -- no silent overwrite, CAS discard, consumed by the send


def test_a_first_save_never_overwrites_a_draft_it_did_not_see(seeded: m1.Owned) -> None:
    _save(seeded, _save_command(text="typed in the first window"))
    before = _counts(seeded)
    response = _save(
        seeded,
        _save_command(command_id="cmd-d2-other-window", text="typed in a second window"),
        idempotency_key="idem-cmd-d2-other-window",
        request_id="req-cmd-d2-other-window",
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["command_result"] == {
        "commandId": "cmd-d2-other-window",
        "status": "conflict",
        "resultRef": "draft:cmd-c5a-save.draft",
        "currentVersion": 1,
    }
    after = _counts(seeded)
    assert {t: after[t] for t in CHAT_TABLES} == {t: before[t] for t in CHAT_TABLES}
    kept = _draft(seeded, "cmd-c5a-save.draft")
    assert kept is not None and kept.text_content == "typed in the first window"


def test_a_discard_at_a_stale_version_keeps_the_newer_draft(seeded: m1.Owned) -> None:
    _save(seeded, _save_command(text="first"))
    _save(
        seeded,
        _save_command(command_id="cmd-d2-newer", text="newer text", expected_version=1),
        idempotency_key="idem-cmd-d2-newer",
        request_id="req-cmd-d2-newer",
    )
    response = _discard(seeded, draft_id="cmd-c5a-save.draft", expected_version=1)
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["command_result"]["status"] == "conflict"
    assert response.result["command_result"]["currentVersion"] == 2
    kept = _draft(seeded, "cmd-c5a-save.draft")
    assert kept is not None and (kept.text_content, kept.version) == ("newer text", 2)

    emptied = _discard(
        seeded,
        draft_id="cmd-c5a-save.draft",
        expected_version=2,
        command_id="cmd-d2-discard-current",
        idempotency_key="idem-cmd-d2-discard-current",
        request_id="req-cmd-d2-discard-current",
    )
    assert isinstance(emptied, SuccessResponseEnvelope), emptied
    assert emptied.result["command_result"] == {
        "commandId": "cmd-d2-discard-current",
        "status": "completed",
        "resultRef": "draft:cmd-c5a-save.draft",
        "currentVersion": 3,
    }


def _send_consuming(holder: m1.Owned, kind: str, consumes: Mapping[str, Any]) -> Any:
    if kind == "SubmitMessage":
        command = _submit_command(
            command_id="cmd-d2-send",
            message_id="cmd-d2-send.msg",
            actorId=PRINCIPAL,
            consumesDraft=dict(consumes),
        )
    elif kind == "EnqueueMessage":
        command = gb05._enqueue_command(command_id="cmd-d2-send", consumesDraft=dict(consumes))
    else:
        job_id = steer._running(holder)
        return steer._send(holder, steer._steer(job_id, command_id="cmd-d2-send", consumesDraft=dict(consumes)))
    return _dispatcher(holder).dispatch(
        _request(command, command_name=kind, idempotency_key="idem-cmd-d2-send", request_id="req-cmd-d2-send")
    )


@pytest.mark.parametrize("kind", ["SubmitMessage", "EnqueueMessage", "SubmitSteeringInput"])
@pytest.mark.parametrize("case", ["consumed", "kept-newer", "absent"])
def test_a_send_consumes_its_draft_in_its_own_transaction_only_at_the_version_sent(
    seeded: m1.Owned, kind: str, case: str
) -> None:
    _save(seeded, _save_command(text="the text being sent"))
    if case == "kept-newer":
        _save(
            seeded,
            _save_command(command_id="cmd-d2-typed-after", text="typed after pressing send", expected_version=1),
            idempotency_key="idem-cmd-d2-typed-after",
            request_id="req-cmd-d2-typed-after",
        )
    draft_id = "cmd-c5a-save.draft" if case != "absent" else "cmd-d2-no-such.draft"

    response = _send_consuming(seeded, kind, {"draftId": draft_id, "version": 1})
    assert isinstance(response, SuccessResponseEnvelope), response
    consumption = response.result["command_result"]["draftConsumption"]
    draft = _draft(seeded, "cmd-c5a-save.draft")
    assert draft is not None
    if case == "consumed":
        assert consumption == {"draftId": draft_id, "outcome": "consumed", "version": 2}
        assert (draft.text_content, draft.version) == ("", 2)
    elif case == "kept-newer":
        assert consumption == {"draftId": draft_id, "outcome": "kept-newer", "version": 2}
        assert (draft.text_content, draft.version) == ("typed after pressing send", 2)
    else:
        assert consumption == {"draftId": draft_id, "outcome": "absent"}
        assert (draft.text_content, draft.version) == ("the text being sent", 1)


def test_a_send_without_consumes_draft_reports_none_and_leaves_the_draft(seeded: m1.Owned) -> None:
    _save(seeded, _save_command(text="kept"))
    response = _dispatcher(seeded).dispatch(
        _request(_submit_command(command_id="cmd-d2-plain", message_id="cmd-d2-plain.msg", actorId=PRINCIPAL))
    )
    assert isinstance(response, SuccessResponseEnvelope), response
    assert "draftConsumption" not in response.result["command_result"]
    kept = _draft(seeded, "cmd-c5a-save.draft")
    assert kept is not None and kept.text_content == "kept"


def test_a_snapshot_taken_from_a_device_shows_the_drafts_saved_without_one(seeded: m1.Owned) -> None:
    """SaveDraft names no device, so drafts are written at device ""; a device-scoped
    snapshot (its view state is per device) must still show them."""
    _save(seeded, _save_command(text="saved from any window"))
    with chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        writer.insert_view_state(
            conversation_id=CONVERSATION_ID,
            actor_id=PRINCIPAL,
            device_id="device-d2",
            active_branch_id=BRANCH_ID,
            last_seen_graph_revision=GRAPH_REVISION,
            schema_version=1,
            updated_at_us=BASE_US + 5,
        )
    query = {
        "requestId": "req-d2-device",
        "workspaceId": WORKSPACE_ID,
        "conversationId": CONVERSATION_ID,
        "actorId": PRINCIPAL,
        "deviceId": "device-d2",
    }
    context = gb05._snapshot_context("req-d2-device")
    snapshot = resolve_chat_snapshot(
        seeded.connection,
        ChatSnapshotInput(conversation_id=CONVERSATION_ID, snapshot_query=query),
        context,
    )["snapshot"]
    assert [draft["text"] for draft in snapshot["composerDrafts"]] == ["saved from any window"]


def test_a_send_never_consumes_another_actors_draft(seeded: m1.Owned) -> None:
    with chat.chat_writer(
        seeded.connection, seeded.identity, workspace_id=WORKSPACE_ID, fencing_generation=seeded.generation
    ) as writer:
        writer.insert_draft(
            draft_id="draft-d2-someone-else",
            conversation_id=CONVERSATION_ID,
            actor_id=ACTOR_ID,
            mode="normal",
            text_content="theirs",
            references=(),
            source_message_id=None,
            target=None,
            schema_version=1,
            updated_at_us=BASE_US + 7,
        )
    response = _send_consuming(seeded, "SubmitMessage", {"draftId": "draft-d2-someone-else", "version": 1})
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["command_result"]["draftConsumption"] == {
        "draftId": "draft-d2-someone-else",
        "outcome": "absent",
    }
    theirs = _draft(seeded, "draft-d2-someone-else")
    assert theirs is not None and (theirs.text_content, theirs.version) == ("theirs", 1)


# --- D2 refute round 1: principal, mode, scope, references, and the decode edges -------


def _seed_draft(holder: m1.Owned, draft_id: str, **fields: Any) -> None:
    values: dict[str, Any] = {
        "draft_id": draft_id,
        "conversation_id": CONVERSATION_ID,
        "actor_id": PRINCIPAL,
        "mode": "normal",
        "text_content": "seeded",
        "references": (),
        "schema_version": 1,
        "updated_at_us": BASE_US + 7,
        **fields,
    }
    with chat.chat_writer(
        holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
    ) as writer:
        writer.insert_draft(**values)


def test_a_send_naming_another_actor_may_not_consume_any_draft(seeded: m1.Owned) -> None:
    _seed_draft(seeded, "draft-d2-theirs", actor_id=ACTOR_ID, text_content="theirs")
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            _submit_command(
                command_id="cmd-d2-as-them",
                message_id="cmd-d2-as-them.msg",
                consumesDraft={"draftId": "draft-d2-theirs", "version": 1},
            ),
            idempotency_key="idem-d2-as-them",
            request_id="req-d2-as-them",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before
    theirs = _draft(seeded, "draft-d2-theirs")
    assert theirs is not None and (theirs.text_content, theirs.version) == ("theirs", 1)


@pytest.mark.parametrize("where", ["edit-mode", "other-conversation"])
def test_a_send_consumes_only_a_sendable_draft_of_its_own_conversation(seeded: m1.Owned, where: str) -> None:
    if where == "edit-mode":
        _seed_draft(seeded, "draft-d2-elsewhere", mode="edit_message", source_message_id=ROOT_MESSAGE_ID)
    else:
        gb05._another_conversation(seeded)
        _seed_draft(seeded, "draft-d2-elsewhere", conversation_id=gb05.OTHER_CONVERSATION_ID)
    response = _send_consuming(seeded, "SubmitMessage", {"draftId": "draft-d2-elsewhere", "version": 1})
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["command_result"]["draftConsumption"] == {
        "draftId": "draft-d2-elsewhere",
        "outcome": "absent",
    }
    kept = _draft(seeded, "draft-d2-elsewhere")
    assert kept is not None and (kept.text_content, kept.version) == ("seeded", 1)


def test_consuming_a_draft_empties_its_references_too(seeded: m1.Owned) -> None:
    _seed_draft(
        seeded,
        "draft-d2-with-refs",
        references=({"kind": "attachment", "referenceId": "file-d2", "sourceRevision": "sha256:" + "a" * 64},),
    )
    response = _send_consuming(seeded, "SubmitMessage", {"draftId": "draft-d2-with-refs", "version": 1})
    assert isinstance(response, SuccessResponseEnvelope), response
    emptied = _draft(seeded, "draft-d2-with-refs")
    assert emptied is not None
    assert (emptied.text_content, tuple(emptied.references), emptied.target, emptied.version) == ("", (), None, 2)


def test_a_first_save_echoes_version_one_and_another_draft_id_settles_a_conflict(seeded: m1.Owned) -> None:
    first = _save(seeded, _save_command())
    assert isinstance(first, SuccessResponseEnvelope), first
    assert first.result["command_result"]["currentVersion"] == 1
    other = _save(
        seeded,
        _save_command(command_id="cmd-d2-other-id", draft_id="draft-d2-client-minted", expected_version=1),
        idempotency_key="idem-cmd-d2-other-id",
        request_id="req-cmd-d2-other-id",
    )
    assert isinstance(other, SuccessResponseEnvelope), other
    assert other.result["command_result"] == {
        "commandId": "cmd-d2-other-id",
        "status": "conflict",
        "resultRef": "draft:cmd-c5a-save.draft",
        "currentVersion": 1,
    }


@pytest.mark.parametrize(
    "consumes",
    [
        {"draftId": "cmd-c5a-save.draft", "version": 1, "extra": True},
        {"draftId": "cmd-c5a-save.draft", "version": "1"},
        {"draftId": "cmd-c5a-save.draft", "version": 0},
        {"draftId": "cmd-c5a-save.draft"},
    ],
    ids=["extra-key", "string-version", "zero-version", "no-version"],
)
def test_a_malformed_consumes_draft_is_refused_before_any_write(
    seeded: m1.Owned, consumes: dict[str, Any]
) -> None:
    _save(seeded, _save_command())
    before = _counts(seeded)
    response = _send_consuming(seeded, "SubmitMessage", consumes)
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before


def test_a_discard_must_state_the_version_it_saw(seeded: m1.Owned) -> None:
    _save(seeded, _save_command())
    before = _counts(seeded)
    response = _dispatcher(seeded).dispatch(
        _request(
            {
                "protocolVersion": PROTOCOL_VERSION,
                "commandId": "cmd-d2-discard-blind",
                "workspaceId": WORKSPACE_ID,
                "conversationId": CONVERSATION_ID,
                "actorId": PRINCIPAL,
                "draftId": "cmd-c5a-save.draft",
            },
            command_name="DiscardDraft",
            idempotency_key="idem-d2-discard-blind",
            request_id="req-d2-discard-blind",
        )
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == "invalid_request"
    assert _counts(seeded) == before
