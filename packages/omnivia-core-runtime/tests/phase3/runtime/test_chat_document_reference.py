"""F1 (R151.D13): Core read-by-reference for the Document Reference viewer.

`ReferenceResolveQuery` over the public `chat.query` seam: one case per D13 state, the
read authority revalidated at every call (principal, Workspace, Conversation, labels),
and a refusal that says nothing about the file. Reuses the C7A/D7 harness: the
`seeded` conversation and evidence seeded the way production holds it.
"""

# ruff: noqa: F811

from __future__ import annotations

import json
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_attachment_submission as sub
import test_chat_attachments as att
import test_v06_5_s0_mutation_foundation as s0
from omnivia_core_runtime.service.application import CHAT_FAMILY_PURPOSES
from omnivia_core_runtime.service.chat_attachment_authority import (
    ReferenceUnavailable,
    resolve_reference,
)
from omnivia_core_runtime.service.chat_query import resolve_chat_query
from omnivia_core_runtime.service.operations import OperationContext, OperationError
from omnivia_core_runtime.storage import chat, chat_attachments
from omnivia_core_runtime.workspace.blob_publication import blob_path
from test_chat_attachments import _ref, _refused, _seed_file
from test_chat_offline_queue import owned, seeded  # noqa: F401  (pytest fixtures)
from test_chat_submit_message_resolver import (
    BASE_US,
    CONVERSATION_ID,
    PRINCIPAL,
    WORKSPACE_ID,
)

from omnivia_core.chat_contract.v1 import ChatContractDecodeError
from omnivia_core.chat_contract.v1.codec import validate_chat_query_result
from omnivia_core.contracts.v1 import SuccessResponseEnvelope, get_operation_metadata
from omnivia_core.contracts.v1.generated import ChatQueryInput

RESOLVE = "ReferenceResolveQuery"
OTHER_CONVERSATION = "conv-f1-other"


@pytest.fixture
def svc(seeded: m1.Owned) -> Any:
    return att._service(seeded)


def _query(name: str, reference_id: str, revision: str, **fields: Any) -> dict[str, Any]:
    return {
        "requestId": f"req-{name}",
        "workspaceId": WORKSPACE_ID,
        "actorId": PRINCIPAL,
        "conversationId": CONVERSATION_ID,
        "referenceId": reference_id,
        "sourceRevision": revision,
        **fields,
    }


def _ask(service: Any, name: str, reference_id: str, revision: str, **fields: Any) -> Any:
    query = _query(name, reference_id, revision, **fields)
    return att._dispatcher(service).dispatch(
        s0.envelope_for(
            get_operation_metadata("chat.query"),
            operation_input={"query_name": name, "query": query},
            request_id=query["requestId"],
            workspace_id=WORKSPACE_ID,
            purpose=CHAT_FAMILY_PURPOSES["chat.query"],
        )
    )


def _answer(service: Any, name: str, reference_id: str, revision: str, **fields: Any) -> dict[str, Any]:
    response = _ask(service, name, reference_id, revision, **fields)
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["query_name"] == name
    result = json.loads(json.dumps(response.result["query_result"]))
    validate_chat_query_result(name, result)
    return result


def _resolved(service: Any, reference_id: str, revision: str, **fields: Any) -> dict[str, Any]:
    return _answer(service, RESOLVE, reference_id, revision, **fields)


def _refusal(result: dict[str, Any]) -> str:
    """The reason of an invalid answer, which must carry nothing else about the file."""
    assert set(result) == {"revalidation"}, result
    revalidation = result["revalidation"]
    assert revalidation["outcome"] == "invalid"
    assert "sourceRevision" not in revalidation
    return str(revalidation["failure"]["reason"])


def _staged(service: Any, name: str, content: bytes, **fields: Any) -> str:
    revision = _seed_file(service, name, content, **fields)
    assert isinstance(sub._stage(service, name, command_id=f"cmd-stage-{name}"), SuccessResponseEnvelope)
    return revision


def _label(service: Any, evidence_id: str, label: str = "finance.private") -> None:
    with att._fenced(service):
        service.connection.execute(
            "INSERT INTO omnivia_evidence_permission_labels (label_event_id, evidence_id, "
            "workspace_id, label_sequence, label_action, permission_label, recorded_at_us) "
            "VALUES (?, ?, ?, 1, 'attached', ?, ?)",
            (f"lbl-{evidence_id}", evidence_id, WORKSPACE_ID, label, BASE_US + 2),
        )


def _other_conversation(service: Any) -> None:
    with chat.chat_writer(
        service.connection, service.identity, workspace_id=WORKSPACE_ID, fencing_generation=service.generation
    ) as writer:
        writer.append_conversation(
            conversation_id=OTHER_CONVERSATION,
            state="active",
            graph_revision=1,
            latest_conversation_sequence=0,
            schema_version=1,
            created_by_actor_id=PRINCIPAL,
            created_at_us=BASE_US,
            updated_at_us=BASE_US,
        )


# --- ReferenceResolveQuery: one case per state -----------------------------------------


def test_a_staged_or_sent_text_file_resolves_with_its_type_and_size(svc: Any) -> None:
    loose = _staged(svc, "file-loose", b"# notes\n", media_type="text/markdown")
    sent = _staged(svc, "file-sent", b"plain words")
    assert isinstance(sub._submit(svc, [_ref("file-sent", sent)]), SuccessResponseEnvelope)

    assert _resolved(svc, "file-loose", loose) == {
        "revalidation": {
            "kind": "attachment",
            "referenceId": "file-loose",
            "outcome": "valid",
            "sourceRevision": loose,
        },
        "mediaType": "text/markdown",
        "sizeBytes": len(b"# notes\n"),
    }
    assert _resolved(svc, "file-sent", sent)["sizeBytes"] == len(b"plain words")


def test_deleted_is_not_found_whether_never_staged_removed_or_its_bytes_are_gone(svc: Any) -> None:
    unstaged = _seed_file(svc, "file-unstaged", b"never staged")
    removed = _staged(svc, "file-removed", b"removed")
    assert isinstance(sub._remove(svc, "file-removed", command_id="cmd-remove-removed"), SuccessResponseEnvelope)
    gone = _staged(svc, "file-gone", b"gone")
    blob_path(svc.layout.blobs_path, att._digest(b"gone")).unlink()

    assert _refusal(_resolved(svc, "file-unstaged", unstaged)) == "not_found"
    assert _refusal(_resolved(svc, "file-removed", removed)) == "not_found"
    assert _refusal(_resolved(svc, "file-gone", gone)) == "not_found"
    assert _refusal(_resolved(svc, "file-nothing", unstaged)) == "not_found"


def test_expired_is_retention_expired(svc: Any) -> None:
    revision = _staged(svc, "file-expired", b"left in the tray")
    row = att._row(svc, "file-expired")
    assert row is not None
    with att._fenced(svc):
        assert chat_attachments.expire_abandoned_stages(
            svc.connection, workspace_id=WORKSPACE_ID, now_us=row.updated_at_us + chat_attachments.STAGING_EXPIRY_US
        ) == 1
    assert _refusal(_resolved(svc, "file-expired", revision)) == "retention_expired"


def test_revoked_is_permission_denied_for_a_tombstoned_source_or_a_label_the_grant_lacks(svc: Any) -> None:
    tombstoned = _staged(svc, "file-tombstoned", b"withdrawn")
    att._tombstone(svc, "file-tombstoned")
    labelled = _staged(svc, "file-labelled", b"restricted")
    _label(svc, "file-labelled")

    assert _refusal(_resolved(svc, "file-tombstoned", tombstoned)) == "permission_denied"
    # The test principal is not the configured local owner, so its grant holds no label.
    assert _refusal(_resolved(svc, "file-labelled", labelled)) == "permission_denied"


def test_the_configured_local_owners_grant_admits_a_labelled_file(svc: Any) -> None:
    revision = _seed_file(svc, "file-owner", b"the owner's own")
    _label(svc, "file-owner")
    with att._fenced(svc):
        att._raw_stage(svc, "file-owner", revision=revision, digest=att._digest(b"the owner's own"), actor_id="local-user")

    def resolve(actor_id: str) -> Any:
        return resolve_reference(
            svc.connection,
            workspace_id=WORKSPACE_ID,
            conversation_id=CONVERSATION_ID,
            actor_id=actor_id,
            reference_id="file-owner",
            source_revision=revision,
            blobs_root=svc.layout.blobs_path,
        )

    row, evidence = resolve("local-user")
    assert (row.actor_id, evidence.permission_labels) == ("local-user", ("finance.private",))
    with pytest.raises(ReferenceUnavailable) as refused:
        resolve(PRINCIPAL)
    assert refused.value.reason == "not_found"  # the principal never staged it


def test_another_revision_is_source_revision_unavailable(svc: Any) -> None:
    _staged(svc, "file-pinned", b"version one")
    assert _refusal(_resolved(svc, "file-pinned", att._digest(b"version two"))) == "source_revision_unavailable"


def test_a_type_the_viewer_does_not_read_is_target_incompatible(svc: Any) -> None:
    revision = _staged(svc, "file-pdf", b"%PDF-1.7", media_type="application/pdf")
    assert _refusal(_resolved(svc, "file-pdf", revision)) == "target_incompatible"


# --- ReferenceResolveQuery: the read authority -----------------------------------------


def test_another_actors_or_another_conversations_stage_is_not_found(svc: Any) -> None:
    revision = _seed_file(svc, "file-theirs", b"theirs")
    with att._fenced(svc):
        att._raw_stage(svc, "file-theirs", revision=revision, digest=att._digest(b"theirs"), actor_id="actor-other")
    _other_conversation(svc)
    elsewhere = _seed_file(svc, "file-elsewhere", b"elsewhere")
    assert isinstance(
        att._stage(svc, "file-elsewhere", command_id="cmd-stage-elsewhere", conversationId=OTHER_CONVERSATION),
        SuccessResponseEnvelope,
    )

    assert _refusal(_resolved(svc, "file-theirs", revision)) == "not_found"
    assert _refusal(_resolved(svc, "file-elsewhere", elsewhere)) == "not_found"
    assert _resolved(svc, "file-elsewhere", elsewhere, conversationId=OTHER_CONVERSATION)["revalidation"][
        "outcome"
    ] == "valid"


def test_the_request_is_held_to_its_envelope_and_an_accessible_conversation(svc: Any) -> None:
    revision = _staged(svc, "file-mine", b"mine")
    _refused(_ask(svc, RESOLVE, "file-mine", revision, actorId="actor-other"), "invalid_request")
    _refused(_ask(svc, RESOLVE, "file-mine", revision, workspaceId="ws-other"), "invalid_request")
    _refused(_ask(svc, RESOLVE, "file-mine", revision, conversationId="conv-unknown"), "not_found")
    _refused(_ask(svc, RESOLVE, "file-mine", revision, path="/etc/passwd"), "invalid_request")


def test_without_the_blob_store_a_resolve_refuses_rather_than_guess(svc: Any) -> None:
    revision = _staged(svc, "file-a", b"a")
    query = _query(RESOLVE, "file-a", revision)
    context = OperationContext(
        request=s0.envelope_for(
            get_operation_metadata("chat.query"),
            operation_input={"query_name": RESOLVE, "query": query},
            request_id=query["requestId"],
            workspace_id=WORKSPACE_ID,
        ),
        principal=PRINCIPAL,
        workspace_id=WORKSPACE_ID,
        granted_operations=frozenset({"chat.query"}),
    )
    with pytest.raises(OperationError) as refused:
        resolve_chat_query(svc.connection, ChatQueryInput(query_name=RESOLVE, query=query), context)
    assert refused.value.code == "dependency_unavailable"


def test_the_result_schema_refuses_file_facts_beside_a_refusal() -> None:
    invalid = {
        "revalidation": {
            "kind": "attachment",
            "referenceId": "file-x",
            "outcome": "invalid",
            "failure": {"referenceId": "file-x", "reason": "permission_denied", "safeMessage": "no"},
        },
        "sizeBytes": 3,
    }
    with pytest.raises(ChatContractDecodeError):
        validate_chat_query_result(RESOLVE, invalid)
    with pytest.raises(ChatContractDecodeError):
        validate_chat_query_result(
            RESOLVE,
            {"revalidation": {"kind": "attachment", "referenceId": "file-x", "outcome": "valid"}},
        )

