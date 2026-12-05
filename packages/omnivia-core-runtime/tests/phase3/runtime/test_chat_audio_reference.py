"""R151 row 23: governed audio custody on the capture, staging and reference route.

Synthetic bytes in a scratch workspace: capture over `evidence.capture`, stage with
`StageAttachment`, then the F1 resolve and range reads, and the `media.asset` part
`SubmitMessage` writes beside the audio attachment. Nothing here plays anything.
"""

# ruff: noqa: F811

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_chat_attachment_lifecycle as d7
import test_chat_attachment_submission as sub
import test_chat_attachments as att
import test_chat_document_reference as ref
import test_chat_offline_queue as gb05
import test_evidence_capture_vertical as cap
import test_evidence_staged_audio as staged
import test_v06_5_s0_mutation_foundation as s0
from omnivia_core_runtime.service import chat_submit
from omnivia_core_runtime.storage import chat, chat_attachments
from omnivia_core_runtime.workspace.blob_publication import blob_path
from test_chat_attachments import _refused, _seed_file
from test_chat_offline_queue import owned, seeded  # noqa: F401  (pytest fixtures)
from test_chat_submit_message_resolver import PRINCIPAL, WORKSPACE_ID, _counts

from omnivia_core.contracts.v1 import (
    ErrorResponseEnvelope,
    SuccessResponseEnvelope,
    evidence_audio_signature_matches,
)

MIB = 1024 * 1024
EVIDENCE = "omnivia_evidence_artifacts"
_FILL = bytes((index * 31 + 7) % 256 for index in range(2000))

#: One synthetic object per admitted type, each verifying as it: filler is its media.
AUDIO = {
    # RIFF/WAVE and the start of a `fmt ` chunk.
    "audio/wav": b"RIFF" + (2012).to_bytes(4, "little") + b"WAVEfmt " + _FILL,
    # One Opus stream in whole pages.
    "audio/ogg": staged.audio(2028, "audio/ogg"),
    # A 24-byte `ftyp` box, a movie of one sound track, then media data to the end.
    "audio/mp4": staged.HEADS["audio/mp4"] + _FILL,
    # An ID3v2.4 tag of ten bytes, then a Layer III frame header.
    "audio/mpeg": b"ID3\x04\x00\x00\x00\x00\x00\x0a"
    + bytes(10)
    + b"\xff\xfb\x90\x00"
    + _FILL,
}


@pytest.fixture
def svc(seeded: Any) -> Any:
    return att._service(seeded)


@pytest.fixture
def router(svc: Any) -> Any:
    """The production capture and search path over the chat harness's workspace."""
    return cap.build_dispatcher(svc, principal=PRINCIPAL, workspace_id=WORKSPACE_ID)


def _capture(
    router: Any,
    media_type: str,
    content: bytes,
    *,
    key: str = "audio-1",
    **overrides: Any,
) -> Any:
    fields: dict[str, Any] = {
        "source_native_id": "recording-1",
        "media_type": media_type,
        "text": None,
        "content_base64": base64.b64encode(content).decode("ascii"),
        "content_length_bytes": len(content),
        "content_checksum": att._digest(content),
    }
    fields.update(overrides)
    return router.dispatch(
        cap.capture_request(
            request_id=f"req-{key}", key=key, workspace_id=WORKSPACE_ID, **fields
        )
    )


def _stored(svc: Any) -> tuple[int, int]:
    """Evidence rows and published objects: what a refused capture must not move."""
    return cap.count(svc, EVIDENCE), sum(
        path.is_file() for path in svc.layout.blobs_path.rglob("*")
    )


# --- capture, staging, resolve and ranged reads ----------------------------------------


@pytest.mark.parametrize("media_type", sorted(AUDIO))
def test_captured_audio_stages_resolves_and_reads_back_in_ranges(
    svc: Any, router: Any, media_type: str
) -> None:
    content = AUDIO[media_type]
    result = cap.captured(_capture(router, media_type, content))
    revision = att._digest(content)
    assert (
        result.media_type,
        result.content_checksum,
        result.content_length_bytes,
    ) == (
        media_type,
        revision,
        len(content),
    )
    # The same key replays, and the same source under a new key is the same evidence.
    assert cap.captured(_capture(router, media_type, content)) == result
    again = cap.captured(_capture(router, media_type, content, key="audio-2"))
    assert (again.evidence_id, again.capture_disposition) == (
        result.evidence_id,
        "already_captured",
    )
    # Findable by its source identity; its bytes are never indexed as words.
    assert cap.found(router, "recording-1", workspace_id=WORKSPACE_ID) == (
        result.evidence_id,
    )
    assert (
        cap.found(
            router,
            "RIFF" if media_type == "audio/wav" else "ftypM4A",
            workspace_id=WORKSPACE_ID,
        )
        == ()
    )

    reference = result.evidence_id
    assert isinstance(
        att._stage(svc, reference, command_id="cmd-stage-audio"),
        SuccessResponseEnvelope,
    )
    assert ref._resolved(svc, reference, revision) == {
        "revalidation": {
            "kind": "attachment",
            "referenceId": reference,
            "outcome": "valid",
            "sourceRevision": revision,
        },
        "mediaType": media_type,
        "sizeBytes": len(content),
    }

    pieces, offset = [], 0
    while offset < len(content):
        answer = ref._read(svc, reference, revision, offset, 700)
        assert (answer["mediaType"], answer["sizeBytes"], answer["offset"]) == (
            media_type,
            len(content),
            offset,
        )
        piece = ref._bytes(answer)
        assert len(piece) == min(700, len(content) - offset)
        pieces.append(piece)
        offset += len(piece)
    assert len(pieces) >= 3 and b"".join(pieces) == content
    assert (
        ref._bytes(ref._read(svc, reference, revision, len(content) - 1, 700))
        == content[-1:]
    )
    # At or past the end: valid and empty beside the size, an adapter's unsatisfiable range.
    for start in (len(content), len(content) + 1, 2**53 - 1):
        answer = ref._read(svc, reference, revision, start, 1)
        assert (ref._bytes(answer), answer["sizeBytes"]) == (b"", len(content))


def test_audio_over_one_mebibyte_is_read_in_bounded_ranges(svc: Any) -> None:
    """A large object another lane holds is range-read, however it was written."""
    content = AUDIO["audio/wav"] + bytes(MIB)
    revision = ref._staged(svc, "audio-long", content, media_type="audio/wav")
    first = ref._bytes(ref._read(svc, "audio-long", revision, 0, MIB))
    rest = ref._bytes(ref._read(svc, "audio-long", revision, MIB, MIB))
    assert (len(first), len(rest), first + rest) == (MIB, len(content) - MIB, content)
    _refused(
        ref._ask(svc, ref.READ, "audio-long", revision, offset=0, length=MIB + 1),
        "invalid_request",
    )


# --- refused before publication --------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        pytest.param(
            {"media_type": "audio/ogg"}, "invalid_request", id="type-signature-mismatch"
        ),
        pytest.param({"media_type": "video/mp4"}, "invalid_request", id="video"),
        pytest.param(
            {"content_checksum": "sha256:" + "0" * 64},
            "invalid_request",
            id="digest-mismatch",
        ),
        pytest.param(
            {"content_length_bytes": 7}, "invalid_request", id="size-mismatch"
        ),
        pytest.param({"content_checksum": None}, "invalid_request", id="no-digest"),
        pytest.param({"content_length_bytes": None}, "invalid_request", id="no-size"),
        pytest.param(
            {"content_base64": "not base64!"}, "invalid_request", id="malformed-base64"
        ),
        pytest.param(
            {"content_base64": None, "text": "RIFF....WAVE"},
            "invalid_request",
            id="text-form",
        ),
        pytest.param(
            {"content_base64": "A" * (4 * ((MIB + 2) // 3) + 4)},
            "size_limit_exceeded",
            id="too-large",
        ),
    ],
)
def test_audio_capture_refuses_before_anything_is_published(
    svc: Any, router: Any, overrides: dict[str, Any], code: str
) -> None:
    before = _stored(svc)
    fields = dict(overrides)
    response = _capture(
        router, fields.pop("media_type", "audio/wav"), AUDIO["audio/wav"], **fields
    )
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == code
    assert (
        "RIFF" not in response.error.message and "sha256" not in response.error.message
    )
    assert _stored(svc) == before


# --- StageAttachment proves audio again, whichever lane wrote the evidence --------------


@pytest.mark.parametrize(
    ("content", "seed"),
    [
        pytest.param(AUDIO["audio/ogg"], {}, id="another-container"),
        pytest.param(b"plain words", {}, id="text"),
        pytest.param(
            AUDIO["audio/wav"],
            {"checksum": "sha256:" + "0" * 64},
            id="recorded-digest-differs",
        ),
    ],
)
def test_staging_refuses_audio_that_does_not_match_its_record(
    svc: Any, content: bytes, seed: dict[str, Any]
) -> None:
    _seed_file(svc, "audio-bad", content, media_type="audio/wav", **seed)
    response = att._stage(svc, "audio-bad")
    _refused(response, "conflict")
    assert response.error.message == chat_submit._ATTACHMENT_AUDIO
    assert att._row(svc, "audio-bad") is None


@pytest.mark.parametrize(
    ("media_type", "seed", "alter"),
    [
        pytest.param("video/mp4", {}, False, id="video"),
        pytest.param("audio/aac", {}, False, id="unlisted-audio"),
        pytest.param("audio/mp4", {"publish": False}, False, id="no-bytes"),
        pytest.param("audio/mp4", {}, True, id="substituted-bytes"),
        pytest.param(
            "audio/mp4",
            {"declared_length": len(AUDIO["audio/mp4"]) - 1},
            False,
            id="recorded-length-short",
        ),
        pytest.param(
            "audio/mp4",
            {"declared_length": len(AUDIO["audio/mp4"]) + 1},
            False,
            id="recorded-length-long",
        ),
    ],
)
def test_staging_refuses_unusable_audio(
    svc: Any, media_type: str, seed: dict[str, Any], alter: bool
) -> None:
    content = AUDIO["audio/mp4"]
    _seed_file(svc, "audio-bad", content, media_type=media_type, **seed)
    if alter:  # same length and signature: only the re-hash sees it
        blob_path(svc.layout.blobs_path, att._digest(content)).write_bytes(
            content[:-1] + b"X"
        )
    _refused(att._stage(svc, "audio-bad"), "conflict")
    assert att._row(svc, "audio-bad") is None


def _theora(sequence: int, flags: int, serial: int) -> bytes:
    identification = b"\x80theora" + bytes(35)
    return staged.ogg_page(sequence, flags, [42], identification, serial=serial)


_OPUS_BEGINS = staged.HEADS["audio/ogg"]
_OPUS_ENDS = staged.ogg_page(1, 0x04, [1], b"a")


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        pytest.param(
            "audio/mp4",
            staged.movie(staged.track(b"vide", b"avc1")) + _FILL,
            id="mp4-video-only",
        ),
        pytest.param(
            "audio/mp4",
            staged.movie(staged.track(), staged.track(b"vide", b"avc1")) + _FILL,
            id="mp4-audio-and-video",
        ),
        pytest.param(
            "audio/mp4",
            staged.movie(staged.track(b"soun", b"avc1")) + _FILL,
            id="mp4-video-entry-in-a-sound-track",
        ),
        pytest.param(
            "audio/mp4",
            staged.movie(staged.track(b"soun", b"enca")) + _FILL,
            id="mp4-encrypted-entry",
        ),
        pytest.param(
            "audio/mp4",
            staged.movie(staged.track(b"soun", b"zzzz")) + _FILL,
            id="mp4-unknown-entry",
        ),
        pytest.param(
            "audio/mp4", staged.HEADS["audio/mp4"][:24], id="mp4-without-a-movie"
        ),
        pytest.param("audio/ogg", _theora(0, 0x06, 1), id="ogg-video-only"),
        pytest.param(
            "audio/ogg",
            _OPUS_BEGINS + _theora(0, 0x02, 2) + _OPUS_ENDS + _theora(1, 0x04, 2),
            id="ogg-audio-and-video",
        ),
        pytest.param("audio/ogg", _OPUS_BEGINS, id="ogg-without-an-ending-page"),
        pytest.param(
            "audio/ogg",
            # Cut between two whole pages: every page left is true to its checksum.
            staged.audio(150_000, "audio/ogg").rpartition(b"OggS")[0],
            id="ogg-cut-between-pages",
        ),
    ],
)
def test_staging_refuses_audio_another_writer_recorded_that_capture_refuses(
    svc: Any, router: Any, media_type: str, content: bytes
) -> None:
    """Each opens as its type does, so only the whole-object policy tells it apart."""
    assert evidence_audio_signature_matches(media_type, content, len(content))
    before = _stored(svc)
    captured = _capture(router, media_type, content)
    assert isinstance(captured, ErrorResponseEnvelope), captured
    assert (captured.error.code, _stored(svc)) == ("invalid_request", before)
    _seed_file(svc, "audio-foreign", content, media_type=media_type)
    counts = _counts(svc)
    response = att._stage(svc, "audio-foreign")
    _refused(response, "conflict")
    assert response.error.message == chat_submit._ATTACHMENT_AUDIO
    assert _counts(svc) == counts and att._row(svc, "audio-foreign") is None


# --- the staging size bounds, per media type --------------------------------------------


@pytest.mark.parametrize(
    ("media_type", "size", "admitted"),
    [
        *((media_type, 32 * MIB, True) for media_type in sorted(AUDIO)),
        *((media_type, 32 * MIB + 1, False) for media_type in sorted(AUDIO)),
        ("application/pdf", 25 * MIB, True),
        ("application/pdf", 25 * MIB + 1, False),
    ],
)
def test_staging_admits_audio_to_32_mib_and_other_files_to_25_mib(
    svc: Any, media_type: str, size: int, admitted: bool
) -> None:
    """The bytes are real and published, so past a bound only the size refuses them.

    One object of `size` per case, padded in a single allocation.
    """
    content = (
        # An Ogg stream cannot be padded: its object is whole pages to the ending one.
        staged.audio(size, media_type)
        if media_type == "audio/ogg"
        else AUDIO.get(media_type, b"%PDF-1.7\n").ljust(size, b"\0")
    )
    _seed_file(svc, "file-bound", content, media_type=media_type)
    del content
    before = _counts(svc)
    response = att._stage(svc, "file-bound")
    if admitted:
        assert isinstance(response, SuccessResponseEnvelope), response
        assert att._written(before, _counts(svc)) == {att.STAGED: 1}
    else:
        _refused(response, "conflict")
        assert response.error.message == chat_submit._ATTACHMENT_TOO_LARGE
        assert _counts(svc) == before and att._row(svc, "file-bound") is None


def test_a_32_mib_recording_keeps_its_staged_facts_across_a_reopen(
    tmp_path: Path,
) -> None:
    """The whole route at the bound: staged capture, `StageAttachment`, both reads."""
    path = tmp_path / "r151-audio-bound.sqlite"
    s0.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        gb05._seed_restart_workspace(holder)
        service = att._service(holder)
        content = AUDIO["audio/wav"].ljust(32 * MIB, b"\0")
        revision = att._digest(content)
        request = cap.capture_request(
            request_id="req-bound",
            key="audio-bound",
            workspace_id=WORKSPACE_ID,
            source_native_id="recording-bound",
            media_type="audio/wav",
            text=None,
            content_length_bytes=len(content),
            content_checksum=revision,
        )
        router = cap.build_dispatcher(
            service, principal=PRINCIPAL, workspace_id=WORKSPACE_ID
        )
        held = cap.captured(staged.Staging(router).record(request, content)).evidence_id
        del content
        response = att._stage(
            service,
            held,
            command_id="cmd-stage-bound",
            displayName="/home/me/Team call.wav",
        )
        assert isinstance(response, SuccessResponseEnvelope), response
    finally:
        holder.connection.close()

    reopened = m1.take_ownership(path)
    try:
        service = att._service(reopened)
        row = att._row(service, held)
        assert row is not None and row.display_name == "Team call.wav"
        # The list's closed summary has no name member: only an authorised resolve
        # returns the stored name (R151.D13).
        assert d7._listed(service)["attachments"] == [
            d7._summary(
                held,
                revision,
                "active",
                "available",
                mediaType="audio/wav",
                sizeBytes=32 * MIB,
            )
        ]
        assert ref._resolved(service, held, revision) == {
            "revalidation": {
                "kind": "attachment",
                "referenceId": held,
                "outcome": "valid",
                "sourceRevision": revision,
            },
            "mediaType": "audio/wav",
            "sizeBytes": 32 * MIB,
            "displayName": "Team call.wav",
        }
    finally:
        reopened.connection.close()


# --- the `media.asset` part a submit writes beside audio --------------------------------


def _asset(revision: str, media_type: str, size: int) -> dict[str, Any]:
    """The payload Platform decodes, spelled out here rather than asked of Core."""
    return {
        "resourceRef": "aud:" + revision.removeprefix("sha256:"),
        "title": f"{media_type} \u00b7 {size} B",
        "mediaType": media_type,
        "byteSize": size,
    }


def _attached(reference_id: str, revision: str, media_type: str, size: int) -> dict[str, Any]:
    return {
        "attachmentReference": att._ref(reference_id, revision),
        "mediaType": media_type,
        "sizeBytes": size,
    }


def _shape(parts: list[chat.MessagePart]) -> list[tuple[Any, ...]]:
    return [(p.part_index, p.part_type, p.provenance, p.visibility) for p in parts]


@pytest.mark.parametrize("media_type", sorted(AUDIO))
def test_submitted_audio_gains_one_media_asset_the_provider_never_sees(
    svc: Any, router: Any, media_type: str
) -> None:
    content = AUDIO[media_type]
    revision = att._digest(content)
    held = cap.captured(_capture(router, media_type, content)).evidence_id
    assert isinstance(
        att._stage(svc, held, command_id="cmd-stage-audio"), SuccessResponseEnvelope
    )
    head = sub._head(svc)
    first = sub._submit(svc, [att._ref(held)], head=head)
    assert isinstance(first, SuccessResponseEnvelope), first

    parts = sub._parts(svc, "cmd-c7a-submit.msg")
    assert _shape(parts) == [
        (0, "text", "human", "standard"),
        (1, "attachment", "human", "standard"),
        (2, "media.asset", "system", "standard"),
    ]
    assert dict(parts[1].payload) == _attached(held, revision, media_type, len(content))
    # Exactly these four fields: no `durationMs`, reference, revision, byte, path or URL.
    assert dict(parts[2].payload) == _asset(revision, media_type, len(content))

    # A replay answers from the stored outcome: no second sibling.
    before = _counts(svc)
    replay = sub._submit(svc, [att._ref(held)], head=head)
    assert isinstance(replay, SuccessResponseEnvelope)
    assert replay.result == first.result
    assert sub._only_replayed(before, _counts(svc))

    provider = sub._Provider()
    job_id = sub._executor(svc, provider).execute_next()
    assert job_id == "cmd-c7a-submit.gen"
    assert sub._job_outcome(svc, job_id)[:2] == ("succeeded", None)
    (request,) = provider.requests
    assert sub._plain(request.messages[-1]["parts"]) == [
        {"kind": "text", "text": "look at these"},
        {"kind": "file", "attachmentReference": att._ref(held, revision)},
    ]
    wire = json.dumps(request.to_wire())
    assert "aud:" not in wire and "media.asset" not in wire
    assert f"{len(content)} B" not in wire
    (attempt,) = svc.connection.execute(
        "SELECT generation_attempt_id FROM omnivia_chat_generation_attempts"
    ).fetchone()
    manifest = chat.read_request_manifest(
        svc.connection, workspace_id=WORKSPACE_ID, generation_attempt_id=attempt
    )
    assert manifest is not None
    sent = next(
        message
        for message in manifest.manifest_body["modelVisible"]["messages"]
        if message["messageId"] == "cmd-c7a-submit.msg"
    )
    assert [part["partType"] for part in sent["parts"]] == ["text", "attachment"]


def test_a_recording_captured_in_chunks_attaches_and_gains_its_media_asset(
    svc: Any, router: Any
) -> None:
    """The staged route settles ordinary evidence, so everything after it is unchanged."""
    content = staged.audio(2 * MIB + 5)
    revision = att._digest(content)
    request = cap.capture_request(
        request_id="req-staged",
        key="audio-staged",
        workspace_id=WORKSPACE_ID,
        source_native_id="recording-chunks",
        media_type="audio/wav",
        text=None,
        content_length_bytes=len(content),
        content_checksum=revision,
    )
    held = cap.captured(staged.Staging(router).record(request, content)).evidence_id

    assert isinstance(
        att._stage(svc, held, command_id="cmd-stage-audio"), SuccessResponseEnvelope
    )
    tail = ref._read(svc, held, revision, 2 * MIB, MIB)
    assert (ref._bytes(tail), tail["sizeBytes"]) == (content[2 * MIB :], len(content))
    response = sub._submit(svc, [att._ref(held)])
    assert isinstance(response, SuccessResponseEnvelope), response
    parts = sub._parts(svc, "cmd-c7a-submit.msg")
    assert [part.part_type for part in parts] == ["text", "attachment", "media.asset"]
    assert dict(parts[2].payload) == _asset(revision, "audio/wav", len(content))


def test_each_audio_attachment_is_followed_by_its_own_asset_in_request_order(
    svc: Any,
) -> None:
    files = {
        "note": ("text/plain", b"plain words"),
        "clip-ogg": ("audio/ogg", AUDIO["audio/ogg"]),
        "doc": ("text/markdown", b"# heading"),
        "clip-wav": ("audio/wav", AUDIO["audio/wav"]),
    }
    revisions = {
        name: ref._staged(svc, name, content, media_type=media_type)
        for name, (media_type, content) in files.items()
    }
    response = sub._submit(svc, [att._ref(name) for name in files])
    assert isinstance(response, SuccessResponseEnvelope), response

    parts = sub._parts(svc, "cmd-c7a-submit.msg")
    assert [part.part_index for part in parts] == list(range(7))
    assert [(part.part_type, dict(part.payload)) for part in parts[1:]] == [
        ("attachment", _attached("note", revisions["note"], "text/plain", 11)),
        ("attachment", _attached("clip-ogg", revisions["clip-ogg"], "audio/ogg", 2028)),
        ("media.asset", _asset(revisions["clip-ogg"], "audio/ogg", 2028)),
        ("attachment", _attached("doc", revisions["doc"], "text/markdown", 9)),
        ("attachment", _attached("clip-wav", revisions["clip-wav"], "audio/wav", 2016)),
        ("media.asset", _asset(revisions["clip-wav"], "audio/wav", 2016)),
    ]
    assert parts[6].payload["title"] == "audio/wav \u00b7 2016 B"
    assert [part.provenance for part in parts] == [
        "human",
        "human",
        "human",
        "system",
        "human",
        "human",
        "system",
    ]


def test_a_drained_audio_turn_keeps_its_asset_across_a_reopen(tmp_path: Path) -> None:
    path = tmp_path / "r151-media-asset.sqlite"
    s0.materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path)
    holder = m1.take_ownership(path)
    try:
        gb05._seed_restart_workspace(holder)
        gb05._give_principal_a_view_state(holder)
        service = att._service(holder)
        revision = ref._staged(service, "clip", AUDIO["audio/mp4"], media_type="audio/mp4")
        queued = sub._enqueue(service, [att._ref("clip")])
        assert isinstance(queued, SuccessResponseEnvelope), queued
        # The queue row holds the reference only; the Message and its parts come at drain.
        assert sub._queue_row(service).references == sub._tagged(("clip", revision))
        drained = sub._drain(service, [att._ref("clip", revision)])
        assert isinstance(drained, SuccessResponseEnvelope), drained
        stored = sub._parts(service, "cmd-c7a-drain.msg")
    finally:
        holder.connection.close()

    reopened = m1.take_ownership(path)
    try:
        service = att._service(reopened)
        assert sub._parts(service, "cmd-c7a-drain.msg") == stored
        snapshot = gb05._snapshot(service, request_id="req-r151-media-asset")
        (message,) = [
            item
            for item in snapshot["path"]["messages"]
            if item["messageId"] == "cmd-c7a-drain.msg"
        ]
        assert message["role"] == "user"
        assert [
            (part["index"], part["type"], part["provenance"]) for part in message["parts"]
        ] == [(0, "text", "human"), (1, "attachment", "human"), (2, "media.asset", "system")]
        assert dict(message["parts"][2]["payload"]) == _asset(
            revision, "audio/mp4", len(AUDIO["audio/mp4"])
        )
    finally:
        reopened.connection.close()


def test_audio_whose_revision_is_not_its_digest_writes_nothing(svc: Any) -> None:
    """Only a forged stage gets here: `StageAttachment` refuses this pairing."""
    content = AUDIO["audio/wav"]
    revision = _seed_file(
        svc, "audio-forged", content, media_type="audio/wav", checksum="md5:" + "0" * 32
    )
    with att._fenced(svc):
        att._raw_stage(svc, "audio-forged", revision=revision, digest=att._digest(content))
    before = _counts(svc)
    response = sub._submit(svc, [att._ref("audio-forged")])
    _refused(response, "conflict")
    assert response.error.message == chat_submit._ATTACHMENT_AUDIO
    assert att._written(before, _counts(svc)) == {}


# --- every range is authorised again ----------------------------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("label", "permission_denied"),
        ("tombstone", "not_found"),
        ("remove", "not_found"),
        ("expire", "retention_expired"),
        ("unlink", "not_found"),
        ("alter", "not_found"),
    ],
)
def test_a_later_audio_range_is_refused_once_authority_or_source_changes(
    svc: Any, change: str, reason: str
) -> None:
    content = AUDIO["audio/mpeg"]
    revision = ref._staged(svc, "audio-live", content, media_type="audio/mpeg")
    assert ref._bytes(ref._read(svc, "audio-live", revision, 0, 100)) == content[:100]

    target = blob_path(svc.layout.blobs_path, revision)
    if change == "label":
        ref._label(svc, "audio-live")
    elif change == "tombstone":
        att._tombstone(svc, "audio-live")
    elif change == "remove":
        assert isinstance(
            sub._remove(svc, "audio-live", command_id="cmd-remove-live"),
            SuccessResponseEnvelope,
        )
    elif change == "expire":
        row = att._row(svc, "audio-live")
        assert row is not None
        with att._fenced(svc):
            assert (
                chat_attachments.expire_abandoned_stages(
                    svc.connection,
                    workspace_id=WORKSPACE_ID,
                    now_us=row.updated_at_us + chat_attachments.STAGING_EXPIRY_US,
                )
                == 1
            )
    elif change == "unlink":
        target.unlink()
    else:
        target.chmod(0o600)
        target.write_bytes(content[:-1] + b"X")

    # `_refusal` also holds that no media type, size or byte comes with the reason.
    assert ref._refusal(ref._read(svc, "audio-live", revision, 100, 100)) == reason
    assert ref._refusal(ref._resolved(svc, "audio-live", revision)) == reason


def test_an_audio_range_is_held_to_actor_workspace_conversation_and_revision(
    svc: Any,
) -> None:
    mine = ref._staged(svc, "audio-mine", AUDIO["audio/ogg"], media_type="audio/ogg")
    theirs = _seed_file(svc, "audio-theirs", AUDIO["audio/wav"], media_type="audio/wav")
    video = _seed_file(svc, "video", AUDIO["audio/mp4"], media_type="video/mp4")
    with att._fenced(svc):
        att._raw_stage(
            svc, "audio-theirs", revision=theirs, digest=theirs, actor_id="actor-other"
        )
        att._raw_stage(svc, "video", revision=video, digest=video)
    ref._other_conversation(svc)

    assert ref._refusal(ref._read(svc, "audio-theirs", theirs, 0, 5)) == "not_found"
    assert (
        ref._refusal(
            ref._read(
                svc, "audio-mine", mine, 0, 5, conversationId=ref.OTHER_CONVERSATION
            )
        )
        == "not_found"
    )
    assert (
        ref._refusal(ref._read(svc, "audio-mine", theirs, 0, 5))
        == "source_revision_unavailable"
    )
    # No video is read, even where a row says it was staged.
    assert ref._refusal(ref._read(svc, "video", video, 0, 5)) == "target_incompatible"
    for fields in (
        {"actorId": "actor-other"},
        {"workspaceId": "ws-other"},
        # One range as two integers: no HTTP syntax and no list of ranges.
        {"range": "bytes=0-4,10-14"},
        {"offset": [0, 10]},
        {"offset": "bytes=0-4"},
    ):
        request = {"offset": 0, "length": 5} | fields
        _refused(
            ref._ask(svc, ref.READ, "audio-mine", mine, **request), "invalid_request"
        )


# --- the signature itself ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        pytest.param("audio/wav", b"RIFF\x00\x00\x00\x00AVI LIST", id="riff-video"),
        pytest.param("audio/wav", b"RIFF\x00\x00\x00\x00WAV", id="short-wav"),
        pytest.param("audio/ogg", b"OggS\x01" + bytes(40), id="ogg-version"),
        pytest.param("audio/ogg", b"OggS\x00" + bytes(20), id="short-ogg-page"),
        pytest.param(
            "audio/mp4",
            (4096).to_bytes(4, "big") + b"ftypM4A " + bytes(40),
            id="ftyp-past-the-end",
        ),
        pytest.param(
            "audio/mp4",
            (18).to_bytes(4, "big") + b"ftypM4A " + bytes(40),
            id="ftyp-ragged",
        ),
        pytest.param(
            "audio/mpeg",
            b"ID3\x04\x00\x00\x00\x00\x00\x0a" + bytes(10),
            id="tag-and-nothing-else",
        ),
        pytest.param(
            "audio/mpeg",
            b"ID3\x04\x00\x00\x80\x00\x00\x00" + bytes(40),
            id="tag-size-not-synchsafe",
        ),
        pytest.param("audio/mpeg", b"\xff\xf1\x50\x80" + bytes(40), id="adts-aac"),
        pytest.param("audio/mpeg", "text".encode("utf-16"), id="utf-16-text"),
        pytest.param("audio/mpeg", b"\xff\xfb\xf0\x00" + bytes(40), id="bad-bitrate"),
        pytest.param(
            "audio/mpeg", b"\xff\xfb\x9c\x00" + bytes(40), id="reserved-sample-rate"
        ),
        pytest.param(
            "audio/mpeg", b"\xff\xeb\x90\x00" + bytes(40), id="reserved-version"
        ),
        pytest.param("audio/mpeg", b"", id="empty"),
        pytest.param("video/mp4", AUDIO["audio/mp4"], id="not-an-audio-type"),
    ],
)
def test_a_signature_that_is_not_the_stated_type_does_not_match(
    media_type: str, content: bytes
) -> None:
    assert not evidence_audio_signature_matches(media_type, content, len(content))


@pytest.mark.parametrize(
    "brand",
    ["avif", "avis", "heic", "heim", "heis", "heix", "hevc", "hevx", "mif1", "msf1"],
)
def test_an_image_in_the_mp4_family_is_not_mp4_audio(
    svc: Any, router: Any, brand: str
) -> None:
    """A HEIF or AVIF image opens with the same `ftyp` box; its major brand says so."""
    content = AUDIO["audio/mp4"].replace(b"ftypM4A ", b"ftyp" + brand.encode(), 1)
    assert not evidence_audio_signature_matches("audio/mp4", content[:64], len(content))
    before = _stored(svc)
    response = _capture(router, "audio/mp4", content)
    assert isinstance(response, ErrorResponseEnvelope), response
    assert (response.error.code, _stored(svc)) == ("invalid_request", before)
    # And staging refuses it where another lane recorded it as audio.
    _seed_file(svc, "audio-image", content, media_type="audio/mp4")
    _refused(att._stage(svc, "audio-image"), "conflict")


@pytest.mark.parametrize("media_type", sorted(AUDIO))
def test_each_synthetic_object_matches_only_its_own_type_from_its_opening(
    media_type: str,
) -> None:
    content = AUDIO[media_type]
    for stated in AUDIO:
        assert evidence_audio_signature_matches(stated, content[:64], len(content)) is (
            stated == media_type
        )
    # A bare frame with no ID3 tag is MPEG audio too.
    assert evidence_audio_signature_matches("audio/mpeg", b"\xff\xfb\x90\x00", 4)
