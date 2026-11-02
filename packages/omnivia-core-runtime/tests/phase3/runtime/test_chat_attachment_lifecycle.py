"""R151.D7 / R151.C1: Core owns the staging and attachment lifecycle (migration 0082).

Only files not yet bound to a message count toward the 64-file cap; the message's own
commit binds its files, which are then never released or expired; abandoned, unheld
stages expire under one declared backstop; and an existing workspace upgrades with its
sent files bound and everything else as it was.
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
from omnivia_core_runtime.ownership.fencing import fenced_transaction
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service.runner import ServiceRunner, ServiceSettings
from omnivia_core_runtime.service.versions import SERVER_VERSION
from omnivia_core_runtime.service.workspace_init import initialise_workspace
from omnivia_core_runtime.storage import chat, chat_attachments
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from test_chat_attachments import _ref, _refused, _seed_file
from test_chat_offline_queue import owned, seeded
from test_chat_submit_message_resolver import (
    BASE_US,
    CONVERSATION_ID,
    PRINCIPAL,
    ROOT_MESSAGE_ID,
    WORKSPACE_ID,
)

from omnivia_core.contracts.v1 import SuccessResponseEnvelope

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
        assert all(row.expired_at_us is None for row in rows.values())
        assert (
            chat_attachments.count_active_staged_attachments(
                upgraded.connection, workspace_id=WORKSPACE_ID, conversation_id=CONVERSATION_ID, actor_id=PRINCIPAL
            )
            == 2
        )
        _refused(att._remove(service, "file-sent", command_id="cmd-remove-sent"), "conflict")
    finally:
        upgraded.connection.close()
