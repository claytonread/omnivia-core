"""Verified backups and the installation-local state layout (T-0629C).

Backups use SQLite's online backup API rather than a file copy. A file copy of a
database with an active WAL can capture a torn state — the main file without its
pending WAL frames — which produces a backup that verifies as a file and fails as
a database. The backup API takes a consistent snapshot.

Every backup is verified before it is relied on, by integrity-checking it and
comparing its content inventory against the source. An unverified backup is not a
backup; it is a file that might be one.
"""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import subprocess
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Final

from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    integrity_check,
    open_database,
)
from omnivia_core_runtime.storage.inventory import (
    DatabaseInventory,
    capture_inventory,
    compare_inventories,
)

BACKUPS_DIR = "backups"
RUNTIME_DIR = "runtime"
ATTEMPTS_DIR = "attempts"
CATALOGUE_DIR = "catalogue"

#: The installation-owned catalogue database and the lifetime lock that guards it. Both
#: live in `catalogue/`, and neither is per-workspace: every other directory here is
#: keyed by a workspace id because it holds facts *about* one workspace, whereas the
#: catalogue holds the installation's own identity and the inventory of the workspaces
#: it authorised. Keying it by workspace would mint an installation identity per
#: workspace, which is the failure the separation exists to prevent.
INSTALLATION_DATABASE = "installation.sqlite"
INSTALLATION_LOCK = "installation.lock"

#: The name `back_up_before_migrating` publishes a verified backup under, inside its
#: attempt's directory. Nothing else in that directory is a backup.
PRE_MIGRATION_BACKUP = "pre-migration.sqlite"

_IS_WINDOWS = os.name == "nt"

#: `whoami /user` reports the SID in this form, mixed into a CSV row. The same
#: closed grammar `omnivia_core_client.owner_private` and this package's own
#: `ownership/discovery.py` parse it with.
_SID_RE = re.compile(r"S-1-[0-9-]+")

#: Full control for the owner alone, inherited by anything created beneath the
#: root -- the closest Windows has to leaving a POSIX `mkdir`'s mode untouched.
_WINDOWS_ROOT_RIGHTS = "(OI)(CI)F"

#: What a freshly created installation-state root is made with, at the `mkdir`
#: syscall itself rather than left to its default 0o777 filtered by whatever
#: umask this process happens to run under: a permissive umask (0) would
#: otherwise hand a fresh root group- or world-writable, off Windows, where
#: nothing later in `_ensure_root` tightens it. The same value
#: `omnivia_core_client.owner_private` gives its own freshly created
#: directories, for the same reason.
_ROOT_MODE = 0o700

#: Fixed and path-free, for the one failure `_ensure_root` raises directly.
#: This reaches a caller through `workspace_init`'s public refusal reason, and
#: that surface carries no path, no SID and no subprocess output -- R004-10
#: requires it free of exactly this kind of payload.
_ROOT_RESTRICTION_FAILURE = (
    "could not restrict a newly created installation-state root to its owner"
)

#: Fixed and path-free, for the one failure `_create_owner_private_component`
#: raises directly -- same reasoning as `_ROOT_RESTRICTION_FAILURE`, for a
#: layout component beneath the root rather than the root itself.
_COMPONENT_RESTRICTION_FAILURE = (
    "could not restrict a newly created installation-state component to its owner"
)

#: Windows marks a junction or mount point with this attribute; the entry is a
#: directory to `stat` regardless, so this is the only signal that tells the
#: two apart. Mirrors `distribution/trusted_runtime.py`'s
#: `_FILE_ATTRIBUTE_REPARSE_POINT`, restated here rather than imported --
#: `storage` and `distribution` do not otherwise depend on each other.
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class BackupError(StorageError):
    """A backup could not be created or could not be verified."""


def _system32(program: str) -> str:
    """An absolute path to a Windows system tool, never resolved through PATH."""
    return str(Path(os.environ.get("SystemRoot", "C:\\Windows"), "System32", program))


def _windows_restrict_root(path: Path) -> bool:
    """The Windows mechanism for :func:`_restrict_root_to_owner`, unconditionally.

    `icacls`, not `ctypes`, and the same three-invocation sequence
    `omnivia_core_client.owner_private` and this package's own
    `ownership/discovery.py` use, repeated here rather than imported: this
    package declares a dependency on `omnivia-core` alone, and
    `omnivia-core-client` is a sibling distribution, not one of them --
    reaching into it is exactly the edge `scripts/check-package-boundaries.py`
    exists to keep closed. `/setowner` first, because ownership comes from the
    token rather than the DACL; `/reset` drops explicit entries `/inheritance:r`
    does not touch; `/inheritance:r` with `/grant:r` drops the inherited entries
    too and leaves one allow ACE naming the owning OS user's own SID, read from
    `whoami /user`'s closed CSV grammar. Every invocation carries `/L`, so a raced
    symbolic link cannot redirect the ACL write onto its target. Every step runs in
    order and the first failure ends the sequence.
    """
    try:
        identity = subprocess.run(
            [_system32("whoami.exe"), "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        found = _SID_RE.search(identity.stdout) if identity.returncode == 0 else None
        if found is None:
            return False
        sid = found.group()
        for arguments in (
            ("/setowner", f"*{sid}"),
            ("/reset",),
            ("/inheritance:r", "/grant:r", f"*{sid}:{_WINDOWS_ROOT_RIGHTS}"),
        ):
            completed = subprocess.run(
                [_system32("icacls.exe"), str(path), *arguments, "/L", "/q"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if completed.returncode != 0:
                return False
    except Exception:  # noqa: BLE001 -- platform writer must fail closed.
        return False
    return True


def _restrict_root_to_owner(path: Path) -> bool:
    """Reduce a freshly created installation-state root to an owner-only DACL.

    A no-op success off Windows: `_ensure_root` creates the root at an
    explicit, restrictive mode a permissive umask cannot widen, so there is
    nothing further to enforce there. On Windows a brand new directory
    inherits whatever DACL its parent's inheritance supplies -- routinely
    SYSTEM or the local administrators, on a hosted runner's temp tree -- and
    every store under `runtime/` proves this exact root out with the parent
    policy (owned by this user, writable by nobody else) before it creates
    anything beneath it. Left alone, that first proof is what
    `omnivia_core_client.installed_credentials` fails on, before it ever
    reaches the `runtime/` component publication already restricts.

    Fails closed, including when the native tool itself does not complete: an
    installation root this call could not restrict is never treated as
    restricted merely because nothing has proved otherwise yet.
    """
    if not _IS_WINDOWS:
        return True
    return _windows_restrict_root(path)


def _is_real_directory_no_follow(path: Path) -> bool:
    """Whether a path `mkdir` found already there is a real, unlinked directory
    rather than something merely shaped like one.

    Decided from `os.lstat` metadata, never from `Path.is_dir()`: `is_dir()`
    follows a POSIX symlink to whatever it names, and on Windows does not
    distinguish an ordinary directory from a junction or mount point --
    either one is a directory to every check but this one, and either would
    let a pre-existing path silently redirect where a later child actually
    gets created. `S_ISDIR` alone already excludes a symlink: `lstat` reports
    the link itself, never the kind of what it points at.
    """
    try:
        metadata = os.lstat(path)
    except OSError:
        return False
    return (
        stat.S_ISDIR(metadata.st_mode)
        and getattr(metadata, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT
        == 0
    )


def _create_owner_private_component(path: Path) -> None:
    """Create exactly `path` -- not its parents -- owner-private, restricting
    it before returning if this call is the one that created it.

    The same invariant `InstallationLayout._ensure_root` establishes for the
    root, extended to every component `create()` makes beneath it: a brand
    new directory inherits whatever DACL its parent's inheritance supplies on
    Windows, and `runtime/<workspace-id>` left at that inherited DACL is what
    a hosted Windows runner's `InstalledCredentialStore` parent-chain proof
    refused, even with an owner-private root above it.

    A `FileExistsError` is accepted only when `path` is already a real
    directory -- left exactly as found, never re-restricted, since it may be
    this call's own prior work or a pre-existing directory of somebody
    else's that downstream store proofs remain responsible for refusing.
    Any other pre-existing component, including a file, propagates that
    error closed.

    Fails closed the same way the root does: a component this call created
    but could not restrict is rolled back -- a plain, non-recursive `rmdir`
    of that exact empty directory, never a pre-existing path or anything
    created beneath it -- before raising one fixed, path-free `BackupError`,
    so a retry finds it absent and creates and restricts it again rather
    than reading a bare, unrestricted directory as somebody else's.
    """
    try:
        path.mkdir(mode=_ROOT_MODE)
    except FileExistsError:
        if _is_real_directory_no_follow(path):
            return
        raise
    if _restrict_root_to_owner(path):
        return
    try:
        path.rmdir()
    except OSError:
        pass
    raise BackupError(_COMPONENT_RESTRICTION_FAILURE)


@dataclass(frozen=True)
class InstallationLayout:
    """Installation-local state, deliberately outside the portable workspace.

    ```text
    installation-state/
    ├── backups/<workspace-id>/<attempt-id>/
    ├── attempts/<workspace-id>/
    ├── catalogue/installation.sqlite + installation.lock
    └── runtime/<workspace-id>/
    ```

    Backups and attempt journals live here rather than inside the workspace for two
    reasons: copying a workspace must not copy its machine's backup history, and a
    migration attempt journal must survive the workspace being replaced.
    """

    root: Path

    def backups_for(self, workspace_id: str, attempt_id: str) -> Path:
        return self.root / BACKUPS_DIR / workspace_id / attempt_id

    def attempts_for(self, workspace_id: str) -> Path:
        return self.root / ATTEMPTS_DIR / workspace_id

    def runtime_for(self, workspace_id: str) -> Path:
        return self.root / RUNTIME_DIR / workspace_id

    @property
    def catalogue(self) -> Path:
        return self.root / CATALOGUE_DIR

    @property
    def installation_database(self) -> Path:
        return self.catalogue / INSTALLATION_DATABASE

    @property
    def installation_lock(self) -> Path:
        return self.catalogue / INSTALLATION_LOCK

    def create(self, workspace_id: str) -> None:
        """Bring this workspace's directories into being under an
        already owner-private root.

        Each component is created and restricted to its owner in turn,
        before its descendant is created -- `backups`, then its workspace
        child, then `attempts` and its workspace child, then `runtime` and
        its workspace child -- rather than `mkdir(parents=True)`, which
        would create the whole chain in one call and leave every
        intermediate directory to inherit its parent's DACL on Windows
        instead of the owner-only one `_create_owner_private_component`
        applies to each.
        """
        self._ensure_root()
        for component in (
            self.root / BACKUPS_DIR,
            self.root / BACKUPS_DIR / workspace_id,
            self.root / ATTEMPTS_DIR,
            self.attempts_for(workspace_id),
            self.root / RUNTIME_DIR,
            self.runtime_for(workspace_id),
        ):
            _create_owner_private_component(component)

    def _ensure_root(self) -> None:
        """Bring the installation-state root into being, owner-private from the
        instant this call is the one that creates it.

        A root this call *finds* already there is left exactly as it is: it may
        be the caller's own pre-existing directory, and every store that walks
        beneath it proves the parent policy out on every use regardless of who
        made it. A root this call *creates* has no owner yet: it is made at
        `_ROOT_MODE`, explicitly, at the `mkdir` syscall itself -- `mkdir`'s own
        default of 0o777 is filtered by whatever umask this process runs under,
        and a permissive one would otherwise hand a fresh root group- or
        world-writable before anything below gets a chance to narrow it -- and,
        on Windows, where that mode is not a promise the filesystem keeps, then
        reduced to an owner-only DACL before a single child exists: a freshly
        created directory there inherits whatever DACL its parent's inheritance
        supplies, which a hosted runner's temp tree can make writable by SYSTEM
        or the local administrators alongside this user. Restricting it here
        establishes the invariant `InstalledCredentialStore` and
        `InstalledConfigStore` require of this exact root rather than leaving
        them to discover it missing.

        `exist_ok=False` (the default) is the mechanism: a `FileExistsError`
        from this exact call is the only way to learn the root was already
        there rather than just created, since asking first and creating second
        would leave a window in which a concurrent creator's answer is stale.

        Fails closed, including when the native tool itself does not complete:
        an installation root this call could not restrict is never treated as
        restricted merely because nothing has proved otherwise yet. And because
        this call is the one that just created it, with nothing yet made
        inside it, it rolls that creation back before raising -- a plain,
        non-recursive `rmdir` of that exact empty directory -- so the ordinary
        failure leaves the path absent and a retry re-creates and re-restricts
        it, rather than finding a bare root already there, taking that for a
        pre-existing directory of somebody else's, and populating it
        unrestricted while appearing to succeed.

        That rollback is itself best-effort, and the failure path is honest
        about it rather than assuming it: a root this call cannot even remove
        (an `OSError`, the same way a racing writer would produce one) is left
        exactly as the restriction failure made it, bare and unrestricted, and
        the error raised is the same fail-closed one either way -- it does not
        claim the rollback succeeded.
        """
        try:
            self.root.mkdir(parents=True, mode=_ROOT_MODE)
        except OSError:
            if not _is_real_directory_no_follow(self.root):
                raise
            return
        if _restrict_root_to_owner(self.root):
            return
        try:
            self.root.rmdir()
        except OSError:
            pass
        raise BackupError(_ROOT_RESTRICTION_FAILURE)


@dataclass(frozen=True)
class VerifiedBackup:
    """A backup that has been integrity-checked against its source."""

    path: Path
    source_inventory: DatabaseInventory
    backup_inventory: DatabaseInventory
    attempt_id: str

    @property
    def verified(self) -> bool:
        return (
            self.source_inventory.content_checksum
            == self.backup_inventory.content_checksum
        )


def new_attempt_id() -> str:
    """A fresh attempt identifier."""
    return f"attempt-{uuid.uuid4()}"


def backup_database(source: Path, destination: Path) -> Path:
    """Take a consistent snapshot of `source` at `destination`.

    Refuses to overwrite an existing destination: a backup routine that clobbers
    is a backup routine that can destroy the only remaining copy.
    """
    if not source.is_file():
        raise BackupError(f"no database to back up at {source}")
    if destination.exists():
        raise BackupError(f"refusing to overwrite an existing backup at {destination}")

    destination.parent.mkdir(parents=True, exist_ok=True)

    # Read-only source: backing up must never modify what it is protecting.
    source_connection = open_database(source, OpenMode.READ_ONLY)
    try:
        target = sqlite3.connect(str(destination))
        try:
            source_connection.backup(target)
            target.commit()
        finally:
            target.close()
    finally:
        source_connection.close()
    return destination


def verify_backup(source: Path, backup: Path, attempt_id: str) -> VerifiedBackup:
    """Integrity-check a backup and compare its contents against the source."""
    source_connection = open_database(source, OpenMode.READ_ONLY)
    try:
        source_inventory = capture_inventory(source_connection)
    finally:
        source_connection.close()
    return _verified_against(source_inventory, backup, attempt_id)


def _verified_against(
    source_inventory: DatabaseInventory, backup: Path, attempt_id: str
) -> VerifiedBackup:
    """Integrity-check a backup and compare its contents against a source inventory."""
    backup_connection = open_database(backup, OpenMode.READ_ONLY)
    try:
        problems = integrity_check(backup_connection)
        if problems:
            raise BackupError(f"backup failed its integrity check: {problems}")
        backup_inventory = capture_inventory(backup_connection)
    finally:
        backup_connection.close()

    differences = compare_inventories(source_inventory, backup_inventory)
    if differences:
        raise BackupError("backup does not match its source: " + "; ".join(differences))

    result = VerifiedBackup(
        path=backup,
        source_inventory=source_inventory,
        backup_inventory=backup_inventory,
        attempt_id=attempt_id,
    )
    if not result.verified:  # pragma: no cover - compare_inventories covers this
        raise BackupError("backup checksum does not match its source")
    return result


def create_verified_backup(
    source: Path,
    installation: InstallationLayout,
    *,
    workspace_id: str,
    attempt_id: str,
    name: str = "source.sqlite",
) -> VerifiedBackup:
    """Back up `source` into installation-local state and verify it."""
    directory = installation.backups_for(workspace_id, attempt_id)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / name
    backup_database(source, destination)
    return verify_backup(source, destination, attempt_id)


def back_up_before_migrating(
    connection: sqlite3.Connection,
    installation: InstallationLayout,
    *,
    workspace_id: str,
) -> VerifiedBackup:
    """Back up the database `connection` holds, verified, before it is migrated in place.

    Through that connection, because whoever migrates a workspace in place holds its
    exclusive WAL connection: a second connection finds the database locked, so
    `backup_database` would wait on it forever, and the exclusive WAL keeps no `-shm` a
    read-only open could use. The copy is made self-contained -- a rollback-journal file
    that opens read-only with nothing beside it, which is also what `restore_backup`
    reads -- and checked against the held connection under a working name: integrity,
    every table's content, and the schema, `user_version` and `sqlite_sequence` the
    inventory does not cover. Only then is it renamed to `PRE_MIGRATION_BACKUP` and the
    directory synced, so a file under that name is a verified backup.

    The caller creates `backups/<workspace-id>` (the runner at start, `init` with its own
    Windows-aware creator); this makes only the attempt's own directory, and refuses one
    that already exists rather than adopt or overwrite what is in it. Any failure
    removes what this call wrote and raises one fixed `BackupError` that names no path,
    and the caller must then migrate nothing.
    """
    attempt_id = new_attempt_id()
    directory = installation.backups_for(workspace_id, attempt_id)
    working = directory / f".{PRE_MIGRATION_BACKUP}.partial"
    published = directory / PRE_MIGRATION_BACKUP
    created = False
    try:
        if os.path.lexists(directory):
            raise BackupError("the backup attempt directory already exists")
        _create_owner_private_component(directory)
        created = True
        target = sqlite3.connect(str(working))
        try:
            connection.backup(target)
            target.execute("PRAGMA journal_mode = DELETE")
        finally:
            target.close()
        verified = _verified_against(capture_inventory(connection), working, attempt_id)
        copy = open_database(working, OpenMode.READ_ONLY)
        try:
            if _schema(copy) != _schema(connection):
                raise BackupError("backup schema does not match its source")
        finally:
            copy.close()
        working.replace(published)
        _sync_directory(directory)
    except (sqlite3.Error, OSError, StorageError) as failure:
        if created:
            for leftover in (
                working,
                *(working.with_name(working.name + s) for s in _SIDECARS),
                published,
            ):
                leftover.unlink(missing_ok=True)
            try:
                directory.rmdir()
            except OSError:
                pass
        raise BackupError(
            "the workspace could not be backed up and verified before migrating; "
            "nothing was migrated"
        ) from failure
    return replace(verified, path=published)


#: What SQLite may leave beside a database file it was writing when it failed.
_SIDECARS: Final = ("-journal", "-wal", "-shm")


def _schema(connection: sqlite3.Connection) -> tuple[object, ...]:
    """What a backup must match that the content inventory does not cover."""
    sequences: list[object] = []
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sqlite_sequence'"
    ).fetchone():
        sequences = connection.execute(
            "SELECT name, seq FROM sqlite_sequence ORDER BY name"
        ).fetchall()
    return (
        connection.execute("PRAGMA user_version").fetchone(),
        connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall(),
        sequences,
    )


def _sync_directory(directory: Path) -> None:
    """Make the rename that published a backup durable. POSIX only: Windows has no
    directory handle to flush, and NTFS journals the rename itself."""
    if _IS_WINDOWS:
        return
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def restore_backup(backup: Path, destination: Path) -> Path:
    """Restore a verified backup over `destination`.

    Written to a temporary sibling and renamed, so an interrupted restore cannot
    leave a half-written database where a working one used to be.
    """
    if not backup.is_file():
        raise BackupError(f"no backup to restore at {backup}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = destination.with_name(f".{destination.name}.restore")
    if staging.exists():
        staging.unlink()

    backup_connection = open_database(backup, OpenMode.READ_ONLY)
    try:
        target = sqlite3.connect(str(staging))
        try:
            backup_connection.backup(target)
            target.commit()
        finally:
            target.close()
    finally:
        backup_connection.close()

    # Remove WAL sidecars belonging to the database being replaced; leaving them
    # would let stale frames be replayed over the restored file.
    for suffix in ("-wal", "-shm"):
        sidecar = destination.with_name(destination.name + suffix)
        if sidecar.exists():
            sidecar.unlink()

    staging.replace(destination)
    return destination


__all__ = [
    "ATTEMPTS_DIR",
    "BACKUPS_DIR",
    "CATALOGUE_DIR",
    "INSTALLATION_DATABASE",
    "INSTALLATION_LOCK",
    "PRE_MIGRATION_BACKUP",
    "RUNTIME_DIR",
    "BackupError",
    "InstallationLayout",
    "VerifiedBackup",
    "back_up_before_migrating",
    "backup_database",
    "create_verified_backup",
    "new_attempt_id",
    "restore_backup",
    "verify_backup",
]
