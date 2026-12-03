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
from omnivia_core_runtime.storage.runtime_stop import (
    RunStopRequest,
    runtime_stop_writer,
)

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


def counts(holder: m1.Owned) -> tuple[int, int, int]:
    """Catalogued blobs, reference revisions and 0019 rows."""
    blobs, references, artifacts = (
        int(holder.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in (
            "omnivia_blob_objects",
            "chat_artifact_references",
            "omnivia_runtime_artifacts",
        )
    )
    return blobs, references, artifacts


def lifecycle(holder: m1.Owned) -> list[str]:
    return [
        str(row[0])
        for row in holder.connection.execute(
            "SELECT lifecycle FROM chat_artifact_references ORDER BY revision"
        )
    ]


@pytest.mark.parametrize("after_completion", [False, True], ids=["before", "after"])
def test_an_abort_inside_publication_keeps_neither_the_row_nor_ready(
    seeded: m1.Owned,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    after_completion: bool,
) -> None:
    """The 0019 row and `ready` are one commit, so an abort at either side loses both."""
    real = art._complete_locked

    def boom(*args: object, **kwargs: object) -> None:
        assert seeded.connection.in_transaction
        assert counts(seeded)[2] == 1  # the row is written, and not yet committed
        if after_completion:
            assert real(*args, **kwargs).lifecycle == "ready"  # type: ignore[arg-type]
        raise RuntimeError("abort inside publication")

    monkeypatch.setattr(art, "_complete_locked", boom)
    with pytest.raises(RuntimeError, match="abort inside publication"):
        write(seeded, tmp_path / "blobs")
    assert counts(seeded) == (1, 1, 0)
    assert lifecycle(seeded) == ["generating"]
    assert (
        art.read_artifact_reference(
            seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
        ).state
        == "generating"
    )


def test_liveness_the_row_and_ready_share_one_write_transaction(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    """The serialisation boundary: no commit falls between the question and `ready`.

    The service connection takes SQLite's exclusive lock, so a second connection is
    refused whether or not a transaction is open and could prove nothing here. What does
    is the statement trace: one `BEGIN IMMEDIATE`, which admits no other writer.
    """
    statements: list[str] = []
    seeded.connection.set_trace_callback(statements.append)
    try:
        assert write(seeded, tmp_path / "blobs") is not None
    finally:
        seeded.connection.set_trace_callback(None)
    transactions: list[list[str]] = []
    current: list[str] | None = None
    for statement in statements:
        if statement == "BEGIN IMMEDIATE":
            current = []
        elif statement == "COMMIT" and current is not None:
            transactions.append(current)
            current = None
        elif current is not None:
            current.append(statement)
    # The physical blob write, blob registration, declaration, publication: each asks
    # inside its own transaction, the first before any byte reaches the disk.
    assert len(transactions) == 4
    for transaction in transactions:
        assert any("omnivia_runtime_stop_requests" in line for line in transaction)
    publication = transactions[-1]

    def position(prefix: str) -> int:
        # The first trace of it: SQLite repeats a statement for each trigger it fires.
        return next(i for i, line in enumerate(publication) if line.startswith(prefix))

    asked = max(
        i for i, line in enumerate(publication) if "omnivia_runtime_stop_requests" in line
    )
    assert (
        asked
        < position("INSERT INTO omnivia_runtime_artifacts")
        < position("UPDATE chat_artifact_references")
    )


def stop_producer(holder: m1.Owned, stop: str) -> None:
    """One way the producer stops being live, written through its real authority."""
    if stop == "terminal_step":
        with l2a.writer(holder) as writer:
            writer.record_step_status(
                run_step_id=STEP_ID, status="cancelled", observed_at_us=BASE_US + 11_000
            )
        return
    if stop == "terminal_run":
        # The run's stream alone: this hand-seeded run has no summary projection for the
        # stop ledger to move. A settled cancellation over a real one is the harness's.
        with m18.guarded(holder):
            m18.insert_event(
                holder,
                sequence=2,
                runtime_event_id="evt-c11-run-cancelled",
                occurred_at_us=BASE_US + 11_000,
                event_kind="run.cancelled",
                run_status="cancelled",
            )
        return
    request = RunStopRequest(
        stop_request_id="stop-c11",
        run_id=RUN_ID,
        requested_at_us=BASE_US + 11_000,
        requested_by="core-operator",
        reason="operator.cancelled",
        audit_ref=m18.audit_ref_for(m18.JOB_ID),
    )
    with runtime_stop_writer(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
    ) as writer:
        writer.record_stop_intent(request)


#: Where the stop lands, and what already exists by then: bytes, then `counts`.
SEAMS = {
    "before_the_write": (False, (0, 0, 0)),
    "after_the_bytes": (True, (0, 0, 0)),
    "after_registration": (True, (1, 0, 0)),
    "after_declaration": (True, (1, 1, 0)),
}
#: The function whose return is each later seam, or (`after_the_bytes`) whose call is: the
#: bytes are written inside the first fenced transaction, so a stop can land only once it
#: has committed, just before registration opens its own.
SEAM_CALLS = {
    "after_the_bytes": "_register_blob_object",
    "after_registration": "_register_blob_object",
    "after_declaration": "_artifact_id",
}


@pytest.mark.parametrize("stop", ["unsettled_stop", "terminal_run", "terminal_step"])
@pytest.mark.parametrize("seam", list(SEAMS))
def test_a_stop_before_publication_leaves_no_ready_artifact(
    seeded: m1.Owned,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    seam: str,
    stop: str,
) -> None:
    if seam == "before_the_write":
        stop_producer(seeded, stop)
    else:
        real = getattr(summary, SEAM_CALLS[seam])

        def then_stop(*args: object, **kwargs: object) -> object:
            if seam == "after_the_bytes":
                stop_producer(seeded, stop)
                return real(*args, **kwargs)
            result = real(*args, **kwargs)
            stop_producer(seeded, stop)
            return result

        monkeypatch.setattr(summary, SEAM_CALLS[seam], then_stop)
    with pytest.raises(summary.SummaryArtifactRefused, match="^producer_not_live$"):
        write(seeded, tmp_path / "blobs")
    bytes_left, rows = SEAMS[seam]
    # Bytes and a catalogue row a race leaves behind are not retracted, and are no artifact.
    assert (tmp_path / "blobs").exists() is bytes_left
    assert counts(seeded) == rows
    assert lifecycle(seeded) == ["generating"] * rows[1]


def test_a_stop_after_publication_follows_a_committed_ready_artifact(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    receipt = write(seeded, tmp_path / "blobs")
    stop_producer(seeded, "terminal_run")
    assert lifecycle(seeded) == ["ready"]
    assert (
        art.read_artifact_reference(
            seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
        ).state
        == "ready"
    )
    # The exact replay reads the committed fact back and writes nothing.
    before = seeded.connection.total_changes
    assert write(seeded, tmp_path / "blobs") == receipt
    assert seeded.connection.total_changes == before


def test_an_abort_after_the_declaration_stays_generating(
    seeded: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("abort after the declaration")

    monkeypatch.setattr(summary, "_artifact_id", boom)
    with pytest.raises(RuntimeError):
        write(seeded, tmp_path / "blobs")
    assert counts(seeded) == (1, 1, 0)
    assert lifecycle(seeded) == ["generating"]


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


# --- retry against the step's own durable facts ---------------------------------------


@pytest.mark.parametrize("seam", ["publish_blob", "_register_blob_object", "_artifact_id"])
def test_a_retry_after_an_interruption_resumes_the_same_revision(
    seeded: m1.Owned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seam: str
) -> None:
    """Interrupted after the bytes, the registration or the declaration: still revision 1."""
    real = getattr(summary, seam)

    def then_crash(*args: object, **kwargs: object) -> object:
        real(*args, **kwargs)
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(summary, seam, then_crash)
        with pytest.raises(RuntimeError, match="interrupted"):
            write(seeded, tmp_path / "blobs")
    receipt = write(seeded, tmp_path / "blobs")
    assert receipt is not None and receipt.revision == 1
    assert counts(seeded) == (1, 1, 1)
    assert lifecycle(seeded) == ["ready"]
    assert receipt.artifact_id == summary._artifact_id(WS, REFERENCE, 1)


def interrupt_after_declaration(holder: m1.Owned, blobs: Path) -> None:
    def crash(*args: object, **kwargs: object) -> str:
        raise RuntimeError("interrupted after the declaration")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(summary, "_artifact_id", crash)
        with pytest.raises(RuntimeError, match="interrupted after the declaration"):
            write(holder, blobs)
    assert lifecycle(holder) == ["generating"]


def test_a_generating_retry_commits_whatever_it_brings_because_nothing_was_committed(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    """No digest is committed while `generating`: the retry's own content becomes revision 1.

    The first attempt's bytes stay catalogued and unreferenced. They are not an artifact.
    """
    interrupt_after_declaration(seeded, tmp_path / "blobs")
    receipt = write(seeded, tmp_path / "blobs", content=b"# summary\nretried\n")
    assert receipt is not None and receipt.revision == 1
    assert counts(seeded) == (2, 1, 1)
    read = summary.read_summary_artifact(
        seeded.connection, tmp_path / "blobs", workspace_id=WS, reference_id=REFERENCE,
        viewer_id=VIEWER,
    )
    assert read.content == b"# summary\nretried\n"


def test_a_generating_retry_under_another_binding_is_refused(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    interrupt_after_declaration(seeded, tmp_path / "blobs")
    with pytest.raises(summary.SummaryArtifactRefused, match="^revision_conflict$"):
        write(seeded, tmp_path / "blobs", title=f"{TITLE} renamed")
    assert lifecycle(seeded) == ["generating"]
    assert counts(seeded)[1:] == (1, 0)


@pytest.mark.parametrize("stop", ["unsettled_stop", "terminal_run", "terminal_step"])
def test_a_stop_before_the_retry_refuses_its_resumption(
    seeded: m1.Owned, tmp_path: Path, stop: str
) -> None:
    interrupt_after_declaration(seeded, tmp_path / "blobs")
    stop_producer(seeded, stop)
    with pytest.raises(summary.SummaryArtifactRefused, match="^producer_not_live$"):
        write(seeded, tmp_path / "blobs")
    assert counts(seeded) == (1, 1, 0)
    assert lifecycle(seeded) == ["generating"]


@pytest.mark.parametrize("ready", [False, True], ids=["generating", "ready"])
def test_a_late_retry_of_an_older_revision_is_stale(
    seeded: m1.Owned, tmp_path: Path, ready: bool
) -> None:
    if ready:
        assert write(seeded, tmp_path / "blobs") is not None
    else:
        interrupt_after_declaration(seeded, tmp_path / "blobs")
    _second_step(seeded)
    assert write(
        seeded, tmp_path / "blobs", content=b"# two\n", run_step_id="step-c11-second"
    ) is not None
    before = counts(seeded)
    with pytest.raises(summary.SummaryArtifactRefused, match="^stale_revision$"):
        write(seeded, tmp_path / "blobs")
    assert counts(seeded) == before
    assert lifecycle(seeded) == ["ready" if ready else "generating", "ready"]
    assert art.read_artifact_reference(
        seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
    ).revision == 2


def test_the_ready_receipt_is_read_back_without_liveness(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    receipt = write(seeded, tmp_path / "blobs")
    stop_producer(seeded, "unsettled_stop")
    before = seeded.connection.total_changes
    assert summary.read_step_receipt(
        seeded.connection, tmp_path / "blobs", workspace_id=WS, reference_id=REFERENCE,
        run_id=RUN_ID, run_step_id=STEP_ID, title=TITLE,
    ) == receipt
    assert recover(seeded, tmp_path / "blobs") == receipt
    assert seeded.connection.total_changes == before
    with pytest.raises(summary.SummaryArtifactRefused, match="^revision_conflict$"):
        summary.read_step_receipt(
            seeded.connection, tmp_path / "blobs", workspace_id=WS, reference_id=REFERENCE,
            run_id=RUN_ID, run_step_id=STEP_ID, title=None,
        )


# --- a legacy partial write: the 0019 row committed without `ready` --------------------


def legacy_partial(holder: m1.Owned, blobs: Path, content: bytes = b"# summary\nok\n") -> str:
    """The state the writer left before the row and `ready` shared one transaction."""
    interrupt_after_declaration(holder, blobs)
    artifact_id = summary._artifact_id(WS, REFERENCE, 1)
    with l2a.writer(holder) as writer:
        summary._append_artifact_row(
            writer,
            artifact_id=artifact_id,
            run_id=RUN_ID,
            run_step_id=STEP_ID,
            content_digest=summary._digest(content),
            content_length_bytes=len(content),
            produced_at_us=BASE_US + 10_000,
        )
    assert counts(holder) == (1, 1, 1)
    return artifact_id


def recover(holder: m1.Owned, blobs: Path) -> summary.SummaryArtifactReceipt | None:
    return summary.recover_summary_artifact(
        holder.connection,
        holder.identity,
        workspace_id=WS,
        fencing_generation=holder.generation,
        blobs_root=blobs,
        reference_id=REFERENCE,
        run_id=RUN_ID,
        run_step_id=STEP_ID,
        title=TITLE,
        declared_at_us=BASE_US + 20_000,
    )


def test_a_legacy_row_is_completed_from_custody_without_a_second_row(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    artifact_id = legacy_partial(seeded, tmp_path / "blobs")
    # The generic reader's uncertainty is not weakened: unmapped, it has no truthful state.
    with pytest.raises(art.ArtifactReferenceRefused, match="^interrupted_unknown$"):
        art.read_artifact_reference(
            seeded.connection, workspace_id=WS, reference_id=REFERENCE, viewer_id=VIEWER
        )
    receipt = recover(seeded, tmp_path / "blobs")
    assert receipt is not None
    assert (receipt.revision, receipt.artifact_id) == (1, artifact_id)
    assert counts(seeded) == (1, 1, 1)
    assert lifecycle(seeded) == ["ready"]
    assert summary.read_summary_artifact(
        seeded.connection, tmp_path / "blobs", workspace_id=WS, reference_id=REFERENCE,
        viewer_id=VIEWER,
    ).content == b"# summary\nok\n"


def test_a_legacy_row_refuses_other_content(seeded: m1.Owned, tmp_path: Path) -> None:
    legacy_partial(seeded, tmp_path / "blobs")
    with pytest.raises(summary.SummaryArtifactRefused, match="^revision_conflict$"):
        write(seeded, tmp_path / "blobs", content=b"# summary\nrecomputed\n")
    assert counts(seeded)[1:] == (1, 1)
    assert lifecycle(seeded) == ["generating"]


@pytest.mark.parametrize("damage", ["tampered", "missing", "uncatalogued"])
def test_a_legacy_row_with_unproven_bytes_is_refused(
    seeded: m1.Owned, tmp_path: Path, damage: str
) -> None:
    # The catalogue is append-only, so an uncatalogued object is one never registered: a
    # row naming bytes that are on disk but are not the bytes the first attempt registered.
    content = b"# other\n" if damage == "uncatalogued" else b"# summary\nok\n"
    legacy_partial(seeded, tmp_path / "blobs", content)
    path = summary.publish_blob(tmp_path / "blobs", summary._digest(content), content)
    if damage == "tampered":
        path.chmod(0o600)
        path.write_bytes(b"# summary\nOK\n")  # same length, other bytes
    elif damage == "missing":
        path.unlink()
    with pytest.raises(summary.SummaryArtifactRefused, match="^missing_object$"):
        recover(seeded, tmp_path / "blobs")
    assert lifecycle(seeded) == ["generating"]


@pytest.mark.parametrize("damage", ["tampered", "missing"])
def test_a_ready_replay_proves_custody_without_a_viewer_or_liveness(
    seeded: m1.Owned, tmp_path: Path, damage: str
) -> None:
    """The raw writer's own custody check; it never stands in for a viewer's read grant."""
    receipt = write(seeded, tmp_path / "blobs")
    assert receipt is not None
    stop_producer(seeded, "terminal_run")
    assert write(seeded, tmp_path / "blobs") == receipt  # intact: answered after the stop
    if damage == "missing":
        receipt.blob_path.unlink()
    else:
        receipt.blob_path.chmod(0o600)
        receipt.blob_path.write_bytes(b"# summary\nOK\n")  # same length, other bytes
    before = seeded.connection.total_changes
    with pytest.raises(summary.SummaryArtifactRefused, match="^missing_object$"):
        write(seeded, tmp_path / "blobs")
    with pytest.raises(summary.SummaryArtifactRefused, match="^missing_object$"):
        recover(seeded, tmp_path / "blobs")
    assert seeded.connection.total_changes == before
    assert lifecycle(seeded) == ["ready"]  # committed history is not rewritten


def test_a_legacy_row_is_not_completed_once_the_producer_stopped(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    legacy_partial(seeded, tmp_path / "blobs")
    stop_producer(seeded, "unsettled_stop")
    with pytest.raises(summary.SummaryArtifactRefused, match="^producer_not_live$"):
        recover(seeded, tmp_path / "blobs")
    assert lifecycle(seeded) == ["generating"]


def test_a_row_the_revision_cannot_account_for_stays_interrupted_unknown(
    seeded: m1.Owned, tmp_path: Path
) -> None:
    interrupt_after_declaration(seeded, tmp_path / "blobs")
    with l2a.writer(seeded) as writer:
        summary._append_artifact_row(
            writer,
            artifact_id="artifact-not-this-revision",
            run_id=RUN_ID,
            run_step_id=STEP_ID,
            content_digest=summary._digest(b"# summary\nok\n"),
            content_length_bytes=13,
            produced_at_us=BASE_US + 10_000,
        )
    with pytest.raises(summary.SummaryArtifactRefused, match="^interrupted_unknown$"):
        recover(seeded, tmp_path / "blobs")
    assert lifecycle(seeded) == ["generating"]


def test_nothing_durable_to_recover_is_none(seeded: m1.Owned, tmp_path: Path) -> None:
    assert recover(seeded, tmp_path / "blobs") is None
    interrupt_after_declaration(seeded, tmp_path / "blobs")
    assert recover(seeded, tmp_path / "blobs") is None
    assert counts(seeded) == (1, 1, 0)


@pytest.mark.parametrize("ready", [False, True], ids=["generating", "ready"])
def test_the_same_step_under_another_reference_is_refused_without_a_write(
    seeded: m1.Owned, tmp_path: Path, ready: bool
) -> None:
    """A step's declaration is found by the step, so a different reference is no fresh step."""
    if ready:
        assert write(seeded, tmp_path / "blobs") is not None
    else:
        interrupt_after_declaration(seeded, tmp_path / "blobs")
    before = (counts(seeded), seeded.connection.total_changes)
    other = {
        "workspace_id": WS, "reference_id": "artifact-ref-other", "run_id": RUN_ID,
        "run_step_id": STEP_ID, "title": TITLE,
    }
    with pytest.raises(summary.SummaryArtifactRefused, match="^revision_conflict$"):
        summary.write_summary_artifact(
            seeded.connection, seeded.identity, fencing_generation=seeded.generation,
            blobs_root=tmp_path / "blobs", content=b"# summary\nok\n",
            declared_at_us=BASE_US + 10_000, **other,  # type: ignore[arg-type]
        )
    with pytest.raises(summary.SummaryArtifactRefused, match="^revision_conflict$"):
        summary.read_step_receipt(seeded.connection, tmp_path / "blobs", **other)  # type: ignore[arg-type]
    with pytest.raises(summary.SummaryArtifactRefused, match="^revision_conflict$"):
        summary.recover_summary_artifact(
            seeded.connection, seeded.identity, fencing_generation=seeded.generation,
            blobs_root=tmp_path / "blobs", declared_at_us=BASE_US + 20_000,
            **other,  # type: ignore[arg-type]
        )
    assert (counts(seeded), seeded.connection.total_changes) == before
    assert lifecycle(seeded) == ["ready" if ready else "generating"]
