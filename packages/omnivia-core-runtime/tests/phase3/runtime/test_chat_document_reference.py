"""F1 (R151.D13): Core read-by-reference for the Document Reference viewer.

`ReferenceResolveQuery` over the public `chat.query` seam: one case per D13 state, the
read authority revalidated at every call (principal, Workspace, Conversation, labels),
and a refusal that says nothing about the file. Reuses the C7A/D7 harness: the
`seeded` conversation and evidence seeded the way production holds it.
"""

# ruff: noqa: F811

from __future__ import annotations

import base64
import json
import random
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_attachment_submission as sub
import test_chat_attachments as att
import test_chat_offline_queue as gb05
import test_chat_text_transport_migration as t34
import test_v06_5_s0_mutation_foundation as s0
from omnivia_core_runtime.service.application import CHAT_FAMILY_PURPOSES
from omnivia_core_runtime.service.chat_attachment_authority import (
    ReferenceUnavailable,
    resolve_reference,
)
from omnivia_core_runtime.service.chat_query import resolve_chat_query
from omnivia_core_runtime.service.chat_submit import _safe_display_name
from omnivia_core_runtime.service.operations import OperationContext, OperationError
from omnivia_core_runtime.storage import chat, chat_attachments
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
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


def test_a_source_deleted_by_a_tombstone_is_not_found(svc: Any) -> None:
    """D13's deleted, not its revoked: the refuter's probe, inverted."""
    revision = _staged(svc, "file-del", b"deleted at source")
    att._tombstone(svc, "file-del")
    assert _refusal(_resolved(svc, "file-del", revision)) == "not_found"


def test_revoked_is_permission_denied_for_a_label_the_grant_lacks(svc: Any) -> None:
    labelled = _staged(svc, "file-labelled", b"restricted")
    _label(svc, "file-labelled")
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


@pytest.mark.parametrize(
    ("name", "fields"), [("ReferenceResolveQuery", {}), ("ReferenceReadQuery", {"offset": 0, "length": 1})]
)
def test_without_the_blob_store_a_reference_read_refuses_rather_than_guess(
    svc: Any, name: str, fields: dict[str, int]
) -> None:
    revision = _staged(svc, "file-a", b"a")
    query = _query(name, "file-a", revision, **fields)
    context = OperationContext(
        request=s0.envelope_for(
            get_operation_metadata("chat.query"),
            operation_input={"query_name": name, "query": query},
            request_id=query["requestId"],
            workspace_id=WORKSPACE_ID,
        ),
        principal=PRINCIPAL,
        workspace_id=WORKSPACE_ID,
        granted_operations=frozenset({"chat.query"}),
    )
    with pytest.raises(OperationError) as refused:
        resolve_chat_query(svc.connection, ChatQueryInput(query_name=name, query=query), context)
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



# --- F1-2: the bounded safe name (0088) ------------------------------------------------


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("plan.md", "plan.md"),
        ("/Users/someone/Private/plan.md", "plan.md"),
        ("C:\\Users\\someone\\plan.md", "plan.md"),
        ("  notes\u202egpj.md\u0007\n", "notesgpj.md"),
        ("\u2028\u200b", None),
        ("folder/", None),
        ("a" * 200, "a" * 117 + "..."),
        ("\U0001f600" * 70, "\U0001f600" * 58 + "..."),
    ],
)
def test_the_sanitiser_keeps_a_bounded_base_name_and_nothing_else(given: str, stored: str | None) -> None:
    assert _safe_display_name(given) == stored
    if stored is not None:
        assert len(stored.encode("utf-16-le")) // 2 <= 120


def _stage_named(service: Any, name: str, content: bytes, display_name: Any, **fields: Any) -> Any:
    _seed_file(service, name, content, **fields)
    return att._stage(service, name, command_id=f"cmd-stage-{name}", displayName=display_name)


def test_a_staged_name_is_returned_only_while_the_read_authority_passes(svc: Any) -> None:
    assert isinstance(_stage_named(svc, "file-named", b"named", "/home/me/Q3 plan.md"), SuccessResponseEnvelope)
    assert isinstance(_stage_named(svc, "file-named-gone", b"gone", "gone.md"), SuccessResponseEnvelope)
    revision = att._digest(b"named")
    assert att._row(svc, "file-named").display_name == "Q3 plan.md"  # type: ignore[union-attr]
    assert _resolved(svc, "file-named", revision)["displayName"] == "Q3 plan.md"

    # The committed part never carries it, so nothing outside the read can show it.
    assert isinstance(sub._submit(svc, [_ref("file-named", revision)]), SuccessResponseEnvelope)
    payloads = [
        json.loads(row[0])
        for row in svc.connection.execute(
            "SELECT payload_json FROM omnivia_chat_message_parts WHERE part_type = 'attachment'"
        )
    ]
    assert payloads and all(set(payload) == {"attachmentReference", "mediaType", "sizeBytes"} for payload in payloads)

    # Denied or gone: the answer is the reason alone, never the name.
    _label(svc, "file-named")
    assert _refusal(_resolved(svc, "file-named", revision)) == "permission_denied"
    assert _refusal(_resolved(svc, "file-named", att._digest(b"other"))) == "permission_denied"
    att._tombstone(svc, "file-named-gone")
    assert _refusal(_resolved(svc, "file-named-gone", att._digest(b"gone"))) == "not_found"


def test_a_name_is_set_once_and_a_stage_without_one_has_none(svc: Any) -> None:
    revision = _staged(svc, "file-unnamed", b"unnamed")
    assert "displayName" not in _resolved(svc, "file-unnamed", revision)
    assert isinstance(_stage_named(svc, "file-once", b"once", "first.txt"), SuccessResponseEnvelope)
    assert isinstance(sub._remove(svc, "file-once", command_id="cmd-remove-once"), SuccessResponseEnvelope)
    assert isinstance(
        att._stage(svc, "file-once", command_id="cmd-restage-once", displayName="second.txt"), SuccessResponseEnvelope
    )
    assert att._row(svc, "file-once").display_name == "first.txt"  # type: ignore[union-attr]


def test_the_stage_request_bounds_its_name_and_only_a_stage_may_state_one(svc: Any) -> None:
    _refused(_stage_named(svc, "file-long", b"long", "a" * 1025), "invalid_request")
    _refused(_stage_named(svc, "file-number", b"number", 7), "invalid_request")
    _refused(_stage_named(svc, "file-empty", b"empty", ""), "invalid_request")
    _staged(svc, "file-r", b"r")
    _refused(att._remove(svc, "file-r", command_id="cmd-remove-r", displayName="r.txt"), "invalid_request")


def test_0088_holds_the_name_bound_and_refuses_a_rename(svc: Any) -> None:
    revision = _seed_file(svc, "file-raw", b"raw")
    digest = att._digest(b"raw")
    for unsafe in ("a/b.txt", "a\\b.txt", "x" * 121, "", "nul\x00.txt"):
        with att._fenced(svc), pytest.raises(sqlite3.IntegrityError):
            att._raw_stage(svc, "file-raw", revision=revision, digest=digest, display_name=unsafe)
    with att._fenced(svc):
        att._raw_stage(svc, "file-raw", revision=revision, digest=digest, display_name="raw.txt")
    with att._fenced(svc), pytest.raises(sqlite3.IntegrityError, match="set once"):
        svc.connection.execute(
            "UPDATE omnivia_chat_staged_attachments SET display_name = 'renamed.txt' "
            "WHERE attachment_reference_id = 'file-raw'"
        )


def test_0088_upgrades_an_existing_stage_with_no_name_and_it_still_resolves(tmp_path: Path) -> None:
    path = tmp_path / "workspace-through-0087.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(87):
        m1.bootstrap_and_migrate(path, workspace_id=m1.WORKSPACE_ID)
        holder = m1.take_ownership(path)
        try:
            service = att._service(holder)
            gb05._seed_restart_workspace(holder)
            revision = _seed_file(service, "file-before", b"staged at 0087")
            with att._fenced(service):
                att._raw_stage(service, "file-before", revision=revision, digest=att._digest(b"staged at 0087"))
        finally:
            holder.connection.close()

    # 89 (V1-3c) the voice session table, 90 (governed actions 2b) the effect guards,
    # 91 trigger schedules, 92 action approvals, 93 agent handoffs, 94 provider token
    # reservations, 95 B2 run-dispatch reservations and 96 B2 generated-content
    # observations follow; this upgrade still ends at head (0096).
    assert [migration.version for migration in t34.apply_remaining_migrations(path)] == [88, 89, 90, 91, 92, 93, 94, 95, 96]
    upgraded = m1.take_ownership(path)
    try:
        service = att._service(upgraded)
        assert att._row(service, "file-before").display_name is None  # type: ignore[union-attr]
        assert _resolved(service, "file-before", revision) == {
            "revalidation": {
                "kind": "attachment",
                "referenceId": "file-before",
                "outcome": "valid",
                "sourceRevision": revision,
            },
            "mediaType": "text/plain",
            "sizeBytes": len(b"staged at 0087"),
        }
        assert isinstance(_stage_named(service, "file-after", b"after", "after.md"), SuccessResponseEnvelope)
        assert _resolved(service, "file-after", att._digest(b"after"))["displayName"] == "after.md"
    finally:
        upgraded.connection.close()


# --- F1-3: ReferenceReadQuery, a bounded revision-pinned range --------------------------

READ = "ReferenceReadQuery"
TEXT = "# Heading\nA line of text, and one more é accent.\n".encode()


def _read(service: Any, reference_id: str, revision: str, offset: int, length: int, **fields: Any) -> dict[str, Any]:
    return _answer(service, READ, reference_id, revision, offset=offset, length=length, **fields)


def _bytes(result: dict[str, Any]) -> bytes:
    assert result["revalidation"]["outcome"] == "valid", result
    return base64.b64decode(result["contentBase64"], validate=True)


def test_ranges_read_back_the_exact_bytes_and_are_cut_at_the_end(svc: Any) -> None:
    revision = _staged(svc, "file-doc", TEXT, media_type="text/markdown")
    first = _read(svc, "file-doc", revision, 0, 10)
    assert {key: first[key] for key in ("mediaType", "sizeBytes", "offset")} == {
        "mediaType": "text/markdown",
        "sizeBytes": len(TEXT),
        "offset": 0,
    }
    pieces, offset = [], 0
    while offset < len(TEXT):
        pieces.append(_bytes(_read(svc, "file-doc", revision, offset, 7)))
        offset += 7
    assert b"".join(pieces) == TEXT
    assert _bytes(_read(svc, "file-doc", revision, len(TEXT) - 3, 1024)) == TEXT[-3:]
    assert _bytes(_read(svc, "file-doc", revision, len(TEXT), 1)) == b""
    assert _bytes(_read(svc, "file-doc", revision, len(TEXT) + 100, 1)) == b""
    assert _bytes(_read(svc, "file-doc", revision, 0, 1024 * 1024)) == TEXT


def test_a_range_outside_the_bounds_is_refused_before_any_read(svc: Any) -> None:
    revision = _staged(svc, "file-bounds", TEXT)
    for offset, length in ((0, 0), (0, 1024 * 1024 + 1), (-1, 10)):
        _refused(_ask(svc, READ, "file-bounds", revision, offset=offset, length=length), "invalid_request")
    _refused(_ask(svc, READ, "file-bounds", revision, offset=0), "invalid_request")


def test_another_revision_is_refused_and_returns_no_bytes(svc: Any) -> None:
    _staged(svc, "file-rev", TEXT)
    assert _refusal(_read(svc, "file-rev", att._digest(b"another"), 0, 10)) == "source_revision_unavailable"


def test_a_file_deleted_or_revoked_between_two_reads_refuses_the_second(svc: Any) -> None:
    revision = _staged(svc, "file-revoked", TEXT)
    labelled = _staged(svc, "file-relabelled", TEXT + b"!")
    assert _bytes(_read(svc, "file-revoked", revision, 0, 5)) == TEXT[:5]
    assert _bytes(_read(svc, "file-relabelled", labelled, 0, 5)) == TEXT[:5]
    att._tombstone(svc, "file-revoked")
    _label(svc, "file-relabelled")
    assert _refusal(_read(svc, "file-revoked", revision, 5, 5)) == "not_found"
    assert _refusal(_read(svc, "file-relabelled", labelled, 5, 5)) == "permission_denied"


def test_a_read_is_held_to_the_principal_workspace_and_conversation(svc: Any) -> None:
    mine = _staged(svc, "file-own", TEXT)
    theirs = _seed_file(svc, "file-their", b"their text")
    with att._fenced(svc):
        att._raw_stage(svc, "file-their", revision=theirs, digest=att._digest(b"their text"), actor_id="actor-other")
    _other_conversation(svc)

    assert _refusal(_read(svc, "file-their", theirs, 0, 5)) == "not_found"
    assert _refusal(_read(svc, "file-own", mine, 0, 5, conversationId=OTHER_CONVERSATION)) == "not_found"
    _refused(_ask(svc, READ, "file-own", mine, offset=0, length=5, actorId="actor-other"), "invalid_request")
    _refused(_ask(svc, READ, "file-own", mine, offset=0, length=5, workspaceId="ws-other"), "invalid_request")
    _refused(_ask(svc, READ, "file-own", mine, offset=0, length=5, conversationId="conv-unknown"), "not_found")


def test_bytes_that_no_longer_match_their_address_are_never_served(svc: Any) -> None:
    revision = _staged(svc, "file-tampered", TEXT)
    target = blob_path(svc.layout.blobs_path, att._digest(TEXT))
    target.chmod(0o600)
    with target.open("r+b") as handle:
        handle.write(b"X")
    assert _refusal(_read(svc, "file-tampered", revision, 1, 5)) == "not_found"


def test_an_object_altered_in_place_never_resolves_valid_with_its_name(svc: Any) -> None:
    """The refuter's probe, inverted: resolve and read agree on bytes that do not verify."""
    assert isinstance(_stage_named(svc, "file-altered", TEXT, "t.md"), SuccessResponseEnvelope)
    revision = att._digest(TEXT)
    assert _resolved(svc, "file-altered", revision)["displayName"] == "t.md"
    target = blob_path(svc.layout.blobs_path, revision)
    target.chmod(0o600)
    with target.open("r+b") as handle:
        handle.write(b"X")
    assert _refusal(_resolved(svc, "file-altered", revision)) == "not_found"
    assert _refusal(_read(svc, "file-altered", revision, 0, 5)) == "not_found"


def test_a_read_refuses_a_type_the_viewer_does_not_read(svc: Any) -> None:
    revision = _staged(svc, "file-image", b"\x89PNG....", media_type="image/png")
    assert _refusal(_read(svc, "file-image", revision, 0, 5)) == "target_incompatible"


_CONTRACTS = Path(__file__).resolve().parents[5] / "contracts"


def test_the_contract_texts_state_the_read_bounds_truthfully() -> None:
    """ReferenceReadQuery carries a byte `offset`, and 1 MiB bounds one read, not a file."""
    envelope = json.loads((_CONTRACTS / "application/v1/schemas/chat.schema.json").read_text(encoding="utf-8"))
    description = envelope["$defs"]["ChatQueryInput"]["description"]
    assert "an offset" not in description and "`offset` is a byte position" in description
    queries = json.loads((_CONTRACTS / "chat/v1/schemas/queries.schema.json").read_text(encoding="utf-8"))
    length = queries["$defs"]["ReferenceReadQuery"]["properties"]["length"]
    assert length["maximum"] == 1024 * 1024
    assert "capture limit" not in length["description"] and "several ranges" in length["description"]


_DROPPED = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


def _name_valid(name: str) -> bool:
    try:
        validate_chat_query_result(
            RESOLVE,
            {
                "revalidation": {"kind": "attachment", "referenceId": "file-x", "outcome": "valid"},
                "mediaType": "text/plain",
                "sizeBytes": 1,
                "displayName": name,
            },
        )
    except ChatContractDecodeError:
        return False
    return True


@pytest.mark.parametrize(
    "unsafe", ["\u202e", "\u200f", "\ufeff", "\u0085", "\u2028", "\ud800", "\U000e0041", "/", "\\"]
)
def test_the_name_schema_refuses_what_the_sanitiser_removes(unsafe: str) -> None:
    assert _name_valid("plan.md")
    assert not _name_valid(f"plan{unsafe}.md")


@pytest.mark.skipif(unicodedata.unidata_version != "14.0.0", reason="the schema states Unicode 14.0's classes")
def test_the_name_schema_excludes_exactly_the_sanitisers_categories() -> None:
    pattern = re.compile(
        json.loads((_CONTRACTS / "chat/v1/schemas/queries.schema.json").read_text(encoding="utf-8"))["$defs"][
            "ReferenceResolveResult"
        ]["properties"]["displayName"]["pattern"]
    )
    wrong = [
        hex(code)
        for code in range(0x110000)
        if (pattern.search(chr(code)) is not None)
        != (unicodedata.category(chr(code)) not in _DROPPED and chr(code) not in "/\\")
    ]
    assert wrong == []


def test_every_sanitised_name_is_one_the_schema_admits() -> None:
    rng = random.Random(151)
    pools = [(0x00, 0x7F), (0x80, 0x9F), (0x200B, 0x206F), (0xD800, 0xDFFF), (0xFE00, 0xFEFF), (0x1F300, 0x1FAFF), (0xE0000, 0xE007F)]
    for _ in range(2000):
        given = "".join(chr(rng.randint(*rng.choice(pools))) for _ in range(rng.choice([1, 5, 50, 121, 300])))
        name = _safe_display_name(given)
        assert name is None or _name_valid(name), ascii(name)


# --- The send and the attachment list hold the same grant the resolve does --------------


def _listed_availability(service: Any) -> dict[str, str]:
    import test_chat_attachment_lifecycle as d7

    return {
        entry["attachmentReference"]["referenceId"]: entry["availability"]
        for entry in d7._listed(service)["attachments"]
    }


def test_a_file_the_grant_no_longer_admits_is_never_sent(svc: Any) -> None:
    revision = _staged(svc, "file-relabelled-send", b"was readable")
    _label(svc, "file-relabelled-send")
    refused = sub._submit(svc, [_ref("file-relabelled-send", revision)])
    _refused(refused, "conflict")
    assert "label grant" in refused.error.message
    assert chat_attachments.read_staged_attachment(
        svc.connection,
        workspace_id=WORKSPACE_ID,
        conversation_id=CONVERSATION_ID,
        actor_id=PRINCIPAL,
        attachment_reference_id="file-relabelled-send",
    ).lifecycle == "active"  # type: ignore[union-attr]
    _refused(sub._enqueue(svc, [_ref("file-relabelled-send", revision)]), "conflict")


def test_the_attachment_list_follows_d13s_split(svc: Any) -> None:
    _staged(svc, "file-list-relabelled", b"relabelled")
    _label(svc, "file-list-relabelled")
    _staged(svc, "file-list-tombstoned", b"tombstoned")
    att._tombstone(svc, "file-list-tombstoned")
    _staged(svc, "file-list-fine", b"fine")
    assert _listed_availability(svc) == {
        "file-list-fine": "available",
        "file-list-relabelled": "revoked",
        "file-list-tombstoned": "not_found",
    }


def test_a_sent_file_the_grant_stops_admitting_is_not_given_to_a_retry(svc: Any) -> None:
    """The executor shares send admission's check, so a Retry fails closed in Core."""
    from omnivia_core_runtime.service.chat_generation_executor import (
        AttachmentUnavailable,
        _attachment_file_part,
    )

    revision = _staged(svc, "file-sent-then-labelled", b"sent while readable")
    assert isinstance(sub._submit(svc, [_ref("file-sent-then-labelled", revision)]), SuccessResponseEnvelope)
    (message_id,) = svc.connection.execute(
        "SELECT message_id FROM omnivia_chat_message_parts WHERE part_type = 'attachment'"
    ).fetchone()
    message = chat.read_message(
        svc.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, message_id=message_id
    )
    assert message is not None
    payload = {"attachmentReference": {"referenceId": "file-sent-then-labelled", "sourceRevision": revision}}

    def part() -> Any:
        return _attachment_file_part(
            svc.connection, message=message, payload=payload, current=True, blobs_root=svc.layout.blobs_path
        )

    assert part()["kind"] == "file"
    _label(svc, "file-sent-then-labelled")
    with pytest.raises(AttachmentUnavailable):
        part()
