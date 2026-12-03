"""App Release's first publication of `workspace.activity.summary@1.0.0` (B2, disabled).

App Release publishes; Core verifies and adopts. Core signs nothing, keeps no release
store, looks up no `latest` and has no publication path of its own. The one input is the
exact manifest and detached signature App Release hands in. They are verified against the
caller's :class:`TrustAnchor`s in the runtime-payload and model-manifest manner (closed
structure, recomputed identity, detached signature, anchor window, Ed25519 over
domain-separated canonical JSON), then held to the exact artifacts this build executes:
sealed definition and plan, component implementation, execution profile and effective
policy.

Adopting is returning the `WorkflowRelease` that `workflow.start` binds. The committed
binding pins `releaseRef = {releaseId, manifestIdentity}` and is from then on the only
record: `WorkspaceWorkflowReleaseAuthority` re-resolves it, and a later offer never
replaces it. The publication is not kept or re-verified after that, so retiring a key does
not revoke a release already adopted.

Disabled by default, and nothing in production composes it.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Final

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from omnivia_core.contracts.v1 import ERROR_CODE_INTERNAL_NON_RECOVERABLE, is_identifier
from omnivia_core_runtime.distribution.trusted_runtime import (
    SIGNATURE_ALGORITHM,
    CanonicalJsonError,
    TrustAnchor,
    canonical_json,
    parse_canonical_document,
)
from omnivia_core_runtime.execution.profile import is_digest
from omnivia_core_runtime.ownership.identity import Clock, SystemClock
from omnivia_core_runtime.service.handlers.workflow import (
    WorkflowRelease,
    WorkflowReleaseResolver,
)
from omnivia_core_runtime.service.operations import application_refusal
from omnivia_core_runtime.service.workspace_summary_workflow import (
    WORKSPACE_SUMMARY_WORKFLOW_ID,
    WORKSPACE_SUMMARY_WORKFLOW_VERSION,
    workspace_summary_candidate_release_material,
    workspace_summary_plan,
    workspace_summary_release_material,
)

SUMMARY_RELEASE_MANIFEST_VERSION: Final = "app-release-workflow-manifest.v1"
SUMMARY_RELEASE_SIGNATURE_VERSION: Final = "app-release-workflow-signature.v1"
#: Domain separation: neither digest nor signature can be lifted onto a runtime-payload or
#: model manifest, or back, whatever the key.
SUMMARY_RELEASE_IDENTITY_DOMAIN: Final = "omnivia-app-release-workflow-identity.v1"
SUMMARY_RELEASE_SIGNATURE_DOMAIN: Final = "omnivia-app-release-workflow-signature.v1"
MAX_SUMMARY_RELEASE_MANIFEST_BYTES: Final = 64 * 1024
MAX_SUMMARY_RELEASE_SIGNATURE_BYTES: Final = 4 * 1024

_TEXT_MEMBERS: Final = ("workflow_id", "workflow_version")
_DIGEST_MEMBERS: Final = (
    "manifest_identity",
    "definition_digest",
    "plan_digest",
    "execution_profile_digest",
    "effective_policy_digest",
)
_MANIFEST_MEMBERS: Final = frozenset(
    {
        "schema_version",
        "release_id",
        "component_implementation_digests",
        "signing",
        *_TEXT_MEMBERS,
        *_DIGEST_MEMBERS,
    }
)
_SIGNATURE_MEMBERS: Final = frozenset(
    {"signature_version", "key_id", "algorithm", "manifest_identity", "signature"}
)


class SummaryReleaseRefusal(str, Enum):
    """The closed, payload-free reasons a publication is not adopted."""

    METADATA_INVALID = "summary_release_metadata_invalid"
    #: No approved, in-window key signed it: includes having no anchor at all.
    UNTRUSTED = "summary_release_untrusted"
    TAMPERED = "summary_release_tampered"
    #: Authentic, but not exactly the release this build executes.
    INCOMPATIBLE = "summary_release_incompatible"


class SummaryReleaseRefused(Exception):
    """One refusal code and nothing from the documents."""

    def __init__(self, refusal: SummaryReleaseRefusal) -> None:
        super().__init__(refusal.value)
        self.refusal = refusal


@dataclass(frozen=True, slots=True)
class AppReleasePublication:
    """The exact bytes App Release hands in for one first publication."""

    manifest: bytes
    signature: bytes


@dataclass(frozen=True, slots=True)
class SummaryFirstPublication:
    """Host-supplied first-publication material, delivered at composition.

    The App Release chain (Platform) signs the workflow manifest; the host carries
    the exact bytes and the approved key anchors into the service composition, where
    the summary workflow's first `workflow.start` may adopt them. `enabled` is the
    owner's separate activation decision: with the default `False` the recorded
    release authority answers alone and the publication is inert configuration.
    """

    manifest: bytes
    signature: bytes
    trust_anchors: tuple[TrustAnchor, ...] = ()
    enabled: bool = False

    def publication(self) -> AppReleasePublication:
        return AppReleasePublication(manifest=self.manifest, signature=self.signature)


def _material(*, candidate: bool) -> dict[str, Any]:
    if candidate:
        return workspace_summary_candidate_release_material()
    return workspace_summary_release_material()


def summary_release_claim(*, candidate: bool = False) -> dict[str, Any]:
    """A release this build adopts, in the manifest's spellings.

    Two exact claims exist: v1 (its policy enforces no ceiling) and the budgeted candidate
    (`candidate=True`), which differ only in their profile and policy addresses. Neither
    is approved for activation by being adoptable here.
    """
    plan = workspace_summary_plan()
    material = _material(candidate=candidate)
    return {
        "workflow_id": plan.workflow_id,
        "workflow_version": plan.version,
        "definition_digest": plan.definition_hash,
        "plan_digest": plan.content_hash,
        "component_implementation_digests": material["componentImplementationDigests"],
        "execution_profile_digest": material["executionProfileDigest"],
        "effective_policy_digest": material["effectivePolicyDigest"],
    }


def summary_release_identity(manifest: Mapping[str, Any]) -> str:
    """The manifest's identity over every other member."""
    claim = {name: value for name, value in manifest.items() if name != "manifest_identity"}
    digest = hashlib.sha256(
        SUMMARY_RELEASE_IDENTITY_DOMAIN.encode("ascii") + b"\x00" + canonical_json(claim)
    )
    return f"sha256:{digest.hexdigest()}"


def signed_summary_release_bytes(manifest: Mapping[str, Any], identity: str) -> bytes:
    """The exact bytes App Release signs: the manifest including its identity."""
    signed = {**manifest, "manifest_identity": identity}
    return SUMMARY_RELEASE_SIGNATURE_DOMAIN.encode("ascii") + b"\x00" + canonical_json(signed)


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and is_digest(value)


def _well_formed(manifest: Mapping[str, Any], signature: Mapping[str, Any]) -> bool:
    """Closed members and shapes, so nothing unexpected reaches the canonicaliser."""
    if set(manifest) != _MANIFEST_MEMBERS or set(signature) != _SIGNATURE_MEMBERS:
        return False
    signing = manifest["signing"]
    components = manifest["component_implementation_digests"]
    return (
        manifest["schema_version"] == SUMMARY_RELEASE_MANIFEST_VERSION
        and signature["signature_version"] == SUMMARY_RELEASE_SIGNATURE_VERSION
        and all(isinstance(value, str) for value in signature.values())
        and is_identifier(manifest["release_id"])
        and all(isinstance(manifest[name], str) for name in _TEXT_MEMBERS)
        and all(_is_digest(manifest[name]) for name in _DIGEST_MEMBERS)
        and isinstance(signing, dict)
        and set(signing) == {"key_id"}
        and isinstance(signing["key_id"], str)
        and isinstance(components, dict)
        and all(is_identifier(key) and _is_digest(value) for key, value in components.items())
    )


def verify_summary_release(
    publication: AppReleasePublication,
    *,
    trust_anchors: Sequence[TrustAnchor],
    verification_time: datetime,
) -> WorkflowRelease:
    """Verify one publication completely and adopt it, or raise one refusal."""
    if verification_time.tzinfo is None:
        raise ValueError("verification_time must be timezone-aware")
    anchors = {anchor.key_id: anchor for anchor in trust_anchors}
    if len(anchors) != len(trust_anchors):
        raise ValueError("two trust anchors share one key id")

    try:
        manifest = parse_canonical_document(
            publication.manifest, limit=MAX_SUMMARY_RELEASE_MANIFEST_BYTES
        )
        signature = parse_canonical_document(
            publication.signature, limit=MAX_SUMMARY_RELEASE_SIGNATURE_BYTES
        )
    except CanonicalJsonError as error:
        raise SummaryReleaseRefused(SummaryReleaseRefusal.METADATA_INVALID) from error
    if not _well_formed(manifest, signature):
        raise SummaryReleaseRefused(SummaryReleaseRefusal.METADATA_INVALID)

    identity = summary_release_identity(manifest)
    if manifest["manifest_identity"] != identity or signature["manifest_identity"] != identity:
        raise SummaryReleaseRefused(SummaryReleaseRefusal.TAMPERED)

    anchor = anchors.get(signature["key_id"])
    if (
        signature["algorithm"] != SIGNATURE_ALGORITHM
        # Named inside the signed bytes and outside them: the two must agree.
        or signature["key_id"] != manifest["signing"]["key_id"]
        or anchor is None
        or not anchor.usable_at(verification_time)
    ):
        raise SummaryReleaseRefused(SummaryReleaseRefusal.UNTRUSTED)
    try:
        signed = base64.b64decode(signature["signature"], validate=True)
    except ValueError as error:
        raise SummaryReleaseRefused(SummaryReleaseRefusal.METADATA_INVALID) from error
    try:
        Ed25519PublicKey.from_public_bytes(anchor.public_key).verify(
            signed, signed_summary_release_bytes(manifest, identity)
        )
    except (InvalidSignature, ValueError) as error:
        raise SummaryReleaseRefused(SummaryReleaseRefusal.UNTRUSTED) from error

    matched = [
        candidate
        for candidate in (False, True)
        if all(
            manifest[name] == value
            for name, value in summary_release_claim(candidate=candidate).items()
        )
    ]
    if not matched:
        raise SummaryReleaseRefused(SummaryReleaseRefusal.INCOMPATIBLE)
    return WorkflowRelease(
        plan=workspace_summary_plan(),
        material={
            "releaseRef": {
                "releaseId": manifest["release_id"],
                "manifestIdentity": identity,
            },
            **_material(candidate=matched[0]),
        },
    )


def is_adopted_summary_release(*, plan_hash: str, binding: Mapping[str, object]) -> bool:
    """Whether a Run's plan and stored binding are exactly this release, as adopted."""
    release_ref = binding.get("releaseRef")
    return (
        # The plan's address covers its definition's, which storage holds the binding to.
        plan_hash == workspace_summary_plan().content_hash
        and any(
            all(binding.get(name) == value for name, value in material.items())
            for material in (_material(candidate=False), _material(candidate=True))
        )
        # The contract pairs it with its digest, and this release names no model policy.
        and "modelPolicySnapshotRef" not in binding
        and isinstance(release_ref, Mapping)
        and set(release_ref) == {"releaseId", "manifestIdentity"}
        and is_identifier(release_ref["releaseId"])
        and _is_digest(release_ref["manifestIdentity"])
    )


@dataclass(frozen=True)
class FirstPublicationSummaryReleaseAuthority:
    """The recorded release, or App Release's first publication while none is recorded.

    `recorded` is the post-publication authority (`WorkspaceWorkflowReleaseAuthority`) and
    always answers first. With `enabled` false, the default, this is exactly `recorded`.
    """

    recorded: WorkflowReleaseResolver
    publication: AppReleasePublication | None = None
    trust_anchors: tuple[TrustAnchor, ...] = ()
    clock: Clock = field(default_factory=SystemClock)
    enabled: bool = False

    def __call__(
        self, *, workflow_id: str, workflow_version: str
    ) -> WorkflowRelease | None:
        release = self.recorded(
            workflow_id=workflow_id, workflow_version=workflow_version
        )
        if (
            release is not None
            or not self.enabled
            or self.publication is None
            or workflow_id != WORKSPACE_SUMMARY_WORKFLOW_ID
            or workflow_version != WORKSPACE_SUMMARY_WORKFLOW_VERSION
        ):
            return release
        try:
            return verify_summary_release(
                self.publication,
                trust_anchors=self.trust_anchors,
                verification_time=self.clock.wall_time(),
            )
        except SummaryReleaseRefused as error:
            raise application_refusal(
                ERROR_CODE_INTERNAL_NON_RECOVERABLE,
                "the App Release publication offered for this workflow version cannot "
                f"be adopted: {error}",
            ) from error
