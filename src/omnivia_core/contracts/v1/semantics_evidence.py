"""Pure semantic validation for the L0 evidence DTOs (`evidence.search`, ADR-039).

Structural decoding lives in :mod:`generated`; this module is the same kind of pure,
standard-library-only layer :mod:`semantics` is for the workspace/governed-memory DTOs,
split out here for its own domain-boundary clarity: an `EvidenceArtifact` is raw L0
material, never governed knowledge, so its invariants are kept separate from
:mod:`semantics`'s `GovernedRecord` invariants rather than folded into that module.
Nothing here parses or produces JSON, and nothing here may depend on runtime, storage,
HTTP, MCP, CLI, Platform, Dev, or a validation framework.

Every public function in this module is a *direct* entry point: a caller may reach it
without going through a tolerant `from_wire` decoder first (a hand-built dataclass, a
value threaded through from another layer, or simply a caller mistake). None of them may
therefore ever raise a raw `TypeError`/`AttributeError` from an unguarded `len()`, regex
match, iteration, or attribute access on a wrongly-typed argument: every such misuse is
caught by an explicit type check up front and reraised as `ContractSemanticError`.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Final

from omnivia_core.contracts.v1.compatibility import ContractSemanticError
from omnivia_core.contracts.v1.generated import (
    EVIDENCE_CHECKSUM_PATTERN,
    EVIDENCE_ID_PATTERN,
    IDENTIFIER_PATTERN,
    MEDIA_TYPE_PATTERN,
    OPAQUE_TOKEN_PATTERN,
    OPEN_CODE_PATTERN,
    TIMESTAMP_PATTERN,
    WORKSPACE_ID_PATTERN,
    EvidenceArtifact,
    EvidenceCaptureInput,
    EvidenceCaptureResult,
    EvidenceReference,
    EvidenceSearchInput,
    EvidenceSearchResult,
    ProvenanceEntry,
    SourceReference,
    SourceSpan,
)
from omnivia_core.contracts.v1.semantics import (
    validate_page_limit,
    validate_record_temporal_metadata,
)

__all__ = [
    "EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES",
    "EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES",
    "EVIDENCE_CAPTURE_MAX_AUDIO_BYTES",
    "EVIDENCE_CAPTURE_MAX_CONTENT_BYTES",
    "EVIDENCE_CAPTURE_SOURCE_KIND",
    "EVIDENCE_CAPTURE_TEXT_MEDIA_TYPES",
    "EVIDENCE_TOMBSTONE_ACTION",
    "EvidenceCaptureSizeLimitError",
    "canonical_timestamp_nanoseconds",
    "decode_evidence_capture_input",
    "decode_evidence_search_input",
    "decode_staged_evidence_capture_input",
    "evidence_audio_signature_matches",
    "validate_evidence_artifact",
    "validate_evidence_capture_input",
    "validate_evidence_capture_result",
    "validate_evidence_search_input",
    "validate_evidence_search_result",
    "validate_staged_evidence_capture_content",
]

_BOUNDED_VALUE_MAX_LENGTH: Final = 128
_OPAQUE_TOKEN_MAX_LENGTH: Final = 512
_EVIDENCE_CHECKSUM_MAX_LENGTH: Final = 256
_MEDIA_TYPE_MAX_LENGTH: Final = 255
_LOCATOR_MAX_LENGTH: Final = 2048
_EXCERPT_MAX_LENGTH: Final = 4096
_QUERY_MAX_LENGTH: Final = 4096
_REASON_COMMENT_MAX_LENGTH: Final = 2048
_DEFAULT_RESULT_LIMIT: Final = 500
"""`EvidenceSearchResult.evidence`'s schema `maxItems`: the ceiling applied when the
request carries no explicit `limit`."""

_PERMISSION_LABELS_MAX_ITEMS: Final = 64
_PROVENANCE_HISTORY_MAX_ITEMS: Final = 1024
_PROVENANCE_ENTRY_EVIDENCE_MAX_ITEMS: Final = 256
"""Every cardinality above is restated from the JSON Schema rather than delegated to it,
for the reason every length bound in this module already is: the tolerant generated decoder
applies no `maxItems`, so an artifact carrying 2000 provenance entries would otherwise
decode, pass semantic validation, and fail only against strict JSON Schema -- and a Context
Pack selecting it would have been validated against a bar the schema does not agree with.

`_PROVENANCE_ENTRY_EVIDENCE_MAX_ITEMS` is the same 256 both evidence arrays declare
(`ProvenanceEntry.evidence` and `CandidateAssertion.evidence`), matching
:mod:`~omnivia_core.contracts.v1.semantics`'s bound on the governed-record side: one number
for one wire shape, wherever that shape is reached from."""

EVIDENCE_TOMBSTONE_ACTION: Final = "tombstoned"
"""The one `ProvenanceEntry.action` value that counts as recording a tombstoning act. A
generic `created`/`modified` entry is not evidence that a tombstone was itself audited."""

EVIDENCE_CAPTURE_TEXT_MEDIA_TYPES: Final = frozenset({"text/plain", "text/markdown"})
"""The textual captures (v1.3 section 6.2): content that is UTF-8 and whose words are
what a search finds."""

EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES: Final = frozenset(
    {"audio/mpeg", "audio/mp4", "audio/ogg", "audio/wav"}
)
"""The audio captures (R151 row 23): opaque bytes, admitted only with the caller's own
digest and size and a matching container signature. No video type is admitted."""

EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES: Final = (
    EVIDENCE_CAPTURE_TEXT_MEDIA_TYPES | EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES
)
"""The exact `evidence.capture` media allowlist. No media-type parameter such as
`charset=` is admitted: the value must match one of these literal strings exactly, not
merely start with one."""

EVIDENCE_CAPTURE_MAX_CONTENT_BYTES: Final = 1_048_576
"""The decoded-byte ceiling `evidence.capture` content carried in the request must fall
within (v1.3 section 6.2), in either form and for every media type, inclusive at both
ends: `content_length_bytes` in `[1, 1_048_576]`."""

EVIDENCE_CAPTURE_MAX_AUDIO_BYTES: Final = 33_554_432
"""The decoded-byte ceiling of a recording whose bytes travel outside the request, by the
installation-local staged route (R151 row 23): 32 MiB, inclusive at both ends, and so the
most an audio capture's result may report. It never widens content carried in a request,
which keeps :data:`EVIDENCE_CAPTURE_MAX_CONTENT_BYTES`."""

EVIDENCE_CAPTURE_SOURCE_KIND: Final = "direct_submission"
"""The one `SourceReference.kind` a captured evidence artifact's persisted source may
carry (v1.3 section 6.3/6.4). `evidence.capture` never produces any other source kind."""

_EVIDENCE_CAPTURE_DISPOSITIONS: Final = frozenset({"created", "already_captured"})
"""The closed `capture_disposition` vocabulary (v1.3 section 6.3). Unlike the open codes
elsewhere in this module, this result field is not forward-open: a caller cannot decide
what to do with a disposition it has never seen, so an unrecognized value is rejected
rather than preserved."""

_EVIDENCE_CAPTURE_MAX_BASE64_LENGTH: Final = 4 * (
    (EVIDENCE_CAPTURE_MAX_CONTENT_BYTES + 2) // 3
)
"""The maximum `content_base64` string length that could possibly decode to no more than
:data:`EVIDENCE_CAPTURE_MAX_CONTENT_BYTES` bytes. Checked before any base64 decode is
attempted, so an oversized encoded payload is rejected on its encoded length alone rather
than after allocating the decoded buffer -- the encoded-size bound v1.3 section 6.2
requires ahead of unbounded base64 allocation."""

_EVIDENCE_CAPTURE_MEMBERS: Final = frozenset(
    {
        "source_native_id",
        "media_type",
        "text",
        "content_base64",
        "content_length_bytes",
        "content_checksum",
        "source_version",
        "event_at",
        "observed_at",
    }
)
"""The closed `evidence.capture` input."""

_STAGED_EVIDENCE_CAPTURE_MEMBERS: Final = _EVIDENCE_CAPTURE_MEMBERS - {
    "text",
    "content_base64",
}
"""The closed input of a staged audio capture, whose bytes travel outside the document."""

_EVIDENCE_ID_RE: Final = re.compile(EVIDENCE_ID_PATTERN)
_IDENTIFIER_RE: Final = re.compile(IDENTIFIER_PATTERN)
_OPAQUE_TOKEN_RE: Final = re.compile(OPAQUE_TOKEN_PATTERN)
_OPEN_CODE_RE: Final = re.compile(OPEN_CODE_PATTERN)
_WORKSPACE_ID_RE: Final = re.compile(WORKSPACE_ID_PATTERN)
_EVIDENCE_CHECKSUM_RE: Final = re.compile(EVIDENCE_CHECKSUM_PATTERN)
_MEDIA_TYPE_RE: Final = re.compile(MEDIA_TYPE_PATTERN)
_TIMESTAMP_RE: Final = re.compile(TIMESTAMP_PATTERN)
_EPOCH_ORDINAL: Final = date(1970, 1, 1).toordinal()


class EvidenceCaptureSizeLimitError(ContractSemanticError):
    """A capture content representation is provably above the decoded-byte ceiling.

    This is deliberately narrower than :class:`ContractSemanticError`: empty content,
    malformed base64 and non-UTF-8 bytes are invalid input, while a well-formed value
    above the advertised bound is the Application Contract's
    ``size_limit_exceeded`` branch.  Keeping that distinction in the shared semantic
    layer lets every transport ask the service for the same canonical classification.
    """


def _require_type(value: object, expected: type | tuple[type, ...], label: str) -> None:
    """Raise unless `value` is an instance of `expected`.

    The one guard every direct-entry-point function in this module runs before doing
    anything else with an argument it did not itself decode: a caller reaching these
    functions without a tolerant `from_wire` decode in front (a hand-built dataclass, a
    plain dict, `None`, a wrong-typed field on an otherwise-valid dataclass) must see a
    `ContractSemanticError`, never a raw `TypeError`/`AttributeError` from whatever this
    module does with `value` next.
    """
    if (
        isinstance(value, bool)
        and expected is not bool
        and not (isinstance(expected, tuple) and bool in expected)
    ):
        raise ContractSemanticError(f"{label}: expected {expected!r}, got bool")
    if not isinstance(value, expected):
        raise ContractSemanticError(
            f"{label}: expected {expected!r}, got {type(value).__name__}"
        )


def _require_str(value: object, label: str) -> str:
    if isinstance(value, bool) or not isinstance(value, str):
        raise ContractSemanticError(
            f"{label}: expected a string, got {type(value).__name__}"
        )
    return value


def _require_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ContractSemanticError(
            f"{label}: expected a boolean, got {type(value).__name__}"
        )
    return value


def _require_int(value: object, label: str) -> int:
    """Raise unless `value` is a real integer, and return it.

    `bool` is refused ahead of `int` deliberately: Python makes `True` an integer equal to
    1, so a hand-built `SourceSpan(start_offset=True)` would otherwise satisfy every
    `>= 0` range check and be honoured as an offset of one. It is a JSON boolean, not a
    JSON number, and the schema says `type: integer`.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ContractSemanticError(
            f"{label}: expected an integer, got {type(value).__name__}"
        )
    return value


def _require_sequence(value: object, label: str) -> Sequence[object]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ContractSemanticError(
            f"{label}: expected a sequence, got {type(value).__name__}"
        )
    return value


def _require_mapping(value: object, label: str) -> Mapping[object, object]:
    if not isinstance(value, Mapping):
        raise ContractSemanticError(
            f"{label}: expected a mapping, got {type(value).__name__}"
        )
    return value


def _validate_identifier(value: object, label: str) -> None:
    text = _require_str(value, label)
    if len(text) > _BOUNDED_VALUE_MAX_LENGTH or not _IDENTIFIER_RE.fullmatch(text):
        raise ContractSemanticError(f"{label}: {text!r} is not a valid Identifier")


def _validate_opaque_token(value: object, label: str) -> None:
    """Validate a server-issued opaque token, held to the same bound and pattern the sibling
    semantic modules hold one to: the token domain is one domain wherever it is reached from,
    and `import_run_id` is reached from both the job side and this one."""
    text = _require_str(value, label)
    if len(text) > _OPAQUE_TOKEN_MAX_LENGTH or not _OPAQUE_TOKEN_RE.fullmatch(text):
        raise ContractSemanticError(f"{label}: {text!r} is not a valid OpaqueToken")


def _validate_open_code(value: object, label: str) -> str:
    text = _require_str(value, label)
    if len(text) > _BOUNDED_VALUE_MAX_LENGTH or not _OPEN_CODE_RE.fullmatch(text):
        raise ContractSemanticError(f"{label}: {text!r} is not a valid OpenCode")
    return text


def _validate_workspace_id(value: object, label: str) -> None:
    text = _require_str(value, label)
    if len(text) > _BOUNDED_VALUE_MAX_LENGTH or not _WORKSPACE_ID_RE.fullmatch(text):
        raise ContractSemanticError(f"{label}: {text!r} is not a valid WorkspaceId")


def _validate_evidence_id(value: object, label: str) -> None:
    text = _require_str(value, label)
    if len(text) > _BOUNDED_VALUE_MAX_LENGTH or not _EVIDENCE_ID_RE.fullmatch(text):
        raise ContractSemanticError(f"{label}: {text!r} is not a valid EvidenceId")


def _validate_evidence_checksum(value: object, label: str) -> None:
    text = _require_str(value, label)
    if len(text) > _EVIDENCE_CHECKSUM_MAX_LENGTH or not _EVIDENCE_CHECKSUM_RE.fullmatch(
        text
    ):
        raise ContractSemanticError(
            f"{label}: {text!r} is not a valid EvidenceChecksum"
        )


def _validate_media_type(value: object, label: str) -> None:
    text = _require_str(value, label)
    if len(text) > _MEDIA_TYPE_MAX_LENGTH or not _MEDIA_TYPE_RE.fullmatch(text):
        raise ContractSemanticError(f"{label}: {text!r} is not a valid MediaType")


def canonical_timestamp_nanoseconds(value: object, label: str = "timestamp") -> int:
    """Return an exact UTC epoch-nanosecond value for one canonical timestamp.

    The contract admits one through nine fractional digits.  ``datetime`` validates
    the calendar and clock fields, but its microsecond field cannot represent the last
    three digits; the fraction is therefore parsed independently and combined with an
    integer day/second offset.  No float participates, so ordering and identity remain
    exact below a microsecond as well as before the Unix epoch.
    """
    text = _require_str(value, label)
    if not _TIMESTAMP_RE.match(text):
        raise ContractSemanticError(
            f"{label}: {text!r} is not a canonical RFC 3339 UTC timestamp "
            "(naive, offset, and malformed spellings are all rejected)"
        )
    try:
        instant = datetime(
            int(text[0:4]),
            int(text[5:7]),
            int(text[8:10]),
            int(text[11:13]),
            int(text[14:16]),
            int(text[17:19]),
            tzinfo=UTC,
        )
    except ValueError as error:
        raise ContractSemanticError(
            f"{label}: {text!r} is not a valid RFC 3339 timestamp"
        ) from error
    fraction = text[20:-1] if text[19:20] == "." else ""
    nanoseconds = int(fraction.ljust(9, "0")) if fraction else 0
    days = instant.date().toordinal() - _EPOCH_ORDINAL
    seconds = (
        days * 86_400 + instant.hour * 3_600 + instant.minute * 60 + instant.second
    )
    return seconds * 1_000_000_000 + nanoseconds


def _parse_timestamp(value: object, label: str) -> int:
    """Validate a timestamp and return its exact ordering key."""
    return canonical_timestamp_nanoseconds(value, label)


def _validate_source_reference(source: object, label: str) -> tuple[str, str]:
    """Validate `source` and return its `(kind, source_id)` identity key."""
    _require_type(source, SourceReference, label)
    assert isinstance(source, SourceReference)
    _validate_open_code(source.kind, f"{label}.kind")
    _validate_identifier(source.source_id, f"{label}.source_id")
    if (
        source.locator is not None
        and len(_require_str(source.locator, f"{label}.locator")) > _LOCATOR_MAX_LENGTH
    ):
        raise ContractSemanticError(
            f"{label}.locator exceeds the maximum length of {_LOCATOR_MAX_LENGTH}"
        )
    if source.retrieved_at is not None:
        _parse_timestamp(source.retrieved_at, f"{label}.retrieved_at")
    return (source.kind, source.source_id)


def _validate_source_span(span: object, label: str) -> None:
    """Raise unless `span` has a bounded `pointer` and a coherent, non-negative offset pair.

    Each present offset must be a *real* integer before it is compared, not merely something
    that answers `< 0`. The schema says `type: integer, minimum: 0`, and two values would
    otherwise slip past a bare comparison: a `bool`, which Python makes an integer and which
    a `>= 0` test silently accepts as an offset of one, and a `str`, which would raise a raw
    `TypeError` out of this contract layer instead of a `ContractSemanticError`.
    """
    _require_type(span, SourceSpan, label)
    assert isinstance(span, SourceSpan)
    if len(_require_str(span.pointer, f"{label}.pointer")) > _LOCATOR_MAX_LENGTH:
        raise ContractSemanticError(
            f"{label}.pointer exceeds the maximum length of {_LOCATOR_MAX_LENGTH}"
        )
    start = None
    if span.start_offset is not None:
        start = _require_int(span.start_offset, f"{label}.start_offset")
        if start < 0:
            raise ContractSemanticError(f"{label}.start_offset must be non-negative")
    end = None
    if span.end_offset is not None:
        end = _require_int(span.end_offset, f"{label}.end_offset")
        if end < 0:
            raise ContractSemanticError(f"{label}.end_offset must be non-negative")
    if start is not None and end is not None and end < start:
        raise ContractSemanticError(
            f"{label}.end_offset is before {label}.start_offset"
        )


def _validate_evidence_reference(
    reference: object, label: str, *, artifact_source_key: tuple[str, str]
) -> None:
    """Validate one `EvidenceReference` nested inside a `ProvenanceEntry`, and require it
    to agree with the owning artifact's exact `(source.kind, source.source_id)` identity.

    A `ProvenanceEntry.evidence` entry naming a different source than the artifact it is
    attached to is a foreign, undeclared source smuggled into this artifact's own
    provenance -- exactly the kind of unaudited cross-artifact reference this artifact's
    append-only history must never allow.
    """
    _require_type(reference, EvidenceReference, label)
    assert isinstance(reference, EvidenceReference)
    source_key = _validate_source_reference(reference.source, f"{label}.source")
    if source_key != artifact_source_key:
        raise ContractSemanticError(
            f"{label}.source {source_key!r} does not agree with this artifact's own source "
            f"{artifact_source_key!r} (foreign, undeclared source evidence)"
        )
    if reference.span is not None:
        _validate_source_span(reference.span, f"{label}.span")
    if (
        reference.excerpt is not None
        and len(_require_str(reference.excerpt, f"{label}.excerpt"))
        > _EXCERPT_MAX_LENGTH
    ):
        raise ContractSemanticError(
            f"{label}.excerpt exceeds the maximum length of {_EXCERPT_MAX_LENGTH}"
        )


def _validate_provenance_entry(
    entry: object, label: str, *, artifact_source_key: tuple[str, str]
) -> str:
    """Validate one `ProvenanceEntry` and every nested `EvidenceReference` it carries.
    Returns the entry's validated `action`.

    `reason_code`/`reason_comment` are optional on the wire and are validated whenever
    present, exactly as :mod:`~omnivia_core.contracts.v1.semantics` validates them on a
    governed record's history: the same `ProvenanceEntry` shape reached from the evidence
    side must not be held to a weaker bar than the same shape reached from the record side,
    or an artifact rejected as a record's history would be accepted as an artifact's.
    Requiring them is a governance-transition concern that L0 evidence has no notion of, so
    only their shape is checked here.
    """
    _require_type(entry, ProvenanceEntry, label)
    assert isinstance(entry, ProvenanceEntry)
    _validate_identifier(entry.actor_id, f"{label}.actor_id")
    _validate_open_code(entry.actor_kind, f"{label}.actor_kind")
    _validate_open_code(entry.action, f"{label}.action")
    _parse_timestamp(entry.occurred_at, f"{label}.occurred_at")
    if entry.reason_code is not None:
        _validate_open_code(entry.reason_code, f"{label}.reason_code")
    if entry.reason_comment is not None:
        comment = _require_str(entry.reason_comment, f"{label}.reason_comment")
        if len(comment) > _REASON_COMMENT_MAX_LENGTH:
            raise ContractSemanticError(
                f"{label}.reason_comment exceeds the maximum length of "
                f"{_REASON_COMMENT_MAX_LENGTH}"
            )
    if entry.evidence is not None:
        references = _require_sequence(entry.evidence, f"{label}.evidence")
        if len(references) > _PROVENANCE_ENTRY_EVIDENCE_MAX_ITEMS:
            raise ContractSemanticError(
                f"{label}.evidence has {len(references)} entries, exceeding the maximum of "
                f"{_PROVENANCE_ENTRY_EVIDENCE_MAX_ITEMS}"
            )
        for index, reference in enumerate(references):
            _validate_evidence_reference(
                reference,
                f"{label}.evidence[{index}]",
                artifact_source_key=artifact_source_key,
            )
    return entry.action


def validate_evidence_artifact(artifact: object) -> None:
    """Raise unless `artifact` is an internally coherent L0 evidence artifact.

    Validates `evidence_id`/`workspace_id` shape; `source.kind`/`source_id` shape and
    bounded `locator`/`retrieved_at` (mirroring `records.schema.json#/$defs/SourceReference`);
    `temporal` (composing :func:`~omnivia_core.contracts.v1.semantics.
    validate_record_temporal_metadata`), plus the evidence-specific rule that `observed_at`,
    when present, must not be after `ingested_at`: a system cannot ingest a fact before it was
    observed, regardless of what `event_at` says; `content_checksum`/`media_type` shape;
    `metadata` is present (an empty object is a valid, deliberate "no metadata" statement,
    but an absent field is not: it must never be conflated with "not yet decided"); every
    `provenance_history` entry is structurally valid, including its optional
    `reason_code`/`reason_comment` and every nested
    `EvidenceReference`/`source`/`span`/`excerpt`, and every nested reference must agree with
    this artifact's own exact `source` identity -- a nested reference naming a different
    source is rejected as foreign, undeclared source evidence; `provenance_history` itself is
    never empty (even first capture is itself a provenance entry); `permission_labels` are
    each a bounded, pattern-valid `OpenCode` with no duplicates (a repeated label is a
    contradiction of a clean label set, not additive detail); `sensitivity`/`parser_status`/
    `ingestion_status` shape; `tombstoned` is a real JSON boolean rather than anything that
    merely tests truthy -- an integer `0`/`1` there would silently decide whether a
    tombstone had to be audited at all; a tombstoned artifact (`tombstoned` true) must carry
    at least one `provenance_history` entry whose `action` is the frozen tombstone action
    (:data:`EVIDENCE_TOMBSTONE_ACTION`) -- a generic `created`/`modified` entry is not
    evidence the tombstoning act itself was audited; and `import_run_id`, when present, is a
    bounded, pattern-valid `OpaqueToken` (absent because evidence may be captured outside an
    import run, but validated when the artifact does name one) -- the same token domain as
    `JobIdentity.job_id` and `ImportCompletionResult.import_run_id`, so a run that completed
    under an opaque job id such as `job/opaque-token` can actually be written into the
    backlink the completion contract promises, rather than naming a run no artifact could
    point back to.

    Every bounded array is held to its schema `maxItems` here as well as in the schema --
    `permission_labels` (:data:`_PERMISSION_LABELS_MAX_ITEMS`), `provenance_history`
    (:data:`_PROVENANCE_HISTORY_MAX_ITEMS`), and each entry's own `evidence`
    (:data:`_PROVENANCE_ENTRY_EVIDENCE_MAX_ITEMS`) -- because the tolerant decoder applies
    no cardinality at all.
    """
    _require_type(artifact, EvidenceArtifact, "artifact")
    assert isinstance(artifact, EvidenceArtifact)

    _validate_evidence_id(artifact.evidence_id, "evidence_id")
    _validate_workspace_id(artifact.workspace_id, "workspace_id")

    artifact_source_key = _validate_source_reference(artifact.source, "source")

    _require_type(artifact.temporal, type(artifact.temporal), "temporal")
    validate_record_temporal_metadata(artifact.temporal)
    if artifact.temporal.observed_at is not None:
        observed_at = _parse_timestamp(
            artifact.temporal.observed_at, "temporal.observed_at"
        )
        ingested_at = _parse_timestamp(
            artifact.temporal.ingested_at, "temporal.ingested_at"
        )
        if observed_at > ingested_at:
            raise ContractSemanticError(
                f"temporal.observed_at {artifact.temporal.observed_at!r} is after "
                f"temporal.ingested_at {artifact.temporal.ingested_at!r}"
            )

    _validate_evidence_checksum(artifact.content_checksum, "content_checksum")
    _validate_media_type(artifact.media_type, "media_type")
    _require_mapping(artifact.metadata, "metadata")

    permission_labels = _require_sequence(
        artifact.permission_labels, "permission_labels"
    )
    if len(permission_labels) > _PERMISSION_LABELS_MAX_ITEMS:
        raise ContractSemanticError(
            f"permission_labels has {len(permission_labels)} entries, exceeding the maximum "
            f"of {_PERMISSION_LABELS_MAX_ITEMS}"
        )
    seen_labels: set[str] = set()
    for index, label in enumerate(permission_labels):
        validated_label = _validate_open_code(label, f"permission_labels[{index}]")
        if validated_label in seen_labels:
            raise ContractSemanticError(
                f"permission_labels[{index}] duplicates {validated_label!r}"
            )
        seen_labels.add(validated_label)

    _validate_open_code(artifact.sensitivity, "sensitivity")
    _validate_open_code(artifact.parser_status, "parser_status")
    _validate_open_code(artifact.ingestion_status, "ingestion_status")

    tombstoned = _require_bool(artifact.tombstoned, "tombstoned")

    provenance_history = _require_sequence(
        artifact.provenance_history, "provenance_history"
    )
    if len(provenance_history) > _PROVENANCE_HISTORY_MAX_ITEMS:
        raise ContractSemanticError(
            f"provenance_history has {len(provenance_history)} entries, exceeding the "
            f"maximum of {_PROVENANCE_HISTORY_MAX_ITEMS}"
        )
    if tombstoned and not provenance_history:
        raise ContractSemanticError(
            "a tombstoned evidence artifact must carry a provenance_history entry whose "
            f"action is {EVIDENCE_TOMBSTONE_ACTION!r}; an empty provenance_history is not "
            "evidence the tombstoning act itself was audited"
        )
    if not provenance_history:
        raise ContractSemanticError(
            "provenance_history must not be empty: even first capture of this artifact is "
            "itself a provenance entry"
        )
    actions: list[str] = []
    for index, entry in enumerate(provenance_history):
        actions.append(
            _validate_provenance_entry(
                entry,
                f"provenance_history[{index}]",
                artifact_source_key=artifact_source_key,
            )
        )

    if tombstoned and EVIDENCE_TOMBSTONE_ACTION not in actions:
        raise ContractSemanticError(
            f"a tombstoned evidence artifact must carry a provenance_history entry whose "
            f"action is {EVIDENCE_TOMBSTONE_ACTION!r}; a generic create/modify entry is not "
            "evidence the tombstoning act itself was audited"
        )

    if artifact.import_run_id is not None:
        _validate_opaque_token(artifact.import_run_id, "import_run_id")


def validate_evidence_search_input(input_: object) -> None:
    """Raise unless `input_` is a structurally and semantically valid `evidence.search`
    input: bounded `query` length, a valid `sensitivity` open code when present, and a
    bounded `limit` when present.
    """
    _require_type(input_, EvidenceSearchInput, "input_")
    assert isinstance(input_, EvidenceSearchInput)
    query = _require_str(input_.query, "query")
    if not (1 <= len(query) <= _QUERY_MAX_LENGTH):
        raise ContractSemanticError(
            f"query length is outside the bounded range [1, {_QUERY_MAX_LENGTH}]"
        )
    if input_.sensitivity is not None:
        _validate_open_code(input_.sensitivity, "sensitivity")
    if input_.include_tombstoned is not None:
        _require_bool(input_.include_tombstoned, "include_tombstoned")
    if input_.limit is not None:
        validate_page_limit(input_.limit)


def decode_evidence_search_input(
    payload: object, path: str = "EvidenceSearchInput"
) -> EvidenceSearchInput:
    """Decode and fully validate `payload` into a semantically valid `EvidenceSearchInput`."""
    input_ = EvidenceSearchInput.from_wire(payload, path)
    validate_evidence_search_input(input_)
    return input_


def validate_evidence_search_result(
    result: object, request: object, expected_workspace_id: object
) -> None:
    """Raise unless every evidence artifact in `result` is valid, belongs to
    `expected_workspace_id`, and agrees with everything `request` (the original,
    already-validated `EvidenceSearchInput`) actually asked for.

    `request` is bound in full, not just `include_tombstoned` in isolation: when
    `request.sensitivity` is set, every returned artifact must carry exactly that
    sensitivity; a tombstoned artifact may appear only when `request.include_tombstoned`
    is explicitly `true` (an absent or `false` request field means "excluded", and this
    function never assumes a default on the caller's behalf); and the number of returned
    artifacts may never exceed `request.limit` when set, or the schema's own default
    result-page ceiling (:data:`_DEFAULT_RESULT_LIMIT`) when it is not.
    """
    _require_type(result, EvidenceSearchResult, "result")
    assert isinstance(result, EvidenceSearchResult)
    _require_type(request, EvidenceSearchInput, "request")
    assert isinstance(request, EvidenceSearchInput)
    validate_evidence_search_input(request)
    _validate_workspace_id(expected_workspace_id, "expected_workspace_id")

    evidence = _require_sequence(result.evidence, "result.evidence")
    max_results = request.limit if request.limit is not None else _DEFAULT_RESULT_LIMIT
    if len(evidence) > max_results:
        raise ContractSemanticError(
            f"result.evidence has {len(evidence)} entries, exceeding the applicable limit of "
            f"{max_results}"
        )

    include_tombstoned = bool(request.include_tombstoned)
    for index, artifact in enumerate(evidence):
        label = f"evidence[{index}]"
        validate_evidence_artifact(artifact)
        assert isinstance(artifact, EvidenceArtifact)
        if artifact.workspace_id != expected_workspace_id:
            raise ContractSemanticError(
                f"{label}.workspace_id {artifact.workspace_id!r} does not match the "
                f"selected workspace {expected_workspace_id!r}"
            )
        if artifact.tombstoned and not include_tombstoned:
            raise ContractSemanticError(
                f"{label} is tombstoned but the request did not set include_tombstoned=true"
            )
        if (
            request.sensitivity is not None
            and artifact.sensitivity != request.sensitivity
        ):
            raise ContractSemanticError(
                f"{label}.sensitivity {artifact.sensitivity!r} does not match the requested "
                f"sensitivity {request.sensitivity!r}"
            )


#: `ftyp` major brands that declare a HEIF or AVIF image or image sequence. Such a file
#: opens with the same box an MP4 recording does.
_IMAGE_MAJOR_BRANDS: Final = frozenset(
    {
        b"avif",
        b"avis",
        b"heic",
        b"heim",
        b"heis",
        b"heix",
        b"hevc",
        b"hevx",
        b"mif1",
        b"msf1",
    }
)


def evidence_audio_signature_matches(
    media_type: str, head: bytes, content_length: int
) -> bool:
    """Whether `head`, the first bytes of a `content_length`-byte object, opens with the
    container signature of `media_type`. False for any media type that is not audio.

    At most the first 27 bytes are read. This proves how the object begins, not that it
    decodes or plays.
    """
    # ponytail: signature only. An MP4 or Ogg container can also carry video or other
    # tracks; parse the track list if a consumer must be told there is none.
    if media_type == "audio/wav":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
    if media_type == "audio/ogg":
        # A whole fixed page header, in the only stream structure version there is.
        return len(head) >= 27 and head[:5] == b"OggS\x00"
    if media_type == "audio/mp4":
        # The leading `ftyp` box: size, type, major brand, minor version, then brands.
        box = int.from_bytes(head[:4], "big")
        return (
            head[4:8] == b"ftyp"
            and 16 <= box <= content_length
            and box % 4 == 0
            and head[8:12] not in _IMAGE_MAJOR_BRANDS
        )
    if media_type != "audio/mpeg":
        return False
    if head[:3] == b"ID3":
        # An ID3v2 header whose synchsafe size leaves something after the tag.
        if len(head) < 10 or head[3] not in (2, 3, 4) or head[4] == 0xFF:
            return False
        if any(byte & 0x80 for byte in head[6:10]):
            return False
        size = (head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]
        return 10 + size < content_length
    # Otherwise an MPEG audio frame header: sync, a defined version, Layer III or II
    # (which also refuses ADTS AAC and a UTF-16 byte order mark), a usable bitrate
    # index and sample rate.
    return (
        len(head) >= 4
        and head[0] == 0xFF
        and head[1] & 0xE0 == 0xE0
        and head[1] & 0x18 != 0x08
        and head[1] & 0x06 in (0x02, 0x04)
        and head[2] & 0xF0 != 0xF0
        and head[2] & 0x0C != 0x0C
    )


def _decode_evidence_capture_content(input_: EvidenceCaptureInput) -> bytes:
    """Raise unless `input_` carries exactly one content form, and return its decoded bytes.

    Checked in this order, each ahead of the next so no step does costly work a cheaper
    prior step could have refused: exactly one of `text`/`content_base64` is present;
    `content_base64`'s own encoded length is bounded before any decode is attempted (the
    encoded-size bound v1.3 section 6.2 requires ahead of unbounded base64 allocation);
    the encoded text decodes as strict RFC 4648 base64 (no whitespace tolerance, no
    non-alphabet characters, exact padding); and only then is the decoded byte length
    bound (:data:`EVIDENCE_CAPTURE_MAX_CONTENT_BYTES`) checked against the real decoded
    bytes -- `text`'s own UTF-8 encoding is bounded the same way, since a `text` value is
    already decoded and skips only the base64 step. Audio is bytes rather than text: it
    arrives only as `content_base64`, and those bytes are not required to be UTF-8.
    """
    has_text = input_.text is not None
    has_base64 = input_.content_base64 is not None
    if has_text == has_base64:
        raise ContractSemanticError(
            "exactly one of text/content_base64 is required, "
            f"found {'both' if has_text else 'neither'}"
        )
    audio = input_.media_type in EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES
    if audio and has_text:
        raise ContractSemanticError("audio content is carried only as content_base64")

    if has_text:
        text = _require_str(input_.text, "text")
        try:
            content = text.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ContractSemanticError(
                f"text is not valid Unicode text: {error}"
            ) from error
    else:
        encoded = _require_str(input_.content_base64, "content_base64")
        if len(encoded) > _EVIDENCE_CAPTURE_MAX_BASE64_LENGTH:
            raise EvidenceCaptureSizeLimitError(
                f"content_base64 length {len(encoded)} exceeds the maximum of "
                f"{_EVIDENCE_CAPTURE_MAX_BASE64_LENGTH} encoded characters, the largest "
                f"encoding that could decode to no more than "
                f"{EVIDENCE_CAPTURE_MAX_CONTENT_BYTES} bytes"
            )
        if not re.fullmatch(r"[A-Za-z0-9+/]*={0,2}", encoded) or len(encoded) % 4 != 0:
            raise ContractSemanticError("content_base64 is not strict RFC 4648 base64")
        try:
            content = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ContractSemanticError(
                f"content_base64 is not strict RFC 4648 base64: {error}"
            ) from error
        if not audio:
            try:
                content.decode("utf-8")
            except UnicodeDecodeError as error:
                raise ContractSemanticError(
                    f"content_base64 does not decode to valid UTF-8: {error}"
                ) from error

    if len(content) > EVIDENCE_CAPTURE_MAX_CONTENT_BYTES:
        raise EvidenceCaptureSizeLimitError(
            f"decoded content length {len(content)} exceeds the maximum of "
            f"{EVIDENCE_CAPTURE_MAX_CONTENT_BYTES} bytes"
        )
    if len(content) < 1:
        raise ContractSemanticError(
            f"decoded content length {len(content)} is outside the bounded range "
            f"[1, {EVIDENCE_CAPTURE_MAX_CONTENT_BYTES}]"
        )
    return content


def _validate_evidence_capture_claims(
    input_: EvidenceCaptureInput, media_type: str, content: bytes
) -> None:
    """Check the caller's own claims about `content`, and an audio capture's signature.

    Audio must state both `content_length_bytes` and `content_checksum`; a capture of any
    media type that states either must state it truthfully. They are only ever checked:
    what Core persists, it computes from the same bytes itself.
    """
    audio = media_type in EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES
    length = input_.content_length_bytes
    checksum = input_.content_checksum
    if audio and (length is None or checksum is None):
        raise ContractSemanticError(
            "audio content requires both content_length_bytes and content_checksum"
        )
    if length is not None and _require_int(length, "content_length_bytes") != len(
        content
    ):
        raise ContractSemanticError(
            "content_length_bytes is not the length of the decoded content"
        )
    if checksum is not None and (
        _require_str(checksum, "content_checksum")
        != f"sha256:{hashlib.sha256(content).hexdigest()}"
    ):
        raise ContractSemanticError(
            "content_checksum is not the lowercase sha256: digest of the decoded content"
        )
    if audio and not evidence_audio_signature_matches(
        media_type, content, len(content)
    ):
        raise ContractSemanticError(
            f"content does not open with the {media_type} container signature"
        )


def validate_evidence_capture_input(input_: object) -> None:
    """Raise unless `input_` is a structurally and semantically valid `evidence.capture`
    input: bounded `source_native_id`/`source_version` identifiers, `media_type` restricted
    to the exact allowlist (:data:`EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES`), exactly one of
    `text`/`content_base64` present and decodable to 1..1,048,576 bytes -- valid UTF-8 for
    text media (:func:`_decode_evidence_capture_content`) -- any stated size and digest
    true, audio additionally stating both and opening with its container signature
    (:func:`_validate_evidence_capture_claims`), and -- when both are present --
    `event_at` not later than `observed_at`.
    """
    _require_type(input_, EvidenceCaptureInput, "input_")
    assert isinstance(input_, EvidenceCaptureInput)

    _validate_identifier(input_.source_native_id, "source_native_id")

    media_type = _require_str(input_.media_type, "media_type")
    if media_type not in EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES:
        raise ContractSemanticError(
            f"media_type {media_type!r} is not one of {sorted(EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES)!r}"
        )

    content = _decode_evidence_capture_content(input_)
    _validate_evidence_capture_claims(input_, media_type, content)
    _validate_evidence_capture_context(input_)


def _validate_evidence_capture_context(input_: EvidenceCaptureInput) -> None:
    """Check the optional provenance claims a capture carries beside its content."""
    if input_.source_version is not None:
        _validate_identifier(input_.source_version, "source_version")

    event_at = None
    observed_at = None
    if input_.event_at is not None:
        event_at = _parse_timestamp(input_.event_at, "event_at")
    if input_.observed_at is not None:
        observed_at = _parse_timestamp(input_.observed_at, "observed_at")
    if event_at is not None and observed_at is not None and event_at > observed_at:
        raise ContractSemanticError(
            f"event_at {input_.event_at!r} is after observed_at {input_.observed_at!r}"
        )


def _decode_closed_capture(
    payload: object, path: str, accepted: frozenset[str]
) -> EvidenceCaptureInput:
    """Decode a capture input, refusing a raw key outside `accepted`.

    Generated DTO ``from_wire`` methods remain additive-tolerant for minor-version
    compatibility.  The operation itself is intentionally closed, though, so a raw key it
    does not declare is rejected before the tolerant DTO layer could discard it.
    """
    if isinstance(payload, Mapping) and any(
        not isinstance(key, str) or key not in accepted for key in payload
    ):
        raise ContractSemanticError(
            f"{path}: contains a member the closed evidence.capture input does not declare"
        )
    return EvidenceCaptureInput.from_wire(payload, path)


def decode_evidence_capture_input(
    payload: object, path: str = "EvidenceCaptureInput"
) -> EvidenceCaptureInput:
    """Decode one closed operation input and fully validate its semantics.

    MCP and the service both use this function.
    """
    input_ = _decode_closed_capture(payload, path, _EVIDENCE_CAPTURE_MEMBERS)
    validate_evidence_capture_input(input_)
    return input_


def decode_staged_evidence_capture_input(
    payload: object, path: str = "EvidenceCaptureInput"
) -> EvidenceCaptureInput:
    """Decode the content-free input of a staged audio capture, and bound it (R151 row 23).

    The installation-local staged route sends the bytes outside the request document, so
    this is `evidence.capture` input without `text` or `content_base64`: audio only, with
    `content_length_bytes` and `content_checksum` required and the length bounded before
    any byte is accepted. :func:`validate_staged_evidence_capture_content` then checks the
    bytes against these claims. This is a private shape, not the public operation input,
    whose length stops at :data:`EVIDENCE_CAPTURE_MAX_CONTENT_BYTES`; this one runs to
    :data:`EVIDENCE_CAPTURE_MAX_AUDIO_BYTES`. The ordinary operation never accepts it:
    :func:`validate_evidence_capture_input` refuses an input carrying neither form.
    """
    input_ = _decode_closed_capture(payload, path, _STAGED_EVIDENCE_CAPTURE_MEMBERS)
    _validate_identifier(input_.source_native_id, "source_native_id")
    media_type = _require_str(input_.media_type, "media_type")
    if media_type not in EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES:
        raise ContractSemanticError(
            f"a staged capture's media_type is one of "
            f"{sorted(EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES)!r}"
        )
    if input_.content_length_bytes is None or input_.content_checksum is None:
        raise ContractSemanticError(
            "audio content requires both content_length_bytes and content_checksum"
        )
    length = _require_int(input_.content_length_bytes, "content_length_bytes")
    if length > EVIDENCE_CAPTURE_MAX_AUDIO_BYTES:
        raise EvidenceCaptureSizeLimitError(
            f"content_length_bytes {length} exceeds the maximum of "
            f"{EVIDENCE_CAPTURE_MAX_AUDIO_BYTES} bytes"
        )
    if length < 1:
        raise ContractSemanticError(
            f"content_length_bytes {length} is outside the bounded range "
            f"[1, {EVIDENCE_CAPTURE_MAX_AUDIO_BYTES}]"
        )
    checksum = _require_str(input_.content_checksum, "content_checksum")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", checksum):
        raise ContractSemanticError(
            "content_checksum must be a lowercase sha256:<64 hex digits> digest"
        )
    _validate_evidence_capture_context(input_)
    return input_


def validate_staged_evidence_capture_content(
    input_: EvidenceCaptureInput, content: bytes
) -> None:
    """Raise unless `content` is exactly what a staged capture's claims describe: the
    stated length and digest, and the media type's container signature."""
    _validate_evidence_capture_claims(input_, input_.media_type, content)


def validate_evidence_capture_result(result: object) -> None:
    """Raise unless `result` is an internally coherent `evidence.capture` result:
    bounded `evidence_id`; `source` is exactly `{kind: "direct_submission", source_id}`
    with a bounded, pattern-valid `source_id` and no `locator`/`retrieved_at` (a direct
    submission's identity is the caller-supplied native id alone, never a locator or a
    retrieval instant borrowed from some other source kind); `media_type` restricted to
    the exact allowlist (:data:`EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES`); `content_checksum`
    is shape-valid and specifically a lowercase `sha256:` digest, not merely any
    `EvidenceChecksum`-shaped algorithm; `content_length_bytes` falls in
    `[1, 1_048_576]` for text and `[1, 33_554_432]` for audio; and `capture_disposition`
    is one of the closed `created`/`already_captured` vocabulary.
    """
    _require_type(result, EvidenceCaptureResult, "result")
    assert isinstance(result, EvidenceCaptureResult)

    _validate_evidence_id(result.evidence_id, "evidence_id")

    source = result.source
    _require_type(source, SourceReference, "source")
    assert isinstance(source, SourceReference)
    if source.kind != EVIDENCE_CAPTURE_SOURCE_KIND:
        raise ContractSemanticError(
            f"source.kind {source.kind!r} must be {EVIDENCE_CAPTURE_SOURCE_KIND!r}"
        )
    _validate_identifier(source.source_id, "source.source_id")
    if source.locator is not None:
        raise ContractSemanticError(
            "source.locator must be absent for a direct_submission source"
        )
    if source.retrieved_at is not None:
        raise ContractSemanticError(
            "source.retrieved_at must be absent for a direct_submission source"
        )

    media_type = _require_str(result.media_type, "media_type")
    if media_type not in EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES:
        raise ContractSemanticError(
            f"media_type {media_type!r} is not one of {sorted(EVIDENCE_CAPTURE_ALLOWED_MEDIA_TYPES)!r}"
        )

    checksum = _require_str(result.content_checksum, "content_checksum")
    _validate_evidence_checksum(checksum, "content_checksum")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", checksum):
        raise ContractSemanticError(
            f"content_checksum {checksum!r} must be a lowercase sha256:<64 hex digits> digest"
        )

    length = _require_int(result.content_length_bytes, "content_length_bytes")
    # A result also answers a staged capture, so audio alone reports up to the staged
    # route's ceiling.
    limit = (
        EVIDENCE_CAPTURE_MAX_AUDIO_BYTES
        if media_type in EVIDENCE_CAPTURE_AUDIO_MEDIA_TYPES
        else EVIDENCE_CAPTURE_MAX_CONTENT_BYTES
    )
    if not (1 <= length <= limit):
        raise ContractSemanticError(
            f"content_length_bytes {length} is outside the bounded range [1, {limit}]"
        )

    disposition = _require_str(result.capture_disposition, "capture_disposition")
    if disposition not in _EVIDENCE_CAPTURE_DISPOSITIONS:
        raise ContractSemanticError(
            f"capture_disposition {disposition!r} is not one of "
            f"{sorted(_EVIDENCE_CAPTURE_DISPOSITIONS)!r}"
        )
