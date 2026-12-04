# Generated file. Do not edit.
#
# Source of truth:
#   contracts/application/v1/schemas (Application Contract v1, ADR-038)
# Generator:
#   scripts/generate-mcp-exposure-schemas.py
#
# Regenerate: python scripts/generate-mcp-exposure-schemas.py
# Verify:     python scripts/generate-mcp-exposure-schemas.py --check

"""Self-contained JSON Schemas for the MCP exposure manifest.

One entry per schema reference the curated manifest advertises, keyed by the
canonical Application Contract v1 reference the operation catalogue names. Each
value is a closed JSON Schema 2020-12 document: the referenced definition
verbatim, plus its complete transitive ``$defs`` closure, with every canonical
absolute reference rewritten to a local ``#/$defs/...`` one. Nothing here needs
network resolution, and nothing here is edited by hand. One definition is not
verbatim: the generator narrows ``evidence.capture``'s input to text capture.
"""

from __future__ import annotations

from typing import Any, Final

__all__ = ["SCHEMAS"]

#: Canonical schema reference -> the self-contained document advertised for it.
SCHEMAS: Final[dict[str, dict[str, Any]]] = {
    "https://contracts.omnivia.dev/application/v1/common.schema.json#/$defs/IdempotencyKey": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "IdempotencyKey",
        "description": "Caller-assigned key making a mutation safe to retry. Equal keys with different inputs are an `idempotency_conflict`.",
        "type": "string",
        "minLength": 1,
        "maxLength": 128,
        "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
    },
    "https://contracts.omnivia.dev/application/v1/context-pack.schema.json#/$defs/ContextPackBuildInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ContextPackBuildInput",
        "description": "Input for `context_pack.build`. Workspace-scoped: the workspace, principal, scopes, and purpose are the request envelope's; this payload never carries a second, independent copy of any of them, and selecting content never grants new authority beyond what the envelope already carries. Deliberately minimal: no view selector, no point-in-time selector, no pagination, and no persistence, expiry, retention, snapshot, or job control. The v1 operation resolves the current canonical view synchronously and persists nothing, so none of those controls has a meaning here, and a payload that smuggles one in is rejected rather than ignored.",
        "type": "object",
        "properties": {
            "query": {
                "$ref": "#/$defs/memory__MemoryQuery",
                "description": "Original caller query this pack is built for. The server normalizes it; the normalized form appears only on the result's `reproducibility.normalized_request`.",
            },
            "mode": {
                "$ref": "#/$defs/context_pack__ContextPackMode",
                "description": "How to build the pack. v1 recognizes only `deterministic_view`.",
            },
            "token_budget": {
                "$ref": "#/$defs/context_pack__ContextPackTokenBudget",
                "description": "Bounded, strictly positive maximum token budget for the built pack.",
            },
            "domain_scope": {
                "$ref": "#/$defs/memory__RecordDomainScope",
                "description": "Restrict governed-record selection to this domain scope, when set.",
            },
            "record_type": {
                "$ref": "#/$defs/memory__GovernedRecordType",
                "description": "Restrict governed-record selection to this record type, when set.",
            },
        },
        "required": [
            "query",
            "mode",
            "token_budget",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "context_pack__ContextPackMode": {
                "title": "ContextPackMode",
                "description": "Open, dot-namespaced code naming how a Context Pack was produced. Wire-open by shape so a compatible minor release can add vocabulary, but trust-sensitive: v1 recognizes exactly one value, `deterministic_view` (a regenerated, non-persisted, deterministic view), and semantic validation fails closed on every other value rather than guessing at it. `immutable_snapshot` is deliberately not a v1 mode -- persistence is an operation posture this read does not have -- and `returned_artifact` was never a wire mode at all.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "context_pack__ContextPackTokenBudget": {
                "title": "ContextPackTokenBudget",
                "description": "A bounded, strictly positive token budget a caller asks a pack to be built against. Zero is excluded rather than merely discouraged: a pack built against no budget at all can carry no content, so a zero budget states a request no build could usefully answer.",
                "type": "integer",
                "minimum": 1,
                "maximum": 10000000,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__MemoryQuery": {
                "title": "MemoryQuery",
                "description": "A caller-supplied, normalized search query for `memory.search`. Normalization (case-folding, whitespace, tokenization) is caller-side; this document defines no normalization algorithm.",
                "type": "string",
                "minLength": 1,
                "maxLength": 4096,
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/context-pack.schema.json#/$defs/ContextPackBuildResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ContextPackBuildResult",
        "description": "Result of `context_pack.build`: the original query, the model-facing sections, the selected L0 evidence, current canonical L2 records, supporting history and L3 context models, the exact citations every section and selected item rests on, the conflicts and uncertainties the pack surfaces rather than resolving, the policy and budget omissions, token accounting, and the complete reproducibility record. Selecting and citing this content never grants new authority: `fresh_authorization_required` is always true, and possessing `pack_id` grants nothing on its own -- it is a content digest anyone can recompute, not a capability.",
        "type": "object",
        "properties": {
            "pack_id": {
                "$ref": "#/$defs/context_pack__ContextPackDigest",
                "description": "Content-addressed identity of this pack, exactly equal to `reproducibility.artifact_checksum`. Two builds that produce the same content produce the same identity, and a changed pack can never keep an old one.",
            },
            "mode": {
                "$ref": "#/$defs/context_pack__ContextPackMode",
                "description": "The mode this pack was built in, bound exactly to the request's mode.",
            },
            "query": {
                "$ref": "#/$defs/memory__MemoryQuery",
                "description": "The original caller query this pack was built for, bound exactly to the request's query.",
            },
            "sections": {
                "type": "array",
                "description": "The model-facing sections of this pack, ordered deterministically by `section_id`. May be empty for a valid pack that found nothing to say; every section that is present is non-empty and cited.",
                "items": {
                    "$ref": "#/$defs/context_pack__ContextPackSection",
                },
                "maxItems": 256,
            },
            "evidence": {
                "type": "array",
                "description": "Selected L0 evidence artifacts, ordered deterministically by identifier then content checksum. Every artifact is held to the complete resolution-time closure: `canonical_resolution_time` is an inclusive upper bound on every act and observation the artifact carries, not only on the instants this partition's own rule reads -- `temporal.event_at`, `observed_at`, `ingested_at` and `recorded_at`, `source.retrieved_at`, every `provenance_history[].occurred_at`, and every `provenance_history[].evidence[].source.retrieved_at`. Equality passes and only a strictly later instant is refused, and the refusal is a refusal rather than a repair: provenance is append-only, so an out-of-range instant is never dropped or truncated to make the artifact selectable. Its validity must contain the resolution instant on a half-open `[valid_from, valid_until)` window -- `temporal.valid_from` no later than it, inclusive of equality, and `temporal.valid_until` strictly later than it; a `valid_until` exactly at the resolution instant is refused, not accepted. `temporal.superseded_at` must be absent or strictly after the resolution instant: supersession is exclusive where the closure is inclusive, because an artifact replaced *at* the instant a pack resolved was already not the live one, so equality is rejected here rather than accepted.",
                "items": {
                    "$ref": "#/$defs/evidence__EvidenceArtifact",
                },
                "maxItems": 500,
            },
            "records": {
                "type": "array",
                "description": "Selected current, canonical L2 governed records, ordered deterministically by record identifier then version. Every record is held to the complete resolution-time closure: `canonical_resolution_time` is an inclusive upper bound on every act and observation nested anywhere in its provenance, not only on the instants this partition's own rule reads -- `provenance.temporal.event_at`, `observed_at`, `ingested_at` and `recorded_at`, every `provenance.sources[].retrieved_at`, every `provenance.history[].occurred_at`, every `provenance.history[].evidence[].source.retrieved_at`, `provenance.assertion.asserted_at`, every `provenance.assertion.evidence[].source.retrieved_at`, and `provenance.extraction.extracted_at`. Equality passes and only a strictly later instant is refused, and the refusal is a refusal rather than a repair. Its validity must contain the resolution instant on a half-open `[valid_from, valid_until)` window -- `provenance.temporal.valid_from` no later than it, inclusive of equality, and `provenance.temporal.valid_until` strictly later than it, so a `valid_until` exactly at the resolution instant is refused; a version whose validity begins only afterwards was not yet in force, and one whose validity ends at or before it was no longer the answer. The version must be current and unsuperseded at that instant: `currentness` exactly `current`, and `provenance.temporal.superseded_at` absent outright, irrespective of timestamp. Not merely absent at or before the resolution instant: a current version records no supersession at all, so a `superseded_at` strictly after the resolution instant is refused exactly as one at or before it is. A version that states when it was replaced belongs to `history`, whichever side of the resolution instant that statement falls on. `provenance.assertion.proposed_valid_from`/`proposed_valid_until` are deliberately not bounded by any of this -- a proposed effective date is a claim about the future rather than an act that had to have happened, and a record valid now may propose taking effect later.",
                "items": {
                    "$ref": "#/$defs/memory__GovernedRecord",
                },
                "maxItems": 500,
            },
            "history": {
                "type": "array",
                "description": "Selected historical canonical L2 governed record versions -- versions that were canonical knowledge and had already been superseded at the canonical-resolution time -- ordered deterministically by record identifier then version. May be empty. Every version is held to the same complete resolution-time closure `records` states, over exactly the same nested provenance paths, inclusive at equality and refused rather than repaired past it. `provenance.temporal.superseded_at` is required and must be at or before the resolution instant, with equality *accepted*: a version replaced exactly at the instant a pack resolved was already history by it, and one superseded only afterwards was still canonical then and is not this partition's to carry. That is the mirror image of the `evidence` rule, where equality is rejected, and the two differ because they are asking opposite questions about the same boundary. Validity containment is deliberately *not* required here: a historical version's validity window may have closed long before the resolution instant -- that is what makes it historical -- so demanding containment would empty the partition of exactly the versions it exists to carry. Note also that `recorded_at <= superseded_at <= resolution` already follows from the intrinsic record rules composed with the supersession bound above, so a future `ingested_at`/`recorded_at` on a historical version is refused by those before the nested closure is ever consulted.",
                "items": {
                    "$ref": "#/$defs/memory__GovernedRecord",
                },
                "maxItems": 500,
            },
            "context_models": {
                "type": "array",
                "description": "Selected current, canonical L3 context-model governed records, ordered deterministically by record identifier then version. May be empty. Held to exactly the same current rules `records` states, at L3 rather than L2: the same complete resolution-time closure over the same nested provenance paths, inclusive at equality and refused rather than repaired past it; the same half-open validity containment of the resolution instant -- `valid_from` inclusive, `valid_until` exclusive; and the same requirement to be current and unsuperseded at that instant, with `provenance.temporal.superseded_at` absent outright, irrespective of timestamp -- a value strictly after the resolution instant is refused exactly as one at or before it is. Only the governance layer differs -- `layer` exactly `l3` -- and a context model is otherwise no more selectable than an L2 record would be under the same temporal facts.",
                "items": {
                    "$ref": "#/$defs/memory__GovernedRecord",
                },
                "maxItems": 500,
            },
            "citations": {
                "type": "array",
                "description": "Exact citations binding this pack's sections and selected content to immutable evidence or governed record versions, ordered deterministically by `citation_id`. May be empty only when this pack selected nothing and states no section.",
                "items": {
                    "$ref": "#/$defs/context_pack__ContextPackCitation",
                },
                "maxItems": 2000,
            },
            "conflicts": {
                "type": "array",
                "description": "Conflicts among cited content this pack surfaces rather than silently resolving, in deterministic order. May be empty.",
                "items": {
                    "$ref": "#/$defs/context_pack__ContextPackConflict",
                },
                "maxItems": 256,
            },
            "uncertainties": {
                "type": "array",
                "description": "Uncertainties this pack surfaces rather than silently resolving, in deterministic order. May be empty.",
                "items": {
                    "$ref": "#/$defs/context_pack__ContextPackUncertainty",
                },
                "maxItems": 256,
            },
            "omissions": {
                "type": "array",
                "description": "Policy or budget reasons content the caller might otherwise expect was left out of this pack, in deterministic order. May be empty.",
                "items": {
                    "$ref": "#/$defs/common__Omission",
                },
                "maxItems": 256,
            },
            "budget": {
                "$ref": "#/$defs/context_pack__ContextPackBudget",
                "description": "Token budget accounting for this pack.",
            },
            "reproducibility": {
                "$ref": "#/$defs/context_pack__ContextPackReproducibility",
                "description": "Everything a second build needs to reproduce this pack byte for byte, including the checksum that makes it content-addressed.",
            },
            "fresh_authorization_required": {
                "type": "boolean",
                "description": "Always true: following any citation in this pack always requires fresh authorization against the cited evidence or record. Possessing this pack, or `pack_id`, grants no access on its own.",
            },
        },
        "required": [
            "pack_id",
            "mode",
            "query",
            "sections",
            "evidence",
            "records",
            "history",
            "context_models",
            "citations",
            "conflicts",
            "uncertainties",
            "omissions",
            "budget",
            "reproducibility",
            "fresh_authorization_required",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__CapabilityId": {
                "title": "CapabilityId",
                "description": "Stable namespaced capability identifier such as `memory.read`. At least one dot is required so capability names always carry a namespace.",
                "type": "string",
                "minLength": 3,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*(?:\\.[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*)+$(?![\\s\\S])",
            },
            "common__ContractVersion": {
                "title": "ContractVersion",
                "description": "A `major.minor` contract version. Major changes are breaking; minor changes are additive and forward compatible.",
                "type": "string",
                "pattern": "^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)$(?![\\s\\S])",
                "maxLength": 32,
            },
            "common__GrantedAuthority": {
                "title": "GrantedAuthority",
                "description": "Server-produced, validated authority actually applied to a request. This is the only authority statement a client may trust.",
                "type": "object",
                "properties": {
                    "principal_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Validated principal the operation executed as.",
                    },
                    "roles": {
                        "type": "array",
                        "description": "Validated roles held by the principal.",
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "maxItems": 64,
                    },
                    "capabilities": {
                        "type": "array",
                        "description": "Capability references actually granted for this request.",
                        "items": {
                            "$ref": "#/$defs/compatibility__CapabilityRef",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "principal_id",
                    "roles",
                    "capabilities",
                ],
                "unevaluatedProperties": False,
            },
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__Omission": {
                "title": "Omission",
                "description": "A statement that something the caller asked for was deliberately not returned.",
                "type": "object",
                "properties": {
                    "code": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open omission code.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Optional JSON Pointer into the result identifying what was omitted.",
                        "maxLength": 1024,
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable explanation. Not a stable interface.",
                        "maxLength": 2048,
                    },
                },
                "required": [
                    "code",
                ],
                "unevaluatedProperties": False,
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__ProjectionFreshness": {
                "title": "ProjectionFreshness",
                "description": "Staleness statement for reads served from a projection rather than the write model. Every projection this read was served from must be named in both `projection_versions` and `projection_watermarks`: the two maps are one statement about the same set of projections, so their key sets are required to be identical and neither may be empty. A read served from no named projection cannot state its own staleness, and a projection that states a version but no watermark (or the reverse) leaves the caller unable to tell how far behind the write model it actually is.",
                "type": "object",
                "properties": {
                    "as_of": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Point in time the projection reflects.",
                    },
                    "projection_versions": {
                        "type": "object",
                        "description": "Open map of projection name to the opaque projection version this read was actually served from. Projection names are an open vocabulary, so new projections may appear in compatible minor releases; at least one must be named, and the key set must equal `projection_watermarks`'.",
                        "minProperties": 1,
                        "propertyNames": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "additionalProperties": {
                            "$ref": "#/$defs/common__ProjectionVersion",
                        },
                    },
                    "projection_watermarks": {
                        "type": "object",
                        "description": "Open map of projection name to the opaque write-model version each projection has consumed up to -- how far the projection has caught up, as opposed to which version served this read. Keyed by exactly the same projection names as `projection_versions`; at least one must be named.",
                        "minProperties": 1,
                        "propertyNames": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "additionalProperties": {
                            "$ref": "#/$defs/common__ProjectionVersion",
                        },
                    },
                    "stale": {
                        "type": "boolean",
                        "description": "True when the server knows the projection lags the write model.",
                    },
                },
                "required": [
                    "as_of",
                    "projection_versions",
                    "projection_watermarks",
                    "stale",
                ],
                "unevaluatedProperties": False,
            },
            "common__ProjectionVersion": {
                "title": "ProjectionVersion",
                "description": "An opaque per-projection version marker used to reason about read staleness.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__Purpose": {
                "title": "Purpose",
                "description": "An open purpose-limitation token stating why the caller is making this request.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Scope": {
                "title": "Scope",
                "description": "An open scope token such as `memory:read` requested by the caller. Scopes narrow a request; they never widen granted authority.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:[.:][a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "compatibility__CapabilityRef": {
                "title": "CapabilityRef",
                "description": "A concrete capability at a concrete version.",
                "type": "object",
                "properties": {
                    "id": {
                        "$ref": "#/$defs/common__CapabilityId",
                        "description": "Stable namespaced capability identifier.",
                    },
                    "version": {
                        "$ref": "#/$defs/common__ContractVersion",
                        "description": "Capability contract version.",
                    },
                },
                "required": [
                    "id",
                    "version",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackAuthorizationContext": {
                "title": "ContextPackAuthorizationContext",
                "description": "The complete authority context one Context Pack was produced under, recorded so the build can be reproduced and audited. Historical reproducibility context only, and never a live grant: possessing it authorizes nothing, and following any citation still requires fresh authorization against the cited evidence or record. Recorded structurally rather than as an opaque fingerprint so a reviewer can actually check which principal, roles, capabilities, scopes, purpose, and policy versions were in force, instead of comparing two hashes and learning only that they differ.",
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "The workspace this pack was produced for.",
                    },
                    "authority": {
                        "$ref": "#/$defs/common__GrantedAuthority",
                        "description": "The validated principal, roles, and capabilities the build actually executed under. A historical record of that authority, not a restatement of it that a later reader may act on.",
                    },
                    "scopes": {
                        "type": "array",
                        "description": "The scopes in force for the build, in deterministic ascending order and free of duplicates. Never empty: a build that names no scope states nothing checkable about what narrowed it. Scopes narrow a request; recording them never widens what this artifact permits.",
                        "items": {
                            "$ref": "#/$defs/common__Scope",
                        },
                        "minItems": 1,
                        "maxItems": 64,
                        "uniqueItems": True,
                    },
                    "purpose": {
                        "$ref": "#/$defs/common__Purpose",
                        "description": "The purpose-limitation token the build was performed under.",
                    },
                    "policy_versions": {
                        "type": "object",
                        "description": "Open map of policy or ACL name to the opaque policy version applied while producing this pack. At least one policy must be named: a pack that states no policy version states nothing checkable about what filtered it.",
                        "minProperties": 1,
                        "propertyNames": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "additionalProperties": {
                            "$ref": "#/$defs/common__OpaqueToken",
                        },
                    },
                    "pre_ranking_authorization_enforced": {
                        "type": "boolean",
                        "description": "Always true: ACL and sensitivity authorization were applied to the candidate set before ranking and selection, not merely afterwards. An attestation about how the build ran, never itself a grant, and never an implication that filtering after ranking would have sufficed.",
                    },
                    "authorized_candidate_set_checksum": {
                        "$ref": "#/$defs/context_pack__ContextPackDigest",
                        "description": "Digest of the authorized candidate set that ranking and selection actually ran over, so a reproduction can prove it started from the same authorized material rather than a wider one. Independently recomputable rather than merely stated: it is exactly the digest `ContextPackAuthorizedCandidateSetManifest` defines, over the complete authorized frontier frozen before the first ranking, reranking, selection, or budget decision. A verifier checks it by recomputing that digest from a manifest supplied out of band and comparing; reading this value back out of the pack and comparing it with itself verifies nothing.",
                    },
                },
                "required": [
                    "workspace_id",
                    "authority",
                    "scopes",
                    "purpose",
                    "policy_versions",
                    "pre_ranking_authorization_enforced",
                    "authorized_candidate_set_checksum",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackBudget": {
                "title": "ContextPackBudget",
                "description": "Token budget accounting for one Context Pack: the positive budget it was built against, and the non-negative amount its sections actually consumed.",
                "type": "object",
                "properties": {
                    "token_budget": {
                        "$ref": "#/$defs/context_pack__ContextPackTokenBudget",
                        "description": "The token budget this pack was built against, exactly as requested.",
                    },
                    "tokens_used": {
                        "$ref": "#/$defs/context_pack__ContextPackTokenCount",
                        "description": "Tokens actually consumed, exactly the sum of every section's `token_count`.",
                    },
                },
                "required": [
                    "token_budget",
                    "tokens_used",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackCitation": {
                "title": "ContextPackCitation",
                "description": "One exact citation in a pack: either an evidence citation or a governed-record citation, never both and never neither. The two branches are distinct object shapes rather than one shape with two optional pointers, so what a citation points at is settled structurally by the wire document instead of being left to a semantic agreement check.",
                "oneOf": [
                    {
                        "$ref": "#/$defs/context_pack__ContextPackEvidenceCitation",
                    },
                    {
                        "$ref": "#/$defs/context_pack__ContextPackRecordCitation",
                    },
                ],
            },
            "context_pack__ContextPackConflict": {
                "title": "ContextPackConflict",
                "description": "A stated conflict between two or more citations this pack returned, which the pack surfaces rather than resolving on the caller's behalf. Stated in citation identifiers rather than record references so evidence and governed records are addressed by the one reference system this pack already publishes, instead of a second, competing one that could name something the pack never cited.",
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "Human-readable statement of the conflict. Not a stable interface.",
                        "minLength": 1,
                        "maxLength": 4096,
                    },
                    "conflicting_citation_ids": {
                        "type": "array",
                        "description": "The citations that conflict with one another, by `citation_id`, in deterministic ascending order and free of duplicates. At least two, since a conflict needs two sides, and every identifier must resolve to a citation this pack actually returned.",
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "minItems": 2,
                        "maxItems": 64,
                        "uniqueItems": True,
                    },
                },
                "required": [
                    "description",
                    "conflicting_citation_ids",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackDigest": {
                "title": "ContextPackDigest",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value an independent implementation must be able to recompute and compare byte for byte, so exactly one algorithm, one length, and one letter case are admitted.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "context_pack__ContextPackEvidenceCitation": {
                "title": "ContextPackEvidenceCitation",
                "description": "One citation binding a pack section to an exact L0 evidence artifact, optionally at a precise location inside it. Possessing this citation grants no access on its own: following it always requires fresh authorization against the cited evidence.",
                "type": "object",
                "properties": {
                    "citation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of this citation within this pack, unique across `citations` and referenced by section, conflict, and uncertainty citation-id lists.",
                    },
                    "evidence_reference": {
                        "$ref": "#/$defs/context_pack__ContextPackEvidenceReference",
                        "description": "The exact evidence artifact and content checksum this citation points at.",
                    },
                    "content_pointer": {
                        "type": "string",
                        "description": "Optional bounded, opaque locator within the cited artifact's content, such as a JSON Pointer. v1 states its length bound and nothing about its syntax: resolving a locator is target-specific and is not guessed at by this provider-neutral layer.",
                        "maxLength": 2048,
                    },
                    "source_span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Optional addressable position within the cited artifact, reusing the same structural and semantic rules `records.SourceSpan` already carries rather than restating them as an unvalidated string.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt substantiating what this citation supports. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "citation_id",
                    "evidence_reference",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackEvidenceReference": {
                "title": "ContextPackEvidenceReference",
                "description": "A precise pointer to one exact L0 evidence artifact: which artifact, and the content checksum that artifact carried. Both are required, so the pointer names a specific immutable content state rather than whatever the identifier resolves to later. Distinct from `records.EvidenceReference`, which points at a source a record drew on rather than at a captured L0 artifact.",
                "type": "object",
                "properties": {
                    "evidence_id": {
                        "$ref": "#/$defs/evidence__EvidenceId",
                        "description": "Identifier of the referenced L0 evidence artifact.",
                    },
                    "content_checksum": {
                        "$ref": "#/$defs/evidence__EvidenceChecksum",
                        "description": "The exact content checksum the referenced artifact carried, so this reference names one immutable content state rather than an identifier whose content may since have been recaptured.",
                    },
                },
                "required": [
                    "evidence_id",
                    "content_checksum",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackMode": {
                "title": "ContextPackMode",
                "description": "Open, dot-namespaced code naming how a Context Pack was produced. Wire-open by shape so a compatible minor release can add vocabulary, but trust-sensitive: v1 recognizes exactly one value, `deterministic_view` (a regenerated, non-persisted, deterministic view), and semantic validation fails closed on every other value rather than guessing at it. `immutable_snapshot` is deliberately not a v1 mode -- persistence is an operation posture this read does not have -- and `returned_artifact` was never a wire mode at all.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "context_pack__ContextPackNormalizedRequest": {
                "title": "ContextPackNormalizedRequest",
                "description": "The exact normalized request one Context Pack was built from: the server-produced normalized query and the version of the normalization that produced it, the mode, the resolved record view, the token budget, and any selection filters. The single normalized form of a request -- the original caller query stays on the result's own `query` field, and nothing else restates it. Query normalization itself is server-owned and versioned: this contract requires the normalized query to be non-empty and pins which normalization produced it, and deliberately specifies no normalization algorithm of its own.",
                "type": "object",
                "properties": {
                    "normalized_query": {
                        "type": "string",
                        "description": "The normalized form of the caller's query that this build actually ran. Never empty: a build that normalized a query to nothing has no request left to reproduce.",
                        "minLength": 1,
                        "maxLength": 4096,
                    },
                    "mode": {
                        "$ref": "#/$defs/context_pack__ContextPackMode",
                        "description": "The mode this build ran in, bound exactly to the validated request's mode.",
                    },
                    "view": {
                        "$ref": "#/$defs/memory__GovernedRecordView",
                        "description": "The governed-record view the build resolved to. In v1 this is always `current_canonical`: a Context Pack selects current canonical knowledge plus the history and context models that support it, and the request carries no view selector that could widen that.",
                    },
                    "token_budget": {
                        "$ref": "#/$defs/context_pack__ContextPackTokenBudget",
                        "description": "The token budget this build ran against, bound exactly to the validated request's budget.",
                    },
                    "normalization_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the query normalization that produced `normalized_query`. Without it the normalized query is unreproducible, since a later normalization of the same caller query may differ.",
                    },
                    "domain_scope": {
                        "$ref": "#/$defs/memory__RecordDomainScope",
                        "description": "The domain-scope filter the build applied, present exactly when the request carried one.",
                    },
                    "record_type": {
                        "$ref": "#/$defs/memory__GovernedRecordType",
                        "description": "The record-type filter the build applied, present exactly when the request carried one.",
                    },
                },
                "required": [
                    "normalized_query",
                    "mode",
                    "view",
                    "token_budget",
                    "normalization_version",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackRecordCitation": {
                "title": "ContextPackRecordCitation",
                "description": "One citation binding a pack section to an exact governed record version, optionally at a precise location inside it. Possessing this citation grants no access on its own: following it always requires fresh authorization against the cited record.",
                "type": "object",
                "properties": {
                    "citation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of this citation within this pack, unique across `citations` and referenced by section, conflict, and uncertainty citation-id lists.",
                    },
                    "record_reference": {
                        "$ref": "#/$defs/records__RecordVersionReference",
                        "description": "The exact governed record version this citation points at.",
                    },
                    "content_pointer": {
                        "type": "string",
                        "description": "Optional bounded, opaque locator within the cited record's opaque content, such as a JSON Pointer. v1 states its length bound and nothing about its syntax: resolving a locator is target-specific and is not guessed at by this provider-neutral layer.",
                        "maxLength": 2048,
                    },
                    "source_span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Optional addressable position within the cited record, reusing the same structural and semantic rules `records.SourceSpan` already carries rather than restating them as an unvalidated string.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt substantiating what this citation supports. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "citation_id",
                    "record_reference",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackReproducibility": {
                "title": "ContextPackReproducibility",
                "description": "Everything a second build needs to reproduce one Context Pack byte for byte: the pack format version, the builder, the normalized request, the authority context the build ran under, the exact evidence and record versions selected, the projection the read was served from, the retrieval/ranking/reranking/selection/tokenizer/summarizer/model versions applied, the instant the canonical knowledge was resolved at, and the canonicalization and checksum that make the result content-addressed. With every one of these unchanged, rebuilding must reproduce the identical pack. Carries no audit reference: the response envelope owns audit linkage, and folding a per-request audit identifier into a content-addressed artifact would make two identical builds hash differently.",
                "type": "object",
                "properties": {
                    "pack_format_version": {
                        "$ref": "#/$defs/common__ContractVersion",
                        "description": "The Context Pack artifact format this pack is written in. Frozen at `1.0` for v1: the checksum rule below is defined against exactly this format, so a reader must know which format it is verifying before it verifies anything. Format `1.0` also pins the numeric admission profile the canonicalization runs under -- lossless binary64. Every number in an admitted pack must be a finite IEEE 754 binary64 value, and an integer is admitted only when it converts to binary64 without loss, so `2**53 + 1` is refused rather than silently signed under the name of `2**53`; non-finite values (NaN, the infinities) have no JSON form and are refused outright. This belongs to the format rather than to the checksum because it decides *which documents have a canonical form at all*: two implementations that agreed on the hash but disagreed on whether a given number was admissible would not agree on which packs exist. A future format may widen or narrow that profile, which is exactly why the format is named inside the artifact and read before anything is verified.",
                    },
                    "builder_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the pack builder that assembled this artifact.",
                    },
                    "normalized_request": {
                        "$ref": "#/$defs/context_pack__ContextPackNormalizedRequest",
                        "description": "The exact normalized request this pack was built from.",
                    },
                    "authorization_context": {
                        "$ref": "#/$defs/context_pack__ContextPackAuthorizationContext",
                        "description": "The complete authority context the build ran under. Historical reproducibility context, never a live grant.",
                    },
                    "evidence_versions": {
                        "type": "array",
                        "description": "Exactly the L0 evidence identities this pack selected, in deterministic ascending order by identifier then checksum, with no duplicate, addition, or omission. Not a superset of what was selected and not a summary of it: the set itself, so a reproduction can be checked rather than believed.",
                        "items": {
                            "$ref": "#/$defs/context_pack__ContextPackEvidenceReference",
                        },
                        "maxItems": 500,
                    },
                    "record_versions": {
                        "type": "array",
                        "description": "Exactly the union of the governed-record identities this pack selected across `records`, `history`, and `context_models`, in deterministic ascending order by record identifier then version, with no duplicate, addition, or omission.",
                        "items": {
                            "$ref": "#/$defs/records__RecordVersionReference",
                        },
                        "maxItems": 1500,
                    },
                    "freshness": {
                        "$ref": "#/$defs/common__ProjectionFreshness",
                        "description": "The projection versions and watermarks this pack was actually served from, under the same strict rule every other projection-served read in this contract states.",
                    },
                    "retrieval_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the retrieval configuration that produced the candidate set.",
                    },
                    "ranking_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the ranking configuration applied to the authorized candidate set.",
                    },
                    "reranking_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the reranking configuration applied after ranking.",
                    },
                    "selection_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the selection configuration that chose what fit the budget.",
                    },
                    "tokenizer_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the tokenizer every `token_count` in this pack was measured with.",
                    },
                    "tokenizer_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of that tokenizer. Token counts are only reproducible against an exact tokenizer identity and version.",
                    },
                    "summarizer_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the summarizer applied while producing this pack, or the literal `disabled` when none was used. Required either way: an absent field would leave a reader unable to tell a build that summarized nothing from one whose summarizer was simply never recorded.",
                    },
                    "model_versions": {
                        "type": "object",
                        "description": "Open map of model role to the exact model version used in that role. Required but allowed to be empty, which is how a build that used no model at all states so explicitly rather than by omission.",
                        "propertyNames": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "additionalProperties": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                    },
                    "canonical_resolution_time": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "The instant the canonical knowledge in this pack was resolved at. Every selected item is judged current, historical, valid, or superseded against exactly this instant, and it is additionally an inclusive upper bound on every event and provenance instant a selected item carries: equality passes, strictly later is refused. For a selected `evidence.EvidenceArtifact` that covers `temporal.event_at`, `observed_at`, `ingested_at`, and `recorded_at`, `source.retrieved_at`, every `provenance_history[].occurred_at`, and every `provenance_history[].evidence[].source.retrieved_at`. For a selected `memory.GovernedRecord` in `records`, `history`, or `context_models` it covers `provenance.temporal.event_at`, `observed_at`, `ingested_at`, and `recorded_at`, every `provenance.sources[].retrieved_at`, every `provenance.history[].occurred_at`, every `provenance.history[].evidence[].source.retrieved_at`, `provenance.assertion.asserted_at`, every `provenance.assertion.evidence[].source.retrieved_at`, and `provenance.extraction.extracted_at`. It deliberately does not bound `provenance.assertion.proposed_valid_from` or `proposed_valid_until`: those are proposed effective dates, and an assertion about the future is a claim rather than an act that had not happened. This bound applies to selection into a pack only; the generic record and evidence rules are unchanged, and an out-of-range instant is a refusal to select, never a repair -- provenance is append-only, so nothing is dropped or truncated to make an item selectable.",
                    },
                    "generated_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this pack was generated. Equal to `canonical_resolution_time`: a deterministic build is logically complete at the instant it resolved at, and letting wall-clock generation time drift from it would make two otherwise identical builds hash differently.",
                    },
                    "artifact_canonicalization": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the canonicalization the checksum below was computed over. Frozen at `rfc8785` in v1: a checksum is only checkable against a stated, exactly specified canonical form, and an unrecognized value fails closed rather than being verified under a guessed one. Pack format 1.0 applies RFC 8785 byte serialization to an admitted I-JSON data model: every number must be a finite binary64 before canonicalization, and any number token written in integer form -- and any direct host-language integral value -- is admitted only when converting it to binary64 and back to the mathematical integer is exact. Decimal and exponent tokens are read as finite binary64 under ordinary JCS rules, with no requirement of an exact decimal rational representation. So `9007199254740992` and `1152921504606846976` are admitted while `9007199254740993` and `1152921504606846977` are refused, `1e400` is refused as non-finite, and `0.1` and `1e+21` are admitted. This is an admission rule, not a safe-integer range: exact larger integers such as powers of two stay valid. It refuses silent rounding of an integer identity or count without changing the RFC 8785 bytes any admitted document serializes to.",
                    },
                    "artifact_checksum": {
                        "$ref": "#/$defs/context_pack__ContextPackDigest",
                        "description": "SHA-256 of the RFC 8785 canonical UTF-8 bytes of this complete result with exactly two members removed: the result's own `pack_id` and this field. Nothing else is excluded -- not the generation time, the authority context, the freshness statement, the policy or configuration versions, the budget, the sections, the citations, or any selected content -- so any change to any of them changes the digest. What is hashed is the *admitted v1 data model's* RFC 8785 canonical UTF-8 bytes, not the bytes as they happened to arrive: the document is first admitted under the numeric profile `pack_format_version` pins and the rest of the v1 data model (object member names are strings and no member name is duplicated, strings are valid Unicode scalar sequences with no lone surrogate), and only then canonicalized and hashed. So received whitespace, member order, number spelling, and optional string escaping do not reach the digest -- RFC 8785 defines them away -- while a document that is not admissible at all has no digest rather than a digest of some repaired version of itself. Member names are ordered by unsigned UTF-16 code unit and numbers rendered by ECMAScript `Number::toString`, both as RFC 8785 requires.",
                    },
                },
                "required": [
                    "pack_format_version",
                    "builder_version",
                    "normalized_request",
                    "authorization_context",
                    "evidence_versions",
                    "record_versions",
                    "freshness",
                    "retrieval_version",
                    "ranking_version",
                    "reranking_version",
                    "selection_version",
                    "tokenizer_id",
                    "tokenizer_version",
                    "summarizer_version",
                    "model_versions",
                    "canonical_resolution_time",
                    "generated_at",
                    "artifact_canonicalization",
                    "artifact_checksum",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackSection": {
                "title": "ContextPackSection",
                "description": "One model-facing section of a Context Pack: its identity, what kind of section it is, its content, the citations that content rests on, and the tokens that content occupies. Every section is substantiated: `citation_ids` is never empty, so no part of a pack's model-facing content is unattributable.",
                "type": "object",
                "properties": {
                    "section_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of this section within this pack, unique across `sections`. Section identifiers and citation identifiers are independent namespaces; the same string may appear in both.",
                    },
                    "kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what kind of section this is, such as `summary` or `evidence_digest`. Open by design; an unrecognized kind must be preserved, not coerced.",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional human-readable heading for this section. Not a stable interface, and not counted by `token_count`.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "content": {
                        "type": "string",
                        "description": "The exact model-facing content of this section. Never empty: a section that contributes no content contributes nothing a caller could act on.",
                        "minLength": 1,
                        "maxLength": 16384,
                    },
                    "citation_ids": {
                        "type": "array",
                        "description": "The citations this section's content rests on, by `citation_id`, in deterministic ascending order and free of duplicates. Never empty, and every identifier must resolve to a citation this pack actually returned.",
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "minItems": 1,
                        "maxItems": 256,
                        "uniqueItems": True,
                    },
                    "token_count": {
                        "$ref": "#/$defs/context_pack__ContextPackTokenCount",
                        "description": "Tokens the exact `content` string occupies under the tokenizer named by `reproducibility.tokenizer_id` at `reproducibility.tokenizer_version`. Covers `content` and nothing else: `title` and any excerpt carried by a cited citation are deliberately excluded, so a caller can reconcile this count against the string it actually sends to a model.",
                    },
                },
                "required": [
                    "section_id",
                    "kind",
                    "content",
                    "citation_ids",
                    "token_count",
                ],
                "unevaluatedProperties": False,
            },
            "context_pack__ContextPackTokenBudget": {
                "title": "ContextPackTokenBudget",
                "description": "A bounded, strictly positive token budget a caller asks a pack to be built against. Zero is excluded rather than merely discouraged: a pack built against no budget at all can carry no content, so a zero budget states a request no build could usefully answer.",
                "type": "integer",
                "minimum": 1,
                "maximum": 10000000,
            },
            "context_pack__ContextPackTokenCount": {
                "title": "ContextPackTokenCount",
                "description": "A bounded, non-negative count of tokens actually observed: the tokens one section's model-facing content occupies, or the total a whole pack consumed. Distinct from `ContextPackTokenBudget`, which is what a caller asked for: zero is a meaningful observation (an empty pack consumed nothing) but never a meaningful request.",
                "type": "integer",
                "minimum": 0,
                "maximum": 10000000,
            },
            "context_pack__ContextPackUncertainty": {
                "title": "ContextPackUncertainty",
                "description": "A stated uncertainty this pack surfaces rather than silently resolving or hiding, anchored to the citations it concerns.",
                "type": "object",
                "properties": {
                    "description": {
                        "type": "string",
                        "description": "Human-readable statement of the uncertainty. Not a stable interface.",
                        "minLength": 1,
                        "maxLength": 4096,
                    },
                    "related_citation_ids": {
                        "type": "array",
                        "description": "The citations this uncertainty concerns, by `citation_id`, in deterministic ascending order and free of duplicates. At least one: an uncertainty anchored to nothing this pack returned cannot be acted on or checked, and every identifier must resolve to a citation this pack actually returned.",
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "minItems": 1,
                        "maxItems": 64,
                        "uniqueItems": True,
                    },
                },
                "required": [
                    "description",
                    "related_citation_ids",
                ],
                "unevaluatedProperties": False,
            },
            "evidence__EvidenceArtifact": {
                "title": "EvidenceArtifact",
                "description": "One complete, append-preserving L0 evidence artifact: stable identity, workspace, exact source/native locator, applicable temporal instants, content checksum and media type, opaque metadata, permission/sensitivity labels, tombstone status, parser/ingestion status, and append-only provenance history. Carries no `GovernanceLayer`, `GovernanceState`, `RecordCurrentness`, or `authority_level` field: an evidence artifact is raw L0 material, never governed knowledge, and this shape must never be mistaken for a `GovernedRecord`.",
                "type": "object",
                "properties": {
                    "evidence_id": {
                        "$ref": "#/$defs/evidence__EvidenceId",
                        "description": "Stable identifier of this evidence artifact.",
                    },
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this evidence artifact belongs to.",
                    },
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "Exact source, native identifier, and locator this evidence was captured from.",
                    },
                    "temporal": {
                        "$ref": "#/$defs/records__RecordTemporalMetadata",
                        "description": "The distinct instants applicable to this evidence: when observed, when ingested, and when this artifact was recorded, without collapsing them into one. `valid_from`/`valid_until`/`superseded_at` are rarely applicable to append-only L0 evidence and are typically absent.",
                    },
                    "content_checksum": {
                        "$ref": "#/$defs/evidence__EvidenceChecksum",
                        "description": "Checksum of this evidence artifact's content, proving the content has not been altered since capture.",
                    },
                    "media_type": {
                        "$ref": "#/$defs/evidence__MediaType",
                        "description": "Media type of this evidence artifact's content.",
                    },
                    "metadata": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Opaque metadata captured alongside this evidence artifact.",
                    },
                    "permission_labels": {
                        "type": "array",
                        "description": "Open codes naming the access/permission labels attached to this evidence artifact, such as `restricted` or `team_only`. May be empty when no label applies.",
                        "items": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "maxItems": 64,
                    },
                    "sensitivity": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this evidence artifact's sensitivity classification, such as `public` or `confidential`.",
                    },
                    "tombstoned": {
                        "type": "boolean",
                        "description": "True when this evidence artifact has been tombstoned. A tombstoned artifact's append-only provenance history is never erased; tombstoning is itself recorded as a provenance entry.",
                    },
                    "parser_status": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the status of parsing this evidence artifact's content, such as `parsed` or `parse_failed`.",
                    },
                    "ingestion_status": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the status of ingesting this evidence artifact, such as `ingested` or `quarantined`.",
                    },
                    "provenance_history": {
                        "type": "array",
                        "description": "Append-only history of actions taken on this evidence artifact. Never truncated or rewritten; a correction is a new entry, not an edit to a prior one. Never empty: even the first capture of this artifact is itself a provenance entry, so an artifact with no recorded history entry would be an unaudited state.",
                        "items": {
                            "$ref": "#/$defs/records__ProvenanceEntry",
                        },
                        "minItems": 1,
                        "maxItems": 1024,
                    },
                    "import_run_id": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Names the import job/run that produced this evidence artifact, when it was produced by one. Typed as `OpaqueToken` because it is drawn from exactly the same opaque token domain as `JobIdentity.job_id` and `ImportCompletionResult.import_run_id`: the completion contract promises this backlink names the run that created this evidence, and spelled in any narrower vocabulary it could not hold every job id the contract admits -- a run such as `job/opaque-token` could complete and then have no writable backlink at all.",
                    },
                },
                "required": [
                    "evidence_id",
                    "workspace_id",
                    "source",
                    "temporal",
                    "content_checksum",
                    "media_type",
                    "metadata",
                    "permission_labels",
                    "sensitivity",
                    "tombstoned",
                    "parser_status",
                    "ingestion_status",
                    "provenance_history",
                ],
                "unevaluatedProperties": False,
            },
            "evidence__EvidenceChecksum": {
                "title": "EvidenceChecksum",
                "description": "A content checksum, spelled `algorithm:hex-digest` (such as `sha256:9f86d0...`) so the digest is never ambiguous about which algorithm produced it. Provider-neutral: this contract does not mandate a specific algorithm.",
                "type": "string",
                "minLength": 3,
                "maxLength": 256,
                "pattern": "^[a-z][a-z0-9_]*:[A-Za-z0-9+/=_-]+$(?![\\s\\S])",
            },
            "evidence__EvidenceId": {
                "title": "EvidenceId",
                "description": "Stable identifier of one L0 evidence artifact, constant across its append-only provenance history. Distinct from `RecordId`: an evidence artifact is never itself a governed record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "evidence__MediaType": {
                "title": "MediaType",
                "description": "An IANA-style `type/subtype` media type string, such as `text/plain` or `application/json`.",
                "type": "string",
                "minLength": 3,
                "maxLength": 255,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$(?![\\s\\S])",
            },
            "memory__GovernedRecord": {
                "title": "GovernedRecord",
                "description": "A provider-neutral governed record: which workspace it belongs to, what kind of record it is, its domain scope and authority level, its full L0-L4 governance, temporal, evidence, and provenance envelope, and its opaque JSON content. Carries no reference to, and is not a substitute for, any repo-local `Memory`, `MemoryFact`, or `SourceRef` domain class.",
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this record belongs to.",
                    },
                    "record_type": {
                        "$ref": "#/$defs/memory__GovernedRecordType",
                        "description": "What kind of governed record this is.",
                    },
                    "domain_scope": {
                        "$ref": "#/$defs/memory__RecordDomainScope",
                        "description": "Non-empty domain/record classification this record is filed under. Every governed record carries exactly one; a caller may propose one through `memory.create`, but the server is always the final authority on what is actually stored here. Distinct from caller-authorization `Scope`.",
                    },
                    "authority_level": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the authority level this record's governance decision currently carries, such as `proposed` or `reviewed` or `canonical`. Server-owned: no `memory.create` input field lets a caller assert this directly.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the reviewer or policy that produced this record's current governance decision, when one has been recorded. Absent when no reviewer/policy decision applies yet, such as a freshly proposed record.",
                    },
                    "provenance": {
                        "$ref": "#/$defs/records__RecordProvenance",
                        "description": "Identity, governance layer/state/currentness, temporal metadata, history, and evidence for this record version.",
                    },
                    "content": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Opaque governed content this record carries.",
                    },
                },
                "required": [
                    "workspace_id",
                    "record_type",
                    "domain_scope",
                    "authority_level",
                    "provenance",
                    "content",
                ],
                "unevaluatedProperties": False,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__GovernedRecordView": {
                "title": "GovernedRecordView",
                "description": "Open, dot-namespaced code selecting which slice of a governed record's versions a read considers: `current_canonical` (the single active accepted version, the default when this field is absent), `candidates` (proposed/candidate versions not yet accepted), or `history` (every version, including superseded ones). Open by design so a compatible minor release can add views without breaking existing decoders. Default resolution when absent is a semantic concern (see `omnivia_core.contracts.v1.semantics`), not a wire-shape one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__MemoryQuery": {
                "title": "MemoryQuery",
                "description": "A caller-supplied, normalized search query for `memory.search`. Normalization (case-folding, whitespace, tokenization) is caller-side; this document defines no normalization algorithm.",
                "type": "string",
                "minLength": 1,
                "maxLength": 4096,
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__CandidateAssertion": {
                "title": "CandidateAssertion",
                "description": "Who is asserting a governed record's claim, when, and on what evidence, plus the validity window they propose for it. This is caller-supplied provenance for the claim -- carried into `memory.create` and `record.supersede` inputs, and preserved on the resulting record's `RecordProvenance` -- not the server-owned governance decision: it never carries authority level, reviewer/policy identity, or any other field a least-authority-escalating mutation input is forbidden from carrying. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system asserting this candidate.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "actor_role": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the role the actor asserted this candidate under.",
                    },
                    "asserted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the actor asserted this candidate.",
                    },
                    "proposed_valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the validity window the caller proposes for this candidate, when known. The server remains the final authority on the validity window actually stored.",
                    },
                    "proposed_valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the validity window the caller proposes for this candidate, when bounded. The server remains the final authority on the validity window actually stored.",
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Concrete evidence substantiating this assertion. May be empty only when the enclosing input's `evidence_disposition` explicitly excuses it; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "actor_role",
                    "asserted_at",
                    "evidence",
                ],
                "unevaluatedProperties": False,
            },
            "records__CandidateExtractionMetadata": {
                "title": "CandidateExtractionMetadata",
                "description": "Optional provenance about the automated extractor that produced a governed record's claim, when one did. Absent entirely for a claim a human asserted directly. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "extractor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the extractor that produced this candidate.",
                    },
                    "extractor_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the extractor that produced this candidate, when known.",
                    },
                    "model_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the model the extractor used, when known.",
                    },
                    "prompt_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the prompt the extractor used, when known.",
                    },
                    "extracted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the extractor produced this candidate.",
                    },
                    "confidence": {
                        "type": "number",
                        "description": "The extractor's self-reported confidence in this candidate, on a 0-1 scale, when known.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "reconciliation_state": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this candidate's reconciliation/deduplication state against prior extractions, such as `novel` or `duplicate` or `merged`, when the extractor determined one. Open by design; an unrecognized value must be preserved, not coerced to a known one, and must never widen this candidate's authority.",
                    },
                },
                "required": [
                    "extractor_id",
                    "extracted_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__EvidenceDisposition": {
                "title": "EvidenceDisposition",
                "description": "Open, dot-namespaced code stating whether concrete evidence is actually available for a record, such as `available` or `unavailable` or `redacted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__EvidenceReference": {
                "title": "EvidenceReference",
                "description": "A concrete piece of evidence supporting one claim in a record.",
                "type": "object",
                "properties": {
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "The source this evidence was drawn from.",
                    },
                    "span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Addressable position within the source this evidence was drawn from, when known.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt from the source substantiating the claim. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "source",
                ],
                "unevaluatedProperties": False,
            },
            "records__GovernanceLayer": {
                "title": "GovernanceLayer",
                "description": "Open, dot-namespaced code naming the knowledge-governance layer a record belongs to: `l0` (raw evidence), `l1` (candidate observations), `l2` (governed records / canonical knowledge), `l3` (context models), or `l4` (organisational model). Distinct from workspace scope, which is a caller-facing tenancy boundary, not a knowledge-governance layer. Open by design so a compatible minor release can add layers without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__GovernanceState": {
                "title": "GovernanceState",
                "description": "Open, dot-namespaced code naming a record's position in its own governance workflow, such as `proposed` or `candidate` or `accepted` or `rejected`. Distinct from `GovernanceLayer` (which namespace a record belongs to) and `RecordCurrentness` (whether this version is the active one): a record can be `accepted` and still later superseded, or `proposed` and never adopted. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__ProvenanceEntry": {
                "title": "ProvenanceEntry",
                "description": "One step in a record's history: who or what did what, when, and -- for a governance transition -- the explicit rationale it was taken under.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system that performed this action.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "action": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what happened, such as `created` or `modified` or `superseded`.",
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this action occurred.",
                    },
                    "reason_code": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this action was taken, carried over verbatim from the `GovernanceRationale.reason_code` the transition was requested under. Absent on ordinary non-governance history, which never carries a rationale; a governance-transition event must carry it, and requiring that is a semantic-validation concern, not a wire-shape one.",
                    },
                    "reason_comment": {
                        "type": "string",
                        "description": "Bounded human-readable elaboration, carried over verbatim from the requesting `GovernanceRationale.comment`. Absent exactly when that comment was absent. Not a stable interface.",
                        "maxLength": 2048,
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Evidence supporting this action, when applicable. Bounded at the same 256 items `CandidateAssertion.evidence` is, and deliberately so: a `record.supersede` transition appends exactly one event whose evidence must equal the replacement claim's complete assertion evidence, so a lower bound here would make an otherwise valid replacement impossible to record.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "action",
                    "occurred_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordCurrentness": {
                "title": "RecordCurrentness",
                "description": "Open, dot-namespaced code naming whether a record version is the active one, such as `current` or `superseded` or `retracted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "records__RecordIdentity": {
                "title": "RecordIdentity",
                "description": "The identity, version, governance layer, governance state, and currentness of one record version.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier stable across every version of this record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "Opaque version of this specific revision.",
                    },
                    "layer": {
                        "$ref": "#/$defs/records__GovernanceLayer",
                        "description": "Governance layer this record belongs to.",
                    },
                    "governance_state": {
                        "$ref": "#/$defs/records__GovernanceState",
                        "description": "This record version's position in its own governance workflow, independent of `layer` and `currentness`.",
                    },
                    "currentness": {
                        "$ref": "#/$defs/records__RecordCurrentness",
                        "description": "Whether this version is the active one.",
                    },
                    "supersedes": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The earlier record version this version replaces, when this version is itself the newer one.",
                    },
                    "superseded_by": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The newer record version that replaced this one, present when `currentness` marks this version as superseded.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                    "layer",
                    "governance_state",
                    "currentness",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordProvenance": {
                "title": "RecordProvenance",
                "description": "The full provenance envelope for one record version: identity, temporal metadata, its authoring history, the sources it draws on, and the caller-supplied assertion/extraction lineage the claim in this version came from. `assertion`/`extraction` are structurally optional so a record written before they existed still decodes, but a governance transition that replaces or carries forward a claim must bind them; enforcing that is a semantic-validation concern, not a wire-shape one.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/records__RecordIdentity",
                        "description": "Identity, version, governance layer, and currentness of this record.",
                    },
                    "temporal": {
                        "$ref": "#/$defs/records__RecordTemporalMetadata",
                        "description": "Observed, ingested, recorded, and valid time for this record.",
                    },
                    "history": {
                        "type": "array",
                        "description": "Ordered, append-only history of actions that produced this record version. Deliberately carries no `maxItems`: history is never erased or rewritten, and every governance transition appends exactly one event, so any finite inline cap would eventually make a previously valid record impossible to transition -- and raising the cap only postpones that contradiction. Bounding a response's size is a transport/operation concern, handled outside this inline provenance invariant, never by dropping, compacting, or summarising audit history.",
                        "items": {
                            "$ref": "#/$defs/records__ProvenanceEntry",
                        },
                    },
                    "evidence_disposition": {
                        "$ref": "#/$defs/records__EvidenceDisposition",
                        "description": "Whether concrete evidence is actually available for this record. `sources` may be empty only when this disposition explicitly states evidence is unavailable; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                    },
                    "sources": {
                        "type": "array",
                        "description": "Sources this record draws on, independent of any single history entry's evidence. May be empty only when `evidence_disposition` explicitly states evidence is unavailable.",
                        "items": {
                            "$ref": "#/$defs/records__SourceReference",
                        },
                        "maxItems": 256,
                    },
                    "assertion": {
                        "$ref": "#/$defs/records__CandidateAssertion",
                        "description": "Who asserted the claim this version carries, when, on what evidence, and the validity window they proposed. Preserved verbatim from the `memory.create` or `record.supersede` input that supplied the claim, so candidate/replacement lineage survives every governance transition.",
                    },
                    "extraction": {
                        "$ref": "#/$defs/records__CandidateExtractionMetadata",
                        "description": "Provenance of the automated extractor that produced the claim this version carries, when one did. Absent for a claim a human asserted directly.",
                    },
                },
                "required": [
                    "identity",
                    "temporal",
                    "history",
                    "evidence_disposition",
                    "sources",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordTemporalMetadata": {
                "title": "RecordTemporalMetadata",
                "description": "The distinct instants a governed record's lifecycle turns on: when the underlying fact occurred in the world, when it was observed, when the system ingested it, when this version was persisted, the window it is asserted valid for, and when it was superseded.",
                "type": "object",
                "properties": {
                    "event_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact occurred in the world (source/event time), when distinguishable from `observed_at`.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact was observed to be true in the world, when known.",
                    },
                    "ingested_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the system first ingested the fact behind this record.",
                    },
                    "recorded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this specific version was persisted.",
                    },
                    "valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the window this record is asserted valid for, when bounded.",
                    },
                    "valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the window this record is asserted valid for, when bounded.",
                    },
                    "superseded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this record version was superseded by a newer version, present only once superseded.",
                    },
                },
                "required": [
                    "ingested_at",
                    "recorded_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordVersion": {
                "title": "RecordVersion",
                "description": "Opaque, server-issued version marker of one specific revision of a record. Clients must round-trip it verbatim and must never parse it.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "records__RecordVersionReference": {
                "title": "RecordVersionReference",
                "description": "A precise, non-directional pointer to one exact record version: both `record_id` and `version` are always required. Distinct from `SupersessionReference`, which is direction-bearing (its meaning comes from which `RecordIdentity` field carries it) and whose `version` is optional. Used wherever a payload must name a specific existing record version -- a graph traversal start point or edge endpoint, a context pack citation or source-version list -- without asserting any supersession relationship.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the referenced record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The exact referenced version.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceSpan": {
                "title": "SourceSpan",
                "description": "An addressable position within a source: a pointer plus an optional character span, so evidence can be pinpointed within a source rather than only referencing the source as a whole.",
                "type": "object",
                "properties": {
                    "pointer": {
                        "type": "string",
                        "description": "Locator within the source, such as a JSON Pointer, XPath, byte offset path, or line reference.",
                        "maxLength": 2048,
                    },
                    "start_offset": {
                        "type": "integer",
                        "description": "Start of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                    "end_offset": {
                        "type": "integer",
                        "description": "End of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "pointer",
                ],
                "unevaluatedProperties": False,
            },
            "records__SupersessionReference": {
                "title": "SupersessionReference",
                "description": "A direction-neutral pointer from one record version to another related record version. The direction of the relationship comes entirely from which field on `RecordIdentity` carries it (`supersedes` vs `superseded_by`); this DTO itself states only which record and version, and why.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the related record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The specific related version, when known.",
                    },
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this supersession relationship exists.",
                    },
                },
                "required": [
                    "record_id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionEvaluateInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionEvaluateInput",
        "description": "Input for `decision.evaluate`: one bounded, evidence-bearing assessment request. Identity, effective authority, scopes and purpose come from the authorised request envelope, never from these fields. The envelope's `idempotency_key` (required by the catalogue) is bound to the canonical request digest; reuse with a different request is an explicit conflict. Evaluation has durable side effects - it reads authorised sources and writes evaluation, attempt and audit records - even though it never mutates business records.",
        "type": "object",
        "properties": {
            "schema_version": {
                "$ref": "#/$defs/decision__DecisionSchemaVersion",
                "description": "DecisionSchemaVersion \u2014 The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
            },
            "definition_ref": {
                "$ref": "#/$defs/decision__DecisionDefinitionRef",
                "description": "DecisionDefinitionRef \u2014 An immutable Decision Definition version. Definitions are immutable; a semantic change to question, rubric, options or recipe is a new version.",
            },
            "subject_refs": {
                "type": "array",
                "description": "The subjects this evaluation is about.",
                "items": {
                    "$ref": "#/$defs/decision__DecisionSubjectRef",
                },
                "minItems": 1,
                "maxItems": 8,
            },
            "input": {
                "$ref": "#/$defs/decision__DecisionInputBundle",
                "description": "Authorised evidence inputs, resolved after admission.",
            },
            "execution": {
                "$ref": "#/$defs/decision__DecisionExecutionConstraints",
                "description": "DecisionExecutionConstraints \u2014 Caller constraints on one evaluation. Policy composes these with installation, workspace and definition limits using the most restrictive effective result; a caller cannot elevate an unqualified template or escape a local-only floor.",
            },
        },
        "required": [
            "schema_version",
            "definition_ref",
            "subject_refs",
            "input",
            "execution",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "decision__DecisionDefinitionRef": {
                "title": "DecisionDefinitionRef",
                "description": "An immutable Decision Definition version. Definitions are immutable; a semantic change to question, rubric, options or recipe is a new version.",
                "type": "object",
                "properties": {
                    "id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Stable definition identifier, such as `core.document_category`.",
                    },
                    "version": {
                        "type": "string",
                        "description": "Semantic version of the definition, such as `1.0.0`.",
                        "minLength": 5,
                        "maxLength": 32,
                    },
                },
                "required": [
                    "id",
                    "version",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionExecutionConstraints": {
                "title": "DecisionExecutionConstraints",
                "description": "Caller constraints on one evaluation. Policy composes these with installation, workspace and definition limits using the most restrictive effective result; a caller cannot elevate an unqualified template or escape a local-only floor.",
                "type": "object",
                "properties": {
                    "mode": {
                        "$ref": "#/$defs/decision__DecisionExecutionMode",
                        "description": "DecisionExecutionMode \u2014 How the caller intends to use the result. `advisory` is the only mode in this release: the assessment is evidence for a human or an authorised executor, never an executed action. Later modes are separately qualified catalogue changes.",
                    },
                    "privacy": {
                        "$ref": "#/$defs/decision__DecisionPrivacyFloor",
                        "description": "DecisionPrivacyFloor \u2014 The most permissive processing location the caller accepts. `local_only` binds every attempt to the selected Core host; the server may narrow but never widen this.",
                    },
                    "deadline_ms": {
                        "type": "integer",
                        "description": "Requested wall-clock budget for the whole evaluation, including queue wait. Policy may permit longer job deadlines; it may never shorten past the minimum the definition requires.",
                        "minimum": 100,
                        "maximum": 600000,
                    },
                    "maximum_provider_attempts": {
                        "type": "integer",
                        "description": "Maximum provider attempts. One is the default and the release maximum; a single transient-failure retry is a separately enabled policy.",
                        "minimum": 1,
                        "maximum": 2,
                    },
                },
                "required": [
                    "mode",
                    "privacy",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionExecutionMode": {
                "title": "DecisionExecutionMode",
                "description": "How the caller intends to use the result. `advisory` is the only mode in this release: the assessment is evidence for a human or an authorised executor, never an executed action. Later modes are separately qualified catalogue changes.",
                "type": "string",
                "enum": [
                    "advisory",
                ],
            },
            "decision__DecisionInputBundle": {
                "title": "DecisionInputBundle",
                "description": "Authorised evidence inputs for one evaluation. Source references are resolved and access-checked by the runtime after admission; inline state is caller-supplied evidence, never verified organisational truth, and is preserved as such in the record.",
                "type": "object",
                "properties": {
                    "source_refs": {
                        "type": "array",
                        "description": "Opaque authorised source references, resolved against the caller's effective grant.",
                        "items": {
                            "$ref": "#/$defs/decision__DecisionSubjectRef",
                        },
                        "maxItems": 16,
                    },
                    "inline_state": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Optional caller-supplied structured state, data-only and bounded. It is never executed and never treated as verified fact.",
                    },
                },
                "required": [
                    "source_refs",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionPrivacyFloor": {
                "title": "DecisionPrivacyFloor",
                "description": "The most permissive processing location the caller accepts. `local_only` binds every attempt to the selected Core host; the server may narrow but never widen this.",
                "type": "string",
                "enum": [
                    "local_only",
                ],
            },
            "decision__DecisionSchemaVersion": {
                "title": "DecisionSchemaVersion",
                "description": "The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
                "type": "string",
                "const": "decision.1",
            },
            "decision__DecisionSubjectRef": {
                "title": "DecisionSubjectRef",
                "description": "One subject the evaluation is about: an opaque identifier minted by the owning feature, and the revision the caller last observed. The runtime resolves the reference through the owner; the string itself carries no path or storage meaning.",
                "type": "object",
                "properties": {
                    "id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Opaque subject identifier, such as `document:847`.",
                    },
                    "revision": {
                        "type": "string",
                        "description": "The subject revision the caller last observed, as an opaque token.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                },
                "required": [
                    "id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionEvaluateResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionEvaluateResult",
        "description": "Admission result for `decision.evaluate`: the durable evaluation identity and its job reference. A bounded caller wait may return the terminal record via `decision.record.get`; a cold start returns pending status without holding the transport.",
        "type": "object",
        "properties": {
            "schema_version": {
                "$ref": "#/$defs/decision__DecisionSchemaVersion",
                "description": "DecisionSchemaVersion \u2014 The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
            },
            "evaluation_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "Durable evaluation identifier; opaque, and not a bearer authorisation token.",
            },
            "job": {
                "$ref": "#/$defs/jobs__JobHandle",
                "description": "The durable job carrying the evaluation.",
            },
        },
        "required": [
            "schema_version",
            "evaluation_id",
            "job",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__AuditReference": {
                "title": "AuditReference",
                "description": "Bounded, non-empty server-issued reference to the audit record for a completed operation.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__DurationMs": {
                "title": "DurationMs",
                "description": "A bounded non-negative duration in milliseconds.",
                "type": "integer",
                "minimum": 0,
                "maximum": 86400000,
            },
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "decision__DecisionSchemaVersion": {
                "title": "DecisionSchemaVersion",
                "description": "The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
                "type": "string",
                "const": "decision.1",
            },
            "envelopes__OperationName": {
                "title": "OperationName",
                "description": "Dot-namespaced operation identifier such as `memory.get`. The name is all this shape states; what each name binds to -- its input and result schemas, and its scope, capability, completion, pagination, idempotency, mutation-precondition, audit and allowed-error posture -- is published per operation by `operations.schema.json`'s `x-omnivia-operation-catalogue`. The pattern admits any well-formed name, including ones no catalogue entry defines: whether a name is a v1 application operation is a semantic question (see `omnivia_core.contracts.v1.semantics_operations`), not a wire-shape one.",
                "type": "string",
                "minLength": 3,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+$(?![\\s\\S])",
            },
            "errors__ApiError": {
                "title": "ApiError",
                "description": "A single typed failure. The code and retry class are the contract; the message is not.",
                "type": "object",
                "properties": {
                    "code": {
                        "$ref": "#/$defs/errors__ErrorCode",
                        "description": "Stable failure code.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable explanation. Never parse it and never branch on it.",
                        "maxLength": 2048,
                    },
                    "retry_class": {
                        "$ref": "#/$defs/errors__RetryClass",
                        "description": "Retry semantics for this failure. Unknown values are treated as non-retryable.",
                    },
                    "retry_after_ms": {
                        "$ref": "#/$defs/common__DurationMs",
                        "description": "Minimum backoff before a retry is worth attempting, when the server can state one.",
                    },
                    "details": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Optional structured detail. Must never carry credentials.",
                    },
                },
                "required": [
                    "code",
                    "message",
                    "retry_class",
                ],
                "unevaluatedProperties": False,
            },
            "errors__ErrorCode": {
                "title": "ErrorCode",
                "description": "Stable machine-readable failure code. OPEN by design: this is a patterned string, not an enum, so compatible minor releases can add codes. Decoders must preserve unknown codes and must not map them onto a known code.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*$(?![\\s\\S])",
            },
            "errors__RetryClass": {
                "title": "RetryClass",
                "description": "How a caller may retry. OPEN by design, for the same reason as `ErrorCode`. An unrecognized retry class MUST fail safe as non-retryable: never infer that an unknown class is retryable.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*$(?![\\s\\S])",
            },
            "jobs__JobAttempt": {
                "title": "JobAttempt",
                "description": "One execution attempt of a job. A job that is retried has more than one attempt. An attempt exists because execution started, so `queued` is not an attempt state: waiting to run is a state of the *job*, not of an execution of it, and an attempt numbered against a job that never ran would make the attempt history unreadable. Within one job's history attempts are numbered `1..N` contiguously, never overlap, and only a `failed` or `cancelled` attempt may be followed by another one -- a `succeeded` attempt is final.",
                "type": "object",
                "properties": {
                    "attempt_number": {
                        "type": "integer",
                        "description": "1-based ordinal of this attempt.",
                        "minimum": 1,
                    },
                    "started_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this attempt started.",
                    },
                    "finished_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this attempt finished, when it has.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "State this attempt reached.",
                    },
                    "error": {
                        "$ref": "#/$defs/errors__ApiError",
                        "description": "The failure this attempt ended with, when it failed.",
                    },
                },
                "required": [
                    "attempt_number",
                    "started_at",
                    "state",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobCancellationAvailability": {
                "title": "JobCancellationAvailability",
                "description": "Open, dot-namespaced code naming, on a `JobHandle`, whether this job may be cancelled right now and where an already-requested cancellation stands, with four known values: `cancellable` (a `job.cancel` would be accepted), `cancellation_pending` (a cancellation is already requested and has not yet taken effect), `cancelled` (the job is already cancelled), and `not_cancellable` (a `job.cancel` would be refused). This is an availability statement about the job as observed, not the outcome of a control call: what a particular `job.cancel` did is reported by `JobCancellationDisposition`. Open by design; an unrecognized value decodes and is preserved but never implies cancellation is permitted, and carries no scheduler, worker, lease, or persistence detail.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobControl": {
                "title": "JobControl",
                "description": "The control actions a caller may take on a job right now: cancellation and recovery. There are exactly two, because there are exactly two control operations -- `job.cancel` and `job.retry`. There is deliberately no `resume` member and no `job.resume` operation: retrying a failed job and resuming a cancelled resumable one are two readings of the same single recovery operation, chosen from server state rather than selected by the caller, so a separate resume disposition would have offered a control the contract does not have. Deliberately exposes only these caller-facing availabilities, never scheduler, worker, lease, checkpoint, or persistence detail.",
                "type": "object",
                "properties": {
                    "cancellation": {
                        "$ref": "#/$defs/jobs__JobCancellationAvailability",
                        "description": "Whether this job may be cancelled and where an already-requested cancellation stands.",
                    },
                    "recovery": {
                        "$ref": "#/$defs/jobs__JobRecoveryAvailability",
                        "description": "Whether this job may be recovered by `job.retry`, and which recovery that would be.",
                    },
                },
                "required": [
                    "cancellation",
                    "recovery",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobHandle": {
                "title": "JobHandle",
                "description": "What a caller holds to track a job over time: its identity, current state, latest known progress and attempt, and which control actions are available. `latest_attempt` is the job's attempt *N*, not a history: a `running` job reports the running attempt it executes under, a `succeeded` or `failed` job reports the finished attempt that produced that outcome, and a `queued` job either has never executed (no attempt at all) or reports the finished `failed`/`cancelled` attempt retained after an accepted `job.retry` scheduled recovery -- never a succeeded, running, queued, or unfinished one, since none of those describes a job waiting to start.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/jobs__JobIdentity",
                        "description": "Identity of this job.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "Current state of this job.",
                    },
                    "created_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this job was created.",
                    },
                    "updated_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this job's state was last observed to change.",
                    },
                    "control": {
                        "$ref": "#/$defs/jobs__JobControl",
                        "description": "Which control actions a caller may take on this job right now.",
                    },
                    "progress": {
                        "$ref": "#/$defs/jobs__JobProgress",
                        "description": "Latest known progress, while running.",
                    },
                    "latest_attempt": {
                        "$ref": "#/$defs/jobs__JobAttempt",
                        "description": "Most recent execution attempt.",
                    },
                },
                "required": [
                    "identity",
                    "state",
                    "created_at",
                    "updated_at",
                    "control",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobIdentity": {
                "title": "JobIdentity",
                "description": "The identity of one asynchronous job: what it is, which application operation started it, its immutable audit linkage, and, when applicable, which workspace it runs against.",
                "type": "object",
                "properties": {
                    "job_id": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque, server-issued identifier of this job.",
                    },
                    "job_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of work this job performs, such as `ingestion.import`.",
                    },
                    "originating_operation": {
                        "$ref": "#/$defs/envelopes__OperationName",
                        "description": "The application operation whose invocation started this job.",
                    },
                    "audit_reference": {
                        "$ref": "#/$defs/common__AuditReference",
                        "description": "Immutable reference to the audit record for the operation invocation that started this job.",
                    },
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this job runs against, when the job is workspace-scoped.",
                    },
                },
                "required": [
                    "job_id",
                    "job_kind",
                    "originating_operation",
                    "audit_reference",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobProgress": {
                "title": "JobProgress",
                "description": "A point-in-time progress statement for a running job.",
                "type": "object",
                "properties": {
                    "unit": {
                        "$ref": "#/$defs/jobs__JobProgressUnit",
                        "description": "What `completed_units`/`total_units` count, so the counters are interpretable without job-kind-specific knowledge.",
                    },
                    "completed_units": {
                        "type": "integer",
                        "description": "Units of work completed so far, counted in `unit`.",
                        "minimum": 0,
                    },
                    "total_units": {
                        "type": "integer",
                        "description": "Total units of work expected, when known in advance, counted in `unit`.",
                        "minimum": 0,
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable progress note. Not a stable interface.",
                        "maxLength": 2048,
                    },
                },
                "required": [
                    "unit",
                    "completed_units",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobProgressUnit": {
                "title": "JobProgressUnit",
                "description": "Open, dot-namespaced code naming what `JobProgress.completed_units`/`total_units` count, such as `item` or `byte` or `document`. Open by design so a compatible minor release can add units without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobRecoveryAvailability": {
                "title": "JobRecoveryAvailability",
                "description": "Open, dot-namespaced code naming, on a `JobHandle`, whether this job may be recovered right now, with three known values: `retryable` (a failed job that `job.retry` would run again), `resumable` (a cancelled job that `job.retry` would continue from its checkpoint), and `not_retryable` (a `job.retry` would be refused). `job.retry` is the single recovery operation and carries no action selector, so this code reports which recovery server state would choose rather than offering the caller a choice; what a particular `job.retry` did is reported by `JobRecoveryDisposition`. Open by design; an unrecognized value decodes and is preserved but never implies recovery is permitted, and carries no scheduler, worker, lease, checkpoint, or persistence detail.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobState": {
                "title": "JobState",
                "description": "Open, dot-namespaced code naming where a job stands in its lifecycle, such as `queued` or `running` or `succeeded` or `failed` or `cancelled`. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionRecordGetInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionRecordGetInput",
        "description": "Input for `decision.record.get`. Authorisation is re-checked against the caller's current grant; idempotent replay of a record is not a permission bypass.",
        "type": "object",
        "properties": {
            "evaluation_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "Identifier \u2014 Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
            },
        },
        "required": [
            "evaluation_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionRecordGetResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionRecordGetResult",
        "description": "Wraps one DecisionRecord document.",
        "type": "object",
        "properties": {
            "record": {
                "$ref": "#/$defs/decision__DecisionRecord",
                "description": "DecisionRecord \u2014 The durable record of one evaluation. Every terminal record identifies the evaluation, the effective context it ran under, the exact definition/subject/source revisions, provider and preparation identities, the typed prediction, the deterministic disposition and the execution facts. Abstention, cancellation and failure are first-class terminal states with their own reason codes.",
            },
        },
        "required": [
            "record",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "decision__DecisionDefinitionRef": {
                "title": "DecisionDefinitionRef",
                "description": "An immutable Decision Definition version. Definitions are immutable; a semantic change to question, rubric, options or recipe is a new version.",
                "type": "object",
                "properties": {
                    "id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Stable definition identifier, such as `core.document_category`.",
                    },
                    "version": {
                        "type": "string",
                        "description": "Semantic version of the definition, such as `1.0.0`.",
                        "minLength": 5,
                        "maxLength": 32,
                    },
                },
                "required": [
                    "id",
                    "version",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionDisposition": {
                "title": "DecisionDisposition",
                "description": "The deterministic policy result governing how this prediction may be used. `authorises_action` is false for every first-release evaluation; it can never be inferred from any probability, confidence or action-head field.",
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "enum": [
                            "advisory_only",
                            "review_required",
                            "abstained",
                            "deterministic_rule",
                            "policy_denied",
                        ],
                        "description": "Bounded enumerated value.",
                    },
                    "reason_codes": {
                        "type": "array",
                        "description": "Bounded reason codes from the canonical decision reason catalogue, such as `TASK_NOT_QUALIFIED_FOR_AUTOMATION` or `INPUT_CAPACITY_EXCEEDED`.",
                        "items": {
                            "type": "string",
                            "minLength": 3,
                            "maxLength": 64,
                        },
                        "maxItems": 16,
                    },
                    "authorises_action": {
                        "type": "boolean",
                        "const": False,
                        "description": "Constant false in this release. Action authority always lives outside the Decision Runtime.",
                    },
                },
                "required": [
                    "code",
                    "reason_codes",
                    "authorises_action",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionExecutionFacts": {
                "title": "DecisionExecutionFacts",
                "description": "Measured execution facts for the terminal attempt. `configured_compute_units` is reported separately by the provider; execution location and remote-processing flags are honest per-attempt facts, never marketing claims.",
                "type": "object",
                "properties": {
                    "provider_id": {
                        "type": "string",
                        "description": "Provider adapter identifier, such as `deterministic_rules` or `laya_coreml`.",
                        "minLength": 3,
                        "maxLength": 64,
                    },
                    "profile_id": {
                        "type": "string",
                        "description": "Model profile identifier, or null for the deterministic route.",
                        "maxLength": 128,
                    },
                    "execution_location": {
                        "type": "string",
                        "enum": [
                            "core_host",
                            "remote",
                        ],
                        "description": "Where the assessment actually executed. `remote` is unimplemented in this release.",
                    },
                    "remote_processing_used": {
                        "type": "boolean",
                        "const": False,
                        "description": "Constant false in this release; local-only constraints always win.",
                    },
                    "provider_forward_passes": {
                        "type": "integer",
                        "description": "Model forward passes consumed. Multiple questions mean multiple passes; this is counted separately from user requests.",
                        "minimum": 0,
                    },
                    "output_tokens": {
                        "type": "integer",
                        "description": "Output tokens consumed, if the provider reports them.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "provider_id",
                    "execution_location",
                    "remote_processing_used",
                    "provider_forward_passes",
                    "output_tokens",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionExecutionMode": {
                "title": "DecisionExecutionMode",
                "description": "How the caller intends to use the result. `advisory` is the only mode in this release: the assessment is evidence for a human or an authorised executor, never an executed action. Later modes are separately qualified catalogue changes.",
                "type": "string",
                "enum": [
                    "advisory",
                ],
            },
            "decision__DecisionPrediction": {
                "title": "DecisionPrediction",
                "description": "One typed prediction with its full provider distribution. `kind` selects which fields are meaningful; boolean, choice and ordinal semantics are distinct and must not share a generic acceptance threshold. `probability_semantics` names what the numbers are; `provider_decimal_precision` records the provider's own rounding so boundary-uncertainty abstention is possible.",
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [
                            "boolean",
                            "choice",
                            "ordinal",
                        ],
                        "description": "Bounded enumerated value.",
                    },
                    "selected_option_id": {
                        "type": "string",
                        "description": "For choice: the highest-probability declared option. For ordinal: the highest-probability rubric category.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "probabilities": {
                        "type": "object",
                        "description": "Full returned distribution over the declared answer space, at provider precision.",
                        "additionalProperties": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 1,
                        },
                        "required": [],
                    },
                    "probability_true": {
                        "type": "number",
                        "description": "For boolean: the provider's probability of true. False is its complement; a false result is not a failure.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "expected_index": {
                        "type": "number",
                        "description": "For ordinal: the expected zero-based rubric index. A rubric position, never an event probability.",
                        "minimum": 0,
                    },
                    "normalised_position": {
                        "type": "number",
                        "description": "For ordinal: expected_index / (K - 1), labelled as a rubric position only.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "probability_semantics": {
                        "type": "string",
                        "description": "What the distribution numbers mean, such as `model_class_probability`.",
                        "minLength": 3,
                        "maxLength": 64,
                    },
                    "provider_decimal_precision": {
                        "type": "integer",
                        "description": "Decimal places the provider itself returns.",
                        "minimum": 0,
                        "maximum": 12,
                    },
                },
                "required": [
                    "kind",
                    "probability_semantics",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionQuality": {
                "title": "DecisionQuality",
                "description": "Quality and qualification facts, kept strictly separate from the prediction and from authority. `empirical_correctness_probability` stays null until a held-out task-specific calibration exists; `calibration_status` is `unvalidated_for_task` for every first-release evaluation.",
                "type": "object",
                "properties": {
                    "calibration_status": {
                        "type": "string",
                        "enum": [
                            "unvalidated_for_task",
                            "advisory_validated",
                            "qualified_for_named_use",
                            "expired",
                            "revoked",
                        ],
                        "description": "Bounded enumerated value.",
                    },
                    "empirical_correctness_probability": {
                        "type": "number",
                        "description": "Held-out task-specific estimate, or null while unsupported.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "input_complete": {
                        "type": "boolean",
                        "description": "Whether the loss-aware preflight admitted the context without any unapproved loss.",
                    },
                    "qualification_ref": {
                        "type": "string",
                        "description": "Opaque reference to the applicable qualification profile, or null.",
                        "maxLength": 128,
                    },
                },
                "required": [
                    "calibration_status",
                    "input_complete",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionRecord": {
                "title": "DecisionRecord",
                "description": "The durable record of one evaluation. Every terminal record identifies the evaluation, the effective context it ran under, the exact definition/subject/source revisions, provider and preparation identities, the typed prediction, the deterministic disposition and the execution facts. Abstention, cancellation and failure are first-class terminal states with their own reason codes.",
                "type": "object",
                "properties": {
                    "schema_version": {
                        "$ref": "#/$defs/decision__DecisionSchemaVersion",
                        "description": "DecisionSchemaVersion \u2014 The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
                    },
                    "evaluation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier \u2014 Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                    },
                    "status": {
                        "$ref": "#/$defs/decision__DecisionRecordStatus",
                        "description": "DecisionRecordStatus \u2014 Terminal and non-terminal lifecycle states of one evaluation record. Abstention and failure are normal product outcomes, not errors of the envelope.",
                    },
                    "mode": {
                        "$ref": "#/$defs/decision__DecisionExecutionMode",
                        "description": "DecisionExecutionMode \u2014 How the caller intends to use the result. `advisory` is the only mode in this release: the assessment is evidence for a human or an authorised executor, never an executed action. Later modes are separately qualified catalogue changes.",
                    },
                    "definition_ref": {
                        "$ref": "#/$defs/decision__DecisionDefinitionRef",
                        "description": "DecisionDefinitionRef \u2014 An immutable Decision Definition version. Definitions are immutable; a semantic change to question, rubric, options or recipe is a new version.",
                    },
                    "subject_refs": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/decision__DecisionSubjectRef",
                        },
                        "description": "DecisionSubjectRef \u2014 One subject the evaluation is about: an opaque identifier minted by the owning feature, and the revision the caller last observed. The runtime resolves the reference through the owner; the string itself carries no path or storage meaning.",
                    },
                    "prediction": {
                        "$ref": "#/$defs/decision__DecisionPrediction",
                        "description": "DecisionPrediction \u2014 One typed prediction with its full provider distribution. `kind` selects which fields are meaningful; boolean, choice and ordinal semantics are distinct and must not share a generic acceptance threshold. `probability_semantics` names what the numbers are; `provider_decimal_precision` records the provider's own rounding so boundary-uncertainty abstention is possible.",
                    },
                    "quality": {
                        "$ref": "#/$defs/decision__DecisionQuality",
                        "description": "DecisionQuality \u2014 Quality and qualification facts, kept strictly separate from the prediction and from authority. `empirical_correctness_probability` stays null until a held-out task-specific calibration exists; `calibration_status` is `unvalidated_for_task` for every first-release evaluation.",
                    },
                    "disposition": {
                        "$ref": "#/$defs/decision__DecisionDisposition",
                        "description": "DecisionDisposition \u2014 The deterministic policy result governing how this prediction may be used. `authorises_action` is false for every first-release evaluation; it can never be inferred from any probability, confidence or action-head field.",
                    },
                    "execution": {
                        "$ref": "#/$defs/decision__DecisionExecutionFacts",
                        "description": "DecisionExecutionFacts \u2014 Measured execution facts for the terminal attempt. `configured_compute_units` is reported separately by the provider; execution location and remote-processing flags are honest per-attempt facts, never marketing claims.",
                    },
                    "abstention_reasons": {
                        "type": "array",
                        "description": "Bounded abstention reason codes, present for abstained records.",
                        "items": {
                            "type": "string",
                            "minLength": 3,
                            "maxLength": 64,
                        },
                        "maxItems": 16,
                    },
                    "created_at": {
                        "type": "string",
                        "description": "When the evaluation was admitted.",
                        "minLength": 20,
                        "maxLength": 40,
                    },
                    "observed_at": {
                        "type": "string",
                        "description": "When the terminal record committed, if terminal.",
                    },
                },
                "required": [
                    "schema_version",
                    "evaluation_id",
                    "status",
                    "mode",
                    "definition_ref",
                    "subject_refs",
                    "quality",
                    "disposition",
                    "execution",
                    "created_at",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionRecordStatus": {
                "title": "DecisionRecordStatus",
                "description": "Terminal and non-terminal lifecycle states of one evaluation record. Abstention and failure are normal product outcomes, not errors of the envelope.",
                "type": "string",
                "enum": [
                    "pending",
                    "running",
                    "succeeded",
                    "abstained",
                    "failed",
                    "cancelled",
                ],
            },
            "decision__DecisionSchemaVersion": {
                "title": "DecisionSchemaVersion",
                "description": "The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
                "type": "string",
                "const": "decision.1",
            },
            "decision__DecisionSubjectRef": {
                "title": "DecisionSubjectRef",
                "description": "One subject the evaluation is about: an opaque identifier minted by the owning feature, and the revision the caller last observed. The runtime resolves the reference through the owner; the string itself carries no path or storage meaning.",
                "type": "object",
                "properties": {
                    "id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Opaque subject identifier, such as `document:847`.",
                    },
                    "revision": {
                        "type": "string",
                        "description": "The subject revision the caller last observed, as an opaque token.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                },
                "required": [
                    "id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionRecordListInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionRecordListInput",
        "description": "Input for `decision.record.list`: the caller's authorised evaluation records for the selected workspace, newest first.",
        "type": "object",
        "properties": {
            "definition_id": {
                "type": "string",
                "description": "Optional filter by definition identifier.",
                "maxLength": 128,
            },
            "status": {
                "type": "string",
                "description": "Optional filter by record status.",
                "enum": [
                    "pending",
                    "running",
                    "succeeded",
                    "abstained",
                    "failed",
                    "cancelled",
                ],
            },
            "limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Bounded maximum number of records to return in this page.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Pagination position; an absent page asks for the first page.",
            },
        },
        "unevaluatedProperties": False,
        "required": [],
        "$defs": {
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionRecordListResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionRecordListResult",
        "description": "One page of authorised evaluation records.",
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/decision__DecisionRecord",
                },
                "description": "DecisionRecord \u2014 The durable record of one evaluation. Every terminal record identifies the evaluation, the effective context it ran under, the exact definition/subject/source revisions, provider and preparation identities, the typed prediction, the deterministic disposition and the execution facts. Abstention, cancellation and failure are first-class terminal states with their own reason codes.",
            },
            "next_cursor": {
                "type": "string",
                "description": "Cursor for the next page, or null when the list is exhausted.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Pagination position: the continuation for the next page, always present.",
            },
        },
        "required": [
            "records",
            "page",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "decision__DecisionDefinitionRef": {
                "title": "DecisionDefinitionRef",
                "description": "An immutable Decision Definition version. Definitions are immutable; a semantic change to question, rubric, options or recipe is a new version.",
                "type": "object",
                "properties": {
                    "id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Stable definition identifier, such as `core.document_category`.",
                    },
                    "version": {
                        "type": "string",
                        "description": "Semantic version of the definition, such as `1.0.0`.",
                        "minLength": 5,
                        "maxLength": 32,
                    },
                },
                "required": [
                    "id",
                    "version",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionDisposition": {
                "title": "DecisionDisposition",
                "description": "The deterministic policy result governing how this prediction may be used. `authorises_action` is false for every first-release evaluation; it can never be inferred from any probability, confidence or action-head field.",
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "enum": [
                            "advisory_only",
                            "review_required",
                            "abstained",
                            "deterministic_rule",
                            "policy_denied",
                        ],
                        "description": "Bounded enumerated value.",
                    },
                    "reason_codes": {
                        "type": "array",
                        "description": "Bounded reason codes from the canonical decision reason catalogue, such as `TASK_NOT_QUALIFIED_FOR_AUTOMATION` or `INPUT_CAPACITY_EXCEEDED`.",
                        "items": {
                            "type": "string",
                            "minLength": 3,
                            "maxLength": 64,
                        },
                        "maxItems": 16,
                    },
                    "authorises_action": {
                        "type": "boolean",
                        "const": False,
                        "description": "Constant false in this release. Action authority always lives outside the Decision Runtime.",
                    },
                },
                "required": [
                    "code",
                    "reason_codes",
                    "authorises_action",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionExecutionFacts": {
                "title": "DecisionExecutionFacts",
                "description": "Measured execution facts for the terminal attempt. `configured_compute_units` is reported separately by the provider; execution location and remote-processing flags are honest per-attempt facts, never marketing claims.",
                "type": "object",
                "properties": {
                    "provider_id": {
                        "type": "string",
                        "description": "Provider adapter identifier, such as `deterministic_rules` or `laya_coreml`.",
                        "minLength": 3,
                        "maxLength": 64,
                    },
                    "profile_id": {
                        "type": "string",
                        "description": "Model profile identifier, or null for the deterministic route.",
                        "maxLength": 128,
                    },
                    "execution_location": {
                        "type": "string",
                        "enum": [
                            "core_host",
                            "remote",
                        ],
                        "description": "Where the assessment actually executed. `remote` is unimplemented in this release.",
                    },
                    "remote_processing_used": {
                        "type": "boolean",
                        "const": False,
                        "description": "Constant false in this release; local-only constraints always win.",
                    },
                    "provider_forward_passes": {
                        "type": "integer",
                        "description": "Model forward passes consumed. Multiple questions mean multiple passes; this is counted separately from user requests.",
                        "minimum": 0,
                    },
                    "output_tokens": {
                        "type": "integer",
                        "description": "Output tokens consumed, if the provider reports them.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "provider_id",
                    "execution_location",
                    "remote_processing_used",
                    "provider_forward_passes",
                    "output_tokens",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionExecutionMode": {
                "title": "DecisionExecutionMode",
                "description": "How the caller intends to use the result. `advisory` is the only mode in this release: the assessment is evidence for a human or an authorised executor, never an executed action. Later modes are separately qualified catalogue changes.",
                "type": "string",
                "enum": [
                    "advisory",
                ],
            },
            "decision__DecisionPrediction": {
                "title": "DecisionPrediction",
                "description": "One typed prediction with its full provider distribution. `kind` selects which fields are meaningful; boolean, choice and ordinal semantics are distinct and must not share a generic acceptance threshold. `probability_semantics` names what the numbers are; `provider_decimal_precision` records the provider's own rounding so boundary-uncertainty abstention is possible.",
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": [
                            "boolean",
                            "choice",
                            "ordinal",
                        ],
                        "description": "Bounded enumerated value.",
                    },
                    "selected_option_id": {
                        "type": "string",
                        "description": "For choice: the highest-probability declared option. For ordinal: the highest-probability rubric category.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                    "probabilities": {
                        "type": "object",
                        "description": "Full returned distribution over the declared answer space, at provider precision.",
                        "additionalProperties": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 1,
                        },
                        "required": [],
                    },
                    "probability_true": {
                        "type": "number",
                        "description": "For boolean: the provider's probability of true. False is its complement; a false result is not a failure.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "expected_index": {
                        "type": "number",
                        "description": "For ordinal: the expected zero-based rubric index. A rubric position, never an event probability.",
                        "minimum": 0,
                    },
                    "normalised_position": {
                        "type": "number",
                        "description": "For ordinal: expected_index / (K - 1), labelled as a rubric position only.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "probability_semantics": {
                        "type": "string",
                        "description": "What the distribution numbers mean, such as `model_class_probability`.",
                        "minLength": 3,
                        "maxLength": 64,
                    },
                    "provider_decimal_precision": {
                        "type": "integer",
                        "description": "Decimal places the provider itself returns.",
                        "minimum": 0,
                        "maximum": 12,
                    },
                },
                "required": [
                    "kind",
                    "probability_semantics",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionQuality": {
                "title": "DecisionQuality",
                "description": "Quality and qualification facts, kept strictly separate from the prediction and from authority. `empirical_correctness_probability` stays null until a held-out task-specific calibration exists; `calibration_status` is `unvalidated_for_task` for every first-release evaluation.",
                "type": "object",
                "properties": {
                    "calibration_status": {
                        "type": "string",
                        "enum": [
                            "unvalidated_for_task",
                            "advisory_validated",
                            "qualified_for_named_use",
                            "expired",
                            "revoked",
                        ],
                        "description": "Bounded enumerated value.",
                    },
                    "empirical_correctness_probability": {
                        "type": "number",
                        "description": "Held-out task-specific estimate, or null while unsupported.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "input_complete": {
                        "type": "boolean",
                        "description": "Whether the loss-aware preflight admitted the context without any unapproved loss.",
                    },
                    "qualification_ref": {
                        "type": "string",
                        "description": "Opaque reference to the applicable qualification profile, or null.",
                        "maxLength": 128,
                    },
                },
                "required": [
                    "calibration_status",
                    "input_complete",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionRecord": {
                "title": "DecisionRecord",
                "description": "The durable record of one evaluation. Every terminal record identifies the evaluation, the effective context it ran under, the exact definition/subject/source revisions, provider and preparation identities, the typed prediction, the deterministic disposition and the execution facts. Abstention, cancellation and failure are first-class terminal states with their own reason codes.",
                "type": "object",
                "properties": {
                    "schema_version": {
                        "$ref": "#/$defs/decision__DecisionSchemaVersion",
                        "description": "DecisionSchemaVersion \u2014 The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
                    },
                    "evaluation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier \u2014 Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                    },
                    "status": {
                        "$ref": "#/$defs/decision__DecisionRecordStatus",
                        "description": "DecisionRecordStatus \u2014 Terminal and non-terminal lifecycle states of one evaluation record. Abstention and failure are normal product outcomes, not errors of the envelope.",
                    },
                    "mode": {
                        "$ref": "#/$defs/decision__DecisionExecutionMode",
                        "description": "DecisionExecutionMode \u2014 How the caller intends to use the result. `advisory` is the only mode in this release: the assessment is evidence for a human or an authorised executor, never an executed action. Later modes are separately qualified catalogue changes.",
                    },
                    "definition_ref": {
                        "$ref": "#/$defs/decision__DecisionDefinitionRef",
                        "description": "DecisionDefinitionRef \u2014 An immutable Decision Definition version. Definitions are immutable; a semantic change to question, rubric, options or recipe is a new version.",
                    },
                    "subject_refs": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/decision__DecisionSubjectRef",
                        },
                        "description": "DecisionSubjectRef \u2014 One subject the evaluation is about: an opaque identifier minted by the owning feature, and the revision the caller last observed. The runtime resolves the reference through the owner; the string itself carries no path or storage meaning.",
                    },
                    "prediction": {
                        "$ref": "#/$defs/decision__DecisionPrediction",
                        "description": "DecisionPrediction \u2014 One typed prediction with its full provider distribution. `kind` selects which fields are meaningful; boolean, choice and ordinal semantics are distinct and must not share a generic acceptance threshold. `probability_semantics` names what the numbers are; `provider_decimal_precision` records the provider's own rounding so boundary-uncertainty abstention is possible.",
                    },
                    "quality": {
                        "$ref": "#/$defs/decision__DecisionQuality",
                        "description": "DecisionQuality \u2014 Quality and qualification facts, kept strictly separate from the prediction and from authority. `empirical_correctness_probability` stays null until a held-out task-specific calibration exists; `calibration_status` is `unvalidated_for_task` for every first-release evaluation.",
                    },
                    "disposition": {
                        "$ref": "#/$defs/decision__DecisionDisposition",
                        "description": "DecisionDisposition \u2014 The deterministic policy result governing how this prediction may be used. `authorises_action` is false for every first-release evaluation; it can never be inferred from any probability, confidence or action-head field.",
                    },
                    "execution": {
                        "$ref": "#/$defs/decision__DecisionExecutionFacts",
                        "description": "DecisionExecutionFacts \u2014 Measured execution facts for the terminal attempt. `configured_compute_units` is reported separately by the provider; execution location and remote-processing flags are honest per-attempt facts, never marketing claims.",
                    },
                    "abstention_reasons": {
                        "type": "array",
                        "description": "Bounded abstention reason codes, present for abstained records.",
                        "items": {
                            "type": "string",
                            "minLength": 3,
                            "maxLength": 64,
                        },
                        "maxItems": 16,
                    },
                    "created_at": {
                        "type": "string",
                        "description": "When the evaluation was admitted.",
                        "minLength": 20,
                        "maxLength": 40,
                    },
                    "observed_at": {
                        "type": "string",
                        "description": "When the terminal record committed, if terminal.",
                    },
                },
                "required": [
                    "schema_version",
                    "evaluation_id",
                    "status",
                    "mode",
                    "definition_ref",
                    "subject_refs",
                    "quality",
                    "disposition",
                    "execution",
                    "created_at",
                ],
                "unevaluatedProperties": False,
            },
            "decision__DecisionRecordStatus": {
                "title": "DecisionRecordStatus",
                "description": "Terminal and non-terminal lifecycle states of one evaluation record. Abstention and failure are normal product outcomes, not errors of the envelope.",
                "type": "string",
                "enum": [
                    "pending",
                    "running",
                    "succeeded",
                    "abstained",
                    "failed",
                    "cancelled",
                ],
            },
            "decision__DecisionSchemaVersion": {
                "title": "DecisionSchemaVersion",
                "description": "The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
                "type": "string",
                "const": "decision.1",
            },
            "decision__DecisionSubjectRef": {
                "title": "DecisionSubjectRef",
                "description": "One subject the evaluation is about: an opaque identifier minted by the owning feature, and the revision the caller last observed. The runtime resolves the reference through the owner; the string itself carries no path or storage meaning.",
                "type": "object",
                "properties": {
                    "id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Opaque subject identifier, such as `document:847`.",
                    },
                    "revision": {
                        "type": "string",
                        "description": "The subject revision the caller last observed, as an opaque token.",
                        "minLength": 1,
                        "maxLength": 128,
                    },
                },
                "required": [
                    "id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionStatusInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionStatusInput",
        "description": "Input for `decision.status`. Passive; carries nothing.",
        "type": "object",
        "properties": {
            "include_profiles": {
                "type": "boolean",
                "description": "Whether the status projection includes per-profile installation state. Absent defaults to false; the projection stays passive either way.",
            },
        },
        "required": [],
        "unevaluatedProperties": False,
    },
    "https://contracts.omnivia.dev/application/v1/decision.schema.json#/$defs/DecisionStatusResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "DecisionStatusResult",
        "description": "Passive status projection for `decision.status`: engine availability on the selected host, processing state and the caller's applicable grants. Reading it never downloads, warms, starts Core or processes records.",
        "type": "object",
        "properties": {
            "schema_version": {
                "$ref": "#/$defs/decision__DecisionSchemaVersion",
                "description": "DecisionSchemaVersion \u2014 The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
            },
            "host_engine_available": {
                "type": "boolean",
                "description": "Whether any local provider can run on the selected Core host. False on unsupported hosts, truthfully, regardless of client hardware.",
            },
            "host_support_reason": {
                "type": "string",
                "description": "Bounded explanation when unavailable, such as an unsupported host class.",
                "maxLength": 256,
            },
            "enabled": {
                "type": "boolean",
                "description": "Whether Local Decisions processing is currently enabled.",
            },
            "installed_profiles": {
                "type": "integer",
                "minimum": 0,
                "description": "Structured payload value.",
            },
            "active_subscriptions": {
                "type": "integer",
                "minimum": 0,
                "description": "Structured payload value.",
            },
        },
        "required": [
            "schema_version",
            "host_engine_available",
            "enabled",
            "installed_profiles",
            "active_subscriptions",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "decision__DecisionSchemaVersion": {
                "title": "DecisionSchemaVersion",
                "description": "The payload schema version for every decision payload in this boundary. Independent of the application envelope and workspace format versions.",
                "type": "string",
                "const": "decision.1",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/engineering.schema.json#/$defs/EngineeringContextBuildInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EngineeringContextBuildInput",
        "description": "Input for `engineering.context.build`: builds one non-persisted engineering context pack against explicit repository snapshot targets. Workspace, principal, purpose and grants remain in the envelope. The request carries no free-form system prompt, arbitrary model instruction, raw SQL, server filesystem path, new authority field or synchronous summarisation-provider setting; historical diagnosis is an explicit separate request type or capability, never an automatic fallback.",
        "type": "object",
        "unevaluatedProperties": False,
        "properties": {
            "query": {
                "type": "string",
                "description": "The bounded retrieval intent for this build.",
                "minLength": 1,
                "maxLength": 512,
            },
            "targets": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/engineering__EngineeringSnapshotRef",
                },
                "description": "Explicit repository snapshot targets for this pack.",
                "minItems": 1,
            },
            "profile": {
                "type": "string",
                "description": "Retrieval profile: one of `investigate`, `implement`, `review` or `resume`. A retrieval template, not a permission or work instruction.",
                "minLength": 1,
                "maxLength": 64,
            },
            "topic_refs": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/engineering__EngineeringTopicRef",
                },
                "description": "Optional topics to centre the pack on.",
            },
            "checkpoint_refs": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/common__Identifier",
                },
                "description": "Optional authorised checkpoint identities whose working context may enter the pack.",
            },
            "budget": {
                "$ref": "#/$defs/engineering__EngineeringBudget",
                "description": "Optional caller-requested budgets; effective budgets are also bounded by the granted profile and server hard limits.",
            },
            "applicability_mode": {
                "$ref": "#/$defs/engineering__EngineeringApplicabilityMode",
                "description": "How applicability qualifies this pack. `diagnostic` (the default) is the pre-existing behaviour: every target statement is `not_evaluated`. `current_safe` requires every target to be a recorded snapshot inside its source stream's contiguous validated coverage, checked before any selection, or the build is refused with `dependency_unavailable` and the fixed message `applicability_pending` - never downgraded to `diagnostic`. Only records proven `matched` at every target enter the pack.",
            },
            "counting_mode": {
                "$ref": "#/$defs/engineering__EngineeringCountingMode",
                "description": "Optional explicit counting negotiation. Omission preserves the legacy engineering_context.v1 behavior.",
            },
            "tokenizer": {
                "$ref": "#/$defs/engineering__EngineeringTokenizerReference",
                "description": "Exact tokenizer requested by exact_tokens.v1. Forbidden for byte_only.v1.",
            },
        },
        "required": [
            "query",
            "targets",
            "profile",
        ],
        "allOf": [
            {
                "if": {
                    "properties": {
                        "counting_mode": {
                            "const": "byte_only.v1",
                        },
                    },
                    "required": [
                        "counting_mode",
                    ],
                },
                "then": {
                    "required": [
                        "budget",
                    ],
                    "not": {
                        "required": [
                            "tokenizer",
                        ],
                    },
                    "properties": {
                        "budget": {
                            "required": [
                                "model_bytes",
                            ],
                            "not": {
                                "required": [
                                    "model_tokens",
                                ],
                            },
                        },
                    },
                },
            },
            {
                "if": {
                    "properties": {
                        "counting_mode": {
                            "const": "exact_tokens.v1",
                        },
                    },
                    "required": [
                        "counting_mode",
                    ],
                },
                "then": {
                    "required": [
                        "budget",
                        "tokenizer",
                    ],
                    "properties": {
                        "budget": {
                            "required": [
                                "model_tokens",
                                "model_bytes",
                            ],
                        },
                    },
                },
            },
            {
                "if": {
                    "not": {
                        "required": [
                            "counting_mode",
                        ],
                    },
                },
                "then": {
                    "not": {
                        "required": [
                            "tokenizer",
                        ],
                    },
                },
            },
        ],
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "engineering__EngineeringApplicabilityMode": {
                "title": "EngineeringApplicabilityMode",
                "description": "The closed applicability mode of an engineering read: `diagnostic` (the default, conservative and never a safety claim) or `current_safe` (only proven `matched` records at fully covered, explicitly requested targets). Any other value is refused; there is no automatic downgrade from `current_safe`.",
                "type": "string",
                "enum": [
                    "diagnostic",
                    "current_safe",
                ],
            },
            "engineering__EngineeringBudget": {
                "title": "EngineeringBudget",
                "description": "Caller-requested bounded budgets for one engineering context build. Exact-token mode applies byte and token limits simultaneously, never converting one into the other; byte-only mode omits the token limit entirely. Effective budgets are the minimum of the request, the server-owned profile and server hard limits; zero, negative, non-finite, oversized or inconsistent values are rejected.",
                "x-omnivia-typescript-v2-view": {
                    "omit": [
                        "model_tokens",
                    ],
                },
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "model_tokens": {
                        "type": "integer",
                        "description": "Maximum model-facing tokens for the complete rendering; the proposed default is 4000 and the hard ceiling 16000.",
                        "minimum": 1,
                        "maximum": 16000,
                    },
                    "model_bytes": {
                        "type": "integer",
                        "description": "Maximum model-facing UTF-8 bytes for the complete rendering; the proposed default is 16384 and the hard ceiling 65536.",
                        "minimum": 1,
                        "maximum": 65536,
                    },
                    "hydrations": {
                        "type": "integer",
                        "description": "Maximum full source hydrations for the build; the proposed default is 8 and the hard ceiling 32.",
                        "minimum": 1,
                        "maximum": 32,
                    },
                    "evidence_bytes": {
                        "type": "integer",
                        "description": "Maximum total evidence bytes read for the build; the proposed default is 262144 and the hard ceiling 1048576.",
                        "minimum": 1,
                        "maximum": 1048576,
                    },
                    "authorized_candidates": {
                        "type": "integer",
                        "description": "Maximum authorized preview candidates examined for the build; the proposed default is 2000 and the hard ceiling 10000.",
                        "minimum": 1,
                        "maximum": 10000,
                    },
                },
                "required": [],
            },
            "engineering__EngineeringCountingMode": {
                "title": "EngineeringCountingMode",
                "description": "Closed, versioned counting contract for an engineering context build. `byte_only.v1` negotiates exact UTF-8 byte accounting without a token estimate. `exact_tokens.v1` requires an exact named tokenizer; a service that has not installed it refuses the request rather than estimating.",
                "type": "string",
                "enum": [
                    "byte_only.v1",
                    "exact_tokens.v1",
                ],
            },
            "engineering__EngineeringSnapshotRef": {
                "title": "EngineeringSnapshotRef",
                "description": "A reference to one immutable captured source state within a registered repository. A working-tree snapshot is never asserted to be its base commit, and a branch label is advisory provenance only: it is never a unique identity or an applicability proof.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "snapshot_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identity of the immutable snapshot capture.",
                    },
                    "repository_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Stable logical repository identity, when known to the caller; the server resolves and validates it against registered bindings.",
                    },
                    "snapshot_kind": {
                        "type": "string",
                        "description": "Open, bounded code naming how the snapshot was captured, such as `git_commit`, `working_tree` or `source_archive`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "branch_label": {
                        "type": "string",
                        "description": "Advisory display/provenance label; never identity and never applicability authority.",
                        "maxLength": 256,
                    },
                },
                "required": [
                    "snapshot_id",
                ],
            },
            "engineering__EngineeringTokenizerReference": {
                "title": "EngineeringTokenizerReference",
                "description": "Exact tokenizer identity and version requested for model-token counting. The pair is replay input, never a model-family guess or permission to download a tokenizer.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "tokenizer_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Exact tokenizer identity.",
                    },
                    "tokenizer_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Exact tokenizer version.",
                    },
                },
                "required": [
                    "tokenizer_id",
                    "tokenizer_version",
                ],
            },
            "engineering__EngineeringTopicRef": {
                "title": "EngineeringTopicRef",
                "description": "A reference to the evolving question or decision an observation belongs to: either an existing topic entity identity or a proposed namespaced topic key scoped by workspace, project/repository domain and sensitivity boundary. Equal keys in different scopes do not merge.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "An existing governed record or semantic entity serving as the topic.",
                    },
                    "proposed_key": {
                        "type": "string",
                        "description": "A proposed namespaced topic key, such as `authentication.session-restoration`. A proposal, never an asserted merge.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                },
                "required": [],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/engineering.schema.json#/$defs/EngineeringContextBuildResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EngineeringContextBuildResult",
        "description": "Result of `engineering.context.build`. Nothing is persisted: the pack is regenerated or fails with an explicit replay-inputs error, never silently reissued from absent projections.",
        "x-omnivia-typescript-v2-view": {},
        "type": "object",
        "unevaluatedProperties": False,
        "properties": {
            "pack": {
                "$ref": "#/$defs/engineering__EngineeringContextPack",
                "description": "The built pack. Non-persisted; regeneration requires its recorded replay inputs.",
            },
        },
        "required": [
            "pack",
        ],
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "engineering__EngineeringApplicabilityStatus": {
                "title": "EngineeringApplicabilityStatus",
                "description": "Open, bounded code naming target-specific applicability of a record version at one snapshot, such as `matched`, `potentially_stale`, `invalid`, `unknown` or `not_evaluated`. This dimension is independent of governance state: an accepted record can remain historically accepted while being unsafe to use at a new snapshot.",
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
            },
            "engineering__EngineeringBudget": {
                "title": "EngineeringBudget",
                "description": "Caller-requested bounded budgets for one engineering context build. Exact-token mode applies byte and token limits simultaneously, never converting one into the other; byte-only mode omits the token limit entirely. Effective budgets are the minimum of the request, the server-owned profile and server hard limits; zero, negative, non-finite, oversized or inconsistent values are rejected.",
                "x-omnivia-typescript-v2-view": {
                    "omit": [
                        "model_tokens",
                    ],
                },
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "model_tokens": {
                        "type": "integer",
                        "description": "Maximum model-facing tokens for the complete rendering; the proposed default is 4000 and the hard ceiling 16000.",
                        "minimum": 1,
                        "maximum": 16000,
                    },
                    "model_bytes": {
                        "type": "integer",
                        "description": "Maximum model-facing UTF-8 bytes for the complete rendering; the proposed default is 16384 and the hard ceiling 65536.",
                        "minimum": 1,
                        "maximum": 65536,
                    },
                    "hydrations": {
                        "type": "integer",
                        "description": "Maximum full source hydrations for the build; the proposed default is 8 and the hard ceiling 32.",
                        "minimum": 1,
                        "maximum": 32,
                    },
                    "evidence_bytes": {
                        "type": "integer",
                        "description": "Maximum total evidence bytes read for the build; the proposed default is 262144 and the hard ceiling 1048576.",
                        "minimum": 1,
                        "maximum": 1048576,
                    },
                    "authorized_candidates": {
                        "type": "integer",
                        "description": "Maximum authorized preview candidates examined for the build; the proposed default is 2000 and the hard ceiling 10000.",
                        "minimum": 1,
                        "maximum": 10000,
                    },
                },
                "required": [],
            },
            "engineering__EngineeringBudgetOutcome": {
                "title": "EngineeringBudgetOutcome",
                "description": "The budget as requested, as effectively applied, and as actually consumed by this build. Actual source-read bytes and hydration counts are reported, so a pack cannot exceed its caps invisibly.",
                "x-omnivia-typescript-v2-view": {
                    "legacy_required": [
                        "rendered_tokens",
                    ],
                    "omit": [
                        "rendered_tokens",
                    ],
                },
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "requested": {
                        "$ref": "#/$defs/engineering__EngineeringBudget",
                        "description": "What the caller requested, when the caller stated a budget.",
                    },
                    "effective": {
                        "$ref": "#/$defs/engineering__EngineeringBudget",
                        "description": "The minimum of request, granted profile and server hard limits actually applied.",
                    },
                    "rendered_tokens": {
                        "type": "integer",
                        "description": "Tokens actually rendered model-facing.",
                        "x-omnivia-python-init-required": True,
                        "minimum": 0,
                    },
                    "rendered_bytes": {
                        "type": "integer",
                        "description": "UTF-8 bytes actually rendered model-facing.",
                        "minimum": 1,
                    },
                    "source_bytes_read": {
                        "type": "integer",
                        "description": "Total evidence bytes actually read during the build.",
                        "minimum": 0,
                    },
                    "hydrations": {
                        "type": "integer",
                        "description": "Full source hydrations actually performed.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "effective",
                    "rendered_bytes",
                    "source_bytes_read",
                    "hydrations",
                ],
            },
            "engineering__EngineeringCitation": {
                "title": "EngineeringCitation",
                "description": "One deterministic internal citation inside a pack: a resolvable reference to the exact record version and/or evidence the cited content came from. Citation ids are internal references, not self-referential pack URLs, and following one always requires fresh authorisation.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "citation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Deterministic citation identity within this pack.",
                    },
                    "record_ref": {
                        "$ref": "#/$defs/engineering__EngineeringRecordVersionRef",
                        "description": "The exact record version cited, when the citation names a record.",
                    },
                    "evidence_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The immutable evidence identity cited, when the citation names evidence.",
                    },
                },
                "required": [
                    "citation_id",
                ],
            },
            "engineering__EngineeringConflictNotice": {
                "title": "EngineeringConflictNotice",
                "description": "A notice that two or more eligible, visible assertions materially conflict. The group is atomic: the pack never silently chooses the most recent or most repeated claim as truth. When the conflicting conclusions cannot fit, the notice stands alone and the unsafe conclusion is omitted.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "records": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/engineering__EngineeringRecordVersionRef",
                        },
                        "description": "The conflicting record versions, all visible to this caller.",
                        "minItems": 2,
                    },
                    "status": {
                        "type": "string",
                        "description": "Open, bounded code naming the conflict state, such as `unresolved`, `resolved` or `scoped_difference`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "note": {
                        "type": "string",
                        "description": "Bounded explanatory note permitted for this caller.",
                        "maxLength": 1000,
                    },
                },
                "required": [
                    "records",
                    "status",
                ],
            },
            "engineering__EngineeringContextPack": {
                "title": "EngineeringContextPack",
                "description": "A non-persisted deterministic engineering context view built from a pinned BuildContext and the authorised frontier. Legacy `engineering_context.v1` retains the pinned pattern-token count. Negotiated `engineering_context.v2` carries exact UTF-8 byte accounting and no token estimate. `pack_id` equals the canonical artifact checksum computed after removing exactly the root `pack_id` and the nested reproducibility artifact checksum. A checksum is not a bearer token: following any citation requires fresh authorisation, and a previously generated pack may no longer be deliverable after revocation even when its bytes are reproducible.",
                "x-omnivia-typescript-v2-view": {
                    "const": {
                        "format_version": "engineering_context.v2",
                    },
                },
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "format_version": {
                        "type": "string",
                        "enum": [
                            "engineering_context.v1",
                            "engineering_context.v2",
                        ],
                        "description": "The engineering pack representation format. This representation is never decoded as a legacy application-v1 ContextPackBuildResult.",
                    },
                    "pack_id": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "The pack's content identity: SHA-256 of the canonical result after removing exactly root `pack_id` and nested `reproducibility.artifact_checksum`.",
                    },
                    "normalized_request": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "The normalized build request the pack answers.",
                    },
                    "targets": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/engineering__EngineeringSnapshotRef",
                        },
                        "description": "The exact snapshots this pack is about.",
                    },
                    "profile": {
                        "type": "string",
                        "description": "The retrieval profile used, such as `investigate`, `implement`, `review` or `resume`. A retrieval template, not a permission or work instruction.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "sections": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/engineering__EngineeringPackSection",
                        },
                        "description": "The pack's sections, each under exactly one knowledge partition.",
                    },
                    "citations": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/engineering__EngineeringCitation",
                        },
                        "description": "The pack's citation registry.",
                    },
                    "conflicts": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/engineering__EngineeringConflictNotice",
                        },
                        "description": "Mandatory conflict notices; reserved before optional content is selected.",
                    },
                    "uncertainties": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": 1000,
                        },
                        "description": "Mandatory uncertainty notices, reserved before optional content is selected.",
                    },
                    "omissions": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/engineering__EngineeringOmission",
                        },
                        "description": "What was omitted and why, without exposing inaccessible identities.",
                    },
                    "rendering": {
                        "$ref": "#/$defs/engineering__EngineeringRendering",
                        "description": "The complete model-facing rendering and its exact counts.",
                    },
                    "budget": {
                        "$ref": "#/$defs/engineering__EngineeringBudgetOutcome",
                        "description": "Requested, effective and actually consumed budgets.",
                    },
                    "applicability": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/engineering__EngineeringTargetApplicability",
                        },
                        "description": "Per-target applicability, evaluated at the pinned BuildContext.",
                    },
                    "authorization_context": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "The authorisation facts (epochs, policy digests) this pack was built under. Historical authorisation is not permission to disclose today.",
                    },
                    "reproducibility": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Evaluation time, source/record versions, projection versions and watermarks, renderer/tokenizer versions, ranking profile, frontier checksum, policy/ACL epoch and resolver version, plus the artifact canonicalisation and checksum. Replay requires all of these inputs; missing inputs mean a new build gets a new identity.",
                    },
                    "fresh_authorization_required": {
                        "type": "boolean",
                        "const": True,
                        "description": "Always true: consuming this pack always requires a fresh authorisation check.",
                    },
                },
                "required": [
                    "format_version",
                    "pack_id",
                    "normalized_request",
                    "targets",
                    "profile",
                    "sections",
                    "citations",
                    "conflicts",
                    "uncertainties",
                    "omissions",
                    "rendering",
                    "budget",
                    "applicability",
                    "authorization_context",
                    "reproducibility",
                    "fresh_authorization_required",
                ],
                "allOf": [
                    {
                        "if": {
                            "properties": {
                                "format_version": {
                                    "const": "engineering_context.v1",
                                },
                            },
                            "required": [
                                "format_version",
                            ],
                        },
                        "then": {
                            "properties": {
                                "rendering": {
                                    "required": [
                                        "token_count",
                                    ],
                                },
                                "budget": {
                                    "required": [
                                        "rendered_tokens",
                                    ],
                                    "properties": {
                                        "effective": {
                                            "required": [
                                                "model_tokens",
                                            ],
                                        },
                                    },
                                },
                                "normalized_request": {
                                    "not": {
                                        "required": [
                                            "counting_mode",
                                        ],
                                    },
                                },
                                "reproducibility": {
                                    "not": {
                                        "required": [
                                            "counting_mode",
                                        ],
                                    },
                                },
                            },
                        },
                    },
                    {
                        "if": {
                            "properties": {
                                "format_version": {
                                    "const": "engineering_context.v2",
                                },
                            },
                            "required": [
                                "format_version",
                            ],
                        },
                        "then": {
                            "properties": {
                                "rendering": {
                                    "not": {
                                        "required": [
                                            "token_count",
                                        ],
                                    },
                                },
                                "budget": {
                                    "not": {
                                        "required": [
                                            "rendered_tokens",
                                        ],
                                    },
                                    "properties": {
                                        "requested": {
                                            "not": {
                                                "required": [
                                                    "model_tokens",
                                                ],
                                            },
                                        },
                                        "effective": {
                                            "not": {
                                                "required": [
                                                    "model_tokens",
                                                ],
                                            },
                                        },
                                    },
                                },
                                "normalized_request": {
                                    "properties": {
                                        "counting_mode": {
                                            "const": "byte_only.v1",
                                        },
                                    },
                                    "required": [
                                        "counting_mode",
                                    ],
                                    "allOf": [
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer_id",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer_version",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer_note",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "token_count",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "model_tokens",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "rendered_tokens",
                                                ],
                                            },
                                        },
                                    ],
                                },
                                "reproducibility": {
                                    "properties": {
                                        "counting_mode": {
                                            "const": "byte_only.v1",
                                        },
                                    },
                                    "required": [
                                        "counting_mode",
                                    ],
                                    "allOf": [
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer_id",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer_version",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "tokenizer_note",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "token_count",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "model_tokens",
                                                ],
                                            },
                                        },
                                        {
                                            "not": {
                                                "required": [
                                                    "rendered_tokens",
                                                ],
                                            },
                                        },
                                    ],
                                },
                            },
                        },
                    },
                ],
            },
            "engineering__EngineeringOmission": {
                "title": "EngineeringOmission",
                "description": "One bounded statement that content was omitted from a view and why. An omission must not identify an inaccessible record: `field` names the omitted position in this view, never a hidden object's identity or title.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "field": {
                        "type": "string",
                        "description": "The position in this view whose content was omitted, such as a section id or a named payload region.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "reason": {
                        "type": "string",
                        "description": "Open, bounded code naming why content was omitted, such as `redacted`, `inaccessible`, `budget` or `not_applicable`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                },
                "required": [
                    "field",
                    "reason",
                ],
            },
            "engineering__EngineeringPackSection": {
                "title": "EngineeringPackSection",
                "description": "One section of an engineering context pack, carrying its exact content, its citations, and one explicit knowledge partition. The partition is the integrity contract: candidate assertions never appear under `accepted_knowledge`, and working context is never an instruction or grant.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "section_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Unique section identity within this pack.",
                    },
                    "kind": {
                        "type": "string",
                        "description": "Open, bounded code naming the section's rendering kind, such as `decision_summary`, `evidence_excerpt` or `working_context`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "partition": {
                        "type": "string",
                        "description": "Open, bounded code naming the knowledge partition, exactly one of `accepted_knowledge`, `source_evidence`, `candidate_findings`, `working_context` or `history`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "content": {
                        "type": "string",
                        "description": "The section's exact content as it enters the model-facing rendering.",
                        "minLength": 1,
                    },
                    "citation_ids": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "description": "Citations resolving this section's claims; a substantive section has at least one.",
                    },
                },
                "required": [
                    "section_id",
                    "kind",
                    "partition",
                    "content",
                    "citation_ids",
                ],
            },
            "engineering__EngineeringRecordVersionRef": {
                "title": "EngineeringRecordVersionRef",
                "description": "An exact governed record version: record identity plus exact version. Every engineering relationship, review, priority and citation names endpoints at this granularity; selecting a latest timestamp is never canonical resolution.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Governed record identity.",
                    },
                    "version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Exact record version identity.",
                    },
                    "content_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "Optional content checksum of the referenced version, when the caller already holds it.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                ],
            },
            "engineering__EngineeringRendering": {
                "title": "EngineeringRendering",
                "description": "The complete model-facing rendering of a pack: one canonical UTF-8 string containing section labels, content, authority/applicability warnings and compact citations. Legacy v1 reports the pinned pattern-token count and exact UTF-8 byte count; byte-only v2 reports only the exact UTF-8 byte count. Headers, citation labels, warnings and separators are part of the measured string; transport metadata that is not sent lives elsewhere.",
                "x-omnivia-typescript-v2-view": {
                    "legacy_required": [
                        "token_count",
                    ],
                    "omit": [
                        "token_count",
                    ],
                },
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "The exact model-facing UTF-8 text.",
                    },
                    "renderer_version": {
                        "type": "string",
                        "description": "Version of the renderer that produced this text.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "token_count": {
                        "type": "integer",
                        "description": "Exact token count of `text` under the pinned supported tokenizer.",
                        "x-omnivia-python-init-required": True,
                        "minimum": 0,
                    },
                    "byte_count": {
                        "type": "integer",
                        "description": "Exact UTF-8 byte count of `text`.",
                        "minimum": 1,
                    },
                },
                "required": [
                    "text",
                    "renderer_version",
                    "byte_count",
                ],
            },
            "engineering__EngineeringSnapshotRef": {
                "title": "EngineeringSnapshotRef",
                "description": "A reference to one immutable captured source state within a registered repository. A working-tree snapshot is never asserted to be its base commit, and a branch label is advisory provenance only: it is never a unique identity or an applicability proof.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "snapshot_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identity of the immutable snapshot capture.",
                    },
                    "repository_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Stable logical repository identity, when known to the caller; the server resolves and validates it against registered bindings.",
                    },
                    "snapshot_kind": {
                        "type": "string",
                        "description": "Open, bounded code naming how the snapshot was captured, such as `git_commit`, `working_tree` or `source_archive`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "branch_label": {
                        "type": "string",
                        "description": "Advisory display/provenance label; never identity and never applicability authority.",
                        "maxLength": 256,
                    },
                },
                "required": [
                    "snapshot_id",
                ],
            },
            "engineering__EngineeringTargetApplicability": {
                "title": "EngineeringTargetApplicability",
                "description": "One target snapshot's applicability statement inside a pack, so a consumer can see which target each applicability claim belongs to.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "snapshot": {
                        "$ref": "#/$defs/engineering__EngineeringSnapshotRef",
                        "description": "The target snapshot this statement is about.",
                    },
                    "status": {
                        "$ref": "#/$defs/engineering__EngineeringApplicabilityStatus",
                        "description": "Applicability of the pack's records at this target, evaluated at the pinned BuildContext.",
                    },
                },
                "required": [
                    "snapshot",
                    "status",
                ],
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/engineering.schema.json#/$defs/EngineeringExpandInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EngineeringExpandInput",
        "description": "Input for `engineering.expand`: bounded expansion from one authorised anchor into surrounding history, relations and evidence references. Expansion obeys its own depth, node and edge budgets, and never traverses through a hidden node to reveal another relationship.",
        "type": "object",
        "unevaluatedProperties": False,
        "properties": {
            "anchor": {
                "$ref": "#/$defs/engineering__EngineeringRecordVersionRef",
                "description": "The exact authorised record version to expand from.",
            },
            "depth": {
                "type": "integer",
                "description": "Expansion depth; the service default is 1 and the hard engineering cap 3.",
                "minimum": 1,
                "maximum": 3,
            },
            "node_limit": {
                "type": "integer",
                "description": "Maximum nodes returned; the service default is 30 and the hard engineering cap 200.",
                "minimum": 1,
                "maximum": 200,
            },
            "edge_limit": {
                "type": "integer",
                "description": "Maximum edges returned; the service default is 60 and the hard engineering cap 400.",
                "minimum": 1,
                "maximum": 400,
            },
        },
        "required": [
            "anchor",
        ],
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "engineering__EngineeringRecordVersionRef": {
                "title": "EngineeringRecordVersionRef",
                "description": "An exact governed record version: record identity plus exact version. Every engineering relationship, review, priority and citation names endpoints at this granularity; selecting a latest timestamp is never canonical resolution.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Governed record identity.",
                    },
                    "version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Exact record version identity.",
                    },
                    "content_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "Optional content checksum of the referenced version, when the caller already holds it.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                ],
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/engineering.schema.json#/$defs/EngineeringExpandResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EngineeringExpandResult",
        "description": "Result of `engineering.expand`: bounded nodes and filtered edges around the anchor, with explicit truncation and coverage.",
        "type": "object",
        "unevaluatedProperties": False,
        "properties": {
            "nodes": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/engineering__EngineeringRecordVersionRef",
                },
                "description": "Exact record versions reached, including the anchor.",
            },
            "edges": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/engineering__EngineeringRelationEdge",
                },
                "description": "Relationship candidates whose endpoints are both visible to this caller.",
            },
            "truncated": {
                "type": "boolean",
                "description": "Whether expansion stopped at a budget rather than exhausting the neighbourhood.",
            },
            "coverage": {
                "$ref": "#/$defs/engineering__EngineeringCoverage",
                "description": "Projection and applicability coverage qualifying this expansion.",
            },
        },
        "required": [
            "nodes",
            "edges",
            "truncated",
            "coverage",
        ],
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "engineering__EngineeringCoverage": {
                "title": "EngineeringCoverage",
                "description": "What the serving projections and the applicability barrier actually cover for this response. `projection` names serving-index coverage; `applicability` names whether target freshness work has caught up with the registered source head. Neither is a guarantee of global completeness.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "projection": {
                        "type": "string",
                        "description": "Open, bounded code naming projection coverage, such as `current`, `lagging`, `unavailable` or `incomplete`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "applicability": {
                        "type": "string",
                        "description": "Open, bounded code naming applicability-coverage state, such as `current`, `pending` or `unavailable`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                },
                "required": [
                    "projection",
                    "applicability",
                ],
            },
            "engineering__EngineeringRecordVersionRef": {
                "title": "EngineeringRecordVersionRef",
                "description": "An exact governed record version: record identity plus exact version. Every engineering relationship, review, priority and citation names endpoints at this granularity; selecting a latest timestamp is never canonical resolution.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Governed record identity.",
                    },
                    "version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Exact record version identity.",
                    },
                    "content_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "Optional content checksum of the referenced version, when the caller already holds it.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                ],
            },
            "engineering__EngineeringRelationEdge": {
                "title": "EngineeringRelationEdge",
                "description": "One relationship candidate between two exact record versions. Relation vocabulary is open (`related`, `compatible`, `scoped_difference`, `conflicts_with`, `supersedes`, `not_conflict`); state is independent (`pending`, `assessed`, `accepted`, `rejected`, `obsolete`). A pending or rejected edge is visible as a candidate, never as governed truth, and a `not_conflict` verdict is not evidence that either endpoint is correct.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "from_record": {
                        "$ref": "#/$defs/engineering__EngineeringRecordVersionRef",
                        "description": "The edge's source record version.",
                    },
                    "to_record": {
                        "$ref": "#/$defs/engineering__EngineeringRecordVersionRef",
                        "description": "The edge's target record version.",
                    },
                    "relation": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                        "description": "The proposed relation vocabulary code.",
                    },
                    "status": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 32,
                        "description": "The relation's independent state code.",
                    },
                },
                "required": [
                    "from_record",
                    "to_record",
                    "relation",
                    "status",
                ],
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/engineering.schema.json#/$defs/EngineeringSearchInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EngineeringSearchInput",
        "description": "Input for `engineering.search`: bounded preview retrieval over the authorised engineering frontier. The view defaults to `accepted`; every other view is an explicit opt-in behind its capability. The repository target, when given, scopes retrieval to one registered snapshot. Authorisation, projection freshness and applicability eligibility are applied before scoring; a bounded response never presents a truncated pre-authorisation top-k as complete.",
        "type": "object",
        "unevaluatedProperties": False,
        "properties": {
            "query": {
                "type": "string",
                "description": "The bounded retrieval query.",
                "minLength": 1,
                "maxLength": 512,
            },
            "view": {
                "$ref": "#/$defs/engineering__EngineeringSearchView",
                "description": "Which knowledge partition to read; defaults to `accepted`.",
            },
            "repository_target": {
                "$ref": "#/$defs/engineering__EngineeringSnapshotRef",
                "description": "Optional registered snapshot the search is scoped to.",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum previews to return; the service default is 20 and the hard maximum 100.",
                "minimum": 1,
                "maximum": 100,
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Opaque continuation position. A changed authority epoch, projection snapshot or bound scope invalidates the token with an explicit restart response.",
            },
            "applicability_mode": {
                "$ref": "#/$defs/engineering__EngineeringApplicabilityMode",
                "description": "How applicability qualifies this read. `diagnostic` (the default) is the pre-existing behaviour: previews carry conservative, never-certified applicability. `current_safe` requires `repository_target`: the target must be a recorded snapshot inside its source stream's contiguous validated coverage, checked before any ranking, or the read is refused with `dependency_unavailable` and the fixed message `applicability_pending` - never downgraded to `diagnostic`. Only records whose whole-file dependencies are proven `matched` at that target are returned.",
            },
        },
        "required": [
            "query",
        ],
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "engineering__EngineeringApplicabilityMode": {
                "title": "EngineeringApplicabilityMode",
                "description": "The closed applicability mode of an engineering read: `diagnostic` (the default, conservative and never a safety claim) or `current_safe` (only proven `matched` records at fully covered, explicitly requested targets). Any other value is refused; there is no automatic downgrade from `current_safe`.",
                "type": "string",
                "enum": [
                    "diagnostic",
                    "current_safe",
                ],
            },
            "engineering__EngineeringSearchView": {
                "title": "EngineeringSearchView",
                "description": "Open, bounded code naming which knowledge partition a search reads, such as `accepted` (the default), `candidates`, `working_context` or `history`. Other views are explicit opt-ins behind their capabilities; a multi-view response partitions results rather than interleaving them without labels.",
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
            },
            "engineering__EngineeringSnapshotRef": {
                "title": "EngineeringSnapshotRef",
                "description": "A reference to one immutable captured source state within a registered repository. A working-tree snapshot is never asserted to be its base commit, and a branch label is advisory provenance only: it is never a unique identity or an applicability proof.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "snapshot_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identity of the immutable snapshot capture.",
                    },
                    "repository_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Stable logical repository identity, when known to the caller; the server resolves and validates it against registered bindings.",
                    },
                    "snapshot_kind": {
                        "type": "string",
                        "description": "Open, bounded code naming how the snapshot was captured, such as `git_commit`, `working_tree` or `source_archive`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "branch_label": {
                        "type": "string",
                        "description": "Advisory display/provenance label; never identity and never applicability authority.",
                        "maxLength": 256,
                    },
                },
                "required": [
                    "snapshot_id",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/engineering.schema.json#/$defs/EngineeringSearchResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EngineeringSearchResult",
        "description": "Result of `engineering.search`: one page of bounded previews plus the coverage facts that qualify them.",
        "type": "object",
        "unevaluatedProperties": False,
        "properties": {
            "previews": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/engineering__EngineeringPreview",
                },
                "description": "The authorised previews on this page.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "The pagination position this read reached; `{}` means the read is exhausted.",
            },
            "coverage": {
                "$ref": "#/$defs/engineering__EngineeringCoverage",
                "description": "Projection and applicability coverage qualifying this page.",
            },
        },
        "required": [
            "previews",
            "page",
            "coverage",
        ],
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "engineering__EngineeringApplicabilityStatus": {
                "title": "EngineeringApplicabilityStatus",
                "description": "Open, bounded code naming target-specific applicability of a record version at one snapshot, such as `matched`, `potentially_stale`, `invalid`, `unknown` or `not_evaluated`. This dimension is independent of governance state: an accepted record can remain historically accepted while being unsafe to use at a new snapshot.",
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
            },
            "engineering__EngineeringCoverage": {
                "title": "EngineeringCoverage",
                "description": "What the serving projections and the applicability barrier actually cover for this response. `projection` names serving-index coverage; `applicability` names whether target freshness work has caught up with the registered source head. Neither is a guarantee of global completeness.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "projection": {
                        "type": "string",
                        "description": "Open, bounded code naming projection coverage, such as `current`, `lagging`, `unavailable` or `incomplete`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                    "applicability": {
                        "type": "string",
                        "description": "Open, bounded code naming applicability-coverage state, such as `current`, `pending` or `unavailable`.",
                        "minLength": 1,
                        "maxLength": 64,
                    },
                },
                "required": [
                    "projection",
                    "applicability",
                ],
            },
            "engineering__EngineeringObservationKind": {
                "title": "EngineeringObservationKind",
                "description": "Open, bounded code naming what an engineering observation claims to be, such as `finding`, `decision`, `constraint`, `convention`, `bugfix`, `failed_approach`, `hypothesis`, `risk` or `validation_result`. A hypothesis is never eligible for accepted-facts selection.",
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
            },
            "engineering__EngineeringPreview": {
                "title": "EngineeringPreview",
                "description": "One bounded preview in an engineering search result: exact record/evidence identity, a truncated bounded preview, and the server-owned authority/applicability facts a caller needs before expanding. Carries no full content, no raw local paths, and never identity-bearing fields for inaccessible objects.",
                "type": "object",
                "unevaluatedProperties": False,
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Governed record identity of the previewed version.",
                    },
                    "version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Exact record version identity.",
                    },
                    "content_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "Content checksum of the exact record version, when exposed to this caller.",
                    },
                    "title": {
                        "type": "string",
                        "description": "The record's bounded title.",
                        "minLength": 1,
                        "maxLength": 200,
                    },
                    "preview": {
                        "type": "string",
                        "description": "Bounded preview text; never the full body.",
                        "minLength": 1,
                        "maxLength": 480,
                    },
                    "truncated": {
                        "type": "boolean",
                        "description": "Whether the preview text was cut before the record's natural end.",
                    },
                    "observation_kind": {
                        "$ref": "#/$defs/engineering__EngineeringObservationKind",
                        "description": "The observation kind, when the record is an engineering observation.",
                    },
                    "governance_state": {
                        "type": "string",
                        "description": "Server-owned governance state of this exact version, such as `proposed`, `accepted`, `contested` or `superseded`.",
                        "minLength": 1,
                        "maxLength": 32,
                    },
                    "assertion_basis": {
                        "type": "string",
                        "description": "Open, bounded code naming what the claim rests on, such as `observed`, `derived`, `reported` or `hypothesis`.",
                        "minLength": 1,
                        "maxLength": 32,
                    },
                    "topic_key": {
                        "type": "string",
                        "description": "The scoped topic key, when the record belongs to a topic.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "repository_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Repository the record's applicability claims, when any.",
                    },
                    "snapshot_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Snapshot the record's applicability claims, when any.",
                    },
                    "applicability": {
                        "$ref": "#/$defs/engineering__EngineeringApplicabilityStatus",
                        "description": "Target-specific applicability of this version, or `not_evaluated` when no target was in scope.",
                    },
                    "review_due": {
                        "type": "boolean",
                        "description": "Whether the version's review schedule marks it due. A due flag is not proof of falsity.",
                    },
                    "evidence_available": {
                        "type": "boolean",
                        "description": "Whether the record's evidence is available to this caller under current authorisation.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                    "title",
                    "preview",
                    "truncated",
                    "governance_state",
                    "applicability",
                    "evidence_available",
                ],
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/evidence.schema.json#/$defs/EvidenceCaptureInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EvidenceCaptureInput",
        "description": "Input for `evidence.capture`: one caller-supplied UTF-8 text or Markdown artifact to record synchronously as immutable L0 evidence in the selected workspace, for small direct submissions such as notes, excerpts, and model-visible source material. Workspace-scoped: the workspace is the request envelope's selected workspace; this payload never carries a second, independent workspace identifier, nor any path, URL, credential, principal, grant, parser, layer, governance, or storage option. Carries exactly one of `text`/`content_base64`; enforcing that exclusivity, the strict base64/UTF-8 decode, and the decoded-byte bound is a semantic-validation concern, not a wire-shape one.",
        "type": "object",
        "properties": {
            "source_native_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "Caller-chosen opaque identifier of this submission within the existing source-identity domain.",
            },
            "media_type": {
                "$ref": "#/$defs/evidence__MediaType",
                "description": "Media type of the submitted content. Restricted to `text/plain` or `text/markdown`; parameters such as `charset=` are forbidden.",
                "enum": [
                    "text/markdown",
                    "text/plain",
                ],
            },
            "text": {
                "type": "string",
                "description": "UTF-8 text form of the content. Exactly one of `text`/`content_base64` is required.",
            },
            "content_base64": {
                "type": "string",
                "description": "Strict RFC 4648 base64 of UTF-8 bytes. Exactly one of `text`/`content_base64` is required.",
            },
            "source_version": {
                "$ref": "#/$defs/common__Identifier",
                "description": "Optional provenance claim in the existing identifier domain. Does not permit overwrite or create a second identity version.",
            },
            "event_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "Optional canonical event-time claim. When `observed_at` is also present, `event_at` must not be later -- a semantic-validation concern, not a wire-shape one.",
            },
            "observed_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "Optional canonical observation-time claim.",
            },
        },
        "required": [
            "source_native_id",
            "media_type",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "evidence__MediaType": {
                "title": "MediaType",
                "description": "An IANA-style `type/subtype` media type string, such as `text/plain` or `application/json`.",
                "type": "string",
                "minLength": 3,
                "maxLength": 255,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/evidence.schema.json#/$defs/EvidenceCaptureResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EvidenceCaptureResult",
        "description": "Result of `evidence.capture`: the stored evidence artifact's identity and stable source. `capture_disposition` is `created` for the first committed capture and `already_captured` for a same-source, identical-claims capture resolved under the existing collision rules; a replay of the original idempotency key returns this stored canonical result and never rewrites it.",
        "type": "object",
        "properties": {
            "evidence_id": {
                "$ref": "#/$defs/evidence__EvidenceId",
                "description": "Stable identifier of the stored evidence artifact.",
            },
            "source": {
                "$ref": "#/$defs/records__SourceReference",
                "description": "The persisted source reference. `kind` is always `direct_submission` for this operation -- enforcing that is a semantic-validation concern, not a wire-shape one.",
            },
            "media_type": {
                "$ref": "#/$defs/evidence__MediaType",
                "description": "Media type of the stored content.",
            },
            "content_checksum": {
                "$ref": "#/$defs/evidence__EvidenceChecksum",
                "description": "Checksum of the decoded content, computed over the decoded bytes before persistence. The digest is always lowercase hexadecimal -- enforcing that is a semantic-validation concern, not a wire-shape one.",
            },
            "content_length_bytes": {
                "type": "integer",
                "description": "Length of the decoded content in bytes.",
                "minimum": 1,
                "maximum": 1048576,
            },
            "capture_disposition": {
                "$ref": "#/$defs/common__OpenCode",
                "description": "Whether this call created a new evidence artifact (`created`) or resolved to an existing one under the collision rules (`already_captured`) -- enforcing that closed vocabulary is a semantic-validation concern, not a wire-shape one.",
            },
        },
        "required": [
            "evidence_id",
            "source",
            "media_type",
            "content_checksum",
            "content_length_bytes",
            "capture_disposition",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "evidence__EvidenceChecksum": {
                "title": "EvidenceChecksum",
                "description": "A content checksum, spelled `algorithm:hex-digest` (such as `sha256:9f86d0...`) so the digest is never ambiguous about which algorithm produced it. Provider-neutral: this contract does not mandate a specific algorithm.",
                "type": "string",
                "minLength": 3,
                "maxLength": 256,
                "pattern": "^[a-z][a-z0-9_]*:[A-Za-z0-9+/=_-]+$(?![\\s\\S])",
            },
            "evidence__EvidenceId": {
                "title": "EvidenceId",
                "description": "Stable identifier of one L0 evidence artifact, constant across its append-only provenance history. Distinct from `RecordId`: an evidence artifact is never itself a governed record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "evidence__MediaType": {
                "title": "MediaType",
                "description": "An IANA-style `type/subtype` media type string, such as `text/plain` or `application/json`.",
                "type": "string",
                "minLength": 3,
                "maxLength": 255,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$(?![\\s\\S])",
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/evidence.schema.json#/$defs/EvidenceSearchInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EvidenceSearchInput",
        "description": "Input for `evidence.search`. Workspace-scoped: the workspace is the request envelope's selected workspace; this payload never carries a second, independent workspace identifier.",
        "type": "object",
        "properties": {
            "query": {
                "$ref": "#/$defs/evidence__EvidenceQuery",
                "description": "Normalized search query.",
            },
            "sensitivity": {
                "$ref": "#/$defs/common__OpenCode",
                "description": "Restrict results to this sensitivity classification, when set.",
            },
            "include_tombstoned": {
                "type": "boolean",
                "description": "Whether tombstoned evidence artifacts may be included. Absent means the server's default (excluded).",
            },
            "limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Bounded maximum number of evidence artifacts to return in this page.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position from a prior page, when paging.",
            },
        },
        "required": [
            "query",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "evidence__EvidenceQuery": {
                "title": "EvidenceQuery",
                "description": "A caller-supplied, normalized search query for `evidence.search`. Normalization (case-folding, whitespace, tokenization) is caller-side; this document defines no normalization algorithm.",
                "type": "string",
                "minLength": 1,
                "maxLength": 4096,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/evidence.schema.json#/$defs/EvidenceSearchResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "EvidenceSearchResult",
        "description": "Result of `evidence.search`: complete, append-preserving L0 evidence artifacts with exact provenance. Never substitutes a `GovernedRecord` for an evidence artifact.",
        "type": "object",
        "properties": {
            "evidence": {
                "type": "array",
                "description": "Evidence artifacts in this page.",
                "items": {
                    "$ref": "#/$defs/evidence__EvidenceArtifact",
                },
                "maxItems": 500,
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position for the next page, absent on the last page.",
            },
        },
        "required": [
            "evidence",
            "page",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "evidence__EvidenceArtifact": {
                "title": "EvidenceArtifact",
                "description": "One complete, append-preserving L0 evidence artifact: stable identity, workspace, exact source/native locator, applicable temporal instants, content checksum and media type, opaque metadata, permission/sensitivity labels, tombstone status, parser/ingestion status, and append-only provenance history. Carries no `GovernanceLayer`, `GovernanceState`, `RecordCurrentness`, or `authority_level` field: an evidence artifact is raw L0 material, never governed knowledge, and this shape must never be mistaken for a `GovernedRecord`.",
                "type": "object",
                "properties": {
                    "evidence_id": {
                        "$ref": "#/$defs/evidence__EvidenceId",
                        "description": "Stable identifier of this evidence artifact.",
                    },
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this evidence artifact belongs to.",
                    },
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "Exact source, native identifier, and locator this evidence was captured from.",
                    },
                    "temporal": {
                        "$ref": "#/$defs/records__RecordTemporalMetadata",
                        "description": "The distinct instants applicable to this evidence: when observed, when ingested, and when this artifact was recorded, without collapsing them into one. `valid_from`/`valid_until`/`superseded_at` are rarely applicable to append-only L0 evidence and are typically absent.",
                    },
                    "content_checksum": {
                        "$ref": "#/$defs/evidence__EvidenceChecksum",
                        "description": "Checksum of this evidence artifact's content, proving the content has not been altered since capture.",
                    },
                    "media_type": {
                        "$ref": "#/$defs/evidence__MediaType",
                        "description": "Media type of this evidence artifact's content.",
                    },
                    "metadata": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Opaque metadata captured alongside this evidence artifact.",
                    },
                    "permission_labels": {
                        "type": "array",
                        "description": "Open codes naming the access/permission labels attached to this evidence artifact, such as `restricted` or `team_only`. May be empty when no label applies.",
                        "items": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "maxItems": 64,
                    },
                    "sensitivity": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this evidence artifact's sensitivity classification, such as `public` or `confidential`.",
                    },
                    "tombstoned": {
                        "type": "boolean",
                        "description": "True when this evidence artifact has been tombstoned. A tombstoned artifact's append-only provenance history is never erased; tombstoning is itself recorded as a provenance entry.",
                    },
                    "parser_status": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the status of parsing this evidence artifact's content, such as `parsed` or `parse_failed`.",
                    },
                    "ingestion_status": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the status of ingesting this evidence artifact, such as `ingested` or `quarantined`.",
                    },
                    "provenance_history": {
                        "type": "array",
                        "description": "Append-only history of actions taken on this evidence artifact. Never truncated or rewritten; a correction is a new entry, not an edit to a prior one. Never empty: even the first capture of this artifact is itself a provenance entry, so an artifact with no recorded history entry would be an unaudited state.",
                        "items": {
                            "$ref": "#/$defs/records__ProvenanceEntry",
                        },
                        "minItems": 1,
                        "maxItems": 1024,
                    },
                    "import_run_id": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Names the import job/run that produced this evidence artifact, when it was produced by one. Typed as `OpaqueToken` because it is drawn from exactly the same opaque token domain as `JobIdentity.job_id` and `ImportCompletionResult.import_run_id`: the completion contract promises this backlink names the run that created this evidence, and spelled in any narrower vocabulary it could not hold every job id the contract admits -- a run such as `job/opaque-token` could complete and then have no writable backlink at all.",
                    },
                },
                "required": [
                    "evidence_id",
                    "workspace_id",
                    "source",
                    "temporal",
                    "content_checksum",
                    "media_type",
                    "metadata",
                    "permission_labels",
                    "sensitivity",
                    "tombstoned",
                    "parser_status",
                    "ingestion_status",
                    "provenance_history",
                ],
                "unevaluatedProperties": False,
            },
            "evidence__EvidenceChecksum": {
                "title": "EvidenceChecksum",
                "description": "A content checksum, spelled `algorithm:hex-digest` (such as `sha256:9f86d0...`) so the digest is never ambiguous about which algorithm produced it. Provider-neutral: this contract does not mandate a specific algorithm.",
                "type": "string",
                "minLength": 3,
                "maxLength": 256,
                "pattern": "^[a-z][a-z0-9_]*:[A-Za-z0-9+/=_-]+$(?![\\s\\S])",
            },
            "evidence__EvidenceId": {
                "title": "EvidenceId",
                "description": "Stable identifier of one L0 evidence artifact, constant across its append-only provenance history. Distinct from `RecordId`: an evidence artifact is never itself a governed record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "evidence__MediaType": {
                "title": "MediaType",
                "description": "An IANA-style `type/subtype` media type string, such as `text/plain` or `application/json`.",
                "type": "string",
                "minLength": 3,
                "maxLength": 255,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$(?![\\s\\S])",
            },
            "records__EvidenceReference": {
                "title": "EvidenceReference",
                "description": "A concrete piece of evidence supporting one claim in a record.",
                "type": "object",
                "properties": {
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "The source this evidence was drawn from.",
                    },
                    "span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Addressable position within the source this evidence was drawn from, when known.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt from the source substantiating the claim. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "source",
                ],
                "unevaluatedProperties": False,
            },
            "records__ProvenanceEntry": {
                "title": "ProvenanceEntry",
                "description": "One step in a record's history: who or what did what, when, and -- for a governance transition -- the explicit rationale it was taken under.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system that performed this action.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "action": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what happened, such as `created` or `modified` or `superseded`.",
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this action occurred.",
                    },
                    "reason_code": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this action was taken, carried over verbatim from the `GovernanceRationale.reason_code` the transition was requested under. Absent on ordinary non-governance history, which never carries a rationale; a governance-transition event must carry it, and requiring that is a semantic-validation concern, not a wire-shape one.",
                    },
                    "reason_comment": {
                        "type": "string",
                        "description": "Bounded human-readable elaboration, carried over verbatim from the requesting `GovernanceRationale.comment`. Absent exactly when that comment was absent. Not a stable interface.",
                        "maxLength": 2048,
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Evidence supporting this action, when applicable. Bounded at the same 256 items `CandidateAssertion.evidence` is, and deliberately so: a `record.supersede` transition appends exactly one event whose evidence must equal the replacement claim's complete assertion evidence, so a lower bound here would make an otherwise valid replacement impossible to record.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "action",
                    "occurred_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordTemporalMetadata": {
                "title": "RecordTemporalMetadata",
                "description": "The distinct instants a governed record's lifecycle turns on: when the underlying fact occurred in the world, when it was observed, when the system ingested it, when this version was persisted, the window it is asserted valid for, and when it was superseded.",
                "type": "object",
                "properties": {
                    "event_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact occurred in the world (source/event time), when distinguishable from `observed_at`.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact was observed to be true in the world, when known.",
                    },
                    "ingested_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the system first ingested the fact behind this record.",
                    },
                    "recorded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this specific version was persisted.",
                    },
                    "valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the window this record is asserted valid for, when bounded.",
                    },
                    "valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the window this record is asserted valid for, when bounded.",
                    },
                    "superseded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this record version was superseded by a newer version, present only once superseded.",
                    },
                },
                "required": [
                    "ingested_at",
                    "recorded_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceSpan": {
                "title": "SourceSpan",
                "description": "An addressable position within a source: a pointer plus an optional character span, so evidence can be pinpointed within a source rather than only referencing the source as a whole.",
                "type": "object",
                "properties": {
                    "pointer": {
                        "type": "string",
                        "description": "Locator within the source, such as a JSON Pointer, XPath, byte offset path, or line reference.",
                        "maxLength": 2048,
                    },
                    "start_offset": {
                        "type": "integer",
                        "description": "Start of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                    "end_offset": {
                        "type": "integer",
                        "description": "End of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "pointer",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/graph.schema.json#/$defs/GraphTraversalInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "GraphTraversalInput",
        "description": "Input for `graph.traverse`. Workspace-scoped: the workspace is the request envelope's selected workspace; this payload never carries a second, independent workspace identifier. Absent `view` defaults to `current_canonical`; only an explicit `view` selector may request `candidates` or `history`. Absent `direction` defaults to `outbound`.",
        "type": "object",
        "properties": {
            "start": {
                "type": "array",
                "description": "One or more starting record versions to traverse from. Every one of them is returned at depth 0 on a first page, and depth 0 is exactly this set: no other node ever carries it.",
                "items": {
                    "$ref": "#/$defs/records__RecordVersionReference",
                },
                "minItems": 1,
                "maxItems": 64,
            },
            "direction": {
                "$ref": "#/$defs/graph__GraphDirection",
                "description": "Which direction to follow relations in. Absent means `outbound`.",
            },
            "relation_types": {
                "type": "array",
                "description": "Restrict traversal to these relation types, when set. Absent means every relation type; present means a bounded, non-empty set of distinct types, since an empty filter would ask for nothing and a repeated type states the same restriction twice.",
                "items": {
                    "$ref": "#/$defs/graph__GraphRelationType",
                },
                "minItems": 1,
                "maxItems": 64,
                "uniqueItems": True,
            },
            "domain_scope": {
                "$ref": "#/$defs/memory__RecordDomainScope",
                "description": "Restrict traversal to this domain scope, when set.",
            },
            "view": {
                "$ref": "#/$defs/memory__GovernedRecordView",
                "description": "Which slice of records' versions to consider. Absent defaults to `current_canonical`; requesting `candidates` or `history` requires this field to be set explicitly.",
            },
            "as_of": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "Caller-requested point in time for a reproducible historical traversal, when set. Distinct from the response's own `canonical_resolution_time`: this is what the caller asked for, not what the server actually used.",
            },
            "depth_limit": {
                "$ref": "#/$defs/graph__GraphDepthLimit",
                "description": "Bounded maximum traversal depth requested. Absent means the server's default depth.",
            },
            "node_limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Bounded maximum number of nodes requested. Absent means the server's default node limit. When set it must be at least the number of `start` seeds: a first page owes every seed at depth 0 and may return no more nodes than the limit, so a smaller one asks for a result no traversal could return.",
            },
            "edge_limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Bounded maximum number of edges requested. Absent means the server's default edge limit.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position from a prior page, when paging a traversal whose ordering can be deterministically continued. Present states that this is a continuation page: its seeds were already returned by an earlier page, so they are not returned again at any depth and every node it carries sits at depth 1 or deeper.",
            },
        },
        "required": [
            "start",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "graph__GraphDepthLimit": {
                "title": "GraphDepthLimit",
                "description": "A bounded traversal depth a caller may request, or the server states it actually applied. Zero means the seeds themselves with no traversal beyond them; absent on input means the server's default depth of 1.",
                "type": "integer",
                "minimum": 0,
                "maximum": 8,
            },
            "graph__GraphDirection": {
                "title": "GraphDirection",
                "description": "Open, dot-namespaced code naming which direction a traversal follows relations in: `outbound`, `inbound`, or `both`. Wire-open by shape, but trust-sensitive: only the known values are accepted by semantic validation, and an unrecognized value fails closed rather than being guessed at.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "graph__GraphRelationType": {
                "title": "GraphRelationType",
                "description": "Open, dot-namespaced code naming a kind of relation between governed records, such as `relates_to` or `derived_from`. Open by design so a compatible minor release can add relation types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__GovernedRecordView": {
                "title": "GovernedRecordView",
                "description": "Open, dot-namespaced code selecting which slice of a governed record's versions a read considers: `current_canonical` (the single active accepted version, the default when this field is absent), `candidates` (proposed/candidate versions not yet accepted), or `history` (every version, including superseded ones). Open by design so a compatible minor release can add views without breaking existing decoders. Default resolution when absent is a semantic concern (see `omnivia_core.contracts.v1.semantics`), not a wire-shape one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "records__RecordVersion": {
                "title": "RecordVersion",
                "description": "Opaque, server-issued version marker of one specific revision of a record. Clients must round-trip it verbatim and must never parse it.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "records__RecordVersionReference": {
                "title": "RecordVersionReference",
                "description": "A precise, non-directional pointer to one exact record version: both `record_id` and `version` are always required. Distinct from `SupersessionReference`, which is direction-bearing (its meaning comes from which `RecordIdentity` field carries it) and whose `version` is optional. Used wherever a payload must name a specific existing record version -- a graph traversal start point or edge endpoint, a context pack citation or source-version list -- without asserting any supersession relationship.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the referenced record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The exact referenced version.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/graph.schema.json#/$defs/GraphTraversalResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "GraphTraversalResult",
        "description": "Result of `graph.traverse`: the traversed nodes and edges, the traversal limits actually applied (which may be tighter than requested but never looser), the projection metadata/watermark this traversal was served from, and deterministic ordering evidence. Boundaries are stated, never implied: an edge whose source or target this traversal did not reach carries the endpoint absent plus a `boundary_reason` that must actually hold here -- `page_boundary` only when `page` offers a continuation token and `nodes` reached `applied_node_limit` exactly, `depth_boundary` only when the endpoint that *is* present is a returned node sitting at `applied_depth_limit`. Projection loss is never canonical-data loss: an absent endpoint says this page stopped, not that the relation lost an end.",
        "type": "object",
        "properties": {
            "nodes": {
                "type": "array",
                "description": "Nodes reached by this traversal, in the order named by `ordering_basis`: ascending by `(depth, reference.record_id, reference.version)`.",
                "items": {
                    "$ref": "#/$defs/graph__GraphNode",
                },
                "maxItems": 1000,
            },
            "edges": {
                "type": "array",
                "description": "Edges reached by this traversal, in the order named by `ordering_basis`: ascending by the complete tuple `(source.record_id, source.version, relation_type, target.record_id, target.version, relation_reference.record_id, relation_reference.version)`. All seven fields participate, so two edges sharing the same endpoints but naming different relations, or the same relation type recorded by different relation record versions, still have one reproducible order. An absent endpoint contributes the empty string in both of its positions, which sorts before any present reference.",
                "items": {
                    "$ref": "#/$defs/graph__GraphEdge",
                },
                "maxItems": 1000,
            },
            "applied_depth_limit": {
                "$ref": "#/$defs/graph__GraphDepthLimit",
                "description": "The traversal depth actually applied.",
            },
            "applied_node_limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "The node limit actually applied. May be tighter than a requested `node_limit`, but on a first page never below the number of requested `start` seeds -- including when the request named no `node_limit` and this limit is the server's own choice, since that page still owes every seed.",
            },
            "applied_edge_limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "The edge limit actually applied.",
            },
            "freshness": {
                "$ref": "#/$defs/common__ProjectionFreshness",
                "description": "The projection version(s)/watermark this traversal was actually served from.",
            },
            "ordering_basis": {
                "$ref": "#/$defs/graph__GraphOrderingBasis",
                "description": "The deterministic key `nodes` and `edges` are ordered by.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Position this traversal reached. Always present: a continuation token when the traversal's ordering can be deterministically continued and more remains, and `{}` when it is exhausted or cannot be paged. Exhaustion is stated rather than implied by an absent field, so a caller reads the same shape here as on every other paginated result in this contract.",
            },
        },
        "required": [
            "nodes",
            "edges",
            "applied_depth_limit",
            "applied_node_limit",
            "applied_edge_limit",
            "freshness",
            "ordering_basis",
            "page",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "common__ProjectionFreshness": {
                "title": "ProjectionFreshness",
                "description": "Staleness statement for reads served from a projection rather than the write model. Every projection this read was served from must be named in both `projection_versions` and `projection_watermarks`: the two maps are one statement about the same set of projections, so their key sets are required to be identical and neither may be empty. A read served from no named projection cannot state its own staleness, and a projection that states a version but no watermark (or the reverse) leaves the caller unable to tell how far behind the write model it actually is.",
                "type": "object",
                "properties": {
                    "as_of": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Point in time the projection reflects.",
                    },
                    "projection_versions": {
                        "type": "object",
                        "description": "Open map of projection name to the opaque projection version this read was actually served from. Projection names are an open vocabulary, so new projections may appear in compatible minor releases; at least one must be named, and the key set must equal `projection_watermarks`'.",
                        "minProperties": 1,
                        "propertyNames": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "additionalProperties": {
                            "$ref": "#/$defs/common__ProjectionVersion",
                        },
                    },
                    "projection_watermarks": {
                        "type": "object",
                        "description": "Open map of projection name to the opaque write-model version each projection has consumed up to -- how far the projection has caught up, as opposed to which version served this read. Keyed by exactly the same projection names as `projection_versions`; at least one must be named.",
                        "minProperties": 1,
                        "propertyNames": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                        "additionalProperties": {
                            "$ref": "#/$defs/common__ProjectionVersion",
                        },
                    },
                    "stale": {
                        "type": "boolean",
                        "description": "True when the server knows the projection lags the write model.",
                    },
                },
                "required": [
                    "as_of",
                    "projection_versions",
                    "projection_watermarks",
                    "stale",
                ],
                "unevaluatedProperties": False,
            },
            "common__ProjectionVersion": {
                "title": "ProjectionVersion",
                "description": "An opaque per-projection version marker used to reason about read staleness.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "graph__GraphBoundaryReason": {
                "title": "GraphBoundaryReason",
                "description": "Open, dot-namespaced code justifying why one endpoint of an edge is absent from a traversal result: `page_boundary` when the traversal stopped at the node limit and offers a continuation token, or `depth_boundary` when the present endpoint sits exactly at the applied depth limit. Wire-open by shape, but trust-sensitive: an absent endpoint is a claim that the projection stopped, not that the relation lost an end, so only the recognized values are accepted by semantic validation and an unrecognized reason fails closed rather than being guessed at.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "graph__GraphDepthLimit": {
                "title": "GraphDepthLimit",
                "description": "A bounded traversal depth a caller may request, or the server states it actually applied. Zero means the seeds themselves with no traversal beyond them; absent on input means the server's default depth of 1.",
                "type": "integer",
                "minimum": 0,
                "maximum": 8,
            },
            "graph__GraphEdge": {
                "title": "GraphEdge",
                "description": "One edge in a traversal result: the relation type, its source and target governed-record versions, the relation's own full governed record, and the precise reference identifying that relation record. Never carries a competing identity, provenance, lifecycle, authority, or governance state of its own beyond that wrapped record: `relation_reference` must identify `record.provenance.identity` exactly, so the relation record is referenced, never re-identified. `source` and `target` are structurally optional so a result can represent a justified page/depth boundary where one end of a relation was not reached; at least one must be present, and exactly one may be absent only together with a coherent `boundary_reason`. Both endpoints present means a fully materialized edge and forbids `boundary_reason`; both absent is never representable, since an edge that names no returned node states nothing this result can be trusted about.",
                "type": "object",
                "properties": {
                    "relation_type": {
                        "$ref": "#/$defs/graph__GraphRelationType",
                        "description": "Kind of relation this edge represents.",
                    },
                    "source": {
                        "$ref": "#/$defs/records__RecordVersionReference",
                        "description": "The record version this edge originates from. Absent only at a justified page/depth boundary, together with a coherent `boundary_reason`; absence means this traversal did not reach that end, never that the relation has no source.",
                    },
                    "target": {
                        "$ref": "#/$defs/records__RecordVersionReference",
                        "description": "The record version this edge points to. Absent only at a justified page/depth boundary, together with a coherent `boundary_reason`; absence means this traversal did not reach that end, never that the relation has no target.",
                    },
                    "record": {
                        "$ref": "#/$defs/memory__GovernedRecord",
                        "description": "The relation's own full governed record, retaining its own full evidence and provenance.",
                    },
                    "relation_reference": {
                        "$ref": "#/$defs/records__RecordVersionReference",
                        "description": "Precise reference to the canonical governed record version of the relation itself -- the record `record` wraps. Must identify `record.provenance.identity` exactly; it is a pointer to that record's identity, never a second identity the edge owns.",
                    },
                    "boundary_reason": {
                        "$ref": "#/$defs/graph__GraphBoundaryReason",
                        "description": "Why exactly one endpoint is absent. Required when exactly one of `source`/`target` is absent, forbidden when both are present, and never sufficient on its own: the stated reason must actually hold against this result's page metadata and applied limits.",
                    },
                },
                "required": [
                    "relation_type",
                    "record",
                    "relation_reference",
                ],
                "unevaluatedProperties": False,
            },
            "graph__GraphNode": {
                "title": "GraphNode",
                "description": "One node in a traversal result: a precise reference to the canonical governed record version it represents, the full governed record it wraps, and the depth at which this traversal reached it. Never carries a competing identity, provenance, lifecycle, authority, or governance state of its own -- `reference` and `record` are the only sources of truth, and they must agree.",
                "type": "object",
                "properties": {
                    "reference": {
                        "$ref": "#/$defs/records__RecordVersionReference",
                        "description": "Precise reference to the canonical governed record version this node represents.",
                    },
                    "record": {
                        "$ref": "#/$defs/memory__GovernedRecord",
                        "description": "The full governed record this node wraps.",
                    },
                    "depth": {
                        "$ref": "#/$defs/graph__GraphDepthLimit",
                        "description": "The traversal depth at which this node was reached, measured from the requested seeds: 0 exactly for a node the request named in `start`, and never for any other node.",
                    },
                },
                "required": [
                    "reference",
                    "record",
                    "depth",
                ],
                "unevaluatedProperties": False,
            },
            "graph__GraphOrderingBasis": {
                "title": "GraphOrderingBasis",
                "description": "Open, dot-namespaced code naming the deterministic key a traversal result was ordered by, such as `record_id_asc`, so identical inputs against an unchanged projection reproduce identical node/edge ordering.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "graph__GraphRelationType": {
                "title": "GraphRelationType",
                "description": "Open, dot-namespaced code naming a kind of relation between governed records, such as `relates_to` or `derived_from`. Open by design so a compatible minor release can add relation types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__GovernedRecord": {
                "title": "GovernedRecord",
                "description": "A provider-neutral governed record: which workspace it belongs to, what kind of record it is, its domain scope and authority level, its full L0-L4 governance, temporal, evidence, and provenance envelope, and its opaque JSON content. Carries no reference to, and is not a substitute for, any repo-local `Memory`, `MemoryFact`, or `SourceRef` domain class.",
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this record belongs to.",
                    },
                    "record_type": {
                        "$ref": "#/$defs/memory__GovernedRecordType",
                        "description": "What kind of governed record this is.",
                    },
                    "domain_scope": {
                        "$ref": "#/$defs/memory__RecordDomainScope",
                        "description": "Non-empty domain/record classification this record is filed under. Every governed record carries exactly one; a caller may propose one through `memory.create`, but the server is always the final authority on what is actually stored here. Distinct from caller-authorization `Scope`.",
                    },
                    "authority_level": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the authority level this record's governance decision currently carries, such as `proposed` or `reviewed` or `canonical`. Server-owned: no `memory.create` input field lets a caller assert this directly.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the reviewer or policy that produced this record's current governance decision, when one has been recorded. Absent when no reviewer/policy decision applies yet, such as a freshly proposed record.",
                    },
                    "provenance": {
                        "$ref": "#/$defs/records__RecordProvenance",
                        "description": "Identity, governance layer/state/currentness, temporal metadata, history, and evidence for this record version.",
                    },
                    "content": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Opaque governed content this record carries.",
                    },
                },
                "required": [
                    "workspace_id",
                    "record_type",
                    "domain_scope",
                    "authority_level",
                    "provenance",
                    "content",
                ],
                "unevaluatedProperties": False,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__CandidateAssertion": {
                "title": "CandidateAssertion",
                "description": "Who is asserting a governed record's claim, when, and on what evidence, plus the validity window they propose for it. This is caller-supplied provenance for the claim -- carried into `memory.create` and `record.supersede` inputs, and preserved on the resulting record's `RecordProvenance` -- not the server-owned governance decision: it never carries authority level, reviewer/policy identity, or any other field a least-authority-escalating mutation input is forbidden from carrying. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system asserting this candidate.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "actor_role": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the role the actor asserted this candidate under.",
                    },
                    "asserted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the actor asserted this candidate.",
                    },
                    "proposed_valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the validity window the caller proposes for this candidate, when known. The server remains the final authority on the validity window actually stored.",
                    },
                    "proposed_valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the validity window the caller proposes for this candidate, when bounded. The server remains the final authority on the validity window actually stored.",
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Concrete evidence substantiating this assertion. May be empty only when the enclosing input's `evidence_disposition` explicitly excuses it; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "actor_role",
                    "asserted_at",
                    "evidence",
                ],
                "unevaluatedProperties": False,
            },
            "records__CandidateExtractionMetadata": {
                "title": "CandidateExtractionMetadata",
                "description": "Optional provenance about the automated extractor that produced a governed record's claim, when one did. Absent entirely for a claim a human asserted directly. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "extractor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the extractor that produced this candidate.",
                    },
                    "extractor_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the extractor that produced this candidate, when known.",
                    },
                    "model_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the model the extractor used, when known.",
                    },
                    "prompt_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the prompt the extractor used, when known.",
                    },
                    "extracted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the extractor produced this candidate.",
                    },
                    "confidence": {
                        "type": "number",
                        "description": "The extractor's self-reported confidence in this candidate, on a 0-1 scale, when known.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "reconciliation_state": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this candidate's reconciliation/deduplication state against prior extractions, such as `novel` or `duplicate` or `merged`, when the extractor determined one. Open by design; an unrecognized value must be preserved, not coerced to a known one, and must never widen this candidate's authority.",
                    },
                },
                "required": [
                    "extractor_id",
                    "extracted_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__EvidenceDisposition": {
                "title": "EvidenceDisposition",
                "description": "Open, dot-namespaced code stating whether concrete evidence is actually available for a record, such as `available` or `unavailable` or `redacted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__EvidenceReference": {
                "title": "EvidenceReference",
                "description": "A concrete piece of evidence supporting one claim in a record.",
                "type": "object",
                "properties": {
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "The source this evidence was drawn from.",
                    },
                    "span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Addressable position within the source this evidence was drawn from, when known.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt from the source substantiating the claim. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "source",
                ],
                "unevaluatedProperties": False,
            },
            "records__GovernanceLayer": {
                "title": "GovernanceLayer",
                "description": "Open, dot-namespaced code naming the knowledge-governance layer a record belongs to: `l0` (raw evidence), `l1` (candidate observations), `l2` (governed records / canonical knowledge), `l3` (context models), or `l4` (organisational model). Distinct from workspace scope, which is a caller-facing tenancy boundary, not a knowledge-governance layer. Open by design so a compatible minor release can add layers without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__GovernanceState": {
                "title": "GovernanceState",
                "description": "Open, dot-namespaced code naming a record's position in its own governance workflow, such as `proposed` or `candidate` or `accepted` or `rejected`. Distinct from `GovernanceLayer` (which namespace a record belongs to) and `RecordCurrentness` (whether this version is the active one): a record can be `accepted` and still later superseded, or `proposed` and never adopted. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__ProvenanceEntry": {
                "title": "ProvenanceEntry",
                "description": "One step in a record's history: who or what did what, when, and -- for a governance transition -- the explicit rationale it was taken under.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system that performed this action.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "action": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what happened, such as `created` or `modified` or `superseded`.",
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this action occurred.",
                    },
                    "reason_code": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this action was taken, carried over verbatim from the `GovernanceRationale.reason_code` the transition was requested under. Absent on ordinary non-governance history, which never carries a rationale; a governance-transition event must carry it, and requiring that is a semantic-validation concern, not a wire-shape one.",
                    },
                    "reason_comment": {
                        "type": "string",
                        "description": "Bounded human-readable elaboration, carried over verbatim from the requesting `GovernanceRationale.comment`. Absent exactly when that comment was absent. Not a stable interface.",
                        "maxLength": 2048,
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Evidence supporting this action, when applicable. Bounded at the same 256 items `CandidateAssertion.evidence` is, and deliberately so: a `record.supersede` transition appends exactly one event whose evidence must equal the replacement claim's complete assertion evidence, so a lower bound here would make an otherwise valid replacement impossible to record.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "action",
                    "occurred_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordCurrentness": {
                "title": "RecordCurrentness",
                "description": "Open, dot-namespaced code naming whether a record version is the active one, such as `current` or `superseded` or `retracted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "records__RecordIdentity": {
                "title": "RecordIdentity",
                "description": "The identity, version, governance layer, governance state, and currentness of one record version.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier stable across every version of this record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "Opaque version of this specific revision.",
                    },
                    "layer": {
                        "$ref": "#/$defs/records__GovernanceLayer",
                        "description": "Governance layer this record belongs to.",
                    },
                    "governance_state": {
                        "$ref": "#/$defs/records__GovernanceState",
                        "description": "This record version's position in its own governance workflow, independent of `layer` and `currentness`.",
                    },
                    "currentness": {
                        "$ref": "#/$defs/records__RecordCurrentness",
                        "description": "Whether this version is the active one.",
                    },
                    "supersedes": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The earlier record version this version replaces, when this version is itself the newer one.",
                    },
                    "superseded_by": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The newer record version that replaced this one, present when `currentness` marks this version as superseded.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                    "layer",
                    "governance_state",
                    "currentness",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordProvenance": {
                "title": "RecordProvenance",
                "description": "The full provenance envelope for one record version: identity, temporal metadata, its authoring history, the sources it draws on, and the caller-supplied assertion/extraction lineage the claim in this version came from. `assertion`/`extraction` are structurally optional so a record written before they existed still decodes, but a governance transition that replaces or carries forward a claim must bind them; enforcing that is a semantic-validation concern, not a wire-shape one.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/records__RecordIdentity",
                        "description": "Identity, version, governance layer, and currentness of this record.",
                    },
                    "temporal": {
                        "$ref": "#/$defs/records__RecordTemporalMetadata",
                        "description": "Observed, ingested, recorded, and valid time for this record.",
                    },
                    "history": {
                        "type": "array",
                        "description": "Ordered, append-only history of actions that produced this record version. Deliberately carries no `maxItems`: history is never erased or rewritten, and every governance transition appends exactly one event, so any finite inline cap would eventually make a previously valid record impossible to transition -- and raising the cap only postpones that contradiction. Bounding a response's size is a transport/operation concern, handled outside this inline provenance invariant, never by dropping, compacting, or summarising audit history.",
                        "items": {
                            "$ref": "#/$defs/records__ProvenanceEntry",
                        },
                    },
                    "evidence_disposition": {
                        "$ref": "#/$defs/records__EvidenceDisposition",
                        "description": "Whether concrete evidence is actually available for this record. `sources` may be empty only when this disposition explicitly states evidence is unavailable; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                    },
                    "sources": {
                        "type": "array",
                        "description": "Sources this record draws on, independent of any single history entry's evidence. May be empty only when `evidence_disposition` explicitly states evidence is unavailable.",
                        "items": {
                            "$ref": "#/$defs/records__SourceReference",
                        },
                        "maxItems": 256,
                    },
                    "assertion": {
                        "$ref": "#/$defs/records__CandidateAssertion",
                        "description": "Who asserted the claim this version carries, when, on what evidence, and the validity window they proposed. Preserved verbatim from the `memory.create` or `record.supersede` input that supplied the claim, so candidate/replacement lineage survives every governance transition.",
                    },
                    "extraction": {
                        "$ref": "#/$defs/records__CandidateExtractionMetadata",
                        "description": "Provenance of the automated extractor that produced the claim this version carries, when one did. Absent for a claim a human asserted directly.",
                    },
                },
                "required": [
                    "identity",
                    "temporal",
                    "history",
                    "evidence_disposition",
                    "sources",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordTemporalMetadata": {
                "title": "RecordTemporalMetadata",
                "description": "The distinct instants a governed record's lifecycle turns on: when the underlying fact occurred in the world, when it was observed, when the system ingested it, when this version was persisted, the window it is asserted valid for, and when it was superseded.",
                "type": "object",
                "properties": {
                    "event_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact occurred in the world (source/event time), when distinguishable from `observed_at`.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact was observed to be true in the world, when known.",
                    },
                    "ingested_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the system first ingested the fact behind this record.",
                    },
                    "recorded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this specific version was persisted.",
                    },
                    "valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the window this record is asserted valid for, when bounded.",
                    },
                    "valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the window this record is asserted valid for, when bounded.",
                    },
                    "superseded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this record version was superseded by a newer version, present only once superseded.",
                    },
                },
                "required": [
                    "ingested_at",
                    "recorded_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordVersion": {
                "title": "RecordVersion",
                "description": "Opaque, server-issued version marker of one specific revision of a record. Clients must round-trip it verbatim and must never parse it.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "records__RecordVersionReference": {
                "title": "RecordVersionReference",
                "description": "A precise, non-directional pointer to one exact record version: both `record_id` and `version` are always required. Distinct from `SupersessionReference`, which is direction-bearing (its meaning comes from which `RecordIdentity` field carries it) and whose `version` is optional. Used wherever a payload must name a specific existing record version -- a graph traversal start point or edge endpoint, a context pack citation or source-version list -- without asserting any supersession relationship.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the referenced record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The exact referenced version.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceSpan": {
                "title": "SourceSpan",
                "description": "An addressable position within a source: a pointer plus an optional character span, so evidence can be pinpointed within a source rather than only referencing the source as a whole.",
                "type": "object",
                "properties": {
                    "pointer": {
                        "type": "string",
                        "description": "Locator within the source, such as a JSON Pointer, XPath, byte offset path, or line reference.",
                        "maxLength": 2048,
                    },
                    "start_offset": {
                        "type": "integer",
                        "description": "Start of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                    "end_offset": {
                        "type": "integer",
                        "description": "End of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "pointer",
                ],
                "unevaluatedProperties": False,
            },
            "records__SupersessionReference": {
                "title": "SupersessionReference",
                "description": "A direction-neutral pointer from one record version to another related record version. The direction of the relationship comes entirely from which field on `RecordIdentity` carries it (`supersedes` vs `superseded_by`); this DTO itself states only which record and version, and why.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the related record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The specific related version, when known.",
                    },
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this supersession relationship exists.",
                    },
                },
                "required": [
                    "record_id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/jobs.schema.json#/$defs/ImportStartInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ImportStartInput",
        "description": "Input for `import.start`. Carries exactly one thing: the immutable descriptor of an already-staged source. Workspace-scoped through the request envelope's selected workspace, so this payload never carries a second, independent workspace identifier, and it accepts no path, URL, inline archive, credential, parser implementation name, or runtime/storage option.",
        "type": "object",
        "properties": {
            "source": {
                "$ref": "#/$defs/jobs__ImportSourceDescriptor",
                "description": "The immutable staged source this import reads.",
            },
        },
        "required": [
            "source",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "evidence__MediaType": {
                "title": "MediaType",
                "description": "An IANA-style `type/subtype` media type string, such as `text/plain` or `application/json`.",
                "type": "string",
                "minLength": 3,
                "maxLength": 255,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$(?![\\s\\S])",
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "jobs__ImportSourceDescriptor": {
                "title": "ImportSourceDescriptor",
                "description": "The immutable description of one already-staged import source. Provider-neutral by construction: it names a server-issued staging handle and the content facts that handle resolves to, and nothing about how the content got there or how it will be read. It carries no filesystem path, URL, inline archive, credential, connector configuration, parser implementation name, or runtime/storage option, so an import cannot be steered from the wire into reading something the server did not already stage. Immutable: the descriptor accepted by `import.start` is the exact descriptor the resulting `ImportCompletionResult` reports back, so what was imported is never in question after the fact.",
                "type": "object",
                "properties": {
                    "staged_source_ref": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Server-issued, immutable handle naming the already-staged content. Clients round-trip it verbatim and never parse it; it is the only locator this contract accepts.",
                    },
                    "source_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what kind of source was staged, such as `archive` or `document`. Descriptive only: it never selects a parser implementation.",
                    },
                    "content_checksum": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "Digest of the staged content, so the import and the caller can prove they are talking about the same bytes.",
                    },
                    "content_length_bytes": {
                        "type": "integer",
                        "description": "Length of the staged content in bytes. Zero is valid: empty staged content is a legitimate, checksummable import source.",
                        "minimum": 0,
                    },
                    "media_type": {
                        "$ref": "#/$defs/evidence__MediaType",
                        "description": "Media type of the staged content. The same `MediaType` the resulting L0 evidence carries, so one type describes one concept wherever it is reached from.",
                    },
                    "source_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Caller-meaningful version of the staged source, when the source has one. Never an authorization input and never a locator.",
                    },
                },
                "required": [
                    "staged_source_ref",
                    "source_kind",
                    "content_checksum",
                    "content_length_bytes",
                    "media_type",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/jobs.schema.json#/$defs/ImportStartResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ImportStartResult",
        "description": "Result of `import.start`. Carries exactly one thing: the handle for the durable job that was started. `import.start` always returns a job and never a synchronous import outcome, so there is nothing else honest to return here. The response envelope's `ResponseMetadata.job` names the same job as this handle: one operation started one job, and the two statements of that fact must agree.",
        "type": "object",
        "properties": {
            "job": {
                "$ref": "#/$defs/jobs__JobHandle",
                "description": "Handle for the durable import job this call started.",
            },
        },
        "required": [
            "job",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__AuditReference": {
                "title": "AuditReference",
                "description": "Bounded, non-empty server-issued reference to the audit record for a completed operation.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__DurationMs": {
                "title": "DurationMs",
                "description": "A bounded non-negative duration in milliseconds.",
                "type": "integer",
                "minimum": 0,
                "maximum": 86400000,
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "envelopes__OperationName": {
                "title": "OperationName",
                "description": "Dot-namespaced operation identifier such as `memory.get`. The name is all this shape states; what each name binds to -- its input and result schemas, and its scope, capability, completion, pagination, idempotency, mutation-precondition, audit and allowed-error posture -- is published per operation by `operations.schema.json`'s `x-omnivia-operation-catalogue`. The pattern admits any well-formed name, including ones no catalogue entry defines: whether a name is a v1 application operation is a semantic question (see `omnivia_core.contracts.v1.semantics_operations`), not a wire-shape one.",
                "type": "string",
                "minLength": 3,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+$(?![\\s\\S])",
            },
            "errors__ApiError": {
                "title": "ApiError",
                "description": "A single typed failure. The code and retry class are the contract; the message is not.",
                "type": "object",
                "properties": {
                    "code": {
                        "$ref": "#/$defs/errors__ErrorCode",
                        "description": "Stable failure code.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable explanation. Never parse it and never branch on it.",
                        "maxLength": 2048,
                    },
                    "retry_class": {
                        "$ref": "#/$defs/errors__RetryClass",
                        "description": "Retry semantics for this failure. Unknown values are treated as non-retryable.",
                    },
                    "retry_after_ms": {
                        "$ref": "#/$defs/common__DurationMs",
                        "description": "Minimum backoff before a retry is worth attempting, when the server can state one.",
                    },
                    "details": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Optional structured detail. Must never carry credentials.",
                    },
                },
                "required": [
                    "code",
                    "message",
                    "retry_class",
                ],
                "unevaluatedProperties": False,
            },
            "errors__ErrorCode": {
                "title": "ErrorCode",
                "description": "Stable machine-readable failure code. OPEN by design: this is a patterned string, not an enum, so compatible minor releases can add codes. Decoders must preserve unknown codes and must not map them onto a known code.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*$(?![\\s\\S])",
            },
            "errors__RetryClass": {
                "title": "RetryClass",
                "description": "How a caller may retry. OPEN by design, for the same reason as `ErrorCode`. An unrecognized retry class MUST fail safe as non-retryable: never infer that an unknown class is retryable.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*$(?![\\s\\S])",
            },
            "jobs__JobAttempt": {
                "title": "JobAttempt",
                "description": "One execution attempt of a job. A job that is retried has more than one attempt. An attempt exists because execution started, so `queued` is not an attempt state: waiting to run is a state of the *job*, not of an execution of it, and an attempt numbered against a job that never ran would make the attempt history unreadable. Within one job's history attempts are numbered `1..N` contiguously, never overlap, and only a `failed` or `cancelled` attempt may be followed by another one -- a `succeeded` attempt is final.",
                "type": "object",
                "properties": {
                    "attempt_number": {
                        "type": "integer",
                        "description": "1-based ordinal of this attempt.",
                        "minimum": 1,
                    },
                    "started_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this attempt started.",
                    },
                    "finished_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this attempt finished, when it has.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "State this attempt reached.",
                    },
                    "error": {
                        "$ref": "#/$defs/errors__ApiError",
                        "description": "The failure this attempt ended with, when it failed.",
                    },
                },
                "required": [
                    "attempt_number",
                    "started_at",
                    "state",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobCancellationAvailability": {
                "title": "JobCancellationAvailability",
                "description": "Open, dot-namespaced code naming, on a `JobHandle`, whether this job may be cancelled right now and where an already-requested cancellation stands, with four known values: `cancellable` (a `job.cancel` would be accepted), `cancellation_pending` (a cancellation is already requested and has not yet taken effect), `cancelled` (the job is already cancelled), and `not_cancellable` (a `job.cancel` would be refused). This is an availability statement about the job as observed, not the outcome of a control call: what a particular `job.cancel` did is reported by `JobCancellationDisposition`. Open by design; an unrecognized value decodes and is preserved but never implies cancellation is permitted, and carries no scheduler, worker, lease, or persistence detail.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobControl": {
                "title": "JobControl",
                "description": "The control actions a caller may take on a job right now: cancellation and recovery. There are exactly two, because there are exactly two control operations -- `job.cancel` and `job.retry`. There is deliberately no `resume` member and no `job.resume` operation: retrying a failed job and resuming a cancelled resumable one are two readings of the same single recovery operation, chosen from server state rather than selected by the caller, so a separate resume disposition would have offered a control the contract does not have. Deliberately exposes only these caller-facing availabilities, never scheduler, worker, lease, checkpoint, or persistence detail.",
                "type": "object",
                "properties": {
                    "cancellation": {
                        "$ref": "#/$defs/jobs__JobCancellationAvailability",
                        "description": "Whether this job may be cancelled and where an already-requested cancellation stands.",
                    },
                    "recovery": {
                        "$ref": "#/$defs/jobs__JobRecoveryAvailability",
                        "description": "Whether this job may be recovered by `job.retry`, and which recovery that would be.",
                    },
                },
                "required": [
                    "cancellation",
                    "recovery",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobHandle": {
                "title": "JobHandle",
                "description": "What a caller holds to track a job over time: its identity, current state, latest known progress and attempt, and which control actions are available. `latest_attempt` is the job's attempt *N*, not a history: a `running` job reports the running attempt it executes under, a `succeeded` or `failed` job reports the finished attempt that produced that outcome, and a `queued` job either has never executed (no attempt at all) or reports the finished `failed`/`cancelled` attempt retained after an accepted `job.retry` scheduled recovery -- never a succeeded, running, queued, or unfinished one, since none of those describes a job waiting to start.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/jobs__JobIdentity",
                        "description": "Identity of this job.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "Current state of this job.",
                    },
                    "created_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this job was created.",
                    },
                    "updated_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this job's state was last observed to change.",
                    },
                    "control": {
                        "$ref": "#/$defs/jobs__JobControl",
                        "description": "Which control actions a caller may take on this job right now.",
                    },
                    "progress": {
                        "$ref": "#/$defs/jobs__JobProgress",
                        "description": "Latest known progress, while running.",
                    },
                    "latest_attempt": {
                        "$ref": "#/$defs/jobs__JobAttempt",
                        "description": "Most recent execution attempt.",
                    },
                },
                "required": [
                    "identity",
                    "state",
                    "created_at",
                    "updated_at",
                    "control",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobIdentity": {
                "title": "JobIdentity",
                "description": "The identity of one asynchronous job: what it is, which application operation started it, its immutable audit linkage, and, when applicable, which workspace it runs against.",
                "type": "object",
                "properties": {
                    "job_id": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque, server-issued identifier of this job.",
                    },
                    "job_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of work this job performs, such as `ingestion.import`.",
                    },
                    "originating_operation": {
                        "$ref": "#/$defs/envelopes__OperationName",
                        "description": "The application operation whose invocation started this job.",
                    },
                    "audit_reference": {
                        "$ref": "#/$defs/common__AuditReference",
                        "description": "Immutable reference to the audit record for the operation invocation that started this job.",
                    },
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this job runs against, when the job is workspace-scoped.",
                    },
                },
                "required": [
                    "job_id",
                    "job_kind",
                    "originating_operation",
                    "audit_reference",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobProgress": {
                "title": "JobProgress",
                "description": "A point-in-time progress statement for a running job.",
                "type": "object",
                "properties": {
                    "unit": {
                        "$ref": "#/$defs/jobs__JobProgressUnit",
                        "description": "What `completed_units`/`total_units` count, so the counters are interpretable without job-kind-specific knowledge.",
                    },
                    "completed_units": {
                        "type": "integer",
                        "description": "Units of work completed so far, counted in `unit`.",
                        "minimum": 0,
                    },
                    "total_units": {
                        "type": "integer",
                        "description": "Total units of work expected, when known in advance, counted in `unit`.",
                        "minimum": 0,
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable progress note. Not a stable interface.",
                        "maxLength": 2048,
                    },
                },
                "required": [
                    "unit",
                    "completed_units",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobProgressUnit": {
                "title": "JobProgressUnit",
                "description": "Open, dot-namespaced code naming what `JobProgress.completed_units`/`total_units` count, such as `item` or `byte` or `document`. Open by design so a compatible minor release can add units without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobRecoveryAvailability": {
                "title": "JobRecoveryAvailability",
                "description": "Open, dot-namespaced code naming, on a `JobHandle`, whether this job may be recovered right now, with three known values: `retryable` (a failed job that `job.retry` would run again), `resumable` (a cancelled job that `job.retry` would continue from its checkpoint), and `not_retryable` (a `job.retry` would be refused). `job.retry` is the single recovery operation and carries no action selector, so this code reports which recovery server state would choose rather than offering the caller a choice; what a particular `job.retry` did is reported by `JobRecoveryDisposition`. Open by design; an unrecognized value decodes and is preserved but never implies recovery is permitted, and carries no scheduler, worker, lease, checkpoint, or persistence detail.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobState": {
                "title": "JobState",
                "description": "Open, dot-namespaced code naming where a job stands in its lifecycle, such as `queued` or `running` or `succeeded` or `failed` or `cancelled`. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/jobs.schema.json#/$defs/JobEventsInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "JobEventsInput",
        "description": "Input for `job.events`: a bounded, snapshot-stable read of one job's ordered event stream. A request carrying no `page` starts a new pagination session and captures the job's current event count as that session's snapshot; a request carrying one continues the session that token names and can never widen it. Transport-level streaming is out of scope: this is a paged read, not a subscription. Workspace-scoped through the request envelope's selected workspace, so this payload never carries a second, independent workspace identifier.",
        "type": "object",
        "properties": {
            "job_id": {
                "$ref": "#/$defs/common__OpaqueToken",
                "description": "Opaque identifier of the job whose events to read.",
            },
            "limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Bounded maximum number of events to return in this page.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position from a prior page of the same pagination session. Absent means start a new session at the first page.",
            },
        },
        "required": [
            "job_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/jobs.schema.json#/$defs/JobEventsResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "JobEventsResult",
        "description": "Result of `job.events`: one page of a snapshot-stable event read. `snapshot_event_count` is the event count captured when this pagination session began, so the session's sequences are exactly `0 .. snapshot_event_count - 1` and events recorded after the snapshot never appear in it; the same count is repeated on every page of the session and never changes within one. A fresh tokenless request captures a new snapshot and may see more. Page events are strictly increasing, duplicate-free, and contiguous from the position the request continued from. `page` is always present: a continuation token means more of the snapshot remains, and no token means the snapshot is exhausted.",
        "type": "object",
        "properties": {
            "job_id": {
                "$ref": "#/$defs/common__OpaqueToken",
                "description": "Opaque identifier of the job these events belong to. Echoes the request.",
            },
            "events": {
                "type": "array",
                "description": "Events in this page, in ascending sequence order.",
                "items": {
                    "$ref": "#/$defs/jobs__JobEvent",
                },
                "maxItems": 1000,
            },
            "snapshot_event_count": {
                "type": "integer",
                "description": "Number of events captured when this pagination session began. Constant across every page of one session.",
                "minimum": 0,
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Position within this pagination session: a continuation token when more of the captured snapshot remains, and no token when it is exhausted.",
            },
        },
        "required": [
            "job_id",
            "events",
            "snapshot_event_count",
            "page",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "jobs__JobEvent": {
                "title": "JobEvent",
                "description": "One entry in a job's ordered event stream.",
                "type": "object",
                "properties": {
                    "sequence": {
                        "type": "integer",
                        "description": "Monotonically increasing ordinal of this event within the job.",
                        "minimum": 0,
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this event occurred.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "State the job was in when this event was recorded.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable event note. Not a stable interface.",
                        "maxLength": 2048,
                    },
                    "details": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Optional structured detail.",
                    },
                },
                "required": [
                    "sequence",
                    "occurred_at",
                    "state",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobState": {
                "title": "JobState",
                "description": "Open, dot-namespaced code naming where a job stands in its lifecycle, such as `queued` or `running` or `succeeded` or `failed` or `cancelled`. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/jobs.schema.json#/$defs/JobGetInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "JobGetInput",
        "description": "Input for `job.get`. Names one job. Workspace-scoped through the request envelope's selected workspace, so this payload never carries a second, independent workspace identifier.",
        "type": "object",
        "properties": {
            "job_id": {
                "$ref": "#/$defs/common__OpaqueToken",
                "description": "Opaque identifier of the job to read.",
            },
        },
        "required": [
            "job_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/jobs.schema.json#/$defs/JobGetResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "JobGetResult",
        "description": "Result of `job.get`: the current handle, plus the terminal result when the job has one. `terminal_result` is present exactly when `job.state` is a known terminal state, and it is closed against the handle it accompanies: identity and state match exactly, every attempt instant in the terminal history falls inside the handle's own `created_at`/`updated_at` lifetime, and the handle's `latest_attempt` is exactly the final attempt of that history (and is absent exactly when the history is). One read describes one job, never two disagreeing statements about it. An unknown state is preserved but implies nothing: a handle in a state this build has never seen carries no `terminal_result`, because this build cannot know whether that state is terminal.",
        "type": "object",
        "properties": {
            "job": {
                "$ref": "#/$defs/jobs__JobHandle",
                "description": "Current handle for this job.",
            },
            "terminal_result": {
                "$ref": "#/$defs/jobs__JobTerminalResult",
                "description": "The job's final outcome and complete attempt history, present exactly when the handle is in a known terminal state.",
            },
        },
        "required": [
            "job",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__AuditReference": {
                "title": "AuditReference",
                "description": "Bounded, non-empty server-issued reference to the audit record for a completed operation.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__DurationMs": {
                "title": "DurationMs",
                "description": "A bounded non-negative duration in milliseconds.",
                "type": "integer",
                "minimum": 0,
                "maximum": 86400000,
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "envelopes__OperationName": {
                "title": "OperationName",
                "description": "Dot-namespaced operation identifier such as `memory.get`. The name is all this shape states; what each name binds to -- its input and result schemas, and its scope, capability, completion, pagination, idempotency, mutation-precondition, audit and allowed-error posture -- is published per operation by `operations.schema.json`'s `x-omnivia-operation-catalogue`. The pattern admits any well-formed name, including ones no catalogue entry defines: whether a name is a v1 application operation is a semantic question (see `omnivia_core.contracts.v1.semantics_operations`), not a wire-shape one.",
                "type": "string",
                "minLength": 3,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+$(?![\\s\\S])",
            },
            "errors__ApiError": {
                "title": "ApiError",
                "description": "A single typed failure. The code and retry class are the contract; the message is not.",
                "type": "object",
                "properties": {
                    "code": {
                        "$ref": "#/$defs/errors__ErrorCode",
                        "description": "Stable failure code.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable explanation. Never parse it and never branch on it.",
                        "maxLength": 2048,
                    },
                    "retry_class": {
                        "$ref": "#/$defs/errors__RetryClass",
                        "description": "Retry semantics for this failure. Unknown values are treated as non-retryable.",
                    },
                    "retry_after_ms": {
                        "$ref": "#/$defs/common__DurationMs",
                        "description": "Minimum backoff before a retry is worth attempting, when the server can state one.",
                    },
                    "details": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Optional structured detail. Must never carry credentials.",
                    },
                },
                "required": [
                    "code",
                    "message",
                    "retry_class",
                ],
                "unevaluatedProperties": False,
            },
            "errors__ErrorCode": {
                "title": "ErrorCode",
                "description": "Stable machine-readable failure code. OPEN by design: this is a patterned string, not an enum, so compatible minor releases can add codes. Decoders must preserve unknown codes and must not map them onto a known code.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*$(?![\\s\\S])",
            },
            "errors__RetryClass": {
                "title": "RetryClass",
                "description": "How a caller may retry. OPEN by design, for the same reason as `ErrorCode`. An unrecognized retry class MUST fail safe as non-retryable: never infer that an unknown class is retryable.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*$(?![\\s\\S])",
            },
            "jobs__JobAttempt": {
                "title": "JobAttempt",
                "description": "One execution attempt of a job. A job that is retried has more than one attempt. An attempt exists because execution started, so `queued` is not an attempt state: waiting to run is a state of the *job*, not of an execution of it, and an attempt numbered against a job that never ran would make the attempt history unreadable. Within one job's history attempts are numbered `1..N` contiguously, never overlap, and only a `failed` or `cancelled` attempt may be followed by another one -- a `succeeded` attempt is final.",
                "type": "object",
                "properties": {
                    "attempt_number": {
                        "type": "integer",
                        "description": "1-based ordinal of this attempt.",
                        "minimum": 1,
                    },
                    "started_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this attempt started.",
                    },
                    "finished_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this attempt finished, when it has.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "State this attempt reached.",
                    },
                    "error": {
                        "$ref": "#/$defs/errors__ApiError",
                        "description": "The failure this attempt ended with, when it failed.",
                    },
                },
                "required": [
                    "attempt_number",
                    "started_at",
                    "state",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobCancellationAvailability": {
                "title": "JobCancellationAvailability",
                "description": "Open, dot-namespaced code naming, on a `JobHandle`, whether this job may be cancelled right now and where an already-requested cancellation stands, with four known values: `cancellable` (a `job.cancel` would be accepted), `cancellation_pending` (a cancellation is already requested and has not yet taken effect), `cancelled` (the job is already cancelled), and `not_cancellable` (a `job.cancel` would be refused). This is an availability statement about the job as observed, not the outcome of a control call: what a particular `job.cancel` did is reported by `JobCancellationDisposition`. Open by design; an unrecognized value decodes and is preserved but never implies cancellation is permitted, and carries no scheduler, worker, lease, or persistence detail.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobCancellationOutcome": {
                "title": "JobCancellationOutcome",
                "description": "The explicit outcome recorded when a job's terminal state is cancellation, distinguishing it from an ordinary success or failure.",
                "type": "object",
                "properties": {
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why the job was cancelled, such as `caller_requested` or `deadline_exceeded`.",
                    },
                },
                "required": [
                    "reason",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobControl": {
                "title": "JobControl",
                "description": "The control actions a caller may take on a job right now: cancellation and recovery. There are exactly two, because there are exactly two control operations -- `job.cancel` and `job.retry`. There is deliberately no `resume` member and no `job.resume` operation: retrying a failed job and resuming a cancelled resumable one are two readings of the same single recovery operation, chosen from server state rather than selected by the caller, so a separate resume disposition would have offered a control the contract does not have. Deliberately exposes only these caller-facing availabilities, never scheduler, worker, lease, checkpoint, or persistence detail.",
                "type": "object",
                "properties": {
                    "cancellation": {
                        "$ref": "#/$defs/jobs__JobCancellationAvailability",
                        "description": "Whether this job may be cancelled and where an already-requested cancellation stands.",
                    },
                    "recovery": {
                        "$ref": "#/$defs/jobs__JobRecoveryAvailability",
                        "description": "Whether this job may be recovered by `job.retry`, and which recovery that would be.",
                    },
                },
                "required": [
                    "cancellation",
                    "recovery",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobHandle": {
                "title": "JobHandle",
                "description": "What a caller holds to track a job over time: its identity, current state, latest known progress and attempt, and which control actions are available. `latest_attempt` is the job's attempt *N*, not a history: a `running` job reports the running attempt it executes under, a `succeeded` or `failed` job reports the finished attempt that produced that outcome, and a `queued` job either has never executed (no attempt at all) or reports the finished `failed`/`cancelled` attempt retained after an accepted `job.retry` scheduled recovery -- never a succeeded, running, queued, or unfinished one, since none of those describes a job waiting to start.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/jobs__JobIdentity",
                        "description": "Identity of this job.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "Current state of this job.",
                    },
                    "created_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this job was created.",
                    },
                    "updated_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this job's state was last observed to change.",
                    },
                    "control": {
                        "$ref": "#/$defs/jobs__JobControl",
                        "description": "Which control actions a caller may take on this job right now.",
                    },
                    "progress": {
                        "$ref": "#/$defs/jobs__JobProgress",
                        "description": "Latest known progress, while running.",
                    },
                    "latest_attempt": {
                        "$ref": "#/$defs/jobs__JobAttempt",
                        "description": "Most recent execution attempt.",
                    },
                },
                "required": [
                    "identity",
                    "state",
                    "created_at",
                    "updated_at",
                    "control",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobIdentity": {
                "title": "JobIdentity",
                "description": "The identity of one asynchronous job: what it is, which application operation started it, its immutable audit linkage, and, when applicable, which workspace it runs against.",
                "type": "object",
                "properties": {
                    "job_id": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque, server-issued identifier of this job.",
                    },
                    "job_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of work this job performs, such as `ingestion.import`.",
                    },
                    "originating_operation": {
                        "$ref": "#/$defs/envelopes__OperationName",
                        "description": "The application operation whose invocation started this job.",
                    },
                    "audit_reference": {
                        "$ref": "#/$defs/common__AuditReference",
                        "description": "Immutable reference to the audit record for the operation invocation that started this job.",
                    },
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this job runs against, when the job is workspace-scoped.",
                    },
                },
                "required": [
                    "job_id",
                    "job_kind",
                    "originating_operation",
                    "audit_reference",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobProgress": {
                "title": "JobProgress",
                "description": "A point-in-time progress statement for a running job.",
                "type": "object",
                "properties": {
                    "unit": {
                        "$ref": "#/$defs/jobs__JobProgressUnit",
                        "description": "What `completed_units`/`total_units` count, so the counters are interpretable without job-kind-specific knowledge.",
                    },
                    "completed_units": {
                        "type": "integer",
                        "description": "Units of work completed so far, counted in `unit`.",
                        "minimum": 0,
                    },
                    "total_units": {
                        "type": "integer",
                        "description": "Total units of work expected, when known in advance, counted in `unit`.",
                        "minimum": 0,
                    },
                    "message": {
                        "type": "string",
                        "description": "Human-readable progress note. Not a stable interface.",
                        "maxLength": 2048,
                    },
                },
                "required": [
                    "unit",
                    "completed_units",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobProgressUnit": {
                "title": "JobProgressUnit",
                "description": "Open, dot-namespaced code naming what `JobProgress.completed_units`/`total_units` count, such as `item` or `byte` or `document`. Open by design so a compatible minor release can add units without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobRecoveryAvailability": {
                "title": "JobRecoveryAvailability",
                "description": "Open, dot-namespaced code naming, on a `JobHandle`, whether this job may be recovered right now, with three known values: `retryable` (a failed job that `job.retry` would run again), `resumable` (a cancelled job that `job.retry` would continue from its checkpoint), and `not_retryable` (a `job.retry` would be refused). `job.retry` is the single recovery operation and carries no action selector, so this code reports which recovery server state would choose rather than offering the caller a choice; what a particular `job.retry` did is reported by `JobRecoveryDisposition`. Open by design; an unrecognized value decodes and is preserved but never implies recovery is permitted, and carries no scheduler, worker, lease, checkpoint, or persistence detail.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobState": {
                "title": "JobState",
                "description": "Open, dot-namespaced code naming where a job stands in its lifecycle, such as `queued` or `running` or `succeeded` or `failed` or `cancelled`. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "jobs__JobTerminalCancellation": {
                "title": "JobTerminalCancellation",
                "description": "The final outcome of a job that was cancelled. Carries `cancellation` and never `result` or `error`. `attempts` may be empty, and only here: a job cancelled while still queued never executed, so it has no attempt to report. When it does carry attempts, the final one is the `cancelled` attempt that ended it and finished when the job did.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/jobs__JobIdentity",
                        "description": "Identity of this job.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "Terminal state the job reached, such as `cancelled`.",
                    },
                    "finished_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the job reached its terminal state.",
                    },
                    "attempts": {
                        "type": "array",
                        "description": "Every execution attempt this job made, in order.",
                        "items": {
                            "$ref": "#/$defs/jobs__JobAttempt",
                        },
                        "maxItems": 256,
                    },
                    "cancellation": {
                        "$ref": "#/$defs/jobs__JobCancellationOutcome",
                        "description": "The explicit cancellation outcome.",
                    },
                },
                "required": [
                    "identity",
                    "state",
                    "finished_at",
                    "attempts",
                    "cancellation",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobTerminalFailure": {
                "title": "JobTerminalFailure",
                "description": "The final outcome of a job that failed. Carries `error` and never `result` or `cancellation`. `attempts` is non-empty -- a job cannot fail without having executed -- and `error` is exactly the final attempt's own `error`: the failure that ended the last attempt is the failure that ended the job, and two spellings of it that could disagree would leave a caller unable to say which one is the outcome.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/jobs__JobIdentity",
                        "description": "Identity of this job.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "Terminal state the job reached, such as `failed`.",
                    },
                    "finished_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the job reached its terminal state.",
                    },
                    "attempts": {
                        "type": "array",
                        "description": "Every execution attempt this job made, in order.",
                        "items": {
                            "$ref": "#/$defs/jobs__JobAttempt",
                        },
                        "maxItems": 256,
                    },
                    "error": {
                        "$ref": "#/$defs/errors__ApiError",
                        "description": "The terminal failure.",
                    },
                },
                "required": [
                    "identity",
                    "state",
                    "finished_at",
                    "attempts",
                    "error",
                ],
                "unevaluatedProperties": False,
            },
            "jobs__JobTerminalResult": {
                "title": "JobTerminalResult",
                "description": "The final outcome of a job once it has reached a terminal state, with the complete attempt history that led there. Exactly one of a success, a failure, or a cancellation, never a mix: each branch closes its property set and carries a unique required discriminator (`result`, `error`, or `cancellation`), so a payload combining or omitting all three matches no branch.",
                "oneOf": [
                    {
                        "$ref": "#/$defs/jobs__JobTerminalSuccess",
                    },
                    {
                        "$ref": "#/$defs/jobs__JobTerminalFailure",
                    },
                    {
                        "$ref": "#/$defs/jobs__JobTerminalCancellation",
                    },
                ],
            },
            "jobs__JobTerminalSuccess": {
                "title": "JobTerminalSuccess",
                "description": "The final outcome of a job that succeeded. Carries `result` and never `error` or `cancellation`. Terminal success is typed rather than opaque: `result_kind` names which frozen result shape `result` carries, so a caller reads a success payload by matching a declared kind instead of guessing from the job kind. `result` stays an opaque JSON object in this document because JSON Schema cannot bind it to a per-kind shape within the subset the generator supports; `result_kind` and `semantics_jobs` (`omnivia_core.contracts.v1.semantics_jobs`) still validate the frozen result-kind mapping. The operation catalogue additionally binds a job-starting operation to its terminal result schema through `OperationJobMetadata.terminal_result_schema_ref`. The one kind frozen in v1 is `import_completion`: `import.start` binds it to `ImportCompletionResult`.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/jobs__JobIdentity",
                        "description": "Identity of this job.",
                    },
                    "state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "Terminal state the job reached, such as `succeeded`.",
                    },
                    "finished_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the job reached its terminal state.",
                    },
                    "attempts": {
                        "type": "array",
                        "description": "Every execution attempt this job made, in order.",
                        "items": {
                            "$ref": "#/$defs/jobs__JobAttempt",
                        },
                        "maxItems": 256,
                    },
                    "result_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming which frozen result shape `result` carries, such as `import_completion`. Open by design; an unrecognized kind decodes and is preserved, but a caller must not interpret `result` under a kind it does not know.",
                    },
                    "result": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "The success payload, in the shape `result_kind` names. Opaque only in this document: a `result_kind` of `import_completion` makes it exactly an `ImportCompletionResult`.",
                    },
                },
                "required": [
                    "identity",
                    "state",
                    "finished_at",
                    "attempts",
                    "result_kind",
                    "result",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeSearchInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeSearchInput",
        "description": "Input for `knowledge.search`. Workspace-scoped: the workspace is the request envelope's selected workspace; this payload never carries a second, independent workspace identifier. Absent `view` defaults to `current_canonical`; only an explicit `view` selector may request `candidates` or `history`, so a caller can never receive candidate, rejected, superseded, or otherwise non-canonical governed knowledge by omission.",
        "type": "object",
        "properties": {
            "query": {
                "$ref": "#/$defs/memory__MemoryQuery",
                "description": "Normalized search query.",
            },
            "order": {
                "$ref": "#/$defs/memory__MemorySearchOrder",
                "description": "Requested result order. Absent means the server's default order.",
            },
            "view": {
                "$ref": "#/$defs/memory__GovernedRecordView",
                "description": "Which slice of records' versions to consider. Absent defaults to `current_canonical`; requesting `candidates` or `history` requires this field to be set explicitly.",
            },
            "record_type": {
                "$ref": "#/$defs/memory__GovernedRecordType",
                "description": "Restrict results to this record type, when set.",
            },
            "domain_scope": {
                "$ref": "#/$defs/memory__RecordDomainScope",
                "description": "Restrict results to this domain scope, when set.",
            },
            "limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Bounded maximum number of records to return in this page.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position from a prior page, when paging.",
            },
        },
        "required": [
            "query",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__GovernedRecordView": {
                "title": "GovernedRecordView",
                "description": "Open, dot-namespaced code selecting which slice of a governed record's versions a read considers: `current_canonical` (the single active accepted version, the default when this field is absent), `candidates` (proposed/candidate versions not yet accepted), or `history` (every version, including superseded ones). Open by design so a compatible minor release can add views without breaking existing decoders. Default resolution when absent is a semantic concern (see `omnivia_core.contracts.v1.semantics`), not a wire-shape one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__MemoryQuery": {
                "title": "MemoryQuery",
                "description": "A caller-supplied, normalized search query for `memory.search`. Normalization (case-folding, whitespace, tokenization) is caller-side; this document defines no normalization algorithm.",
                "type": "string",
                "minLength": 1,
                "maxLength": 4096,
            },
            "memory__MemorySearchOrder": {
                "title": "MemorySearchOrder",
                "description": "Open, dot-namespaced code naming how `memory.search` results are ordered, such as `relevance` or `recency`. Open by design so a compatible minor release can add orders without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeSearchResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeSearchResult",
        "description": "Result of `knowledge.search`. When the request's `view` was absent or `current_canonical`, every returned record must be the exact accepted, current, canonical version; no candidate, rejected, superseded, or non-canonical-layer record may appear.",
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "description": "Governed records in this page, ordered per the request's `order`.",
                "items": {
                    "$ref": "#/$defs/memory__GovernedRecord",
                },
                "maxItems": 500,
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position for the next page, absent on the last page.",
            },
        },
        "required": [
            "records",
            "page",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "memory__GovernedRecord": {
                "title": "GovernedRecord",
                "description": "A provider-neutral governed record: which workspace it belongs to, what kind of record it is, its domain scope and authority level, its full L0-L4 governance, temporal, evidence, and provenance envelope, and its opaque JSON content. Carries no reference to, and is not a substitute for, any repo-local `Memory`, `MemoryFact`, or `SourceRef` domain class.",
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this record belongs to.",
                    },
                    "record_type": {
                        "$ref": "#/$defs/memory__GovernedRecordType",
                        "description": "What kind of governed record this is.",
                    },
                    "domain_scope": {
                        "$ref": "#/$defs/memory__RecordDomainScope",
                        "description": "Non-empty domain/record classification this record is filed under. Every governed record carries exactly one; a caller may propose one through `memory.create`, but the server is always the final authority on what is actually stored here. Distinct from caller-authorization `Scope`.",
                    },
                    "authority_level": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the authority level this record's governance decision currently carries, such as `proposed` or `reviewed` or `canonical`. Server-owned: no `memory.create` input field lets a caller assert this directly.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the reviewer or policy that produced this record's current governance decision, when one has been recorded. Absent when no reviewer/policy decision applies yet, such as a freshly proposed record.",
                    },
                    "provenance": {
                        "$ref": "#/$defs/records__RecordProvenance",
                        "description": "Identity, governance layer/state/currentness, temporal metadata, history, and evidence for this record version.",
                    },
                    "content": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Opaque governed content this record carries.",
                    },
                },
                "required": [
                    "workspace_id",
                    "record_type",
                    "domain_scope",
                    "authority_level",
                    "provenance",
                    "content",
                ],
                "unevaluatedProperties": False,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__CandidateAssertion": {
                "title": "CandidateAssertion",
                "description": "Who is asserting a governed record's claim, when, and on what evidence, plus the validity window they propose for it. This is caller-supplied provenance for the claim -- carried into `memory.create` and `record.supersede` inputs, and preserved on the resulting record's `RecordProvenance` -- not the server-owned governance decision: it never carries authority level, reviewer/policy identity, or any other field a least-authority-escalating mutation input is forbidden from carrying. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system asserting this candidate.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "actor_role": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the role the actor asserted this candidate under.",
                    },
                    "asserted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the actor asserted this candidate.",
                    },
                    "proposed_valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the validity window the caller proposes for this candidate, when known. The server remains the final authority on the validity window actually stored.",
                    },
                    "proposed_valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the validity window the caller proposes for this candidate, when bounded. The server remains the final authority on the validity window actually stored.",
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Concrete evidence substantiating this assertion. May be empty only when the enclosing input's `evidence_disposition` explicitly excuses it; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "actor_role",
                    "asserted_at",
                    "evidence",
                ],
                "unevaluatedProperties": False,
            },
            "records__CandidateExtractionMetadata": {
                "title": "CandidateExtractionMetadata",
                "description": "Optional provenance about the automated extractor that produced a governed record's claim, when one did. Absent entirely for a claim a human asserted directly. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "extractor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the extractor that produced this candidate.",
                    },
                    "extractor_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the extractor that produced this candidate, when known.",
                    },
                    "model_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the model the extractor used, when known.",
                    },
                    "prompt_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the prompt the extractor used, when known.",
                    },
                    "extracted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the extractor produced this candidate.",
                    },
                    "confidence": {
                        "type": "number",
                        "description": "The extractor's self-reported confidence in this candidate, on a 0-1 scale, when known.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "reconciliation_state": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this candidate's reconciliation/deduplication state against prior extractions, such as `novel` or `duplicate` or `merged`, when the extractor determined one. Open by design; an unrecognized value must be preserved, not coerced to a known one, and must never widen this candidate's authority.",
                    },
                },
                "required": [
                    "extractor_id",
                    "extracted_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__EvidenceDisposition": {
                "title": "EvidenceDisposition",
                "description": "Open, dot-namespaced code stating whether concrete evidence is actually available for a record, such as `available` or `unavailable` or `redacted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__EvidenceReference": {
                "title": "EvidenceReference",
                "description": "A concrete piece of evidence supporting one claim in a record.",
                "type": "object",
                "properties": {
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "The source this evidence was drawn from.",
                    },
                    "span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Addressable position within the source this evidence was drawn from, when known.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt from the source substantiating the claim. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "source",
                ],
                "unevaluatedProperties": False,
            },
            "records__GovernanceLayer": {
                "title": "GovernanceLayer",
                "description": "Open, dot-namespaced code naming the knowledge-governance layer a record belongs to: `l0` (raw evidence), `l1` (candidate observations), `l2` (governed records / canonical knowledge), `l3` (context models), or `l4` (organisational model). Distinct from workspace scope, which is a caller-facing tenancy boundary, not a knowledge-governance layer. Open by design so a compatible minor release can add layers without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__GovernanceState": {
                "title": "GovernanceState",
                "description": "Open, dot-namespaced code naming a record's position in its own governance workflow, such as `proposed` or `candidate` or `accepted` or `rejected`. Distinct from `GovernanceLayer` (which namespace a record belongs to) and `RecordCurrentness` (whether this version is the active one): a record can be `accepted` and still later superseded, or `proposed` and never adopted. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__ProvenanceEntry": {
                "title": "ProvenanceEntry",
                "description": "One step in a record's history: who or what did what, when, and -- for a governance transition -- the explicit rationale it was taken under.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system that performed this action.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "action": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what happened, such as `created` or `modified` or `superseded`.",
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this action occurred.",
                    },
                    "reason_code": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this action was taken, carried over verbatim from the `GovernanceRationale.reason_code` the transition was requested under. Absent on ordinary non-governance history, which never carries a rationale; a governance-transition event must carry it, and requiring that is a semantic-validation concern, not a wire-shape one.",
                    },
                    "reason_comment": {
                        "type": "string",
                        "description": "Bounded human-readable elaboration, carried over verbatim from the requesting `GovernanceRationale.comment`. Absent exactly when that comment was absent. Not a stable interface.",
                        "maxLength": 2048,
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Evidence supporting this action, when applicable. Bounded at the same 256 items `CandidateAssertion.evidence` is, and deliberately so: a `record.supersede` transition appends exactly one event whose evidence must equal the replacement claim's complete assertion evidence, so a lower bound here would make an otherwise valid replacement impossible to record.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "action",
                    "occurred_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordCurrentness": {
                "title": "RecordCurrentness",
                "description": "Open, dot-namespaced code naming whether a record version is the active one, such as `current` or `superseded` or `retracted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "records__RecordIdentity": {
                "title": "RecordIdentity",
                "description": "The identity, version, governance layer, governance state, and currentness of one record version.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier stable across every version of this record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "Opaque version of this specific revision.",
                    },
                    "layer": {
                        "$ref": "#/$defs/records__GovernanceLayer",
                        "description": "Governance layer this record belongs to.",
                    },
                    "governance_state": {
                        "$ref": "#/$defs/records__GovernanceState",
                        "description": "This record version's position in its own governance workflow, independent of `layer` and `currentness`.",
                    },
                    "currentness": {
                        "$ref": "#/$defs/records__RecordCurrentness",
                        "description": "Whether this version is the active one.",
                    },
                    "supersedes": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The earlier record version this version replaces, when this version is itself the newer one.",
                    },
                    "superseded_by": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The newer record version that replaced this one, present when `currentness` marks this version as superseded.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                    "layer",
                    "governance_state",
                    "currentness",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordProvenance": {
                "title": "RecordProvenance",
                "description": "The full provenance envelope for one record version: identity, temporal metadata, its authoring history, the sources it draws on, and the caller-supplied assertion/extraction lineage the claim in this version came from. `assertion`/`extraction` are structurally optional so a record written before they existed still decodes, but a governance transition that replaces or carries forward a claim must bind them; enforcing that is a semantic-validation concern, not a wire-shape one.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/records__RecordIdentity",
                        "description": "Identity, version, governance layer, and currentness of this record.",
                    },
                    "temporal": {
                        "$ref": "#/$defs/records__RecordTemporalMetadata",
                        "description": "Observed, ingested, recorded, and valid time for this record.",
                    },
                    "history": {
                        "type": "array",
                        "description": "Ordered, append-only history of actions that produced this record version. Deliberately carries no `maxItems`: history is never erased or rewritten, and every governance transition appends exactly one event, so any finite inline cap would eventually make a previously valid record impossible to transition -- and raising the cap only postpones that contradiction. Bounding a response's size is a transport/operation concern, handled outside this inline provenance invariant, never by dropping, compacting, or summarising audit history.",
                        "items": {
                            "$ref": "#/$defs/records__ProvenanceEntry",
                        },
                    },
                    "evidence_disposition": {
                        "$ref": "#/$defs/records__EvidenceDisposition",
                        "description": "Whether concrete evidence is actually available for this record. `sources` may be empty only when this disposition explicitly states evidence is unavailable; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                    },
                    "sources": {
                        "type": "array",
                        "description": "Sources this record draws on, independent of any single history entry's evidence. May be empty only when `evidence_disposition` explicitly states evidence is unavailable.",
                        "items": {
                            "$ref": "#/$defs/records__SourceReference",
                        },
                        "maxItems": 256,
                    },
                    "assertion": {
                        "$ref": "#/$defs/records__CandidateAssertion",
                        "description": "Who asserted the claim this version carries, when, on what evidence, and the validity window they proposed. Preserved verbatim from the `memory.create` or `record.supersede` input that supplied the claim, so candidate/replacement lineage survives every governance transition.",
                    },
                    "extraction": {
                        "$ref": "#/$defs/records__CandidateExtractionMetadata",
                        "description": "Provenance of the automated extractor that produced the claim this version carries, when one did. Absent for a claim a human asserted directly.",
                    },
                },
                "required": [
                    "identity",
                    "temporal",
                    "history",
                    "evidence_disposition",
                    "sources",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordTemporalMetadata": {
                "title": "RecordTemporalMetadata",
                "description": "The distinct instants a governed record's lifecycle turns on: when the underlying fact occurred in the world, when it was observed, when the system ingested it, when this version was persisted, the window it is asserted valid for, and when it was superseded.",
                "type": "object",
                "properties": {
                    "event_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact occurred in the world (source/event time), when distinguishable from `observed_at`.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact was observed to be true in the world, when known.",
                    },
                    "ingested_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the system first ingested the fact behind this record.",
                    },
                    "recorded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this specific version was persisted.",
                    },
                    "valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the window this record is asserted valid for, when bounded.",
                    },
                    "valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the window this record is asserted valid for, when bounded.",
                    },
                    "superseded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this record version was superseded by a newer version, present only once superseded.",
                    },
                },
                "required": [
                    "ingested_at",
                    "recorded_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordVersion": {
                "title": "RecordVersion",
                "description": "Opaque, server-issued version marker of one specific revision of a record. Clients must round-trip it verbatim and must never parse it.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceSpan": {
                "title": "SourceSpan",
                "description": "An addressable position within a source: a pointer plus an optional character span, so evidence can be pinpointed within a source rather than only referencing the source as a whole.",
                "type": "object",
                "properties": {
                    "pointer": {
                        "type": "string",
                        "description": "Locator within the source, such as a JSON Pointer, XPath, byte offset path, or line reference.",
                        "maxLength": 2048,
                    },
                    "start_offset": {
                        "type": "integer",
                        "description": "Start of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                    "end_offset": {
                        "type": "integer",
                        "description": "End of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "pointer",
                ],
                "unevaluatedProperties": False,
            },
            "records__SupersessionReference": {
                "title": "SupersessionReference",
                "description": "A direction-neutral pointer from one record version to another related record version. The direction of the relationship comes entirely from which field on `RecordIdentity` carries it (`supersedes` vs `superseded_by`); this DTO itself states only which record and version, and why.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the related record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The specific related version, when known.",
                    },
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this supersession relationship exists.",
                    },
                },
                "required": [
                    "record_id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareDecideInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareDecideInput",
        "description": "Input for `knowledge.share.decide`. An owner of the share's source Project accepts it or revokes it. An acceptance must come from an owner other than the proposer and only while the shared version is still sealed, canonical, accepted and unsuperseded; a revocation is only recorded against an accepted share. The source Project is read from the share, never from this payload. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The share to decide.",
            },
            "decision": {
                "$ref": "#/$defs/knowledge__KnowledgeShareDecision",
                "description": "Whether to accept or revoke the share.",
            },
        },
        "required": [
            "share_id",
            "decision",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "knowledge__KnowledgeShareDecision": {
                "title": "KnowledgeShareDecision",
                "description": "The two owner decisions a knowledge share can carry: `accepted` makes the share eligible for its recipient Project, and `revoked` withdraws that eligibility for every later read. Closed: no third decision exists, and a revocation is only recorded against a share that was accepted.",
                "type": "string",
                "enum": [
                    "accepted",
                    "revoked",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareDecideResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareDecideResult",
        "description": "Result of `knowledge.share.decide`: the decision as recorded and the state the share now holds. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The share decided.",
            },
            "decision": {
                "$ref": "#/$defs/knowledge__KnowledgeShareDecision",
                "description": "The decision recorded.",
            },
            "state": {
                "$ref": "#/$defs/knowledge__KnowledgeShareState",
                "description": "The state the share holds after the decision.",
            },
            "decided_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core recorded the decision.",
            },
        },
        "required": [
            "share_id",
            "decision",
            "state",
            "decided_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "knowledge__KnowledgeShareDecision": {
                "title": "KnowledgeShareDecision",
                "description": "The two owner decisions a knowledge share can carry: `accepted` makes the share eligible for its recipient Project, and `revoked` withdraws that eligibility for every later read. Closed: no third decision exists, and a revocation is only recorded against a share that was accepted.",
                "type": "string",
                "enum": [
                    "accepted",
                    "revoked",
                ],
            },
            "knowledge__KnowledgeShareState": {
                "title": "KnowledgeShareState",
                "description": "Where one knowledge share stands, derived from its decisions on every read and never stored as a flag. `proposed` has no decision and grants its recipient nothing, `accepted` is eligible, and `revoked` was accepted and is no longer eligible.",
                "type": "string",
                "enum": [
                    "proposed",
                    "accepted",
                    "revoked",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareLineageInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareLineageInput",
        "description": "Input for `knowledge.share.lineage`. An owner of the share's source Project reads the share and every decision recorded against it, revoked ones included. Historical lineage stays readable after revocation. A recipient is not a source owner and cannot read it. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The share whose lineage is read.",
            },
        },
        "required": [
            "share_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareLineageResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareLineageResult",
        "description": "Result of `knowledge.share.lineage`: the share, the state its decisions currently derive, and every decision in the order it was recorded.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The share this result describes.",
            },
            "source_project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project that owns the shared record, as the server's Project binding states it.",
            },
            "recipient_project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one Project the share is addressed to.",
            },
            "record_id": {
                "$ref": "#/$defs/records__RecordId",
                "description": "The governed record shared.",
            },
            "governed_record_version_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one sealed, canonical, accepted governed version the share is bound to.",
            },
            "content_digest": {
                "$ref": "#/$defs/jobs__ContentChecksum",
                "description": "The digest of that version's content, which a recipient read must still find unchanged.",
            },
            "state": {
                "$ref": "#/$defs/knowledge__KnowledgeShareState",
                "description": "The state the recorded decisions derive.",
            },
            "proposed_by": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The principal that proposed the share.",
            },
            "decisions": {
                "type": "array",
                "items": {
                    "$ref": "#/$defs/knowledge__KnowledgeShareDecisionRecord",
                },
                "description": "Every decision recorded against the share, accepted and revoked, in the order recorded.",
            },
        },
        "required": [
            "share_id",
            "source_project_id",
            "recipient_project_id",
            "record_id",
            "governed_record_version_id",
            "content_digest",
            "state",
            "proposed_by",
            "decisions",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "knowledge__KnowledgeShareDecision": {
                "title": "KnowledgeShareDecision",
                "description": "The two owner decisions a knowledge share can carry: `accepted` makes the share eligible for its recipient Project, and `revoked` withdraws that eligibility for every later read. Closed: no third decision exists, and a revocation is only recorded against a share that was accepted.",
                "type": "string",
                "enum": [
                    "accepted",
                    "revoked",
                ],
            },
            "knowledge__KnowledgeShareDecisionRecord": {
                "title": "KnowledgeShareDecisionRecord",
                "description": "One decision recorded against a share, kept after a later revocation so a source owner can still read how the share was authorised.",
                "type": "object",
                "properties": {
                    "decision": {
                        "$ref": "#/$defs/knowledge__KnowledgeShareDecision",
                        "description": "The decision recorded.",
                    },
                    "decided_by": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The principal that recorded the decision, as the server authenticated it.",
                    },
                    "decided_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When Core recorded the decision.",
                    },
                },
                "required": [
                    "decision",
                    "decided_by",
                    "decided_at",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__KnowledgeShareState": {
                "title": "KnowledgeShareState",
                "description": "Where one knowledge share stands, derived from its decisions on every read and never stored as a flag. `proposed` has no decision and grants its recipient nothing, `accepted` is eligible, and `revoked` was accepted and is no longer eligible.",
                "type": "string",
                "enum": [
                    "proposed",
                    "accepted",
                    "revoked",
                ],
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareProposeInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareProposeInput",
        "description": "Input for `knowledge.share.propose`. An owner of the Project that holds a governed record proposes sharing that record's current sealed, canonical version with one other Project. The source Project is never stated here: the server derives it from the record's own domain scope and the Project bindings it holds, and refuses a caller that is not a bound owner of that Project. Naming a recipient grants nothing; the share is eligible only after a different owner accepts it. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The caller-chosen identity of this share. Proposing the same share again under the same identity is an honest replay; a different proposal under it is a conflict.",
            },
            "record_id": {
                "$ref": "#/$defs/records__RecordId",
                "description": "The governed record whose current canonical version is proposed for sharing.",
            },
            "recipient_project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project the share is addressed to. It must be a Project the server binds, and it must not be the source Project.",
            },
        },
        "required": [
            "share_id",
            "record_id",
            "recipient_project_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareProposeResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareProposeResult",
        "description": "Result of `knowledge.share.propose`: the share as recorded, still `proposed`. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The share this result describes.",
            },
            "source_project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project that owns the shared record, as the server's Project binding states it.",
            },
            "recipient_project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one Project the share is addressed to.",
            },
            "record_id": {
                "$ref": "#/$defs/records__RecordId",
                "description": "The governed record shared.",
            },
            "governed_record_version_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one sealed, canonical, accepted governed version the share is bound to.",
            },
            "content_digest": {
                "$ref": "#/$defs/jobs__ContentChecksum",
                "description": "The digest of that version's content, which a recipient read must still find unchanged.",
            },
            "state": {
                "$ref": "#/$defs/knowledge__KnowledgeShareState",
                "description": "Always `proposed` on this result: proposing grants the recipient nothing.",
            },
            "proposed_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core recorded the proposal.",
            },
        },
        "required": [
            "share_id",
            "source_project_id",
            "recipient_project_id",
            "record_id",
            "governed_record_version_id",
            "content_digest",
            "state",
            "proposed_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "knowledge__KnowledgeShareState": {
                "title": "KnowledgeShareState",
                "description": "Where one knowledge share stands, derived from its decisions on every read and never stored as a flag. `proposed` has no decision and grants its recipient nothing, `accepted` is eligible, and `revoked` was accepted and is no longer eligible.",
                "type": "string",
                "enum": [
                    "proposed",
                    "accepted",
                    "revoked",
                ],
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareReadInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareReadInput",
        "description": "Input for `knowledge.share.read`. A member of the recipient Project reads the one governed version a share makes eligible. The recipient Project is never stated here: the server reads it from the share and requires the caller to be bound to it. Possessing a share identifier, holding a broad knowledge-read grant, belonging to the workspace, or having read the share before confers nothing: eligibility is re-derived from the accepted and revoked decisions and the shared version's currentness on every call. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The share to read.",
            },
        },
        "required": [
            "share_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/KnowledgeShareReadResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "KnowledgeShareReadResult",
        "description": "Result of `knowledge.share.read`: the shared version's identity, its digest and its content, served only while the share is accepted, unrevoked and still points at the sealed version it was proposed under.",
        "type": "object",
        "properties": {
            "share_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The share this result describes.",
            },
            "source_project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project that owns the shared record, as the server's Project binding states it.",
            },
            "recipient_project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one Project the share is addressed to.",
            },
            "record_id": {
                "$ref": "#/$defs/records__RecordId",
                "description": "The governed record shared.",
            },
            "governed_record_version_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one sealed, canonical, accepted governed version the share is bound to.",
            },
            "content_digest": {
                "$ref": "#/$defs/jobs__ContentChecksum",
                "description": "The digest of that version's content, which a recipient read must still find unchanged.",
            },
            "domain_scope": {
                "$ref": "#/$defs/memory__RecordDomainScope",
                "description": "The domain scope the shared record was created in, which the source Project's binding must still own.",
            },
            "content": {
                "type": "object",
                "description": "The sealed version's content, exactly as the governed record holds it; `content_digest` is the digest of this content.",
            },
        },
        "required": [
            "share_id",
            "source_project_id",
            "recipient_project_id",
            "record_id",
            "governed_record_version_id",
            "content_digest",
            "domain_scope",
            "content",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/OutcomeRequestCreateInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "OutcomeRequestCreateInput",
        "description": "Input for `outcome.request.create`. The caller asks for an outcome against one stored task-context export, carrying a bounded natural-language objective verbatim. The export is named by identifier only. The workspace and the requesting principal are the authenticated caller's, and the export must be in this workspace, recorded under the current fencing generation and produced under the policy this build serves.",
        "type": "object",
        "properties": {
            "objective": {
                "type": "string",
                "minLength": 1,
                "description": "The objective, kept verbatim. It must not be empty and must fit the Core byte bound.",
            },
            "export_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The export this request is made against.",
            },
            "admission": {
                "$ref": "#/$defs/knowledge__OutcomeAdmission",
                "description": "Optional structured admission. Absent for a legacy request. When present, it is one closed reviewed summary and its claimed identity, and Core admits the request only if every declared fact holds at the time of the request.",
            },
        },
        "required": [
            "objective",
            "export_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "knowledge__AdmissionAdapter": {
                "title": "AdmissionAdapter",
                "description": "The adapter that produced the summary. Only `dev-task-admission` is accepted.",
                "type": "string",
                "enum": [
                    "dev-task-admission",
                ],
            },
            "knowledge__AdmissionAppContext": {
                "title": "AdmissionAppContext",
                "description": "The typed initiating App context of an admission: which App asked for the outcome, and from which surface.",
                "type": "object",
                "properties": {
                    "appId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The initiating App.",
                    },
                    "surfaceId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The App surface the outcome was requested from.",
                    },
                },
                "required": [
                    "appId",
                    "surfaceId",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionBindingStatus": {
                "title": "AdmissionBindingStatus",
                "description": "The status of the declared bindings. Dev declares them and does not verify them; Core checks them itself.",
                "type": "string",
                "enum": [
                    "declared-not-verified",
                ],
            },
            "knowledge__AdmissionBudgets": {
                "title": "AdmissionBudgets",
                "description": "The explicit budgets of an admission and the estimator they are sized with. The serialized summary must fit both.",
                "type": "object",
                "properties": {
                    "tokenBudget": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4000000,
                        "description": "The token budget for the outcome.",
                    },
                    "byteBudget": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 16777216,
                        "description": "The byte budget for the outcome.",
                    },
                    "tokenEstimator": {
                        "$ref": "#/$defs/knowledge__AdmissionTokenEstimator",
                        "description": "The estimator the budgets use.",
                    },
                },
                "required": [
                    "tokenBudget",
                    "byteBudget",
                    "tokenEstimator",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionDeclaredBindings": {
                "title": "AdmissionDeclaredBindings",
                "description": "The Project, Workspace, Work and source facts a summary declares. Declared, not verified: Core checks each one against its own bindings before it admits anything.",
                "type": "object",
                "properties": {
                    "projectId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The Core Project the outcome is made for.",
                    },
                    "workspaceId": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "The Workspace the outcome belongs to. It must be the authenticated caller's Workspace.",
                    },
                    "workId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The Work within the Project.",
                    },
                    "sourceTarget": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 512,
                        "description": "The source target the Work reads from. Opaque to Core, and bound by the Project's admission bindings.",
                    },
                    "sourceRevision": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The immutable revision of the source target the Work reads.",
                    },
                    "expectedContextGeneration": {
                        "$ref": "#/$defs/knowledge__ProjectContextToken",
                        "description": "The Project context generation the summary was reviewed against. It must equal the active generation.",
                    },
                },
                "required": [
                    "projectId",
                    "workspaceId",
                    "workId",
                    "sourceTarget",
                    "sourceRevision",
                    "expectedContextGeneration",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionDisposition": {
                "title": "AdmissionDisposition",
                "description": "The disposition of a summary: it is a draft for review, never an accepted outcome.",
                "type": "string",
                "enum": [
                    "draft-for-review",
                ],
            },
            "knowledge__AdmissionExecutionState": {
                "title": "AdmissionExecutionState",
                "description": "The execution state of a summary. A summary never authorizes execution.",
                "type": "string",
                "enum": [
                    "not-authorized",
                ],
            },
            "knowledge__AdmissionIdentity": {
                "title": "AdmissionIdentity",
                "description": "The canonical identity of an admission summary: the lowercase hexadecimal SHA-256 of the summary's canonical JSON.",
                "type": "string",
                "minLength": 64,
                "maxLength": 64,
            },
            "knowledge__AdmissionRevision": {
                "title": "AdmissionRevision",
                "description": "The revision of the reviewed admission summary. It is the positive integer that identity covers. Any integer below 1 is refused.",
                "type": "integer",
                "minimum": 1,
                "maximum": 9007199254740991,
            },
            "knowledge__AdmissionRoleStatus": {
                "title": "AdmissionRoleStatus",
                "description": "The status of the declared roles. They are claims and never authenticate the caller.",
                "type": "string",
                "enum": [
                    "declared-not-authenticated",
                ],
            },
            "knowledge__AdmissionRoles": {
                "title": "AdmissionRoles",
                "description": "The three accountable principals a summary declares. Each is a claim that Core checks against the Project's bindings. None is an identity for the caller.",
                "type": "object",
                "properties": {
                    "owner": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable owner declared for the outcome.",
                    },
                    "executor": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable executor declared for the outcome.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable reviewer declared for the outcome.",
                    },
                },
                "required": [
                    "owner",
                    "executor",
                    "reviewer",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionScope": {
                "title": "AdmissionScope",
                "description": "One requested scope of an admitted outcome, from the closed vocabulary Core defines.",
                "type": "string",
                "enum": [
                    "read",
                    "prepare",
                    "execute",
                ],
            },
            "knowledge__AdmissionScopeStatus": {
                "title": "AdmissionScopeStatus",
                "description": "The status of the requested scopes. A summary requests scopes and grants none.",
                "type": "string",
                "enum": [
                    "requested-not-granted",
                ],
            },
            "knowledge__AdmissionTokenEstimator": {
                "title": "AdmissionTokenEstimator",
                "description": "The token estimator the budgets are sized with: ceil(UTF-8 bytes / 4).",
                "type": "string",
                "enum": [
                    "utf8-ceil4-v1",
                ],
            },
            "knowledge__OutcomeAdmission": {
                "title": "OutcomeAdmission",
                "description": "A structured outcome admission: one closed reviewed summary and the identity the caller claims for it. Core recomputes the identity from the summary and refuses a mismatch.",
                "type": "object",
                "properties": {
                    "summary": {
                        "$ref": "#/$defs/knowledge__OutcomeAdmissionSummary",
                        "description": "The reviewed canonical summary.",
                    },
                    "identity": {
                        "$ref": "#/$defs/knowledge__AdmissionIdentity",
                        "description": "The claimed canonical identity of the summary.",
                    },
                },
                "required": [
                    "summary",
                    "identity",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__OutcomeAdmissionSummary": {
                "title": "OutcomeAdmissionSummary",
                "description": "One reviewed, canonical summary of an outcome admission, in the closed shape Dev produces: the revision, the fixed status labels, the objective, the initiating App, the declared bindings and roles, the assumptions, constraints, requested scopes (in ascending order) and budgets. Dev grants no authority; Core admits it only against its own bindings.",
                "type": "object",
                "properties": {
                    "revision": {
                        "$ref": "#/$defs/knowledge__AdmissionRevision",
                        "description": "The summary revision, a positive integer.",
                    },
                    "adapter": {
                        "$ref": "#/$defs/knowledge__AdmissionAdapter",
                        "description": "The producing adapter.",
                    },
                    "disposition": {
                        "$ref": "#/$defs/knowledge__AdmissionDisposition",
                        "description": "Always a draft for review.",
                    },
                    "executionState": {
                        "$ref": "#/$defs/knowledge__AdmissionExecutionState",
                        "description": "Always not authorized.",
                    },
                    "bindingStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionBindingStatus",
                        "description": "Always declared, not verified.",
                    },
                    "scopeStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionScopeStatus",
                        "description": "Always requested, not granted.",
                    },
                    "roleStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionRoleStatus",
                        "description": "Always declared, not authenticated.",
                    },
                    "outcomeObjective": {
                        "type": "string",
                        "minLength": 1,
                        "description": "The objective, which must equal the request's top-level objective.",
                    },
                    "appContext": {
                        "$ref": "#/$defs/knowledge__AdmissionAppContext",
                        "description": "The App that initiated the outcome, and its surface.",
                    },
                    "declaredBindings": {
                        "$ref": "#/$defs/knowledge__AdmissionDeclaredBindings",
                        "description": "The declared Project, Workspace, Work and source facts.",
                    },
                    "declaredRoles": {
                        "$ref": "#/$defs/knowledge__AdmissionRoles",
                        "description": "The declared owner, executor and reviewer.",
                    },
                    "assumptions": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": 512,
                        },
                        "maxItems": 16,
                        "description": "The assumptions the summary rests on, in the order given. Items are non-blank, and their total UTF-8 size with the constraints is bounded.",
                    },
                    "constraints": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": 512,
                        },
                        "maxItems": 16,
                        "description": "The constraints the outcome must respect, in the order given. Items are non-blank, and their total UTF-8 size with the assumptions is bounded.",
                    },
                    "requestedScopes": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/knowledge__AdmissionScope",
                        },
                        "minItems": 1,
                        "maxItems": 3,
                        "description": "The requested scopes, distinct and in ascending order.",
                    },
                    "budgets": {
                        "$ref": "#/$defs/knowledge__AdmissionBudgets",
                        "description": "The explicit budgets and their estimator.",
                    },
                },
                "required": [
                    "revision",
                    "adapter",
                    "disposition",
                    "executionState",
                    "bindingStatus",
                    "scopeStatus",
                    "roleStatus",
                    "outcomeObjective",
                    "appContext",
                    "declaredBindings",
                    "declaredRoles",
                    "assumptions",
                    "constraints",
                    "requestedScopes",
                    "budgets",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__ProjectContextToken": {
                "title": "ProjectContextToken",
                "description": "The opaque token naming one Workspace's active Project context generation: the prefix `ctxgen-` and a positive integer. Callers compare it for equality and never derive meaning from it.",
                "type": "string",
                "minLength": 8,
                "maxLength": 26,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/OutcomeRequestCreateResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "OutcomeRequestCreateResult",
        "description": "Result of `outcome.request.create`: one received outcome request as recorded. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "outcome_request_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The request's identity: the prefix `outreq-` and the SHA-256 of its canonical body.",
            },
            "export_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The export the request names.",
            },
            "source_handoff_identity": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The source handoff identity the named export records.",
            },
            "requested_by": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The principal that made the request, as the authenticated caller.",
            },
            "objective": {
                "type": "string",
                "minLength": 1,
                "description": "The objective, verbatim.",
            },
            "status": {
                "type": "string",
                "description": "Where the request stands. `received` is the only value this build records.",
            },
            "fencing_generation": {
                "type": "integer",
                "minimum": 0,
                "description": "The workspace fencing generation the request was recorded under.",
            },
            "created_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When the request settled.",
            },
            "admission": {
                "$ref": "#/$defs/knowledge__OutcomeAdmission",
                "description": "The admission this request was accepted under. Absent for a legacy request.",
            },
            "context_generation": {
                "$ref": "#/$defs/knowledge__ProjectContextToken",
                "description": "The active Project context generation the admission was accepted under. Absent for a legacy request.",
            },
        },
        "required": [
            "outcome_request_id",
            "export_id",
            "source_handoff_identity",
            "requested_by",
            "objective",
            "status",
            "fencing_generation",
            "created_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "knowledge__AdmissionAdapter": {
                "title": "AdmissionAdapter",
                "description": "The adapter that produced the summary. Only `dev-task-admission` is accepted.",
                "type": "string",
                "enum": [
                    "dev-task-admission",
                ],
            },
            "knowledge__AdmissionAppContext": {
                "title": "AdmissionAppContext",
                "description": "The typed initiating App context of an admission: which App asked for the outcome, and from which surface.",
                "type": "object",
                "properties": {
                    "appId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The initiating App.",
                    },
                    "surfaceId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The App surface the outcome was requested from.",
                    },
                },
                "required": [
                    "appId",
                    "surfaceId",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionBindingStatus": {
                "title": "AdmissionBindingStatus",
                "description": "The status of the declared bindings. Dev declares them and does not verify them; Core checks them itself.",
                "type": "string",
                "enum": [
                    "declared-not-verified",
                ],
            },
            "knowledge__AdmissionBudgets": {
                "title": "AdmissionBudgets",
                "description": "The explicit budgets of an admission and the estimator they are sized with. The serialized summary must fit both.",
                "type": "object",
                "properties": {
                    "tokenBudget": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4000000,
                        "description": "The token budget for the outcome.",
                    },
                    "byteBudget": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 16777216,
                        "description": "The byte budget for the outcome.",
                    },
                    "tokenEstimator": {
                        "$ref": "#/$defs/knowledge__AdmissionTokenEstimator",
                        "description": "The estimator the budgets use.",
                    },
                },
                "required": [
                    "tokenBudget",
                    "byteBudget",
                    "tokenEstimator",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionDeclaredBindings": {
                "title": "AdmissionDeclaredBindings",
                "description": "The Project, Workspace, Work and source facts a summary declares. Declared, not verified: Core checks each one against its own bindings before it admits anything.",
                "type": "object",
                "properties": {
                    "projectId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The Core Project the outcome is made for.",
                    },
                    "workspaceId": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "The Workspace the outcome belongs to. It must be the authenticated caller's Workspace.",
                    },
                    "workId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The Work within the Project.",
                    },
                    "sourceTarget": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 512,
                        "description": "The source target the Work reads from. Opaque to Core, and bound by the Project's admission bindings.",
                    },
                    "sourceRevision": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The immutable revision of the source target the Work reads.",
                    },
                    "expectedContextGeneration": {
                        "$ref": "#/$defs/knowledge__ProjectContextToken",
                        "description": "The Project context generation the summary was reviewed against. It must equal the active generation.",
                    },
                },
                "required": [
                    "projectId",
                    "workspaceId",
                    "workId",
                    "sourceTarget",
                    "sourceRevision",
                    "expectedContextGeneration",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionDisposition": {
                "title": "AdmissionDisposition",
                "description": "The disposition of a summary: it is a draft for review, never an accepted outcome.",
                "type": "string",
                "enum": [
                    "draft-for-review",
                ],
            },
            "knowledge__AdmissionExecutionState": {
                "title": "AdmissionExecutionState",
                "description": "The execution state of a summary. A summary never authorizes execution.",
                "type": "string",
                "enum": [
                    "not-authorized",
                ],
            },
            "knowledge__AdmissionIdentity": {
                "title": "AdmissionIdentity",
                "description": "The canonical identity of an admission summary: the lowercase hexadecimal SHA-256 of the summary's canonical JSON.",
                "type": "string",
                "minLength": 64,
                "maxLength": 64,
            },
            "knowledge__AdmissionRevision": {
                "title": "AdmissionRevision",
                "description": "The revision of the reviewed admission summary. It is the positive integer that identity covers. Any integer below 1 is refused.",
                "type": "integer",
                "minimum": 1,
                "maximum": 9007199254740991,
            },
            "knowledge__AdmissionRoleStatus": {
                "title": "AdmissionRoleStatus",
                "description": "The status of the declared roles. They are claims and never authenticate the caller.",
                "type": "string",
                "enum": [
                    "declared-not-authenticated",
                ],
            },
            "knowledge__AdmissionRoles": {
                "title": "AdmissionRoles",
                "description": "The three accountable principals a summary declares. Each is a claim that Core checks against the Project's bindings. None is an identity for the caller.",
                "type": "object",
                "properties": {
                    "owner": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable owner declared for the outcome.",
                    },
                    "executor": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable executor declared for the outcome.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable reviewer declared for the outcome.",
                    },
                },
                "required": [
                    "owner",
                    "executor",
                    "reviewer",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionScope": {
                "title": "AdmissionScope",
                "description": "One requested scope of an admitted outcome, from the closed vocabulary Core defines.",
                "type": "string",
                "enum": [
                    "read",
                    "prepare",
                    "execute",
                ],
            },
            "knowledge__AdmissionScopeStatus": {
                "title": "AdmissionScopeStatus",
                "description": "The status of the requested scopes. A summary requests scopes and grants none.",
                "type": "string",
                "enum": [
                    "requested-not-granted",
                ],
            },
            "knowledge__AdmissionTokenEstimator": {
                "title": "AdmissionTokenEstimator",
                "description": "The token estimator the budgets are sized with: ceil(UTF-8 bytes / 4).",
                "type": "string",
                "enum": [
                    "utf8-ceil4-v1",
                ],
            },
            "knowledge__OutcomeAdmission": {
                "title": "OutcomeAdmission",
                "description": "A structured outcome admission: one closed reviewed summary and the identity the caller claims for it. Core recomputes the identity from the summary and refuses a mismatch.",
                "type": "object",
                "properties": {
                    "summary": {
                        "$ref": "#/$defs/knowledge__OutcomeAdmissionSummary",
                        "description": "The reviewed canonical summary.",
                    },
                    "identity": {
                        "$ref": "#/$defs/knowledge__AdmissionIdentity",
                        "description": "The claimed canonical identity of the summary.",
                    },
                },
                "required": [
                    "summary",
                    "identity",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__OutcomeAdmissionSummary": {
                "title": "OutcomeAdmissionSummary",
                "description": "One reviewed, canonical summary of an outcome admission, in the closed shape Dev produces: the revision, the fixed status labels, the objective, the initiating App, the declared bindings and roles, the assumptions, constraints, requested scopes (in ascending order) and budgets. Dev grants no authority; Core admits it only against its own bindings.",
                "type": "object",
                "properties": {
                    "revision": {
                        "$ref": "#/$defs/knowledge__AdmissionRevision",
                        "description": "The summary revision, a positive integer.",
                    },
                    "adapter": {
                        "$ref": "#/$defs/knowledge__AdmissionAdapter",
                        "description": "The producing adapter.",
                    },
                    "disposition": {
                        "$ref": "#/$defs/knowledge__AdmissionDisposition",
                        "description": "Always a draft for review.",
                    },
                    "executionState": {
                        "$ref": "#/$defs/knowledge__AdmissionExecutionState",
                        "description": "Always not authorized.",
                    },
                    "bindingStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionBindingStatus",
                        "description": "Always declared, not verified.",
                    },
                    "scopeStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionScopeStatus",
                        "description": "Always requested, not granted.",
                    },
                    "roleStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionRoleStatus",
                        "description": "Always declared, not authenticated.",
                    },
                    "outcomeObjective": {
                        "type": "string",
                        "minLength": 1,
                        "description": "The objective, which must equal the request's top-level objective.",
                    },
                    "appContext": {
                        "$ref": "#/$defs/knowledge__AdmissionAppContext",
                        "description": "The App that initiated the outcome, and its surface.",
                    },
                    "declaredBindings": {
                        "$ref": "#/$defs/knowledge__AdmissionDeclaredBindings",
                        "description": "The declared Project, Workspace, Work and source facts.",
                    },
                    "declaredRoles": {
                        "$ref": "#/$defs/knowledge__AdmissionRoles",
                        "description": "The declared owner, executor and reviewer.",
                    },
                    "assumptions": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": 512,
                        },
                        "maxItems": 16,
                        "description": "The assumptions the summary rests on, in the order given. Items are non-blank, and their total UTF-8 size with the constraints is bounded.",
                    },
                    "constraints": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": 512,
                        },
                        "maxItems": 16,
                        "description": "The constraints the outcome must respect, in the order given. Items are non-blank, and their total UTF-8 size with the assumptions is bounded.",
                    },
                    "requestedScopes": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/knowledge__AdmissionScope",
                        },
                        "minItems": 1,
                        "maxItems": 3,
                        "description": "The requested scopes, distinct and in ascending order.",
                    },
                    "budgets": {
                        "$ref": "#/$defs/knowledge__AdmissionBudgets",
                        "description": "The explicit budgets and their estimator.",
                    },
                },
                "required": [
                    "revision",
                    "adapter",
                    "disposition",
                    "executionState",
                    "bindingStatus",
                    "scopeStatus",
                    "roleStatus",
                    "outcomeObjective",
                    "appContext",
                    "declaredBindings",
                    "declaredRoles",
                    "assumptions",
                    "constraints",
                    "requestedScopes",
                    "budgets",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__ProjectContextToken": {
                "title": "ProjectContextToken",
                "description": "The opaque token naming one Workspace's active Project context generation: the prefix `ctxgen-` and a positive integer. Callers compare it for equality and never derive meaning from it.",
                "type": "string",
                "minLength": 8,
                "maxLength": 26,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/OutcomeRequestReadInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "OutcomeRequestReadInput",
        "description": "Input for `outcome.request.read`. The caller names one outcome request by its identifier and nothing else. A request recorded in another workspace reads as not found.",
        "type": "object",
        "properties": {
            "outcome_request_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The outcome request to read.",
            },
        },
        "required": [
            "outcome_request_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/OutcomeRequestReadResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "OutcomeRequestReadResult",
        "description": "Result of `outcome.request.read`: one received outcome request as recorded, re-derived from its stored fields before it is served.",
        "type": "object",
        "properties": {
            "outcome_request_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The request's identity: the prefix `outreq-` and the SHA-256 of its canonical body.",
            },
            "export_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The export the request names.",
            },
            "source_handoff_identity": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The source handoff identity the named export records.",
            },
            "requested_by": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The principal that made the request, as the authenticated caller.",
            },
            "objective": {
                "type": "string",
                "minLength": 1,
                "description": "The objective, verbatim.",
            },
            "status": {
                "type": "string",
                "description": "Where the request stands. `received` is the only value this build records.",
            },
            "fencing_generation": {
                "type": "integer",
                "minimum": 0,
                "description": "The workspace fencing generation the request was recorded under.",
            },
            "created_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When the request settled.",
            },
            "admission": {
                "$ref": "#/$defs/knowledge__OutcomeAdmission",
                "description": "The admission this request was accepted under. Absent for a legacy request.",
            },
            "context_generation": {
                "$ref": "#/$defs/knowledge__ProjectContextToken",
                "description": "The active Project context generation the admission was accepted under. Absent for a legacy request.",
            },
        },
        "required": [
            "outcome_request_id",
            "export_id",
            "source_handoff_identity",
            "requested_by",
            "objective",
            "status",
            "fencing_generation",
            "created_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "knowledge__AdmissionAdapter": {
                "title": "AdmissionAdapter",
                "description": "The adapter that produced the summary. Only `dev-task-admission` is accepted.",
                "type": "string",
                "enum": [
                    "dev-task-admission",
                ],
            },
            "knowledge__AdmissionAppContext": {
                "title": "AdmissionAppContext",
                "description": "The typed initiating App context of an admission: which App asked for the outcome, and from which surface.",
                "type": "object",
                "properties": {
                    "appId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The initiating App.",
                    },
                    "surfaceId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The App surface the outcome was requested from.",
                    },
                },
                "required": [
                    "appId",
                    "surfaceId",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionBindingStatus": {
                "title": "AdmissionBindingStatus",
                "description": "The status of the declared bindings. Dev declares them and does not verify them; Core checks them itself.",
                "type": "string",
                "enum": [
                    "declared-not-verified",
                ],
            },
            "knowledge__AdmissionBudgets": {
                "title": "AdmissionBudgets",
                "description": "The explicit budgets of an admission and the estimator they are sized with. The serialized summary must fit both.",
                "type": "object",
                "properties": {
                    "tokenBudget": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 4000000,
                        "description": "The token budget for the outcome.",
                    },
                    "byteBudget": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 16777216,
                        "description": "The byte budget for the outcome.",
                    },
                    "tokenEstimator": {
                        "$ref": "#/$defs/knowledge__AdmissionTokenEstimator",
                        "description": "The estimator the budgets use.",
                    },
                },
                "required": [
                    "tokenBudget",
                    "byteBudget",
                    "tokenEstimator",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionDeclaredBindings": {
                "title": "AdmissionDeclaredBindings",
                "description": "The Project, Workspace, Work and source facts a summary declares. Declared, not verified: Core checks each one against its own bindings before it admits anything.",
                "type": "object",
                "properties": {
                    "projectId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The Core Project the outcome is made for.",
                    },
                    "workspaceId": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "The Workspace the outcome belongs to. It must be the authenticated caller's Workspace.",
                    },
                    "workId": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The Work within the Project.",
                    },
                    "sourceTarget": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 512,
                        "description": "The source target the Work reads from. Opaque to Core, and bound by the Project's admission bindings.",
                    },
                    "sourceRevision": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The immutable revision of the source target the Work reads.",
                    },
                    "expectedContextGeneration": {
                        "$ref": "#/$defs/knowledge__ProjectContextToken",
                        "description": "The Project context generation the summary was reviewed against. It must equal the active generation.",
                    },
                },
                "required": [
                    "projectId",
                    "workspaceId",
                    "workId",
                    "sourceTarget",
                    "sourceRevision",
                    "expectedContextGeneration",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionDisposition": {
                "title": "AdmissionDisposition",
                "description": "The disposition of a summary: it is a draft for review, never an accepted outcome.",
                "type": "string",
                "enum": [
                    "draft-for-review",
                ],
            },
            "knowledge__AdmissionExecutionState": {
                "title": "AdmissionExecutionState",
                "description": "The execution state of a summary. A summary never authorizes execution.",
                "type": "string",
                "enum": [
                    "not-authorized",
                ],
            },
            "knowledge__AdmissionIdentity": {
                "title": "AdmissionIdentity",
                "description": "The canonical identity of an admission summary: the lowercase hexadecimal SHA-256 of the summary's canonical JSON.",
                "type": "string",
                "minLength": 64,
                "maxLength": 64,
            },
            "knowledge__AdmissionRevision": {
                "title": "AdmissionRevision",
                "description": "The revision of the reviewed admission summary. It is the positive integer that identity covers. Any integer below 1 is refused.",
                "type": "integer",
                "minimum": 1,
                "maximum": 9007199254740991,
            },
            "knowledge__AdmissionRoleStatus": {
                "title": "AdmissionRoleStatus",
                "description": "The status of the declared roles. They are claims and never authenticate the caller.",
                "type": "string",
                "enum": [
                    "declared-not-authenticated",
                ],
            },
            "knowledge__AdmissionRoles": {
                "title": "AdmissionRoles",
                "description": "The three accountable principals a summary declares. Each is a claim that Core checks against the Project's bindings. None is an identity for the caller.",
                "type": "object",
                "properties": {
                    "owner": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable owner declared for the outcome.",
                    },
                    "executor": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable executor declared for the outcome.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accountable reviewer declared for the outcome.",
                    },
                },
                "required": [
                    "owner",
                    "executor",
                    "reviewer",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__AdmissionScope": {
                "title": "AdmissionScope",
                "description": "One requested scope of an admitted outcome, from the closed vocabulary Core defines.",
                "type": "string",
                "enum": [
                    "read",
                    "prepare",
                    "execute",
                ],
            },
            "knowledge__AdmissionScopeStatus": {
                "title": "AdmissionScopeStatus",
                "description": "The status of the requested scopes. A summary requests scopes and grants none.",
                "type": "string",
                "enum": [
                    "requested-not-granted",
                ],
            },
            "knowledge__AdmissionTokenEstimator": {
                "title": "AdmissionTokenEstimator",
                "description": "The token estimator the budgets are sized with: ceil(UTF-8 bytes / 4).",
                "type": "string",
                "enum": [
                    "utf8-ceil4-v1",
                ],
            },
            "knowledge__OutcomeAdmission": {
                "title": "OutcomeAdmission",
                "description": "A structured outcome admission: one closed reviewed summary and the identity the caller claims for it. Core recomputes the identity from the summary and refuses a mismatch.",
                "type": "object",
                "properties": {
                    "summary": {
                        "$ref": "#/$defs/knowledge__OutcomeAdmissionSummary",
                        "description": "The reviewed canonical summary.",
                    },
                    "identity": {
                        "$ref": "#/$defs/knowledge__AdmissionIdentity",
                        "description": "The claimed canonical identity of the summary.",
                    },
                },
                "required": [
                    "summary",
                    "identity",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__OutcomeAdmissionSummary": {
                "title": "OutcomeAdmissionSummary",
                "description": "One reviewed, canonical summary of an outcome admission, in the closed shape Dev produces: the revision, the fixed status labels, the objective, the initiating App, the declared bindings and roles, the assumptions, constraints, requested scopes (in ascending order) and budgets. Dev grants no authority; Core admits it only against its own bindings.",
                "type": "object",
                "properties": {
                    "revision": {
                        "$ref": "#/$defs/knowledge__AdmissionRevision",
                        "description": "The summary revision, a positive integer.",
                    },
                    "adapter": {
                        "$ref": "#/$defs/knowledge__AdmissionAdapter",
                        "description": "The producing adapter.",
                    },
                    "disposition": {
                        "$ref": "#/$defs/knowledge__AdmissionDisposition",
                        "description": "Always a draft for review.",
                    },
                    "executionState": {
                        "$ref": "#/$defs/knowledge__AdmissionExecutionState",
                        "description": "Always not authorized.",
                    },
                    "bindingStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionBindingStatus",
                        "description": "Always declared, not verified.",
                    },
                    "scopeStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionScopeStatus",
                        "description": "Always requested, not granted.",
                    },
                    "roleStatus": {
                        "$ref": "#/$defs/knowledge__AdmissionRoleStatus",
                        "description": "Always declared, not authenticated.",
                    },
                    "outcomeObjective": {
                        "type": "string",
                        "minLength": 1,
                        "description": "The objective, which must equal the request's top-level objective.",
                    },
                    "appContext": {
                        "$ref": "#/$defs/knowledge__AdmissionAppContext",
                        "description": "The App that initiated the outcome, and its surface.",
                    },
                    "declaredBindings": {
                        "$ref": "#/$defs/knowledge__AdmissionDeclaredBindings",
                        "description": "The declared Project, Workspace, Work and source facts.",
                    },
                    "declaredRoles": {
                        "$ref": "#/$defs/knowledge__AdmissionRoles",
                        "description": "The declared owner, executor and reviewer.",
                    },
                    "assumptions": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": 512,
                        },
                        "maxItems": 16,
                        "description": "The assumptions the summary rests on, in the order given. Items are non-blank, and their total UTF-8 size with the constraints is bounded.",
                    },
                    "constraints": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "maxLength": 512,
                        },
                        "maxItems": 16,
                        "description": "The constraints the outcome must respect, in the order given. Items are non-blank, and their total UTF-8 size with the assumptions is bounded.",
                    },
                    "requestedScopes": {
                        "type": "array",
                        "items": {
                            "$ref": "#/$defs/knowledge__AdmissionScope",
                        },
                        "minItems": 1,
                        "maxItems": 3,
                        "description": "The requested scopes, distinct and in ascending order.",
                    },
                    "budgets": {
                        "$ref": "#/$defs/knowledge__AdmissionBudgets",
                        "description": "The explicit budgets and their estimator.",
                    },
                },
                "required": [
                    "revision",
                    "adapter",
                    "disposition",
                    "executionState",
                    "bindingStatus",
                    "scopeStatus",
                    "roleStatus",
                    "outcomeObjective",
                    "appContext",
                    "declaredBindings",
                    "declaredRoles",
                    "assumptions",
                    "constraints",
                    "requestedScopes",
                    "budgets",
                ],
                "unevaluatedProperties": False,
            },
            "knowledge__ProjectContextToken": {
                "title": "ProjectContextToken",
                "description": "The opaque token naming one Workspace's active Project context generation: the prefix `ctxgen-` and a positive integer. Callers compare it for equality and never derive meaning from it.",
                "type": "string",
                "minLength": 8,
                "maxLength": 26,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/ProjectContextReadInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ProjectContextReadInput",
        "description": "Input for `project.context.read`. The caller names nothing: the Workspace and the principal are the authenticated caller's, and the read observes the active Project context without changing it.",
        "type": "object",
        "properties": {},
        "required": [],
        "unevaluatedProperties": False,
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/ProjectContextReadResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ProjectContextReadResult",
        "description": "Result of `project.context.read` and `project.context.switch`: the Workspace's active Core Project and its opaque context generation, or the typed empty state `none` when no Project is active. `project_id` and `context_generation` are present only with state `active`.",
        "type": "object",
        "properties": {
            "state": {
                "$ref": "#/$defs/knowledge__ProjectContextStateKind",
                "description": "Whether a Project is active in this Workspace.",
            },
            "project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The active Core Project. Present only when a Project is active.",
            },
            "context_generation": {
                "$ref": "#/$defs/knowledge__ProjectContextToken",
                "description": "The opaque generation of the active Project context. Present only when a Project is active.",
            },
        },
        "required": [
            "state",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "knowledge__ProjectContextStateKind": {
                "title": "ProjectContextStateKind",
                "description": "The closed state of a Workspace's active Project context: `none` when no Project is active, `active` when one is.",
                "type": "string",
                "enum": [
                    "none",
                    "active",
                ],
            },
            "knowledge__ProjectContextToken": {
                "title": "ProjectContextToken",
                "description": "The opaque token naming one Workspace's active Project context generation: the prefix `ctxgen-` and a positive integer. Callers compare it for equality and never derive meaning from it.",
                "type": "string",
                "minLength": 8,
                "maxLength": 26,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/ProjectContextSwitchInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ProjectContextSwitchInput",
        "description": "Input for `project.context.switch`. The caller names the Core Project to make active in the authenticated Workspace and nothing else. The Project must be bound for this Workspace and the authenticated principal must be one of its owners or members.",
        "type": "object",
        "properties": {
            "project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Core Project to make active.",
            },
        },
        "required": [
            "project_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/ProjectContextSwitchResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "ProjectContextSwitchResult",
        "description": "Result of `project.context.read` and `project.context.switch`: the Workspace's active Core Project and its opaque context generation, or the typed empty state `none` when no Project is active. `project_id` and `context_generation` are present only with state `active`.",
        "type": "object",
        "properties": {
            "state": {
                "$ref": "#/$defs/knowledge__ProjectContextStateKind",
                "description": "Whether a Project is active in this Workspace.",
            },
            "project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The active Core Project. Present only when a Project is active.",
            },
            "context_generation": {
                "$ref": "#/$defs/knowledge__ProjectContextToken",
                "description": "The opaque generation of the active Project context. Present only when a Project is active.",
            },
        },
        "required": [
            "state",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "knowledge__ProjectContextStateKind": {
                "title": "ProjectContextStateKind",
                "description": "The closed state of a Workspace's active Project context: `none` when no Project is active, `active` when one is.",
                "type": "string",
                "enum": [
                    "none",
                    "active",
                ],
            },
            "knowledge__ProjectContextToken": {
                "title": "ProjectContextToken",
                "description": "The opaque token naming one Workspace's active Project context generation: the prefix `ctxgen-` and a positive integer. Callers compare it for equality and never derive meaning from it.",
                "type": "string",
                "minLength": 8,
                "maxLength": 26,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/TaskContextExportInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TaskContextExportInput",
        "description": "Input for `task_context.export`. The caller hands over one assembled task-context handoff and the explicit budgets the export must fit. The handoff is data: Core verifies its recorded identity against its content and projects one fixed set of content sections under Core's redaction patterns. The workspace, the exporting principal, the fencing generation and the policy are the server's own and are never stated here. An export is never truncated: a handoff that does not fit its budgets is refused.",
        "type": "object",
        "properties": {
            "handoff": {
                "$ref": "#/$defs/common__JsonObject",
                "description": "The assembled task-context handoff, carried verbatim as data. It must be in the closed handoff shape and recompute to its own recorded content identity.",
            },
            "token_budget": {
                "type": "integer",
                "minimum": 1,
                "maximum": 4000000,
                "description": "The explicit token budget the export must fit, under the `utf8-ceil4-v1` estimator.",
            },
            "byte_budget": {
                "type": "integer",
                "minimum": 1,
                "maximum": 1048576,
                "description": "The explicit byte budget the canonical export document must fit.",
            },
        },
        "required": [
            "handoff",
            "token_budget",
            "byte_budget",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/TaskContextExportReadInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TaskContextExportReadInput",
        "description": "Input for `task_context.export.read`. The caller names one export by its identifier and nothing else. The workspace is the request envelope's selected workspace, and an export recorded in another workspace reads as not found.",
        "type": "object",
        "properties": {
            "export_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The export to read.",
            },
        },
        "required": [
            "export_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/TaskContextExportReadResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TaskContextExportReadResult",
        "description": "Result of `task_context.export.read`: one immutable export as recorded, read back by its identifier. Its identity is re-derived from the stored document before it is served.",
        "type": "object",
        "properties": {
            "export_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The export's identity: the prefix `tcx-` and the SHA-256 of its canonical document.",
            },
            "source_handoff_identity": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The content identity of the handoff this export projects, as the handoff recorded and Core recomputed it.",
            },
            "exported_by": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The principal that made the export, as the authenticated caller.",
            },
            "policy_digest": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The digest of the one export policy this build serves.",
            },
            "fencing_generation": {
                "type": "integer",
                "minimum": 0,
                "description": "The workspace fencing generation the export was recorded under.",
            },
            "token_budget": {
                "type": "integer",
                "minimum": 1,
                "description": "The token budget the export was checked against.",
            },
            "byte_budget": {
                "type": "integer",
                "minimum": 1,
                "description": "The byte budget the export was checked against.",
            },
            "token_estimate": {
                "type": "integer",
                "minimum": 0,
                "description": "The token estimate of the canonical document, under `utf8-ceil4-v1`.",
            },
            "byte_estimate": {
                "type": "integer",
                "minimum": 0,
                "description": "The byte length of the canonical document.",
            },
            "created_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When the export settled.",
            },
            "document": {
                "$ref": "#/$defs/common__JsonObject",
                "description": "The canonical export document: the allowlisted content sections after redaction, the withheld field names and the redaction counts.",
            },
        },
        "required": [
            "export_id",
            "source_handoff_identity",
            "exported_by",
            "policy_digest",
            "fencing_generation",
            "token_budget",
            "byte_budget",
            "token_estimate",
            "byte_estimate",
            "created_at",
            "document",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/knowledge.schema.json#/$defs/TaskContextExportResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TaskContextExportResult",
        "description": "Result of `task_context.export`: one immutable export as recorded. `export_id` names exactly the canonical document carried in `document`, so the identity can be checked by any holder of the result. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "export_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The export's identity: the prefix `tcx-` and the SHA-256 of its canonical document.",
            },
            "source_handoff_identity": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The content identity of the handoff this export projects, as the handoff recorded and Core recomputed it.",
            },
            "exported_by": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The principal that made the export, as the authenticated caller.",
            },
            "policy_digest": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The digest of the one export policy this build serves.",
            },
            "fencing_generation": {
                "type": "integer",
                "minimum": 0,
                "description": "The workspace fencing generation the export was recorded under.",
            },
            "token_budget": {
                "type": "integer",
                "minimum": 1,
                "description": "The token budget the export was checked against.",
            },
            "byte_budget": {
                "type": "integer",
                "minimum": 1,
                "description": "The byte budget the export was checked against.",
            },
            "token_estimate": {
                "type": "integer",
                "minimum": 0,
                "description": "The token estimate of the canonical document, under `utf8-ceil4-v1`.",
            },
            "byte_estimate": {
                "type": "integer",
                "minimum": 0,
                "description": "The byte length of the canonical document.",
            },
            "created_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When the export settled.",
            },
            "document": {
                "$ref": "#/$defs/common__JsonObject",
                "description": "The canonical export document: the allowlisted content sections after redaction, the withheld field names and the redaction counts.",
            },
        },
        "required": [
            "export_id",
            "source_handoff_identity",
            "exported_by",
            "policy_digest",
            "fencing_generation",
            "token_budget",
            "byte_budget",
            "token_estimate",
            "byte_estimate",
            "created_at",
            "document",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/memory.schema.json#/$defs/MemoryCreateInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "MemoryCreateInput",
        "description": "Input for `memory.create`: the proposed record's type, domain scope, content, evidence/provenance, and assertion. Carries no authority-level, reviewer/policy decision, governance-state, currentness, record id, version, recorded time, or supersession field, so a caller can never assert accepted, current-canonical, superseded, or historical authority through this payload; every `memory.create` result is proposed-only.",
        "type": "object",
        "properties": {
            "record_type": {
                "$ref": "#/$defs/memory__GovernedRecordType",
                "description": "What kind of governed record is being proposed.",
            },
            "domain_scope": {
                "$ref": "#/$defs/memory__RecordDomainScope",
                "description": "Non-empty domain/record classification the caller proposes for this record; every candidate proposes one. The server remains the final authority on the domain scope actually stored; this field never carries authority level, reviewer/policy decision, or any other server-owned governance field.",
            },
            "content": {
                "$ref": "#/$defs/common__JsonObject",
                "description": "Opaque proposed content.",
            },
            "evidence_disposition": {
                "$ref": "#/$defs/records__EvidenceDisposition",
                "description": "Whether concrete evidence is actually available for this proposal.",
            },
            "sources": {
                "type": "array",
                "description": "Sources this proposal draws on. May be empty only when `evidence_disposition` explicitly excuses it.",
                "items": {
                    "$ref": "#/$defs/records__SourceReference",
                },
                "maxItems": 256,
            },
            "assertion": {
                "$ref": "#/$defs/records__CandidateAssertion",
                "description": "Who is asserting this candidate, when, on what evidence, and the validity window they propose. Every candidate carries one. Shared with `RecordProvenance.assertion`, so the lineage a proposal supplies is the lineage the resulting record preserves.",
            },
            "extraction": {
                "$ref": "#/$defs/records__CandidateExtractionMetadata",
                "description": "Provenance of the automated extractor that produced this candidate, when one did. Absent for a candidate a human asserted directly. Shared with `RecordProvenance.extraction`.",
            },
            "event_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When the underlying fact occurred in the world (source/event time), when the caller can supply it.",
            },
            "observed_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When the underlying fact was observed, when the caller can supply it.",
            },
        },
        "required": [
            "record_type",
            "domain_scope",
            "content",
            "evidence_disposition",
            "sources",
            "assertion",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__CandidateAssertion": {
                "title": "CandidateAssertion",
                "description": "Who is asserting a governed record's claim, when, and on what evidence, plus the validity window they propose for it. This is caller-supplied provenance for the claim -- carried into `memory.create` and `record.supersede` inputs, and preserved on the resulting record's `RecordProvenance` -- not the server-owned governance decision: it never carries authority level, reviewer/policy identity, or any other field a least-authority-escalating mutation input is forbidden from carrying. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system asserting this candidate.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "actor_role": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the role the actor asserted this candidate under.",
                    },
                    "asserted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the actor asserted this candidate.",
                    },
                    "proposed_valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the validity window the caller proposes for this candidate, when known. The server remains the final authority on the validity window actually stored.",
                    },
                    "proposed_valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the validity window the caller proposes for this candidate, when bounded. The server remains the final authority on the validity window actually stored.",
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Concrete evidence substantiating this assertion. May be empty only when the enclosing input's `evidence_disposition` explicitly excuses it; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "actor_role",
                    "asserted_at",
                    "evidence",
                ],
                "unevaluatedProperties": False,
            },
            "records__CandidateExtractionMetadata": {
                "title": "CandidateExtractionMetadata",
                "description": "Optional provenance about the automated extractor that produced a governed record's claim, when one did. Absent entirely for a claim a human asserted directly. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "extractor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the extractor that produced this candidate.",
                    },
                    "extractor_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the extractor that produced this candidate, when known.",
                    },
                    "model_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the model the extractor used, when known.",
                    },
                    "prompt_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the prompt the extractor used, when known.",
                    },
                    "extracted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the extractor produced this candidate.",
                    },
                    "confidence": {
                        "type": "number",
                        "description": "The extractor's self-reported confidence in this candidate, on a 0-1 scale, when known.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "reconciliation_state": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this candidate's reconciliation/deduplication state against prior extractions, such as `novel` or `duplicate` or `merged`, when the extractor determined one. Open by design; an unrecognized value must be preserved, not coerced to a known one, and must never widen this candidate's authority.",
                    },
                },
                "required": [
                    "extractor_id",
                    "extracted_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__EvidenceDisposition": {
                "title": "EvidenceDisposition",
                "description": "Open, dot-namespaced code stating whether concrete evidence is actually available for a record, such as `available` or `unavailable` or `redacted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__EvidenceReference": {
                "title": "EvidenceReference",
                "description": "A concrete piece of evidence supporting one claim in a record.",
                "type": "object",
                "properties": {
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "The source this evidence was drawn from.",
                    },
                    "span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Addressable position within the source this evidence was drawn from, when known.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt from the source substantiating the claim. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "source",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceSpan": {
                "title": "SourceSpan",
                "description": "An addressable position within a source: a pointer plus an optional character span, so evidence can be pinpointed within a source rather than only referencing the source as a whole.",
                "type": "object",
                "properties": {
                    "pointer": {
                        "type": "string",
                        "description": "Locator within the source, such as a JSON Pointer, XPath, byte offset path, or line reference.",
                        "maxLength": 2048,
                    },
                    "start_offset": {
                        "type": "integer",
                        "description": "Start of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                    "end_offset": {
                        "type": "integer",
                        "description": "End of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "pointer",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/memory.schema.json#/$defs/MemoryCreateResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "MemoryCreateResult",
        "description": "Result of `memory.create`: the resulting proposed governed record. `provenance.identity.governance_state` is always `proposed`; this operation never creates accepted canonical knowledge.",
        "type": "object",
        "properties": {
            "record": {
                "$ref": "#/$defs/memory__GovernedRecord",
                "description": "The newly proposed governed record.",
            },
        },
        "required": [
            "record",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "memory__GovernedRecord": {
                "title": "GovernedRecord",
                "description": "A provider-neutral governed record: which workspace it belongs to, what kind of record it is, its domain scope and authority level, its full L0-L4 governance, temporal, evidence, and provenance envelope, and its opaque JSON content. Carries no reference to, and is not a substitute for, any repo-local `Memory`, `MemoryFact`, or `SourceRef` domain class.",
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this record belongs to.",
                    },
                    "record_type": {
                        "$ref": "#/$defs/memory__GovernedRecordType",
                        "description": "What kind of governed record this is.",
                    },
                    "domain_scope": {
                        "$ref": "#/$defs/memory__RecordDomainScope",
                        "description": "Non-empty domain/record classification this record is filed under. Every governed record carries exactly one; a caller may propose one through `memory.create`, but the server is always the final authority on what is actually stored here. Distinct from caller-authorization `Scope`.",
                    },
                    "authority_level": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the authority level this record's governance decision currently carries, such as `proposed` or `reviewed` or `canonical`. Server-owned: no `memory.create` input field lets a caller assert this directly.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the reviewer or policy that produced this record's current governance decision, when one has been recorded. Absent when no reviewer/policy decision applies yet, such as a freshly proposed record.",
                    },
                    "provenance": {
                        "$ref": "#/$defs/records__RecordProvenance",
                        "description": "Identity, governance layer/state/currentness, temporal metadata, history, and evidence for this record version.",
                    },
                    "content": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Opaque governed content this record carries.",
                    },
                },
                "required": [
                    "workspace_id",
                    "record_type",
                    "domain_scope",
                    "authority_level",
                    "provenance",
                    "content",
                ],
                "unevaluatedProperties": False,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__CandidateAssertion": {
                "title": "CandidateAssertion",
                "description": "Who is asserting a governed record's claim, when, and on what evidence, plus the validity window they propose for it. This is caller-supplied provenance for the claim -- carried into `memory.create` and `record.supersede` inputs, and preserved on the resulting record's `RecordProvenance` -- not the server-owned governance decision: it never carries authority level, reviewer/policy identity, or any other field a least-authority-escalating mutation input is forbidden from carrying. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system asserting this candidate.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "actor_role": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the role the actor asserted this candidate under.",
                    },
                    "asserted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the actor asserted this candidate.",
                    },
                    "proposed_valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the validity window the caller proposes for this candidate, when known. The server remains the final authority on the validity window actually stored.",
                    },
                    "proposed_valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the validity window the caller proposes for this candidate, when bounded. The server remains the final authority on the validity window actually stored.",
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Concrete evidence substantiating this assertion. May be empty only when the enclosing input's `evidence_disposition` explicitly excuses it; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "actor_role",
                    "asserted_at",
                    "evidence",
                ],
                "unevaluatedProperties": False,
            },
            "records__CandidateExtractionMetadata": {
                "title": "CandidateExtractionMetadata",
                "description": "Optional provenance about the automated extractor that produced a governed record's claim, when one did. Absent entirely for a claim a human asserted directly. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "extractor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the extractor that produced this candidate.",
                    },
                    "extractor_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the extractor that produced this candidate, when known.",
                    },
                    "model_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the model the extractor used, when known.",
                    },
                    "prompt_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the prompt the extractor used, when known.",
                    },
                    "extracted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the extractor produced this candidate.",
                    },
                    "confidence": {
                        "type": "number",
                        "description": "The extractor's self-reported confidence in this candidate, on a 0-1 scale, when known.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "reconciliation_state": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this candidate's reconciliation/deduplication state against prior extractions, such as `novel` or `duplicate` or `merged`, when the extractor determined one. Open by design; an unrecognized value must be preserved, not coerced to a known one, and must never widen this candidate's authority.",
                    },
                },
                "required": [
                    "extractor_id",
                    "extracted_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__EvidenceDisposition": {
                "title": "EvidenceDisposition",
                "description": "Open, dot-namespaced code stating whether concrete evidence is actually available for a record, such as `available` or `unavailable` or `redacted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__EvidenceReference": {
                "title": "EvidenceReference",
                "description": "A concrete piece of evidence supporting one claim in a record.",
                "type": "object",
                "properties": {
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "The source this evidence was drawn from.",
                    },
                    "span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Addressable position within the source this evidence was drawn from, when known.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt from the source substantiating the claim. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "source",
                ],
                "unevaluatedProperties": False,
            },
            "records__GovernanceLayer": {
                "title": "GovernanceLayer",
                "description": "Open, dot-namespaced code naming the knowledge-governance layer a record belongs to: `l0` (raw evidence), `l1` (candidate observations), `l2` (governed records / canonical knowledge), `l3` (context models), or `l4` (organisational model). Distinct from workspace scope, which is a caller-facing tenancy boundary, not a knowledge-governance layer. Open by design so a compatible minor release can add layers without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__GovernanceState": {
                "title": "GovernanceState",
                "description": "Open, dot-namespaced code naming a record's position in its own governance workflow, such as `proposed` or `candidate` or `accepted` or `rejected`. Distinct from `GovernanceLayer` (which namespace a record belongs to) and `RecordCurrentness` (whether this version is the active one): a record can be `accepted` and still later superseded, or `proposed` and never adopted. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__ProvenanceEntry": {
                "title": "ProvenanceEntry",
                "description": "One step in a record's history: who or what did what, when, and -- for a governance transition -- the explicit rationale it was taken under.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system that performed this action.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "action": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what happened, such as `created` or `modified` or `superseded`.",
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this action occurred.",
                    },
                    "reason_code": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this action was taken, carried over verbatim from the `GovernanceRationale.reason_code` the transition was requested under. Absent on ordinary non-governance history, which never carries a rationale; a governance-transition event must carry it, and requiring that is a semantic-validation concern, not a wire-shape one.",
                    },
                    "reason_comment": {
                        "type": "string",
                        "description": "Bounded human-readable elaboration, carried over verbatim from the requesting `GovernanceRationale.comment`. Absent exactly when that comment was absent. Not a stable interface.",
                        "maxLength": 2048,
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Evidence supporting this action, when applicable. Bounded at the same 256 items `CandidateAssertion.evidence` is, and deliberately so: a `record.supersede` transition appends exactly one event whose evidence must equal the replacement claim's complete assertion evidence, so a lower bound here would make an otherwise valid replacement impossible to record.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "action",
                    "occurred_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordCurrentness": {
                "title": "RecordCurrentness",
                "description": "Open, dot-namespaced code naming whether a record version is the active one, such as `current` or `superseded` or `retracted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "records__RecordIdentity": {
                "title": "RecordIdentity",
                "description": "The identity, version, governance layer, governance state, and currentness of one record version.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier stable across every version of this record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "Opaque version of this specific revision.",
                    },
                    "layer": {
                        "$ref": "#/$defs/records__GovernanceLayer",
                        "description": "Governance layer this record belongs to.",
                    },
                    "governance_state": {
                        "$ref": "#/$defs/records__GovernanceState",
                        "description": "This record version's position in its own governance workflow, independent of `layer` and `currentness`.",
                    },
                    "currentness": {
                        "$ref": "#/$defs/records__RecordCurrentness",
                        "description": "Whether this version is the active one.",
                    },
                    "supersedes": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The earlier record version this version replaces, when this version is itself the newer one.",
                    },
                    "superseded_by": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The newer record version that replaced this one, present when `currentness` marks this version as superseded.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                    "layer",
                    "governance_state",
                    "currentness",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordProvenance": {
                "title": "RecordProvenance",
                "description": "The full provenance envelope for one record version: identity, temporal metadata, its authoring history, the sources it draws on, and the caller-supplied assertion/extraction lineage the claim in this version came from. `assertion`/`extraction` are structurally optional so a record written before they existed still decodes, but a governance transition that replaces or carries forward a claim must bind them; enforcing that is a semantic-validation concern, not a wire-shape one.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/records__RecordIdentity",
                        "description": "Identity, version, governance layer, and currentness of this record.",
                    },
                    "temporal": {
                        "$ref": "#/$defs/records__RecordTemporalMetadata",
                        "description": "Observed, ingested, recorded, and valid time for this record.",
                    },
                    "history": {
                        "type": "array",
                        "description": "Ordered, append-only history of actions that produced this record version. Deliberately carries no `maxItems`: history is never erased or rewritten, and every governance transition appends exactly one event, so any finite inline cap would eventually make a previously valid record impossible to transition -- and raising the cap only postpones that contradiction. Bounding a response's size is a transport/operation concern, handled outside this inline provenance invariant, never by dropping, compacting, or summarising audit history.",
                        "items": {
                            "$ref": "#/$defs/records__ProvenanceEntry",
                        },
                    },
                    "evidence_disposition": {
                        "$ref": "#/$defs/records__EvidenceDisposition",
                        "description": "Whether concrete evidence is actually available for this record. `sources` may be empty only when this disposition explicitly states evidence is unavailable; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                    },
                    "sources": {
                        "type": "array",
                        "description": "Sources this record draws on, independent of any single history entry's evidence. May be empty only when `evidence_disposition` explicitly states evidence is unavailable.",
                        "items": {
                            "$ref": "#/$defs/records__SourceReference",
                        },
                        "maxItems": 256,
                    },
                    "assertion": {
                        "$ref": "#/$defs/records__CandidateAssertion",
                        "description": "Who asserted the claim this version carries, when, on what evidence, and the validity window they proposed. Preserved verbatim from the `memory.create` or `record.supersede` input that supplied the claim, so candidate/replacement lineage survives every governance transition.",
                    },
                    "extraction": {
                        "$ref": "#/$defs/records__CandidateExtractionMetadata",
                        "description": "Provenance of the automated extractor that produced the claim this version carries, when one did. Absent for a claim a human asserted directly.",
                    },
                },
                "required": [
                    "identity",
                    "temporal",
                    "history",
                    "evidence_disposition",
                    "sources",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordTemporalMetadata": {
                "title": "RecordTemporalMetadata",
                "description": "The distinct instants a governed record's lifecycle turns on: when the underlying fact occurred in the world, when it was observed, when the system ingested it, when this version was persisted, the window it is asserted valid for, and when it was superseded.",
                "type": "object",
                "properties": {
                    "event_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact occurred in the world (source/event time), when distinguishable from `observed_at`.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact was observed to be true in the world, when known.",
                    },
                    "ingested_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the system first ingested the fact behind this record.",
                    },
                    "recorded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this specific version was persisted.",
                    },
                    "valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the window this record is asserted valid for, when bounded.",
                    },
                    "valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the window this record is asserted valid for, when bounded.",
                    },
                    "superseded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this record version was superseded by a newer version, present only once superseded.",
                    },
                },
                "required": [
                    "ingested_at",
                    "recorded_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordVersion": {
                "title": "RecordVersion",
                "description": "Opaque, server-issued version marker of one specific revision of a record. Clients must round-trip it verbatim and must never parse it.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceSpan": {
                "title": "SourceSpan",
                "description": "An addressable position within a source: a pointer plus an optional character span, so evidence can be pinpointed within a source rather than only referencing the source as a whole.",
                "type": "object",
                "properties": {
                    "pointer": {
                        "type": "string",
                        "description": "Locator within the source, such as a JSON Pointer, XPath, byte offset path, or line reference.",
                        "maxLength": 2048,
                    },
                    "start_offset": {
                        "type": "integer",
                        "description": "Start of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                    "end_offset": {
                        "type": "integer",
                        "description": "End of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "pointer",
                ],
                "unevaluatedProperties": False,
            },
            "records__SupersessionReference": {
                "title": "SupersessionReference",
                "description": "A direction-neutral pointer from one record version to another related record version. The direction of the relationship comes entirely from which field on `RecordIdentity` carries it (`supersedes` vs `superseded_by`); this DTO itself states only which record and version, and why.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the related record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The specific related version, when known.",
                    },
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this supersession relationship exists.",
                    },
                },
                "required": [
                    "record_id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/memory.schema.json#/$defs/MemorySearchInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "MemorySearchInput",
        "description": "Input for `memory.search`. Workspace-scoped: the workspace is the request envelope's selected workspace; this payload never carries a second, independent workspace identifier. Carries the normalized query and requested order a later stateful conformance slice will bind an issued continuation token to, alongside principal/workspace/operation binding.",
        "type": "object",
        "properties": {
            "query": {
                "$ref": "#/$defs/memory__MemoryQuery",
                "description": "Normalized search query.",
            },
            "order": {
                "$ref": "#/$defs/memory__MemorySearchOrder",
                "description": "Requested result order. Absent means the server's default order.",
            },
            "view": {
                "$ref": "#/$defs/memory__GovernedRecordView",
                "description": "Which slice of records' versions to consider. Absent defaults to `current_canonical`.",
            },
            "record_type": {
                "$ref": "#/$defs/memory__GovernedRecordType",
                "description": "Restrict results to this record type, when set.",
            },
            "limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Bounded maximum number of records to return in this page.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position from a prior page, when paging.",
            },
        },
        "required": [
            "query",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__GovernedRecordView": {
                "title": "GovernedRecordView",
                "description": "Open, dot-namespaced code selecting which slice of a governed record's versions a read considers: `current_canonical` (the single active accepted version, the default when this field is absent), `candidates` (proposed/candidate versions not yet accepted), or `history` (every version, including superseded ones). Open by design so a compatible minor release can add views without breaking existing decoders. Default resolution when absent is a semantic concern (see `omnivia_core.contracts.v1.semantics`), not a wire-shape one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__MemoryQuery": {
                "title": "MemoryQuery",
                "description": "A caller-supplied, normalized search query for `memory.search`. Normalization (case-folding, whitespace, tokenization) is caller-side; this document defines no normalization algorithm.",
                "type": "string",
                "minLength": 1,
                "maxLength": 4096,
            },
            "memory__MemorySearchOrder": {
                "title": "MemorySearchOrder",
                "description": "Open, dot-namespaced code naming how `memory.search` results are ordered, such as `relevance` or `recency`. Open by design so a compatible minor release can add orders without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/memory.schema.json#/$defs/MemorySearchResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "MemorySearchResult",
        "description": "Result of `memory.search`.",
        "type": "object",
        "properties": {
            "records": {
                "type": "array",
                "description": "Governed records in this page, ordered per the request's `order`.",
                "items": {
                    "$ref": "#/$defs/memory__GovernedRecord",
                },
                "maxItems": 500,
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position for the next page, absent on the last page.",
            },
        },
        "required": [
            "records",
            "page",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__JsonObject": {
                "title": "JsonObject",
                "description": "An opaque JSON object. The envelope carries domain payloads without inspecting them, which is a statement about the envelope rather than about the payload: an operation's `input` and `result` are each bound to their own definition by `operations.schema.json`'s `x-omnivia-operation-catalogue` (`input_schema_ref` and `result_schema_ref`), and validating a payload against that binding is a separate step from decoding the envelope carrying it.",
                "type": "object",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "memory__GovernedRecord": {
                "title": "GovernedRecord",
                "description": "A provider-neutral governed record: which workspace it belongs to, what kind of record it is, its domain scope and authority level, its full L0-L4 governance, temporal, evidence, and provenance envelope, and its opaque JSON content. Carries no reference to, and is not a substitute for, any repo-local `Memory`, `MemoryFact`, or `SourceRef` domain class.",
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Workspace this record belongs to.",
                    },
                    "record_type": {
                        "$ref": "#/$defs/memory__GovernedRecordType",
                        "description": "What kind of governed record this is.",
                    },
                    "domain_scope": {
                        "$ref": "#/$defs/memory__RecordDomainScope",
                        "description": "Non-empty domain/record classification this record is filed under. Every governed record carries exactly one; a caller may propose one through `memory.create`, but the server is always the final authority on what is actually stored here. Distinct from caller-authorization `Scope`.",
                    },
                    "authority_level": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the authority level this record's governance decision currently carries, such as `proposed` or `reviewed` or `canonical`. Server-owned: no `memory.create` input field lets a caller assert this directly.",
                    },
                    "reviewer": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the reviewer or policy that produced this record's current governance decision, when one has been recorded. Absent when no reviewer/policy decision applies yet, such as a freshly proposed record.",
                    },
                    "provenance": {
                        "$ref": "#/$defs/records__RecordProvenance",
                        "description": "Identity, governance layer/state/currentness, temporal metadata, history, and evidence for this record version.",
                    },
                    "content": {
                        "$ref": "#/$defs/common__JsonObject",
                        "description": "Opaque governed content this record carries.",
                    },
                },
                "required": [
                    "workspace_id",
                    "record_type",
                    "domain_scope",
                    "authority_level",
                    "provenance",
                    "content",
                ],
                "unevaluatedProperties": False,
            },
            "memory__GovernedRecordType": {
                "title": "GovernedRecordType",
                "description": "Open, dot-namespaced code naming what kind of governed record this is, such as `memory.fact` or `memory.entity` or `memory.relation`. Open by design so a compatible minor release can add record types without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "memory__RecordDomainScope": {
                "title": "RecordDomainScope",
                "description": "Open, bounded, non-empty, dot-namespaced record classification stating what domain a governed record belongs to, such as `personal.preferences` or `project.roadmap`. Distinct from the caller-authorization `Scope` vocabulary (e.g. `memory:read`): a domain scope never grants or checks a permission, it only classifies what the record is about. Open by design so a compatible minor release can add classifications without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__CandidateAssertion": {
                "title": "CandidateAssertion",
                "description": "Who is asserting a governed record's claim, when, and on what evidence, plus the validity window they propose for it. This is caller-supplied provenance for the claim -- carried into `memory.create` and `record.supersede` inputs, and preserved on the resulting record's `RecordProvenance` -- not the server-owned governance decision: it never carries authority level, reviewer/policy identity, or any other field a least-authority-escalating mutation input is forbidden from carrying. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system asserting this candidate.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "actor_role": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the role the actor asserted this candidate under.",
                    },
                    "asserted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the actor asserted this candidate.",
                    },
                    "proposed_valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the validity window the caller proposes for this candidate, when known. The server remains the final authority on the validity window actually stored.",
                    },
                    "proposed_valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the validity window the caller proposes for this candidate, when bounded. The server remains the final authority on the validity window actually stored.",
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Concrete evidence substantiating this assertion. May be empty only when the enclosing input's `evidence_disposition` explicitly excuses it; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "actor_role",
                    "asserted_at",
                    "evidence",
                ],
                "unevaluatedProperties": False,
            },
            "records__CandidateExtractionMetadata": {
                "title": "CandidateExtractionMetadata",
                "description": "Optional provenance about the automated extractor that produced a governed record's claim, when one did. Absent entirely for a claim a human asserted directly. Defined here rather than in `memory.schema.json` so `RecordProvenance` can preserve it without `records.schema.json` depending on a document that already depends on it.",
                "type": "object",
                "properties": {
                    "extractor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the extractor that produced this candidate.",
                    },
                    "extractor_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the extractor that produced this candidate, when known.",
                    },
                    "model_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the model the extractor used, when known.",
                    },
                    "prompt_version": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Version of the prompt the extractor used, when known.",
                    },
                    "extracted_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the extractor produced this candidate.",
                    },
                    "confidence": {
                        "type": "number",
                        "description": "The extractor's self-reported confidence in this candidate, on a 0-1 scale, when known.",
                        "minimum": 0,
                        "maximum": 1,
                    },
                    "reconciliation_state": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming this candidate's reconciliation/deduplication state against prior extractions, such as `novel` or `duplicate` or `merged`, when the extractor determined one. Open by design; an unrecognized value must be preserved, not coerced to a known one, and must never widen this candidate's authority.",
                    },
                },
                "required": [
                    "extractor_id",
                    "extracted_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__EvidenceDisposition": {
                "title": "EvidenceDisposition",
                "description": "Open, dot-namespaced code stating whether concrete evidence is actually available for a record, such as `available` or `unavailable` or `redacted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__EvidenceReference": {
                "title": "EvidenceReference",
                "description": "A concrete piece of evidence supporting one claim in a record.",
                "type": "object",
                "properties": {
                    "source": {
                        "$ref": "#/$defs/records__SourceReference",
                        "description": "The source this evidence was drawn from.",
                    },
                    "span": {
                        "$ref": "#/$defs/records__SourceSpan",
                        "description": "Addressable position within the source this evidence was drawn from, when known.",
                    },
                    "excerpt": {
                        "type": "string",
                        "description": "Optional short excerpt from the source substantiating the claim. Not a stable interface.",
                        "maxLength": 4096,
                    },
                },
                "required": [
                    "source",
                ],
                "unevaluatedProperties": False,
            },
            "records__GovernanceLayer": {
                "title": "GovernanceLayer",
                "description": "Open, dot-namespaced code naming the knowledge-governance layer a record belongs to: `l0` (raw evidence), `l1` (candidate observations), `l2` (governed records / canonical knowledge), `l3` (context models), or `l4` (organisational model). Distinct from workspace scope, which is a caller-facing tenancy boundary, not a knowledge-governance layer. Open by design so a compatible minor release can add layers without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__GovernanceState": {
                "title": "GovernanceState",
                "description": "Open, dot-namespaced code naming a record's position in its own governance workflow, such as `proposed` or `candidate` or `accepted` or `rejected`. Distinct from `GovernanceLayer` (which namespace a record belongs to) and `RecordCurrentness` (whether this version is the active one): a record can be `accepted` and still later superseded, or `proposed` and never adopted. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__ProvenanceEntry": {
                "title": "ProvenanceEntry",
                "description": "One step in a record's history: who or what did what, when, and -- for a governance transition -- the explicit rationale it was taken under.",
                "type": "object",
                "properties": {
                    "actor_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Principal or system that performed this action.",
                    },
                    "actor_kind": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming the kind of actor, such as `user` or `agent` or `ingestion_pipeline`.",
                    },
                    "action": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming what happened, such as `created` or `modified` or `superseded`.",
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this action occurred.",
                    },
                    "reason_code": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this action was taken, carried over verbatim from the `GovernanceRationale.reason_code` the transition was requested under. Absent on ordinary non-governance history, which never carries a rationale; a governance-transition event must carry it, and requiring that is a semantic-validation concern, not a wire-shape one.",
                    },
                    "reason_comment": {
                        "type": "string",
                        "description": "Bounded human-readable elaboration, carried over verbatim from the requesting `GovernanceRationale.comment`. Absent exactly when that comment was absent. Not a stable interface.",
                        "maxLength": 2048,
                    },
                    "evidence": {
                        "type": "array",
                        "description": "Evidence supporting this action, when applicable. Bounded at the same 256 items `CandidateAssertion.evidence` is, and deliberately so: a `record.supersede` transition appends exactly one event whose evidence must equal the replacement claim's complete assertion evidence, so a lower bound here would make an otherwise valid replacement impossible to record.",
                        "items": {
                            "$ref": "#/$defs/records__EvidenceReference",
                        },
                        "maxItems": 256,
                    },
                },
                "required": [
                    "actor_id",
                    "actor_kind",
                    "action",
                    "occurred_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordCurrentness": {
                "title": "RecordCurrentness",
                "description": "Open, dot-namespaced code naming whether a record version is the active one, such as `current` or `superseded` or `retracted`. Open by design; an unrecognized value must be preserved, not coerced to a known one.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__RecordId": {
                "title": "RecordId",
                "description": "Stable identifier of a governed record, constant across every version of that record.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "records__RecordIdentity": {
                "title": "RecordIdentity",
                "description": "The identity, version, governance layer, governance state, and currentness of one record version.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier stable across every version of this record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "Opaque version of this specific revision.",
                    },
                    "layer": {
                        "$ref": "#/$defs/records__GovernanceLayer",
                        "description": "Governance layer this record belongs to.",
                    },
                    "governance_state": {
                        "$ref": "#/$defs/records__GovernanceState",
                        "description": "This record version's position in its own governance workflow, independent of `layer` and `currentness`.",
                    },
                    "currentness": {
                        "$ref": "#/$defs/records__RecordCurrentness",
                        "description": "Whether this version is the active one.",
                    },
                    "supersedes": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The earlier record version this version replaces, when this version is itself the newer one.",
                    },
                    "superseded_by": {
                        "$ref": "#/$defs/records__SupersessionReference",
                        "description": "The newer record version that replaced this one, present when `currentness` marks this version as superseded.",
                    },
                },
                "required": [
                    "record_id",
                    "version",
                    "layer",
                    "governance_state",
                    "currentness",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordProvenance": {
                "title": "RecordProvenance",
                "description": "The full provenance envelope for one record version: identity, temporal metadata, its authoring history, the sources it draws on, and the caller-supplied assertion/extraction lineage the claim in this version came from. `assertion`/`extraction` are structurally optional so a record written before they existed still decodes, but a governance transition that replaces or carries forward a claim must bind them; enforcing that is a semantic-validation concern, not a wire-shape one.",
                "type": "object",
                "properties": {
                    "identity": {
                        "$ref": "#/$defs/records__RecordIdentity",
                        "description": "Identity, version, governance layer, and currentness of this record.",
                    },
                    "temporal": {
                        "$ref": "#/$defs/records__RecordTemporalMetadata",
                        "description": "Observed, ingested, recorded, and valid time for this record.",
                    },
                    "history": {
                        "type": "array",
                        "description": "Ordered, append-only history of actions that produced this record version. Deliberately carries no `maxItems`: history is never erased or rewritten, and every governance transition appends exactly one event, so any finite inline cap would eventually make a previously valid record impossible to transition -- and raising the cap only postpones that contradiction. Bounding a response's size is a transport/operation concern, handled outside this inline provenance invariant, never by dropping, compacting, or summarising audit history.",
                        "items": {
                            "$ref": "#/$defs/records__ProvenanceEntry",
                        },
                    },
                    "evidence_disposition": {
                        "$ref": "#/$defs/records__EvidenceDisposition",
                        "description": "Whether concrete evidence is actually available for this record. `sources` may be empty only when this disposition explicitly states evidence is unavailable; enforcing that agreement is a semantic-validation concern, not a wire-shape one.",
                    },
                    "sources": {
                        "type": "array",
                        "description": "Sources this record draws on, independent of any single history entry's evidence. May be empty only when `evidence_disposition` explicitly states evidence is unavailable.",
                        "items": {
                            "$ref": "#/$defs/records__SourceReference",
                        },
                        "maxItems": 256,
                    },
                    "assertion": {
                        "$ref": "#/$defs/records__CandidateAssertion",
                        "description": "Who asserted the claim this version carries, when, on what evidence, and the validity window they proposed. Preserved verbatim from the `memory.create` or `record.supersede` input that supplied the claim, so candidate/replacement lineage survives every governance transition.",
                    },
                    "extraction": {
                        "$ref": "#/$defs/records__CandidateExtractionMetadata",
                        "description": "Provenance of the automated extractor that produced the claim this version carries, when one did. Absent for a claim a human asserted directly.",
                    },
                },
                "required": [
                    "identity",
                    "temporal",
                    "history",
                    "evidence_disposition",
                    "sources",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordTemporalMetadata": {
                "title": "RecordTemporalMetadata",
                "description": "The distinct instants a governed record's lifecycle turns on: when the underlying fact occurred in the world, when it was observed, when the system ingested it, when this version was persisted, the window it is asserted valid for, and when it was superseded.",
                "type": "object",
                "properties": {
                    "event_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact occurred in the world (source/event time), when distinguishable from `observed_at`.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the underlying fact was observed to be true in the world, when known.",
                    },
                    "ingested_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the system first ingested the fact behind this record.",
                    },
                    "recorded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this specific version was persisted.",
                    },
                    "valid_from": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "Start of the window this record is asserted valid for, when bounded.",
                    },
                    "valid_until": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "End of the window this record is asserted valid for, when bounded.",
                    },
                    "superseded_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this record version was superseded by a newer version, present only once superseded.",
                    },
                },
                "required": [
                    "ingested_at",
                    "recorded_at",
                ],
                "unevaluatedProperties": False,
            },
            "records__RecordVersion": {
                "title": "RecordVersion",
                "description": "Opaque, server-issued version marker of one specific revision of a record. Clients must round-trip it verbatim and must never parse it.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "records__SourceKind": {
                "title": "SourceKind",
                "description": "Open, dot-namespaced code naming the kind of thing a source reference points at, such as `document` or `conversation` or `api_response`.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "records__SourceReference": {
                "title": "SourceReference",
                "description": "A pointer to the external or internal thing a record's claim came from.",
                "type": "object",
                "properties": {
                    "kind": {
                        "$ref": "#/$defs/records__SourceKind",
                        "description": "What kind of thing this reference points at.",
                    },
                    "source_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "Identifier of the source within its own system of record.",
                    },
                    "locator": {
                        "type": "string",
                        "description": "Optional locator within the source, such as a path, offset, or message id.",
                        "maxLength": 2048,
                    },
                    "retrieved_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source was read to produce the record it supports.",
                    },
                },
                "required": [
                    "kind",
                    "source_id",
                ],
                "unevaluatedProperties": False,
            },
            "records__SourceSpan": {
                "title": "SourceSpan",
                "description": "An addressable position within a source: a pointer plus an optional character span, so evidence can be pinpointed within a source rather than only referencing the source as a whole.",
                "type": "object",
                "properties": {
                    "pointer": {
                        "type": "string",
                        "description": "Locator within the source, such as a JSON Pointer, XPath, byte offset path, or line reference.",
                        "maxLength": 2048,
                    },
                    "start_offset": {
                        "type": "integer",
                        "description": "Start of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                    "end_offset": {
                        "type": "integer",
                        "description": "End of the span, in characters from the start of the pointed-at unit, when known.",
                        "minimum": 0,
                    },
                },
                "required": [
                    "pointer",
                ],
                "unevaluatedProperties": False,
            },
            "records__SupersessionReference": {
                "title": "SupersessionReference",
                "description": "A direction-neutral pointer from one record version to another related record version. The direction of the relationship comes entirely from which field on `RecordIdentity` carries it (`supersedes` vs `superseded_by`); this DTO itself states only which record and version, and why.",
                "type": "object",
                "properties": {
                    "record_id": {
                        "$ref": "#/$defs/records__RecordId",
                        "description": "Identifier of the related record.",
                    },
                    "version": {
                        "$ref": "#/$defs/records__RecordVersion",
                        "description": "The specific related version, when known.",
                    },
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Open code naming why this supersession relationship exists.",
                    },
                },
                "required": [
                    "record_id",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/SkillDraftCreateInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "SkillDraftCreateInput",
        "description": "Input for `skills.draft.create`. Opens one draft at revision 1 from a manifest, from reviewed work or fresh. The skill name is fixed for the draft's life. It publishes nothing and installs nothing: authorship never grants either.",
        "type": "object",
        "properties": {
            "manifest": {
                "$ref": "#/$defs/runtime__SkillManifest",
                "description": "The first revision of the draft's manifest.",
            },
            "source_work_ref": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The reviewed work this draft came from, when there is one.",
            },
        },
        "required": [
            "manifest",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "runtime__SkillDependency": {
                "title": "SkillDependency",
                "description": "A dependency on one exact published manifest of another skill. Resolution walks dependencies over these pinned ids, so a published skill never follows a moving dependency.",
                "type": "object",
                "properties": {
                    "skill_name": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The skill this one depends on.",
                    },
                    "manifest_id": {
                        "$ref": "#/$defs/runtime__SkillManifestId",
                        "description": "The exact published manifest this one depends on.",
                    },
                },
                "required": [
                    "skill_name",
                    "manifest_id",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__SkillManifest": {
                "title": "SkillManifest",
                "description": "A managed Skills manifest: inert data naming a skill, its version, its text, the roles it is compatible with and the capabilities it requires to be present. It grants nothing. Its field set is closed, and a member that would state a permission, tool, budget, path, network right, credential, escalation or sandbox setting is refused, never ignored.",
                "type": "object",
                "properties": {
                    "skill_name": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The skill this names.",
                    },
                    "version": {
                        "$ref": "#/$defs/runtime__SkillVersion",
                        "description": "The version of that skill.",
                    },
                    "description": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 1024,
                        "description": "What the skill is for, as inert text.",
                    },
                    "instructions": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 16384,
                        "description": "The skill's instruction text, carried as data and never executed.",
                    },
                    "references": {
                        "type": "array",
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/runtime__SkillReference",
                        },
                        "description": "Named digests of material the skill refers to.",
                    },
                    "dependencies": {
                        "type": "array",
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/runtime__SkillDependency",
                        },
                        "description": "Other skills this one needs, each pinned to one exact published manifest.",
                    },
                    "compatible_roles": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "description": "The roles this skill may be selected for.",
                    },
                    "required_capabilities": {
                        "type": "array",
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "description": "Capabilities that must be present before execution. A requirement, never a grant.",
                    },
                },
                "required": [
                    "skill_name",
                    "version",
                    "description",
                    "instructions",
                    "references",
                    "dependencies",
                    "compatible_roles",
                    "required_capabilities",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__SkillManifestId": {
                "title": "SkillManifestId",
                "description": "The immutable identity of one published skill version: `skill-` followed by the SHA-256 of its canonical manifest, spelled with exactly 64 lowercase hexadecimal characters. Identical content has one identity; changed content has another.",
                "type": "string",
                "minLength": 70,
                "maxLength": 70,
            },
            "runtime__SkillReference": {
                "title": "SkillReference",
                "description": "A named content digest of material a skill refers to. The digest is recorded and never dereferenced.",
                "type": "object",
                "properties": {
                    "name": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The name the skill uses for the referenced material.",
                    },
                    "content_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "The SHA-256 digest the referenced material or evidence must carry.",
                    },
                },
                "required": [
                    "name",
                    "content_digest",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__SkillVersion": {
                "title": "SkillVersion",
                "description": "The version of one skill: three dot-separated integers with no leading zeros. Versions of one skill order as those integers, so two of them never tie.",
                "type": "string",
                "minLength": 5,
                "maxLength": 20,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/SkillDraftCreateResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "SkillDraftCreateResult",
        "description": "Result of `skills.draft.create`: the draft as recorded at its first revision. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "draft_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The draft this names.",
            },
            "skill_name": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The skill this names.",
            },
            "draft_revision": {
                "type": "integer",
                "minimum": 1,
                "description": "The revision a draft stands at, numbered from 1.",
            },
            "version": {
                "$ref": "#/$defs/runtime__SkillVersion",
                "description": "The version of that skill.",
            },
            "manifest_id": {
                "$ref": "#/$defs/runtime__SkillManifestId",
                "description": "The immutable identity of one published skill version.",
            },
            "created_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core recorded the draft.",
            },
        },
        "required": [
            "draft_id",
            "skill_name",
            "draft_revision",
            "version",
            "manifest_id",
            "created_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "runtime__SkillManifestId": {
                "title": "SkillManifestId",
                "description": "The immutable identity of one published skill version: `skill-` followed by the SHA-256 of its canonical manifest, spelled with exactly 64 lowercase hexadecimal characters. Identical content has one identity; changed content has another.",
                "type": "string",
                "minLength": 70,
                "maxLength": 70,
            },
            "runtime__SkillVersion": {
                "title": "SkillVersion",
                "description": "The version of one skill: three dot-separated integers with no leading zeros. Versions of one skill order as those integers, so two of them never tie.",
                "type": "string",
                "minLength": 5,
                "maxLength": 20,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/SkillDraftUpdateInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "SkillDraftUpdateInput",
        "description": "Input for `skills.draft.update`. Appends one revision to a draft, and only on top of the revision the caller last read. A stale `expected_revision` is a conflict, so two authors never overwrite each other. A submitted draft is closed to revision.",
        "type": "object",
        "properties": {
            "draft_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The draft this names.",
            },
            "expected_revision": {
                "type": "integer",
                "minimum": 1,
                "description": "The draft revision the caller last read. A different current revision is a conflict.",
            },
            "manifest": {
                "$ref": "#/$defs/runtime__SkillManifest",
                "description": "The manifest, as inert data.",
            },
        },
        "required": [
            "draft_id",
            "expected_revision",
            "manifest",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "runtime__SkillDependency": {
                "title": "SkillDependency",
                "description": "A dependency on one exact published manifest of another skill. Resolution walks dependencies over these pinned ids, so a published skill never follows a moving dependency.",
                "type": "object",
                "properties": {
                    "skill_name": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The skill this one depends on.",
                    },
                    "manifest_id": {
                        "$ref": "#/$defs/runtime__SkillManifestId",
                        "description": "The exact published manifest this one depends on.",
                    },
                },
                "required": [
                    "skill_name",
                    "manifest_id",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__SkillManifest": {
                "title": "SkillManifest",
                "description": "A managed Skills manifest: inert data naming a skill, its version, its text, the roles it is compatible with and the capabilities it requires to be present. It grants nothing. Its field set is closed, and a member that would state a permission, tool, budget, path, network right, credential, escalation or sandbox setting is refused, never ignored.",
                "type": "object",
                "properties": {
                    "skill_name": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The skill this names.",
                    },
                    "version": {
                        "$ref": "#/$defs/runtime__SkillVersion",
                        "description": "The version of that skill.",
                    },
                    "description": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 1024,
                        "description": "What the skill is for, as inert text.",
                    },
                    "instructions": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 16384,
                        "description": "The skill's instruction text, carried as data and never executed.",
                    },
                    "references": {
                        "type": "array",
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/runtime__SkillReference",
                        },
                        "description": "Named digests of material the skill refers to.",
                    },
                    "dependencies": {
                        "type": "array",
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/runtime__SkillDependency",
                        },
                        "description": "Other skills this one needs, each pinned to one exact published manifest.",
                    },
                    "compatible_roles": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "description": "The roles this skill may be selected for.",
                    },
                    "required_capabilities": {
                        "type": "array",
                        "maxItems": 16,
                        "items": {
                            "$ref": "#/$defs/common__Identifier",
                        },
                        "description": "Capabilities that must be present before execution. A requirement, never a grant.",
                    },
                },
                "required": [
                    "skill_name",
                    "version",
                    "description",
                    "instructions",
                    "references",
                    "dependencies",
                    "compatible_roles",
                    "required_capabilities",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__SkillManifestId": {
                "title": "SkillManifestId",
                "description": "The immutable identity of one published skill version: `skill-` followed by the SHA-256 of its canonical manifest, spelled with exactly 64 lowercase hexadecimal characters. Identical content has one identity; changed content has another.",
                "type": "string",
                "minLength": 70,
                "maxLength": 70,
            },
            "runtime__SkillReference": {
                "title": "SkillReference",
                "description": "A named content digest of material a skill refers to. The digest is recorded and never dereferenced.",
                "type": "object",
                "properties": {
                    "name": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The name the skill uses for the referenced material.",
                    },
                    "content_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "The SHA-256 digest the referenced material or evidence must carry.",
                    },
                },
                "required": [
                    "name",
                    "content_digest",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__SkillVersion": {
                "title": "SkillVersion",
                "description": "The version of one skill: three dot-separated integers with no leading zeros. Versions of one skill order as those integers, so two of them never tie.",
                "type": "string",
                "minLength": 5,
                "maxLength": 20,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/SkillDraftUpdateResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "SkillDraftUpdateResult",
        "description": "Result of `skills.draft.update`: the revision the draft now stands at. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "draft_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The draft this names.",
            },
            "draft_revision": {
                "type": "integer",
                "minimum": 1,
                "description": "The revision a draft stands at, numbered from 1.",
            },
            "version": {
                "$ref": "#/$defs/runtime__SkillVersion",
                "description": "The version of that skill.",
            },
            "manifest_id": {
                "$ref": "#/$defs/runtime__SkillManifestId",
                "description": "The immutable identity of one published skill version.",
            },
            "updated_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core recorded the revision.",
            },
        },
        "required": [
            "draft_id",
            "draft_revision",
            "version",
            "manifest_id",
            "updated_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "runtime__SkillManifestId": {
                "title": "SkillManifestId",
                "description": "The immutable identity of one published skill version: `skill-` followed by the SHA-256 of its canonical manifest, spelled with exactly 64 lowercase hexadecimal characters. Identical content has one identity; changed content has another.",
                "type": "string",
                "minLength": 70,
                "maxLength": 70,
            },
            "runtime__SkillVersion": {
                "title": "SkillVersion",
                "description": "The version of one skill: three dot-separated integers with no leading zeros. Versions of one skill order as those integers, so two of them never tie.",
                "type": "string",
                "minLength": 5,
                "maxLength": 20,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/SkillProposalSubmitInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "SkillProposalSubmitInput",
        "description": "Input for `skills.proposal.submit`. Sends the draft's latest revision to the publisher queue, once, with the evidence the author cites. Submitting grants no publication.",
        "type": "object",
        "properties": {
            "draft_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The draft this names.",
            },
            "expected_revision": {
                "type": "integer",
                "minimum": 1,
                "description": "The draft revision the caller last read. A different current revision is a conflict.",
            },
            "evidence_refs": {
                "type": "array",
                "maxItems": 8,
                "items": {
                    "$ref": "#/$defs/runtime__SkillEvidenceRef",
                },
                "description": "The evidence the author cites for the proposal.",
            },
        },
        "required": [
            "draft_id",
            "expected_revision",
            "evidence_refs",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "runtime__SkillEvidenceRef": {
                "title": "SkillEvidenceRef",
                "description": "A reference to reviewing evidence: its identifier and the content digest it must carry. Recorded for audit and never dereferenced here.",
                "type": "object",
                "properties": {
                    "evidence_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The identifier of the reviewing evidence.",
                    },
                    "content_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "The SHA-256 digest the referenced material or evidence must carry.",
                    },
                },
                "required": [
                    "evidence_id",
                    "content_digest",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/SkillProposalSubmitResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "SkillProposalSubmitResult",
        "description": "Result of `skills.proposal.submit`: the proposal that now waits for a publisher. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "proposal_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The proposal this names.",
            },
            "draft_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The draft this names.",
            },
            "draft_revision": {
                "type": "integer",
                "minimum": 1,
                "description": "The revision a draft stands at, numbered from 1.",
            },
            "submitted_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core recorded the proposal.",
            },
        },
        "required": [
            "proposal_id",
            "draft_id",
            "draft_revision",
            "submitted_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerDeclareInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerDeclareInput",
        "description": "Input for `trigger.declare`. Declares one trigger, bound to one Project and one released Workflow version, with the subscription state it starts in, as one fenced write. Declaring starts nothing by itself. A `schedule` trigger may carry a `schedule`, which Core records with the declaring principal; Core's schedule dispatcher, when it is switched on (it is not in this build), evaluates that schedule and posts one chat turn per due occurrence, re-checking the subscription and that principal's current authority at every dispatch. Any other trigger admits a stimulus only through `trigger.ingest`. A later declaration of the same trigger is a new numbered version. It may change the Workflow version, plan, event contract or configuration, but never the trigger's kind, Project or Workflow. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project the trigger belongs to.",
            },
            "workflow_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Workflow the trigger starts.",
            },
            "trigger_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The trigger, named by its caller and unique within the workspace.",
            },
            "trigger_kind": {
                "$ref": "#/$defs/runtime__TriggerKind",
                "description": "The kind of stimulus the trigger declares.",
            },
            "workflow_version": {
                "$ref": "#/$defs/common__ReleaseVersion",
                "description": "The released Workflow version this declaration binds.",
            },
            "plan_hash": {
                "$ref": "#/$defs/jobs__ContentChecksum",
                "description": "Digest of the sealed plan of that Workflow version.",
            },
            "event_type": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one event type this trigger admits.",
            },
            "event_contract_digest": {
                "$ref": "#/$defs/jobs__ContentChecksum",
                "description": "Digest of the event contract a stimulus of this trigger must satisfy.",
            },
            "configuration_digest": {
                "$ref": "#/$defs/jobs__ContentChecksum",
                "description": "Digest of the trigger's configuration.",
            },
            "subscription_state": {
                "$ref": "#/$defs/runtime__TriggerInitialSubscriptionState",
                "description": "The state the subscription starts in.",
            },
            "subscription_reason": {
                "$ref": "#/$defs/common__OpenCode",
                "description": "Open code naming why the subscription starts in that state.",
            },
            "schedule": {
                "$ref": "#/$defs/runtime__TriggerSchedule",
                "description": "What a `schedule` trigger runs and when. Only a `schedule` trigger of the chat-turn Workflow may carry one, and `configuration_digest` must then be the SHA-256 of its canonical JSON, or the declaration is refused.",
            },
        },
        "required": [
            "project_id",
            "workflow_id",
            "trigger_id",
            "trigger_kind",
            "workflow_version",
            "plan_hash",
            "event_type",
            "event_contract_digest",
            "configuration_digest",
            "subscription_state",
            "subscription_reason",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__DurationMs": {
                "title": "DurationMs",
                "description": "A bounded non-negative duration in milliseconds.",
                "type": "integer",
                "minimum": 0,
                "maximum": 86400000,
            },
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__ReleaseVersion": {
                "title": "ReleaseVersion",
                "description": "A SemVer 2.0.0 release string identifying a concrete build, not a contract.",
                "type": "string",
                "pattern": "^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(?:-((?:0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)(?:\\.(?:0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\\+([0-9a-zA-Z-]+(?:\\.[0-9a-zA-Z-]+)*))?$(?![\\s\\S])",
                "maxLength": 128,
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "runtime__TriggerInitialSubscriptionState": {
                "title": "TriggerInitialSubscriptionState",
                "description": "The state a trigger's subscription starts in. A subscription begins `active` or `paused`; nothing returns to the start.",
                "type": "string",
                "enum": [
                    "active",
                    "paused",
                ],
            },
            "runtime__TriggerKind": {
                "title": "TriggerKind",
                "description": "The kind of stimulus a trigger declares. Closed: a value outside this vocabulary is refused. Declaring a kind starts nothing. A `schedule` trigger that carries a `TriggerSchedule` is evaluated by Core's schedule dispatcher, which is built but not switched on in this build; every other stimulus is admitted through `trigger.ingest`.",
                "type": "string",
                "enum": [
                    "manual",
                    "schedule",
                    "webhook",
                    "cloudevent",
                    "catalogue_event",
                ],
            },
            "runtime__TriggerSchedule": {
                "title": "TriggerSchedule",
                "description": "A schedule (owner decisions A10 and A11): an RFC 5545 rule evaluated in an IANA time zone from a local start, and the one chat turn each due occurrence posts. An occurrence is identified by its due instant, computed in the zone with RFC 5545's rules: a local time in a daylight-saving gap is read with the offset before the gap, and a repeated local time names its first occurrence. A missed occurrence is skipped and recorded; with `catch_up_window_ms` the latest missed occurrence, and only it, is still posted while it is at most that late. Core posts the message as a `service` author for the declaring principal, with the text's provenance `human`, into `conversation_id`. Core stores the schedule as canonical UTF-8 JSON of at most 262655 bytes, which every schedule whose fields are within their own bounds fits; a larger one is refused at declaration as `invalid_request`, before anything is written.",
                "type": "object",
                "properties": {
                    "rrule": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 256,
                        "description": "An RFC 5545 RRULE value in the subset Core evaluates: `FREQ=DAILY` or `FREQ=WEEKLY`, with optional `INTERVAL`, `BYDAY` (`MO` to `SU`), `BYHOUR` and `BYMINUTE`. Any other part is refused.",
                    },
                    "time_zone": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 64,
                        "description": "The IANA time zone the rule is evaluated in.",
                    },
                    "start": {
                        "type": "string",
                        "minLength": 19,
                        "maxLength": 19,
                        "description": "DTSTART: the local wall time in `time_zone` the rule counts from, as `YYYY-MM-DDTHH:MM:SS` with no offset; Core refuses any other form. No occurrence precedes it.",
                    },
                    "catch_up_window_ms": {
                        "$ref": "#/$defs/common__DurationMs",
                        "description": "Opt-in: how late the latest missed occurrence may be and still be posted, once. Absent or zero, a missed occurrence is never posted.",
                    },
                    "conversation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The Conversation each occurrence posts into, chosen when the schedule is made. It must be active when the schedule is declared and at each dispatch.",
                    },
                    "message_text": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 262081,
                        "description": "The message the owner wrote when making the schedule; posted unchanged as the occurrence's one text part. Core admits only a text Chat can store as that part: Chat stores a submission's parts as canonical UTF-8 JSON of at most 262144 bytes, so the text is at most 262081 bytes once JSON-escaped (a quote, backslash or control character takes more than its own bytes). JSON Schema counts characters, so `maxLength` states 262081, which is never tighter than Core's bound; a longer text is refused at declaration as `invalid_request`.",
                    },
                },
                "required": [
                    "rrule",
                    "time_zone",
                    "start",
                    "conversation_id",
                    "message_text",
                ],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerDeclareResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerDeclareResult",
        "description": "Result of `trigger.declare`: the declaration as recorded, and the subscription it starts in. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "trigger_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The declared trigger.",
            },
            "declaration_sequence": {
                "type": "integer",
                "minimum": 1,
                "description": "The number this declaration took in the trigger's history.",
            },
            "subscription_state": {
                "$ref": "#/$defs/runtime__TriggerSubscriptionState",
                "description": "The subscription state the trigger now holds.",
            },
            "subscription_sequence": {
                "type": "integer",
                "minimum": 1,
                "description": "The number the initial subscription event took.",
            },
            "declared_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core recorded the declaration.",
            },
        },
        "required": [
            "trigger_id",
            "declaration_sequence",
            "subscription_state",
            "subscription_sequence",
            "declared_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "runtime__TriggerSubscriptionState": {
                "title": "TriggerSubscriptionState",
                "description": "The state of one trigger's subscription. `disabled` is terminal. Only an `active` subscription admits a stimulus; any other state dead-letters it as `inactive_trigger`.",
                "type": "string",
                "enum": [
                    "active",
                    "paused",
                    "unavailable",
                    "disabled",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerHealthInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerHealthInput",
        "description": "Input for `trigger.health`: a bounded read of trigger health for one Project and one Workflow. Without `trigger_id` it reads one page of that Workflow's triggers, ordered by trigger identifier. With `trigger_id` it reads that one trigger, and `limit` and `page` must be absent. `observation_limit` bounds how many recent observations each trigger returns, newest first. A trigger of another Project or Workflow reads as not found, never as someone else's. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project whose triggers to read.",
            },
            "workflow_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Workflow whose triggers to read.",
            },
            "trigger_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The one trigger to read. Absent reads a page of the Workflow's triggers.",
            },
            "observation_limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "Most recent observations to return per trigger, newest first. Absent reads 5.",
            },
            "limit": {
                "$ref": "#/$defs/common__PageLimit",
                "description": "Most triggers to return in this page. The server returns at most 50.",
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "Continuation position from a prior page. Absent means the first page.",
            },
        },
        "required": [
            "project_id",
            "workflow_id",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__PageLimit": {
                "title": "PageLimit",
                "description": "A bounded positive page size a caller requests for a paginated read.",
                "type": "integer",
                "minimum": 1,
                "maximum": 1000,
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerHealthResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerHealthResult",
        "description": "Result of `trigger.health`. Expose trigger health through a shared aggregation keyed by Project/Workflow, including per-trigger subscription state, last observation, delivery/processing status, failures and uncertainty. Each trigger reports its subscription, its last observation, the delivery and processing status of its recent observations, the failures among them, and the uncertainty they carry. Uncertainty is derived on read and never stored as a guess. `delivery_counts` and `failures` cover only the observations returned, while `observation_total` counts the trigger's whole history.",
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "description": "The triggers in this page, ordered by trigger identifier. One item for an exact read.",
                "items": {
                    "$ref": "#/$defs/runtime__TriggerHealth",
                },
                "maxItems": 50,
            },
            "page": {
                "$ref": "#/$defs/common__PageMetadata",
                "description": "The position this read reached. A continuation token means more triggers remain; `{}` means the read is exhausted.",
            },
        },
        "required": [
            "items",
            "page",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpaqueToken": {
                "title": "OpaqueToken",
                "description": "A bounded, server-issued opaque token. Clients must round-trip it verbatim and must never parse it. The pattern's trailing negative lookahead is an end-of-input assertion, not a widening of the character domain: a bare `$` matches before a final line terminator in some conforming regex engines, so a token spelled with a trailing newline would be schema-valid while the semantic validators -- which match the whole string -- refuse it. The lookahead pins the anchor to absolute end of input, so strict schema and semantic validation accept exactly the same tokens.",
                "type": "string",
                "minLength": 1,
                "maxLength": 512,
                "pattern": "^[!-~]+$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__PageMetadata": {
                "title": "PageMetadata",
                "description": "A pagination position. Direction-neutral: the same shape is read differently on a request than on a result, and neither reading is the other's default. On a request, an absent `page` asks for the first page, and a present `page` must actually name a continuation token -- `{}` states nothing to continue from and is invalid. On a result, `page` is always present and states the position this read reached: a continuation token means more remains, and `{}` means the read is exhausted. Exhaustion is therefore stated, never implied by an absent field -- one spelling on every paginated result, so a caller never has to know which result type it is holding to know what 'no next page' looks like. Token issuance, encoding, expiry, and the bindings a token proves are deliberately out of scope here; a token is opaque, and a reader that needs to prove what one was bound to takes that binding as separate trusted input rather than parsing the token.",
                "type": "object",
                "properties": {
                    "continuation_token": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "Opaque cursor. On a request, the position to continue from; on a result, the position the next page starts at. Absent on a result means the read is exhausted, which is why an exhausted result still carries `page` as `{}` rather than dropping the field.",
                    },
                },
                "required": [],
                "unevaluatedProperties": False,
            },
            "common__ReleaseVersion": {
                "title": "ReleaseVersion",
                "description": "A SemVer 2.0.0 release string identifying a concrete build, not a contract.",
                "type": "string",
                "pattern": "^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)(?:-((?:0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*)(?:\\.(?:0|[1-9][0-9]*|[0-9]*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\\+([0-9a-zA-Z-]+(?:\\.[0-9a-zA-Z-]+)*))?$(?![\\s\\S])",
                "maxLength": 128,
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
            "jobs__JobState": {
                "title": "JobState",
                "description": "Open, dot-namespaced code naming where a job stands in its lifecycle, such as `queued` or `running` or `succeeded` or `failed` or `cancelled`. Open by design so a compatible minor release can add states without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "runtime__RunStatus": {
                "title": "RunStatus",
                "description": "Where a canonical `Run` stands. A Core-owned vocabulary, deliberately neither the scheduler's `JobState` (which cannot express waiting) nor the control plane's run status (which is not durable): `admitted` is accepted with a policy and budget snapshot pinned but not yet executing, `running` is executing, `waiting` is durably suspended on a `Wait`, `succeeded` completed with every step succeeded, `partially_completed` reached the end with some step not succeeded, `failed` ended on a failure, `cancelled` was stopped by request, and `uncertain` means the outcome of at least one effect is not known and has not been reconciled. Closed at the schema and open on the wire: an unrecognized status decodes and is preserved verbatim, but no semantic decision may be taken from it -- it is never terminal, never successful, never a licence to start a new effect.",
                "type": "string",
                "enum": [
                    "admitted",
                    "running",
                    "waiting",
                    "succeeded",
                    "partially_completed",
                    "failed",
                    "cancelled",
                    "uncertain",
                ],
            },
            "runtime__TriggerDeliveryCounts": {
                "title": "TriggerDeliveryCounts",
                "description": "How many of a trigger's returned observations carry each delivery status.",
                "type": "object",
                "properties": {
                    "accepted": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Observations accepted.",
                    },
                    "duplicate": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Observations that repeat an accepted one.",
                    },
                    "dead_lettered": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Observations recorded and not admitted.",
                    },
                    "uncertain": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Observations whose delivery could not be confirmed.",
                    },
                },
                "required": [
                    "accepted",
                    "duplicate",
                    "dead_lettered",
                    "uncertain",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__TriggerDeliveryStatus": {
                "title": "TriggerDeliveryStatus",
                "description": "What happened to one stimulus at the door. `accepted` is a stimulus the trigger admitted. `duplicate` repeats an accepted stimulus with identical content. `dead_lettered` was recorded and not admitted, and its reason says why. `uncertain` could not be confirmed. Delivery says nothing about whether work ran; that is `TriggerProcessingStatus`.",
                "type": "string",
                "enum": [
                    "accepted",
                    "duplicate",
                    "dead_lettered",
                    "uncertain",
                ],
            },
            "runtime__TriggerFailure": {
                "title": "TriggerFailure",
                "description": "One failure a trigger's telemetry can state, with where it was read from. `reason` is a code, never free text.",
                "type": "object",
                "properties": {
                    "trigger_observation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The observation the failure belongs to.",
                    },
                    "source": {
                        "$ref": "#/$defs/runtime__TriggerFailureSource",
                        "description": "Where the failure was read from.",
                    },
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Why it failed.",
                    },
                },
                "required": [
                    "trigger_observation_id",
                    "source",
                    "reason",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__TriggerFailureSource": {
                "title": "TriggerFailureSource",
                "description": "Where a trigger failure was read from: the delivery door, the job ledger or the run ledger.",
                "type": "string",
                "enum": [
                    "delivery",
                    "job",
                    "run",
                ],
            },
            "runtime__TriggerHealth": {
                "title": "TriggerHealth",
                "description": "One trigger's health: its declaration, its subscription, its last observation and recent observations, and the failures and uncertainty among them.",
                "type": "object",
                "properties": {
                    "trigger_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The trigger.",
                    },
                    "trigger_kind": {
                        "$ref": "#/$defs/runtime__TriggerKind",
                        "description": "The kind the trigger declares.",
                    },
                    "workflow_version": {
                        "$ref": "#/$defs/common__ReleaseVersion",
                        "description": "The Workflow version of its latest declaration.",
                    },
                    "declaration_sequence": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "The number of its latest declaration.",
                    },
                    "event_type": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The event type its latest declaration admits.",
                    },
                    "subscription": {
                        "$ref": "#/$defs/runtime__TriggerSubscriptionHealth",
                        "description": "Its current subscription.",
                    },
                    "last_observation": {
                        "$ref": "#/$defs/runtime__TriggerObservationHealth",
                        "description": "Its newest observation. Absent when none was recorded.",
                    },
                    "observation_total": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "How many observations it has recorded across its whole history.",
                    },
                    "observations": {
                        "type": "array",
                        "description": "Its newest observations, newest first, up to the requested observation limit.",
                        "items": {
                            "$ref": "#/$defs/runtime__TriggerObservationHealth",
                        },
                        "maxItems": 20,
                    },
                    "delivery_counts": {
                        "$ref": "#/$defs/runtime__TriggerDeliveryCounts",
                        "description": "How many of the observations returned carry each delivery status.",
                    },
                    "failures": {
                        "type": "array",
                        "description": "Failures among the observations returned.",
                        "items": {
                            "$ref": "#/$defs/runtime__TriggerFailure",
                        },
                    },
                    "uncertainty": {
                        "type": "array",
                        "description": "Uncertainty carried by the subscription and the observations returned.",
                        "items": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                    },
                },
                "required": [
                    "trigger_id",
                    "trigger_kind",
                    "workflow_version",
                    "declaration_sequence",
                    "event_type",
                    "subscription",
                    "observation_total",
                    "observations",
                    "delivery_counts",
                    "failures",
                    "uncertainty",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__TriggerKind": {
                "title": "TriggerKind",
                "description": "The kind of stimulus a trigger declares. Closed: a value outside this vocabulary is refused. Declaring a kind starts nothing. A `schedule` trigger that carries a `TriggerSchedule` is evaluated by Core's schedule dispatcher, which is built but not switched on in this build; every other stimulus is admitted through `trigger.ingest`.",
                "type": "string",
                "enum": [
                    "manual",
                    "schedule",
                    "webhook",
                    "cloudevent",
                    "catalogue_event",
                ],
            },
            "runtime__TriggerObservationHealth": {
                "title": "TriggerObservationHealth",
                "description": "One recorded observation of a trigger: what it was, what the door decided, and how far its processing has got. It carries digests and bounded metadata, never the event payload.",
                "type": "object",
                "properties": {
                    "trigger_observation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The observation.",
                    },
                    "observation_sequence": {
                        "type": "integer",
                        "minimum": 1,
                        "description": "The number it took in the trigger's history.",
                    },
                    "event_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The event's identifier as its source named it.",
                    },
                    "event_idempotency_key": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The source's key for the event.",
                    },
                    "event_type": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The event type the stimulus carried.",
                    },
                    "envelope_digest": {
                        "$ref": "#/$defs/jobs__ContentChecksum",
                        "description": "Digest of the event envelope.",
                    },
                    "occurred_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When the source said the event occurred. Absent means that time is unknown.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When Core observed the stimulus.",
                    },
                    "delivery_status": {
                        "$ref": "#/$defs/runtime__TriggerDeliveryStatus",
                        "description": "What the door decided.",
                    },
                    "delivery_reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Why the stimulus was dead-lettered or left uncertain. Present for those two statuses.",
                    },
                    "duplicate_of_observation_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The accepted observation a duplicate repeats. Present for a duplicate.",
                    },
                    "job_id": {
                        "$ref": "#/$defs/common__OpaqueToken",
                        "description": "The job this observation is linked to, when it is linked.",
                    },
                    "run_id": {
                        "$ref": "#/$defs/common__Identifier",
                        "description": "The run this observation is linked to, when it is linked.",
                    },
                    "processing": {
                        "$ref": "#/$defs/runtime__TriggerProcessingStatus",
                        "description": "How far the work the stimulus started has got.",
                    },
                    "job_state": {
                        "$ref": "#/$defs/jobs__JobState",
                        "description": "The linked job's latest recorded state, when a job is linked and known.",
                    },
                    "run_status": {
                        "$ref": "#/$defs/runtime__RunStatus",
                        "description": "The linked run's latest recorded status, when a run is linked and known.",
                    },
                    "uncertainty": {
                        "type": "array",
                        "description": "Uncertainty derived for this observation.",
                        "items": {
                            "$ref": "#/$defs/common__OpenCode",
                        },
                    },
                },
                "required": [
                    "trigger_observation_id",
                    "observation_sequence",
                    "event_id",
                    "event_idempotency_key",
                    "event_type",
                    "envelope_digest",
                    "observed_at",
                    "delivery_status",
                    "processing",
                    "uncertainty",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__TriggerProcessingStatus": {
                "title": "TriggerProcessingStatus",
                "description": "How far the work a stimulus started has got, read from the job and run ledgers through the observation's link. `not_applicable` is a stimulus that was not accepted. `unlinked` is an accepted stimulus with no job or run linked, which every stimulus `trigger.ingest` admits in this build, since it starts no work. Acceptance alone never reads as `succeeded`.",
                "type": "string",
                "enum": [
                    "not_applicable",
                    "unlinked",
                    "unknown",
                    "pending",
                    "in_progress",
                    "succeeded",
                    "partially_completed",
                    "failed",
                    "cancelled",
                    "uncertain",
                ],
            },
            "runtime__TriggerSubscriptionHealth": {
                "title": "TriggerSubscriptionHealth",
                "description": "One trigger's current subscription. `state` is absent only when no subscription was ever recorded for it.",
                "type": "object",
                "properties": {
                    "state": {
                        "$ref": "#/$defs/runtime__TriggerSubscriptionState",
                        "description": "The state the subscription is in now.",
                    },
                    "reason": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Why it is in that state.",
                    },
                    "observed_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When Core recorded that state.",
                    },
                    "subscription_sequence": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "The number of the latest subscription event, or 0 when none was recorded.",
                    },
                },
                "required": [
                    "subscription_sequence",
                ],
                "unevaluatedProperties": False,
            },
            "runtime__TriggerSubscriptionState": {
                "title": "TriggerSubscriptionState",
                "description": "The state of one trigger's subscription. `disabled` is terminal. Only an `active` subscription admits a stimulus; any other state dead-letters it as `inactive_trigger`.",
                "type": "string",
                "enum": [
                    "active",
                    "paused",
                    "unavailable",
                    "disabled",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerIngestInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerIngestInput",
        "description": "Input for `trigger.ingest`: one synchronous, one-shot admission of one stimulus to a declared trigger. Core records exactly one observation of it, with its delivery decision and a digest of its envelope; the envelope and its payload are never stored. The decision is taken from the trigger's current declaration and subscription. An `active` subscription with a matching event type admits the stimulus. Any other state, or a mismatched type, is recorded as dead-lettered. A repeat of an accepted stimulus under the same event idempotency key is recorded as a duplicate when its digest matches, and refused as `idempotency_conflict` when it does not. A trigger whose current declaration carries a `schedule` admits no stimulus here, since Core's schedule dispatcher delivers its occurrences, and no trigger admits an `event_idempotency_key` beginning `sched-`, which that dispatcher reserves: both are refused as `invalid_request` and write nothing. Every admission in this build is record-only: it starts no job or run, so its processing reads `unlinked`. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project the trigger must belong to.",
            },
            "workflow_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Workflow the trigger must start.",
            },
            "trigger_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The declared trigger the stimulus is delivered to.",
            },
            "event_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The event's identifier as its source names it.",
            },
            "event_idempotency_key": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The source's key for this event. An accepted key admits its event once; a repeat is a duplicate. A key beginning `sched-` is reserved for Core's schedule dispatcher and refused. This is not the request's idempotency key.",
            },
            "event_type": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The event type the stimulus carries.",
            },
            "envelope_digest": {
                "$ref": "#/$defs/jobs__ContentChecksum",
                "description": "Digest of the event envelope as the source sent it.",
            },
            "occurred_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When the source says the event occurred, when it says so. Absent leaves the source time unknown.",
            },
        },
        "required": [
            "project_id",
            "workflow_id",
            "trigger_id",
            "event_id",
            "event_idempotency_key",
            "event_type",
            "envelope_digest",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "jobs__ContentChecksum": {
                "title": "ContentChecksum",
                "description": "A SHA-256 content digest, spelled `sha256:` followed by exactly 64 lowercase hexadecimal characters. Deliberately narrower than the general `EvidenceChecksum`: this is not an opaque server token a client round-trips but a value the caller and the server must be able to recompute and compare byte for byte over the same staged bytes, so exactly one algorithm, one length, and one letter case are admitted. Stated as what v1 initially requires: admitting a further algorithm later is an additive widening of this pattern, not a redefinition of what a checksum means.",
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "pattern": "^sha256:[0-9a-f]{64}$(?![\\s\\S])",
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerIngestResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerIngestResult",
        "description": "Result of `trigger.ingest`: what the door decided and what that decision means for processing. Delivery and processing are separate fields. A dead-lettered or duplicate delivery reads `not_applicable`, and an accepted record-only delivery reads `unlinked`, never `succeeded`. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "trigger_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The trigger the stimulus was delivered to.",
            },
            "trigger_observation_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The observation recorded for this stimulus.",
            },
            "observation_sequence": {
                "type": "integer",
                "minimum": 1,
                "description": "The number this observation took in the trigger's history.",
            },
            "delivery_status": {
                "$ref": "#/$defs/runtime__TriggerDeliveryStatus",
                "description": "What the door decided.",
            },
            "delivery_reason": {
                "$ref": "#/$defs/common__OpenCode",
                "description": "Why the stimulus was dead-lettered. Present for a dead-lettered delivery: `inactive_trigger` or `event_type_mismatch` in this build.",
            },
            "duplicate_of_observation_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The accepted observation a duplicate repeats. Present for a duplicate.",
            },
            "processing": {
                "$ref": "#/$defs/runtime__TriggerProcessingStatus",
                "description": "How far the work the stimulus started has got.",
            },
            "uncertainty": {
                "type": "array",
                "description": "Uncertainty derived for this observation, such as `processing_unlinked` or `source_time_unknown`.",
                "items": {
                    "$ref": "#/$defs/common__OpenCode",
                },
            },
            "observed_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core observed the stimulus.",
            },
        },
        "required": [
            "trigger_id",
            "trigger_observation_id",
            "observation_sequence",
            "delivery_status",
            "processing",
            "uncertainty",
            "observed_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "runtime__TriggerDeliveryStatus": {
                "title": "TriggerDeliveryStatus",
                "description": "What happened to one stimulus at the door. `accepted` is a stimulus the trigger admitted. `duplicate` repeats an accepted stimulus with identical content. `dead_lettered` was recorded and not admitted, and its reason says why. `uncertain` could not be confirmed. Delivery says nothing about whether work ran; that is `TriggerProcessingStatus`.",
                "type": "string",
                "enum": [
                    "accepted",
                    "duplicate",
                    "dead_lettered",
                    "uncertain",
                ],
            },
            "runtime__TriggerProcessingStatus": {
                "title": "TriggerProcessingStatus",
                "description": "How far the work a stimulus started has got, read from the job and run ledgers through the observation's link. `not_applicable` is a stimulus that was not accepted. `unlinked` is an accepted stimulus with no job or run linked, which every stimulus `trigger.ingest` admits in this build, since it starts no work. Acceptance alone never reads as `succeeded`.",
                "type": "string",
                "enum": [
                    "not_applicable",
                    "unlinked",
                    "unknown",
                    "pending",
                    "in_progress",
                    "succeeded",
                    "partially_completed",
                    "failed",
                    "cancelled",
                    "uncertain",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerLifecycleInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerLifecycleInput",
        "description": "Input for `trigger.lifecycle`. Moves one declared trigger's subscription to a new state, through the transitions the trigger store enforces: `active` moves to `paused`, `unavailable` or `disabled`; `paused` moves to `active` or `disabled`; `unavailable` moves to `active`, `paused` or `disabled`; `disabled` moves nowhere. An invalid move is refused as `conflict`. The trigger must be bound to the Project and Workflow named, or it reads as not found. Workspace-scoped through the request envelope's selected workspace.",
        "type": "object",
        "properties": {
            "project_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Project the trigger must belong to.",
            },
            "workflow_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The Workflow the trigger must start.",
            },
            "trigger_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The declared trigger whose subscription moves.",
            },
            "subscription_state": {
                "$ref": "#/$defs/runtime__TriggerSubscriptionState",
                "description": "The state to move the subscription to.",
            },
            "reason": {
                "$ref": "#/$defs/common__OpenCode",
                "description": "Open code naming why the subscription moves.",
            },
        },
        "required": [
            "project_id",
            "workflow_id",
            "trigger_id",
            "subscription_state",
            "reason",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "runtime__TriggerSubscriptionState": {
                "title": "TriggerSubscriptionState",
                "description": "The state of one trigger's subscription. `disabled` is terminal. Only an `active` subscription admits a stimulus; any other state dead-letters it as `inactive_trigger`.",
                "type": "string",
                "enum": [
                    "active",
                    "paused",
                    "unavailable",
                    "disabled",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/runtime.schema.json#/$defs/TriggerLifecycleResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "TriggerLifecycleResult",
        "description": "Result of `trigger.lifecycle`: the subscription state the trigger now holds. A replay under the same idempotency key returns this result without a second write.",
        "type": "object",
        "properties": {
            "trigger_id": {
                "$ref": "#/$defs/common__Identifier",
                "description": "The trigger whose subscription moved.",
            },
            "subscription_state": {
                "$ref": "#/$defs/runtime__TriggerSubscriptionState",
                "description": "The subscription state now held.",
            },
            "subscription_sequence": {
                "type": "integer",
                "minimum": 1,
                "description": "The number this subscription event took.",
            },
            "reason": {
                "$ref": "#/$defs/common__OpenCode",
                "description": "The reason recorded for the move.",
            },
            "observed_at": {
                "$ref": "#/$defs/common__Timestamp",
                "description": "When Core recorded the move.",
            },
        },
        "required": [
            "trigger_id",
            "subscription_state",
            "subscription_sequence",
            "reason",
            "observed_at",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__Identifier": {
                "title": "Identifier",
                "description": "Generic bounded, non-empty identifier used for clients, principals, roles, and deprecations.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "runtime__TriggerSubscriptionState": {
                "title": "TriggerSubscriptionState",
                "description": "The state of one trigger's subscription. `disabled` is terminal. Only an `active` subscription admits a stimulus; any other state dead-letters it as `inactive_trigger`.",
                "type": "string",
                "enum": [
                    "active",
                    "paused",
                    "unavailable",
                    "disabled",
                ],
            },
        },
    },
    "https://contracts.omnivia.dev/application/v1/workspace.schema.json#/$defs/WorkspaceInspectInput": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "WorkspaceInspectInput",
        "description": "Input for `workspace.inspect`. Workspace-scoped: the workspace to inspect is the request envelope's selected workspace; this payload never carries a second, independent workspace identifier.",
        "type": "object",
        "properties": {},
        "required": [],
        "unevaluatedProperties": False,
    },
    "https://contracts.omnivia.dev/application/v1/workspace.schema.json#/$defs/WorkspaceInspectResult": {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "WorkspaceInspectResult",
        "description": "Result of `workspace.inspect`: the envelope-selected workspace's concrete descriptor.",
        "type": "object",
        "properties": {
            "workspace": {
                "$ref": "#/$defs/workspace__WorkspaceDescriptor",
                "description": "The inspected workspace.",
            },
        },
        "required": [
            "workspace",
        ],
        "unevaluatedProperties": False,
        "$defs": {
            "common__ContractVersion": {
                "title": "ContractVersion",
                "description": "A `major.minor` contract version. Major changes are breaking; minor changes are additive and forward compatible.",
                "type": "string",
                "pattern": "^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)$(?![\\s\\S])",
                "maxLength": 32,
            },
            "common__OpenCode": {
                "title": "OpenCode",
                "description": "An open, lowercase, dot-namespaced code. Unknown values are valid by design so that compatible minor releases can add vocabulary; consumers must preserve values they do not recognize.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
            "common__Timestamp": {
                "title": "Timestamp",
                "description": "An RFC 3339 timestamp in UTC with a literal `Z` offset.",
                "type": "string",
                "format": "date-time",
                "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\\.[0-9]{1,9})?Z$(?![\\s\\S])",
                "maxLength": 40,
            },
            "common__WorkspaceId": {
                "title": "WorkspaceId",
                "description": "Bounded, non-empty identifier of the workspace a request is scoped to.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[A-Za-z0-9][A-Za-z0-9._:-]*$(?![\\s\\S])",
            },
            "compatibility__VersionWindow": {
                "title": "VersionWindow",
                "description": "An inclusive range of contract versions a peer supports.",
                "type": "object",
                "properties": {
                    "minimum": {
                        "$ref": "#/$defs/common__ContractVersion",
                        "description": "Lowest supported version, inclusive.",
                    },
                    "maximum": {
                        "$ref": "#/$defs/common__ContractVersion",
                        "description": "Highest supported version, inclusive.",
                    },
                },
                "required": [
                    "minimum",
                    "maximum",
                ],
                "unevaluatedProperties": False,
            },
            "workspace__WorkspaceCompatibility": {
                "title": "WorkspaceCompatibility",
                "description": "The concrete workspace-format version a workspace is stored at, and the inclusive version window this server build can read and write. Reuses the same `VersionWindow` and `OpenCode` primitives `VersionCapabilityEnvelope` negotiates with, rather than inventing a second version model.",
                "type": "object",
                "properties": {
                    "workspace_format_version": {
                        "$ref": "#/$defs/common__ContractVersion",
                        "description": "Concrete workspace-format version this workspace is currently stored at.",
                    },
                    "supported_workspace_versions": {
                        "$ref": "#/$defs/compatibility__VersionWindow",
                        "description": "Inclusive workspace-format version window this server build can read and write.",
                    },
                    "status": {
                        "$ref": "#/$defs/common__OpenCode",
                        "description": "Compatibility status of `workspace_format_version` against `supported_workspace_versions`. Known values are listed in `compatibility.schema.json`'s `x-omnivia-compatibility-statuses`; unknown values must be preserved.",
                    },
                },
                "required": [
                    "workspace_format_version",
                    "supported_workspace_versions",
                    "status",
                ],
                "unevaluatedProperties": False,
            },
            "workspace__WorkspaceDescriptor": {
                "title": "WorkspaceDescriptor",
                "description": "A workspace's identity, display name, lifecycle status, format compatibility, and lifecycle timestamps.",
                "type": "object",
                "properties": {
                    "workspace_id": {
                        "$ref": "#/$defs/common__WorkspaceId",
                        "description": "Stable, server-assigned identifier of this workspace.",
                    },
                    "display_name": {
                        "type": "string",
                        "description": "Human-readable workspace name.",
                        "minLength": 1,
                        "maxLength": 256,
                    },
                    "status": {
                        "$ref": "#/$defs/workspace__WorkspaceStatus",
                        "description": "Current lifecycle status of this workspace.",
                    },
                    "compatibility": {
                        "$ref": "#/$defs/workspace__WorkspaceCompatibility",
                        "description": "Concrete workspace-format version and the compatibility window it falls within.",
                    },
                    "created_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this workspace was created.",
                    },
                    "updated_at": {
                        "$ref": "#/$defs/common__Timestamp",
                        "description": "When this workspace's descriptor was last updated, when known.",
                    },
                },
                "required": [
                    "workspace_id",
                    "display_name",
                    "status",
                    "compatibility",
                    "created_at",
                ],
                "unevaluatedProperties": False,
            },
            "workspace__WorkspaceStatus": {
                "title": "WorkspaceStatus",
                "description": "Open, dot-namespaced code naming a workspace's lifecycle status, such as `active` or `provisioning` or `archived`. Open by design so a compatible minor release can add statuses without breaking existing decoders.",
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)*$(?![\\s\\S])",
            },
        },
    },
}
