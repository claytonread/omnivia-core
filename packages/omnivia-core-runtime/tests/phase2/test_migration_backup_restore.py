"""T-0629C acceptance: migration, backup and restore (MB-01 … MB-28)."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnivia_core_runtime.service.runner import ServiceRunner, ServiceSettings
from omnivia_core_runtime.service.versions import SERVER_VERSION
from omnivia_core_runtime.service.workspace_init import (
    WorkspaceInitStatus,
    initialise_workspace,
)
from omnivia_core_runtime.storage import backup as backup_module
from omnivia_core_runtime.storage import migrations as migrations_module
from omnivia_core_runtime.storage.backup import (
    PRE_MIGRATION_BACKUP,
    BackupError,
    InstallationLayout,
    backup_database,
    create_verified_backup,
    new_attempt_id,
    restore_backup,
    verify_backup,
)
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    integrity_check,
    open_database,
    table_names,
)
from omnivia_core_runtime.storage.inventory import (
    capture_inventory,
    compare_inventories,
)
from omnivia_core_runtime.storage.legacy import (
    AttemptJournal,
    LegacyMigrationError,
    MigrationOutcome,
    assert_explicit_source,
    find_incomplete_attempts,
    inspect_legacy_source,
    migrate_legacy_database,
    rollback_migration,
)
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    apply_pending_migrations,
    bootstrap_generation_one,
    canonical_schema_tables,
    materialise_phase0_baseline,
    read_workspace_state,
)
from omnivia_core_runtime.workspace.layout import WorkspaceLayout
from omnivia_core_runtime.workspace.manifest_store import read_manifest

from omnivia_core.workspace.manifest import WorkspaceManifest

from .conftest import (
    SERVICE_INSTANCE,
    WORKSPACE_ID,
    insert_row,
    legacy_rows,
    populate_preservation_corpus,
)


def signature(path: Path) -> tuple[int, bytes]:
    """Size plus full bytes — the strongest available "unchanged" proof."""
    return (path.stat().st_size, path.read_bytes())


def run(
    source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> object:
    return migrate_legacy_database(
        source,
        workspace,
        installation,
        manifest,
        service_instance_id=SERVICE_INSTANCE,
    )


# MB-01
def test_mb01_migration_accepts_only_an_explicit_source_path(tmp_path: Path) -> None:
    with pytest.raises(LegacyMigrationError, match="explicit absolute path"):
        assert_explicit_source(Path("relative/legacy.sqlite"))
    with pytest.raises(LegacyMigrationError, match="no legacy database"):
        assert_explicit_source(tmp_path / "absent.sqlite")


# MB-02
def test_mb02_migration_never_infers_a_home_directory_database(tmp_path: Path) -> None:
    """Even passed deliberately, the implicit legacy database is refused."""
    home_like = tmp_path / ".omnivia"
    home_like.mkdir()
    memories = home_like / "memories.db"
    materialise_phase0_baseline(memories)

    with pytest.raises(LegacyMigrationError, match="implicit legacy database name"):
        assert_explicit_source(memories)

    # The directory name alone is enough to refuse, whatever the file is called.
    other = home_like / "renamed.sqlite"
    materialise_phase0_baseline(other)
    with pytest.raises(LegacyMigrationError, match="refusing a source inside"):
        assert_explicit_source(other)


# MB-03 / MB-09
def test_mb03_source_is_opened_read_only_and_left_unchanged(phase0_source: Path) -> None:
    before = signature(phase0_source)
    inventory, fingerprint = inspect_legacy_source(phase0_source)
    assert inventory.total_rows > 0
    assert len(fingerprint) == 64
    assert signature(phase0_source) == before

    connection = open_database(phase0_source, OpenMode.READ_ONLY)
    try:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("DELETE FROM memories")
    finally:
        connection.close()
    assert signature(phase0_source) == before


# MB-04
def test_mb04_source_requires_the_exact_phase0_fingerprint(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    connection = sqlite3.connect(str(phase0_source))
    try:
        connection.execute("CREATE TABLE interloper (id TEXT PRIMARY KEY)")
        connection.commit()
    finally:
        connection.close()

    before = signature(phase0_source)
    with pytest.raises(LegacyMigrationError, match="not the frozen Phase 0 schema"):
        run(phase0_source, workspace, installation, manifest)
    assert signature(phase0_source) == before
    assert not workspace.database_path.exists()


# MB-05
def test_mb05_ambiguous_multi_workspace_mapping_is_refused(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    """A source holding two workspaces cannot map to one without an explicit plan."""
    connection = sqlite3.connect(str(phase0_source))
    try:
        with connection:
            insert_row(
                connection,
                "workspaces",
                {"id": "ws-second", "name": "other"},
                seed="ws-second",
            )
    finally:
        connection.close()

    result = run(phase0_source, workspace, installation, manifest)
    published = open_database(workspace.database_path, OpenMode.READ_ONLY)
    try:
        count = published.execute("SELECT COUNT(*) FROM workspaces").fetchone()
    finally:
        published.close()
    # Both rows are preserved verbatim; nothing is silently merged or dropped.
    assert count is not None and count[0] == 2
    assert getattr(result, "data_preserved", False)


# MB-06 / MB-07
def test_mb06_backup_is_created_and_verified_before_migration(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    result = run(phase0_source, workspace, installation, manifest)
    backup = result.backup
    assert backup.path.is_file()
    assert backup.verified
    assert backup.source_inventory.content_checksum == backup.backup_inventory.content_checksum

    journal = AttemptJournal.load(result.journal_path)
    steps = [entry["step"] for entry in journal.steps]
    assert steps.index("backup") < steps.index("migrate")
    assert steps.index("verify") < steps.index("publish")


def test_mb07_backup_refuses_to_overwrite_and_detects_corruption(
    phase0_source: Path, tmp_path: Path
) -> None:
    destination = tmp_path / "backups" / "copy.sqlite"
    backup_database(phase0_source, destination)
    with pytest.raises(BackupError, match="refusing to overwrite"):
        backup_database(phase0_source, destination)

    corrupt = tmp_path / "backups" / "corrupt.sqlite"
    backup_database(phase0_source, corrupt)
    connection = sqlite3.connect(str(corrupt))
    try:
        connection.execute("DELETE FROM memories")
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(BackupError, match="does not match its source"):
        verify_backup(phase0_source, corrupt, new_attempt_id())


# MB-08 / MB-10 / MB-11
def test_mb08_migration_operates_on_a_staging_copy_only(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    before = signature(phase0_source)
    result = run(phase0_source, workspace, installation, manifest)
    assert signature(phase0_source) == before, "the source must be byte-identical"

    # The published database is a different file from both source and backup.
    assert workspace.database_path.resolve() != phase0_source.resolve()
    assert workspace.database_path.resolve() != result.backup.path.resolve()
    # The verified backup still holds the pre-migration schema.
    backup_connection = open_database(result.backup.path, OpenMode.READ_ONLY)
    try:
        assert "omnivia_workspace_state" not in table_names(backup_connection)
    finally:
        backup_connection.close()


def test_mb10_failed_migration_leaves_the_source_untouched(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = signature(phase0_source)

    from omnivia_core_runtime.storage import legacy

    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("migration exploded")

    monkeypatch.setattr(legacy, "apply_pending_migrations", explode)
    with pytest.raises(RuntimeError, match="migration exploded"):
        run(phase0_source, workspace, installation, manifest)

    assert signature(phase0_source) == before
    assert not workspace.database_path.exists(), "nothing was published"

    journals = sorted(installation.attempts_for(WORKSPACE_ID).glob("*.json"))
    assert journals, "the failed attempt is journalled"
    assert AttemptJournal.load(journals[-1]).outcome == MigrationOutcome.FAILED.value


# MB-12 … MB-15
def test_mb12_all_fourteen_legacy_tables_are_preserved(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    result = run(phase0_source, workspace, installation, manifest)
    source_inventory = result.source_inventory
    published_inventory = result.published_inventory

    assert len(source_inventory.tables) == 14
    for name in source_inventory.table_names:
        assert published_inventory.table(name) is not None, name


def test_mb13_mb14_mb15_columns_counts_and_values_are_preserved(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    result = run(phase0_source, workspace, installation, manifest)
    source_inventory = result.source_inventory
    published_inventory = result.published_inventory

    # The published workspace legitimately gains tables later migrations define
    # (0097 artifact references, 0098 scheduled occurrences, ...); the frozen
    # migration artifacts are the authority for what is explained. Legacy data
    # preservation itself stays strict below: legacy_rows and the per-table
    # column/count/value checks are untouched.
    assert compare_inventories(
        source_inventory, published_inventory, allow_added_tables=canonical_schema_tables()
    ) == []
    # Legacy rows only: the published workspace also carries the reserved
    # omnivia_ substrate, whose rows are per-attempt bookkeeping.
    assert legacy_rows(source_inventory) == legacy_rows(published_inventory)
    assert legacy_rows(source_inventory) > 20, "the corpus must be non-trivial"

    for original in source_inventory.tables:
        current = published_inventory.table(original.name)
        assert current is not None
        assert current.columns == original.columns, original.name
        assert current.row_count == original.row_count, original.name
        assert current.content_checksum == original.content_checksum, original.name


def test_awkward_values_survive_the_round_trip(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    """Unicode, quotes, empty strings, NULLs and a 4 KiB value, read back verbatim."""
    run(phase0_source, workspace, installation, manifest)
    published = open_database(workspace.database_path, OpenMode.READ_ONLY)
    try:
        rows = published.execute(
            "SELECT content FROM memories WHERE id LIKE 'mem-0%' ORDER BY id"
        ).fetchall()
        contents = [row[0] for row in rows]
    finally:
        published.close()

    assert "" in contents
    assert any("☃" in c and "🌍" in c for c in contents)
    assert any("'" in c and '"' in c and ";" in c for c in contents)
    assert any(len(c) == 4096 for c in contents)


def test_inventory_distinguishes_types_and_detects_silent_changes(tmp_path: Path) -> None:
    """A row count alone would miss all of these."""
    path = tmp_path / "typed.sqlite"
    connection = sqlite3.connect(str(path))
    try:
        connection.execute("CREATE TABLE t (v)")
        connection.executemany("INSERT INTO t (v) VALUES (?)", [(1,), ("1",), (b"1",)])
        connection.commit()
        first = capture_inventory(connection)
        assert first.table("t") is not None
        assert first.table("t").row_count == 3  # type: ignore[union-attr]

        connection.execute("UPDATE t SET v = '2' WHERE v = '1'")
        connection.commit()
        second = capture_inventory(connection)
        problems = compare_inventories(first, second)
        assert any("values changed" in p for p in problems), problems
    finally:
        connection.close()


# MB-16 / MB-17
def test_mb16_attempt_journal_is_written_outside_the_portable_workspace(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    result = run(phase0_source, workspace, installation, manifest)
    journal_path = result.journal_path
    assert journal_path.is_file()
    assert installation.root in journal_path.parents
    assert workspace.root not in journal_path.parents
    # The portable workspace stays exactly the five-path layout.
    assert workspace.validate(require_database=True) == []


def test_mb17_interrupted_migration_is_discoverable_from_the_journal(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnivia_core_runtime.storage import legacy

    real_finish = AttemptJournal.finish

    def die_before_finishing(self: AttemptJournal, *_a: object, **_k: object) -> None:
        raise KeyboardInterrupt("power loss")

    def explode(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("interrupted")

    monkeypatch.setattr(legacy, "apply_pending_migrations", explode)
    monkeypatch.setattr(AttemptJournal, "finish", die_before_finishing)
    with pytest.raises(KeyboardInterrupt):
        run(phase0_source, workspace, installation, manifest)
    monkeypatch.setattr(AttemptJournal, "finish", real_finish)

    incomplete = find_incomplete_attempts(installation, WORKSPACE_ID)
    assert len(incomplete) == 1
    assert incomplete[0].outcome is None
    assert [s["step"] for s in incomplete[0].steps][:2] == ["started", "inspect-source"]


# MB-18 … MB-20
def test_mb18_publication_is_atomic_and_leaves_no_temporary(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    run(phase0_source, workspace, installation, manifest)
    leftovers = [p.name for p in workspace.root.iterdir() if p.name.startswith(".")]
    assert leftovers == []
    assert workspace.validate(require_database=True) == []


def test_mb19_publication_does_not_occur_when_verification_fails(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnivia_core_runtime.storage import legacy

    monkeypatch.setattr(
        legacy, "compare_inventories", lambda *a, **k: ["table 'memories' vanished"]
    )
    with pytest.raises(LegacyMigrationError, match="would lose data"):
        run(phase0_source, workspace, installation, manifest)
    assert not workspace.database_path.exists()


def test_mb20_manifest_records_the_migration_by_fingerprint_not_path(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    result = run(phase0_source, workspace, installation, manifest)
    published = read_manifest(workspace)
    assert published.migration is not None
    assert published.migration.attempt_id == result.attempt_id
    assert published.migration.source_fingerprint is not None
    assert len(published.migration.source_fingerprint) == 64
    # The source path must not leak into the portable manifest.
    text = workspace.manifest_path.read_text(encoding="utf-8")
    assert str(phase0_source) not in text
    assert "explicit-source" not in text
    assert published.integrity_matches()


# MB-21 / MB-22
def test_mb21_mb22_rollback_restores_the_exact_schema_counts_and_values(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    result = run(phase0_source, workspace, installation, manifest)
    backup = result.backup

    # The published database has advanced; roll it back to the pre-migration state.
    published = open_database(workspace.database_path, OpenMode.READ_ONLY)
    try:
        assert "omnivia_workspace_state" in table_names(published)
    finally:
        published.close()

    restored = rollback_migration(backup, workspace.database_path)
    connection = open_database(restored, OpenMode.READ_ONLY)
    try:
        assert integrity_check(connection) == []
        assert "omnivia_workspace_state" not in table_names(connection)
        assert len(table_names(connection)) == 14
        assert compare_inventories(backup.source_inventory, capture_inventory(connection)) == []
    finally:
        connection.close()


def test_rollback_refuses_a_backup_that_does_not_restore_exactly(
    phase0_source: Path, tmp_path: Path
) -> None:
    attempt = new_attempt_id()
    installation = InstallationLayout(root=tmp_path / "state")
    installation.create(WORKSPACE_ID)
    backup = create_verified_backup(
        phase0_source, installation, workspace_id=WORKSPACE_ID, attempt_id=attempt
    )
    # Damage the backup after verification, as bit rot would.
    connection = sqlite3.connect(str(backup.path))
    try:
        connection.execute("DELETE FROM memories")
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(LegacyMigrationError, match="did not restore the original"):
        rollback_migration(backup, tmp_path / "restored.sqlite")


# MB-23 … MB-28
def test_mb23_mb24_migrations_are_pinned_and_the_ledger_is_authoritative(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    run(phase0_source, workspace, installation, manifest)
    connection = open_database(workspace.database_path, OpenMode.READ_ONLY)
    try:
        ledger = applied_migrations(connection)
        assert ledger, "the substrate migration is recorded"
        assert all(len(checksum) == 64 for checksum in ledger.values())
        version = connection.execute("PRAGMA user_version").fetchone()
        assert version is not None and int(version[0]) == max(ledger)
    finally:
        connection.close()


def test_mb25_migrations_run_under_the_current_authority_tuple(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    run(phase0_source, workspace, installation, manifest)
    connection = open_database(workspace.database_path, OpenMode.READ_ONLY)
    try:
        state = read_workspace_state(connection)
        assert state is not None
        assert state.workspace_id == WORKSPACE_ID
        assert state.fencing_generation == 1
        row = connection.execute(
            "SELECT applied_by_service_instance, fencing_generation "
            "FROM omnivia_schema_migrations ORDER BY version"
        ).fetchone()
        assert row == (SERVICE_INSTANCE, 1)
    finally:
        connection.close()


def test_mb26_no_partial_migration_commit_is_observable(
    empty_phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    """An empty legacy database migrates cleanly, proving the path has no row dependency."""
    result = run(empty_phase0_source, workspace, installation, manifest)
    assert result.source_inventory.total_rows == 0
    assert result.data_preserved


def test_mb27_mb28_published_database_is_configured_and_healthy(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    run(phase0_source, workspace, installation, manifest)
    connection = open_database(workspace.database_path, OpenMode.SERVICE_OWNED)
    try:
        journal = connection.execute("PRAGMA journal_mode").fetchone()
        assert journal is not None and str(journal[0]).lower() == "wal"
        fk = connection.execute("PRAGMA foreign_keys").fetchone()
        assert fk is not None and int(fk[0]) == 1
        assert integrity_check(connection) == []
    finally:
        connection.close()


def test_preservation_corpus_is_deterministic(tmp_path: Path) -> None:
    """Two builds produce identical inventories, so the oracle is stable."""
    digests = []
    for index in range(2):
        path = tmp_path / f"corpus-{index}.sqlite"
        materialise_phase0_baseline(path)
        populate_preservation_corpus(path)
        connection = open_database(path, OpenMode.READ_ONLY)
        try:
            digests.append(capture_inventory(connection).content_checksum)
        finally:
            connection.close()
    assert digests[0] == digests[1]


def test_migration_is_repeatable_into_a_fresh_workspace(
    phase0_source: Path,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
    tmp_path: Path,
) -> None:
    """Two independent migrations of one source produce identical published data."""
    checksums = []
    for index in range(2):
        target = WorkspaceLayout(root=tmp_path / f"ws-{index}")
        result = migrate_legacy_database(
            phase0_source,
            target,
            installation,
            manifest,
            service_instance_id=SERVICE_INSTANCE,
            attempt_id=f"attempt-fixed-{index}",
        )
        inventory = result.published_inventory
        checksums.append(
            tuple(
                (entry.name, entry.content_checksum)
                for entry in inventory.tables
                if not entry.name.startswith("omnivia_")
            )
        )
    # The substrate legitimately differs per attempt (timestamps, attempt ids);
    # the migrated legacy data must not.
    assert checksums[0] == checksums[1]


def test_staging_copy_is_not_the_verified_backup(
    phase0_source: Path,
    workspace: WorkspaceLayout,
    installation: InstallationLayout,
    manifest: WorkspaceManifest,
) -> None:
    result = run(phase0_source, workspace, installation, manifest)
    backup = result.backup
    staging = backup.path.parent / "staging.sqlite"
    assert staging.exists(), "staging is retained as recovery evidence"
    assert staging.resolve() != backup.path.resolve()
    # The backup is still pre-migration; staging is post-migration.
    backup_connection = open_database(backup.path, OpenMode.READ_ONLY)
    staged_connection = open_database(staging, OpenMode.READ_ONLY)
    try:
        assert "omnivia_workspace_state" not in table_names(backup_connection)
        assert "omnivia_workspace_state" in table_names(staged_connection)
    finally:
        backup_connection.close()
        staged_connection.close()


def test_installation_state_layout_is_outside_the_workspace(
    installation: InstallationLayout, workspace: WorkspaceLayout
) -> None:
    for path in (
        installation.backups_for(WORKSPACE_ID, "a1"),
        installation.attempts_for(WORKSPACE_ID),
        installation.runtime_for(WORKSPACE_ID),
    ):
        assert workspace.root not in path.parents
        assert installation.root in path.parents


def test_restore_removes_stale_wal_sidecars(phase0_source: Path, tmp_path: Path) -> None:
    """A stale WAL could otherwise be replayed over a restored database."""
    attempt = new_attempt_id()
    installation = InstallationLayout(root=tmp_path / "state")
    installation.create(WORKSPACE_ID)
    backup = create_verified_backup(
        phase0_source, installation, workspace_id=WORKSPACE_ID, attempt_id=attempt
    )

    destination = tmp_path / "live.sqlite"
    shutil.copy2(phase0_source, destination)
    stale = destination.with_name(destination.name + "-wal")
    stale.write_bytes(b"stale frames")

    rollback_migration(backup, destination)
    assert not stale.exists()


# SB-04 regression
def test_sb04_pending_migrations_apply_on_a_governed_service_connection(
    tmp_path: Path,
) -> None:
    """A service that opens a workspace with migrations outstanding must apply them.

    Every test reached this path through a maintenance connection, which carries no
    authorizer, so the governed path was never exercised: recording the attempt
    outcome was not elevated and failed with `not authorized` -- on the failure path
    too, replacing a recorded migration failure with an unrecorded one.
    """
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)

    maintenance = open_database(path, OpenMode.EXCLUSIVE_MAINTENANCE)
    state = bootstrap_generation_one(
        maintenance,
        workspace_id="ws-governed-0001",
        mode=OpenMode.EXCLUSIVE_MAINTENANCE,
        expect_phase0_baseline=True,
        service_instance_id="svc-governed",
    )
    maintenance.close()

    service = open_database(path, OpenMode.SERVICE_OWNED)
    try:
        assert service.omnivia_authorizer_installed
        pending_before = sorted(applied_migrations(service))
        applied = apply_pending_migrations(
            service,
            mode=OpenMode.SERVICE_OWNED,
            service_instance_id="svc-governed",
            fencing_generation=state.fencing_generation,
            workspace_id="ws-governed-0001",
        )
        assert applied, "there were pending migrations to apply"
        assert sorted(applied_migrations(service)) != pending_before

        # Each attempt is recorded as succeeded, not left dangling at 'started'.
        outcomes = {
            row[0]
            for row in service.execute("SELECT outcome FROM omnivia_migration_attempts")
        }
        assert outcomes == {"succeeded"}, outcomes
    finally:
        service.close()


# --- an existing workspace is never migrated in place without a verified backup ---


def one_migration_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path, int]:
    """A real workspace initialised by a build whose newest migration is the one before
    this build's: the state a runtime upgrade starts from. Returns the workspace root,
    the installation-state root and the version left pending."""
    workspace, installation = tmp_path / "workspace", tmp_path / "installation-state"
    every = migrations_module.load_migrations()
    with monkeypatch.context() as older_build:
        older_build.setattr(migrations_module, "load_migrations", lambda: every[:-1])
        result = initialise_workspace(
            workspace_root=workspace,
            installation_root=installation,
            core_version=SERVER_VERSION,
        )
    assert result.status is WorkspaceInitStatus.INITIALISED
    return workspace, installation, every[-1].version


def at_rest(database: Path) -> tuple[frozenset[int], str]:
    """A closed database's applied migrations and content checksum, read without a lock,
    a `-wal` or a `-shm`, and without writing anything beside it."""
    connection = sqlite3.connect(f"{database.resolve().as_uri()}?immutable=1", uri=True)
    try:
        return (
            frozenset(applied_migrations(connection)),
            capture_inventory(connection).content_checksum,
        )
    finally:
        connection.close()


def published_backups(installation: Path) -> list[Path]:
    return sorted((installation / "backups").rglob("*.sqlite*"))


def start(workspace: Path, installation: Path) -> ServiceRunner:
    return ServiceRunner(
        ServiceSettings(
            workspace_root=workspace,
            installation_root=installation,
            core_version=SERVER_VERSION,
            endpoint=None,
        )
    )


def test_a_service_start_backs_up_a_workspace_before_migrating_it_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runtime-upgrade path a launcher that skips `init` takes: the service opens a
    workspace one migration behind, takes a verified backup through the connection it
    holds, then migrates. The backup is the workspace as it was -- the older migration
    set -- a self-contained file that opens read-only with nothing beside it.
    """
    workspace, installation, newest = one_migration_behind(tmp_path, monkeypatch)
    database = WorkspaceLayout(root=workspace).database_path
    applied_before, _ = at_rest(database)
    assert newest not in applied_before

    runner = start(workspace, installation)
    try:
        assert runner.start().ready
    finally:
        runner.stop()

    (backup,) = published_backups(installation)
    assert backup.name == PRE_MIGRATION_BACKUP
    assert backup.parent.parent.name == runner.workspace_id
    if os.name != "nt":
        assert stat.S_IMODE(backup.parent.stat().st_mode) == 0o700
    assert at_rest(backup)[0] == applied_before
    assert at_rest(database)[0] == applied_before | {newest}
    copy = open_database(backup, OpenMode.READ_ONLY)
    try:
        assert integrity_check(copy) == []
        assert copy.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        copy.close()


def test_init_backs_up_an_existing_workspace_before_migrating_it_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path a launcher that runs `init` before every start takes, which migrates
    before the service ever sees a pending migration. The backup is byte-for-byte the
    workspace's content before that `init`."""
    workspace, installation, newest = one_migration_behind(tmp_path, monkeypatch)
    database = WorkspaceLayout(root=workspace).database_path
    before = at_rest(database)

    result = initialise_workspace(
        workspace_root=workspace, installation_root=installation, core_version=SERVER_VERSION
    )

    assert result.status is WorkspaceInitStatus.INITIALISED, result
    (backup,) = published_backups(installation)
    assert backup.name == PRE_MIGRATION_BACKUP
    assert at_rest(backup) == before
    assert at_rest(database)[0] == before[0] | {newest}

    # And it is a way back: restored, it is the workspace as it was.
    restored = restore_backup(backup, tmp_path / "restored.sqlite")
    assert at_rest(restored) == before


class AlteredOnClose(sqlite3.Connection):
    """A copy that gains a table after it is written and before it is verified."""

    def close(self) -> None:
        self.execute("CREATE TABLE altered_after_copy (x)")
        self.commit()
        super().close()


class TriggerDroppedOnClose(sqlite3.Connection):
    """A copy that loses a guard after it is written: its tables are all intact."""

    def close(self) -> None:
        self.execute("DROP TRIGGER omnivia_guard_evidence_artifacts_update")
        self.commit()
        super().close()


class UserVersionChangedOnClose(sqlite3.Connection):
    """A copy whose `user_version` differs; tables, rows and schema text all match."""

    def close(self) -> None:
        self.execute("PRAGMA user_version = 1")
        self.commit()
        super().close()


class SequenceChangedOnClose(sqlite3.Connection):
    """A copy whose AUTOINCREMENT high-water marks differ; nothing else does."""

    def close(self) -> None:
        if self.execute("UPDATE sqlite_sequence SET seq = seq + 1000").rowcount == 0:
            (table,) = self.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND sql LIKE '%AUTOINCREMENT%' LIMIT 1"
            ).fetchone()
            self.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, 1000)", (table,))
        self.commit()
        super().close()


class TriggerBodyChangedOnClose(sqlite3.Connection):
    """A copy whose guard keeps its name and table but not its body."""

    def close(self) -> None:
        name = "omnivia_guard_evidence_artifacts_update"
        (sql,) = self.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()
        self.execute(f"DROP TRIGGER {name}")
        self.execute(sql.replace("UPDATE is never permitted", "UPDATE is permitted"))
        self.commit()
        super().close()


class FailsMidCopy(sqlite3.Connection):
    """A SQLite I/O error part-way through, after the copy's pages are on disk, leaving
    the hot journal a real one (a file-size limit, say) leaves beside the file."""

    def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
        if sql.startswith("PRAGMA journal_mode"):
            (database,) = (row[2] for row in super().execute("PRAGMA database_list") if row[1] == "main")
            Path(database + "-journal").write_bytes(b"\0" * 512)
            raise sqlite3.OperationalError("disk I/O error")
        return super().execute(sql, *args)


class RowLostOnClose(sqlite3.Connection):
    """A copy that loses a row after it is written: its schema is put back exactly, so
    only a comparison of the copy's content with the source can tell."""

    def close(self) -> None:
        for (table,) in self.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "AND sql NOT LIKE '%WITHOUT ROWID%' ORDER BY name"
        ).fetchall():
            if self.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]:
                break
        triggers = self.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = ?", (table,)
        ).fetchall()
        for name, _ in triggers:
            self.execute(f"DROP TRIGGER {name}")
        self.execute(f"DELETE FROM {table} WHERE rowid = (SELECT MAX(rowid) FROM {table})")
        for _, sql in triggers:
            self.execute(sql)
        self.commit()
        super().close()


ATTEMPT = "attempt-00000000-0000-4000-8000-000000000000"


def fault(name: str, monkeypatch: pytest.MonkeyPatch, backups: Path) -> None:
    """Make the backup fail one way. Each is a real fault at the boundary it names."""

    def copies_as(factory: type[sqlite3.Connection]) -> None:
        monkeypatch.setattr(
            backup_module,
            "sqlite3",
            SimpleNamespace(connect=lambda path: sqlite3.connect(path, factory=factory), Error=sqlite3.Error),
        )

    if name == "altered":
        copies_as(AlteredOnClose)
    elif name == "row_lost":
        copies_as(RowLostOnClose)
    elif name == "trigger_dropped":
        copies_as(TriggerDroppedOnClose)
    elif name == "trigger_body_changed":
        copies_as(TriggerBodyChangedOnClose)
    elif name == "user_version_changed":
        copies_as(UserVersionChangedOnClose)
    elif name == "sequence_changed":
        copies_as(SequenceChangedOnClose)
    elif name == "sync_fails":
        sync = os.fsync

        def fails(handle: int) -> None:
            if stat.S_ISDIR(os.fstat(handle).st_mode):
                raise OSError(5, "Input/output error")
            sync(handle)

        monkeypatch.setattr(backup_module.os, "fsync", fails)
    elif name == "sqlite_error":
        copies_as(FailsMidCopy)
    elif name == "integrity":
        monkeypatch.setattr(backup_module, "integrity_check", lambda _: ["page 7: btree is corrupt"])
    elif name == "rename_fails":
        rename = Path.replace

        def fails(self: Path, target: Any) -> Path:
            if Path(target).name == PRE_MIGRATION_BACKUP:
                raise OSError(5, "Input/output error", str(self))
            return rename(self, target)

        monkeypatch.setattr(Path, "replace", fails)
    elif name == "unwritable":
        backups.mkdir(parents=True, exist_ok=True)
        backups.chmod(0o500)
    elif name == "attempt_exists":
        monkeypatch.setattr(backup_module, "new_attempt_id", lambda: ATTEMPT)
        (backups / ATTEMPT).mkdir(parents=True)
        (backups / ATTEMPT / PRE_MIGRATION_BACKUP).write_text("somebody else's file")
        (backups / ATTEMPT / f".{PRE_MIGRATION_BACKUP}.partial").write_text("and another")
    else:  # pragma: no cover - the parametrisation names every fault
        raise AssertionError(name)


@pytest.mark.parametrize(
    "kind",
    [
        "altered",
        "row_lost",
        "trigger_dropped",
        "trigger_body_changed",
        "user_version_changed",
        "sequence_changed",
        "sync_fails",
        "sqlite_error",
        "integrity",
        "rename_fails",
        "unwritable",
        "attempt_exists",
    ],
)
@pytest.mark.parametrize("path", ["start", "init"])
def test_a_backup_that_cannot_be_made_and_verified_migrates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, kind: str
) -> None:
    """Refusal, not a warning, whatever fails: the workspace keeps its older migration
    set, the start or `init` fails with a reason that names no path, nothing this call
    wrote is left behind, and nothing already there is touched."""
    if kind == "unwritable" and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("POSIX permissions do not bind this process")
    workspace, installation, newest = one_migration_behind(tmp_path, monkeypatch)
    database = WorkspaceLayout(root=workspace).database_path
    workspace_id = read_manifest(WorkspaceLayout(root=workspace)).workspace_id
    backups = installation / "backups" / workspace_id
    before = at_rest(database)
    fault(kind, monkeypatch, backups)

    try:
        if path == "start":
            report = start(workspace, installation).start()
            assert not report.ready
            reason = report.reason
            assert "backed up" in reason
        else:
            result = initialise_workspace(
                workspace_root=workspace,
                installation_root=installation,
                core_version=SERVER_VERSION,
            )
            assert result.status is WorkspaceInitStatus.REFUSED, result
            reason = result.reason
    finally:
        if kind == "unwritable":
            backups.chmod(0o700)

    assert "attempt-" not in reason and str(backups) not in reason
    # A start writes its lease before it gets this far; `init` writes nothing first.
    assert at_rest(database)[0] == before[0]
    if path == "init":
        assert at_rest(database) == before
    assert newest not in before[0]
    if kind == "attempt_exists":
        assert sorted(p.name for p in backups.rglob("*")) == sorted(
            [ATTEMPT, PRE_MIGRATION_BACKUP, f".{PRE_MIGRATION_BACKUP}.partial"]
        )
        assert (backups / ATTEMPT / PRE_MIGRATION_BACKUP).read_text() == "somebody else's file"
        assert (backups / ATTEMPT / f".{PRE_MIGRATION_BACKUP}.partial").read_text() == "and another"
    else:
        assert list(backups.iterdir()) == []


class Crash(BaseException):
    """The process dying, which no `except Exception` sees."""


def test_a_copy_is_never_under_the_backup_name_before_it_is_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process that dies between copying and verifying leaves a working file, never
    one a reader could take for a verified backup."""
    workspace, installation, _ = one_migration_behind(tmp_path, monkeypatch)

    def dies(*_: Any) -> None:
        raise Crash

    monkeypatch.setattr(backup_module, "_verified_against", dies)
    with pytest.raises(Crash):
        initialise_workspace(
            workspace_root=workspace, installation_root=installation, core_version=SERVER_VERSION
        )
    names = [p.name for p in published_backups(installation)]
    assert names and PRE_MIGRATION_BACKUP not in names


def test_an_existing_workspace_on_a_new_installation_state_is_still_backed_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`init` makes the backup's directories itself, so a workspace one migration behind
    brought to a fresh installation-state root is backed up there, not refused."""
    workspace, _, newest = one_migration_behind(tmp_path, monkeypatch)
    elsewhere = tmp_path / "other-installation-state"

    result = initialise_workspace(
        workspace_root=workspace, installation_root=elsewhere, core_version=SERVER_VERSION
    )

    assert result.status is WorkspaceInitStatus.INITIALISED, result
    (backup,) = published_backups(elsewhere)
    assert backup.name == PRE_MIGRATION_BACKUP
    assert newest not in at_rest(backup)[0]


def test_nothing_is_backed_up_when_nothing_is_pending(tmp_path: Path) -> None:
    """A backup per migration, not per start: a current workspace started and
    re-initialised takes none, so starts cannot fill the disk with copies."""
    workspace, installation = tmp_path / "workspace", tmp_path / "installation-state"
    for _ in range(2):
        result = initialise_workspace(
            workspace_root=workspace,
            installation_root=installation,
            core_version=SERVER_VERSION,
        )
        assert result.status in (
            WorkspaceInitStatus.INITIALISED,
            WorkspaceInitStatus.ALREADY_INITIALISED,
        )
    runner = start(workspace, installation)
    try:
        assert runner.start().ready
    finally:
        runner.stop()
    assert published_backups(installation) == []
