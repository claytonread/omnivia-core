"""The disabled-by-default Chat artifact-reference foundation (R151 Q8/P0.4, row 11).

What is proved here: migration 0104 applies and is additive; the reference table is
append-only (one declaration row per revision, one admitted forward transition, terminal
rows frozen, DELETE refused); the four lifecycle states are derived from the real 0018
run/step/attempt facts and the mapped 0019 artifact row; revisions are monotonic and
gapless with idempotent replay, digest-free binding conflicts, stale/out-of-order/late
events, and an aborted write that leaves nothing visible; the title provenance covers the
explicit declared-none empty title; `words` is measured-only and `generating`-only; meta
derives from the 0019 row; the viewer-authorisation recheck covers authorised, revoked,
missing and cross-Workspace reads; and the module is not registered or wired anywhere.

The producer/route/registration half is deliberately absent: no Chat wire type, no
`PART_REGISTRY_VERSION` bump, no Platform change, no production caller.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_rt102_agent_runtime_migration as m18
import test_rt203_effect_ledger_writer as l2a
from omnivia_core_runtime.service import chat_artifact_reference as art
from omnivia_core_runtime.storage.agent_runtime import append_artifact
from omnivia_core_runtime.storage.connection import OpenMode, open_database
from omnivia_core_runtime.storage.migrations import (
    applied_migrations,
    load_migrations,
    materialise_phase0_baseline,
)
from omnivia_core_runtime.storage.retrieval import CONFIGURED_LOCAL_OWNER

WORKSPACE_ID = m18.WORKSPACE_ID
RUN_ID = m18.RUN_ID
STEP_ID = m18.STEP_ID
BASE_US = m18.BASE_US
MS = 1000
VIEWER = CONFIGURED_LOCAL_OWNER
REFERENCE_ID = "artifact-ref-0001"
OTHER_REFERENCE = "artifact-ref-0002"
ARTIFACT_ID = "artifact-0001"
CHECKSUM = "sha256:" + "a" * 64
MEDIA_TYPE = "text/markdown"
LENGTH = 2048
DECLARED_AT = BASE_US + 10_000
PRODUCED_AT = BASE_US + 20_000
COMPLETED_AT = BASE_US + 30_000

TABLES = "chat_artifact_references"
ARTIFACTS = "omnivia_runtime_artifacts"


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


@pytest.fixture
def seeded(owned: m1.Owned) -> m1.Owned:
    """An admitted, running run with one running step."""
    m18.seed_run_with_step(owned)
    with m18.guarded(owned):
        m18.insert_event(
            owned,
            sequence=1,
            runtime_event_id="evt-run-started",
            occurred_at_us=BASE_US + 1,
            event_kind="run_started",
            run_status="running",
        )
    with l2a.writer(owned) as writer:
        writer.record_step_status(
            run_step_id=STEP_ID, status="running", observed_at_us=BASE_US + 2
        )
    return owned


def declare(
    holder: m1.Owned,
    *,
    reference_id: str = REFERENCE_ID,
    title: str | None = "Activity summary",
    words: int | None = None,
    run_id: str = RUN_ID,
    run_step_id: str = STEP_ID,
    declared_at_us: int = DECLARED_AT,
) -> art.StoredArtifactReference:
    return art.declare_artifact_reference(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        reference_id=reference_id,
        run_id=run_id,
        run_step_id=run_step_id,
        title=title,
        declared_at_us=declared_at_us,
        words=words,
    )


def add_artifact(
    holder: m1.Owned,
    *,
    artifact_id: str = ARTIFACT_ID,
    run_id: str = RUN_ID,
    run_step_id: str | None = STEP_ID,
    media_type: str = MEDIA_TYPE,
    checksum: str = CHECKSUM,
    length: int = LENGTH,
    produced_at_us: int = PRODUCED_AT,
) -> None:
    append_artifact(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        artifact_id=artifact_id,
        run_id=run_id,
        run_step_id=run_step_id,
        artifact_kind="chat.workspace_activity_summary",
        media_type=media_type,
        content_checksum=checksum,
        content_length_bytes=length,
        produced_at_us=produced_at_us,
    )


def complete(
    holder: m1.Owned,
    *,
    reference_id: str = REFERENCE_ID,
    revision: int = 1,
    artifact_id: str = ARTIFACT_ID,
    completed_at_us: int = COMPLETED_AT,
) -> art.StoredArtifactReference:
    return art.complete_artifact_reference(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        reference_id=reference_id,
        revision=revision,
        artifact_id=artifact_id,
        completed_at_us=completed_at_us,
    )


def fail(
    holder: m1.Owned,
    *,
    reference_id: str = REFERENCE_ID,
    revision: int = 1,
    completed_at_us: int = COMPLETED_AT,
) -> art.StoredArtifactReference:
    return art.fail_artifact_reference(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        reference_id=reference_id,
        revision=revision,
        completed_at_us=completed_at_us,
    )


def cancel(
    holder: m1.Owned,
    *,
    reference_id: str = REFERENCE_ID,
    revision: int = 1,
    completed_at_us: int = COMPLETED_AT,
) -> art.StoredArtifactReference:
    return art.cancel_artifact_reference(
        holder.connection,
        holder.identity,
        workspace_id=WORKSPACE_ID,
        fencing_generation=holder.generation,
        reference_id=reference_id,
        revision=revision,
        completed_at_us=completed_at_us,
    )


def view(
    holder: m1.Owned,
    *,
    reference_id: str = REFERENCE_ID,
    viewer: str | None = VIEWER,
    revision: int | None = None,
) -> art.ArtifactReferenceView:
    return art.read_artifact_reference(
        holder.connection,
        workspace_id=WORKSPACE_ID,
        reference_id=reference_id,
        viewer_id=viewer,
        revision=revision,
    )


def set_step_status(holder: m1.Owned, status: str) -> None:
    with l2a.writer(holder) as writer:
        writer.record_step_status(
            run_step_id=STEP_ID, status=status, observed_at_us=BASE_US + 40_000
        )


def set_run_status(holder: m1.Owned, status: str) -> None:
    with m18.guarded(holder):
        m18.insert_event(
            holder,
            sequence=2,
            runtime_event_id=f"evt-run-{status}",
            occurred_at_us=BASE_US + 40_000,
            event_kind=f"run_{status}",
            run_status=status,
        )


def set_attempt_outcome(holder: m1.Owned, status: str) -> None:
    from omnivia_core.contracts.v1 import (
        ERROR_CODE_INTERNAL_RECOVERABLE,
        RETRY_CLASS_NON_RETRYABLE,
        ApiError,
    )

    with l2a.writer(holder) as writer:
        writer.start_attempt(
            attempt_id="att-0001",
            run_id=RUN_ID,
            run_step_id=STEP_ID,
            attempt_number=1,
            started_at_us=BASE_US + 20_000,
        )
        writer.finish_attempt(
            attempt_id="att-0001",
            status=status,
            finished_at_us=BASE_US + 40_000,
            failure=(
                ApiError(
                    code=ERROR_CODE_INTERNAL_RECOVERABLE,
                    message="step failed",
                    retry_class=RETRY_CLASS_NON_RETRYABLE,
                )
                if status == "failed"
                else None
            ),
        )


def row_count(holder: m1.Owned) -> int:
    return int(
        holder.connection.execute(f"SELECT COUNT(*) FROM {TABLES}").fetchone()[0]
    )


def raw_row(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE_ID,
        "reference_id": REFERENCE_ID,
        "revision": 1,
        "lifecycle": "generating",
        "run_id": RUN_ID,
        "run_step_id": STEP_ID,
        "title": "Activity summary",
        "title_provenance": "declared",
        "artifact_id": None,
        "content_digest": None,
        "content_length_bytes": None,
        "media_type": None,
        "words": None,
        "declared_at_us": DECLARED_AT,
        "completed_at_us": None,
    }
    values.update(overrides)
    return values


def raw_insert(holder: m1.Owned, **overrides: Any) -> None:
    with m18.guarded(holder):
        m18._insert(holder, TABLES, raw_row(**overrides))


def stored(holder: m1.Owned, revision: int = 1) -> tuple[Any, ...]:
    row = holder.connection.execute(
        "SELECT lifecycle, title, title_provenance, words, artifact_id, "
        "content_digest, content_length_bytes, media_type, completed_at_us "
        f"FROM {TABLES} WHERE workspace_id = ? AND reference_id = ? AND revision = ?",
        (WORKSPACE_ID, REFERENCE_ID, revision),
    ).fetchone()
    assert row is not None
    return tuple(row)


def refused(reason: str) -> Any:
    return pytest.raises(art.ArtifactReferenceRefused, match=f"^{reason}$")


# --- the migration ---------------------------------------------------------------------


def test_0097_is_applied_and_recorded_exactly(owned: m1.Owned) -> None:
    found = [m for m in load_migrations() if m.version == 104]
    assert [m.name for m in found] == ["0104_chat_artifact_references.sql"]
    assert applied_migrations(owned.connection)[104] == found[0].checksum
    assert (
        owned.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLES,)
        ).fetchone()
        is not None
    )


def test_the_table_carries_no_location_credential_or_provider_columns(
    owned: m1.Owned,
) -> None:
    names = {
        str(row[1])
        for row in owned.connection.execute(f"PRAGMA table_info({TABLES})").fetchall()
    }
    for forbidden in ("path", "url", "uri", "bucket", "credential", "provider", "token"):
        assert all(forbidden not in name for name in names), (forbidden, names)


def test_the_reference_row_is_append_only(seeded: m1.Owned) -> None:
    declare(seeded)
    with (
        pytest.raises(sqlite3.IntegrityError, match="append-only; DELETE is never permitted"),
        m18.guarded(seeded),
    ):
        seeded.connection.execute(f"DELETE FROM {TABLES}")
    assert row_count(seeded) == 1


def test_a_terminal_revision_is_never_rewritten(seeded: m1.Owned) -> None:
    declare(seeded)
    add_artifact(seeded)
    complete(seeded)
    with (
        pytest.raises(
            sqlite3.IntegrityError,
            match="committed artifact reference revision is never rewritten",
        ),
        m18.guarded(seeded),
    ):
        seeded.connection.execute(f"UPDATE {TABLES} SET title = title")
    assert stored(seeded)[0] == "ready"


def test_a_transition_may_not_change_the_declaration(seeded: m1.Owned) -> None:
    declare(seeded)
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="never changes its declaration"
        ),
        m18.guarded(seeded),
    ):
        seeded.connection.execute(f"UPDATE {TABLES} SET title = 'other'")
    assert stored(seeded)[1] == "Activity summary"


def test_ready_without_its_0019_row_is_refused_by_the_database(seeded: m1.Owned) -> None:
    declare(seeded)
    with (
        pytest.raises(
            sqlite3.IntegrityError, match="ready artifact reference names its 0019 row"
        ),
        m18.guarded(seeded),
    ):
        seeded.connection.execute(
            f"UPDATE {TABLES} SET lifecycle = 'ready', artifact_id = ?, "
            "content_digest = ?, content_length_bytes = ?, media_type = ?, "
            "completed_at_us = ?",
            (ARTIFACT_ID, CHECKSUM, LENGTH, MEDIA_TYPE, COMPLETED_AT),
        )
    assert stored(seeded)[0] == "generating"


def test_only_the_current_revision_can_complete(seeded: m1.Owned) -> None:
    declare(seeded)
    declare(seeded, title="Activity summary revised")  # revision 2
    revisions = [
        int(row[0])
        for row in seeded.connection.execute(
            f"SELECT revision FROM {TABLES} ORDER BY revision"
        )
    ]
    assert revisions == [1, 2]
    with (
        pytest.raises(
            sqlite3.IntegrityError,
            match="only the current artifact reference revision",
        ),
        m18.guarded(seeded),
    ):
        seeded.connection.execute(
            f"UPDATE {TABLES} SET lifecycle = 'failed', completed_at_us = ? "
            "WHERE revision = 1",
            (COMPLETED_AT,),
        )


def test_a_declaration_is_the_only_insert_and_revisions_are_consecutive(
    seeded: m1.Owned,
) -> None:
    declare(seeded)
    with (
        pytest.raises(sqlite3.IntegrityError, match="declared consecutively"),
        m18.guarded(seeded),
    ):
        m18._insert(seeded, TABLES, raw_row(revision=3))
    with (
        pytest.raises(sqlite3.IntegrityError, match="declared generating"),
        m18.guarded(seeded),
    ):
        m18._insert(seeded, TABLES, raw_row(revision=2, lifecycle="ready"))
    assert row_count(seeded) == 1


def test_an_unguarded_reference_insert_is_refused(seeded: m1.Owned) -> None:
    from omnivia_core_runtime.ownership.fencing import close_guard
    from omnivia_core_runtime.storage.connection import authorised

    close_guard(seeded.connection)
    with (
        authorised(seeded.connection, mutations=True),
        pytest.raises(sqlite3.DatabaseError, match=f"unguarded INSERT on {TABLES}"),
    ):
        m18._insert(seeded, TABLES, raw_row())
    assert row_count(seeded) == 0


# --- declaration and the monotonic revision contract -----------------------------------


def test_a_first_declaration_creates_revision_one_generating(seeded: m1.Owned) -> None:
    created = declare(seeded, words=42)
    assert (created.revision, created.lifecycle) == (1, "generating")
    assert created.artifact_id is None and created.content_digest is None
    assert (created.title, created.title_provenance) == ("Activity summary", "declared")
    assert created.words == 42
    read = view(seeded)
    assert read == art.ArtifactReferenceView(
        reference_id=REFERENCE_ID,
        revision=1,
        state="generating",
        title="Activity summary",
        meta="",
        words=42,
    )


def test_an_identical_declaration_replay_writes_nothing(seeded: m1.Owned) -> None:
    first = declare(seeded)
    replay = declare(seeded)
    assert replay == first
    assert row_count(seeded) == 1


def test_a_different_declaration_is_the_next_revision(seeded: m1.Owned) -> None:
    declare(seeded)
    revised = declare(seeded, title="Activity summary revised")
    assert revised.revision == 2
    assert revised.title == "Activity summary revised"
    assert row_count(seeded) == 2
    # The current view is the latest revision; the earlier revision is retained.
    assert view(seeded).revision == 2
    assert stored(seeded, 1)[0] == "generating"


def test_the_title_is_trimmed_nfc_normalised_and_bounded(seeded: m1.Owned) -> None:
    created = declare(seeded, title="  Cafe\u0301 summary  ")
    assert created.title == "Café summary"
    with refused("invalid_payload"):
        declare(seeded, reference_id=OTHER_REFERENCE, title="")
    with refused("invalid_payload"):
        declare(seeded, reference_id=OTHER_REFERENCE, title="   ")
    with refused("invalid_payload"):
        declare(seeded, reference_id=OTHER_REFERENCE, title="x" * 257)
    with refused("invalid_payload"):
        declare(seeded, reference_id=OTHER_REFERENCE, title="two\nlines")


@pytest.mark.parametrize(
    "unsafe",
    [
        pytest.param("\u202e", id="bidi_override_Cf"),
        pytest.param("\u200d", id="zero_width_joiner_Cf"),
        pytest.param("\u2028", id="line_separator_Zl"),
        pytest.param("\u2029", id="paragraph_separator_Zp"),
        pytest.param("\ud800", id="lone_surrogate_Cs"),
        pytest.param("\u0007", id="bell_Cc"),
    ],
)
def test_a_display_unsafe_title_is_refused(seeded: m1.Owned, unsafe: str) -> None:
    """The writer mirrors the Platform artifact.card display/wire unsafe-text set."""
    with refused("invalid_payload"):
        declare(seeded, reference_id="artifact-ref-unsafe", title=f"Activity{unsafe}summary")
    assert row_count(seeded) == 0


def test_an_explicit_declared_none_title_is_the_only_empty_title(
    seeded: m1.Owned,
) -> None:
    created = declare(seeded, title=None)
    assert (created.title, created.title_provenance) == ("", "declared_none")
    assert stored(seeded)[1:3] == ("", "declared_none")
    add_artifact(seeded)
    complete(seeded)
    assert view(seeded).title == ""


def test_words_are_measured_only_and_generating_only(seeded: m1.Owned) -> None:
    declare(seeded, words=0)
    assert view(seeded).words == 0
    # Absence is not zero: an unmeasured revision carries no word count at all.
    declare(seeded, reference_id="artifact-ref-unmeasured")
    assert view(seeded, reference_id="artifact-ref-unmeasured").words is None
    declare(seeded, reference_id=OTHER_REFERENCE, words=100_000_000)
    assert view(seeded, reference_id=OTHER_REFERENCE).words == 100_000_000
    for bad in (-1, 100_000_001, True, "12"):
        with refused("invalid_payload"):
            declare(seeded, reference_id="artifact-ref-other", words=bad)  # type: ignore[arg-type]
    add_artifact(seeded)
    complete(seeded)
    assert view(seeded).words is None
    assert stored(seeded)[3] is None


# --- completion, readiness and meta ----------------------------------------------------


def test_completion_maps_the_0019_row_and_derives_meta(seeded: m1.Owned) -> None:
    declare(seeded)
    add_artifact(seeded)
    completed = complete(seeded)
    assert (completed.lifecycle, completed.artifact_id) == ("ready", ARTIFACT_ID)
    assert (completed.content_digest, completed.content_length_bytes, completed.media_type) == (
        CHECKSUM,
        LENGTH,
        MEDIA_TYPE,
    )
    read = view(seeded)
    assert (read.state, read.meta) == ("ready", f"{MEDIA_TYPE} · {LENGTH} B")
    assert read.words is None
    # The 0019 row itself is untouched and still append-only.
    assert (
        seeded.connection.execute(
            f"SELECT COUNT(*) FROM {ARTIFACTS} WHERE workspace_id = ?",
            (WORKSPACE_ID,),
        ).fetchone()[0]
        == 1
    )


def test_the_frozen_d2_meta_format_covers_1024_zero_and_large_plain_digits() -> None:
    """Owner D2: `<media_type> · <content_length_bytes> B`, plain base-10, no locale."""
    assert art.format_artifact_meta("text/markdown", 1024) == "text/markdown · 1024 B"
    assert art.format_artifact_meta("text/markdown", 0) == "text/markdown · 0 B"
    assert (
        art.format_artifact_meta("application/ld+json", 9_007_199_254_740_993)
        == "application/ld+json · 9007199254740993 B"
    )
    assert art.META_SEPARATOR == " · "


def test_invalid_or_missing_meta_input_follows_the_unavailable_path() -> None:
    for media_type, length in (
        (None, 5),
        (MEDIA_TYPE, None),
        ("Text/Plain", 5),  # not canonical lower-case
        ("text", 5),  # no subtype
        ("text/", 5),
        ("text/markdown; charset=utf-8", 5),  # parameters are not the canonical media type
        (MEDIA_TYPE, -1),
        (MEDIA_TYPE, True),
        (MEDIA_TYPE, 5.0),
    ):
        assert art.format_artifact_meta(media_type, length) == ""  # type: ignore[arg-type]


def test_invalid_meta_input_cannot_complete_a_ready_reference(seeded: m1.Owned) -> None:
    """Invalid input follows the unavailable path; it never creates a ready reference."""
    declare(seeded)
    add_artifact(seeded, media_type="Text/Plain")  # 0019 admits upper-case; canonical input does not
    with refused("invalid_payload"):
        complete(seeded)
    # The revision never became ready and maps no artifact row; the unmapped row leaves the
    # derived answer truthfully interrupted, never a fabricated meta fact.
    assert stored(seeded)[0] == "generating"
    assert stored(seeded)[4] is None
    assert stored(seeded)[7] is None
    assert (
        seeded.connection.execute(
            f"SELECT COUNT(*) FROM {TABLES} WHERE workspace_id = ? AND artifact_id IS NOT NULL",
            (WORKSPACE_ID,),
        ).fetchone()[0]
        == 0
    )
    with refused("interrupted_unknown"):
        view(seeded)


def test_completion_without_the_row_is_missing_object(seeded: m1.Owned) -> None:
    declare(seeded)
    with refused("missing_object"):
        complete(seeded)
    assert stored(seeded)[0] == "generating"


def test_completion_with_a_row_from_another_step_is_missing_object(
    seeded: m1.Owned,
) -> None:
    declare(seeded)
    add_artifact(seeded, run_step_id=None)
    with refused("missing_object"):
        complete(seeded)


def test_one_0019_row_is_named_by_at_most_one_revision(seeded: m1.Owned) -> None:
    declare(seeded)
    add_artifact(seeded)
    complete(seeded)
    declare(seeded, reference_id=OTHER_REFERENCE)
    with refused("invalid_payload"):
        complete(seeded, reference_id=OTHER_REFERENCE)


def test_the_schema_refuses_one_0019_row_named_twice(seeded: m1.Owned) -> None:
    declare(seeded)
    add_artifact(seeded)
    complete(seeded)
    declare(seeded, reference_id=OTHER_REFERENCE)
    with (
        pytest.raises(sqlite3.IntegrityError),
        m18.guarded(seeded),
    ):
        seeded.connection.execute(
            f"UPDATE {TABLES} SET lifecycle = 'ready', artifact_id = ?, "
            "content_digest = ?, content_length_bytes = ?, media_type = ?, "
            "completed_at_us = ? WHERE reference_id = ?",
            (
                ARTIFACT_ID,
                CHECKSUM,
                LENGTH,
                MEDIA_TYPE,
                COMPLETED_AT,
                OTHER_REFERENCE,
            ),
        )


def test_a_replayed_completion_is_idempotent_but_a_different_one_conflicts(
    seeded: m1.Owned,
) -> None:
    declare(seeded)
    add_artifact(seeded)
    first = complete(seeded)
    assert complete(seeded) == first
    add_artifact(seeded, artifact_id="artifact-0002")
    with refused("revision_conflict"):
        complete(seeded, artifact_id="artifact-0002")
    with refused("revision_conflict"):
        fail(seeded)


# --- failure, cancellation and derivation ---------------------------------------------


def test_failure_is_recorded_only_from_a_core_failure_fact(seeded: m1.Owned) -> None:
    declare(seeded)
    with refused("interrupted_unknown"):
        fail(seeded)
    set_step_status(seeded, "failed")
    failed = fail(seeded)
    assert failed.lifecycle == "failed"
    assert failed.artifact_id is None and failed.content_digest is None
    assert view(seeded).state == "failed"
    assert view(seeded).meta == ""
    assert fail(seeded) == failed  # same terminal outcome replay is idempotent
    with refused("revision_conflict"):
        complete(seeded)


def test_cancellation_is_recorded_only_from_a_core_cancellation_fact(
    seeded: m1.Owned,
) -> None:
    declare(seeded)
    with refused("interrupted_unknown"):
        cancel(seeded)
    set_step_status(seeded, "cancelled")
    cancelled = cancel(seeded)
    assert cancelled.lifecycle == "cancelled"
    assert view(seeded).state == "cancelled"
    with refused("revision_conflict"):
        fail(seeded)


def test_a_run_cancellation_derives_cancelled_before_the_writer_records_it(
    seeded: m1.Owned,
) -> None:
    declare(seeded)
    set_run_status(seeded, "cancelled")
    assert view(seeded).state == "cancelled"


def test_a_step_failure_derives_failed_before_the_writer_records_it(
    seeded: m1.Owned,
) -> None:
    declare(seeded)
    set_step_status(seeded, "failed")
    assert view(seeded).state == "failed"


def test_an_attempt_failure_derives_failed(seeded: m1.Owned) -> None:
    declare(seeded)
    set_attempt_outcome(seeded, "failed")
    assert view(seeded).state == "failed"


def test_a_succeeded_step_without_a_row_has_no_truthful_state(seeded: m1.Owned) -> None:
    declare(seeded)
    set_step_status(seeded, "succeeded")
    with refused("interrupted_unknown"):
        view(seeded)


def test_an_uncertain_attempt_has_no_truthful_state(seeded: m1.Owned) -> None:
    declare(seeded)
    set_attempt_outcome(seeded, "uncertain")
    with refused("interrupted_unknown"):
        view(seeded)


def test_an_unmapped_0019_row_has_no_truthful_state(seeded: m1.Owned) -> None:
    declare(seeded)
    add_artifact(seeded)
    with refused("interrupted_unknown"):
        view(seeded)


# --- revision ordering, staleness and late events --------------------------------------


def test_revision_range_order_and_staleness_are_exact(seeded: m1.Owned) -> None:
    declare(seeded)
    with refused("revision_out_of_range"):
        complete(seeded, revision=0)
    with refused("revision_out_of_range"):
        complete(seeded, revision=art.MAX_ARTIFACT_REFERENCE_REVISION + 1)
    with refused("revision_out_of_order"):
        complete(seeded, revision=3)
    with refused("unknown_reference"):
        complete(seeded, revision=2)
    declare(seeded, title="Activity summary revised")
    with refused("stale_revision"):
        complete(seeded, revision=1)


def test_a_late_completion_after_a_newer_revision_never_rewrites(seeded: m1.Owned) -> None:
    declare(seeded)
    add_artifact(seeded)
    complete(seeded)
    declare(seeded, title="Activity summary revised")
    before = stored(seeded, 1)
    with refused("stale_revision"):
        complete(seeded, revision=1)
    with refused("stale_revision"):
        fail(seeded, revision=1)
    assert stored(seeded, 1) == before
    assert view(seeded).revision == 2


def test_a_view_of_an_older_revision_is_stale(seeded: m1.Owned) -> None:
    declare(seeded)
    declare(seeded, title="Activity summary revised")
    with refused("stale_revision"):
        view(seeded, revision=1)
    with refused("unknown_reference"):
        view(seeded, revision=3)
    with refused("revision_out_of_range"):
        view(seeded, revision=0)


def test_a_malformed_reference_and_wrong_workspace_are_invalid(seeded: m1.Owned) -> None:
    for bad in ("", "with space", "x" * 129, "bad/id"):
        with refused("invalid_reference"):
            declare(seeded, reference_id=bad)
    with refused("invalid_reference"):
        art.read_artifact_reference(
            seeded.connection,
            workspace_id="ws:other",
            reference_id=REFERENCE_ID,
            viewer_id=VIEWER,
        )


# --- aborted writes --------------------------------------------------------------------


class Injected(Exception):
    """A failure inside the one fenced transaction."""


def test_an_aborted_declaration_leaves_nothing_visible(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> None:
        raise Injected("before commit")

    l2a.hook_before_commit(monkeypatch, boom)
    with pytest.raises(Injected):
        declare(seeded)
    monkeypatch.undo()
    assert row_count(seeded) == 0
    assert not seeded.connection.in_transaction


def test_an_aborted_completion_leaves_the_revision_generating(
    seeded: m1.Owned, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(seeded)
    add_artifact(seeded)

    def boom() -> None:
        raise Injected("before commit")

    l2a.hook_before_commit(monkeypatch, boom)
    with pytest.raises(Injected):
        complete(seeded)
    monkeypatch.undo()
    assert stored(seeded)[0] == "generating"
    assert stored(seeded)[4] is None
    # The 0019 row exists but no revision maps it: no truthful state, never a false ready.
    with refused("interrupted_unknown"):
        view(seeded)
    assert complete(seeded).lifecycle == "ready"
    assert view(seeded).state == "ready"


def test_the_generic_completion_does_not_ask_whether_the_step_is_still_live(
    seeded: m1.Owned,
) -> None:
    """A row the step produced stays mappable after it settles; liveness is a publisher's."""
    declare(seeded)
    add_artifact(seeded)
    with l2a.writer(seeded) as writer:
        writer.record_step_status(
            run_step_id=STEP_ID, status="succeeded", observed_at_us=BASE_US + 25_000
        )
    assert complete(seeded).lifecycle == "ready"
    assert view(seeded).state == "ready"


def test_the_transaction_local_helpers_commit_only_with_their_caller(
    seeded: m1.Owned,
) -> None:
    """Neither helper opens or ends a transaction of its own."""
    with pytest.raises(Injected), l2a.writer(seeded) as writer:
        art._declare_locked(
            writer.connection,
            workspace_id=WORKSPACE_ID,
            reference_id=REFERENCE_ID,
            run_id=RUN_ID,
            run_step_id=STEP_ID,
            title="Activity summary",
            declared_at_us=DECLARED_AT,
        )
        writer.append_artifact(
            artifact_id=ARTIFACT_ID,
            run_id=RUN_ID,
            run_step_id=STEP_ID,
            artifact_kind="chat.workspace_activity_summary",
            media_type=MEDIA_TYPE,
            content_checksum=CHECKSUM,
            content_length_bytes=LENGTH,
            produced_at_us=PRODUCED_AT,
        )
        completed = art._complete_locked(
            writer.connection,
            workspace_id=WORKSPACE_ID,
            reference_id=REFERENCE_ID,
            revision=1,
            artifact_id=ARTIFACT_ID,
            completed_at_us=COMPLETED_AT,
        )
        assert completed.lifecycle == "ready"
        assert writer.connection.in_transaction
        raise Injected("the caller's transaction fails")
    assert row_count(seeded) == 0
    assert seeded.connection.execute(f"SELECT COUNT(*) FROM {ARTIFACTS}").fetchone()[0] == 0


# --- read authorisation and reopen -----------------------------------------------------


def _ready(holder: m1.Owned) -> None:
    declare(holder)
    add_artifact(holder)
    complete(holder)


def test_the_viewer_authorisation_is_rechecked_on_every_read(seeded: m1.Owned) -> None:
    _ready(seeded)
    assert view(seeded).state == "ready"
    with refused("unauthorised"):
        view(seeded, viewer="someone-else")
    with refused("unauthorised"):
        view(seeded, viewer=None)
    with refused("unauthorised"):
        view(seeded, viewer="")
    assert view(seeded).state == "ready"


def test_an_authorised_reopen_reads_the_committed_reference_back(
    seeded: m1.Owned,
) -> None:
    _ready(seeded)
    seeded.connection.close()  # the reopen is a fresh connection, as a restarted reader is
    with closing(open_database(seeded.path, OpenMode.READ_ONLY)) as reopened:
        read = art.read_artifact_reference(
            reopened,
            workspace_id=WORKSPACE_ID,
            reference_id=REFERENCE_ID,
            viewer_id=VIEWER,
        )
        assert read.state == "ready"
        assert read.meta == f"{MEDIA_TYPE} · {LENGTH} B"
        with refused("unauthorised"):
            art.read_artifact_reference(
                reopened,
                workspace_id=WORKSPACE_ID,
                reference_id=REFERENCE_ID,
                viewer_id="revoked-user",
            )


def test_another_workspace_never_resolves_this_reference(tmp_path: Path) -> None:
    other_path = tmp_path / "other-workspace.sqlite"
    materialise_phase0_baseline(other_path)
    m1.bootstrap_and_migrate(other_path, workspace_id="ws:other")
    with closing(sqlite3.connect(other_path)) as other, refused("unknown_reference"):
        art.read_artifact_reference(
            other,
            workspace_id="ws:other",
            reference_id=REFERENCE_ID,
            viewer_id=VIEWER,
        )


# --- the disabled default and the absence of fabricated success ------------------------


def test_the_module_is_not_registered_or_wired() -> None:
    root = Path(__file__).resolve().parents[5]
    # The only modules allowed to import the foundation are the disabled summary family's
    # composition, writer and reporting window; none is referenced by any route, handler,
    # registry or wire module (the family's own guard proves that).
    allowed_importers = {
        "chat_workspace_activity_summary.py",
        "chat_summary_artifact.py",
        "summary_reporting_window.py",
    }
    hits = [
        path
        for path in root.joinpath("packages/omnivia-core-runtime/src").rglob("*.py")
        if "chat_artifact_reference" in path.read_text(encoding="utf-8")
        and path.name not in ({"chat_artifact_reference.py"} | allowed_importers)
    ]
    assert hits == []
    registry = root / "packages/omnivia-core-runtime/src/omnivia_core_runtime/service/chat_part_registry.py"
    source = registry.read_text(encoding="utf-8")
    assert "PART_REGISTRY_VERSION: Final = 6" in source
    assert "artifact.card" in source


def test_no_fabricated_success_is_possible(seeded: m1.Owned) -> None:
    """A ready claim needs the mapped row; without it the writer refuses and the view agrees."""
    declare(seeded)
    with refused("missing_object"):
        complete(seeded)
    assert stored(seeded)[0] == "generating"
    with refused("interrupted_unknown"):
        # A row appears without a mapping: no truthful state, never a fabricated ready.
        add_artifact(seeded)
        view(seeded)
