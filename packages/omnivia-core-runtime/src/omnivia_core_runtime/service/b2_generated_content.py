"""B2 generated-content accounting at the local persistence boundary.

The caller supplies canonical UTF-8 bytes while holding the same fenced transaction that
would persist the text delta or tool arguments. When a B2 dispatch window exists, this
module records one stable observation before allowing the raw content write. Excess bytes
are represented only by digest and counts; ordinary observed-only Chat returns ``None`` and
keeps its existing behavior.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from typing import Final

from omnivia_core_runtime.execution.profile import derive_id
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.storage import b2_generated_content, b2_run_dispatch

__all__ = [
    "CONTENT_KIND_TEXT_DELTA",
    "CONTENT_KIND_TOOL_ARGUMENTS",
    "B2GeneratedContentConflict",
    "B2GeneratedContentDecision",
    "B2GeneratedContentLimitReached",
    "observe_generated_content_if_active",
    "require_generated_content_replay_if_active",
    "text_delta_source_id",
    "tool_arguments_source_id",
]

CONTENT_KIND_TEXT_DELTA: Final = "text_delta"
CONTENT_KIND_TOOL_ARGUMENTS: Final = "tool_arguments"
_CONTENT_KINDS: Final = frozenset(
    {CONTENT_KIND_TEXT_DELTA, CONTENT_KIND_TOOL_ARGUMENTS}
)
_OUTCOME_ADMITTED: Final = "admitted"
_OUTCOME_LIMIT_REFUSED: Final = "limit_refused"


class B2GeneratedContentConflict(ValueError):
    """A B2 content source or dispatch identity conflicts with durable state."""


class B2GeneratedContentLimitReached(ValueError):
    """The raw content was observed but refused at B2's local byte boundary."""


@dataclass(frozen=True, slots=True)
class B2GeneratedContentDecision:
    observation: b2_generated_content.GeneratedContentObservation
    newly_observed: bool

    @property
    def allowed(self) -> bool:
        return self.observation.outcome == _OUTCOME_ADMITTED


def text_delta_source_id(
    *,
    workflow_run_id: str,
    generation_attempt_id: str,
    invocation_id: str,
    transport_attempt_id: str,
    provider_ordinal: int,
    provider_event_id: str | None,
) -> str:
    """The stable producer identity for one provider text event."""
    return derive_id(
        "b2-generated-text-v1",
        workflow_run_id,
        generation_attempt_id,
        invocation_id,
        transport_attempt_id,
        str(provider_ordinal),
        provider_event_id or "",
    )


def tool_arguments_source_id(
    *, workflow_run_id: str, generation_attempt_id: str, tool_call_id: str
) -> str:
    """The stable producer identity for one canonical tool-argument object."""
    return derive_id(
        "b2-generated-tool-arguments-v1",
        workflow_run_id,
        generation_attempt_id,
        tool_call_id,
    )


def _require_active_dispatch_identity(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    workflow_run_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
) -> bool:
    window = b2_run_dispatch.read_run_dispatch_window(
        connection,
        workspace_id=workspace_id,
        workflow_run_id=workflow_run_id,
    )
    if window is None:
        return False
    expected_policy_digest = f"sha256:{B2_PILOT_V1.digest()}"
    if (
        window.generation_job_id != generation_job_id
        or window.policy_digest != expected_policy_digest
    ):
        raise B2GeneratedContentConflict(
            "generated content does not match the Run's B2 dispatch identity"
        )
    attempt = b2_run_dispatch.read_run_dispatch_attempt(
        connection,
        workspace_id=workspace_id,
        generation_attempt_id=generation_attempt_id,
    )
    if (
        attempt is None
        or attempt.workflow_run_id != workflow_run_id
        or attempt.generation_job_id != generation_job_id
    ):
        raise B2GeneratedContentConflict(
            "generated content does not belong to a B2-reserved attempt"
        )
    return True


def _require_matching_observation(
    observation: b2_generated_content.GeneratedContentObservation,
    *,
    source_id: str,
    workflow_run_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    content_kind: str,
    content_digest: str,
    observed_bytes: int,
) -> None:
    if (
        observation.workflow_run_id != workflow_run_id
        or observation.generation_job_id != generation_job_id
        or observation.generation_attempt_id != generation_attempt_id
        or observation.content_kind != content_kind
        or observation.content_digest != content_digest
        or observation.observed_bytes != observed_bytes
    ):
        raise B2GeneratedContentConflict(
            f"generated-content source {source_id!r} was replayed with different content"
        )


def require_generated_content_replay_if_active(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    workflow_run_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    content_kind: str,
    source_id: str,
    content: bytes,
) -> B2GeneratedContentDecision | None:
    """Require an admitted observation for raw content that is already durable.

    The check is read-only: an active B2 replay with a missing observation is torn
    state and fails closed instead of retroactively granting content authority.
    """
    if content_kind not in _CONTENT_KINDS:
        raise ValueError(f"unsupported B2 generated-content kind {content_kind!r}")
    if not isinstance(content, bytes) or not content:
        raise ValueError("B2 generated content must be non-empty canonical bytes")
    if not _require_active_dispatch_identity(
        connection,
        workspace_id=workspace_id,
        workflow_run_id=workflow_run_id,
        generation_job_id=generation_job_id,
        generation_attempt_id=generation_attempt_id,
    ):
        return None
    content_digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
    existing = b2_generated_content.read_generated_content_observation(
        connection, workspace_id=workspace_id, source_id=source_id
    )
    if existing is None:
        raise B2GeneratedContentConflict(
            f"durable generated content {source_id!r} has no B2 accounting observation"
        )
    _require_matching_observation(
        existing,
        source_id=source_id,
        workflow_run_id=workflow_run_id,
        generation_job_id=generation_job_id,
        generation_attempt_id=generation_attempt_id,
        content_kind=content_kind,
        content_digest=content_digest,
        observed_bytes=len(content),
    )
    if existing.outcome != _OUTCOME_ADMITTED:
        raise B2GeneratedContentConflict(
            f"durable generated content {source_id!r} was not admitted by B2 accounting"
        )
    return B2GeneratedContentDecision(existing, False)


def observe_generated_content_if_active(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    workflow_run_id: str,
    generation_job_id: str,
    generation_attempt_id: str,
    content_kind: str,
    source_id: str,
    content: bytes,
    observed_at_us: int,
) -> B2GeneratedContentDecision | None:
    """Account canonical content in the caller's open fenced transaction.

    ``None`` means no B2 window exists for this Run. A refused decision is committed by
    the caller without writing the raw content, then surfaced as
    :class:`B2GeneratedContentLimitReached` after the transaction closes.
    """
    if content_kind not in _CONTENT_KINDS:
        raise ValueError(f"unsupported B2 generated-content kind {content_kind!r}")
    if not isinstance(content, bytes) or not content:
        raise ValueError("B2 generated content must be non-empty canonical bytes")
    if (
        not isinstance(observed_at_us, int)
        or isinstance(observed_at_us, bool)
        or observed_at_us <= 0
    ):
        raise ValueError("observed_at_us must be a positive integer")

    if not _require_active_dispatch_identity(
        connection,
        workspace_id=workspace_id,
        workflow_run_id=workflow_run_id,
        generation_job_id=generation_job_id,
        generation_attempt_id=generation_attempt_id,
    ):
        return None

    content_digest = f"sha256:{hashlib.sha256(content).hexdigest()}"
    existing = b2_generated_content.read_generated_content_observation(
        connection, workspace_id=workspace_id, source_id=source_id
    )
    if existing is not None:
        _require_matching_observation(
            existing,
            source_id=source_id,
            workflow_run_id=workflow_run_id,
            generation_job_id=generation_job_id,
            generation_attempt_id=generation_attempt_id,
            content_kind=content_kind,
            content_digest=content_digest,
            observed_bytes=len(content),
        )
        return B2GeneratedContentDecision(existing, False)

    admitted_total = b2_generated_content.read_run_admitted_content_bytes(
        connection,
        workspace_id=workspace_id,
        workflow_run_id=workflow_run_id,
    )
    observed_bytes = len(content)
    proposed_total = admitted_total + observed_bytes
    allowed = proposed_total <= B2_PILOT_V1.generated_content_bytes
    admitted_bytes = observed_bytes if allowed else 0
    overshoot_bytes = max(
        proposed_total - B2_PILOT_V1.generated_content_bytes,
        0,
    )
    observation = b2_generated_content.GeneratedContentObservation(
        workspace_id=workspace_id,
        source_id=source_id,
        workflow_run_id=workflow_run_id,
        content_ordinal=b2_generated_content.count_run_content_observations(
            connection,
            workspace_id=workspace_id,
            workflow_run_id=workflow_run_id,
        )
        + 1,
        generation_job_id=generation_job_id,
        generation_attempt_id=generation_attempt_id,
        content_kind=content_kind,
        content_digest=content_digest,
        observed_bytes=observed_bytes,
        admitted_bytes=admitted_bytes,
        admitted_total_bytes=admitted_total + admitted_bytes,
        overshoot_bytes=overshoot_bytes,
        outcome=_OUTCOME_ADMITTED if allowed else _OUTCOME_LIMIT_REFUSED,
        observed_at_us=observed_at_us,
    )
    stored = b2_generated_content.transaction_local_writer(
        connection, workspace_id=workspace_id
    ).append(observation)
    return B2GeneratedContentDecision(stored, True)
