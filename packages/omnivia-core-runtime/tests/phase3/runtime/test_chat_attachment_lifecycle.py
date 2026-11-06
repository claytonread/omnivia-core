"""R151.D7 / R151.C1: Core owns the staging and attachment lifecycle (migration 0082).

Only files not yet bound to a message count toward the 64-file cap; the message's own
commit binds its files, which are then never released or expired; abandoned, unheld
stages expire under one declared backstop; an existing workspace upgrades with its
sent files bound and everything else as it was; and `AttachmentListQuery` states each of
the caller's files with its lifecycle, holders and a current availability check.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_attachment_submission as sub
import test_chat_attachments as att
import test_chat_offline_queue as gb05
import test_chat_text_transport_migration as t34
import test_v06_5_s0_mutation_foundation as s0
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service.application import CHAT_FAMILY_PURPOSES
from omnivia_core_runtime.service.chat_generation_executor import _attachment_file_part
from omnivia_core_runtime.service.chat_query import resolve_chat_query
from omnivia_core_runtime.service.operations import OperationContext, OperationError
from omnivia_core_runtime.service.runner import ServiceRunner, ServiceSettings
from omnivia_core_runtime.service.versions import SERVER_VERSION
from omnivia_core_runtime.service.workspace_init import initialise_workspace
from omnivia_core_runtime.storage import chat, chat_attachments
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.workspace.blob_publication import blob_path
from test_chat_attachments import _ref, _refused, _seed_file
from test_chat_offline_queue import owned, seeded
from test_chat_submit_message_resolver import (
    BASE_US,
    CONVERSATION_ID,
    PRINCIPAL,
    ROOT_MESSAGE_ID,
    WORKSPACE_ID,
)

from omnivia_core.chat_contract.v1.codec import validate_chat_query_result
from omnivia_core.contracts.v1 import SuccessResponseEnvelope, get_operation_metadata
from omnivia_core.contracts.v1.generated import ChatQueryInput

__all__ = ["owned", "seeded"]  # re-exported fixtures

_SCHEMAS = Path(__file__).resolve().parents[5] / "contracts" / "chat" / "v1" / "schemas"


@pytest.fixture
def svc(seeded: m1.Owned) -> Any:
    return att._service(seeded)


def _row(service: Any, name: str) -> chat_attachments.StagedAttachment:
    row = att._row(service, name)
    assert row is not None
    return row


def test_the_expiry_backstop_is_the_contracts_own_number() -> None:
    common = json.loads((_SCHEMAS / "common.schema.json").read_text(encoding="utf-8"))
    assert common["$defs"]["StagingExpirySeconds"]["const"] == chat_attachments.STAGING_EXPIRY_SECONDS
    assert chat_attachments.STAGING_EXPIRY_SECONDS == 7 * 24 * 60 * 60


def test_only_unbound_files_count_toward_the_cap_and_a_send_binds_its_own(svc: Any) -> None:
    revisions = {}
    for index in range(64):
        name = f"file-cap-{index}"
        revisions[name] = _seed_file(svc, name, f"content {index}".encode())
        assert isinstance(sub._stage(svc, name, command_id=f"cmd-stage-{index}"), SuccessResponseEnvelope)
    _seed_file(svc, "file-cap-extra", b"one more")
    _refused(sub._stage(svc, "file-cap-extra", command_id="cmd-stage-extra"), "conflict")

    # A send pins two of them: its commit binds both, and they stop counting.
    sent = sub._submit(svc, [_ref("file-cap-0", revisions["file-cap-0"]), _ref("file-cap-1")])
    assert isinstance(sent, SuccessResponseEnvelope), sent
    assert {_row(svc, "file-cap-0").lifecycle, _row(svc, "file-cap-1").lifecycle} == {"bound"}
    assert _row(svc, "file-cap-2").lifecycle == "active"
    assert (
        chat_attachments.count_active_staged_attachments(
            svc.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=PRINCIPAL
        )
        == 62
    )
    assert isinstance(sub._stage(svc, "file-cap-extra", command_id="cmd-stage-extra-2"), SuccessResponseEnvelope)

    # Restaging a removed file follows the same rule: 62 unbound plus 2 bound is under the cap.
    assert isinstance(sub._remove(svc, "file-cap-2", command_id="cmd-remove-cap-2"), SuccessResponseEnvelope)
    assert isinstance(sub._stage(svc, "file-cap-2", command_id="cmd-restage-cap-2"), SuccessResponseEnvelope)
    assert _row(svc, "file-cap-2").lifecycle == "active"


def _expire(service: Any, now_us: int, **scope: str) -> int:
    with fenced_transaction(
        service.connection, service.identity, workspace_id=WORKSPACE_ID, fencing_generation=service.generation
    ):
        return chat_attachments.expire_abandoned_stages(
            service.connection, workspace_id=WORKSPACE_ID, now_us=now_us, **scope
        )


def test_only_an_unbound_unheld_stage_expires_and_only_past_the_backstop(svc: Any) -> None:
    revision = {name: _seed_file(svc, f"file-{name}", name.encode()) for name in ("loose", "drafted", "queued", "sent")}
    for name in revision:
        assert isinstance(sub._stage(svc, f"file-{name}", command_id=f"cmd-stage-{name}"), SuccessResponseEnvelope)
    assert isinstance(att._save_with(svc, [_ref("file-drafted", revision["drafted"])]), SuccessResponseEnvelope)
    assert isinstance(sub._enqueue(svc, [_ref("file-queued", revision["queued"])]), SuccessResponseEnvelope)
    assert isinstance(sub._submit(svc, [_ref("file-sent", revision["sent"])]), SuccessResponseEnvelope)
    newest = max(_row(svc, f"file-{name}").updated_at_us for name in revision)

    assert _expire(svc, newest + chat_attachments.STAGING_EXPIRY_US - 1) == 0
    assert _expire(svc, newest + chat_attachments.STAGING_EXPIRY_US) == 1
    lifecycles = {name: _row(svc, f"file-{name}").lifecycle for name in revision}
    assert lifecycles == {"loose": "expired", "drafted": "active", "queued": "active", "sent": "bound"}
    expired = _row(svc, "file-loose")
    assert expired.expired_at_us == expired.removed_at_us == expired.updated_at_us


def test_staging_sweeps_the_actors_abandoned_stages_before_the_cap(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_file(svc, "file-abandoned", b"abandoned")
    _seed_file(svc, "file-new", b"new")
    assert isinstance(sub._stage(svc, "file-abandoned", command_id="cmd-stage-abandoned"), SuccessResponseEnvelope)
    monkeypatch.setattr(chat_attachments, "STAGING_EXPIRY_US", 0)
    assert isinstance(sub._stage(svc, "file-new", command_id="cmd-stage-new"), SuccessResponseEnvelope)
    assert _row(svc, "file-abandoned").lifecycle == "expired"
    assert _row(svc, "file-new").lifecycle == "active"
    # Expiry is accounting: the same file stages again as the same row.
    monkeypatch.setattr(chat_attachments, "STAGING_EXPIRY_US", chat_attachments.STAGING_EXPIRY_SECONDS * 1_000_000)
    assert isinstance(sub._stage(svc, "file-abandoned", command_id="cmd-stage-again"), SuccessResponseEnvelope)
    again = _row(svc, "file-abandoned")
    assert (again.lifecycle, again.expired_at_us, again.removed_at_us) == ("active", None, None)


def test_removing_a_never_staged_reference_is_not_found_and_a_released_one_is_a_conflict(svc: Any) -> None:
    _seed_file(svc, "file-a")
    _refused(att._remove(svc, "file-a"), "not_found")
    sub._stage(svc, "file-a", command_id="cmd-stage-a")
    assert isinstance(att._remove(svc, "file-a", command_id="cmd-remove-2"), SuccessResponseEnvelope)
    _refused(att._remove(svc, "file-a", command_id="cmd-remove-3"), "conflict")


def test_the_service_runs_the_expiry_backstop_when_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, installation = tmp_path / "workspace", tmp_path / "installation-state"
    initialise_workspace(workspace_root=workspace, installation_root=installation, core_version=SERVER_VERSION)
    wall = datetime(2026, 11, 2, 9, 30, tzinfo=UTC)
    seen: list[tuple[str, int]] = []

    def expired(connection: Any, *, workspace_id: str, now_us: int) -> int:
        assert connection.in_transaction
        seen.append((workspace_id, now_us))
        return 0

    import omnivia_core_runtime.service.runner as runner_module

    monkeypatch.setattr(runner_module, "expire_abandoned_stages", expired)
    runner = ServiceRunner(
        ServiceSettings(workspace_root=workspace, installation_root=installation, core_version=SERVER_VERSION, endpoint=None),
        clock=FakeClock(wall=wall),
    )
    try:
        assert runner.start().ready
        assert seen == [(runner.workspace_id, int(wall.timestamp() * 1_000_000))]
    finally:
        runner.stop()


# --- upgrade: an existing 0081 workspace ------------------------------------------------


def test_0082_binds_an_existing_workspaces_sent_files_and_leaves_the_rest_as_they_were(tmp_path: Path) -> None:
    """The upgrade evidence D7 asks for at the migration: active stages, a sent file, a
    file a draft holds, and a file released earlier, written at 0081 and upgraded."""
    path = tmp_path / "workspace-through-0081.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(81):
        m1.bootstrap_and_migrate(path, workspace_id=m1.WORKSPACE_ID)
        holder = m1.take_ownership(path)
        try:
            service = att._service(holder)
            gb05._seed_restart_workspace(holder)
            files = {name: _seed_file(service, f"file-{name}", name.encode()) for name in ("sent", "drafted", "loose", "released")}
            digests = {name: att._digest(name.encode()) for name in files}
            committed = holder.connection.execute(
                "SELECT committed_at_us FROM omnivia_chat_messages WHERE message_id = ?", (ROOT_MESSAGE_ID,)
            ).fetchone()[0]
            with fenced_transaction(
                holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
            ):
                for name in ("sent", "drafted", "loose"):
                    att._raw_stage(service, f"file-{name}", revision=files[name], digest=digests[name])
                att._raw_stage(service, "file-released", revision=files["released"], digest=digests["released"])
                # Another actor's stage of the file the principal sent: their message, not this one.
                att._raw_stage(
                    service, "file-sent", revision=files["sent"], digest=digests["sent"], actor_id="actor-other"
                )
                holder.connection.execute(
                    "UPDATE omnivia_chat_staged_attachments SET state = 'removed', version = 2, "
                    "updated_at_us = ?, removed_at_us = ? WHERE attachment_reference_id = 'file-released'",
                    (BASE_US + 60, BASE_US + 60),
                )
            with chat.chat_writer(
                holder.connection, holder.identity, workspace_id=WORKSPACE_ID, fencing_generation=holder.generation
            ) as writer:
                first = holder.connection.execute(
                    "SELECT COUNT(*) FROM omnivia_chat_message_parts WHERE message_id = ?", (ROOT_MESSAGE_ID,)
                ).fetchone()[0]
                for index, name in enumerate(("sent", "released"), start=first):
                    payload = {
                        "attachmentReference": {"referenceId": f"file-{name}", "sourceRevision": files[name]},
                        "mediaType": "text/plain",
                        "sizeBytes": len(name),
                    }
                    writer.append_message_part(
                        part_id=f"part-d7-{name}",
                        message_id=ROOT_MESSAGE_ID,
                        conversation_id=CONVERSATION_ID,
                        part_index=index,
                        part_type="attachment",
                        schema_version=1,
                        visibility="standard",
                        payload=payload,
                        content_hash=att._digest(json.dumps(payload, sort_keys=True).encode()),
                        created_at_us=BASE_US + 3,
                        provenance="human",
                    )
                writer.insert_draft(
                    draft_id="draft-d7-holder",
                    conversation_id=CONVERSATION_ID,
                    actor_id=PRINCIPAL,
                    mode="normal",
                    text_content="with a file",
                    references=({"kind": "attachment", "referenceId": "file-drafted", "sourceRevision": files["drafted"]},),
                    schema_version=1,
                    updated_at_us=BASE_US + 70,
                )
        finally:
            holder.connection.close()

    assert [migration.version for migration in t34.apply_remaining_migrations(path)][:1] == [82]
    upgraded = m1.take_ownership(path)
    try:
        service = att._service(upgraded)
        rows = {name: _row(service, f"file-{name}") for name in ("sent", "drafted", "loose", "released")}
        assert {name: row.lifecycle for name, row in rows.items()} == {
            "sent": "bound",
            "drafted": "active",
            "loose": "active",
            "released": "removed",
        }
        assert rows["sent"].bound_at_us == committed
        others = upgraded.connection.execute(
            "SELECT state, bound_at_us FROM omnivia_chat_staged_attachments WHERE actor_id = 'actor-other'"
        ).fetchall()
        assert others == [("active", None)]
        assert all(row.expired_at_us is None for row in rows.values())
        assert (
            chat_attachments.count_active_staged_attachments(
                upgraded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=PRINCIPAL
            )
            == 2
        )
        _refused(att._remove(service, "file-sent", command_id="cmd-remove-sent"), "conflict")

        # L1 on upgraded data: the message still resolves a file an older client released.
        root = chat.read_message(
            upgraded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, message_id=ROOT_MESSAGE_ID
        )
        assert root is not None
        released = {"attachmentReference": {"referenceId": "file-released", "sourceRevision": files["released"]}}
        assert _attachment_file_part(
            upgraded.connection, message=root, payload=released, current=True, blobs_root=service.layout.blobs_path
        ) == {"kind": "file", "attachmentReference": released["attachmentReference"]}

        # Where Platform reads the classification after the upgrade.
        assert {
            entry["attachmentReference"]["referenceId"]: (entry["lifecycle"], entry["availability"], entry["draftIds"])
            for entry in _listed(service)["attachments"]
        } == {
            "file-drafted": ("active", "available", ["draft-d7-holder"]),
            "file-loose": ("active", "available", []),
            "file-released": ("removed", "removed", []),
            "file-sent": ("bound", "available", []),
        }
    finally:
        upgraded.connection.close()


# --- AttachmentListQuery: the scoped read Platform reconciles against ------------------

_LIST = "AttachmentListQuery"


def _list(service: Any, request_id: str = "req-attachment-list", **fields: Any) -> Any:
    query = {
        "requestId": request_id,
        "workspaceId": WORKSPACE_ID,
        "actorId": PRINCIPAL,
        "conversationId": CONVERSATION_ID,
        "pageSize": 200,
        **fields,
    }
    return att._dispatcher(service).dispatch(
        s0.envelope_for(
            get_operation_metadata("chat.query"),
            operation_input={"query_name": _LIST, "query": query},
            request_id=request_id,
            workspace_id=WORKSPACE_ID,
            purpose=CHAT_FAMILY_PURPOSES["chat.query"],
        )
    )


def _listed(service: Any, **fields: Any) -> dict[str, Any]:
    response = _list(service, **fields)
    assert isinstance(response, SuccessResponseEnvelope), response
    assert response.result["query_name"] == _LIST
    result = json.loads(json.dumps(response.result["query_result"]))
    validate_chat_query_result(_LIST, result)
    return result


def _summary(name: str, revision: str, lifecycle: str, availability: str, **extra: Any) -> dict[str, Any]:
    return {
        "attachmentReference": {"referenceId": name, "sourceRevision": revision},
        "lifecycle": lifecycle,
        "availability": availability,
        "draftIds": [],
        "queuedSubmissionIds": [],
        **extra,
    }


def test_the_attachment_list_states_each_files_lifecycle_holders_and_availability(svc: Any) -> None:
    names = ("expired", "drafted", "loose", "missing", "queued", "removed", "revoked", "sent")
    revision = {name: _seed_file(svc, f"file-{name}", name.encode()) for name in names}
    assert isinstance(sub._stage(svc, "file-expired", command_id="cmd-stage-expired"), SuccessResponseEnvelope)
    assert _expire(svc, _row(svc, "file-expired").updated_at_us + chat_attachments.STAGING_EXPIRY_US) == 1
    for name in names[1:]:
        assert isinstance(sub._stage(svc, f"file-{name}", command_id=f"cmd-stage-{name}"), SuccessResponseEnvelope)
    assert isinstance(att._save_with(svc, [_ref("file-drafted", revision["drafted"])]), SuccessResponseEnvelope)
    assert isinstance(sub._enqueue(svc, [_ref("file-queued", revision["queued"])]), SuccessResponseEnvelope)
    assert isinstance(sub._submit(svc, [_ref("file-sent", revision["sent"])]), SuccessResponseEnvelope)
    assert isinstance(sub._remove(svc, "file-removed", command_id="cmd-remove-removed"), SuccessResponseEnvelope)
    att._tombstone(svc, "file-revoked")
    blob_path(svc.layout.blobs_path, att._digest(b"missing")).unlink()
    (queued_id,) = svc.connection.execute(
        "SELECT queued_submission_id FROM omnivia_chat_queued_submissions"
    ).fetchone()

    def available(name: str, lifecycle: str = "active", **extra: Any) -> dict[str, Any]:
        return _summary(
            f"file-{name}", revision[name], lifecycle, "available",
            mediaType="text/plain", sizeBytes=len(name.encode()), **extra,
        )

    assert _listed(svc) == {
        "attachments": [
            available("drafted", draftIds=[att.DRAFT_ID]),
            _summary("file-expired", revision["expired"], "expired", "expired"),
            available("loose"),
            _summary("file-missing", revision["missing"], "active", "not_found"),
            available("queued", queuedSubmissionIds=[queued_id]),
            _summary("file-removed", revision["removed"], "removed", "removed"),
            # R151.D13: a tombstoned source is deleted (`not_found`); `revoked` is the
            # label grant's (test_chat_document_reference).
            _summary("file-revoked", revision["revoked"], "active", "not_found"),
            available("sent", "bound"),
        ],
        "hasMore": False,
    }
    by_lifecycle = {
        lifecycle: [entry["attachmentReference"]["referenceId"] for entry in _listed(svc, lifecycle=lifecycle)["attachments"]]
        for lifecycle in ("active", "bound", "removed", "expired")
    }
    assert by_lifecycle == {
        "active": ["file-drafted", "file-loose", "file-missing", "file-queued", "file-revoked"],
        "bound": ["file-sent"],
        "removed": ["file-removed"],
        "expired": ["file-expired"],
    }


def test_attachment_pages_cover_every_file_once_and_the_cursor_is_bound_to_its_filter(svc: Any) -> None:
    for index in range(5):
        _seed_file(svc, f"file-page-{index}", f"page {index}".encode())
        assert isinstance(sub._stage(svc, f"file-page-{index}", command_id=f"cmd-stage-page-{index}"), SuccessResponseEnvelope)
    pages, cursor = [], None
    while True:
        result = _listed(svc, pageSize=2, **({} if cursor is None else {"cursor": cursor}))
        pages.append([entry["attachmentReference"]["referenceId"] for entry in result["attachments"]])
        cursor = result.get("nextCursor")
        assert (cursor is not None) == result["hasMore"]
        if cursor is None:
            break
    assert pages == [["file-page-0", "file-page-1"], ["file-page-2", "file-page-3"], ["file-page-4"]]

    first = _listed(svc, pageSize=2, lifecycle="active")["nextCursor"]
    _refused(_list(svc, pageSize=2, cursor=first), "invalid_request")
    assert _listed(svc, pageSize=2, lifecycle="active", cursor=first)["attachments"][0][
        "attachmentReference"
    ]["referenceId"] == "file-page-2"


def test_the_attachment_list_is_the_callers_own_stages_in_an_accessible_conversation(svc: Any) -> None:
    revision = _seed_file(svc, "file-shared", b"shared")
    assert isinstance(sub._stage(svc, "file-shared", command_id="cmd-stage-shared"), SuccessResponseEnvelope)
    with fenced_transaction(svc.connection, svc.identity, workspace_id=WORKSPACE_ID, fencing_generation=svc.generation):
        chat_attachments.insert_staged_attachment(
            svc.connection,
            workspace_id=WORKSPACE_ID,
            conversation_id=CONVERSATION_ID,
            actor_id="actor-someone-else",
            attachment_reference_id="file-shared",
            draft_id=None,
            source_revision=revision,
            blob_content_digest=att._digest(b"shared"),
            staged_at_us=BASE_US + 50,
        )
    assert [entry["attachmentReference"]["referenceId"] for entry in _listed(svc)["attachments"]] == ["file-shared"]
    _refused(_list(svc, actorId="actor-someone-else"), "invalid_request")
    _refused(_list(svc, conversationId="conv-unknown"), "not_found")


def test_without_the_blob_store_the_attachment_list_refuses_rather_than_guess(svc: Any) -> None:
    _seed_file(svc, "file-a", b"a")
    assert isinstance(sub._stage(svc, "file-a", command_id="cmd-stage-a"), SuccessResponseEnvelope)
    query = {
        "requestId": "req-attachment-list",
        "workspaceId": WORKSPACE_ID,
        "actorId": PRINCIPAL,
        "conversationId": CONVERSATION_ID,
        "pageSize": 10,
    }
    context = OperationContext(
        request=s0.envelope_for(
            get_operation_metadata("chat.query"),
            operation_input={"query_name": _LIST, "query": query},
            request_id="req-attachment-list",
            workspace_id=WORKSPACE_ID,
        ),
        principal=PRINCIPAL,
        workspace_id=WORKSPACE_ID,
        granted_operations=frozenset({"chat.query"}),
    )
    with pytest.raises(OperationError) as refused:
        resolve_chat_query(svc.connection, ChatQueryInput(query_name=_LIST, query=query), context)
    assert refused.value.code == "dependency_unavailable"


# --- D7 refute repairs and gaps -------------------------------------------------------


def test_a_drain_binds_the_files_its_message_pins(svc: Any) -> None:
    revision = sub._staged(svc, "file-drained", b"drained")
    assert isinstance(sub._enqueue(svc, [_ref("file-drained", revision)]), SuccessResponseEnvelope)
    assert _row(svc, "file-drained").lifecycle == "active"
    drained = sub._drain(svc, [_ref("file-drained", revision)])
    assert isinstance(drained, SuccessResponseEnvelope), drained
    assert _row(svc, "file-drained").lifecycle == "bound"


def test_expiry_counts_from_when_a_queue_hold_ended_not_from_the_stage(svc: Any) -> None:
    """A cancelled row's files go back to the caller's tray: the window starts there."""
    revision = _seed_file(svc, "file-requeued", b"requeued")
    with fenced_transaction(svc.connection, svc.identity, workspace_id=WORKSPACE_ID, fencing_generation=svc.generation):
        att._raw_stage(svc, "file-requeued", revision=revision, digest=att._digest(b"requeued"))
    staged = _row(svc, "file-requeued").updated_at_us
    assert isinstance(sub._enqueue(svc, [_ref("file-requeued", revision)]), SuccessResponseEnvelope)
    cancelled = gb05._cancel(svc, "cmd-c7a-enqueue.sub", "cmd-cancel-requeued", sequence=sub._head(svc)[2])
    assert isinstance(cancelled, SuccessResponseEnvelope), cancelled
    (ended,) = svc.connection.execute(
        "SELECT updated_at_us FROM omnivia_chat_queued_submissions WHERE queued_submission_id = 'cmd-c7a-enqueue.sub'"
    ).fetchone()
    assert ended > staged

    assert _expire(svc, staged + chat_attachments.STAGING_EXPIRY_US) == 0
    assert _expire(svc, ended + chat_attachments.STAGING_EXPIRY_US - 1) == 0
    assert _expire(svc, ended + chat_attachments.STAGING_EXPIRY_US) == 1
    assert _row(svc, "file-requeued").lifecycle == "expired"


def test_the_lazy_sweep_touches_only_the_staging_actors_stages(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    revision = _seed_file(svc, "file-theirs", b"theirs")
    _seed_file(svc, "file-mine", b"mine")
    with fenced_transaction(svc.connection, svc.identity, workspace_id=WORKSPACE_ID, fencing_generation=svc.generation):
        att._raw_stage(
            svc, "file-theirs", revision=revision, digest=att._digest(b"theirs"), actor_id="actor-other"
        )
    monkeypatch.setattr(chat_attachments, "STAGING_EXPIRY_US", 0)
    assert isinstance(sub._stage(svc, "file-mine", command_id="cmd-stage-mine"), SuccessResponseEnvelope)
    (state,) = svc.connection.execute(
        "SELECT state FROM omnivia_chat_staged_attachments WHERE actor_id = 'actor-other'"
    ).fetchone()
    assert state == "active"


def test_a_reference_entry_that_is_not_an_object_never_breaks_a_sweep_list_or_remove(svc: Any) -> None:
    """0029 holds a references array to canonical JSON only; older or foreign data may
    hold a scalar entry, which must be skipped, never raised on."""
    revision = _seed_file(svc, "file-loose", b"loose")
    _seed_file(svc, "file-next", b"next")
    assert isinstance(sub._stage(svc, "file-loose", command_id="cmd-stage-loose"), SuccessResponseEnvelope)
    with chat.chat_writer(
        svc.connection, svc.identity, workspace_id=WORKSPACE_ID, fencing_generation=svc.generation
    ) as writer:
        writer.insert_draft(
            draft_id="draft-scalar-entries",
            conversation_id=CONVERSATION_ID,
            actor_id=PRINCIPAL,
            mode="normal",
            text_content="odd",
            references=("fs", 5, ["x"]),
            schema_version=1,
            updated_at_us=BASE_US + 70,
        )
    (listed,) = _listed(svc)["attachments"]
    assert (listed["attachmentReference"], listed["draftIds"]) == ({"referenceId": "file-loose", "sourceRevision": revision}, [])
    assert isinstance(sub._remove(svc, "file-loose", command_id="cmd-remove-loose"), SuccessResponseEnvelope)
    assert isinstance(sub._stage(svc, "file-next", command_id="cmd-stage-next"), SuccessResponseEnvelope)
    # The sweep reads the draft's entries for a stage old enough to expire.
    assert _expire(svc, _row(svc, "file-next").updated_at_us + chat_attachments.STAGING_EXPIRY_US) == 1
