"""The installation-local staged audio capture (R151 row 23).

A recording of up to 32 MiB fits no OVC1 frame and may never be a process argument, so
it reaches Core over the installation-local endpoint in bounded chunks, through four
local controls: open, append, commit and abort. Each carries the `evidence.capture`
request for the recording -- its claims, without `text` or `content_base64` -- and each
passes the same authorization seam as any other `evidence.capture`. Committing records
the bytes through the one capture path: the same validation, idempotency claim, blob,
evidence row, audit and projection barrier as a capture that carried them in the request.

What is staged is held in memory and nowhere else, so there is no second media store, no
staging file or path, and nothing left to find after a restart. An upload is named by a
handle this service mints, pinned to the principal, workspace, idempotency key and claims
it was opened with, and dropped on commit, abort, a step from its owner that does not
match or continue it, the same capture opened again, expiry and shutdown. A step refused
before it reaches the staging area leaves the upload to expire. The only durable bytes
are the blob a commit publishes.
"""

from __future__ import annotations

import base64
import binascii
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final, Protocol

from omnivia_core.contracts.v1 import (
    ERROR_CODE_INVALID_REQUEST,
    ERROR_CODE_RATE_LIMITED,
    EvidenceCaptureInput,
    RequestEnvelope,
    ResponseEnvelope,
)
from omnivia_core_runtime.service.local_control import (
    MAXIMUM_UPLOAD_CHUNK_BYTES,
    LocalControlError,
    LocalControlKind,
    LocalControlRefusal,
    LocalControlRequest,
)
from omnivia_core_runtime.service.operations import application_refusal

__all__ = [
    "MAXIMUM_OPEN_UPLOADS",
    "UPLOAD_LIFETIME_SECONDS",
    "StagedCapture",
    "StagedStep",
    "StagedUploads",
    "UploadOwner",
]

#: How long one upload may stay open, counted from its open: far longer than a local
#: transfer of 32 MiB takes, and short enough that an abandoned one frees its memory.
UPLOAD_LIFETIME_SECONDS: Final = 300.0

#: How many uploads may be open at once, which bounds what staging can ever hold.
# ponytail: two, so at most 64 MiB; raise it if concurrent attaching is ever real.
MAXIMUM_OPEN_UPLOADS: Final = 2

#: The one operation these controls may carry.
_OPERATION: Final = "evidence.capture"

#: Frozen refusals. None quotes a handle, a claim, a byte or a path.
_MESSAGE_NOT_OPEN: Final = "no staged upload is open under this handle"
_MESSAGE_CHANGED: Final = (
    "the request does not match the one the staged upload was opened with, so the "
    "upload was discarded"
)
_MESSAGE_CHUNK: Final = (
    "the chunk does not continue the staged upload, so the upload was discarded"
)
_MESSAGE_INCOMPLETE: Final = "the staged upload was incomplete, so it was discarded"
_MESSAGE_FULL: Final = "too many staged uploads are open"


@dataclass(frozen=True, slots=True)
class UploadOwner:
    """What an upload is pinned to. Every later step must present exactly this."""

    principal: str
    workspace_id: str
    idempotency_key: str
    claims: EvidenceCaptureInput


@dataclass(slots=True)
class _Upload:
    owner: UploadOwner
    expires_at: float
    content: bytearray = field(default_factory=bytearray)


class StagedUploads:
    """The uploads open right now, in memory.

    The caller supplies an authorized :class:`UploadOwner`; this class decides only
    whether that owner may act on a handle and whether the bytes still fit the claims.
    """

    def __init__(self, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._uploads: dict[str, _Upload] = {}

    def __len__(self) -> int:
        with self._lock:
            return len(self._uploads)

    def apply(
        self, control: LocalControlRequest, owner: UploadOwner
    ) -> dict[str, object]:
        """Open, append to or abandon an upload. Committing is :meth:`take`."""
        if control.kind is LocalControlKind.EVIDENCE_UPLOAD_OPEN:
            return {
                "upload_id": self.open(owner),
                "chunk_bytes": MAXIMUM_UPLOAD_CHUNK_BYTES,
                "received_bytes": 0,
            }
        if control.kind is LocalControlKind.EVIDENCE_UPLOAD_APPEND:
            received = self.append(
                control.upload_id, owner, offset=control.offset, encoded=control.chunk
            )
        else:
            assert control.kind is LocalControlKind.EVIDENCE_UPLOAD_ABORT
            received = self.discard(control.upload_id, owner)
        return {"upload_id": control.upload_id, "received_bytes": received}

    def open(self, owner: UploadOwner) -> str:
        """A new, empty upload for `owner`, and the handle that names it."""
        with self._lock:
            self._expire()
            # The same caller starting the same capture again abandons its earlier try,
            # so a client that died mid-transfer can retry at once.
            for upload_id, upload in list(self._uploads.items()):
                earlier = upload.owner
                if (
                    earlier.principal,
                    earlier.workspace_id,
                    earlier.idempotency_key,
                ) == (owner.principal, owner.workspace_id, owner.idempotency_key):
                    del self._uploads[upload_id]
            if len(self._uploads) >= MAXIMUM_OPEN_UPLOADS:
                raise application_refusal(ERROR_CODE_RATE_LIMITED, _MESSAGE_FULL)
            upload_id = secrets.token_hex(16)
            self._uploads[upload_id] = _Upload(
                owner, self._monotonic() + UPLOAD_LIFETIME_SECONDS
            )
            return upload_id

    def append(
        self, upload_id: str, owner: UploadOwner, *, offset: int, encoded: str
    ) -> int:
        """Add the next chunk, and say how many bytes the upload now holds.

        Only the chunk that starts exactly where the upload ends is taken, so a gap, a
        repeat and a reordering are all refused. The bound is checked before a byte is
        stored: an upload never holds more than its claims declare, and the claims were
        bounded before it was opened.
        """
        chunk = _decoded_chunk(encoded)
        with self._lock:
            upload = self._claimed(upload_id, owner)
            declared = owner.claims.content_length_bytes
            assert declared is not None  # the staged decoder requires it
            if (
                chunk is None
                or offset != len(upload.content)
                or offset + len(chunk) > declared
            ):
                del self._uploads[upload_id]
                raise application_refusal(ERROR_CODE_INVALID_REQUEST, _MESSAGE_CHUNK)
            upload.content += chunk
            return len(upload.content)

    def take(self, upload_id: str, owner: UploadOwner) -> bytes:
        """The complete content, spending the upload whatever the caller then does."""
        with self._lock:
            upload = self._claimed(upload_id, owner)
            del self._uploads[upload_id]
        if len(upload.content) != owner.claims.content_length_bytes:
            raise application_refusal(ERROR_CODE_INVALID_REQUEST, _MESSAGE_INCOMPLETE)
        content = bytes(upload.content)
        upload.content.clear()
        return content

    def discard(self, upload_id: str, owner: UploadOwner) -> int:
        """Abandon an upload, and say how many bytes it held."""
        with self._lock:
            upload = self._claimed(upload_id, owner)
            del self._uploads[upload_id]
            return len(upload.content)

    def sweep(self) -> None:
        """Drop every upload past its lifetime."""
        with self._lock:
            self._expire()

    def close(self) -> None:
        """Drop everything staged."""
        with self._lock:
            self._uploads.clear()

    def _claimed(self, upload_id: str, owner: UploadOwner) -> _Upload:
        """The open upload `owner` may act on, under this object's lock.

        A handle held by another principal or workspace answers exactly as one that was
        never issued, and is left alone. Its owner presenting another key or other claims
        loses it.
        """
        self._expire()
        upload = self._uploads.get(upload_id)
        if upload is None or (upload.owner.principal, upload.owner.workspace_id) != (
            owner.principal,
            owner.workspace_id,
        ):
            raise application_refusal(ERROR_CODE_INVALID_REQUEST, _MESSAGE_NOT_OPEN)
        if upload.owner != owner:
            del self._uploads[upload_id]
            raise application_refusal(ERROR_CODE_INVALID_REQUEST, _MESSAGE_CHANGED)
        return upload

    def _expire(self) -> None:
        now = self._monotonic()
        for upload_id, upload in list(self._uploads.items()):
            if upload.expires_at <= now:
                del self._uploads[upload_id]


def _decoded_chunk(encoded: str) -> bytes | None:
    """The chunk's bytes, or `None` unless `encoded` is their canonical base64 and they
    are within the chunk bound."""
    try:
        chunk = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not 0 < len(chunk) <= MAXIMUM_UPLOAD_CHUNK_BYTES:
        return None
    if base64.b64encode(chunk).decode("ascii") != encoded:
        return None
    return chunk


@dataclass(frozen=True, slots=True, repr=False)
class StagedStep:
    """One admitted staging control, on its way to the `evidence.capture` handler.

    ``repr`` is redacted: the control may carry a chunk of the recording.
    """

    uploads: StagedUploads
    control: LocalControlRequest

    def __repr__(self) -> str:
        return f"StagedStep(kind={self.control.kind.value!r}, <redacted>)"


class StagedDispatch(Protocol):
    """Authorize one staging control's request and answer it."""

    def __call__(
        self, request: RequestEnvelope, step: StagedStep
    ) -> ResponseEnvelope: ...


class StagedCapture:
    """What the local transport needs to serve the four staging controls."""

    def __init__(
        self, dispatch: StagedDispatch, uploads: StagedUploads | None = None
    ) -> None:
        self._dispatch = dispatch
        self.uploads = StagedUploads() if uploads is None else uploads

    def answer(
        self, control: LocalControlRequest, request: RequestEnvelope
    ) -> ResponseEnvelope:
        if request.operation != _OPERATION:
            raise LocalControlRefusal(LocalControlError.MALFORMED)
        return self._dispatch(request, StagedStep(self.uploads, control))

    def sweep(self) -> None:
        self.uploads.sweep()

    def close(self) -> None:
        self.uploads.close()
