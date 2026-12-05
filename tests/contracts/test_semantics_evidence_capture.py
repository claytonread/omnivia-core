"""Focused semantic tests for `evidence.capture`'s DTOs (ADR-039, v1.3 section 6.2/6.3).

Covers :func:`~omnivia_core.contracts.v1.semantics_evidence.validate_evidence_capture_input`
and :func:`~omnivia_core.contracts.v1.semantics_evidence.validate_evidence_capture_result`:
the exactly-one-of `text`/`content_base64` rule, the strict base64/UTF-8 decode, the
[1, 1_048_576]-byte bound on content in the request, audio included (checked on the encoded
length before any base64 allocation, and again on the real decoded bytes), the caller's
stated size and digest, the audio captures' extra rules, the staged route's content-free
claims and their [1, 33_554_432] bound, the public schema's side of both bounds, the
`event_at`/`observed_at` ordering rule, and the result's
`source`/`media_type`/`content_checksum`/`content_length_bytes`/`capture_disposition` shape.

Standard library only, matching the module under test.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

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
            {"media_type": "audio/mp4"}, "container signature", id="signature"
        ),
        pytest.param({"media_type": "audio/aac"}, "media_type", id="unlisted-audio"),
        pytest.param({"media_type": "video/mp4"}, "media_type", id="video"),
    ],
)
def test_an_audio_capture_is_refused_without_its_claims_or_signature(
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


#: The smallest head each admitted audio container accepts.
_AUDIO_HEADS = {
    "audio/mpeg": b"\xff\xfb\x90\x00",
    "audio/mp4": b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A mp42",
    "audio/ogg": b"OggS\x00" + bytes(22),
    "audio/wav": _WAVE,
}


def _claims(media_type: str, content: bytes) -> dict[str, object]:
    return {
        "source_native_id": "clip-1",
        "media_type": media_type,
        "content_length_bytes": len(content),
        "content_checksum": _digest(content),
    }


@pytest.mark.parametrize("media_type", sorted(_AUDIO_HEADS))
def test_a_staged_capture_states_claims_and_its_bytes_are_held_to_them(
    media_type: str,
) -> None:
    content = _AUDIO_HEADS[media_type] + b"\x01" * 64
    input_ = decode_staged_evidence_capture_input(_claims(media_type, content))
    validate_staged_evidence_capture_content(input_, content)
    for changed in (content[:-1], content + b"\x00", content[:-1] + b"\x02"):
        with pytest.raises(ContractSemanticError, match="content_(length_bytes|checksum)"):
            validate_staged_evidence_capture_content(input_, changed)
    # Right length and digest, wrong container.
    other = b"\x00" * len(content)
    relabelled = decode_staged_evidence_capture_input(_claims(media_type, other))
    with pytest.raises(ContractSemanticError, match="container signature"):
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


@pytest.mark.parametrize("media_type", sorted(_AUDIO_HEADS))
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
