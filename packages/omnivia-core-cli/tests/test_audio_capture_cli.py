"""R151 row 23: `omnivia evidence capture-audio`, up to the local endpoint.

The command runs through `main` and the real shared client. What it refuses, it refuses
before a byte is sent; what it sends is checked against a local endpoint that answers the
four staging controls as Core does. The service end is the runtime's
`test_evidence_staged_audio`.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
from dataclasses import dataclass, field, replace
from typing import Any

import pytest
from omnivia_core_cli.dispatch import dispatch_audio_capture
from omnivia_core_cli.main import AUDIO_TIMEOUT_MS, DEFAULT_TIMEOUT_MS, main
from omnivia_core_cli.surface import AUDIO_CAPTURE_COMMAND
from omnivia_core_client import (
    LOCAL_CONTROL_VERSION,
    Deadline,
    LocalIpcTransport,
    TransportError,
    authenticated_client,
)
from test_v06_6_dispatch import (
    RecordingTransport,
    RefusingTransport,
    client,
    response_metadata,
)
from test_v06_6_main_execution import BASE

from omnivia_core.contracts.v1 import (
    DEFAULT_RETRY_CLASSIFICATION,
    EVIDENCE_CAPTURE_MAX_AUDIO_BYTES,
    ApiError,
    ErrorResponseEnvelope,
    RequestEnvelope,
    ResponseEnvelope,
    ResponseMetadata,
    SuccessResponseEnvelope,
    VersionWindow,
    codec,
)

SECRET = "quillfeather"
#: A little over one chunk.
RECORDING = b"RIFF\x00\x00\x00\x00WAVE" + SECRET.encode("ascii") * 100_000
UPLOAD = "a" * 32
REFUSED = "the call was refused here and never sent\n"


def claims(content: bytes = RECORDING, **changes: Any) -> str:
    document: dict[str, Any] = {
        "source_native_id": f"recording-{SECRET}",
        "media_type": "audio/wav",
        "content_length_bytes": len(content),
        "content_checksum": "sha256:" + hashlib.sha256(content).hexdigest(),
    }
    document.update(changes)
    return json.dumps({k: v for k, v in document.items() if v is not None})


def run(
    document: str,
    source: Any,
    transport: Any,
    *,
    root: tuple[str, ...] = (),
    flags: tuple[str, ...] = ("--idempotency-key", "audio-key"),
) -> int:
    argv = [*BASE, *root, "evidence", "capture-audio", "--input-json", document]
    return main([*argv, *flags], connected_client=client(transport), audio_source=source)


class Untouched(io.BytesIO):
    def read(self, *args: Any) -> bytes:
        raise AssertionError("a refused call must not read the recording")


class Endless(io.BytesIO):
    taken = 0

    def read(self, size: int | None = -1) -> bytes:
        assert size is not None and size > 0, "the recording is read in bounded pieces"
        self.taken += size
        return bytes(size)


class Terminal(Untouched):
    def isatty(self) -> bool:
        return True


def decodable_metadata(request: RequestEnvelope) -> ResponseMetadata:
    """The dispatch tests' metadata with workspace versions a decoder admits: these
    answers cross the wire, which theirs never do."""
    metadata = response_metadata(request)
    compatibility = replace(
        metadata.version.compatibility,
        selected_workspace_version="1.0",
        supported_workspace_versions=VersionWindow(minimum="1.0", maximum="1.0"),
    )
    version = replace(
        metadata.version, workspace_format_version="1.0", compatibility=compatibility
    )
    return replace(metadata, version=version)


@dataclass(frozen=True)
class Core(LocalIpcTransport):
    """The local endpoint, answering the staging controls as Core does."""

    sent: list[dict[str, Any]] = field(default_factory=list)
    refusal: str | None = None

    def exchange(self, document: dict[str, object], **_kwargs: Any) -> dict[str, object]:
        self.sent.append(document)
        wire = document["request"]
        assert isinstance(wire, dict)
        request = codec.decode_request(wire)
        kind = str(document["kind"])
        step = kind.rpartition(".")[2]
        result: dict[str, Any] = {"evidence_id": "ev-1"}
        if step == "open":
            result = {"upload_id": UPLOAD, "chunk_bytes": 1_048_576, "received_bytes": 0}
        elif step == "append":
            offset, chunk = document["offset"], document["chunk_base64"]
            assert isinstance(offset, int) and isinstance(chunk, str)
            result = {
                "upload_id": UPLOAD,
                "received_bytes": offset + len(base64.b64decode(chunk)),
            }
        response: ResponseEnvelope = SuccessResponseEnvelope(
            metadata=decodable_metadata(request), result=result
        )
        if step == "commit" and self.refusal is not None:
            response = ErrorResponseEnvelope(
                metadata=decodable_metadata(request),
                error=ApiError(
                    code=self.refusal,
                    message="refused by Core",
                    retry_class=DEFAULT_RETRY_CLASSIFICATION[self.refusal],
                ),
            )
        return {
            "local_control_result": LOCAL_CONTROL_VERSION,
            "kind": kind,
            "result": {"response": codec.encode_response(response)},
        }


def test_a_recording_is_read_from_stdin_and_sent_in_chunks(
    capsys: pytest.CaptureFixture[str],
) -> None:
    core = Core("unix:///tmp/omnivia-audio/s.sock")
    assert run(claims(), io.BytesIO(RECORDING), core) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"evidence_id": "ev-1"}
    assert captured.err == ""

    assert [document["kind"] for document in core.sent] == [
        "evidence.upload.open",
        "evidence.upload.append",
        "evidence.upload.append",
        "evidence.upload.commit",
    ]
    assert b"".join(
        base64.b64decode(document["chunk_base64"]) for document in core.sent[1:3]
    ) == RECORDING
    for document in core.sent:
        request = codec.decode_request(document["request"])
        assert request.operation == "evidence.capture"
        assert dict(request.input) == json.loads(claims())
        assert request.metadata.purpose == "content_ingestion"
        assert request.metadata.idempotency_key == "audio-key"
        # Its own default budget, not the ten seconds of an ordinary call.
        deadline = request.metadata.deadline_ms
        assert deadline is not None
        assert DEFAULT_TIMEOUT_MS < deadline <= AUDIO_TIMEOUT_MS


def test_a_stated_budget_is_the_budget(capsys: pytest.CaptureFixture[str]) -> None:
    core = Core("unix:///tmp/omnivia-audio/s.sock")
    assert run(claims(), io.BytesIO(RECORDING), core, root=("--timeout-ms", "4000")) == 0
    deadline = codec.decode_request(core.sent[0]["request"]).metadata.deadline_ms
    assert deadline is not None and deadline <= 4000


def test_the_answer_core_gives_is_the_answer(
    capsys: pytest.CaptureFixture[str],
) -> None:
    core = Core("unix:///tmp/omnivia-audio/s.sock", refusal="idempotency_conflict")
    assert run(claims(), io.BytesIO(RECORDING), core) == 5
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "idempotency_conflict: refused by Core\n")


@pytest.mark.parametrize(
    ("document", "flags"),
    [
        pytest.param(claims(content_base64="UklGRg=="), None, id="content-as-argument"),
        pytest.param(claims(text=SECRET), None, id="text-as-argument"),
        pytest.param(claims(media_type="text/plain"), None, id="text-media"),
        pytest.param(claims(media_type="video/mp4"), None, id="video"),
        pytest.param(claims(content_checksum=None), None, id="no-digest"),
        pytest.param(claims(content_length_bytes=None), None, id="no-size"),
        pytest.param(
            claims(content_length_bytes=EVIDENCE_CAPTURE_MAX_AUDIO_BYTES + 1),
            None,
            id="past-the-bound",
        ),
        pytest.param(claims(path=f"/{SECRET}.wav"), None, id="path"),
        pytest.param(f'{{"source_native_id": "{SECRET}"', None, id="malformed"),
        pytest.param(claims(), (), id="no-idempotency-key"),
        pytest.param(
            claims(),
            ("--idempotency-key", "k", "--record-version", SECRET),
            id="record-version",
        ),
    ],
)
def test_claims_core_could_not_accept_are_refused_before_the_recording_is_read(
    document: str,
    flags: tuple[str, ...] | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    chosen = {} if flags is None else {"flags": flags}
    assert run(document, Untouched(), RefusingTransport(), **chosen) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert SECRET not in captured.err


@pytest.mark.parametrize(
    ("document", "recording"),
    [
        pytest.param(claims(), RECORDING[:-1], id="short"),
        pytest.param(claims(), RECORDING + b"x", id="long"),
        pytest.param(claims(), RECORDING[:-1] + b"x", id="digest"),
        pytest.param(claims(bytes(64)), bytes(64), id="container-signature"),
        pytest.param(claims(), b"", id="nothing"),
    ],
)
def test_a_recording_that_is_not_what_was_claimed_is_never_sent(
    document: str, recording: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    core = Core("unix:///tmp/omnivia-audio/s.sock")
    assert run(document, io.BytesIO(recording), core) == 2
    assert core.sent == []
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", REFUSED)


def test_a_stream_that_never_ends_is_read_one_byte_past_the_claim(
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = Endless()
    assert run(claims(), source, RefusingTransport()) == 2
    assert source.taken == len(RECORDING) + 1


def test_a_terminal_is_not_read(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(claims(), Terminal(), RefusingTransport()) == 2
    assert capsys.readouterr().err == (
        "the audio must be piped to this command on standard input\n"
    )


def test_a_client_calling_as_a_bearer_holder_is_refused_not_unwrapped() -> None:
    """The staging controls carry no credential, so sending them under such a client
    would record the audio with the endpoint's own authority instead."""
    core = Core("unix:///tmp/omnivia-audio/s.sock")
    bearer = authenticated_client(
        client(core), lambda: pytest.fail("no credential may even be asked for")
    )
    with pytest.raises(TransportError):
        dispatch_audio_capture(
            bearer,
            AUDIO_CAPTURE_COMMAND,
            claims=json.loads(claims()),
            content=RECORDING,
            deadline=Deadline.after(5),
            idempotency_key="audio-key",
        )
    assert core.sent == []


def test_only_the_local_endpoint_carries_a_recording(
    capsys: pytest.CaptureFixture[str],
) -> None:
    transport = RecordingTransport()
    assert run(claims(), io.BytesIO(RECORDING), transport) == 1
    assert transport.calls == []
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "the call did not complete\n")
