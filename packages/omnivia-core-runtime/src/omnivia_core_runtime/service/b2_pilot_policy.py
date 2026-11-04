"""The B2 pilot's admission policy, as one immutable artifact (D3).

The owner's resolution selected five ceilings for a narrow isolated pilot and ruled on the
clock: the execution window starts at **first dispatch**, not at initial admission, and
initial queue time is reported separately. Those are operating choices for an experiment,
not statistically validated limits, and this module records them as data with a content
digest rather than as constants scattered through enforcement code -- admission pins the
digest, so a Run's binding can say *which* policy it was admitted under.

``provider_tokens`` is an **accounting allowance**, not a hard cap. Final usage reporting
is an after-response guard; a hard token cap needs pre-dispatch reservations and a capable
adapter, which is a qualification of the provider and not something this record can assert.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Final

#: The label the resolution suggests. The artifact's digest is its real identity; this is
#: what a human names it by, and it is deliberately not a claim that a policy existed.
B2_PILOT_POLICY_ID: Final = "b2-pilot-v1"


@dataclass(frozen=True, slots=True)
class PilotPolicy:
    """The five selected ceilings and the accounting rules they are counted under.

    Every field is a decision from the 4 November resolution. ``execution_window_ms``
    begins at first actual execution dispatch; queue time before that is excluded and
    reported separately, which is why the two clock fields exist rather than being
    assumed.
    """

    #: One deadline per Workflow Run.
    execution_window_ms: int = 300_000
    #: Initial attempt plus every retry/continuation attempt in that Run.
    generation_attempts: int = 8
    #: Aggregate UTF-8 generated text and tool-call argument content, before UI truncation.
    generated_content_bytes: int = 262_144
    #: Aggregate provider input plus output; an accounting allowance, not a hard cap.
    provider_tokens: int = 65_536
    #: Occupied execution slots for the workspace; one provider/tool call at a time.
    execution_slots: int = 1
    #: Pending root requests allowed while the slot is occupied.
    pending_requests: int = 1
    #: Initial queue time after which a pending request expires. Distinct from the
    #: execution timeout above, which it must not be confused with.
    queue_expiry_ms: int = 300_000
    #: Resolved accounting shape, stated so enforcement cannot silently choose otherwise.
    clock_starts_at_dispatch: bool = True
    queue_time_counted: bool = False

    def __post_init__(self) -> None:
        limits = {
            "execution_window_ms": self.execution_window_ms,
            "generation_attempts": self.generation_attempts,
            "generated_content_bytes": self.generated_content_bytes,
            "provider_tokens": self.provider_tokens,
            "execution_slots": self.execution_slots,
            "pending_requests": self.pending_requests,
            "queue_expiry_ms": self.queue_expiry_ms,
        }
        for name, value in limits.items():
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"pilot policy {name} must be a positive integer, found {value!r}")
        if self.clock_starts_at_dispatch is not True or self.queue_time_counted is not False:
            raise ValueError(
                "the resolved accounting shape is fixed: the clock starts at dispatch and "
                "queue time is excluded; a policy that changes either is a different policy"
            )

    def canonical_preimage(self) -> dict[str, object]:
        """The policy as it is hashed: every field, so none can change unnoticed."""
        return asdict(self)

    def digest(self) -> str:
        """The address admission pins as its effective policy digest."""
        canonical = json.dumps(
            self.canonical_preimage(), sort_keys=True, separators=(",", ":"), ensure_ascii=True
        )
        return sha256(canonical.encode("utf-8")).hexdigest()


#: The one policy this pilot admits under, until a later resolution selects another.
B2_PILOT_V1: Final = PilotPolicy()
