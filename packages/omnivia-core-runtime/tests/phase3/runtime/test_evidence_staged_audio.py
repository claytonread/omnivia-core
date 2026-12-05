"""R151 row 23: the staged audio capture, from the local control to the one capture path.

Synthetic bytes in a scratch workspace, over the production composition
`test_evidence_capture_vertical` assembles: the real job family and its staged
dispatch, the authorization seam, the mutation coordinator, blob publication and the
projection barrier, and for the wire cases the real local socket server and client.
Only the staging area's clock is replaced, to move its expiry. One case drives the
installed CLI against a managed-start service. Nothing here decodes or plays audio.
"""

# ruff: noqa: F811

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
import test_evidence_capture_vertical as cap
import test_managed_start as managed
from omnivia_core_client import (
    Deadline,
    LocalControlRefused,
    LocalIpcTransport,
    TransportError,
    capture_staged_audio,
)
from omnivia_core_runtime.service.evidence_upload import (
    MAXIMUM_OPEN_UPLOADS,
    UPLOAD_LIFETIME_SECONDS,
    StagedCapture,
    StagedStep,
    StagedUploads,
)
from omnivia_core_runtime.service.local_control import (
    LOCAL_CONTROL_VERSION,
    MAXIMUM_UPLOAD_CHUNK_BYTES,
    LocalControlError,
    LocalControlRefusal,
    decode_local_control,
)
from omnivia_core_runtime.service.ovc1 import MAXIMUM_JSON_BYTES, encode_frame
from omnivia_core_runtime.service.transport import LocalSocketServer
from omnivia_core_runtime.workspace.layout import WorkspaceLayout
from test_engineering_memory_cli import home  # noqa: F401  (pytest fixture)
from test_evidence_capture_vertical import owned  # noqa: F401  (pytest fixture)

from omnivia_core.contracts.v1 import (
    EVIDENCE_CAPTURE_MAX_AUDIO_BYTES,
    ErrorResponseEnvelope,
    RequestEnvelope,
    ResponseEnvelope,
    codec,
)
from omnivia_core.contracts.v1.semantics_evidence import _ogg_page_checksum

MIB = 1024 * 1024
#: Placed in the source identity and the bytes: no refusal may say it.
SECRET = "quillfeather"


def _box(kind: bytes, body: bytes) -> bytes:
    return (8 + len(body)).to_bytes(4, "big") + kind + body


def track(handler: bytes = b"soun", entry: bytes = b"mp4a") -> bytes:
    """A track of `handler` described by one sample entry stated to be `entry`, shaped
    as audio whose `esds` declares an MPEG-4 audio decoder."""
    decoder = b"\x04\x0d\x40\x15" + bytes(11)
    esds = _box(b"esds", bytes(4) + b"\x03\x12" + bytes(3) + decoder)
    # Reserved bytes and a data reference, then a version 0 sound description.
    description = bytes(6) + b"\x00\x01" + bytes(8) + b"\x00\x02\x00\x10" + bytes(4)
    sample = _box(entry, description + b"\xac\x44\x00\x00" + esds)
    stsd = _box(b"stsd", bytes(4) + (1).to_bytes(4, "big") + sample)
    hdlr = _box(b"hdlr", bytes(8) + handler + bytes(12))
    return _box(b"trak", _box(b"mdia", hdlr + _box(b"minf", _box(b"stbl", stsd))))


def movie(*tracks: bytes) -> bytes:
    """An MP4 of `tracks`, one of sound when none is given, then media data running to
    the end of the object."""
    return (
        _box(b"ftyp", b"M4A \x00\x00\x00\x00M4A mp42")
        + _box(b"moov", b"".join(tracks) or track())
        + b"\x00\x00\x00\x00mdat"
    )


def ogg_page(
    sequence: int, flags: int, lacing: list[int], body: bytes, serial: int = 1
) -> bytes:
    """One page of logical stream `serial`. The contract's own tests hold the checksum
    used here to a separate implementation."""
    page = (
        b"OggS\x00"
        + bytes([flags])
        + bytes(8)
        + serial.to_bytes(4, "little")
        + sequence.to_bytes(4, "little")
        + bytes(4)
        + bytes([len(lacing), *lacing])
        + body
    )
    return page[:22] + _ogg_page_checksum(page).to_bytes(4, "little") + page[26:]


def _opening_page(identification: bytes) -> bytes:
    return ogg_page(0, 0x02, [len(identification)], identification)


#: What each admitted container opens with: all that verifies it, so that filler may
#: follow. An Ogg stream is the exception: it goes on in whole pages to an ending one.
HEADS = {
    "audio/mpeg": b"\xff\xfb\x90\x00",
    "audio/mp4": movie(),
    "audio/ogg": _opening_page(b"OpusHead\x01\x02" + bytes(9)),
    "audio/wav": b"RIFF\x00\x00\x00\x00WAVE",
}


def audio(size: int, media_type: str = "audio/wav", *, fill: str = SECRET) -> bytes:
    """An object of exactly `size` bytes that verifies as `media_type`."""
    head = HEADS[media_type]
    body = fill.encode("ascii")
    filler = body * (size // len(body) + 1)
    if media_type != "audio/ogg":
        return head + filler[: size - len(head)]
    pages, left = [head], size - len(head)
    while left:
        take = min(left, 60_000)
        if 0 < left - take < 28:  # leave the next page room for its header
            take -= 28
        full, rest = divmod(take - 27, 255)
        lacing = [254] * full + ([rest - 1] if rest else [])
        ends = 0x04 if take == left else 0
        pages.append(ogg_page(len(pages), ends, lacing, filler[: sum(lacing)]))
        left -= take
    content = b"".join(pages)
    assert len(content) == size
    return content


def digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def claims(
    content: bytes,
    *,
    key: str = "idem-audio-1",
    request_id: str = "req-audio-1",
    workspace_id: str = cap.WORKSPACE_ID,
    **overrides: Any,
) -> RequestEnvelope:
    """The `evidence.capture` request of a staged recording: claims, and no content."""
    fields: dict[str, Any] = {
        "source_native_id": f"recording-{SECRET}",
        "media_type": "audio/wav",
        "text": None,
        "content_length_bytes": len(content),
        "content_checksum": digest(content),
    }
    fields.update(overrides)
    return cap.capture_request(
        request_id=request_id, key=key, workspace_id=workspace_id, **fields
    )


class Staging:
    """One upload control at a time, decoded and dispatched as the socket server does."""

    def __init__(self, dispatcher: Any, uploads: StagedUploads | None = None) -> None:
        self.uploads = StagedUploads() if uploads is None else uploads
        self.capture = StagedCapture(dispatcher.dispatch_staged, self.uploads)

    def __call__(
        self, step: str, request: RequestEnvelope, **members: Any
    ) -> ResponseEnvelope:
        control = decode_local_control(
            {
                "local_control": LOCAL_CONTROL_VERSION,
                "kind": f"evidence.upload.{step}",
                "request": codec.encode_request(request),
                **members,
            }
        )
        assert control.request is not None
        return self.capture.answer(control, codec.decode_request(dict(control.request)))

    def open(self, request: RequestEnvelope) -> str:
        receipt = cap.answered(self("open", request)).result
        assert receipt["chunk_bytes"] == MAXIMUM_UPLOAD_CHUNK_BYTES
        return str(receipt["upload_id"])

    def append(
        self, upload_id: str, request: RequestEnvelope, offset: int, chunk: bytes
    ) -> ResponseEnvelope:
        return self(
            "append",
            request,
            upload_id=upload_id,
            offset=offset,
            chunk_base64=base64.b64encode(chunk).decode("ascii"),
        )

    def commit(self, upload_id: str, request: RequestEnvelope) -> ResponseEnvelope:
        return self("commit", request, upload_id=upload_id)

    def record(self, request: RequestEnvelope, content: bytes) -> ResponseEnvelope:
        """The whole route for one recording."""
        upload_id = self.open(request)
        for offset in range(0, len(content), MAXIMUM_UPLOAD_CHUNK_BYTES):
            cap.answered(
                self.append(
                    upload_id,
                    request,
                    offset,
                    content[offset : offset + MAXIMUM_UPLOAD_CHUNK_BYTES],
                )
            )
        return self.commit(upload_id, request)


@dataclass(frozen=True)
class Recording(LocalIpcTransport):
    """The real local transport, keeping the documents it sends."""

    sent: list[dict[str, object]] = field(default_factory=list)
    #: The ordinal of one exchange to lose on its way out, or `None`.
    lose: int | None = None

    def exchange(self, document: dict[str, object], **kwargs: Any) -> dict[str, object]:
        self.sent.append(document)
        if len(self.sent) == self.lose:
            raise TransportError("synthetic loss")
        return super().exchange(document, **kwargs)


@contextmanager
def served(dispatcher: Any, *, staged: bool = True) -> Iterator[tuple[str, StagedUploads]]:
    uploads = StagedUploads()
    # A short directory: a Unix socket address is capped at 104 bytes.
    with tempfile.TemporaryDirectory(prefix="aud-") as directory:
        server = LocalSocketServer(
            dispatcher=dispatcher,
            staged_capture=(
                StagedCapture(dispatcher.dispatch_staged, uploads) if staged else None
            ),
            path=Path(directory) / "s.sock",
            timeout=30.0,
        )
        with server:
            yield server.url, uploads


def stored(owned: cap.Served) -> tuple[int, int, int]:
    """Evidence rows, blob rows and published objects: what a refusal must not move."""
    return (
        cap.count(owned, cap.ARTIFACTS),
        cap.count(owned, cap.BLOBS),
        sum(path.is_file() for path in owned.layout.blobs_path.rglob("*")),
    )


def refused(response: ResponseEnvelope, code: str) -> str:
    assert isinstance(response, ErrorResponseEnvelope), response
    assert response.error.code == code, response.error
    message = response.error.message
    assert SECRET not in message and "sha256" not in message and "/" not in message
    return message


@pytest.fixture
def router(owned: cap.Served) -> Any:
    return cap.build_dispatcher(owned)


# --- the bound, over the real socket ---------------------------------------------------


def test_a_recording_of_exactly_32_mib_is_captured_over_the_local_socket(
    owned: cap.Served, router: Any
) -> None:
    content = audio(EVIDENCE_CAPTURE_MAX_AUDIO_BYTES)
    with served(router) as (url, uploads):
        transport = Recording(url)
        response = capture_staged_audio(
            transport, claims(content), content, deadline=Deadline.after(120)
        )
        assert len(uploads) == 0
    result = cap.captured(response)
    assert (
        result.media_type,
        result.content_length_bytes,
        result.content_checksum,
        result.capture_disposition,
    ) == ("audio/wav", 33_554_432, digest(content), "created")
    assert cap.blob_file(owned, digest(content)).read_bytes() == content
    assert stored(owned) == (1, 1, 1)
    assert cap.found(router, f"recording-{SECRET}") == (result.evidence_id,)

    # Open, thirty-two chunks and commit, each in a frame well under the unchanged
    # ceiling; no exchange carried content or a credential outside its chunk.
    kinds = [document["kind"] for document in transport.sent]
    assert kinds == [
        "evidence.upload.open",
        *["evidence.upload.append"] * 32,
        "evidence.upload.commit",
    ]
    assert MAXIMUM_JSON_BYTES == 4 * MIB
    assert len(encode_frame(transport.sent[1])) < MAXIMUM_JSON_BYTES // 2
    for document in transport.sent:
        assert "credential" not in document
        request = document["request"]
        assert isinstance(request, dict)
        assert not {"text", "content_base64"} & set(request["input"])


@pytest.mark.parametrize("length", [EVIDENCE_CAPTURE_MAX_AUDIO_BYTES + 1, 2**53 - 1])
def test_a_recording_past_the_bound_is_refused_at_open_with_nothing_staged(
    owned: cap.Served, router: Any, length: int
) -> None:
    content = audio(64)
    with served(router) as (url, uploads):
        transport = Recording(url)
        response = capture_staged_audio(
            transport,
            claims(content, content_length_bytes=length),
            content,
            deadline=Deadline.after(30),
        )
        assert len(uploads) == 0
    refused(response, "size_limit_exceeded")
    assert [document["kind"] for document in transport.sent] == ["evidence.upload.open"]
    assert stored(owned) == (0, 0, 0)


@pytest.mark.parametrize("media_type", sorted(HEADS))
def test_each_admitted_audio_type_is_recorded_through_the_staged_route(
    owned: cap.Served, router: Any, media_type: str
) -> None:
    content = audio(MIB + 4096, media_type)  # past one chunk and past the text ceiling
    result = cap.captured(
        Staging(router).record(claims(content, media_type=media_type), content)
    )
    assert (result.media_type, result.content_length_bytes) == (
        media_type,
        len(content),
    )
    assert cap.blob_file(owned, digest(content)).read_bytes() == content


@pytest.mark.parametrize("media_type", ["video/mp4", "audio/aac", "text/plain"])
def test_only_the_four_audio_types_may_be_staged(
    owned: cap.Served, router: Any, media_type: str
) -> None:
    staging = Staging(router)
    content = audio(64)
    refused(staging("open", claims(content, media_type=media_type)), "invalid_request")
    assert len(staging.uploads) == 0
    assert stored(owned) == (0, 0, 0)


# --- order, completeness and integrity -------------------------------------------------

_CONTENT = audio(2048)


def _gap(staging: Staging, upload: str, request: RequestEnvelope) -> ResponseEnvelope:
    return staging.append(upload, request, 512, _CONTENT[512:1024])


def _repeat(staging: Staging, upload: str, request: RequestEnvelope) -> ResponseEnvelope:
    cap.answered(staging.append(upload, request, 0, _CONTENT[:512]))
    return staging.append(upload, request, 0, _CONTENT[:512])


def _reordered(
    staging: Staging, upload: str, request: RequestEnvelope
) -> ResponseEnvelope:
    cap.answered(staging.append(upload, request, 0, _CONTENT[:512]))
    return staging.append(upload, request, 1024, _CONTENT[1024:1536])


def _overlap(staging: Staging, upload: str, request: RequestEnvelope) -> ResponseEnvelope:
    cap.answered(staging.append(upload, request, 0, _CONTENT[:512]))
    return staging.append(upload, request, 256, _CONTENT[256:768])


def _overflow(
    staging: Staging, upload: str, request: RequestEnvelope
) -> ResponseEnvelope:
    cap.answered(staging.append(upload, request, 0, _CONTENT[:1024]))
    return staging.append(upload, request, 1024, _CONTENT[1024:] + b"x")


def _noncanonical(
    staging: Staging, upload: str, request: RequestEnvelope
) -> ResponseEnvelope:
    # "QR==" decodes to the one byte "QQ==" spells, with a pad bit set.
    return staging("append", request, upload_id=upload, offset=0, chunk_base64="QR==")


def _not_base64(
    staging: Staging, upload: str, request: RequestEnvelope
) -> ResponseEnvelope:
    return staging("append", request, upload_id=upload, offset=0, chunk_base64="!!!!")


@pytest.mark.parametrize(
    "sequence",
    [_gap, _repeat, _reordered, _overlap, _overflow, _noncanonical, _not_base64],
)
def test_a_chunk_that_does_not_continue_the_upload_discards_it(
    owned: cap.Served, router: Any, sequence: Any
) -> None:
    staging, request = Staging(router), claims(_CONTENT)
    upload = staging.open(request)
    refused(sequence(staging, upload, request), "invalid_request")
    assert len(staging.uploads) == 0
    refused(staging.commit(upload, request), "invalid_request")
    assert stored(owned) == (0, 0, 0)


def test_a_chunk_past_the_chunk_bound_is_refused_even_inside_the_declared_length(
    router: Any,
) -> None:
    # One byte over the bound spells to as many base64 characters as the bound does.
    content = audio(2 * MIB)
    staging, request = Staging(router), claims(content)
    upload = staging.open(request)
    refused(staging.append(upload, request, 0, content[: MIB + 1]), "invalid_request")
    assert len(staging.uploads) == 0
    with pytest.raises(LocalControlRefusal) as longer:
        staging.append(upload, request, 0, content[: MIB + 3])
    assert longer.value.code is LocalControlError.MALFORMED


def test_a_commit_with_a_missing_chunk_records_nothing(
    owned: cap.Served, router: Any
) -> None:
    staging, request = Staging(router), claims(_CONTENT)
    upload = staging.open(request)
    cap.answered(staging.append(upload, request, 0, _CONTENT[:1024]))
    assert "incomplete" in refused(staging.commit(upload, request), "invalid_request")
    assert len(staging.uploads) == 0
    assert stored(owned) == (0, 0, 0)


@pytest.mark.parametrize(
    ("claimed", "sent"),
    [
        pytest.param(audio(2048, fill="other"), _CONTENT, id="digest"),
        pytest.param(bytes(2048), bytes(2048), id="container-signature"),
    ],
)
def test_staged_bytes_that_are_not_what_was_claimed_record_nothing(
    owned: cap.Served, router: Any, claimed: bytes, sent: bytes
) -> None:
    response = Staging(router).record(claims(claimed), sent)
    assert "not what" in refused(response, "invalid_request")
    assert stored(owned) == (0, 0, 0)


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        pytest.param(
            "audio/mp4",
            movie(track(b"vide", b"avc1")) + b"frames",
            id="mp4-video-track",
        ),
        pytest.param(
            "audio/mp4",
            movie(track(), track(b"vide", b"avc1")),
            id="mp4-video-beside-sound",
        ),
        pytest.param(
            "audio/mp4",
            movie(track(b"soun", b"avc1")),
            id="mp4-video-entry-in-a-sound-track",
        ),
        pytest.param("audio/mp4", HEADS["audio/mp4"][:24], id="mp4-no-movie"),
        pytest.param(
            "audio/ogg",
            ogg_page(0, 0x06, [42], b"\x80theora" + bytes(35)),
            id="ogg-theora",
        ),
        pytest.param("audio/ogg", HEADS["audio/ogg"], id="ogg-without-an-ending-page"),
        pytest.param("audio/ogg", b"OggS\x00" + bytes(22), id="ogg-bare-header"),
    ],
)
def test_a_container_not_verified_as_audio_is_recorded_by_neither_route(
    owned: cap.Served, router: Any, media_type: str, content: bytes
) -> None:
    """Each opens with its type's signature, states its true size and digest, and holds
    video or too little to rule video out."""
    staging = Staging(router)
    response = staging.record(claims(content, media_type=media_type), content)
    assert "not what" in refused(response, "invalid_request")
    assert len(staging.uploads) == 0
    inline = claims(
        content,
        key="idem-inline",
        media_type=media_type,
        content_base64=base64.b64encode(content).decode("ascii"),
    )
    answer = router.dispatch(inline)
    assert isinstance(answer, ErrorResponseEnvelope), answer
    assert answer.error.code == "invalid_request"
    assert SECRET not in answer.error.message
    assert stored(owned) == (0, 0, 0)


@pytest.mark.parametrize("difference", [-1, 1])
def test_a_client_holding_other_than_the_declared_length_records_nothing(
    owned: cap.Served, router: Any, difference: int
) -> None:
    request = claims(_CONTENT, content_length_bytes=len(_CONTENT) + difference)
    with served(router) as (url, uploads):
        response = capture_staged_audio(
            Recording(url), request, _CONTENT, deadline=Deadline.after(30)
        )
        assert len(uploads) == 0
    refused(response, "invalid_request")
    assert stored(owned) == (0, 0, 0)


# --- whose upload it is, and how long --------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"key": "idem-audio-2"}, id="another-key"),
        pytest.param({"source_native_id": "recording-2"}, id="another-source"),
        pytest.param({"content_checksum": "sha256:" + "0" * 64}, id="another-digest"),
    ],
)
def test_a_control_that_changes_what_was_opened_discards_the_upload(
    router: Any, changes: dict[str, Any]
) -> None:
    staging, request = Staging(router), claims(_CONTENT)
    upload = staging.open(request)
    changed = claims(_CONTENT, **changes)
    assert "discarded" in refused(
        staging.append(upload, changed, 0, _CONTENT), "invalid_request"
    )
    assert len(staging.uploads) == 0


def test_another_principal_or_workspace_cannot_use_or_destroy_an_upload(
    owned: cap.Served, router: Any
) -> None:
    owner, request = Staging(router), claims(_CONTENT)
    upload = owner.open(request)
    stranger = Staging(
        cap.build_dispatcher(owned, principal="user-other", tag="other"), owner.uploads
    )
    for step, members in (
        ("append", {"offset": 0, "chunk_base64": "UklGRg=="}),
        ("commit", {}),
        ("abort", {}),
    ):
        response = stranger(step, request, upload_id=upload, **members)
        assert "no staged upload" in refused(response, "invalid_request")
    elsewhere = claims(_CONTENT, workspace_id="ws-capture-other")
    refused(owner.append(upload, elsewhere, 0, _CONTENT), "workspace_not_granted")
    assert len(owner.uploads) == 1
    cap.answered(owner.append(upload, request, 0, _CONTENT))
    cap.captured(owner.commit(upload, request))


def test_an_upload_expires_whether_or_not_anyone_returns(router: Any) -> None:
    now = [0.0]
    staging = Staging(router, StagedUploads(monotonic=lambda: now[0]))
    request = claims(_CONTENT)
    upload = staging.open(request)
    now[0] = UPLOAD_LIFETIME_SECONDS - 1
    cap.answered(staging.append(upload, request, 0, _CONTENT[:512]))
    now[0] = UPLOAD_LIFETIME_SECONDS  # counted from the open, not the last chunk
    refused(staging.append(upload, request, 512, _CONTENT[512:]), "invalid_request")
    assert len(staging.uploads) == 0

    staging.open(request)
    now[0] += UPLOAD_LIFETIME_SECONDS
    staging.uploads.sweep()
    assert len(staging.uploads) == 0


def test_open_uploads_are_bounded_replaced_by_their_owner_and_abandonable(
    router: Any,
) -> None:
    staging = Staging(router)
    requests = [
        claims(_CONTENT, key=f"idem-{n}", source_native_id=f"recording-{n}")
        for n in range(MAXIMUM_OPEN_UPLOADS + 1)
    ]
    handles = [staging.open(request) for request in requests[:-1]]
    full = staging("open", requests[-1])
    refused(full, "rate_limited")
    assert isinstance(full, ErrorResponseEnvelope)
    assert full.error.retry_class == "retryable_after_delay"
    # The same capture opened again replaces its own earlier upload, full or not.
    again = staging.open(requests[0])
    assert again != handles[0] and len(staging.uploads) == MAXIMUM_OPEN_UPLOADS
    refused(staging.commit(handles[0], requests[0]), "invalid_request")

    receipt = cap.answered(staging("abort", requests[1], upload_id=handles[1])).result
    assert dict(receipt) == {"upload_id": handles[1], "received_bytes": 0}
    assert len(staging.uploads) == 1
    refused(staging.commit(handles[1], requests[1]), "invalid_request")


def test_nothing_staged_survives_the_server_or_a_new_one(
    owned: cap.Served, router: Any
) -> None:
    request = claims(_CONTENT)
    with served(router) as (url, uploads):
        opened = Recording(url).exchange(
            {
                "local_control": LOCAL_CONTROL_VERSION,
                "kind": "evidence.upload.open",
                "request": codec.encode_request(request),
            },
            deadline=Deadline.after(30),
            operation="local.control",
        )
        assert len(uploads) == 1
    assert len(uploads) == 0
    result = opened["result"]
    assert isinstance(result, dict)
    handle = codec.decode_response(result["response"])
    upload = str(cap.answered(handle).result["upload_id"])
    refused(Staging(router).commit(upload, request), "invalid_request")
    assert stored(owned) == (0, 0, 0)


def test_a_client_that_fails_midway_abandons_its_upload(router: Any) -> None:
    content = audio(2 * MIB)
    with served(router) as (url, uploads):
        transport = Recording(url, lose=3)
        with pytest.raises(TransportError):
            capture_staged_audio(
                transport, claims(content), content, deadline=Deadline.after(30)
            )
        assert len(uploads) == 0
    assert transport.sent[-1]["kind"] == "evidence.upload.abort"


# --- the one capture path --------------------------------------------------------------


def test_a_staged_capture_replays_by_its_key_and_conflicts_when_it_changes(
    owned: cap.Served, router: Any
) -> None:
    staging, request = Staging(router), claims(_CONTENT)
    first = cap.captured(staging.record(request, _CONTENT))
    replay = claims(_CONTENT, request_id="req-audio-again")
    assert cap.captured(staging.record(replay, _CONTENT)) == first
    assert stored(owned) == (1, 1, 1)

    other = audio(2048, fill="other")
    refused(staging.record(claims(other), other), "idempotency_conflict")
    # The same key with the recording in the request is another spelling of it, and is
    # refused rather than replayed.
    inline = cap.capture_request(
        request_id="req-inline",
        key="idem-audio-1",
        source_native_id=f"recording-{SECRET}",
        media_type="audio/wav",
        text=None,
        content_base64=base64.b64encode(_CONTENT).decode("ascii"),
        content_length_bytes=len(_CONTENT),
        content_checksum=digest(_CONTENT),
    )
    refused(router.dispatch(inline), "idempotency_conflict")
    assert stored(owned) == (1, 1, 1)
    assert len(staging.uploads) == 0


def test_the_ordinary_dispatch_never_accepts_a_recording_without_its_content(
    owned: cap.Served, router: Any
) -> None:
    refused(router.dispatch(claims(_CONTENT)), "invalid_request")
    assert stored(owned) == (0, 0, 0)


def test_a_recording_in_the_request_keeps_the_one_mebibyte_bound(
    owned: cap.Served, router: Any
) -> None:
    """The staged route's 32 MiB never reaches content carried in a request."""

    def inline(content: bytes, name: str) -> RequestEnvelope:
        return cap.capture_request(
            request_id=f"req-{name}",
            key=f"idem-{name}",
            source_native_id=f"recording-{name}",
            media_type="audio/wav",
            text=None,
            content_base64=base64.b64encode(content).decode("ascii"),
            content_length_bytes=len(content),
            content_checksum=digest(content),
        )

    refused(router.dispatch(inline(audio(MIB + 1), "over")), "size_limit_exceeded")
    assert stored(owned) == (0, 0, 0)
    result = cap.captured(router.dispatch(inline(audio(MIB), "at")))
    assert result.content_length_bytes == MIB
    assert stored(owned) == (1, 1, 1)


# --- what the controls are not ---------------------------------------------------------


def test_the_controls_carry_only_evidence_capture_and_no_credential(
    router: Any,
) -> None:
    staging = Staging(router)
    search = cap.search_request("anything")
    for attempt in (
        lambda: staging("open", search),
        lambda: staging("open", claims(_CONTENT), credential="bearer"),
        lambda: staging("open", claims(_CONTENT), upload_id="0" * 32),
        lambda: staging("commit", claims(_CONTENT), upload_id="../" + "0" * 29),
        lambda: staging(
            "append", claims(_CONTENT), upload_id="0" * 32, offset=True, chunk_base64="A"
        ),
    ):
        with pytest.raises(LocalControlRefusal) as refusal:
            attempt()
        assert refusal.value.code is LocalControlError.MALFORMED
    assert len(staging.uploads) == 0

    # Only the family owning `evidence.capture` serves it, and only for that operation.
    control = decode_local_control(
        {
            "local_control": LOCAL_CONTROL_VERSION,
            "kind": "evidence.upload.open",
            "request": codec.encode_request(claims(_CONTENT)),
        }
    )
    step = StagedStep(staging.uploads, control)
    for dispatcher, request in ((router, search), (router.probe, claims(_CONTENT))):
        with pytest.raises(ValueError, match="does not serve"):
            dispatcher.dispatch_staged(request, step)


def test_a_server_not_wired_for_staging_serves_none(router: Any) -> None:
    with (
        served(router, staged=False) as (url, _uploads),
        pytest.raises(LocalControlRefused) as refusal,
    ):
        capture_staged_audio(
            Recording(url), claims(_CONTENT), _CONTENT, deadline=Deadline.after(30)
        )
    assert refusal.value.code == "unsupported"


@pytest.mark.skipif(os.name == "nt", reason="the managed-start harness is POSIX")
def test_the_installed_cli_records_a_piped_32_mib_recording_through_the_real_service(
    home: Path,
) -> None:
    """The production wiring: the endpoint `service.main` builds, the installed entry
    point, and the recording on standard input only."""
    returncode, _start, stderr = managed._run(home)
    assert returncode == 0, stderr
    content = audio(EVIDENCE_CAPTURE_MAX_AUDIO_BYTES)
    document = json.dumps(
        {
            "source_native_id": "recording-installed",
            "media_type": "audio/wav",
            "content_length_bytes": len(content),
            "content_checksum": digest(content),
        }
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnivia_core_cli.main",
            "--installation-state",
            str(home / "installation-state"),
            "--workspace-id",
            managed.WORKSPACE_ID,
            "evidence",
            "capture-audio",
            "--input-json",
            document,
            "--idempotency-key",
            "installed-audio",
            "--json",
        ],
        input=content,
        capture_output=True,
        timeout=240,
        check=False,
        env=managed._pinned_child_env(),
    )
    assert completed.returncode == 0, (completed.stdout, completed.stderr)
    result = json.loads(completed.stdout)["result"]
    assert (result["content_length_bytes"], result["content_checksum"]) == (
        len(content),
        digest(content),
    )
    blobs = WorkspaceLayout(root=home / "workspace").blobs_path
    assert [path.read_bytes() for path in blobs.rglob("*") if path.is_file()].count(
        content
    ) == 1


def test_a_staged_step_never_renders_its_chunk() -> None:
    control = decode_local_control(
        {
            "local_control": LOCAL_CONTROL_VERSION,
            "kind": "evidence.upload.append",
            "request": codec.encode_request(replace(claims(_CONTENT))),
            "upload_id": "0" * 32,
            "offset": 0,
            "chunk_base64": base64.b64encode(SECRET.encode()).decode("ascii"),
        }
    )
    for value in (control, StagedStep(StagedUploads(), control)):
        assert control.chunk not in repr(value) and SECRET not in repr(value)
