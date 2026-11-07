"""Migration 0079: the chat context lineage's INSERT is fenced like every other chat ledger.

0078 refused UPDATE and DELETE on `omnivia_chat_context_lineage` but left INSERT open
to a writer without the workspace's write authority. 0079 adds the fenced guard, in a
migration of its own because a workspace that ran 0078 records that file's checksum.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_text_transport_migration as t34
from omnivia_core_runtime.ownership.fencing import (
    assert_guards_intact,
    close_guard,
    fenced_transaction,
)
from omnivia_core_runtime.storage.connection import OpenMode, open_database
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    load_migrations,
    materialise_phase0_baseline,
)

LINEAGE = "omnivia_chat_context_lineage"
INSERT = (
    f"INSERT INTO {LINEAGE} (workspace_id, conversation_id, generation_job_id, "
    "trigger_message_id, resolution_instant_us, query_terms_json, selected_json, "
    "lineage_digest, created_at_us) VALUES (?, 'conversation-1', ?, 'message-1', 1, "
    "'[]', '[]', 'sha256:' || printf('%064d', 0), 1)"
)


def _fenced_insert(holder: m1.Owned, job: str) -> None:
    with fenced_transaction(
        holder.connection,
        holder.identity,
        workspace_id=m1.WORKSPACE_ID,
        fencing_generation=holder.generation,
    ):
        holder.connection.execute(INSERT, (m1.WORKSPACE_ID, job))


def _external_insert(path: Path, job: str) -> None:
    """A write from outside the runtime: no service-writer function, no lease."""
    external = sqlite3.connect(path)
    try:
        with external:
            external.execute(INSERT, (m1.WORKSPACE_ID, job))
    finally:
        external.close()


def test_a_0078_workspace_with_lineage_reaches_0079_and_then_refuses_an_unfenced_insert(
    tmp_path: Path,
) -> None:
    path = tmp_path / "workspace-through-0078.sqlite"
    materialise_phase0_baseline(path)
    with m1.migration_catalogue_through(78):
        m1.bootstrap_and_migrate(path, workspace_id=m1.WORKSPACE_ID)
        holder = m1.take_ownership(path)
        try:
            _fenced_insert(holder, "job-fenced")
        finally:
            holder.connection.close()
    _external_insert(path, "job-external")  # the gap 0079 closes

    # Every migration after the capped 0078, in order: a list that stops at the version
    # that was head when this was written silently stops proving the upgrade path, so it is
    # advanced with each new migration (0084 continued settlement, 0085 provider usage,
    # 0086 the attempt/turn Run link, 0087 review provenance and revocation, 0088 the
    # staged attachment's display name, 0089 the voice session, 0090 the effect
    # guards and Attempt latch, 0091 trigger schedules, 0092 action approvals).
    assert [
        migration.version for migration in t34.apply_remaining_migrations(path)
    ] == [79, 80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92]
    # Before ownership is taken: an owned connection holds the file's lock.
    with pytest.raises(sqlite3.Error, match="no such function|unguarded INSERT"):
        _external_insert(path, "job-after-external")
    # A runtime connection with no authorizer, with the mutation guard closed, reaches
    # the guard's own condition rather than a missing function.
    maintenance = open_database(path, OpenMode.EXCLUSIVE_MAINTENANCE)
    try:
        close_guard(maintenance)
        with pytest.raises(sqlite3.Error, match="unguarded INSERT"):
            maintenance.execute(INSERT, (m1.WORKSPACE_ID, "job-after-unguarded"))
    finally:
        maintenance.close()

    holder = m1.take_ownership(path)
    try:
        connection = holder.connection
        assert applied_migrations(connection)[79] == next(
            migration.checksum for migration in load_migrations() if migration.version == 79
        )
        assert connection.execute(
            f"SELECT generation_job_id FROM {LINEAGE} ORDER BY generation_job_id"
        ).fetchall() == [("job-external",), ("job-fenced",)]
        assert_guards_intact(connection)
        _fenced_insert(holder, "job-after-fenced")  # the runtime's own write still lands
        assert connection.execute(f"SELECT COUNT(*) FROM {LINEAGE}").fetchone() == (3,)
    finally:
        holder.connection.close()
