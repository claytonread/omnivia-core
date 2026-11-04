"""D3: the pilot profile is sealed, and it names the pilot policy by address."""

from __future__ import annotations

from dataclasses import replace

import pytest
from omnivia_core_runtime.execution.profile import (
    PROFILE_TRUST_DRAFT,
    ExecutionContractError,
)
from omnivia_core_runtime.execution.workflow import EXECUTION_CLASS_AGENT
from omnivia_core_runtime.service.b2_pilot_policy import B2_PILOT_V1
from omnivia_core_runtime.service.b2_pilot_profile import (
    B2_PILOT_PROFILE_ID,
    B2_PILOT_PROFILE_VERSION,
    b2_pilot_profile,
)


def test_the_profile_is_sealed_and_declares_only_the_agent_class() -> None:
    profile = b2_pilot_profile()
    profile.verify_content_hash()
    assert (profile.profile_id, profile.version) == (
        B2_PILOT_PROFILE_ID,
        B2_PILOT_PROFILE_VERSION,
    )
    assert profile.execution_classes == (EXECUTION_CLASS_AGENT,)
    assert profile.trust_state == PROFILE_TRUST_DRAFT  # no review has granted trust


def test_the_profile_names_the_pilot_policy_by_its_digest() -> None:
    profile = b2_pilot_profile()
    assert profile.policy_defaults_ref == f"sha256:{B2_PILOT_V1.digest()}"


def test_the_profile_refuses_an_agent_plane_with_no_session_provider() -> None:
    # The seam's coherence rule: an AGENT plane and its session providers are declared
    # together, so a profile cannot promise agent execution with nothing to execute it.
    with pytest.raises(ExecutionContractError, match="session providers"):
        replace(b2_pilot_profile(), session_providers=()).sealed()


def test_the_digest_is_stable_and_moves_with_the_posture() -> None:
    assert b2_pilot_profile().content_hash == b2_pilot_profile().content_hash
    changed = replace(b2_pilot_profile(), worker_routes=("other-route",)).sealed()
    assert changed.content_hash != b2_pilot_profile().content_hash
    # A policy change moves the policy address, and the profile that pins it follows.
    assert replace(
        b2_pilot_profile(), policy_defaults_ref="sha256:" + "0" * 64
    ).sealed().content_hash != b2_pilot_profile().content_hash
