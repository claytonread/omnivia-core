"""D4: provider usage is an append-only observation, and missing is not zero."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
import test_chat_request_manifest as manifest
from omnivia_core_runtime.storage import chat
from omnivia_core_runtime.storage.chat import ProviderUsageObservation
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline

m1 = manifest.m1
WORKSPACE_ID = manifest.WORKSPACE_ID
USAGE_INVOCATION_ID = "usage-test-invocation"


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=WORKSPACE_ID)
    holder = m1.take_ownership(path)
    manifest.seed_running_attempt(holder)
    # The usage row's FK is the invocation, and an invocation must exist to name it.
    chat.append_provider_invocation_once(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        invocation_id=USAGE_INVOCATION_ID,
        conversation_id=manifest.CONVERSATION_ID,
        job_id=manifest.JOB_ID,
        generation_attempt_id=manifest.ATTEMPT_ID,
        configured_connection_id="connection-usage-test",
        configured_model_id="model-usage-test",
        created_at_us=manifest.BASE_US + 30,
    )
    yield holder
    holder.connection.close()


def observation(**overrides) -> ProviderUsageObservation:
    fields = {
        "usage_id": "usage-1",
        "generation_job_id": manifest.JOB_ID,
        "generation_attempt_id": manifest.ATTEMPT_ID,
        "provider_invocation_id": USAGE_INVOCATION_ID,
        "workflow_run_id": None,
        "usage_state": chat.USAGE_REPORTED,
        "input_tokens": 120,
        "output_tokens": 34,
        "cached_input_tokens": None,
        "reasoning_tokens": None,
        "reported_at_us": manifest.BASE_US + 100,
    }
    fields.update(overrides)
    return ProviderUsageObservation(**fields)


def write(holder: m1.Owned, usage: ProviderUsageObservation) -> None:
    with chat.chat_writer(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
    ) as writer:
        writer.append_provider_usage_observation(usage)


def test_a_reported_observation_round_trips_with_its_subsets_kept_apart(
    owned: m1.Owned,
) -> None:
    write(
        owned,
        observation(cached_input_tokens=80, reasoning_tokens=12),
    )
    row = owned.connection.execute(
        "SELECT usage_state, input_tokens, output_tokens, cached_input_tokens, "
        "reasoning_tokens, workflow_run_id FROM omnivia_provider_usage_observations"
    ).fetchone()
    # The subsets are stored beside the totals, not added into them.
    assert row == ("reported", 120, 34, 80, 12, None)


def test_missing_usage_is_recorded_as_unavailable_with_nulls_not_zeros(
    owned: m1.Owned,
) -> None:
    write(
        owned,
        observation(
            usage_id="usage-unknown",
            usage_state=chat.USAGE_UNAVAILABLE,
            input_tokens=None,
            output_tokens=None,
        ),
    )
    row = owned.connection.execute(
        "SELECT usage_state, input_tokens, output_tokens FROM "
        "omnivia_provider_usage_observations WHERE usage_id = 'usage-unknown'"
    ).fetchone()
    assert row == ("unavailable", None, None)


def test_an_unavailable_observation_carrying_counts_is_refused(owned: m1.Owned) -> None:
    with pytest.raises(ValueError, match="must carry no counts"):
        write(owned, observation(usage_state=chat.USAGE_UNAVAILABLE))


def test_a_reported_observation_without_counts_is_refused(owned: m1.Owned) -> None:
    with pytest.raises(ValueError, match="must carry input and output"):
        write(owned, observation(output_tokens=None))


def test_one_invocation_has_one_observation(owned: m1.Owned) -> None:
    write(owned, observation())
    with pytest.raises(sqlite3.IntegrityError):
        write(owned, observation(usage_id="usage-2"))


def test_the_table_is_append_only(owned: m1.Owned) -> None:
    write(owned, observation())
    for statement in (
        "UPDATE omnivia_provider_usage_observations SET input_tokens = 0",
        "DELETE FROM omnivia_provider_usage_observations",
    ):
        # Inside a fenced writer transaction, so the refusal comes from this table's own
        # append-only guard rather than from the mutation guard in front of it.
        with (
            pytest.raises(sqlite3.IntegrityError, match="append-only"),
            chat.chat_writer(
                owned.connection,
                owned.identity,
                workspace_id=WORKSPACE_ID,
                fencing_generation=owned.generation,
            ),
        ):
            owned.connection.execute(statement)
