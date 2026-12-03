"""The App Release first-publication boundary for `workspace.activity.summary@1.0.0`.

App Release is played here by a test double holding its own key. Core has no signing path:
this file is the only place a summary release is signed.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_application_audit_idempotency_migration as m1
import test_t0688_workflow_runtime_hardening_repository as ip06
import test_t0693_workflow_application as app
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from omnivia_core_runtime.distribution.trusted_runtime import (
    TrustAnchor,
    canonical_json,
)
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service import summary_release as release
from omnivia_core_runtime.service import workspace_summary_workflow as plan
from omnivia_core_runtime.service.handlers.workflow import WORKFLOW_START_OPERATION
from omnivia_core_runtime.service.operations import OperationError
from omnivia_core_runtime.service.workflow_release import (
    WorkspaceWorkflowReleaseAuthority,
)
from omnivia_core_runtime.storage.migrations import materialise_phase0_baseline
from omnivia_core_runtime.storage.workflow_runtime_hardening import (
    read_runtime_definition_binding,
)

KEY_ID = "app-release-test-key"
APP_RELEASE_KEY = Ed25519PrivateKey.generate()
SUMMARY = {
    "workflow_id": plan.WORKSPACE_SUMMARY_WORKFLOW_ID,
    "workflow_version": plan.WORKSPACE_SUMMARY_WORKFLOW_VERSION,
}


def anchor(
    key: Ed25519PrivateKey = APP_RELEASE_KEY,
    *,
    not_before: datetime = datetime(2026, 1, 1, tzinfo=UTC),
    not_after: datetime = datetime(2027, 1, 1, tzinfo=UTC),
    retired_at: datetime | None = None,
) -> TrustAnchor:
    return TrustAnchor(
        key_id=KEY_ID,
        public_key=key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw),
        not_before=not_before,
        not_after=not_after,
        retired_at=retired_at,
    )


def publish(
    *,
    release_id: str = "release-c11-1",
    key: Ed25519PrivateKey = APP_RELEASE_KEY,
    key_id: str = KEY_ID,
    **claim: Any,
) -> release.AppReleasePublication:
    """What App Release hands Core: the exact claim Core executes, unless overridden."""
    manifest = {
        "schema_version": release.SUMMARY_RELEASE_MANIFEST_VERSION,
        "release_id": release_id,
        **release.summary_release_claim(),
        **claim,
        "signing": {"key_id": key_id},
    }
    identity = release.summary_release_identity(manifest)
    signed = key.sign(release.signed_summary_release_bytes(manifest, identity))
    return release.AppReleasePublication(
        manifest=canonical_json({**manifest, "manifest_identity": identity}),
        signature=canonical_json(
            {
                "signature_version": release.SUMMARY_RELEASE_SIGNATURE_VERSION,
                "key_id": key_id,
                "algorithm": "ed25519",
                "manifest_identity": identity,
                "signature": base64.b64encode(signed).decode("ascii"),
            }
        ),
    )


def identity_of(publication: release.AppReleasePublication) -> str:
    return str(json.loads(publication.manifest)["manifest_identity"])


def edited(
    publication: release.AppReleasePublication,
    *,
    manifest: Callable[[dict[str, Any]], None] = lambda _: None,
    signature: Callable[[dict[str, Any]], None] = lambda _: None,
) -> release.AppReleasePublication:
    """The publication with its documents edited after signing."""
    documents = [json.loads(publication.manifest), json.loads(publication.signature)]
    manifest(documents[0])
    signature(documents[1])
    return release.AppReleasePublication(*(canonical_json(item) for item in documents))


def reidentified(
    publication: release.AppReleasePublication, **changes: Any
) -> release.AppReleasePublication:
    """An attacker's edit that recomputes every identity but cannot re-sign."""
    manifest = {**json.loads(publication.manifest), **changes}
    manifest["manifest_identity"] = release.summary_release_identity(manifest)
    signature = json.loads(publication.signature)
    signature["manifest_identity"] = manifest["manifest_identity"]
    return release.AppReleasePublication(
        canonical_json(manifest), canonical_json(signature)
    )


def authority(
    holder: Any,
    *,
    publication: release.AppReleasePublication | None = None,
    anchors: tuple[TrustAnchor, ...] | None = None,
) -> release.FirstPublicationSummaryReleaseAuthority:
    """The boundary, explicitly enabled, over the real post-publication authority."""
    return release.FirstPublicationSummaryReleaseAuthority(
        recorded=WorkspaceWorkflowReleaseAuthority(
            service=holder, workspace_id=app.WORKSPACE_ID
        ),
        publication=publish() if publication is None else publication,
        trust_anchors=(anchor(),) if anchors is None else anchors,
        clock=FakeClock(wall=app.WALL),
        enabled=True,
    )


def start_summary(holder: m1.Owned, resolve_release: Any, *, key: str) -> Any:
    return app.dispatcher(holder, tag=key, resolve_release=resolve_release).dispatch(
        app.request(
            WORKFLOW_START_OPERATION,
            dict(SUMMARY),
            request_id=f"req-{key}",
            idempotency_key=f"idem-{key}",
        )
    )


def written(holder: m1.Owned) -> tuple[int, int, int]:
    """Admitted Runs, sealed plans and committed bindings."""
    return (
        app.count(holder, app.RUNS),
        app.count(holder, app.PLANS),
        app.count(holder, app.BINDINGS),
    )


@pytest.fixture
def owned(tmp_path: Path) -> Iterator[m1.Owned]:
    path = tmp_path / "workspace.sqlite"
    materialise_phase0_baseline(path)
    m1.bootstrap_and_migrate(path, workspace_id=app.WORKSPACE_ID)
    holder = m1.take_ownership(path)
    yield holder
    holder.connection.close()


# --- the accepted artifacts ----------------------------------------------------------


def test_the_accepted_release_is_exactly_these_canonical_addresses() -> None:
    """Moving any address is a new release App Release has to publish, so it is explicit."""
    assert release.summary_release_claim() == {
        "workflow_id": "workspace.activity.summary",
        "workflow_version": "1.0.0",
        "definition_digest": "sha256:aa55d314356b85639321a194acfe5e7d14aaa38332a0d8d33a249a9e587bb7bb",
        "plan_digest": "sha256:2d21ea65f2f438d0a224eb9f3141187aa0770d84ab4e174758a8de23b936aca7",
        "component_implementation_digests": {
            "workspace.activity.summary.write": "sha256:c7cde3e102c3b0919f3d8f8a91da3b9cb28a1cc662ed19d9ceef6cc2c230a975"
        },
        "execution_profile_digest": "sha256:316e53333a1a7da4c895e638c43d3a21a618b7f482e5e95d91b89c2c9b5b07e0",
        "effective_policy_digest": "sha256:2d46207c4ec2de12ad9d4a8111457384c1f1682b7d2478b632cbc4d50d2f6e19",
    }
    profile = plan.workspace_summary_profile()
    profile.verify_content_hash()
    assert profile.policy_defaults_ref == plan.workspace_summary_policy_digest()
    plan.workspace_summary_plan().verify_content_hash()


def test_a_verified_publication_is_adopted_as_exactly_those_artifacts() -> None:
    publication = publish()
    adopted = release.verify_summary_release(
        publication, trust_anchors=(anchor(),), verification_time=app.WALL
    )
    assert adopted.plan == plan.workspace_summary_plan()
    assert adopted.material == {
        "releaseRef": {
            "releaseId": "release-c11-1",
            "manifestIdentity": identity_of(publication),
        },
        **plan.workspace_summary_release_material(),
    }


# --- refusals ------------------------------------------------------------------------


def _drop(name: str) -> Callable[[dict[str, Any]], None]:
    def drop(document: dict[str, Any]) -> None:
        del document[name]

    return drop


def _set(name: str, value: Any) -> Callable[[dict[str, Any]], None]:
    return lambda document: document.update({name: value})


OTHER = "sha256:" + "0" * 64
METADATA = release.SummaryReleaseRefusal.METADATA_INVALID
UNTRUSTED = release.SummaryReleaseRefusal.UNTRUSTED
TAMPERED = release.SummaryReleaseRefusal.TAMPERED
INCOMPATIBLE = release.SummaryReleaseRefusal.INCOMPATIBLE


REFUSED: dict[str, tuple[Callable[[], release.AppReleasePublication], Any]] = {
    "unsigned": (
        lambda: release.AppReleasePublication(publish().manifest, b""),
        METADATA,
    ),
    "signature_missing": (
        lambda: edited(publish(), signature=_drop("signature")),
        METADATA,
    ),
    "signature_not_base64": (
        lambda: edited(publish(), signature=_set("signature", "!!!")),
        METADATA,
    ),
    "manifest_not_json": (
        lambda: release.AppReleasePublication(b"latest", publish().signature),
        METADATA,
    ),
    "manifest_duplicate_member": (
        lambda: release.AppReleasePublication(
            b'{"release_id":"a",' + publish().manifest[1:], publish().signature
        ),
        METADATA,
    ),
    "manifest_unknown_member": (
        lambda: edited(publish(), manifest=_set("channel", "latest")),
        METADATA,
    ),
    "manifest_oversized": (
        lambda: release.AppReleasePublication(
            publish().manifest + b" " * release.MAX_SUMMARY_RELEASE_MANIFEST_BYTES,
            publish().signature,
        ),
        METADATA,
    ),
    "manifest_digest_malformed": (
        lambda: publish(plan_digest="sha256:short"),
        METADATA,
    ),
    "other_key_under_approved_id": (
        lambda: publish(key=Ed25519PrivateKey.generate()),
        UNTRUSTED,
    ),
    "unknown_key_id": (lambda: publish(key_id="somebody-else"), UNTRUSTED),
    "unapproved_algorithm": (
        lambda: edited(publish(), signature=_set("algorithm", "none")),
        UNTRUSTED,
    ),
    "edited_and_reidentified": (
        lambda: reidentified(publish(), release_id="release-c11-forged"),
        UNTRUSTED,
    ),
    "edited_after_signing": (
        lambda: edited(publish(), manifest=_set("release_id", "release-c11-forged")),
        TAMPERED,
    ),
    "signature_of_another_manifest": (
        lambda: release.AppReleasePublication(
            publish().manifest, publish(release_id="release-c11-2").signature
        ),
        TAMPERED,
    ),
    # Authentic, but not exactly what this build executes.
    "another_workflow": (
        lambda: publish(workflow_id="workspace.activity.digest"),
        INCOMPATIBLE,
    ),
    "another_version": (lambda: publish(workflow_version="1.0.1"), INCOMPATIBLE),
    "another_definition": (lambda: publish(definition_digest=OTHER), INCOMPATIBLE),
    "another_plan": (lambda: publish(plan_digest=OTHER), INCOMPATIBLE),
    "another_implementation": (
        lambda: publish(
            component_implementation_digests={
                plan.WORKSPACE_SUMMARY_COMPONENT_ID: OTHER
            }
        ),
        INCOMPATIBLE,
    ),
    "an_extra_component": (
        lambda: publish(
            component_implementation_digests={
                **release.summary_release_claim()["component_implementation_digests"],
                "workspace.activity.summary.send": OTHER,
            }
        ),
        INCOMPATIBLE,
    ),
    "another_profile": (
        lambda: publish(execution_profile_digest=OTHER),
        INCOMPATIBLE,
    ),
    "another_policy": (lambda: publish(effective_policy_digest=OTHER), INCOMPATIBLE),
}


@pytest.mark.parametrize("case", REFUSED)
def test_a_publication_that_is_not_exactly_approved_is_refused(case: str) -> None:
    publication, expected = REFUSED[case]
    with pytest.raises(release.SummaryReleaseRefused) as refused:
        release.verify_summary_release(
            publication(), trust_anchors=(anchor(),), verification_time=app.WALL
        )
    assert refused.value.refusal is expected
    assert str(refused.value) == expected.value  # the code and nothing else


def test_the_signature_must_name_the_key_the_signed_bytes_name() -> None:
    # Both names are approved for the same key, so only the agreement rule can refuse.
    relabelled = edited(publish(), signature=_set("key_id", "second-name"))
    with pytest.raises(release.SummaryReleaseRefused) as refused:
        release.verify_summary_release(
            relabelled,
            trust_anchors=(anchor(), replace(anchor(), key_id="second-name")),
            verification_time=app.WALL,
        )
    assert refused.value.refusal is UNTRUSTED


@pytest.mark.parametrize(
    "anchors",
    [
        (),
        (anchor(not_after=datetime(2026, 6, 1, tzinfo=UTC)),),
        (anchor(not_before=datetime(2026, 12, 1, tzinfo=UTC)),),
        (anchor(retired_at=datetime(2026, 6, 1, tzinfo=UTC)),),
    ],
    ids=["no_authorisation", "expired", "not_yet_valid", "retired"],
)
def test_without_an_approved_key_in_window_nothing_is_trusted(
    anchors: tuple[TrustAnchor, ...],
) -> None:
    with pytest.raises(release.SummaryReleaseRefused) as refused:
        release.verify_summary_release(
            publish(), trust_anchors=anchors, verification_time=app.WALL
        )
    assert refused.value.refusal is UNTRUSTED


# --- through workflow.start -----------------------------------------------------------


def test_the_boundary_is_disabled_by_default(owned: m1.Owned) -> None:
    disabled = release.FirstPublicationSummaryReleaseAuthority(
        recorded=WorkspaceWorkflowReleaseAuthority(
            service=owned, workspace_id=app.WORKSPACE_ID
        ),
        publication=publish(),
        trust_anchors=(anchor(),),
        clock=FakeClock(wall=app.WALL),
    )
    assert disabled(**SUMMARY) is None
    assert app.code(start_summary(owned, disabled, key="disabled")) == "not_found"
    assert written(owned) == (0, 0, 0)


@pytest.mark.parametrize(
    ("case", "anchors"),
    [
        ("edited_after_signing", None),
        ("another_plan", None),
        ("unsigned", None),
        (None, ()),
    ],
    ids=["tampered", "mismatched", "unsigned", "unauthorised"],
)
def test_a_refused_publication_admits_nothing(
    owned: m1.Owned, case: str | None, anchors: tuple[TrustAnchor, ...] | None
) -> None:
    resolve = authority(
        owned,
        publication=None if case is None else REFUSED[case][0](),
        anchors=anchors,
    )
    with pytest.raises(OperationError) as refused:
        resolve(**SUMMARY)
    assert refused.value.code == "internal_non_recoverable"
    response = start_summary(owned, resolve, key="refused")
    assert app.code(response) == "internal_non_recoverable"
    assert written(owned) == (0, 0, 0)


def test_first_publication_answers_only_the_exact_version(owned: m1.Owned) -> None:
    resolve = authority(owned)
    assert resolve(workflow_id=app.WORKFLOW_ID, workflow_version="1.0.0") is None
    assert (
        resolve(workflow_id=plan.WORKSPACE_SUMMARY_WORKFLOW_ID, workflow_version="1.0.1")
        is None
    )


def test_after_adoption_the_recorded_release_alone_answers(owned: m1.Owned) -> None:
    first = publish(release_id="release-c11-1")
    run_id = app.run_id_of(
        start_summary(owned, authority(owned, publication=first), key="adopt")
    )
    stored = read_runtime_definition_binding(
        owned.connection, workspace_id=app.WORKSPACE_ID, run_id=run_id
    )
    assert stored is not None
    assert stored.binding["releaseRef"] == {
        "releaseId": "release-c11-1",
        "manifestIdentity": identity_of(first),
    }

    post_publication = WorkspaceWorkflowReleaseAuthority(
        service=owned, workspace_id=app.WORKSPACE_ID
    )
    recorded = post_publication(**SUMMARY)
    assert recorded is not None
    assert recorded.plan == plan.workspace_summary_plan()
    assert recorded.material == {
        "releaseRef": stored.binding["releaseRef"],
        **plan.workspace_summary_release_material(),
    }
    # A later offer never replaces it, and is not even consulted: an unapproved one
    # raises nothing.
    for later in (
        authority(owned, publication=publish(release_id="release-c11-2")),
        authority(owned, anchors=()),
    ):
        assert later(**SUMMARY) == recorded
    # With the boundary gone altogether, the recorded release admits the next Run.
    second = app.run_id_of(start_summary(owned, post_publication, key="after"))
    rebound = read_runtime_definition_binding(
        owned.connection, workspace_id=app.WORKSPACE_ID, run_id=second
    )
    assert rebound is not None
    assert rebound.binding["releaseRef"] == stored.binding["releaseRef"]
    assert written(owned) == (2, 1, 2)


def test_a_mutated_record_is_never_replaced_by_a_fresh_publication(
    owned: m1.Owned,
) -> None:
    app.run_id_of(start_summary(owned, authority(owned), key="adopt"))
    connection = ip06.corrupt(
        owned,
        f"UPDATE {app.BINDINGS} SET binding_json = replace(binding_json, ?, ?)",
        "release-c11-1",
        "release-c11-9",
    )
    try:
        # A valid, approved publication is on offer, and it still does not answer.
        resolve = authority(SimpleNamespace(connection=connection))
        with pytest.raises(OperationError) as refused:
            resolve(**SUMMARY)
    finally:
        connection.close()
    assert refused.value.code == "internal_non_recoverable"
    assert "cannot be believed" in refused.value.message
