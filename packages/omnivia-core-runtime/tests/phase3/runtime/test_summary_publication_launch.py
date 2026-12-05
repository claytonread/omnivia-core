"""The launch transport for App Release's first publication of the workspace summary.

`--summary-publication-config` names one JSON document. These tests hold its parser to the
closed shape and bounds, drive the packaged startup that composes it, and run managed start
as real processes: the child is given the document, a caller attaches only to a service
composed with exactly what it asks for (the same bytes, or none), and nothing of the
document leaves the file.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import test_managed_start as tms
import test_summary_release_publication as app_release
import test_t0693_workflow_application as app
from omnivia_core_runtime.ownership.discovery import discover
from omnivia_core_runtime.service import main as service_main
from omnivia_core_runtime.service import managed_start as launcher
from omnivia_core_runtime.service import summary_release as release
from omnivia_core_runtime.service.handlers.workflow import WORKFLOW_START_OPERATION
from omnivia_core_runtime.service.transport import LocalSocketTransport, parse_endpoint
from omnivia_core_runtime.workspace.manifest_store import manifest_authorization

from omnivia_core.contracts.v1 import ErrorResponseEnvelope, SuccessResponseEnvelope

#: The managed-start fixture: one bootstrapped installation, with nothing left running.
home = tms.home

OPTION = "--summary-publication-config"
PIN = "--expected-summary-publication-digest"
INVALID = "the summary publication config is not a valid document"
UNMATCHED = "a service is ready but its summary publication config is not the one requested"

CHECKOUT = Path(__file__).resolve().parents[5]
SOURCES = [
    str(CHECKOUT / part)
    for part in (
        "src",
        "services/omnivia-memory/src",
        "packages/omnivia-core-runtime/src",
    )
]


@pytest.fixture(autouse=True)
def checkout_service(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """An `omnivia-core-service` that is this interpreter running this checkout.

    No installed console script is consulted: one on `PATH` may belong to another tree or
    to an interpreter without this one's dependencies. The shim is first on `PATH` for an
    in-process launcher, and is `argv[0]` for a CLI one, so either spawns it again.
    """
    shim = tmp_path_factory.mktemp("bin") / tms.SERVICE_EXECUTABLE
    shim.write_text(
        f"#!{sys.executable}\n"
        "from omnivia_core_runtime.service.main import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)
    inherited = os.environ.get("PYTHONPATH")
    monkeypatch.setenv(
        "PYTHONPATH", os.pathsep.join(SOURCES + ([inherited] if inherited else []))
    )
    monkeypatch.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(tms, "_locate", lambda: str(shim))
    return shim


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _anchor(**changes: Any) -> dict[str, Any]:
    approved = app_release.anchor()
    return {
        "keyId": approved.key_id,
        "publicKeyHex": approved.public_key.hex(),
        "notBefore": "2026-01-01T00:00:00Z",
        "notAfter": "2027-01-01T11:00:00+11:00",
        **changes,
    }


def _document(**changes: Any) -> dict[str, Any]:
    publication = app_release.publish()
    return {
        "manifestB64": _b64(publication.manifest),
        "signatureB64": _b64(publication.signature),
        "trustAnchors": [_anchor()],
        "enabled": False,
        **changes,
    }


def _raw(document: dict[str, Any]) -> bytes:
    return json.dumps(document).encode()


def _digest(raw: bytes) -> str:
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _write(path: Path, raw: bytes, *, mode: int = 0o600) -> Path:
    path.write_bytes(raw)
    path.chmod(mode)
    return path


# --- the document -------------------------------------------------------------------


@pytest.mark.parametrize("enabled", [False, True])
def test_a_launch_document_states_exactly_the_composition_carrier(
    enabled: bool,
) -> None:
    publication = app_release.publish()

    carrier = release.parse_summary_publication_config(_raw(_document(enabled=enabled)))

    assert carrier == release.SummaryFirstPublication(
        manifest=publication.manifest,
        signature=publication.signature,
        trust_anchors=(app_release.anchor(),),
        enabled=enabled,
    )
    # And it is what the existing authority verifies.
    adopted = release.verify_summary_release(
        carrier.publication(),
        trust_anchors=carrier.trust_anchors,
        verification_time=datetime(2026, 6, 1, tzinfo=UTC),
    )
    assert adopted.material["releaseRef"]["releaseId"] == "release-c11-1"


def test_the_loader_checks_shape_and_leaves_verification_to_the_authority() -> None:
    carrier = release.parse_summary_publication_config(
        _raw(
            _document(
                manifestB64=_b64(b"not a manifest"),
                signatureB64=_b64(b"not a signature"),
                enabled=True,
            )
        )
    )
    assert carrier.manifest == b"not a manifest"
    assert carrier.signature == b"not a signature"


def test_each_bound_is_admitted_at_its_limit() -> None:
    carrier = release.parse_summary_publication_config(
        _raw(
            _document(
                manifestB64=_b64(b"m" * release.MAX_SUMMARY_RELEASE_MANIFEST_BYTES),
                signatureB64=_b64(b"s" * release.MAX_SUMMARY_RELEASE_SIGNATURE_BYTES),
                trustAnchors=[
                    _anchor(keyId=f"{number}".rjust(128, "k"))
                    for number in range(release.MAX_SUMMARY_TRUST_ANCHORS)
                ],
            )
        )
    )
    assert len(carrier.manifest) == release.MAX_SUMMARY_RELEASE_MANIFEST_BYTES
    assert len(carrier.signature) == release.MAX_SUMMARY_RELEASE_SIGNATURE_BYTES
    assert len(carrier.trust_anchors) == release.MAX_SUMMARY_TRUST_ANCHORS


def _with(**changes: Any) -> Callable[[], bytes]:
    return lambda: _raw(_document(**changes))


def _anchored(**changes: Any) -> Callable[[], bytes]:
    return lambda: _raw(_document(trustAnchors=[_anchor(**changes)]))


def _without(member: str) -> Callable[[], bytes]:
    def build() -> bytes:
        document = _document()
        del document[member]
        return _raw(document)

    return build


def _anchor_without(member: str) -> Callable[[], bytes]:
    def build() -> bytes:
        anchor = _anchor()
        del anchor[member]
        return _raw(_document(trustAnchors=[anchor]))

    return build


REFUSED: dict[str, Callable[[], bytes]] = {
    "empty-file": lambda: b"",
    "not-json": lambda: b"{",
    "not-utf-8": lambda: b"\xff\xfe{}",
    "not-an-object": lambda: b"[]",
    "deeply-nested": lambda: b"[" * 100_000,
    "huge-integer": lambda: b'{"enabled":' + b"1" * 10_000 + b"}",
    "over-the-file-bound": lambda: (
        _raw(_document()) + b" " * release.MAX_SUMMARY_PUBLICATION_CONFIG_BYTES
    ),
    "repeated-member": lambda: b'{"enabled": true, ' + _raw(_document())[1:],
    "float": _with(enabled=1.0),
    "not-a-number": _with(enabled=float("nan")),
    "extra-member": _with(releaseId="release-c11-1"),
    "no-manifest": _without("manifestB64"),
    "no-signature": _without("signatureB64"),
    "no-anchors": _without("trustAnchors"),
    "no-enabled": _without("enabled"),
    "enabled-text": _with(enabled="false"),
    "enabled-number": _with(enabled=0),
    "enabled-null": _with(enabled=None),
    "manifest-not-text": _with(manifestB64=["e30="]),
    "manifest-empty": _with(manifestB64=""),
    "manifest-unpadded": _with(manifestB64="e30"),
    "manifest-over-padded": _with(manifestB64="e30=="),
    "manifest-line-break": _with(manifestB64="e30=\n"),
    "manifest-trailing-bits": _with(manifestB64="e31="),
    "manifest-url-alphabet": _with(manifestB64="-_8="),
    "manifest-not-ascii": _with(manifestB64="é30="),
    "manifest-over-bound": _with(
        manifestB64=_b64(b"m" * (release.MAX_SUMMARY_RELEASE_MANIFEST_BYTES + 1))
    ),
    "signature-empty": _with(signatureB64=""),
    "signature-trailing-bits": _with(signatureB64="e31="),
    "signature-over-bound": _with(
        signatureB64=_b64(b"s" * (release.MAX_SUMMARY_RELEASE_SIGNATURE_BYTES + 1))
    ),
    "anchors-not-a-list": _with(trustAnchors={}),
    "no-anchor-off": _with(trustAnchors=[]),
    "no-anchor-on": _with(trustAnchors=[], enabled=True),
    "too-many-anchors": _with(
        trustAnchors=[
            _anchor(keyId=f"key-{number}")
            for number in range(release.MAX_SUMMARY_TRUST_ANCHORS + 1)
        ]
    ),
    "shared-key-id": _with(trustAnchors=[_anchor(), _anchor()]),
    "anchor-not-an-object": _with(trustAnchors=["app-release-test-key"]),
    "anchor-extra-member": _anchored(retiredAt="2026-06-01T00:00:00Z"),
    "anchor-no-key-id": _anchor_without("keyId"),
    "anchor-no-window-end": _anchor_without("notAfter"),
    "key-id-empty": _anchored(keyId=""),
    "key-id-spaced": _anchored(keyId="release key"),
    "key-id-too-long": _anchored(keyId="k" * 129),
    "key-id-not-text": _anchored(keyId=7),
    "key-short": _anchored(publicKeyHex="ab" * 31),
    "key-long": _anchored(publicKeyHex="ab" * 33),
    "key-uppercase": _anchored(publicKeyHex="AB" * 32),
    "key-spaced": _anchored(publicKeyHex="ab " * 21 + "a"),
    "key-not-hex": _anchored(publicKeyHex="zz" * 32),
    "key-not-text": _anchored(publicKeyHex=None),
    "window-start-naive": _anchored(notBefore="2026-01-01T00:00:00"),
    "window-end-naive": _anchored(notAfter="2027-01-01T00:00:00"),
    "window-start-date-only": _anchored(notBefore="2026-01-01"),
    "window-start-odd-separator": _anchored(notBefore="2026-01-01x00:00:00Z"),
    "window-start-basic-format": _anchored(notBefore="20260101T000000Z"),
    "window-start-week-date": _anchored(notBefore="2026-W01-1T00:00:00Z"),
    "window-start-trailing-line": _anchored(notBefore="2026-01-01T00:00:00Z\n"),
    "window-offset-minutes": _anchored(notBefore="2026-01-01T00:00:00+00:99"),
    "window-start-no-such-day": _anchored(notBefore="2026-02-30T00:00:00Z"),
    "window-start-unreadable": _anchored(notBefore="next year"),
    "window-end-not-text": _anchored(notAfter=1_798_761_600),
    "window-reversed": _anchored(
        notBefore="2027-01-01T00:00:00Z", notAfter="2026-01-01T00:00:00Z"
    ),
    "window-empty-across-offsets": _anchored(
        notBefore="2026-01-01T00:00:00Z", notAfter="2026-01-01T11:00:00+11:00"
    ),
}


@pytest.mark.parametrize("case", REFUSED)
def test_a_malformed_launch_document_is_one_fixed_refusal(case: str) -> None:
    with pytest.raises(release.SummaryPublicationConfigRefused) as refused:
        release.parse_summary_publication_config(REFUSED[case]())
    assert str(refused.value) == INVALID
    # Nothing of the document can be recovered from what the caller holds.
    assert refused.value.__context__ is None
    assert refused.value.__cause__ is None


def test_no_damaged_document_escapes_the_refusal() -> None:
    raw = _raw(_document())
    damaged = [raw[:end] for end in range(len(raw))]
    damaged += [
        raw[:position] + byte + raw[position + 1 :]
        for position in range(len(raw))
        for byte in (b"\x00", b'"', b"}", b"9", b"\xff")
    ]
    for candidate in damaged:
        try:
            release.parse_summary_publication_config(candidate)
        except release.SummaryPublicationConfigRefused:
            pass


def test_the_loader_digests_exactly_the_bytes_it_read(tmp_path: Path) -> None:
    raw = _raw(_document())
    path = _write(tmp_path / "publication.json", raw)

    carrier, digest = release.load_summary_publication_config(path)

    assert digest == _digest(raw)
    assert carrier == release.parse_summary_publication_config(raw)
    assert release.load_summary_publication_config(path, expected_digest=digest) == (
        carrier,
        digest,
    )
    with pytest.raises(release.SummaryPublicationConfigRefused, match="one selected"):
        release.load_summary_publication_config(
            path, expected_digest=_digest(raw + b" ")
        )
    _write(path, raw + b" " * release.MAX_SUMMARY_PUBLICATION_CONFIG_BYTES)
    with pytest.raises(release.SummaryPublicationConfigRefused, match=INVALID):
        release.load_summary_publication_config(path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX modes, symlinks and FIFOs")
@pytest.mark.parametrize(
    "place",
    ["missing", "directory", "group-writable", "other-writable", "symlink", "fifo"],
)
def test_only_a_regular_file_others_cannot_write_is_read(
    tmp_path: Path, place: str
) -> None:
    raw = _raw(_document())
    path = tmp_path / "publication.json"
    if place == "directory":
        path.mkdir()
    elif place == "group-writable":
        _write(path, raw, mode=0o620)
    elif place == "other-writable":
        _write(path, raw, mode=0o602)
    elif place == "symlink":
        path.symlink_to(_write(tmp_path / "target.json", raw))
    elif place == "fifo":
        os.mkfifo(path, 0o600)

    with pytest.raises(release.SummaryPublicationConfigRefused) as refused:
        release.load_summary_publication_config(path)

    assert "cannot be read from a regular file" in str(refused.value)
    assert refused.value.__context__ is None


@pytest.mark.skipif(os.name == "nt", reason="POSIX file ownership")
def test_a_document_another_user_owns_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "publication.json", _raw(_document()))
    # The test cannot give a file away, so it becomes somebody else instead.
    monkeypatch.setattr(os, "geteuid", lambda: path.stat().st_uid + 1)

    with pytest.raises(release.SummaryPublicationConfigRefused, match="regular file"):
        release.load_summary_publication_config(path)


# --- the packaged startup -----------------------------------------------------------


def _serve_argv(root: Path, *extra: str) -> list[str]:
    return [
        "--workspace", str(root / "workspace"),
        "--installation-state", str(root / "installation-state"),
        "--endpoint", tms._endpoint(root),
        *extra,
    ]  # fmt: skip


class _ComposedWithoutServing(Exception):
    """Raised by the composition spy once startup has reached the point under test."""


@pytest.mark.parametrize("enabled", [None, False, True], ids=["absent", "off", "on"])
def test_the_packaged_startup_composes_exactly_the_launch_document(
    home: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool | None
) -> None:
    extra: tuple[str, ...] = ()
    expected = None
    if enabled is not None:
        raw = _raw(_document(enabled=enabled))
        extra = (OPTION, str(_write(home / "publication.json", raw)))
        expected = release.parse_summary_publication_config(raw)
    composed: list[release.SummaryFirstPublication | None] = []

    def compose_then_stop(**kwargs: Any) -> Any:
        composed.append(kwargs["summary_first_publication"])
        raise _ComposedWithoutServing

    monkeypatch.setattr(
        service_main, "_build_production_application_surface", compose_then_stop
    )
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        status = service_main.main(_serve_argv(home, *extra))

    assert status == 1  # startup stopped at composition by design
    assert composed == [expected]


@pytest.mark.parametrize(
    ("case", "said"),
    [
        ("malformed", f"refusing to serve: {INVALID}"),
        ("enabled-without-anchor", f"refusing to serve: {INVALID}"),
        ("missing", "refusing to serve: the summary publication config cannot be read"),
        ("not-the-one-selected", "is not the one selected"),
        ("pin-without-document", f"{PIN} needs {OPTION}"),
    ],
)
def test_an_unusable_launch_document_refuses_startup_before_anything_is_advertised(
    home: Path, case: str, said: str
) -> None:
    document = _document()
    path = home / "publication.json"
    extra = [OPTION, str(path)]
    if case == "malformed":
        _write(path, _raw({**document, "note": "unexpected"}))
    elif case == "enabled-without-anchor":
        _write(path, _raw({**document, "trustAnchors": [], "enabled": True}))
    elif case == "not-the-one-selected":
        _write(path, _raw(document))
        extra += [PIN, _digest(b"another document")]
    elif case == "pin-without-document":
        extra = [PIN, _digest(_raw(document))]
    stdout, stderr = io.StringIO(), io.StringIO()

    with redirect_stdout(stdout), redirect_stderr(stderr):
        status = service_main.main(_serve_argv(home, *extra))

    assert status == 2
    assert said in stderr.getvalue()
    assert document["manifestB64"] not in stderr.getvalue()
    assert stdout.getvalue() == ""  # no readiness report
    assert not (home / "s.sock").exists()
    assert tms._descriptor_document(home) is None


def test_check_only_serves_nothing_and_does_not_read_the_launch_document(
    home: Path,
) -> None:
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        status = service_main.main(
            _serve_argv(home, "--check-only", OPTION, str(home / "absent.json"))
        )
    assert status == 0


# --- managed start, as real processes -----------------------------------------------


def _argv(pid: int) -> str:
    return subprocess.run(
        ["ps", "-ww", "-o", "args=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _readiness(root: Path) -> dict[str, Any]:
    """The running service's live `core.readiness` answer, as the launcher dials it."""
    advertised = discover(tms._runtime_directory(root))
    assert advertised is not None
    workspace = root / "workspace"
    answer = launcher._dial_readiness(
        advertised,
        workspace_id=tms.WORKSPACE_ID,
        expected_authorization=manifest_authorization(
            workspace, tms._manifest_binding(workspace)
        ),
    )
    assert answer is not None
    return answer


def _managed(
    root: Path, path: Path, *, timeout_seconds: float = 60.0
) -> launcher.ManagedStartResult:
    """One in-process managed start, so a test can stand between it and its child."""
    workspace = root / "workspace"
    return launcher.managed_start(
        workspace_root=workspace,
        installation_root=root / "installation-state",
        endpoint_uri=tms._endpoint(root),
        expected_manifest_digest=tms._manifest_binding(workspace),
        required_absent_manifest=tms._registered_manifest(root),
        summary_publication=(path, release.load_summary_publication_config(path)[1]),
        timeout_seconds=timeout_seconds,
    )


def test_a_managed_start_hands_its_child_the_document_and_the_same_bytes_attach(
    home: Path, checkout_service: Path
) -> None:
    document = _document()
    raw = _raw(document)
    path = _write(home / "publication.json", raw)

    code, started, stderr = tms._run(home, OPTION, str(path))

    assert code == 0, stderr
    assert started["status"] == "started"
    (pid,) = tms._service_pids(home)
    argv = _argv(pid)
    assert str(checkout_service) in argv
    assert f"{OPTION} {path}" in argv
    assert f"{PIN} {_digest(raw)}" in argv
    assert _readiness(home)["summary_publication_digest"] == _digest(raw)

    # The same bytes, wherever they are read from, are the same request.
    copy = _write(home / "copy.json", raw)
    for extra in ((OPTION, str(path)), (OPTION, str(copy))):
        code, attached, _ = tms._run(home, *extra)
        assert (code, attached["status"]) == (0, "attached"), extra
        assert (
            attached["service"]["service_instance_id"]
            == started["service"]["service_instance_id"]
        )
    assert tms._service_pids(home) == [pid]

    # What the document carries stays in its file.
    runtime = tms._runtime_directory(home)
    surfaces = "\n".join(
        [
            argv,
            json.dumps(started),
            stderr,
            (runtime / "service.log").read_text(encoding="utf-8"),
            (runtime / "service.json").read_text(encoding="utf-8"),
            json.dumps(_readiness(home)),
        ]
    )
    for carried in (
        document["manifestB64"],
        document["signatureB64"],
        document["trustAnchors"][0]["publicKeyHex"],
        app_release.KEY_ID,
        "release-c11-1",
    ):
        assert carried not in surfaces


@pytest.mark.parametrize(
    "running", ["no-document", "enabled-differs", "reformatted", "none-requested"]
)
def test_a_ready_service_not_composed_as_requested_is_left_alone(
    home: Path, running: str
) -> None:
    wanted = _write(home / "wanted.json", _raw(_document()))
    request: tuple[str, ...] = (OPTION, str(wanted))
    options: tuple[str, ...] = ()
    if running == "none-requested":
        options, request = request, ()
    elif running != "no-document":
        other = (
            _raw(_document(enabled=True))
            if running == "enabled-differs"
            else _raw(_document()) + b"\n"
        )
        options = (OPTION, str(_write(home / "running.json", other)))
    code, first, stderr = tms._run(home, *options)
    assert code == 0, stderr
    (pid,) = tms._service_pids(home)
    descriptor = tms._descriptor_document(home)
    readiness = _readiness(home)

    code, refused, _ = tms._run(home, *request)

    assert code == 1
    assert refused["status"] == "failed"
    assert refused["failure"] == "summary_publication_mismatch"
    assert refused["reason"] == UNMATCHED
    # Neither side's digest is named in the refusal.
    assert "sha256:" not in json.dumps(refused)
    assert (
        refused["service"]["service_instance_id"]
        == first["service"]["service_instance_id"]
    )
    # Neither stopped, replaced nor recomposed.
    assert tms._service_pids(home) == [pid]
    assert tms._descriptor_document(home) == descriptor
    assert _readiness(home) == readiness


def test_without_the_option_the_child_argv_and_readiness_are_what_they_were(
    home: Path,
) -> None:
    code, _, stderr = tms._run(home)

    assert code == 0, stderr
    (pid,) = tms._service_pids(home)
    assert "summary-publication" not in _argv(pid)
    assert set(_readiness(home)) == {
        "ready",
        "state",
        "unmet",
        "workspace_authorization",
    }
    code, attached, stderr = tms._run(home)
    assert (code, attached["status"]) == (0, "attached"), stderr
    assert tms._service_pids(home) == [pid]


@pytest.mark.parametrize(
    "case", ["malformed", "enabled-without-anchor", "missing", "not-the-one-selected"]
)
def test_a_managed_start_given_an_unusable_document_neither_starts_nor_attaches(
    home: Path, case: str
) -> None:
    path = home / "publication.json"
    options = [OPTION, str(path)]
    if case == "malformed":
        _write(path, b"{not json")
    elif case == "enabled-without-anchor":
        _write(path, _raw(_document(trustAnchors=[], enabled=True)))
    elif case == "not-the-one-selected":
        _write(path, _raw(_document()))
        options += [PIN, _digest(b"another document")]

    code, refused, _ = tms._run(home, *options)

    assert (code, refused["failure"], refused["service"]) == (1, "spawn_failure", None)
    assert refused["reason"].startswith("not starting: the summary publication config ")
    assert tms._service_pids(home) == []
    assert tms._descriptor_document(home) is None

    # With a service already running, the same request does not attach to it either.
    assert tms._run(home)[0] == 0
    (pid,) = tms._service_pids(home)
    code, refused, _ = tms._run(home, *options)
    assert (code, refused["failure"]) == (1, "spawn_failure")
    assert tms._service_pids(home) == [pid]


def test_a_document_rewritten_between_launcher_and_child_is_refused_by_the_child(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(home / "publication.json", _raw(_document()))
    original = launcher._spawn

    def rewrite_then_spawn(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        path.write_bytes(_raw(_document(enabled=True)))
        return original(*args, **kwargs)

    monkeypatch.setattr(launcher, "_spawn", rewrite_then_spawn)

    result = _managed(home, path)

    assert result.failure is launcher.ManagedStartFailure.SPAWN_FAILURE
    assert "not the one selected" in result.child_output
    assert tms._service_pids(home) == []
    assert tms._descriptor_document(home) is None


def test_a_child_that_did_not_take_the_document_is_never_reported_started(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(home / "publication.json", _raw(_document()))
    original = launcher._spawn

    def forgetful_spawn(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        return original(*args, **{**kwargs, "publication": None})

    monkeypatch.setattr(launcher, "_spawn", forgetful_spawn)

    result = _managed(home, path, timeout_seconds=15.0)

    assert result.failure is launcher.ManagedStartFailure.READINESS_FAILURE
    assert tms._service_pids(home) == []


@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_the_packaged_service_adopts_only_when_the_document_enables_it(
    home: Path, enabled: bool
) -> None:
    """The whole transport: file, launcher, child, composition and `workflow.start`."""
    # The service verifies against its own clock, so this window is open on any run date.
    anchor = _anchor(notBefore="2000-01-01T00:00:00Z", notAfter="9000-01-01T00:00:00Z")
    path = _write(
        home / "publication.json",
        _raw(_document(trustAnchors=[anchor], enabled=enabled)),
    )
    code, _, stderr = tms._run(home, OPTION, str(path))
    assert code == 0, stderr
    endpoint = parse_endpoint(tms._endpoint(home))
    assert endpoint is not None

    response = LocalSocketTransport(endpoint=endpoint, timeout=30.0).call(
        app.request(
            WORKFLOW_START_OPERATION,
            dict(app_release.SUMMARY),
            request_id="req-launch-summary",
            idempotency_key="idem-launch-summary",
            workspace_id=tms.WORKSPACE_ID,
        )
    )

    if enabled:
        assert isinstance(response, SuccessResponseEnvelope), response
        assert response.result["run"]["state"] == "queued"
    else:
        assert isinstance(response, ErrorResponseEnvelope), response
        assert response.error.code == "not_found"
