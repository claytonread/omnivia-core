"""Production current-permission resolver and durable dispatch audit (R151 B1 finding 2).

`authorize_dispatch` is a pure seam: it decides from a resolver and records through a
sink, and both are arguments. This module is the Core-owned pair that fills them, and
the one composition that orders them: **current permission -> durable audit -> issue
`unknown` -> commit -> return the permit.** Nothing here is wired to a route, an
adapter, a transport or a provider credential, and no activation flag exists; the
service function is default-off simply because nothing calls it.

**The resolver re-proves, every call.** `ProductionPermissionResolver.resolve` reads
Core's own durable state afresh each time: the exact approval and the broker decision
that consumed its 0100 challenge, the challenge's own target revision, effect
fingerprint and destination binding, the intent, grant and latest policy, the run and
attempt, the absence of a 0099 lifecycle fact and of a stop, and that the intent is
still only predeclared. Nothing is reconstructed from Chat or display state, and the
facts Agent Runtime storage does not hold (process, worker, tenant, project, transport,
selected binding and destination) come from a fixed `DispatchBinding` that trusted
composition supplies -- configuration, never a caller-selected fallback. A caller's
`DispatchContext` and `AuthorizedInvocation` are compared against all of it and
widen none of it.

**Permission identity.** `decision_id` is the consumed `broker_decision_id`: the one
signed decision that opened this action. `permission_revision` is `perm-` plus a digest
over the exact proved facts (decision, approval, intent, digest, target, the challenge's
target revision and effect fingerprint, destination id and origin, binding, grant,
policy and nonce). The permit does not publish the target revision or effect
fingerprint, so the revision is what makes a substitution of either observable: change
one and the revision changes, and a re-proof inside the issue transaction then refuses.
The window is `[now, min(now + validity, approval deadline))`, never above
`MAX_PERMISSION_VALIDITY`.

**One transaction for the allow.** For an allowed record the sink opens one fenced
`runtime_writer` transaction, appends the allowed audit row (0101's triggers hold the
structural rules), re-proves the permission inside that transaction, and appends the
`unknown` issue settlement with the writer's own checks (approval, expiry, lifecycle,
open attempt, running run, no stop). Any failure rolls both back and the permit is never
built. The transaction has committed before `authorize_dispatch` returns. A second call
for the same approval, intent or broker decision finds the intent issued, so it is
refused at the resolver, and 0101 would refuse a second allowed row regardless. There is
no automatic resend: this module issues, it never dispatches.

A refusal appends only its own refusal row, in its own fenced transaction. Rows carry
bounded canonical identities and fixed reason literals -- no request body, no credential,
no destination address.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Final

from omnivia_core.contracts.v1 import (
    RUN_STATUS_RUNNING,
    ContractSemanticError,
    validate_capability_grant,
)
from omnivia_core_runtime.ownership.identity import ServiceInstanceIdentity
from omnivia_core_runtime.service.action_lifecycle import read_action_lifecycle
from omnivia_core_runtime.service.capability_gateway import (
    AuthorizedInvocation,
    _instant,
)
from omnivia_core_runtime.service.gateway_dispatch_authority import (
    AUTHENTICATED_TRANSPORTS,
    MAX_PERMISSION_VALIDITY,
    CurrentPermission,
    DispatchAuditRecord,
    DispatchContext,
    DispatchPermit,
    _safe,
    authorize_dispatch,
    canonical_https_origin,
)
from omnivia_core_runtime.storage.agent_runtime import (
    read_approval,
    read_capability_grant,
    read_effect_intent,
    read_run_policy_snapshots,
    runtime_writer,
)
from omnivia_core_runtime.storage.connection import StorageError
from omnivia_core_runtime.storage.runtime_effect_head import read_effect_head
from omnivia_core_runtime.storage.runtime_stop import read_unsettled_stop_request

#: The permission window used when composition states none. Short on purpose.
DEFAULT_PERMISSION_VALIDITY: Final = timedelta(minutes=1)

_AUDIT_TABLE: Final = "omnivia_runtime_action_dispatch_audit"
_AUDIT_COLUMNS: Final = (
    "transport_kind",
    "process_id",
    "worker_id",
    "tenant_id",
    "project_id",
    "run_id",
    "attempt_id",
    "capability_id",
    "binding_id",
    "approval_id",
    "effect_intent_id",
    "request_digest",
    "target_key",
    "effect_kind",
    "destination_origin",
    "decision_id",
    "permission_revision",
)


@dataclass(frozen=True, slots=True)
class DispatchBinding:
    """The facts Agent Runtime storage does not hold, fixed by trusted composition.

    Not a caller input: it is built once by whatever composes the dispatch route and
    compared with -- never filled in from -- the caller's context and invocation. The
    destination is the challenge's `destination_id` plus the one canonical HTTPS origin
    that id is dispatched to; the origin is admission of a name, not of an address.
    """

    process_id: str
    worker_id: str
    tenant_id: str
    project_id: str
    transport_kind: str
    binding_id: str
    destination_id: str
    destination_origin: str

    def __post_init__(self) -> None:
        identifiers = (
            self.process_id,
            self.worker_id,
            self.tenant_id,
            self.project_id,
            self.binding_id,
        )
        if (
            any(_safe(value) is None for value in identifiers)
            or self.transport_kind not in AUTHENTICATED_TRANSPORTS
            or canonical_https_origin(self.destination_origin) is None
            or not isinstance(self.destination_id, str)
            or not 1 <= len(self.destination_id) <= 256
            or any(character in self.destination_id for character in "\x00\n\r")
        ):
            raise ValueError(
                "a dispatch binding is bounded, canonical and authenticated"
            )


def _deny(reason: str) -> StorageError:
    """A fixed-literal refusal; `authorize_dispatch` collapses it to 'unavailable'."""
    return StorageError(reason)


class ProductionPermissionResolver:
    """`CurrentPermissionResolver` over Core-owned durable state, re-proved per call."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        *,
        workspace_id: str,
        binding: DispatchBinding,
        now: datetime,
        validity: timedelta = DEFAULT_PERMISSION_VALIDITY,
    ) -> None:
        self.connection = connection
        self.workspace_id = workspace_id
        self.binding = binding
        self.now = now
        self.validity = validity

    def resolve(
        self, context: DispatchContext, invocation: AuthorizedInvocation
    ) -> CurrentPermission:
        now = self.now
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise _deny("the Core clock instant is not an absolute instant")
        if not timedelta(0) < self.validity <= MAX_PERMISSION_VALIDITY:
            raise _deny("the permission validity is not short and positive")
        binding = self.binding
        if (
            context.process_id,
            context.worker_id,
            context.tenant_id,
            context.project_id,
            context.transport_kind,
            context.destination,
            invocation.binding_id,
        ) != (
            binding.process_id,
            binding.worker_id,
            binding.tenant_id,
            binding.project_id,
            binding.transport_kind,
            binding.destination_origin,
            binding.binding_id,
        ):
            raise _deny("the call is not for the configured dispatch binding")
        if (
            invocation.workspace_id != self.workspace_id
            or context.run_id != invocation.run_id
        ):
            raise _deny("the call names another workspace or run")

        connection, workspace_id = self.connection, self.workspace_id
        approval = read_approval(
            connection, workspace_id=workspace_id, approval_id=invocation.approval_id
        )
        if (
            approval is None
            or approval.decision != "approved"
            or approval.broker_decision_id is None
            or approval.run_id != invocation.run_id
            or (approval.effect_intent_id, approval.request_digest, approval.target_key)
            != (
                invocation.effect_intent_id,
                invocation.request_digest,
                invocation.target_key,
            )
        ):
            raise _deny("the approval is not an approved binding of this exact action")
        deadline = _instant(approval.expires_at)
        if deadline is None or now >= deadline:
            raise _deny("the approval has expired")

        intent = read_effect_intent(
            connection,
            workspace_id=workspace_id,
            effect_intent_id=invocation.effect_intent_id,
        )
        if intent is None or (
            intent.run_id,
            intent.attempt_id,
            intent.capability_id,
            intent.capability_grant_id,
            intent.effect_kind,
            intent.idempotency_key,
            intent.request_digest,
            intent.target_key,
        ) != (
            invocation.run_id,
            context.attempt_id,
            invocation.capability_id,
            invocation.capability_grant_id,
            invocation.effect_kind,
            invocation.idempotency_key,
            invocation.request_digest,
            invocation.target_key,
        ):
            raise _deny("the declared intent is not this exact action")

        review = connection.execute(
            "SELECT c.effect_intent_id, c.request_digest, c.target_key, "
            "c.target_revision, c.effect_fingerprint, c.run_id, c.attempt_id, "
            "c.destination_id, c.nonce, k.broker_decision_id, k.decision, "
            "k.effect_intent_id, k.nonce "
            "FROM omnivia_runtime_action_review_challenges c "
            "JOIN omnivia_runtime_action_review_consumptions k "
            "ON k.workspace_id = c.workspace_id AND k.approval_id = c.approval_id "
            "WHERE c.workspace_id = ? AND c.approval_id = ?",
            (workspace_id, invocation.approval_id),
        ).fetchone()
        if review is None:
            raise _deny("the approval has no consumed review challenge")
        (
            challenge_intent,
            challenge_digest,
            challenge_target,
            target_revision,
            effect_fingerprint,
            challenge_run,
            challenge_attempt,
            destination_id,
            nonce,
            decision_id,
            consumed_decision,
            consumed_intent,
            consumed_nonce,
        ) = review
        if (
            (challenge_intent, challenge_digest, challenge_target)
            != (
                invocation.effect_intent_id,
                invocation.request_digest,
                invocation.target_key,
            )
            or (challenge_run, challenge_attempt)
            != (invocation.run_id, context.attempt_id)
            or decision_id != approval.broker_decision_id
            or consumed_decision != "approved"
            or consumed_intent != invocation.effect_intent_id
            or consumed_nonce != nonce
            or not target_revision
            or not effect_fingerprint
            or destination_id != binding.destination_id
        ):
            raise _deny(
                "the consumed review is not for this exact action and destination"
            )
        if (
            connection.execute(
                "SELECT 1 FROM omnivia_runtime_approval_broker_decisions "
                "WHERE workspace_id = ? AND approval_id = ? AND broker_decision_id = ?",
                (workspace_id, invocation.approval_id, decision_id),
            ).fetchone()
            is None
        ):
            raise _deny("the broker decision row is missing")

        if (
            read_action_lifecycle(
                connection,
                workspace_id=workspace_id,
                approval_id=invocation.approval_id,
            )
            is not None
        ):
            raise _deny("the action has a lifecycle fact")
        head = read_effect_head(
            connection,
            workspace_id=workspace_id,
            effect_intent_id=intent.effect_intent_id,
        )
        if head.effect_settlement_id is not None or head.outcome is not None:
            raise _deny("the effect is not still predeclared and unissued")
        if (
            connection.execute(
                "SELECT 1 FROM omnivia_runtime_attempt_outcomes "
                "WHERE workspace_id = ? AND attempt_id = ?",
                (workspace_id, intent.attempt_id),
            ).fetchone()
            is not None
        ):
            raise _deny("the attempt is closed")
        status = connection.execute(
            "SELECT run_status FROM omnivia_runtime_events "
            "WHERE workspace_id = ? AND run_id = ? ORDER BY sequence DESC LIMIT 1",
            (workspace_id, intent.run_id),
        ).fetchone()
        if status is None or status[0] != RUN_STATUS_RUNNING:
            raise _deny("the run is not running")
        if (
            read_unsettled_stop_request(
                connection, workspace_id=workspace_id, run_id=intent.run_id
            )
            is not None
        ):
            raise _deny("the run has an unsettled stop request")

        stored_grant = read_capability_grant(
            connection,
            workspace_id=workspace_id,
            capability_grant_id=invocation.capability_grant_id,
        )
        policies = read_run_policy_snapshots(
            connection, workspace_id=workspace_id, run_id=invocation.run_id
        )
        if stored_grant is None or not policies:
            raise _deny("the capability grant or its policy is not stored")
        grant, policy = stored_grant.grant, policies[-1].snapshot
        try:
            validate_capability_grant(
                grant,
                run_id=invocation.run_id,
                workspace_id=workspace_id,
                policy=policy,
            )
        except ContractSemanticError:
            raise _deny("the grant is not backed by the run's current policy") from None
        granted_at, grant_expiry = (
            _instant(grant.granted_at),
            _instant(grant.expires_at),
        )
        if (
            (grant.capability_id, grant.policy_snapshot_id)
            != (invocation.capability_id, invocation.policy_snapshot_id)
            or policy.policy_snapshot_id != invocation.policy_snapshot_id
            or granted_at is None
            or now < granted_at
            or (
                grant.expires_at is not None
                and (grant_expiry is None or now >= grant_expiry)
            )
        ):
            raise _deny(
                "the grant or policy is not the invocation's, current and in window"
            )

        revision = (
            "perm-"
            + sha256(
                "\x1f".join(
                    (
                        str(decision_id),
                        invocation.approval_id,
                        invocation.effect_intent_id,
                        invocation.request_digest,
                        invocation.target_key,
                        str(target_revision),
                        str(effect_fingerprint),
                        str(destination_id),
                        binding.destination_origin,
                        binding.binding_id,
                        invocation.capability_grant_id,
                        invocation.policy_snapshot_id,
                        str(nonce),
                    )
                ).encode()
            ).hexdigest()[:48]
        )
        return CurrentPermission(
            decision_id=str(decision_id),
            permission_revision=revision,
            process_id=binding.process_id,
            worker_id=binding.worker_id,
            tenant_id=binding.tenant_id,
            project_id=binding.project_id,
            run_id=invocation.run_id,
            attempt_id=context.attempt_id,
            transport_kind=binding.transport_kind,
            destination_origin=binding.destination_origin,
            capability_id=invocation.capability_id,
            capability_grant_id=invocation.capability_grant_id,
            policy_snapshot_id=invocation.policy_snapshot_id,
            binding_id=binding.binding_id,
            approval_id=invocation.approval_id,
            effect_intent_id=invocation.effect_intent_id,
            request_digest=invocation.request_digest,
            target_key=invocation.target_key,
            effect_kind=invocation.effect_kind,
            not_before=now.astimezone(UTC).isoformat(),
            not_after=min(now + self.validity, deadline).astimezone(UTC).isoformat(),
            allowed=True,
            revoked=False,
        )


class DurableDispatchAuditSink:
    """`DispatchAuditSink` that makes each decision durable before it is acted on.

    One instance serves one `authorize_dispatch` call: it carries that call's audit
    event id, Core clock instant and issue identifiers, which the protocol's single
    `record(entry)` has no room for. A refusal is appended alone. An allow is appended
    together with the `unknown` issue settlement in one transaction, behind a fresh
    re-proof; either both commit or neither does.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        identity: ServiceInstanceIdentity,
        *,
        workspace_id: str,
        fencing_generation: int,
        audit_event_id: str,
        now: datetime,
        issue_settlement_id: str,
        issue_audit_ref: str,
        resolver: ProductionPermissionResolver,
        context: DispatchContext,
        invocation: AuthorizedInvocation,
    ) -> None:
        self.connection = connection
        self.identity = identity
        self.workspace_id = workspace_id
        self.fencing_generation = fencing_generation
        self.audit_event_id = audit_event_id
        self.now = now
        self.issue_settlement_id = issue_settlement_id
        self.issue_audit_ref = issue_audit_ref
        self.resolver = resolver
        self.context = context
        self.invocation = invocation

    def record(self, entry: DispatchAuditRecord) -> None:
        if type(entry) is not DispatchAuditRecord:
            raise StorageError("a dispatch audit entry has the exact typed shape")
        if not isinstance(self.now, datetime) or self.now.tzinfo is None:
            raise StorageError(
                "a dispatch audit is stamped with an absolute Core instant"
            )
        if self.connection.in_transaction:
            raise StorageError(
                "a dispatch decision is recorded in its own transaction; commit the "
                "caller's transaction first"
            )
        recorded_at_us = int(self.now.timestamp() * 1_000_000)
        with runtime_writer(
            self.connection,
            self.identity,
            workspace_id=self.workspace_id,
            fencing_generation=self.fencing_generation,
        ) as writer:
            self.connection.execute(
                f"INSERT INTO {_AUDIT_TABLE} (workspace_id, audit_event_id, allowed, "
                "reason, "
                + ", ".join(_AUDIT_COLUMNS)
                + ", recorded_at_us) VALUES (?, ?, ?, ?"
                + ", ?" * len(_AUDIT_COLUMNS)
                + ", ?)",
                (
                    self.workspace_id,
                    self.audit_event_id,
                    1 if entry.allowed else 0,
                    entry.reason,
                    *(getattr(entry, name) for name in _AUDIT_COLUMNS),
                    recorded_at_us,
                ),
            )
            if not entry.allowed:
                return
            # The allow was decided before this transaction began. Prove it again
            # under the write lock, so nothing that landed in between is issued over.
            proof = self.resolver.resolve(self.context, self.invocation)
            if (proof.decision_id, proof.permission_revision) != (
                entry.decision_id,
                entry.permission_revision,
            ):
                raise StorageError("the permission changed before it could be issued")
            writer._issue_effect(
                effect_intent_id=self.invocation.effect_intent_id,
                effect_settlement_id=self.issue_settlement_id,
                issued_at_us=recorded_at_us,
                audit_ref=self.issue_audit_ref,
            )


def authorize_governed_action_dispatch(
    connection: sqlite3.Connection,
    identity: ServiceInstanceIdentity,
    *,
    workspace_id: str,
    fencing_generation: int,
    binding: DispatchBinding,
    invocation: AuthorizedInvocation,
    context: DispatchContext,
    now: datetime,
    audit_event_id: str,
    issue_settlement_id: str,
    issue_audit_ref: str,
    validity: timedelta = DEFAULT_PERMISSION_VALIDITY,
) -> DispatchPermit:
    """Permit one governed action's dispatch, or refuse -- default-off, unwired.

    Returns the existing `DispatchPermit` only after the allowed audit and the `unknown`
    issue settlement have committed together. Raises `GatewayDispatchRefusal` otherwise,
    after appending a refusal row where the call got far enough to name one. It calls no
    adapter and no network and holds no credential; the permit is a statement that
    acting is currently permitted, and whoever acts on it owns what happens next.
    """
    resolver = ProductionPermissionResolver(
        connection,
        workspace_id=workspace_id,
        binding=binding,
        now=now,
        validity=validity,
    )
    sink = DurableDispatchAuditSink(
        connection,
        identity,
        workspace_id=workspace_id,
        fencing_generation=fencing_generation,
        audit_event_id=audit_event_id,
        now=now,
        issue_settlement_id=issue_settlement_id,
        issue_audit_ref=issue_audit_ref,
        resolver=resolver,
        context=context,
        invocation=invocation,
    )
    return authorize_dispatch(
        invocation,
        context=context,
        permission_resolver=resolver,
        audit_sink=sink,
        now=now,
    )


__all__ = [
    "DEFAULT_PERMISSION_VALIDITY",
    "DispatchBinding",
    "DurableDispatchAuditSink",
    "ProductionPermissionResolver",
    "authorize_governed_action_dispatch",
]
