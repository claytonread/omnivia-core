"""The scheduled-run profile (owner decision A12, 7 Nov): versioned, finite, not switched on.

A scheduled run is detached background work, which the B2 pilot profile excludes (4 Nov §5:
it "does not enable ... detached background work"), so it needs its own profile (packet O5).
Core proposes and enforces it; the owner approves its ceilings before anything activates.

The ceilings, and where each number comes from:

* **Per Run: B2's pilot policy, reused whole** (`b2-pilot-v1`, pinned here by its digest): the
  300,000 ms execution window from first dispatch, 8 attempts, 262,144 bytes of generated
  content and 65,536 provider tokens (4 Nov §5).
* **Per workspace: B2's one execution slot.** At most one scheduled run unresolved at a time.
* **Owner inputs, with no recorded measurement to propose from** (1 Nov §13: "Do not invent
  numeric limits"): how many occurrences a workspace may post in any 24 hours, and the longest
  catch-up window any schedule may use. `None` until the owner sets them. A profile with an
  input unset is incomplete, and an incomplete profile admits nothing (R151.D15: "Unsupported
  profiles are refused"). The 24 hours is :data:`DAY_US`, and the digest names it, so an
  approved digest approves that window too.

What happens at each limit is in the decision functions below, and stated in
`docs/development/2026-11-07-scheduled-run-profile-proposal.md`.

**Built, not switched on.** The dispatcher that calls :func:`admit_occurrence` is itself unwired
(slice 8), and :func:`may_dispatch_attempt` has no caller until a run driver enforces B2's
per-Run ceilings (B2 step 6).

**Approved before it activates** (A12: "Clayton approves the proposed ceilings before
activation"). An approval is a digest in :data:`APPROVED_PROFILE_DIGESTS`, and the dispatcher
refuses to be built under a profile whose digest is not there (:func:`require_approved_profile`).
The set is empty: with both owner inputs open there is no complete profile to approve, and none
is invented here to fill it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, fields
from hashlib import sha256
from typing import Final

from omnivia_core_runtime.service.b2_pilot_budget import (
    BudgetState,
    DispatchDecision,
    may_dispatch,
)
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1, PilotPolicy

SCHEDULED_RUN_PROFILE_ID: Final = "scheduled-run-v1"

#: Refusal reasons. `automation_concurrency` is 0043's own dead-letter reason, which the
#: dispatcher records for an occurrence the slot holds; the others are never stored.
REASON_PROFILE_INCOMPLETE: Final = "profile_incomplete"
REASON_CONCURRENCY: Final = "automation_concurrency"
REASON_DAILY_LIMIT: Final = "daily_limit_reached"
REASON_WINDOW_EXPIRED: Final = "window_expired"
REASON_ATTEMPTS_EXHAUSTED: Final = "attempts_exhausted"
REASON_CONTENT_EXHAUSTED: Final = "content_exhausted"

#: The trailing window `runs_per_day` counts over: 24 hours. The digest names it, so approving a
#: digest approves the window, and a different window is a different profile.
DAY_US: Final = 86_400_000_000


def _non_negative(name: str, value: object) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer, found {value!r}")


@dataclass(frozen=True, slots=True)
class ScheduledRunProfile:
    """The ceilings a scheduled run is admitted under. Every one is finite once set."""

    #: Per Run: B2's five-minute window, 8 attempts, 256 KiB of content and 65,536 tokens;
    #: and per workspace, its one execution slot.
    run: PilotPolicy = B2_PILOT_V1
    #: Owner input: occurrences the workspace may post in any trailing 24 hours.
    runs_per_day: int | None = None
    #: Owner input: the longest catch-up window any schedule may use, in milliseconds.
    catch_up_window_ms: int | None = None
    #: The profile's versioned name. The default keeps v1's digest exactly as published.
    profile_id: str = SCHEDULED_RUN_PROFILE_ID

    def __post_init__(self) -> None:
        if not isinstance(self.run, PilotPolicy):
            raise TypeError("the per-Run ceilings must be a PilotPolicy")
        if self.catch_up_window_ms is not None:
            _non_negative("catch_up_window_ms", self.catch_up_window_ms)  # 0: no catch-up
        if self.runs_per_day is not None:
            _non_negative("runs_per_day", self.runs_per_day)
            if self.runs_per_day == 0:
                raise ValueError("runs_per_day must be positive; an unset input is None")

    def open_owner_inputs(self) -> tuple[str, ...]:
        """The ceilings still waiting for the owner. Empty only for a complete profile."""
        return tuple(
            field.name
            for field in fields(self)
            if field.name not in ("run", "profile_id") and getattr(self, field.name) is None
        )

    def digest(self) -> str:
        """The profile's identity: every ceiling, the per-Run policy by its own digest, and the
        24-hour window `runs_per_day` counts over.
        """
        canonical = json.dumps(
            {
                "profileId": self.profile_id,
                "run": self.run.digest(),
                "runsPerDay": self.runs_per_day,
                "runsWindowUs": DAY_US,
                "catchUpWindowMs": self.catch_up_window_ms,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return sha256(canonical.encode("utf-8")).hexdigest()


#: The proposal, as Core publishes it: B2's numbers, and both owner inputs open.
SCHEDULED_RUN_V1: Final = ScheduledRunProfile()

#: The versioned candidate with the owner's decided values (11 Nov Q3: one occurrence per
#: rolling 24 hours, zero automatic catch-up) over B2's per-Run ceilings. Decided values are
#: not an approval: its digest is not in :data:`APPROVED_PROFILE_DIGESTS`, so nothing
#: activates under it. The deterministic summary binds it through its candidate policy.
SCHEDULED_RUN_V2: Final = ScheduledRunProfile(
    profile_id="scheduled-run-v2", runs_per_day=1, catch_up_window_ms=0
)

#: The profiles the owner has approved to activate, by digest. Empty: there is nothing complete
#: to approve while both owner inputs are open, and Core invents no value for them. An approval
#: is the owner's digest, added here as a literal in the change that records it. It is never
#: computed from a profile, which would approve whatever profile it was given.
APPROVED_PROFILE_DIGESTS: Final[frozenset[str]] = frozenset()


class ProfileNotApproved(ValueError):
    """A scheduled-run profile whose digest the owner has not approved, refused at activation."""


def require_approved_profile(profile: ScheduledRunProfile) -> None:
    """Refuse a profile whose digest is not in :data:`APPROVED_PROFILE_DIGESTS`.

    R151.D15: "Unsupported profiles are refused". The digest names every ceiling, B2's per-Run
    policy by its own digest, and the 24-hour window, so an approved digest approves exactly those.
    """
    digest = profile.digest()
    if digest not in APPROVED_PROFILE_DIGESTS:
        raise ProfileNotApproved(f"scheduled-run profile {digest} is not an approved digest")


def catch_up_us(profile: ScheduledRunProfile, declared_us: int) -> int:
    """How late a schedule's latest occurrence may still be posted: its own window, capped.

    Unset, the ceiling is zero, so nothing is caught up (and nothing is posted anyway).
    """
    return min(declared_us, (profile.catch_up_window_ms or 0) * 1000)


def admit_occurrence(
    profile: ScheduledRunProfile, *, unresolved_runs: int, posted_last_day: int
) -> str | None:
    """`None` if one due occurrence may be posted now, or the reason it may not.

    `unresolved_runs` counts the workspace's scheduled runs whose exposure has not ended;
    `posted_last_day` counts its posts in the trailing 24 hours.
    """
    _non_negative("unresolved_runs", unresolved_runs)
    _non_negative("posted_last_day", posted_last_day)
    if profile.open_owner_inputs():
        return REASON_PROFILE_INCOMPLETE
    if unresolved_runs >= profile.run.execution_slots:
        return REASON_CONCURRENCY
    assert profile.runs_per_day is not None  # complete
    if posted_last_day >= profile.runs_per_day:
        return REASON_DAILY_LIMIT
    return None


@dataclass(frozen=True, slots=True)
class RunUsage:
    """What one scheduled Run has used so far, as its run driver counts it."""

    #: Since the first dispatch (B2: the clock starts there, never at admission).
    elapsed_ms: int
    #: Attempts already dispatched, the first included.
    attempts: int
    #: Generated text and tool-call argument bytes admitted so far, all attempts.
    content_bytes: int
    budget: BudgetState

    def __post_init__(self) -> None:
        for name in ("elapsed_ms", "attempts", "content_bytes"):
            _non_negative(name, getattr(self, name))


def may_dispatch_attempt(
    profile: ScheduledRunProfile, usage: RunUsage, *, requested_tokens: int
) -> DispatchDecision:
    """Whether a scheduled Run may make its next provider dispatch, and why not.

    At a limit nothing further is dispatched; the run driver then ends the Run through its
    own stop (B2 §5: at the deadline, refuse dispatch and request cancellation; a local
    timeout does not prove the external call stopped). Tokens are B2's own arithmetic, so
    unreported usage refuses rather than reading as zero.
    """
    run = profile.run
    if profile.open_owner_inputs():
        return DispatchDecision(False, None, REASON_PROFILE_INCOMPLETE)
    if usage.elapsed_ms >= run.execution_window_ms:
        return DispatchDecision(False, None, REASON_WINDOW_EXPIRED)
    if usage.attempts >= run.generation_attempts:
        return DispatchDecision(False, None, REASON_ATTEMPTS_EXHAUSTED)
    if usage.content_bytes >= run.generated_content_bytes:
        return DispatchDecision(False, None, REASON_CONTENT_EXHAUSTED)
    return may_dispatch(run, usage.budget, requested_tokens=requested_tokens)
