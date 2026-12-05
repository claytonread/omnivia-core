"""Focused semantic tests for `evidence.capture`'s DTOs (ADR-039, v1.3 section 6.2/6.3).

Covers :func:`~omnivia_core.contracts.v1.semantics_evidence.validate_evidence_capture_input`
and :func:`~omnivia_core.contracts.v1.semantics_evidence.validate_evidence_capture_result`:
the exactly-one-of `text`/`content_base64` rule, the strict base64/UTF-8 decode, the
[1, 1_048_576]-byte bound on content in the request, audio included (checked on the encoded
length before any base64 allocation, and again on the real decoded bytes), the caller's
stated size and digest, the audio captures' extra rules, the staged route's content-free
claims and their [1, 33_554_432] bound, the public schema's side of both bounds, the
`event_at`/`observed_at` ordering rule, the result's
`source`/`media_type`/`content_checksum`/`content_length_bytes`/`capture_disposition` shape,
and the whole-object audio-only container verification both capture routes apply.

Standard library only, matching the module under test.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from omnivia_core.contracts import v1
from omnivia_core.contracts.v1 import semantics_evidence
from omnivia_core.contracts.v1.compatibility import ContractSemanticError
from omnivia_core.contracts.v1.generated import (
    ContractDecodeError,
    EvidenceCaptureInput,
    EvidenceCaptureResult,
    SourceReference,
)
from omnivia_core.contracts.v1.semantics_evidence import (
    EVIDENCE_CAPTURE_MAX_AUDIO_BYTES,
    EVIDENCE_CAPTURE_MAX_CONTENT_BYTES,
    EvidenceCaptureSizeLimitError,
    canonical_timestamp_nanoseconds,
    decode_evidence_capture_input,
    decode_staged_evidence_capture_input,
    evidence_audio_content_is_admitted,
    validate_evidence_capture_input,
    validate_evidence_capture_result,
    validate_staged_evidence_capture_content,
)

VALID_INPUT = EvidenceCaptureInput(
    source_native_id="doc-1",
    media_type="text/plain",
    text="hello",
)

VALID_RESULT = EvidenceCaptureResult(
    evidence_id="ev-1",
    source=SourceReference(kind="direct_submission", source_id="doc-1"),
    media_type="text/plain",
    content_checksum="sha256:" + "a" * 64,
    content_length_bytes=5,
    capture_disposition="created",
)


# --------------------------------------------------------------------------
# Input: text/content_base64 exclusivity and content decoding
# --------------------------------------------------------------------------


def test_raw_unicode_text_is_accepted() -> None:
    validate_evidence_capture_input(
        dataclasses.replace(VALID_INPUT, text="héllo wörld 世界", content_base64=None)
    )


def test_strict_base64_unicode_is_accepted() -> None:
    encoded = base64.b64encode("héllo wörld 世界".encode()).decode("ascii")
    validate_evidence_capture_input(
        dataclasses.replace(VALID_INPUT, text=None, content_base64=encoded)
    )


def test_both_text_and_content_base64_present_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="found both"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text="hello", content_base64="aGVsbG8=")
        )


def test_neither_text_nor_content_base64_present_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="found neither"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text=None, content_base64=None)
        )


def test_empty_content_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="outside the bounded range"):
        validate_evidence_capture_input(dataclasses.replace(VALID_INPUT, text=""))


def test_one_mebibyte_text_is_accepted() -> None:
    text = "a" * EVIDENCE_CAPTURE_MAX_CONTENT_BYTES
    validate_evidence_capture_input(dataclasses.replace(VALID_INPUT, text=text))


def test_one_mebibyte_plus_one_text_is_rejected() -> None:
    text = "a" * (EVIDENCE_CAPTURE_MAX_CONTENT_BYTES + 1)
    with pytest.raises(EvidenceCaptureSizeLimitError, match="exceeds the maximum"):
        validate_evidence_capture_input(dataclasses.replace(VALID_INPUT, text=text))


def test_multibyte_text_boundary_is_measured_in_utf8_bytes() -> None:
    at_bound = "é" * (EVIDENCE_CAPTURE_MAX_CONTENT_BYTES // 2)
    validate_evidence_capture_input(dataclasses.replace(VALID_INPUT, text=at_bound))
    with pytest.raises(EvidenceCaptureSizeLimitError, match="exceeds the maximum"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text=at_bound + "a")
        )


def test_encoded_oversize_content_base64_is_rejected_before_decoding() -> None:
    """An encoded string too long to decode within the byte bound is refused on its
    encoded length alone -- garbage content proves no base64 decode was attempted."""
    oversized = "!" * (4 * ((EVIDENCE_CAPTURE_MAX_CONTENT_BYTES + 2) // 3) + 4)
    with pytest.raises(EvidenceCaptureSizeLimitError, match="exceeds the maximum"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text=None, content_base64=oversized)
        )


def test_decoded_base64_over_the_boundary_has_the_typed_size_refusal() -> None:
    oversized = base64.b64encode(
        b"a" * (EVIDENCE_CAPTURE_MAX_CONTENT_BYTES + 1)
    ).decode("ascii")
    with pytest.raises(EvidenceCaptureSizeLimitError, match="decoded content length"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text=None, content_base64=oversized)
        )


def test_malformed_base64_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="not strict RFC 4648 base64"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text=None, content_base64="not-base64!!")
        )


def test_base64_valid_but_not_utf8_is_rejected() -> None:
    encoded = base64.b64encode(b"\xff\xfe\xfd").decode("ascii")
    with pytest.raises(ContractSemanticError, match="does not decode to valid UTF-8"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text=None, content_base64=encoded)
        )


def test_text_with_an_unpaired_surrogate_raises_contract_semantic_error() -> None:
    """A lone surrogate is a valid Python `str` but has no UTF-8 encoding. This must
    surface as `ContractSemanticError`, never a raw `UnicodeEncodeError`."""
    with pytest.raises(ContractSemanticError, match="not valid Unicode text"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, text="broken \ud800 surrogate")
        )


# --------------------------------------------------------------------------
# Input: media type, structural tolerance, event_at/observed_at ordering
# --------------------------------------------------------------------------


def test_invalid_media_type_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="media_type"):
        validate_evidence_capture_input(
            dataclasses.replace(VALID_INPUT, media_type="application/json")
        )


def test_unknown_wire_fields_are_dropped_by_the_tolerant_decoder() -> None:
    """Unknown structured fields are a wire-shape concern the tolerant `from_wire`
    decoder already handles by dropping them; the decoded value that reaches semantic
    validation is unaffected and still passes."""
    decoded = EvidenceCaptureInput.from_wire(
        {
            "source_native_id": "doc-1",
            "media_type": "text/plain",
            "text": "hello",
            "unexpected_future_field": {"nested": True},
        }
    )
    assert "unexpected_future_field" not in decoded.to_wire()
    validate_evidence_capture_input(decoded)


def test_the_operation_decoder_rejects_an_unknown_wire_field() -> None:
    """DTO compatibility stays tolerant while this closed operation stays closed."""
    payload = VALID_INPUT.to_wire()
    payload["unexpected_future_field"] = {"nested": True}
    with pytest.raises(ContractSemanticError, match="closed evidence.capture"):
        decode_evidence_capture_input(payload)


def test_event_at_after_observed_at_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="event_at.*is after observed_at"):
        validate_evidence_capture_input(
            dataclasses.replace(
                VALID_INPUT,
                event_at="2024-01-02T00:00:00Z",
                observed_at="2024-01-01T00:00:00Z",
            )
        )


def test_event_at_not_after_observed_at_is_accepted() -> None:
    validate_evidence_capture_input(
        dataclasses.replace(
            VALID_INPUT,
            event_at="2024-01-01T00:00:00Z",
            observed_at="2024-01-01T00:00:00Z",
        )
    )


def test_timestamp_ordering_preserves_all_nine_fractional_digits() -> None:
    validate_evidence_capture_input(
        dataclasses.replace(
            VALID_INPUT,
            event_at="2024-01-01T00:00:00.000000001Z",
            observed_at="2024-01-01T00:00:00.000000002Z",
        )
    )
    with pytest.raises(ContractSemanticError, match="event_at.*is after observed_at"):
        validate_evidence_capture_input(
            dataclasses.replace(
                VALID_INPUT,
                event_at="2024-01-01T00:00:00.000000002Z",
                observed_at="2024-01-01T00:00:00.000000001Z",
            )
        )
    assert canonical_timestamp_nanoseconds("1969-12-31T23:59:59.999999999Z") == -1


# --------------------------------------------------------------------------
# Result
# --------------------------------------------------------------------------


def test_valid_result_is_accepted() -> None:
    validate_evidence_capture_result(VALID_RESULT)


def test_result_source_kind_other_than_direct_submission_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="direct_submission"):
        validate_evidence_capture_result(
            dataclasses.replace(
                VALID_RESULT,
                source=SourceReference(kind="document", source_id="doc-1"),
            )
        )


def test_result_source_with_a_locator_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="source.locator must be absent"):
        validate_evidence_capture_result(
            dataclasses.replace(
                VALID_RESULT,
                source=SourceReference(
                    kind="direct_submission",
                    source_id="doc-1",
                    locator="https://example.test",
                ),
            )
        )


def test_result_source_with_retrieved_at_is_rejected() -> None:
    with pytest.raises(
        ContractSemanticError, match="source.retrieved_at must be absent"
    ):
        validate_evidence_capture_result(
            dataclasses.replace(
                VALID_RESULT,
                source=SourceReference(
                    kind="direct_submission",
                    source_id="doc-1",
                    retrieved_at="2024-01-01T00:00:00Z",
                ),
            )
        )


def test_result_media_type_outside_the_allowlist_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="media_type"):
        validate_evidence_capture_result(
            dataclasses.replace(VALID_RESULT, media_type="application/json")
        )


def test_result_checksum_not_a_sha256_digest_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="sha256:<64 hex digits>"):
        validate_evidence_capture_result(
            dataclasses.replace(VALID_RESULT, content_checksum="md5:" + "a" * 32)
        )


def test_result_checksum_with_uppercase_hex_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="sha256:<64 hex digits>"):
        validate_evidence_capture_result(
            dataclasses.replace(VALID_RESULT, content_checksum="sha256:" + "A" * 64)
        )


def test_result_content_length_bytes_zero_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="outside the bounded range"):
        validate_evidence_capture_result(
            dataclasses.replace(VALID_RESULT, content_length_bytes=0)
        )


def test_result_content_length_bytes_over_the_maximum_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="outside the bounded range"):
        validate_evidence_capture_result(
            dataclasses.replace(
                VALID_RESULT,
                content_length_bytes=EVIDENCE_CAPTURE_MAX_CONTENT_BYTES + 1,
            )
        )


def test_result_capture_disposition_outside_the_closed_vocabulary_is_rejected() -> None:
    with pytest.raises(ContractSemanticError, match="capture_disposition"):
        validate_evidence_capture_result(
            dataclasses.replace(VALID_RESULT, capture_disposition="overwritten")
        )


def test_result_capture_disposition_already_captured_is_accepted() -> None:
    validate_evidence_capture_result(
        dataclasses.replace(VALID_RESULT, capture_disposition="already_captured")
    )


# --------------------------------------------------------------------------
# Stated size and digest, and audio captures (R151 row 23)
# --------------------------------------------------------------------------

_WAVE = b"RIFF\x04\x00\x00\x00WAVE"


def _digest(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


AUDIO_INPUT = EvidenceCaptureInput(
    source_native_id="clip-1",
    media_type="audio/wav",
    content_base64=base64.b64encode(_WAVE).decode("ascii"),
    content_length_bytes=len(_WAVE),
    content_checksum=_digest(_WAVE),
)


def test_a_text_capture_may_state_its_size_and_digest_and_is_held_to_them() -> None:
    stated = dataclasses.replace(
        VALID_INPUT, content_length_bytes=5, content_checksum=_digest(b"hello")
    )
    validate_evidence_capture_input(stated)
    for changed in (
        dataclasses.replace(stated, content_length_bytes=4),
        dataclasses.replace(stated, content_length_bytes=True),
        dataclasses.replace(stated, content_checksum=_digest(b"other")),
        dataclasses.replace(stated, content_checksum=_digest(b"hello").upper()),
        dataclasses.replace(stated, content_checksum="md5:" + "0" * 32),
    ):
        with pytest.raises(
            ContractSemanticError, match="content_(length_bytes|checksum)"
        ):
            validate_evidence_capture_input(changed)


def test_an_audio_capture_is_admitted_through_the_closed_operation_decoder() -> None:
    validate_evidence_capture_input(AUDIO_INPUT)
    assert decode_evidence_capture_input(AUDIO_INPUT.to_wire()) == AUDIO_INPUT


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"content_length_bytes": None}, "requires both", id="no-size"),
        pytest.param({"content_checksum": None}, "requires both", id="no-digest"),
        pytest.param(
            {"content_base64": None, "text": "RIFF"},
            "only as content_base64",
            id="text",
        ),
        pytest.param(
            {"media_type": "audio/mp4"}, "verified audio-only", id="container"
        ),
        pytest.param({"media_type": "audio/aac"}, "media_type", id="unlisted-audio"),
        pytest.param({"media_type": "video/mp4"}, "media_type", id="video"),
    ],
)
def test_an_audio_capture_is_refused_without_its_claims_or_container(
    changes: dict[str, str | None], message: str
) -> None:
    with pytest.raises(ContractSemanticError, match=message):
        validate_evidence_capture_input(dataclasses.replace(AUDIO_INPUT, **changes))  # type: ignore[arg-type]


def _audio_in_request(content: bytes) -> EvidenceCaptureInput:
    return dataclasses.replace(
        AUDIO_INPUT,
        content_base64=base64.b64encode(content).decode("ascii"),
        content_length_bytes=len(content),
        content_checksum=_digest(content),
    )


def test_audio_in_the_request_stops_at_one_mebibyte_like_all_inline_content() -> None:
    assert EVIDENCE_CAPTURE_MAX_CONTENT_BYTES == 1_048_576
    content = _WAVE + bytes(EVIDENCE_CAPTURE_MAX_CONTENT_BYTES - len(_WAVE))
    at_bound = _audio_in_request(content)
    assert decode_evidence_capture_input(at_bound.to_wire()) == at_bound
    # One byte over spells to as many base64 characters as the bound does, so only the
    # decoded length can refuse it; that decode is itself bounded by the encoded length.
    over = _audio_in_request(content + b"\x00")
    assert len(over.content_base64 or "") == len(at_bound.content_base64 or "")
    with pytest.raises(EvidenceCaptureSizeLimitError, match="decoded content length"):
        decode_evidence_capture_input(over.to_wire())


@pytest.mark.parametrize(
    "characters",
    [
        pytest.param(4 * ((1_048_576 + 2) // 3) + 4, id="one-quantum-over"),
        pytest.param(4 * ((33_554_432 + 2) // 3), id="a-staged-sized-recording"),
    ],
)
def test_longer_inline_audio_is_refused_before_any_base64_decode(
    characters: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_args: object, **_kwargs: object) -> bytes:
        raise AssertionError("an over-long encoding must be refused before it is decoded")

    monkeypatch.setattr(semantics_evidence.base64, "b64decode", never)
    with pytest.raises(EvidenceCaptureSizeLimitError, match="content_base64 length"):
        validate_evidence_capture_input(
            dataclasses.replace(AUDIO_INPUT, content_base64="A" * characters)
        )


def test_the_public_schema_widens_the_result_and_never_the_input() -> None:
    root = Path(__file__).resolve().parents[2]
    schema = root / "contracts" / "application" / "v1" / "schemas" / "evidence.schema.json"
    definitions = json.loads(schema.read_text(encoding="utf-8"))["$defs"]
    maxima = {
        name: definitions[name]["properties"]["content_length_bytes"]["maximum"]
        for name in ("EvidenceCaptureInput", "EvidenceCaptureResult")
    }
    assert maxima == {
        "EvidenceCaptureInput": EVIDENCE_CAPTURE_MAX_CONTENT_BYTES,
        "EvidenceCaptureResult": EVIDENCE_CAPTURE_MAX_AUDIO_BYTES,
    }
    assert "33554432" not in json.dumps(definitions["EvidenceCaptureInput"])


def _box(kind: bytes, *bodies: bytes) -> bytes:
    body = b"".join(bodies)
    return (8 + len(body)).to_bytes(4, "big") + kind + body


def _sized(size: int, kind: bytes, body: bytes = b"") -> bytes:
    """A box that states `size`, whatever it holds."""
    return size.to_bytes(4, "big") + kind + body


def _wide(kind: bytes, *bodies: bytes) -> bytes:
    """A box stating its size in the 64-bit form."""
    body = b"".join(bodies)
    return _sized(1, kind, (16 + len(body)).to_bytes(8, "big") + body)


def _hdlr(handler: bytes = b"soun", *, version: int = 0, name: bytes = b"") -> bytes:
    # Version and flags, a predefined word, the handler type, reserved words and a name.
    return _box(
        b"hdlr", bytes([version]) + bytes(7) + handler + bytes(12) + name + b"\x00"
    )


def _descriptor(tag: int, *bodies: bytes, width: int = 1) -> bytes:
    """An MPEG-4 descriptor, its length written in `width` bytes of seven bits."""
    body = b"".join(bodies)
    sevens = [len(body) >> 7 * shift & 0x7F for shift in reversed(range(width))]
    return bytes([tag, *(value | 0x80 for value in sevens[:-1]), sevens[-1]]) + body


def _esds(
    object_type: int = 0x40,
    stream_type: int = 0x05,
    *,
    flags: int = 0,
    width: int = 1,
) -> bytes:
    # Object type; stream type and two more bits; a buffer size and two bit rates.
    decoder = _descriptor(
        0x04,
        bytes([object_type, stream_type << 2 | 1]) + bytes(11),
        _descriptor(0x05, b"\x12\x08", width=width),
        width=width,
    )
    stream = _descriptor(
        0x03,
        bytes([0, 1, flags]),
        decoder,
        _descriptor(0x06, b"\x02", width=width),
        width=width,
    )
    return _box(b"esds", bytes(4), stream)


def _entry(kind: bytes = b"mp4a", *boxes: bytes, version: int = 0) -> bytes:
    """An audio sample entry: reserved bytes and a data reference, the sound description
    (QuickTime's version 1 states 16 bytes more), then its own boxes."""
    sound = version.to_bytes(2, "big") + bytes(6) + b"\x00\x02\x00\x10" + bytes(4)
    sound += b"\xac\x44\x00\x00" + bytes(16 if version == 1 else 0)
    return _box(kind, bytes(6) + b"\x00\x01" + sound, *(boxes or (_esds(),)))


_ALAC_CONFIG = _box(b"alac", bytes(28))


def _alac(*boxes: bytes, version: int = 0) -> bytes:
    return _entry(b"alac", *(boxes or (_ALAC_CONFIG,)), version=version)


def _visual(kind: bytes = b"avc1") -> bytes:
    """A visual sample entry: its 78 fixed bytes, then a codec configuration."""
    return _box(kind, bytes(6) + b"\x00\x01" + bytes(70), _box(b"avcC", bytes(8)))


def _stsd(
    *entries: bytes, count: int | None = None, verflags: bytes = bytes(4)
) -> bytes:
    stated = len(entries) if count is None else count
    return _box(b"stsd", verflags, stated.to_bytes(4, "big"), *entries)


_STSD = _stsd(_entry())
_STBL = _box(b"stbl", _STSD)
_MINF = _box(b"minf", _STBL)


def _described(*entries: bytes, handler: bytes = b"soun") -> bytes:
    """A track of one handler whose sample description holds `entries`."""
    stbl = _box(b"stbl", _stsd(*entries))
    return _box(b"trak", _box(b"mdia", _hdlr(handler), _box(b"minf", stbl)))


def _trak(handler: bytes = b"soun") -> bytes:
    return _described(_entry(), handler=handler)


_FTYP = _box(b"ftyp", b"M4A \x00\x00\x00\x00M4A mp42")
_MP4 = _FTYP + _box(b"moov", _trak())


def _ogg_checksum(page: bytes) -> int:
    """RFC 3533's page checksum a bit at a time: the reference the validator is held to."""
    register = 0
    for byte in page:
        register ^= byte << 24
        for _ in range(8):
            carry = register & 0x80000000
            register = (register << 1) & 0xFFFFFFFF
            if carry:
                register ^= 0x04C11DB7
    return register


_CONTINUED, _BEGINS, _ENDS = 0x01, 0x02, 0x04


def _page(
    serial: int,
    sequence: int,
    flags: int,
    lacing: list[int],
    body: bytes,
    version: int = 0,
) -> bytes:
    raw = b"".join(
        (
            b"OggS",
            bytes([version, flags]),
            bytes(8),  # granule position
            serial.to_bytes(4, "little"),
            sequence.to_bytes(4, "little"),
            bytes(4),  # checksum, taken as zero while it is computed
            bytes([len(lacing), *lacing]),
            body,
        )
    )
    return raw[:22] + _ogg_checksum(raw).to_bytes(4, "little") + raw[26:]


def _packet(serial: int, sequence: int, packet: bytes, flags: int = 0) -> bytes:
    """One page holding one whole packet."""
    lacing = [255] * (len(packet) // 255) + [len(packet) % 255]
    return _page(serial, sequence, flags, lacing, packet)


_OPUS = b"OpusHead\x01\x02" + bytes(9)
_VORBIS = b"\x01vorbis" + bytes(23)
_SPEEX = b"Speex   " + bytes(72)
_FLAC = b"\x7fFLAC\x01\x00\x00\x01fLaC\x00\x00\x00\x22" + bytes(34)
_THEORA = b"\x80theora" + bytes(35)
_SKELETON = b"fishead\x00" + bytes(56)
#: An identification packet long enough to need a second and a third page.
_LONG = _OPUS.ljust(300, b"\x00")
_LONGER = _OPUS.ljust(510, b"\x00")


def _stream(serial: int, identification: bytes) -> bytes:
    """A whole logical stream: its beginning page, then its ending page."""
    return _packet(serial, 0, identification, _BEGINS) + _packet(serial, 1, b"x", _ENDS)


#: The smallest whole object of each admitted audio type.
_MINIMAL_AUDIO = {
    "audio/mpeg": b"\xff\xfb\x90\x00",
    "audio/mp4": _MP4,
    "audio/ogg": _packet(1, 0, _OPUS, _BEGINS | _ENDS),
    "audio/wav": _WAVE,
}


def _claims(media_type: str, content: bytes) -> dict[str, object]:
    return {
        "source_native_id": "clip-1",
        "media_type": media_type,
        "content_length_bytes": len(content),
        "content_checksum": _digest(content),
    }


@pytest.mark.parametrize("media_type", sorted(_MINIMAL_AUDIO))
def test_a_staged_capture_states_claims_and_its_bytes_are_held_to_them(
    media_type: str,
) -> None:
    content = _MINIMAL_AUDIO[media_type]
    input_ = decode_staged_evidence_capture_input(_claims(media_type, content))
    validate_staged_evidence_capture_content(input_, content)
    flipped = content[:-1] + bytes([content[-1] ^ 0xFF])
    for changed in (content[:-1], content + b"\x00", flipped):
        with pytest.raises(ContractSemanticError, match="content_(length_bytes|checksum)"):
            validate_staged_evidence_capture_content(input_, changed)
    # Right length and digest, wrong container.
    other = b"\x00" * len(content)
    relabelled = decode_staged_evidence_capture_input(_claims(media_type, other))
    with pytest.raises(ContractSemanticError, match="verified audio-only"):
        validate_staged_evidence_capture_content(relabelled, other)


def test_a_staged_capture_is_bounded_before_any_byte_exists() -> None:
    assert EVIDENCE_CAPTURE_MAX_AUDIO_BYTES == 33_554_432
    claims = _claims("audio/wav", _WAVE)
    for length in (1, EVIDENCE_CAPTURE_MAX_AUDIO_BYTES):
        decode_staged_evidence_capture_input({**claims, "content_length_bytes": length})
    with pytest.raises(EvidenceCaptureSizeLimitError):
        decode_staged_evidence_capture_input(
            {**claims, "content_length_bytes": EVIDENCE_CAPTURE_MAX_AUDIO_BYTES + 1}
        )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param({"media_type": "text/plain"}, "media_type", id="text"),
        pytest.param({"media_type": "video/mp4"}, "media_type", id="video"),
        pytest.param({"media_type": "audio/aac"}, "media_type", id="unlisted-audio"),
        pytest.param({"content_length_bytes": None}, "requires both", id="no-size"),
        pytest.param({"content_checksum": None}, "requires both", id="no-digest"),
        pytest.param({"content_length_bytes": 0}, "bounded range", id="empty"),
        pytest.param({"content_length_bytes": True}, "content_length_bytes", id="bool"),
        pytest.param(
            {"content_checksum": "sha256:" + "A" * 64}, "lowercase", id="digest-case"
        ),
        pytest.param({"content_checksum": "md5:" + "0" * 32}, "sha256", id="md5"),
        pytest.param({"content_base64": "UklGRg=="}, "does not declare", id="base64"),
        pytest.param({"text": "RIFF"}, "does not declare", id="text-member"),
        pytest.param({"path": "/tmp/a.wav"}, "does not declare", id="path"),
        pytest.param(
            {
                "event_at": "2026-01-02T00:00:00Z",
                "observed_at": "2026-01-01T00:00:00Z",
            },
            "event_at",
            id="ordering",
        ),
    ],
)
def test_staged_claims_are_closed_and_audio_only(
    changes: dict[str, object], message: str
) -> None:
    payload = {**_claims("audio/wav", _WAVE), **changes}
    payload = {key: value for key, value in payload.items() if value is not None}
    with pytest.raises((ContractDecodeError, ContractSemanticError), match=message):
        decode_staged_evidence_capture_input(payload)


def test_the_ordinary_operation_never_accepts_a_staged_shape() -> None:
    with pytest.raises(ContractSemanticError, match="exactly one of"):
        decode_evidence_capture_input(_claims("audio/wav", _WAVE))


@pytest.mark.parametrize("media_type", sorted(_MINIMAL_AUDIO))
def test_an_audio_result_may_report_up_to_the_staged_maximum(media_type: str) -> None:
    audio = dataclasses.replace(
        VALID_RESULT,
        media_type=media_type,
        content_length_bytes=EVIDENCE_CAPTURE_MAX_AUDIO_BYTES,
    )
    validate_evidence_capture_result(audio)
    with pytest.raises(ContractSemanticError, match="outside the bounded range"):
        validate_evidence_capture_result(
            dataclasses.replace(
                audio, content_length_bytes=EVIDENCE_CAPTURE_MAX_AUDIO_BYTES + 1
            )
        )


@pytest.mark.parametrize("media_type", ["text/markdown", "text/plain"])
def test_a_text_result_stays_at_one_mebibyte(media_type: str) -> None:
    text = dataclasses.replace(
        VALID_RESULT,
        media_type=media_type,
        content_length_bytes=EVIDENCE_CAPTURE_MAX_CONTENT_BYTES,
    )
    validate_evidence_capture_result(text)
    for length in (
        EVIDENCE_CAPTURE_MAX_CONTENT_BYTES + 1,
        EVIDENCE_CAPTURE_MAX_AUDIO_BYTES,
    ):
        with pytest.raises(ContractSemanticError, match="outside the bounded range"):
            validate_evidence_capture_result(
                dataclasses.replace(text, content_length_bytes=length)
            )


def test_an_audio_result_is_accepted_and_a_video_one_is_not() -> None:
    validate_evidence_capture_result(
        dataclasses.replace(VALID_RESULT, media_type="audio/mpeg")
    )
    with pytest.raises(ContractSemanticError, match="media_type"):
        validate_evidence_capture_result(
            dataclasses.replace(VALID_RESULT, media_type="video/mp4")
        )


# --------------------------------------------------------------------------
# Audio containers verified over the whole object, by both routes (R151 row 23)
# --------------------------------------------------------------------------


def _inline(media_type: str, content: bytes) -> None:
    validate_evidence_capture_input(
        dataclasses.replace(_audio_in_request(content), media_type=media_type)
    )


def _staged(media_type: str, content: bytes) -> None:
    claims = decode_staged_evidence_capture_input(_claims(media_type, content))
    validate_staged_evidence_capture_content(claims, content)


def _admitted(media_type: str, content: bytes) -> None:
    for route in (_inline, _staged):
        route(media_type, content)


def _refused(media_type: str, content: bytes) -> None:
    for route in (_inline, _staged):
        with pytest.raises(ContractSemanticError) as refusal:
            route(media_type, content)
        # The whole message: it can carry no byte of the content and no path.
        assert str(refusal.value) == (
            f"content is not a verified audio-only {media_type} container"
        )


@pytest.mark.parametrize("media_type", sorted(_MINIMAL_AUDIO))
def test_the_smallest_object_of_each_audio_type_is_verified(media_type: str) -> None:
    _admitted(media_type, _MINIMAL_AUDIO[media_type])


def _movie(*boxes: bytes) -> bytes:
    return _FTYP + _box(b"moov", *boxes)


def _track(*boxes: bytes) -> bytes:
    return _movie(_box(b"trak", *boxes))


def _media(*boxes: bytes) -> bytes:
    return _track(_box(b"mdia", *boxes))


def _sampled(*boxes: bytes) -> bytes:
    """A sound track around the sample table boxes given."""
    return _media(_hdlr(), _box(b"minf", _box(b"stbl", *boxes)))


def _data(value: bytes) -> bytes:
    return _box(b"data", b"\x00\x00\x00\x01" + bytes(4), value)


def _item_metadata(*items: bytes) -> bytes:
    """A `meta` as ISO files write it, a full box, around an `ilst` of `items`."""
    return _box(b"meta", bytes(4), _hdlr(b"mdir"), _box(b"ilst", *items))


def _keyed_metadata(*boxes: bytes) -> bytes:
    """A `meta` as QuickTime writes it, a plain box naming its items with `keys`."""
    return _box(b"meta", _hdlr(b"mdta"), *boxes)


def _udta(*boxes: bytes) -> bytes:
    """A sound movie whose user data holds `boxes`."""
    return _movie(_trak(), _box(b"udta", *boxes))


def _decoded(esds: bytes) -> bytes:
    """A sound movie whose `mp4a` entry is configured by `esds`."""
    return _movie(_described(_entry(b"mp4a", esds)))


_SOUND = _box(b"mdia", _hdlr(), _MINF)
_VIDEO = _described(_visual(), handler=b"vide")

#: As ffmpeg writes AAC: the movie after its media, its writer named in the metadata.
_AS_FFMPEG = (
    _box(b"ftyp", b"M4A \x00\x00\x02\x00M4A isomiso2")
    + _box(b"free")
    + _box(b"mdat", bytes(32))
    + _box(
        b"moov",
        _box(b"mvhd", bytes(100)),
        _box(
            b"trak",
            _box(b"tkhd", bytes(84)),
            _box(b"edts", _box(b"elst", bytes(16))),
            _box(
                b"mdia",
                _box(b"mdhd", bytes(24)),
                _hdlr(name=b"SoundHandler"),
                _box(
                    b"minf",
                    _box(b"smhd", bytes(8)),
                    _box(b"dinf", _box(b"dref", bytes(16))),
                    _box(
                        b"stbl",
                        _stsd(
                            _entry(b"mp4a", _esds(width=4), _box(b"btrt", bytes(12)))
                        ),
                        *(
                            _box(kind, bytes(20))
                            for kind in (b"stts", b"stsc", b"stsz", b"stco")
                        ),
                        _box(b"sgpd", bytes(18)),
                        _box(b"sbgp", bytes(20)),
                    ),
                ),
            ),
        ),
        _box(b"udta", _item_metadata(_box(b"\xa9too", _data(b"Lavf")))),
    )
)

#: As QuickTime writes it: a data handler of its own, and the decoder inside a `wave`.
_AS_QUICKTIME = (
    _box(b"ftyp", b"qt  \x00\x00\x02\x00qt  ")
    + _box(b"wide")
    + _box(b"mdat", bytes(32))
    + _box(
        b"moov",
        _box(
            b"trak",
            _box(
                b"mdia",
                _hdlr(),
                _box(
                    b"minf",
                    _box(b"smhd", bytes(8)),
                    _hdlr(b"url "),
                    _box(
                        b"stbl",
                        _stsd(
                            _entry(
                                b"mp4a",
                                _box(
                                    b"wave",
                                    _box(b"frma", b"mp4a"),
                                    _box(b"mp4a", bytes(4)),
                                    _esds(),
                                    _box(bytes(4)),
                                ),
                                _box(b"chan", bytes(24)),
                                version=1,
                            )
                        ),
                    ),
                ),
            ),
        ),
        _box(b"udta", _box(b"\xa9swr", b"\x00\x04\x55\xc4Lavf")),
    )
)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_movie(_trak(), _trak()), id="two-sound-tracks"),
        pytest.param(_movie(_described(_entry(), _alac())), id="two-audio-entries"),
        pytest.param(_AS_FFMPEG, id="as-ffmpeg-writes-it"),
        pytest.param(_AS_QUICKTIME, id="as-quicktime-writes-it"),
        pytest.param(
            _movie(
                _described(
                    _alac(
                        _box(
                            b"wave",
                            _box(b"frma", b"alac"),
                            _ALAC_CONFIG,
                            _box(bytes(4)),
                        ),
                        version=1,
                    )
                )
            ),
            id="quicktime-apple-lossless",
        ),
        pytest.param(
            _movie(
                _described(_entry(b"mp4a", _esds(), _box(b"sbtd", bytes(12)))),
                _described(_alac(_ALAC_CONFIG, _box(b"chan", bytes(24)))),
            ),
            id="the-boxes-apple-adds-to-an-entry",
        ),
        pytest.param(
            _track(
                _SOUND,
                _box(b"udta", _box(b"titl", bytes(6)), _box(b"name", b"a name")),
                _keyed_metadata(
                    _box(b"keys", bytes(8)),
                    _box(b"ilst", _box(b"\x00\x00\x00\x01", _data(b"x"))),
                ),
            ),
            id="metadata-beside-the-media",
        ),
        pytest.param(
            _media(_hdlr(), _box(b"minf", _hdlr(b"alis"), _STBL)),
            id="quicktime-alias-data-handler",
        ),
        pytest.param(
            _FTYP
            + _wide(
                b"moov",
                _wide(
                    b"trak",
                    _wide(b"mdia", _hdlr(), _wide(b"minf", _wide(b"stbl", _STSD))),
                ),
            )
            + _wide(b"mdat", bytes(10)),
            id="64-bit-sizes",
        ),
        pytest.param(_MP4 + _sized(0, b"mdat", bytes(40)), id="media-to-the-end"),
        pytest.param(_FTYP + _sized(0, b"moov", _trak()), id="movie-to-the-end"),
        pytest.param(
            _movie(_trak(), _box(b"mvex", _box(b"trex", bytes(24))))
            + _box(b"sidx", bytes(32))
            + _box(b"styp", bytes(16))
            + _box(
                b"moof",
                _box(b"mfhd", bytes(8)),
                _box(
                    b"traf",
                    _box(b"tfhd", bytes(8)),
                    _box(b"tfdt", bytes(12)),
                    _box(b"trun", bytes(12)),
                ),
            )
            + _box(b"mdat", b"x")
            + _box(b"mfra", b"unread"),
            id="fragmented",
        ),
        # Nothing reads boxes out of media data or free space, whatever they spell.
        pytest.param(
            _MP4
            + _box(b"mdat", b"moov cmov trak hdlr")
            + _box(b"free", _box(b"moov", _VIDEO))
            + _box(b"skip", b"trak"),
            id="words-in-media-data-and-free-space",
        ),
    ],
)
def test_an_mp4_of_the_admitted_audio_subset_is_audio(content: bytes) -> None:
    _admitted("audio/mp4", content)


def test_metadata_and_media_may_say_anything_including_the_names_of_boxes() -> None:
    words = b"hoover moov trak mdia hdlr cmov rmra stsd mdat vide avc1"
    content = (
        _FTYP
        + _box(b"mdat", words)
        + _box(
            b"moov",
            _box(
                b"trak",
                _box(b"mdia", _hdlr(name=words), _MINF),
                _box(b"udta", _box(b"name", words)),
            ),
            _box(
                b"udta",
                _box(b"\xa9swr", words),
                _box(b"titl", words),
                _item_metadata(
                    _box(b"\xa9nam", _data(words)),
                    _box(
                        b"----",
                        _box(b"mean", bytes(4), words),
                        _box(b"name", bytes(4), b"moov"),
                        _data(words),
                    ),
                    _box(b"covr", _data(words)),
                ),
            ),
            _keyed_metadata(
                _box(b"keys", bytes(4), words),
                _box(b"ilst", _box(b"\x00\x00\x00\x01", _data(words))),
            ),
        )
    )
    _admitted("audio/mp4", content)


@pytest.mark.parametrize("object_type", [0x40, 0x66, 0x67, 0x68, 0x69, 0x6B])
def test_an_mp4a_entry_may_configure_any_mpeg_audio_decoder(object_type: int) -> None:
    _admitted("audio/mp4", _decoded(_esds(object_type)))


@pytest.mark.parametrize(
    "content",
    [
        # Tracks that are not sound, or none to prove.
        pytest.param(_movie(_VIDEO), id="video-only"),
        pytest.param(_movie(_trak(), _VIDEO), id="audio-then-video"),
        pytest.param(_movie(_VIDEO, _trak()), id="video-then-audio"),
        pytest.param(_movie(_trak(b"vide")), id="video-handler-over-an-audio-entry"),
        pytest.param(_movie(_trak(), _trak(b"text")), id="text-track"),
        pytest.param(_movie(_trak(b"hint")), id="hint-track"),
        pytest.param(_movie(_trak(b"zzzz")), id="unknown-handler"),
        pytest.param(_FTYP, id="the-file-type-box-alone"),
        pytest.param(_movie(_box(b"mvhd", bytes(100))), id="movie-without-a-track"),
        pytest.param(_FTYP + _box(b"mdat", _box(b"moov", _trak())), id="no-movie"),
        # A required box absent, repeated or unreadable.
        pytest.param(_FTYP + _MP4, id="two-file-types"),
        pytest.param(_MP4 + _box(b"moov", _trak()), id="two-movies"),
        pytest.param(_MP4 + _box(b"moov", _VIDEO), id="a-second-movie-of-video"),
        pytest.param(_track(_box(b"tkhd", bytes(84))), id="track-without-media"),
        pytest.param(_track(_SOUND, _SOUND), id="track-with-two-media"),
        pytest.param(_media(_MINF), id="media-without-a-handler"),
        pytest.param(_media(_hdlr(), _hdlr(), _MINF), id="media-with-two-handlers"),
        pytest.param(
            _media(_box(b"hdlr", bytes(8) + b"soun"), _MINF), id="short-handler"
        ),
        pytest.param(_media(_hdlr(version=1), _MINF), id="handler-of-another-version"),
        pytest.param(_media(_hdlr()), id="media-without-information"),
        pytest.param(_media(_hdlr(), _MINF, _MINF), id="two-media-informations"),
        pytest.param(_media(_hdlr(), _box(b"minf")), id="no-sample-table"),
        pytest.param(
            _media(_hdlr(), _box(b"minf", _STBL, _STBL)), id="two-sample-tables"
        ),
        pytest.param(_sampled(), id="no-sample-description"),
        pytest.param(_sampled(_STSD, _STSD), id="two-sample-descriptions"),
        pytest.param(
            _sampled(_STSD, _stsd(_visual())), id="a-second-description-of-video"
        ),
        # A track box out of its place.
        pytest.param(_track(_SOUND, _hdlr(b"vide")), id="handler-outside-media"),
        pytest.param(
            _movie(_trak(), _box(b"mdia", _hdlr(b"vide"))), id="media-outside-a-track"
        ),
        pytest.param(_track(_SOUND, _VIDEO), id="track-inside-a-track"),
        pytest.param(_MP4 + _VIDEO, id="track-outside-the-movie"),
        pytest.param(_movie(_trak(), _box(b"moov", _VIDEO)), id="movie-in-the-movie"),
        pytest.param(_movie(_trak(), _box(b"cmov")), id="compressed-movie"),
        pytest.param(_movie(_trak(), _box(b"rmra")), id="reference-movie"),
        # A handler deeper in a sound track, which ffmpeg lets re-type it.
        pytest.param(
            _media(_hdlr(), _box(b"minf", _hdlr(b"vide"), _STBL)), id="video-under-minf"
        ),
        pytest.param(_sampled(_STSD, _hdlr(b"vide")), id="video-under-stbl"),
        pytest.param(
            _track(_SOUND, _box(b"udta", _hdlr(b"vide"))), id="video-under-udta"
        ),
        pytest.param(
            _track(_SOUND, _box(b"meta", bytes(4), _hdlr(b"vide"))),
            id="video-under-meta",
        ),
        pytest.param(
            _media(_hdlr(), _box(b"minf", _hdlr(b"zzzz"), _STBL)),
            id="unknown-under-minf",
        ),
        pytest.param(
            # Its version word spells sound, where a 32-bit box would name its handler.
            _media(
                _hdlr(),
                _box(
                    b"minf",
                    _wide(b"hdlr", b"soun", bytes(4), b"vide", bytes(13)),
                    _STBL,
                ),
            ),
            id="64-bit-handler-under-minf",
        ),
        # A movie or a track tucked inside another box, where ffmpeg still finds a movie.
        pytest.param(
            _FTYP + _box(b"udta", _box(b"moov", _VIDEO)) + _box(b"moov", _trak()),
            id="movie-hidden-ahead-of-the-movie",
        ),
        pytest.param(
            _FTYP + _box(b"wide", _box(b"moov", _VIDEO)) + _box(b"moov", _trak()),
            id="movie-hidden-in-a-placeholder",
        ),
        pytest.param(
            _MP4 + _box(b"moof", _box(b"moov", _VIDEO)), id="movie-hidden-in-a-fragment"
        ),
        pytest.param(
            _MP4 + _box(b"moof", _box(b"traf", _VIDEO)),
            id="track-hidden-in-a-track-fragment",
        ),
        pytest.param(
            _movie(_trak(), _box(b"mvex", _VIDEO)), id="track-hidden-in-extends"
        ),
        pytest.param(
            _track(_SOUND, _box(b"edts", _box(b"moov", _VIDEO))),
            id="movie-hidden-in-edits",
        ),
        pytest.param(
            _media(_hdlr(), _box(b"minf", _box(b"dinf", _VIDEO), _STBL)),
            id="track-hidden-in-data-information",
        ),
        pytest.param(_udta(_box(b"moov", _VIDEO)), id="movie-hidden-in-user-data"),
        pytest.param(
            _udta(_box(b"cmov", bytes(32))), id="compressed-movie-hidden-in-user-data"
        ),
        pytest.param(
            _MP4 + _box(b"udta", _box(b"cmov", bytes(32))),
            id="compressed-movie-hidden-outside-the-movie",
        ),
        pytest.param(_udta(_VIDEO), id="track-hidden-in-user-data"),
        pytest.param(
            _FTYP + _box(b"hoov", _box(b"mvhd", bytes(100))) + _box(b"moov", _trak()),
            id="movie-under-its-other-name",
        ),
        pytest.param(
            _udta(_box(b"hoov", bytes(8))), id="movie-under-its-other-name-hidden"
        ),
        # What would let ffmpeg pass over the sound handler.
        pytest.param(
            _media(_box(b"mdat"), _hdlr(), _MINF), id="media-data-ahead-of-the-handler"
        ),
        pytest.param(
            _track(_box(b"mdat"), _SOUND), id="media-data-ahead-of-the-media-box"
        ),
        # Metadata that is not the metadata admitted.
        pytest.param(_udta(b"not boxes at all"), id="user-data-that-is-not-boxes"),
        pytest.param(_udta(_box(b"zzzz")), id="unknown-user-data"),
        pytest.param(_udta(_box(b"meta", bytes(4))), id="metadata-without-a-handler"),
        pytest.param(
            _udta(_box(b"meta", bytes(4), _box(b"ilst"), _hdlr(b"mdir"))),
            id="metadata-not-opening-with-its-handler",
        ),
        pytest.param(
            _udta(_box(b"meta", bytes(4), _hdlr(b"mdir"), _hdlr(b"mdir"))),
            id="metadata-with-two-handlers",
        ),
        pytest.param(
            _udta(_box(b"meta", bytes(4), _hdlr(b"mdir"), _box(b"iloc", bytes(8)))),
            id="metadata-locating-items",
        ),
        pytest.param(
            _udta(_item_metadata(_box(b"zzzz", _data(b"x")))), id="unknown-item"
        ),
        pytest.param(_udta(_item_metadata(_VIDEO)), id="track-hidden-as-an-item"),
        pytest.param(
            _udta(_item_metadata(_box(b"\xa9nam", _hdlr(b"vide")))),
            id="handler-hidden-in-an-item",
        ),
        pytest.param(
            _udta(_item_metadata(_box(b"\xa9nam", b"loose text"))),
            id="item-that-is-not-boxes",
        ),
        pytest.param(
            _track(_SOUND, _box(b"tref", _box(b"chap", bytes(4)))),
            id="chapter-reference",
        ),
        # Encryption, which leaves the media unprovable.
        pytest.param(_movie(_trak(), _box(b"pssh", bytes(32))), id="protection-system"),
        pytest.param(
            _MP4 + _box(b"moof", _box(b"traf", _box(b"senc", bytes(8)))),
            id="encrypted-fragment",
        ),
        pytest.param(_sampled(_STSD, _box(b"saiz", bytes(9))), id="auxiliary-sizes"),
        # Sizes that do not add up.
        pytest.param(_MP4[:-1], id="last-byte-missing"),
        pytest.param(_MP4 + bytes(7), id="a-header-cut-short"),
        pytest.param(_MP4 + _sized(4096, b"free"), id="box-past-the-end"),
        pytest.param(
            _movie(_trak(), _sized(4096, b"free")) + _box(b"mdat", bytes(8192)),
            id="child-past-its-parent",
        ),
        pytest.param(_MP4 + _sized(4, b"free"), id="box-smaller-than-its-header"),
        pytest.param(_movie(_trak(), _sized(0, b"free")), id="to-the-end-when-nested"),
        pytest.param(
            _FTYP + _sized(0, b"mdat", _box(b"moov", _trak())),
            id="to-the-end-swallowing-the-movie",
        ),
        pytest.param(_MP4 + _sized(1, b"free", bytes(4)), id="64-bit-size-cut-short"),
        pytest.param(
            _MP4 + _sized(1, b"free", (8).to_bytes(8, "big")),
            id="64-bit-size-below-its-header",
        ),
        pytest.param(
            _MP4 + _sized(1, b"free", (2**64 - 1).to_bytes(8, "big")),
            id="64-bit-size-past-the-end",
        ),
    ],
)
def test_an_mp4_outside_the_admitted_subset_is_refused(content: bytes) -> None:
    _refused("audio/mp4", content)


@pytest.mark.parametrize(
    "kind",
    [b"avc1", b"avc3", b"hvc1", b"hev1", b"vp09", b"av01", b"mp4v", b"encv", b"jpeg"],
)
def test_a_visual_sample_entry_is_refused_however_its_track_is_typed(
    kind: bytes,
) -> None:
    for content in (
        # Under a sound handler, alone, beside audio, and shaped as an audio entry.
        _movie(_described(_visual(kind))),
        _movie(_described(_entry(), _visual(kind))),
        _movie(_described(_visual(kind), _entry())),
        _movie(_described(_entry(kind))),
        _movie(_trak(), _described(_visual(kind))),
        _movie(_trak(), _described(_visual(kind), handler=b"vide")),
    ):
        _refused("audio/mp4", content)


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(_entry(b"zzzz"), id="unknown"),
        # Audio, but not a codec this admits.
        pytest.param(_entry(b"Opus", _box(b"dOps", bytes(11))), id="opus"),
        pytest.param(_entry(b"fLaC", _box(b"dfLa", bytes(42))), id="flac"),
        pytest.param(_entry(b"ac-3", _box(b"dac3", bytes(3))), id="ac-3"),
        pytest.param(_entry(b"sowt", _box(b"chan", bytes(24))), id="pcm"),
        # Encrypted, or declaring that it may be.
        pytest.param(
            _entry(b"enca", _esds(), _box(b"sinf", _box(b"frma", b"mp4a"))),
            id="encrypted",
        ),
        pytest.param(
            _entry(b"mp4a", _esds(), _box(b"sinf", _box(b"frma", b"mp4a"))),
            id="protected-mp4a",
        ),
        # A decoder configuration absent, repeated or of another format.
        pytest.param(_entry(b"mp4a", _box(b"btrt", bytes(12))), id="no-configuration"),
        pytest.param(_entry(b"mp4a", _esds(), _esds()), id="two-configurations"),
        pytest.param(
            _entry(b"mp4a", _esds(), _box(b"wave", _esds())), id="configured-twice"
        ),
        pytest.param(_entry(b"alac", _box(b"chan", bytes(24))), id="bare-alac"),
        pytest.param(_entry(b"alac", _esds()), id="alac-configured-as-mp4a"),
        pytest.param(_entry(b"mp4a", _ALAC_CONFIG), id="mp4a-configured-as-alac"),
        # Anything else among an entry's boxes.
        pytest.param(
            _entry(b"mp4a", _esds(), _box(b"avcC", bytes(8))), id="video-configuration"
        ),
        pytest.param(
            _entry(b"mp4a", _box(b"wave", _esds(), _box(b"avcC", bytes(8)))),
            id="video-configuration-in-a-wave",
        ),
        pytest.param(
            _entry(b"mp4a", _box(b"wave", _box(b"frma", b"avc1"), _esds())),
            id="a-wave-naming-another-format",
        ),
        pytest.param(
            _entry(b"mp4a", _box(b"wave", _box(b"wave"), _esds())), id="nested-wave"
        ),
        pytest.param(
            _entry(b"mp4a", _box(b"wave", _box(b"mp4a", _hdlr(b"vide")), _esds())),
            id="a-box-hidden-in-a-wave",
        ),
        pytest.param(
            _entry(b"mp4a", _esds(), _box(bytes(4))), id="terminator-outside-a-wave"
        ),
        pytest.param(_entry(b"mp4a", _esds(), _hdlr(b"vide")), id="handler"),
        pytest.param(_entry(b"mp4a", _esds(), bytes(3)), id="loose-bytes"),
        # A sound description this cannot read.
        pytest.param(_entry(version=2), id="sound-description-version-2"),
        pytest.param(_box(b"mp4a", bytes(27)), id="shorter-than-a-sound-description"),
        pytest.param(
            _box(b"mp4a", bytes(9) + b"\x01" + bytes(18)),
            id="shorter-than-its-version-1",
        ),
        # A size that does not hold.
        pytest.param(_sized(0, b"mp4a", _entry()[8:]), id="to-the-end"),
        pytest.param(_wide(b"mp4a", _entry()[8:]), id="64-bit-size"),
        pytest.param(_sized(4096, b"mp4a", _entry()[8:]), id="past-the-description"),
        pytest.param(_sized(4, b"mp4a"), id="smaller-than-its-header"),
    ],
)
def test_a_sample_entry_not_proved_to_be_admitted_audio_is_refused(
    entry: bytes,
) -> None:
    _refused("audio/mp4", _movie(_described(entry)))


@pytest.mark.parametrize(
    "stsd",
    [
        pytest.param(_stsd(), id="no-entries"),
        pytest.param(_stsd(_entry(), count=0), id="a-count-of-zero"),
        pytest.param(_stsd(_entry(), count=2), id="fewer-entries-than-stated"),
        pytest.param(_stsd(_entry(), _entry(), count=1), id="more-than-stated"),
        pytest.param(_stsd(_entry(), _visual(), count=1), id="video-past-the-count"),
        pytest.param(_stsd(_entry(), count=2**32 - 1), id="an-enormous-count"),
        pytest.param(_stsd(_entry(), bytes(3), count=1), id="bytes-after-the-entries"),
        pytest.param(_stsd(_entry(), verflags=b"\x01\x00\x00\x00"), id="version-1"),
        pytest.param(_box(b"stsd", bytes(6)), id="header-cut-short"),
    ],
)
def test_a_sample_description_that_does_not_add_up_is_refused(stsd: bytes) -> None:
    _refused("audio/mp4", _sampled(stsd))


def _es(*bodies: bytes) -> bytes:
    return _box(b"esds", bytes(4), *bodies)


@pytest.mark.parametrize(
    "esds",
    [
        # An `mp4a` entry can name a video decoder, or one not admitted, only here.
        *(
            pytest.param(_esds(value), id=f"object-type-{value:#04x}")
            for value in (0x00, 0x20, 0x21, 0x23, 0x60, 0x61, 0x65, 0x6A, 0x6C, 0xA9)
        ),
        pytest.param(_esds(0x40, 0x04), id="visual-stream-type"),
        *(
            pytest.param(_esds(flags=value), id=f"stream-flags-{value:#04x}")
            for value in (0x20, 0x40, 0x80)
        ),
        pytest.param(_box(b"esds", b"\x01" + _esds()[9:]), id="version-1"),
        pytest.param(_es(), id="no-descriptor"),
        pytest.param(_es(_descriptor(0x04, bytes(13))), id="no-stream-descriptor"),
        pytest.param(_es(b"\x03\x7f" + bytes(20)), id="length-past-the-box"),
        pytest.param(_es(b"\x03\x80\x80\x80\x80\x14" + bytes(20)), id="long-length"),
        pytest.param(_es(b"\x03\x80"), id="length-cut-short"),
        pytest.param(
            _es(_descriptor(0x03, bytes(2))), id="stream-descriptor-too-short"
        ),
        pytest.param(
            _es(_descriptor(0x03, bytes(3), _descriptor(0x06, bytes(13)))),
            id="no-decoder-descriptor",
        ),
        pytest.param(
            _es(
                _descriptor(0x03, bytes(3), _descriptor(0x04, b"\x40\x15" + bytes(10)))
            ),
            id="decoder-descriptor-too-short",
        ),
    ],
)
def test_an_mp4a_decoder_not_proved_to_be_audio_is_refused(esds: bytes) -> None:
    _refused("audio/mp4", _decoded(esds))


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_stream(1, _OPUS), id="opus"),
        pytest.param(_stream(1, _VORBIS), id="vorbis"),
        pytest.param(_stream(1, _SPEEX), id="speex"),
        pytest.param(_stream(1, _FLAC), id="flac"),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS)
            + _packet(2, 0, _VORBIS, _BEGINS)
            + _packet(1, 1, b"a", _ENDS)
            + _packet(2, 1, b"b", _ENDS),
            id="multiplexed",
        ),
        pytest.param(_stream(1, _OPUS) + _stream(2, _VORBIS), id="chained"),
        pytest.param(
            b"".join(
                _packet(a, 0, _OPUS, _BEGINS)
                + _packet(b, 0, _VORBIS, _BEGINS)
                + _packet(b, 1, b"b", _ENDS)
                + _packet(a, 1, b"a", _ENDS)
                for a, b in ((1, 2), (3, 4))
            ),
            id="chain-of-multiplexed-groups",
        ),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS)
            + _packet(1, 1, b"a")
            + _page(1, 2, _ENDS, [], b""),
            id="ending-page-holding-nothing",
        ),
        pytest.param(
            _page(1, 0, _BEGINS, [255], _LONG[:255])
            + _page(1, 1, _CONTINUED | _ENDS, [45], _LONG[255:]),
            id="identification-over-two-pages",
        ),
        pytest.param(
            _page(1, 0, _BEGINS, [255], _LONGER[:255])
            + _page(1, 1, _CONTINUED, [], b"")
            + _page(1, 2, _CONTINUED, [255], _LONGER[255:])
            + _page(1, 3, _CONTINUED | _ENDS, [0], b""),
            id="identification-over-several-pages",
        ),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS)
            + _page(1, 1, 0, [255], bytes(255))
            + _page(1, 2, _CONTINUED | _ENDS, [1], b"x"),
            id="audio-packet-over-two-pages",
        ),
    ],
)
def test_an_ogg_whose_every_logical_stream_is_audio_is_audio(content: bytes) -> None:
    _admitted("audio/ogg", content)


@pytest.mark.parametrize(
    "content",
    [
        # Streams that are not a recognised audio codec.
        pytest.param(_stream(1, _THEORA), id="theora"),
        pytest.param(_stream(1, _SKELETON), id="skeleton"),
        pytest.param(_stream(1, b"mystery!" + bytes(72)), id="unknown-codec"),
        pytest.param(_stream(1, b"fLaC" + bytes(60)), id="flac-without-its-mapping"),
        pytest.param(_stream(1, b"OpusHead"), id="identification-too-short"),
        pytest.param(_stream(1, _VORBIS[:-1]), id="vorbis-one-byte-short"),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS)
            + _packet(2, 0, _THEORA, _BEGINS)
            + _packet(1, 1, b"a", _ENDS)
            + _packet(2, 1, b"b", _ENDS),
            id="audio-beside-video",
        ),
        pytest.param(
            _packet(1, 0, _SKELETON, _BEGINS)
            + _packet(2, 0, _OPUS, _BEGINS)
            + _packet(2, 1, b"a", _ENDS)
            + _packet(1, 1, b"", _ENDS),
            id="skeleton-beside-audio",
        ),
        pytest.param(_stream(1, _OPUS) + _stream(2, _THEORA), id="audio-then-video"),
        pytest.param(_stream(1, _THEORA) + _stream(2, _OPUS), id="video-then-audio"),
        # Pages that are not whole and true.
        pytest.param(b"OggS\x00" + bytes(22), id="a-bare-header"),
        pytest.param(_stream(1, _OPUS)[:-1], id="last-byte-missing"),
        pytest.param(_stream(1, _OPUS) + b"OggS\x00" + bytes(10), id="header-cut"),
        pytest.param(
            _stream(1, _OPUS) + b"OggS\x00" + bytes(21) + b"\x05\x01",
            id="segment-table-cut",
        ),
        pytest.param(_stream(1, _OPUS) + bytes(40), id="trailing-bytes"),
        pytest.param(
            _stream(1, _OPUS) + _page(2, 0, _BEGINS, [19], _OPUS, version=1),
            id="another-stream-structure-version",
        ),
        pytest.param(_packet(1, 0, _OPUS, _BEGINS | 0x08), id="reserved-flag"),
        pytest.param(_stream(1, _OPUS)[:-1] + b"y", id="wrong-checksum"),
        # Logical streams begun, ended or numbered wrongly.
        pytest.param(_packet(1, 0, _OPUS), id="no-beginning-page"),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS) + _packet(2, 1, b"a"), id="stream-not-begun"
        ),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS) + _packet(1, 1, _OPUS, _BEGINS),
            id="stream-begun-twice",
        ),
        pytest.param(_stream(1, _OPUS) + _stream(1, _OPUS), id="serial-used-again"),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS) + _packet(1, 1, b"a") + _stream(2, _VORBIS),
            id="begun-among-data-pages",
        ),
        pytest.param(_stream(1, _OPUS) + _packet(1, 2, b"a"), id="page-after-the-end"),
        pytest.param(
            _page(1, 0, _BEGINS, [], b"") + _packet(1, 1, _OPUS, _ENDS),
            id="beginning-page-with-no-segment",
        ),
        # A stream that never ends, as a recording cut between two pages leaves one.
        pytest.param(_packet(1, 0, _OPUS, _BEGINS), id="beginning-page-alone"),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS) + _packet(1, 1, b"a"), id="no-ending-page"
        ),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS) + _packet(1, 1, b"a") + _packet(1, 2, b"b"),
            id="cut-between-data-pages",
        ),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS)
            + _packet(2, 0, _VORBIS, _BEGINS)
            + _packet(1, 1, b"a", _ENDS)
            + _packet(2, 1, b"b"),
            id="one-multiplexed-stream-unended",
        ),
        pytest.param(
            _stream(1, _OPUS) + _packet(2, 0, _VORBIS, _BEGINS) + _packet(2, 1, b"a"),
            id="last-chained-stream-unended",
        ),
        # Packets continued wrongly or never finished.
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS | _CONTINUED), id="beginning-marked-continued"
        ),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS) + _packet(1, 1, b"a", _CONTINUED),
            id="continues-nothing",
        ),
        pytest.param(
            _page(1, 0, _BEGINS, [255], _LONG[:255]) + _packet(1, 1, _LONG[255:]),
            id="continuation-unmarked",
        ),
        pytest.param(
            _page(1, 0, _BEGINS, [255], _LONG[:255]), id="identification-unfinished"
        ),
        pytest.param(
            _page(1, 0, _BEGINS | _ENDS, [255], _LONG[:255]),
            id="identification-unfinished-at-the-stream-end",
        ),
        pytest.param(
            _page(1, 0, _BEGINS, [255], _LONG[:255])
            + _page(1, 2, _CONTINUED | _ENDS, [45], _LONG[255:]),
            id="identification-missing-a-page",
        ),
        pytest.param(
            _packet(1, 0, _OPUS, _BEGINS) + _page(1, 1, 0, [255], bytes(255)),
            id="audio-packet-unfinished",
        ),
    ],
)
def test_an_ogg_not_proved_to_hold_only_audio_is_refused(content: bytes) -> None:
    _refused("audio/ogg", content)


def test_the_logical_streams_of_an_ogg_are_bounded() -> None:
    streams = [_packet(serial, 0, _OPUS, _BEGINS | _ENDS) for serial in range(257)]
    _admitted("audio/ogg", b"".join(streams[:256]))
    _refused("audio/ogg", b"".join(streams))


# --------------------------------------------------------------------------
# The admission policy as chat's staging calls it
# --------------------------------------------------------------------------


@pytest.mark.parametrize("media_type", sorted(_MINIMAL_AUDIO))
def test_the_admission_policy_is_public_and_judges_whole_objects(
    media_type: str,
) -> None:
    assert v1.evidence_audio_content_is_admitted is evidence_audio_content_is_admitted
    assert "evidence_audio_content_is_admitted" in v1.__all__
    content = _MINIMAL_AUDIO[media_type]
    assert evidence_audio_content_is_admitted(media_type, content) is True
    assert evidence_audio_content_is_admitted(media_type, bytes(len(content))) is False
    assert evidence_audio_content_is_admitted("video/mp4", content) is False
    assert evidence_audio_content_is_admitted("text/plain", content) is False


@pytest.mark.parametrize(
    ("media_type", "content"),
    [
        pytest.param(None, _MP4, id="no-media-type"),
        pytest.param("audio/mp4", bytearray(_MP4), id="mutable-content"),
        pytest.param("audio/mp4", "ftyp", id="text-content"),
        pytest.param("audio/mp4", None, id="no-content"),
    ],
)
def test_the_admission_policy_refuses_wrong_types_as_a_contract_error(
    media_type: object, content: object
) -> None:
    with pytest.raises(ContractSemanticError):
        evidence_audio_content_is_admitted(media_type, content)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(_AS_FFMPEG, id="as-ffmpeg-writes-it"),
        pytest.param(_AS_QUICKTIME, id="as-quicktime-writes-it"),
        pytest.param(_stream(1, _OPUS) + _stream(2, _VORBIS), id="chained-ogg"),
    ],
)
def test_no_truncation_or_changed_byte_makes_the_admission_policy_raise(
    content: bytes,
) -> None:
    media_type = "audio/ogg" if content.startswith(b"OggS") else "audio/mp4"
    for at in range(len(content)):
        for changed in (
            content[:at],
            content[:at] + b"\x00" + content[at + 1 :],
            content[:at] + b"\x01" + content[at + 1 :],
            content[:at] + b"\xff" + content[at + 1 :],
        ):
            assert evidence_audio_content_is_admitted(media_type, changed) in (
                True,
                False,
            )
