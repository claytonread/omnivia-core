"""The startup sequence that turns a workspace into an owned, ready service.

This wires together every earlier slice in the order ADR-037 mandates, and its
ordering *is* the safety property: manifest compatibility before any acquisition,
the storage lock before the exclusive connection, the connection before the
generation, recovery before readiness, and readiness published last.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path

from omnivia_core.contracts.v1 import ServiceEndpointDescriptor, ServiceProcessEvidence
from omnivia_core.workspace.compatibility import evaluate_compatibility
from omnivia_core_runtime.ownership.discovery import compare_and_clean, publish
from omnivia_core_runtime.ownership.fencing import (
    StaleGeneration,
    assert_guards_intact,
    close_guard,
    fenced_transaction,
    open_guard,
    verify_fingerprint,
)
from omnivia_core_runtime.ownership.identity import (
    Clock,
    InstallationIdentity,
    ServiceInstanceIdentity,
    SystemClock,
    SystemProcessEvidence,
)
from omnivia_core_runtime.ownership.lease import (
    DEFAULT_LEASE_TTL_SECONDS,
    LeaseHeld,
    acquire_lease,
    assert_current_authority,
    heartbeat,
    release_lease,
)
from omnivia_core_runtime.ownership.locks import (
    LockRole,
    create_lock,
    qualify_filesystem,
)
from omnivia_core_runtime.service.bootstrap import refuse_incompatible_workspace
from omnivia_core_runtime.service.completion_gate import CompletionGate
from omnivia_core_runtime.service.lifecycle import (
    ReadinessRefused,
    ReadinessRequirements,
    ServiceLifecycle,
    ServiceState,
)
from omnivia_core_runtime.service.probes import ServiceFacts
from omnivia_core_runtime.service.runtime_recovery import (
    RuntimeStartupRecovery,
    recover_runtime_startup,
)
from omnivia_core_runtime.service.runtime_scheduler import RuntimeScheduler
from omnivia_core_runtime.service.versions import (
    API_VERSION,
    PROTOCOL_VERSION,
    SERVER_VERSION,
    supported_api_versions,
    supported_workspace_versions,
    workspace_contract_version,
)
from omnivia_core_runtime.service.workflow_runtime import workflow_runtime_scheduler
from omnivia_core_runtime.storage import engineering_invalidation
from omnivia_core_runtime.storage.backup import (
    InstallationLayout,
    back_up_before_migrating,
)
from omnivia_core_runtime.storage.chat import pause_queues_after_uncertain_answers
from omnivia_core_runtime.storage.chat_attachments import expire_abandoned_stages
from omnivia_core_runtime.storage.connection import (
    OpenMode,
    StorageError,
    integrity_check,
    open_database,
)
from omnivia_core_runtime.storage.jobs import recover_stranded_application_jobs
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    apply_pending_migrations,
    canonical_schema_fingerprint,
    load_migrations,
    read_workspace_state,
    record_open_event,
)
from omnivia_core_runtime.workspace.layout import WorkspaceLayout
from omnivia_core_runtime.workspace.manifest_store import (
    manifest_authorization,
    read_manifest_snapshot,
)

#: How often a served instance renews its lease.
#:
#: A third of `DEFAULT_LEASE_TTL_SECONDS`, so two consecutive attempts can be lost
#: and the heartbeat is still current. `heartbeat()` existed with no production
#: caller, which meant a live service's lease read as stale after the TTL while it
#: still held the lifetime storage lock and the exclusive connection -- the one
#: state ADR-037 invariant 8 has to investigate rather than trust.
LEASE_RENEWAL_INTERVAL_SECONDS = DEFAULT_LEASE_TTL_SECONDS / 3

#: How long renewal may keep failing before the instance stops serving.
#:
#: Failing closed on the *first* failure would stop a healthy service: the exclusive
#: connection is shared with the serving thread, so a `BEGIN IMMEDIATE` can lose a
#: race it will win 250ms later. Failing closed on none of them would serve against
#: a lease nothing renewed. This is the line between the two, and it is under the
#: TTL, so the instance stops while its lease is still demonstrably current.
LEASE_RENEWAL_DEADLINE_SECONDS = DEFAULT_LEASE_TTL_SECONDS * 2 / 3

#: Service stderr is operational, not diagnostic-for-a-human-with-the-source: it
#: must never carry a workspace's own identifiers (a stream id) or an
#: exception's raw text (a path, a value, a query fragment can all end up in
#: one). Every tick/startup failure below prints one of these fixed, bounded
#: codes instead -- enough to page on or grep for, never enough to leak.
_DIAG_INVALIDATION_SELECT_FAILED = "INVALIDATION_TICK_ERROR: select_failed"
_DIAG_INVALIDATION_ADVANCE_FAILED = "INVALIDATION_TICK_ERROR: advance_failed"
_DIAG_INVALIDATION_STARTUP_FAILED = "INVALIDATION_STARTUP_ERROR: recovery_failed"


@dataclass(frozen=True)
class ServiceSettings:
    """Everything the service needs to own one workspace."""

    workspace_root: Path
    installation_root: Path
    core_version: str = "0.1.0"
    endpoint: str | None = None
    probe_filesystem: bool = True
    expected_manifest_digest: str | None = None
    required_absent_manifest: Path | None = None


@dataclass(frozen=True)
class StartupReport:
    """What startup achieved, ready or not."""

    ready: bool
    state: str
    workspace_id: str | None
    fencing_generation: int | None
    service_instance_id: str | None
    unmet: tuple[str, ...]
    reason: str
    released: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return {
            "ready": self.ready,
            "state": self.state,
            "workspace_id": self.workspace_id,
            "fencing_generation": self.fencing_generation,
            "service_instance_id": self.service_instance_id,
            "unmet": list(self.unmet),
            "reason": self.reason,
            "released": list(self.released),
        }


class ServiceRunner:
    """Owns one workspace for the lifetime of this process."""

    #: The fair keyset cursor `drain_pending_invalidation` resumes its next
    #: bounded page of lagging streams from (see `engineering_invalidation.
    #: select_pending_streams`). A class-level default rather than only an
    #: `__init__` assignment, so the `ServiceRunner.__new__`-built test harness
    #: (which never calls `__init__`) still reads a real starting cursor
    #: instead of raising `AttributeError` on first tick.
    _invalidation_cursor: str | None = None
    #: The Runtime's authority for final completion (DEV-REQ-137), or `None` when this instance was
    #: not composed with one. A class-level default so the `__new__`-built harness reads `None` too,
    #: which refuses Workflow claims and settlements rather than running them unproven.
    completion: CompletionGate | None = None

    def __init__(
        self,
        settings: ServiceSettings,
        *,
        clock: Clock | None = None,
        completion: CompletionGate | None = None,
    ) -> None:
        self.settings = settings
        self.clock: Clock = clock or SystemClock()
        self.completion = completion
        self.layout = WorkspaceLayout(root=settings.workspace_root)
        self.installation = InstallationLayout(root=settings.installation_root)
        self.lifecycle = ServiceLifecycle()
        self.identity: ServiceInstanceIdentity | None = None
        self.connection: sqlite3.Connection | None = None
        #: Serializes every use of `connection` across the threads that touch it --
        #: the serving thread and this thread's own lease renewal -- so SQLite's
        #: connection-global mutex is never held by one while the other waits on
        #: the GIL inside it.
        self.sqlite_gate: threading.RLock = threading.RLock()
        self.generation: int | None = None
        self.workspace_id: str | None = None
        self.workspace_format_ordinal: str | None = None
        #: Opaque path-plus-byte binding returned only by the local readiness
        #: operation. A managed launcher must match this before it may attach to
        #: whichever instance won a startup race.
        self.workspace_authorization: str | None = None
        #: Digest of the summary publication config this instance was composed with, or
        #: `None` when launched without one. Returned by readiness, so a managed start can
        #: match it exactly before it attaches.
        self.summary_publication_digest: str | None = None
        #: What the fenced runtime startup pass found and repaired, once it has run.
        #: `None` before startup and for an instance whose recovery refused, so a reader
        #: can tell "nothing was found" from "the pass never reached a verdict".
        self.runtime_recovery: RuntimeStartupRecovery | None = None
        #: Monotonic reading of the last heartbeat this instance wrote, which is the
        #: acquisition itself until the first renewal. `None` until a lease is held,
        #: so nothing can renew before there is something to renew.
        self._lease_renewed_at: float | None = None
        self._invalidation_cursor = None

    # --- startup -------------------------------------------------------------

    def start(
        self, *, serve: Callable[[ServiceRunner], None] | None = None
    ) -> StartupReport:
        """Run the full startup sequence, publishing readiness last.

        `serve` starts whatever answers on the advertised endpoint. It runs after
        every readiness precondition is satisfied and *before* the discovery
        descriptor is written, so readiness is never observable before the endpoint
        accepts, and a transport that cannot start leaves nothing advertised. It
        should push its own shutdown onto `lifecycle.resources` so it is released in
        reverse order with everything else.
        """
        self.lifecycle.transition_to(ServiceState.STARTING)
        try:
            return self._start(serve=serve)
        except ReadinessRefused as refused:
            return StartupReport(
                ready=False,
                state=self.lifecycle.state.value,
                workspace_id=self.workspace_id,
                fencing_generation=self.generation,
                service_instance_id=(
                    None if self.identity is None else self.identity.service_instance_id
                ),
                unmet=tuple(self.lifecycle.readiness.unmet()),
                reason=str(refused),
                released=tuple(self.lifecycle.resources.names),
            )
        except Exception as error:  # noqa: BLE001 - every failure must clean up
            released = self.lifecycle.fail(str(error))
            self._clean_discovery()
            return StartupReport(
                ready=False,
                state=self.lifecycle.state.value,
                workspace_id=self.workspace_id,
                fencing_generation=self.generation,
                service_instance_id=(
                    None if self.identity is None else self.identity.service_instance_id
                ),
                unmet=tuple(self.lifecycle.readiness.unmet()),
                reason=str(error),
                released=tuple(released),
            )

    def _start(
        self, *, serve: Callable[[ServiceRunner], None] | None = None
    ) -> StartupReport:
        settings = self.settings

        # 1. Compatibility first, before anything is acquired, so a refusal has
        #    nothing to unwind.
        snapshot = read_manifest_snapshot(
            self.layout,
            expected_digest=settings.expected_manifest_digest,
            required_absent_path=settings.required_absent_manifest,
        )
        manifest = snapshot.manifest
        self.workspace_authorization = manifest_authorization(
            self.layout.root, snapshot.digest
        )
        self.workspace_id = manifest.workspace_id
        self.workspace_format_ordinal = manifest.compatibility.workspace_format_version
        compatibility = evaluate_compatibility(manifest, settings.core_version)
        refuse_incompatible_workspace(compatibility)

        # 2. Filesystem qualification, also before acquisition.
        qualification = qualify_filesystem(
            self.layout.root, probe_locking=settings.probe_filesystem
        )
        if not qualification.writable:
            raise RuntimeError(f"filesystem refused: {qualification.reason}")

        self.installation.create(manifest.workspace_id)
        installation_identity = InstallationIdentity.load_or_create(
            self.installation.runtime_for(manifest.workspace_id)
        )
        self.identity = ServiceInstanceIdentity.create(
            installation_identity, SystemProcessEvidence()
        )

        # 3. The lifetime storage lock, before the connection.
        storage_lock = create_lock(
            self.layout.locks_path / "storage.lock",
            LockRole.LIFETIME_STORAGE,
            {"service_instance_id": self.identity.service_instance_id},
        )
        if not storage_lock.acquire():
            raise RuntimeError("another service holds the lifetime storage lock")
        self.lifecycle.resources.push("lifetime_storage_lock", storage_lock.release)

        # 4. The sole exclusive SQLite connection, after the lock.
        connection = open_database(self.layout.database_path, OpenMode.SERVICE_OWNED)
        self.connection = connection
        self.lifecycle.resources.push("exclusive_connection", connection.close)

        # 5. Migrations, then the generation, then recovery.
        state = read_workspace_state(connection)
        if state is None:
            raise RuntimeError(
                "workspace has no ownership substrate; migrate it before serving"
            )

        lease = acquire_lease(
            connection,
            self.identity,
            clock=self.clock,
            workspace_id=manifest.workspace_id,
            holds_storage_lock=storage_lock.held,
            lock_mechanism=("flock" if os.name != "nt" else "msvcrt"),
            endpoint=settings.endpoint,
        )
        self.generation = lease.fencing_generation
        self._lease_renewed_at = lease.heartbeat_monotonic
        self.lifecycle.resources.push("workspace_lease", self._release_lease)

        pending = [
            migration
            for migration in load_migrations()
            if migration.version not in applied_migrations(connection)
        ]
        if pending:
            self.lifecycle.transition_to(ServiceState.MIGRATING)
            # Never in place without a way back: a verified copy of the workspace as
            # it is, taken through this connection, or no migration and no start.
            back_up_before_migrating(
                connection, self.installation, workspace_id=manifest.workspace_id
            )
            apply_pending_migrations(
                connection,
                mode=OpenMode.SERVICE_OWNED,
                service_instance_id=self.identity.service_instance_id,
                fencing_generation=lease.fencing_generation,
                workspace_id=manifest.workspace_id,
            )

        self.lifecycle.transition_to(ServiceState.RECOVERING)
        open_guard(
            connection,
            self.identity,
            clock=self.clock,
            workspace_id=manifest.workspace_id,
            fencing_generation=lease.fencing_generation,
        )
        self.lifecycle.resources.push("mutation_guard", lambda: close_guard(connection))
        recovered = self._recover(connection)
        record_open_event(
            connection,
            open_mode=OpenMode.SERVICE_OWNED,
            service_instance_id=self.identity.service_instance_id,
            fencing_generation=lease.fencing_generation,
        )

        # 6. Every readiness precondition, evaluated at this instance.
        requirements = self._evaluate_readiness(
            connection,
            compatible_manifest=compatibility.writable,
            qualified_filesystem=qualification.writable,
            holds_lock=storage_lock.held,
            recovered=recovered,
        )
        self.lifecycle.publish_readiness(requirements)

        # 7. The endpoint starts before anything advertises that it exists.
        #
        # Ordering, not decoration. Publishing first left two failures: a discovery
        # race where a launcher connected to an endpoint that was not listening yet,
        # and -- when the endpoint failed to start at all -- a ready descriptor for a
        # process that then exited. A failure here raises before publication, so the
        # `except` in `start()` unwinds the resource stack and no descriptor is ever
        # written.
        if serve is not None:
            self._start_transport(serve)

        # 8. Readiness is advertised last.
        #
        # Nothing is advertised when this instance has no endpoint to advertise.
        # `endpoint_uri` is a dialable address, and an in-process runner has none
        # to give: the descriptor's whole purpose is to tell another process where
        # to connect, so publishing one that names nowhere would be advertising a
        # service no reader can reach. The same condition already governs the
        # discovery probe, and it is the same descriptor.
        descriptor = self._endpoint_descriptor(
            self._observed_at(), ready=self.lifecycle.advertises_writable
        )
        if descriptor is not None:
            publish(self.installation.runtime_for(manifest.workspace_id), descriptor)
            self.lifecycle.resources.push("discovery_descriptor", self._clean_discovery)

        return StartupReport(
            ready=True,
            state=self.lifecycle.state.value,
            workspace_id=manifest.workspace_id,
            fencing_generation=lease.fencing_generation,
            service_instance_id=self.identity.service_instance_id,
            unmet=(),
            reason="writable readiness published",
        )

    def _start_transport(self, serve: Callable[[ServiceRunner], None]) -> None:
        """Run the transport hook without publishing its raw failure diagnostics."""
        failed = False
        try:
            serve(self)
        except Exception as exc:  # noqa: BLE001 - the public report is structural only
            import sys as _s
            print(f"TRANSPORT_START_ERROR: {type(exc).__name__}: {exc}", file=_s.stderr)
            failed = True
        if failed:
            raise RuntimeError("local service transport start failed")

    def _observed_at(self) -> str:
        return self.clock.wall_time().astimezone(UTC).isoformat().replace("+00:00", "Z")

    def _endpoint_descriptor(
        self, published_at: str, *, ready: bool
    ) -> ServiceEndpointDescriptor | None:
        """This instance as the public descriptor, or None with nothing to advertise.

        One construction, two consumers: the document `publish()` writes and the
        descriptor the `service.discover` probe answers with are the same value
        built from the same facts. Building it twice is how a reader of the file
        and a caller of the probe end up being told two different things about one
        service.

        `ready` is passed in rather than read here. It is live state that a
        concurrent drain or stop moves, so a caller that also reports it -- the
        probe does, as its own `status` -- must read it once and hand the same
        value to both, or a single probe can answer `pass` beside a descriptor
        that says `ready: false`.

        None when any fact is still missing, and in particular when no endpoint was
        configured -- see the publication step for why that is a refusal to
        advertise rather than a placeholder.
        """
        if (
            self.identity is None
            or self.workspace_id is None
            or self.workspace_format_ordinal is None
            or self.generation is None
            or self.settings.endpoint is None
        ):
            return None
        return ServiceEndpointDescriptor(
            descriptor_version=API_VERSION,
            workspace_id=self.workspace_id,
            service_instance_id=self.identity.service_instance_id,
            installation_id=self.identity.installation_id,
            endpoint_uri=self.settings.endpoint,
            protocol_version=PROTOCOL_VERSION,
            server_version=SERVER_VERSION,
            supported_api_versions=supported_api_versions(),
            supported_workspace_versions=supported_workspace_versions(
                self.workspace_format_ordinal
            ),
            workspace_format_version=workspace_contract_version(
                self.workspace_format_ordinal
            ),
            ready=ready,
            lifecycle_state=self.lifecycle.state.value,
            fencing_generation=self.generation,
            published_at=published_at,
            process=ServiceProcessEvidence(
                pid=self.identity.process.pid,
                start_time=self.identity.process.start_time,
                boot_id=self.identity.process.boot_id,
            ),
        )

    def probe_facts(self) -> ServiceFacts:
        """Project this live instance into the accepted public probe snapshot."""
        observed_at = self._observed_at()
        ready = self.lifecycle.advertises_writable
        descriptor = self._endpoint_descriptor(observed_at, ready=ready)
        status = "pass" if ready else "fail"
        return ServiceFacts(
            observed_at=observed_at,
            health_status="fail"
            if self.lifecycle.state is ServiceState.FAILED
            else "pass",
            readiness_status=status,
            discovery_status="pass" if descriptor is not None else "fail",
            descriptor=descriptor,
        )

    def _evaluate_readiness(
        self,
        connection: sqlite3.Connection,
        *,
        compatible_manifest: bool,
        qualified_filesystem: bool,
        holds_lock: bool,
        recovered: bool,
    ) -> ReadinessRequirements:
        assert self.identity is not None
        assert self.workspace_id is not None
        assert self.generation is not None

        try:
            assert_current_authority(
                connection, self.identity, self.workspace_id, self.generation
            )
            lease_current = True
        except Exception:  # noqa: BLE001 - a refusal is a readiness fact
            lease_current = False

        checksums_match = all(
            migration.checksum == applied_migrations(connection).get(migration.version)
            for migration in load_migrations()
        )

        # Two oracles, judged separately so a refusal can name which one failed.
        # They share the one readiness precondition, because a fingerprint match
        # implies intact guards; the guard check exists to name the missing guard
        # trigger rather than to add an independent refusal.
        schema_oracle_failure = ""
        try:
            assert_guards_intact(connection)
        except Exception as failure:  # noqa: BLE001 - a refusal is a readiness fact
            schema_oracle_failure = f"mutation guards: {failure}"
        try:
            # The expectation comes from the frozen migration artifacts, never from
            # the database being judged.
            verify_fingerprint(connection, canonical_schema_fingerprint())
        except Exception as failure:  # noqa: BLE001 - a refusal is a readiness fact
            detail = f"schema fingerprint: {failure}"
            schema_oracle_failure = (
                f"{schema_oracle_failure}; {detail}" if schema_oracle_failure else detail
            )
        fingerprint_ok = not schema_oracle_failure

        return ReadinessRequirements(
            compatible_manifest=compatible_manifest,
            qualified_filesystem=qualified_filesystem,
            holds_lifetime_storage_lock=holds_lock,
            sole_exclusive_connection=self.connection is connection,
            exact_current_lease_tuple=lease_current,
            canonical_migration_checksums=checksums_match,
            integrity_check_passed=not integrity_check(connection),
            exact_schema_and_trigger_fingerprint=fingerprint_ok,
            schema_oracle_diagnostic=schema_oracle_failure,
            migrations_and_jobs_recovered=recovered,
        )

    def runtime_scheduler(self) -> RuntimeScheduler | None:
        """The scheduler this instance runs canonical Runs with, or `None` before startup.

        One accessor rather than a construction at each call site, because a scheduler is
        only ever this instance's: it carries the exclusive connection, this service
        identity and the generation the lease granted, and a second one built from
        anything else would be a writer this workspace has not authorised. It is composed
        with the Workflow step plan, so a Workflow Run's dependencies are respected and an
        `agent_component` Run behaves exactly as it did.

        This is the seam a caller drives execution through -- and the one recovery
        already uses, which is what makes it reachable rather than a constructor tests
        happen to know about.
        """
        if self.connection is None or self.identity is None or self.generation is None:
            return None
        if self.workspace_id is None:  # pragma: no cover - set before the connection is
            return None
        return workflow_runtime_scheduler(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.generation,
            clock=self.clock,
            completion=self.completion,
        )

    def _recover(self, connection: sqlite3.Connection) -> bool:
        """Recover interrupted migrations, runtime-bound runs and durable jobs.

        Any job left `claimed` by a previous generation is returned to `queued`: its
        claimant cannot still be running, because a new generation exists.

        **The runtime pass runs first, and the order is the safety property.** RT-109
        classifies every runtime-bound job from persisted evidence and repairs the two
        repairable states: a stale claim over a run suspended on a durable `Wait` is
        *adopted*, preserving the wait, its step and its running attempt so the wait's own
        resolution still resumes them, and an orphaned attempt is recovered through the
        bounded scheduler recovery. The blanket application sweep below cannot tell those
        apart -- it requeues every stale claim -- so running it first would fail the
        attempt a durable wait is still holding and destroy the suspension. Afterwards,
        every runtime-bound job it would have swept is either adopted at this generation
        or already recovered, so the sweep passes over them.

        **A pass that cannot read the history refuses readiness rather than continuing.**
        `RuntimeSchedulingError` is raised for evidence this build cannot classify at all,
        and serving a workspace whose runtime history could not be read would be serving
        one whose Runs may be claimed twice. `contradictory_history` is not that: it is a
        classification, reported and left alone, and it does not stop the service.
        """
        attempts = connection.execute(
            "SELECT COUNT(*) FROM omnivia_migration_attempts WHERE outcome = 'started'"
        ).fetchone()
        if attempts is not None and int(attempts[0]) > 0:
            return False

        assert self.generation is not None
        assert self.identity is not None
        assert self.workspace_id is not None

        scheduler = self.runtime_scheduler()
        assert scheduler is not None
        try:
            self.runtime_recovery = recover_runtime_startup(scheduler)
        except StorageError:
            # `RuntimeSchedulingError` is one of these, which is the whole point: a
            # runtime history this build cannot read and a storage refusal underneath it
            # are the same fact about this workspace, and both leave recovery unproven.
            return False

        # `omnivia_durable_jobs` is a guarded table, so requeuing is a fenced write
        # like any other. It ran as a bare transaction before, which worked only
        # because nothing checked: the triggers saw an open guard and the authorizer
        # that would have refused it was never installed. Routing it through
        # `fenced_transaction` also gives recovery the entry and pre-commit authority
        # checks it always should have had -- a takeover during recovery must not
        # commit under the superseded generation.
        now_us = int(self.clock.wall_time().timestamp() * 1_000_000)
        recover_stranded_application_jobs(
            connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.generation,
            now_us=now_us,
            clock=self.clock,
        )
        with fenced_transaction(
            connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.generation,
        ):
            connection.execute(
                "UPDATE omnivia_durable_jobs SET state = 'queued', "
                "claimed_by_service_instance = NULL "
                "WHERE state = 'claimed' AND COALESCE(fencing_generation, 0) < ? "
                "AND NOT EXISTS (SELECT 1 FROM omnivia_job_application_metadata m "
                "WHERE m.job_id = omnivia_durable_jobs.job_id)",
                (self.generation,),
            )

        # R151.D3: a chat job still `running` here belonged to the previous process and
        # nothing else recovers it, so its answer is uncertain -- pause its path's queue
        # (once per job, so a later restart cannot undo the person's Resume).
        with fenced_transaction(
            connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.generation,
        ):
            pause_queues_after_uncertain_answers(
                connection, workspace_id=self.workspace_id, now_us=now_us
            )
            # R151.D7: the staging expiry backstop, workspace-wide (StageAttachment
            # also sweeps its own actor lazily). Accounting only.
            expire_abandoned_stages(
                connection, workspace_id=self.workspace_id, now_us=now_us
            )

        # Engineering source invalidation (migration 0054): a stream left mid-event
        # or simply behind when the previous instance stopped resumes from its own
        # durable watermark, exactly as the job sweep above resumes from durable
        # job state. Best-effort and never a readiness precondition -- `current_safe`
        # proves every version directly on each read and never consults this
        # worker's output, so catching up slowly costs staleness of the
        # `diagnostic`-mode assessment history, never correctness.
        try:
            # Bounded over *raw* stream rows scanned, exactly as
            # `drain_pending_invalidation`'s own per-tick page is
            # (`engineering_invalidation.select_pending_streams`): `pending_streams`'
            # own lagging predicate is residual against the streams table's only
            # applicable index, so using it here would let a caught-up workspace's
            # stream count -- not `TICK_STREAM_LIMIT` -- decide how many rows this
            # one-shot pass reads. A workspace with more lagging streams than
            # `TICK_STREAM_LIMIT` leaves the rest to converge over subsequent ticks
            # rather than making startup itself unbounded. Unlike the tick's own
            # page, this one-shot pass needs no fairness cursor -- there is no "next
            # startup" for one to carry state into -- so the returned cursor is
            # discarded.
            streams, _next_cursor = engineering_invalidation.select_pending_streams(
                connection,
                workspace_id=self.workspace_id,
                limit=engineering_invalidation.TICK_STREAM_LIMIT,
                after=None,
            )
            for stream_id in streams:
                engineering_invalidation.drain_invalidation(
                    connection,
                    self.identity,
                    workspace_id=self.workspace_id,
                    stream_id=stream_id,
                    fencing_generation=self.generation,
                    now_us=now_us,
                )
        except Exception:  # noqa: BLE001 - best-effort catch-up, not a readiness gate
            import sys as _s

            print(_DIAG_INVALIDATION_STARTUP_FAILED, file=_s.stderr)
        return True

    # --- keeping the lease current -------------------------------------------

    def renew_lease_if_due(self, *, gate_already_held: bool = False) -> bool:
        """Renew this instance's lease when the interval has elapsed.

        Returns whether a heartbeat was written, so a caller sees the difference
        between "not due yet" and "renewed" without reading the lease back.

        **Called from the main service wait loop, and that is a constraint rather
        than a convenience.** SQLite has one owning thread, the exclusive connection
        was opened on the main thread, and a lease is not authority that may be held
        through a second writable connection -- so renewal is a method the loop
        drives on that same thread, not a timer with a connection of its own.

        **Fails closed by raising, and distinguishes the two ways it can fail.**
        `LeaseHeld` is positive evidence that another instance now owns this
        workspace, so it stops the run at once with no margin spent on it. Anything
        else -- contention on the shared connection above all -- is tolerated until
        `LEASE_RENEWAL_DEADLINE_SECONDS`, past which this instance can no longer show
        its lease is current and must stop serving. Both are under the TTL.

        ``gate_already_held`` is reserved for bounded service work invoked by
        ``LocalSocketServer`` while it already holds this runner's gate on the same
        owning thread. It skips only the duplicate lock acquisition; every deadline,
        identity and heartbeat check below remains identical.
        """
        assert self.connection is not None
        assert self.identity is not None
        assert self._lease_renewed_at is not None

        now = self.clock.monotonic()
        age = now - self._lease_renewed_at
        if age < LEASE_RENEWAL_INTERVAL_SECONDS:
            return False
        deadline = self._lease_renewed_at + LEASE_RENEWAL_DEADLINE_SECONDS
        remaining = deadline - now
        if remaining <= 0:
            raise RuntimeError("the lease renewal deadline has passed")
        acquired = gate_already_held
        if not acquired and not self.sqlite_gate.acquire(timeout=max(remaining, 0)):
            raise RuntimeError(
                "could not acquire the sqlite gate before the lease renewal deadline"
            )
        try:
            if self.clock.monotonic() >= deadline:
                raise RuntimeError("the lease renewal deadline has passed")
            heartbeat_missed_deadline = False
            try:
                heartbeat(self.connection, self.identity, clock=self.clock)
            except LeaseHeld:
                raise
            except Exception:  # noqa: BLE001 -- retry transient heartbeat failures
                if self.clock.monotonic() < deadline:
                    # Retry on the next 250ms tick. Read the clock again here:
                    # heartbeat itself may have consumed the remaining margin.
                    return False
                heartbeat_missed_deadline = True
            if heartbeat_missed_deadline:
                raise RuntimeError("the lease renewal deadline has passed")
            if self.clock.monotonic() >= deadline:
                raise RuntimeError("the lease renewal deadline has passed")
        finally:
            if not gate_already_held:
                self.sqlite_gate.release()
        self._lease_renewed_at = now
        return True

    def drain_pending_invalidation(self) -> None:
        """One bounded engineering-invalidation step for each of up to
        `TICK_STREAM_LIMIT` lagging streams, fairly selected.

        Called from the same main serve loop poll as `renew_lease_if_due` --
        the only scheduler seam this service has (see `main._serve_until_stopped`).
        Startup recovery (`_recover`) and the live per-record trigger
        (`EngineeringHandlers._drain_invalidation`) each drain a stream once, up
        to `DRAIN_STEP_LIMIT` bounded steps; neither runs again on its own, so a
        backlog beyond either bound would otherwise sit forever in an
        otherwise-idle service. `select_pending_streams` bounds *this* pass over
        the workspace's own stream count the same way `advance_invalidation`
        already bounds one step's own work, and carries `self._invalidation_cursor`
        forward tick to tick so a persistently failing low-sort stream occupies
        at most one page per sweep rather than crowding every later stream out
        of every tick. The tick repeats every 250ms while the service is up, so
        a backlog of any size -- in stream count or in one stream's own events
        -- eventually converges without another source write or a restart.

        Best-effort, like the other two call sites: this worker's assessment
        history is diagnostic-only bookkeeping that `current_safe` never reads
        -- it proves every version directly, from its own guarded evaluator, on
        every read -- so a failure here costs staleness of that history, never
        correctness, and is never folded into readiness. It is still surfaced
        rather than silently absorbed, so a persistent failure is diagnosable
        from the service's own output instead of only from a growing backlog --
        through a fixed, bounded diagnostic code, never a source identifier or
        raw exception text service stderr must not carry. One stream's failure
        does not block another's turn this tick; a stale fencing generation
        stops the whole pass at once, since every remaining stream would refuse
        identically and the loop's own lease check is what decides whether this
        instance keeps serving at all.

        Holds `self.sqlite_gate` for the entire selection-plus-advance pass,
        the same reentrant gate `renew_lease_if_due` serializes its own
        connection use behind -- acquired without blocking, since a tick that
        cannot get it skips cleanly rather than stalling the poll loop behind
        whichever other tenant holds it, and the cursor is left untouched for
        the next tick to retry from.
        """
        if self.connection is None or self.identity is None or self.generation is None:
            return
        if self.workspace_id is None:  # pragma: no cover - set before the connection is
            return
        import sys as _s

        # Non-blocking: `renew_lease_if_due` (the loop's other tenant of this
        # same connection) can be mid-heartbeat holding this gate, and this
        # tick is best-effort -- it skips cleanly rather than stalling the
        # poll loop behind a wait, and the next tick tries again.
        if not self.sqlite_gate.acquire(blocking=False):
            return
        try:
            now_us = int(self.clock.wall_time().timestamp() * 1_000_000)
            try:
                streams, next_cursor = engineering_invalidation.select_pending_streams(
                    self.connection,
                    workspace_id=self.workspace_id,
                    limit=engineering_invalidation.TICK_STREAM_LIMIT,
                    after=self._invalidation_cursor,
                )
            except Exception:  # noqa: BLE001 - best-effort catch-up, not a readiness gate
                print(_DIAG_INVALIDATION_SELECT_FAILED, file=_s.stderr)
                return
            self._invalidation_cursor = next_cursor
            for stream_id in streams:
                try:
                    engineering_invalidation.advance_invalidation(
                        self.connection,
                        self.identity,
                        workspace_id=self.workspace_id,
                        stream_id=stream_id,
                        fencing_generation=self.generation,
                        now_us=now_us,
                    )
                except StaleGeneration:
                    # This instance's authority is gone; every remaining stream
                    # would refuse identically, and the poll's own lease check
                    # (run just before this, every tick) is what stops serving.
                    break
                except Exception:  # noqa: BLE001 - best-effort catch-up, not a readiness gate
                    print(_DIAG_INVALIDATION_ADVANCE_FAILED, file=_s.stderr)
        finally:
            self.sqlite_gate.release()

    # --- shutdown ------------------------------------------------------------

    def _release_lease(self) -> None:
        if self.connection is None or self.identity is None:
            return
        try:
            release_lease(self.connection, self.identity, clock=self.clock)
        except Exception:  # noqa: BLE001,S110 - shutdown must not raise
            pass

    def _clean_discovery(self) -> None:
        if self.identity is None or self.workspace_id is None:
            return
        compare_and_clean(
            self.installation.runtime_for(self.workspace_id),
            self.identity.service_instance_id,
        )

    def drain(self) -> ServiceState:
        """Stop admitting new mutations while completing in-flight work."""
        return self.lifecycle.transition_to(ServiceState.DRAINING)

    def stop(self) -> StartupReport:
        """Release everything in reverse acquisition order.

        A blocked release leaves resources held: `lifecycle.resources.names` is
        non-empty afterward, and the reason says `"shutdown incomplete"` rather
        than `"stopped"` so a caller does not believe the workspace was let go
        of while a resource beneath the blocked one -- the storage lock, the
        exclusive connection -- is still acquired. A later call to `stop()`
        retries the same unwind.
        """
        if self.lifecycle.state.advertises_writable:
            self.lifecycle.transition_to(ServiceState.DRAINING)
        released = self.lifecycle.stop()
        incomplete = bool(self.lifecycle.resources.names)
        return StartupReport(
            ready=False,
            state=self.lifecycle.state.value,
            workspace_id=self.workspace_id,
            fencing_generation=self.generation,
            service_instance_id=(
                None if self.identity is None else self.identity.service_instance_id
            ),
            unmet=(),
            reason="shutdown incomplete" if incomplete else "stopped",
            released=tuple(released),
        )


__all__ = [
    "LEASE_RENEWAL_DEADLINE_SECONDS",
    "LEASE_RENEWAL_INTERVAL_SECONDS",
    "ServiceRunner",
    "ServiceSettings",
    "StartupReport",
]
