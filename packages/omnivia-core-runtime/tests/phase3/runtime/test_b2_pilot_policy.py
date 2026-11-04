"""D3: the pilot policy is the resolution's five ceilings, as one addressed artifact."""

from __future__ import annotations

from dataclasses import replace

import pytest
from omnivia_core_runtime.service.b2_pilot_policy import (
    B2_PILOT_POLICY_ID,
    B2_PILOT_V1,
    PilotPolicy,
)


def test_the_five_ceilings_are_the_resolution_s_values() -> None:
    policy = B2_PILOT_V1
    assert policy.execution_window_ms == 300_000
    assert policy.generation_attempts == 8
    assert policy.generated_content_bytes == 262_144  # 256 KiB
    assert policy.provider_tokens == 65_536
    assert policy.execution_slots == 1
    assert policy.pending_requests == 1
    assert policy.queue_expiry_ms == 300_000


def test_the_clock_shape_is_fixed_at_dispatch_with_queue_excluded() -> None:
    assert B2_PILOT_V1.clock_starts_at_dispatch is True
    assert B2_PILOT_V1.queue_time_counted is False
    # A policy that changes the accounting shape is a different policy and is refused
    # rather than silently reinterpreted by enforcement.
    with pytest.raises(ValueError, match="accounting shape"):
        replace(B2_PILOT_V1, queue_time_counted=True)
    with pytest.raises(ValueError, match="accounting shape"):
        replace(B2_PILOT_V1, clock_starts_at_dispatch=False)


@pytest.mark.parametrize(
    "field",
    [
        "execution_window_ms",
        "generation_attempts",
        "generated_content_bytes",
        "provider_tokens",
        "execution_slots",
        "pending_requests",
        "queue_expiry_ms",
    ],
)
def test_a_limit_must_be_a_positive_integer(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        replace(B2_PILOT_V1, **{field: 0})
    with pytest.raises(ValueError, match=field):
        replace(B2_PILOT_V1, **{field: -1})


def test_the_digest_addresses_every_field_and_is_stable() -> None:
    policy = PilotPolicy()
    digest = policy.digest()
    assert len(digest) == 64
    assert digest == PilotPolicy().digest()
    # Every ceiling moves the address: nothing can change without the binding noticing.
    for field in (
        "execution_window_ms",
        "generation_attempts",
        "generated_content_bytes",
        "provider_tokens",
        "execution_slots",
        "pending_requests",
        "queue_expiry_ms",
    ):
        changed = replace(policy, **{field: getattr(policy, field) + 1})
        assert changed.digest() != digest, field


def test_the_policy_is_identified_by_its_digest_not_only_by_its_label() -> None:
    assert B2_PILOT_POLICY_ID == "b2-pilot-v1"
    # The label is a human name; two different policies must not share an address.
    assert PilotPolicy(provider_tokens=65_537).digest() != B2_PILOT_V1.digest()
