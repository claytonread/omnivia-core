"""The B2 pilot's execution profile, pinned to the pilot policy it is admitted under (D3).

`RuntimeProfileDescriptor` is the runtime's existing description of an execution plane, and
its `policy_defaults_ref` is a digest -- which is exactly where `b2-pilot-v1` plugs in. So
admission does not have to invent an effective-policy digest: the sealed profile names the
policy by its address, and the binding pins the profile.

The posture is deliberately minimal and matches the resolution's scope: the **AGENT**
execution class only, one session provider, one worker route, isolation at the schema's
minimum. Delegated Agents, detached background work, arbitrary dev processes, browser
workers and unbounded media are not enabled here -- a profile that listed classes the
pilot does not exercise would be describing a plane nobody runs.

`PROFILE_TRUST_DRAFT` is honest: no independent review has granted this profile trust, so
it does not claim `APPROVED`.
"""

from __future__ import annotations

from typing import Final

from omnivia_core_runtime.execution.profile import (
    ISOLATION_MIN,
    PROFILE_TRUST_DRAFT,
    RuntimeProfileDescriptor,
)
from omnivia_core_runtime.execution.workflow import EXECUTION_CLASS_AGENT
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1

B2_PILOT_PROFILE_ID: Final = "b2-pilot"
B2_PILOT_PROFILE_VERSION: Final = "1.0.0"

#: The one worker route the pilot's execution plane admits.
B2_PILOT_WORKER_ROUTE: Final = "chat-generation"

#: The one session provider the AGENT class is declared with -- an identifier, not a
#: build: the build is the registry's to qualify.
B2_PILOT_SESSION_PROVIDER: Final = "chat.provider"


def b2_pilot_profile() -> RuntimeProfileDescriptor:
    """The sealed execution profile for the isolated pilot.

    Sealed on every call, so a hand-edited field cannot ride along under an identity it no
    longer matches. The policy address is read from the policy artifact rather than
    restated, so the profile and the policy cannot drift.
    """
    return RuntimeProfileDescriptor(
        profile_id=B2_PILOT_PROFILE_ID,
        version=B2_PILOT_PROFILE_VERSION,
        execution_classes=(EXECUTION_CLASS_AGENT,),
        worker_routes=(B2_PILOT_WORKER_ROUTE,),
        capability_sets=(B2_PILOT_WORKER_ROUTE,),
        # A DRAFT profile may not claim in-process isolation, which is the seam's own
        # coherence rule: a posture nobody reviewed must not assert the strongest claim.
        minimum_isolation=ISOLATION_MIN + 1,
        trust_state=PROFILE_TRUST_DRAFT,
        session_providers=(B2_PILOT_SESSION_PROVIDER,),
        policy_defaults_ref=f"sha256:{B2_PILOT_V1.digest()}",
    ).sealed()
