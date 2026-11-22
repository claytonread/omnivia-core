"""Disabled Core runtime worker + exact-version registry entry for the summary step."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Final

from omnivia_core.contracts.v1 import ApiError
from omnivia_core_runtime.service.runtime_scheduler import (
    RuntimeScheduler,
)
from omnivia_core_runtime.service.summary_producer_driver import (
    OUTCOME_EMPTY,
    OUTCOME_SUCCEEDED,
    dispatch_summary_claim,
)
from omnivia_core_runtime.service.workspace_summary_workflow import (
    WORKSPACE_SUMMARY_COMPONENT_ID,
    WORKSPACE_SUMMARY_COMPONENT_VERSION,
)

SUMMARY_IMPLEMENTATION_ID: Final = WORKSPACE_SUMMARY_COMPONENT_ID
SUMMARY_IMPLEMENTATION_VERSION: Final = WORKSPACE_SUMMARY_COMPONENT_VERSION


class SummaryImplementationUnresolved(Exception):
    """The exact implementation/version is not the one this Core registry owns."""

    def __init__(self, component_id: str, version: str) -> None:
        super().__init__(
            f"no exact runtime implementation for {component_id!r} version {version!r}"
        )


class SummaryImplementationRegistry:
    """The Core-owned exact-version registry; only this one summary implementation."""

    def resolve(self, component_id: str, component_version: str) -> str:
        if (
            component_id != SUMMARY_IMPLEMENTATION_ID
            or component_version != SUMMARY_IMPLEMENTATION_VERSION
        ):
            raise SummaryImplementationUnresolved(component_id, component_version)
        return SUMMARY_IMPLEMENTATION_ID


@dataclass
class SummaryRuntimeWorker:
    """Claims one admitted step, invokes the exact implementation, settles the same step.

    Disabled by default: `enabled=False` means `run_once` claims nothing and returns
    `"disabled"`. No route, command or startup pass constructs this worker.
    """

    scheduler: RuntimeScheduler
    registry: SummaryImplementationRegistry
    blobs_root: Path
    summariser: object  # Summariser port from summary_producer_driver
    initiating_user_id: str
    reference_id: str
    title: str | None
    declared_at_us: int
    enabled: bool = False

    def run_once(self, connection: object, identity: object) -> str:
        if not self.enabled:
            return "disabled"
        claim = self.scheduler.claim_next()
        if claim is None:
            return "idle"
        self.registry.resolve(
            WORKSPACE_SUMMARY_COMPONENT_ID, WORKSPACE_SUMMARY_COMPONENT_VERSION
        )
        try:
            outcome = dispatch_summary_claim(
                connection,  # type: ignore[arg-type]
                identity,  # type: ignore[arg-type]
                claim=claim,
                blobs_root=self.blobs_root,
                summariser=self.summariser,  # type: ignore[arg-type]
                initiating_user_id=self.initiating_user_id,
                reference_id=self.reference_id,
                title=self.title,
                declared_at_us=self.declared_at_us,
            )
        except Exception:  # noqa: BLE001 - any interrupted write settles the step failed
            self.scheduler.fail(
                claim,
                failure=_failure(),
            )
            return "failed"
        if outcome.status in (OUTCOME_SUCCEEDED, OUTCOME_EMPTY):
            self.scheduler.complete(
                claim,
                result_kind="runtime_completion",
                result={"summary": outcome.status, "reference": outcome.reference_id},
            )
            return outcome.status
        self.scheduler.fail(claim, failure=_failure())
        return "failed"


def _failure() -> ApiError:
    return ApiError(
        code="internal_non_recoverable",
        message="the summary artifact write could not be settled",
        retry_class="non_retryable",
    )
