"""C11: Core-owned summary writer, artifact.card composition and registration."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
import test_application_audit_idempotency_migration as m1
import test_rt102_agent_runtime_migration as m18
import test_rt203_effect_ledger_writer as l2a
from omnivia_core_runtime.service import chat_artifact_reference as art
from omnivia_core_runtime.service import chat_part_registry as registry
from omnivia_core_runtime.service import chat_summary_artifact as summary
from omnivia_core_runtime.storage.agent_runtime import read_artifact
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.retrieval import CONFIGURED_LOCAL_OWNER

WS = m18.WORKSPACE_ID
RUN_ID = m18.RUN_ID
STEP_ID = m18.STEP_ID
BASE_US = m18.BASE_US
REFERENCE = "artifact-ref-c11"
TITLE = "Weekly activity summary"
VIEWER = CONFIGURED_LOCAL_OWNER


@pytest.fixture
def seeded(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    m18.seed_run_with_step(holder)
    with m18.guarded(holder):
        m18.insert_event(
            holder,
            sequence=1,
            runtime_event_id="evt-c11-run-started",
            occurred_at_us=BASE_US + 1,
            event_kind="run_started",
            run_status="running",
        )
    with l2a.writer(holder) as writer:
        writer.record_step_status(
            run_step_id=STEP_ID, status="running", observed_at_us=BASE_US + 2
        )
    yield holder
    holder.connection.close()


def write(
    holder: m1.Owned,
    blobs_root: Path,
    content: bytes = b"# summary\nok\n",
    title: str | None = TITLE,
    run_step_id: str = STEP_ID,
) -> summary.SummaryArtifactReceipt | None:
    return summary.write_summary_artifact(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
        blobs_root=blobs_root,
        reference_id=REFERENCE,
        run_id=RUN_ID,
        run_step_id=run_step_id,
        title=title,
        content=content,
        declared_at_us=BASE_US + 10_000,
    )


def test_registration_is_the_first_free_artifact_card_family() -> None:
    assert registry.ARTIFACT_CARD_PART_TYPE == "artifact.card"
    assert registry.PART_REGISTRY_VERSION == 5
    assert "artifact.card" in registry.REGISTERED_PART_TYPES
    assert "artifact.card" in registry.REGISTERED_PART_TYPES
    payload = {
        "artifactId": REFERENCE,
        "revision": 1,
        "title": TITLE,
        "meta": "text/markdown · 13 B",
        "state": "ready",
    }
    registry.validate_registered_payload(registry.ARTIFACT_CARD_PART_TYPE, payload)
    with pytest.raises(registry.PartPayloadInvalid):
        registry.validate_registered_payload(
            registry.ARTIFACT_CARD_PART_TYPE, {**payload, "words": 3}
        )


def test_a_write_yields_a_ready_durable_receipt_and_card(seeded: m1.Owned, tmp_path: Path) -> None:
    receipt = write(seeded, tmp_path / "blobs")
    assert receipt is not None
    assert (receipt.reference_id, receipt.revision) == (REFERENCE, 1)
    assert receipt.content_digest == "sha256:" + __import__("hashlib").sha256(b"# summary\nok\n").hexdigest()
    assert receipt.blob_path.read_bytes() == b"# summary\nok\n"
    stored = art.read_artifact_reference(
        seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    )
    assert (stored.state, stored.revision) == ("ready", 1)
    row = read_artifact(seeded.connection, workspace_id=WS, artifact_id=receipt.artifact_id)
    assert row is not None
    card = summary.compose_artifact_card(
        seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    )
    assert card == {
        "artifactId": REFERENCE,
        "revision": 1,
        "title": TITLE,
        "meta": "text/markdown · 13 B",
        "state": "ready",
    }
    read = summary.read_summary_artifact(
        seeded.connection,
        tmp_path / "blobs",
        workspace_id=WS,
        reference_id=REFERENCE,
        viewer_id=VIEWER,
    )
    assert read.content == b"# summary\nok\n"


def test_an_empty_result_writes_no_artifact(seeded: m1.Owned, tmp_path: Path) -> None:
    assert write(seeded, tmp_path / "blobs", content=b"") is None
    assert (
        seeded.connection.execute("SELECT COUNT(*) FROM chat_artifact_references").fetchone()[0]
        == 0
    )
    assert (
        seeded.connection.execute("SELECT COUNT(*) FROM omnivia_runtime_artifacts").fetchone()[0]
        == 0
    )


def test_an_aborted_write_cannot_show_ready(
    seeded: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("abort before the artifact row")

    monkeypatch.setattr(summary, "_append_artifact_row", boom)
    with pytest.raises(RuntimeError):
        write(seeded, tmp_path / "blobs")
    view = art.read_artifact_reference(
        seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    )
    assert view.state == "generating"
    with pytest.raises(summary.SummaryArtifactRefused, match="not_ready"):
        summary.read_summary_artifact(
            seeded.connection,
            tmp_path / "blobs",
            workspace_id=WS,
            reference_id=REFERENCE,
            viewer_id=VIEWER,
        )


def test_a_later_write_cannot_replace_the_committed_revision(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    first = write(seeded, tmp_path / "blobs")
    assert first is not None
    with pytest.raises(summary.SummaryArtifactRefused, match="revision_conflict"):
        write(
            seeded,
            tmp_path / "blobs",
            content=b"# summary\nsecond\n",
            title=f"{TITLE} revised",
        )
    current = art.read_artifact_reference(
        seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    )
    assert (current.state, current.revision, current.title) == ("ready", 1, TITLE)
    assert first.blob_path.read_bytes() == b"# summary\nok\n"


def test_declared_none_is_preserved_and_words_stay_absent(seeded: m1.Owned, tmp_path: Path) -> None:
    receipt = write(seeded, tmp_path / "blobs", title=None)
    assert receipt is not None
    assert (receipt.title, receipt.title_provenance) == ("", "declared_none")
    card = summary.compose_artifact_card(
        seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    )
    assert card["title"] == "" and "words" not in card


def test_the_published_summary_is_registered_in_the_blob_catalogue(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    from omnivia_core_runtime.storage.agent_runtime import read_blob_availability

    receipt = write(seeded, tmp_path / "blobs")
    assert receipt is not None
    available = read_blob_availability(
        seeded.connection, workspace_id=WS, content_checksum=receipt.content_digest
    )
    assert available.available is True
    assert available.content_length_bytes == receipt.content_length_bytes
    # Actual authorised read-back proves the registered bytes are the published bytes.
    read = summary.read_summary_artifact(
        seeded.connection,
        tmp_path / "blobs",
        workspace_id=WS,
        reference_id=REFERENCE,
        viewer_id=VIEWER,
    )
    assert read.content == b"# summary\nok\n"


def test_empty_composition_writes_no_artifact_or_reference(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    assert (
        summary.write_activity_summary_artifact(
            seeded.connection,
            seeded.identity,
            workspace_id=WS,
            fencing_generation=seeded.generation,
            blobs_root=tmp_path / "blobs",
            reference_id=REFERENCE,
            run_id=RUN_ID,
            run_step_id=STEP_ID,
            title=TITLE,
            summary=b"",
            declared_at_us=BASE_US + 10_000,
        )
        is None
    )
    assert (
        seeded.connection.execute("SELECT COUNT(*) FROM chat_artifact_references").fetchone()[0]
        == 0
    )
    assert (
        seeded.connection.execute("SELECT COUNT(*) FROM omnivia_runtime_artifacts").fetchone()[0]
        == 0
    )
    assert (
        seeded.connection.execute(
            "SELECT COUNT(*) FROM omnivia_blob_objects WHERE workspace_id = ?", (WS,)
        ).fetchone()[0]
        == 0
    )


def test_aborted_after_the_0019_row_derives_interrupted_unknown(
    seeded: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("abort after the artifact row")

    monkeypatch.setattr(art, "complete_artifact_reference", boom)
    with pytest.raises(RuntimeError):
        write(seeded, tmp_path / "blobs")
    # The 0019 row exists and the revision is still generating: the truthful answer is
    # interrupted_unknown, never ready.
    with pytest.raises(art.ArtifactReferenceRefused, match="^interrupted_unknown$"):
        art.read_artifact_reference(
            seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
        )


def _second_step(holder: m1.Owned) -> None:
    second = "step-c11-second"
    with m18.guarded(holder):
        m18.insert_step(
            holder, run_step_id=second, ordinal=2, step_kind="plan",
            created_at_us=BASE_US + 3,
        )
    with l2a.writer(holder) as writer:
        writer.record_step_status(
            run_step_id=second, status="running", observed_at_us=BASE_US + 4
        )


def test_a_revision_two_needs_a_new_step_and_late_revision_cannot_win(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    first = write(seeded, tmp_path / "blobs")
    assert first is not None
    _second_step(seeded)
    second = write(
        seeded,
        tmp_path / "blobs",
        content=b"# summary\ntwo\n",
        title=f"{TITLE} revised",
        run_step_id="step-c11-second",
    )
    assert second is not None
    assert (first.revision, second.revision) == (1, 2)
    current = art.read_artifact_reference(
        seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    )
    assert (current.state, current.revision, current.revision) == ("ready", 2, 2)
    with pytest.raises(art.ArtifactReferenceRefused, match="^stale_revision$"):
        art.read_artifact_reference(
            seeded.connection,
            workspace_id=WS,
            reference_id=REFERENCE,
            viewer_id=VIEWER,
            revision=1,
        )
    assert (
        summary.compose_artifact_card(
            seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
        )["revision"]
        == 2
    )


def test_read_back_rehashes_the_registered_bytes(seeded: m1.Owned, tmp_path: Path) -> None:
    receipt = write(seeded, tmp_path / "blobs")
    assert receipt is not None
    receipt.blob_path.write_bytes(b"tampered")
    with pytest.raises(summary.SummaryArtifactRefused, match="missing_object"):
        summary.read_summary_artifact(
            seeded.connection,
            tmp_path / "blobs",
            workspace_id=WS,
            reference_id=REFERENCE,
            viewer_id=VIEWER,
        )


def test_a_missing_blob_cannot_read_back(seeded: m1.Owned, tmp_path: Path) -> None:
    receipt = write(seeded, tmp_path / "blobs")
    assert receipt is not None
    receipt.blob_path.unlink()
    with pytest.raises(summary.SummaryArtifactRefused, match="missing_object"):
        summary.read_summary_artifact(
            seeded.connection,
            tmp_path / "blobs",
            workspace_id=WS,
            reference_id=REFERENCE,
            viewer_id=VIEWER,
        )
