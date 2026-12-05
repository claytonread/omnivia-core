#!/usr/bin/env python3
"""Generate the self-contained JSON Schemas the MCP exposure manifest advertises.

``contracts/application/v1/schemas`` is the canonical Application Contract v1
(ADR-038). Its documents reference each other by absolute
``https://contracts.omnivia.dev/...`` URI, which an MCP host cannot resolve: a
`tools/list` schema has to stand on its own, offline, in whatever process the
host runs. So each advertised schema is emitted here as one closed document --
the referenced definition verbatim, plus its complete transitive ``$defs``
closure, with every canonical ref rewritten to a local ``#/$defs/...`` one.

**Why a generator rather than a projector inside the MCP package.** The wheel
force-includes the canonical schemas under
``omnivia_core/contracts/v1/resources`` and the editable install this repository
develops against does not have them, so reading them at import time would make
`tools/list` depend on how Core was installed. A checked-in generated module is
present in both, byte-identical, and ``--check`` is what keeps it honest: the
canonical schemas move, this gate fails, and the regenerated module is a
reviewable diff rather than a runtime surprise.

**One operation is narrowed.** `evidence.capture` also admits audio for trusted
service-level callers, and its result may report a recording of up to 32 MiB; MCP
advertises it as text capture only, input and result (:func:`narrow_to_text_capture`).
Every other definition is projected verbatim.

**What is deliberately not generated.** The exposure set. This script reads its
operation names from :data:`EXPOSED_OPERATIONS` below -- a mirror of
``omnivia_core_mcp.manifest.AUTHORING_MANIFEST``, the widest profile, held to it
by ``test_the_generator_projects_exactly_the_exposed_operations`` -- and never
from the catalogue. Deriving it from the catalogue would make registering a Core
operation enough to advertise it to a model, which is the one thing the curated
manifest exists to prevent. What *is* read from the catalogue is each operation's
schema references, so a contract renamed upstream fails here rather than
projecting a stale shape.

:data:`WRAPPER_REFS` is the one advertised schema no operation names: the
request envelope's ``IdempotencyKey``, which the manifest composes into each
mutation tool's closed ``{input, idempotency_key}`` wrapper. Projected here for
the same reason as everything else -- so the advertised pattern and bounds are
the canonical contract's and not a transcription of it.

Refusals, all of them loud:

* a ``$ref`` that is not exactly
  ``https://contracts.omnivia.dev/application/v1/<document>.schema.json#/$defs/<Name>``
  -- an unsupported form, or a reference outside Application Contract v1;
* a reference to a document or definition that does not exist;
* two distinct definitions that would generate one key;
* a generated document that is not closed (a local ref with no definition) or
  that carries a definition nothing references.

Standard library only, and nothing here writes to the canonical schemas, the
generated public bindings or the operation catalogue.

Regenerate: python scripts/generate-mcp-exposure-schemas.py
Verify:     python scripts/generate-mcp-exposure-schemas.py --check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_DIR = REPO_ROOT / "contracts" / "application" / "v1" / "schemas"
TARGET = (
    REPO_ROOT
    / "packages"
    / "omnivia-core-mcp"
    / "src"
    / "omnivia_core_mcp"
    / "generated_schema_projection.py"
)

sys.path.insert(0, str(REPO_ROOT / "src"))

from omnivia_core.contracts.v1 import (  # noqa: E402
    EVIDENCE_CAPTURE_MAX_CONTENT_BYTES,
    EVIDENCE_CAPTURE_TEXT_MEDIA_TYPES,
    get_operation_metadata,
)

#: The operations the curated MCP exposure manifest advertises, in the order of
#: its widest profile. A mirror, not a source: the manifest is the allow-list,
#: and the test named in this module's docstring fails if the two ever disagree.
#:
#: The widest profile rather than the running one, because the generated module
#: is committed once and serves whichever profile a given installation selects.
EXPOSED_OPERATIONS: tuple[str, ...] = (
    "workspace.inspect",
    "evidence.search",
    "knowledge.search",
    "memory.search",
    "graph.traverse",
    "context_pack.build",
    "engineering.search",
    "engineering.expand",
    "engineering.context.build",
    "decision.evaluate",
    "decision.record.get",
    "decision.record.list",
    "decision.status",
    "trigger.health",
    "memory.create",
    "evidence.capture",
    "import.start",
    "trigger.declare",
    "trigger.lifecycle",
    "trigger.ingest",
    "job.get",
    "job.events",
    "skills.draft.create",
    "skills.draft.update",
    "skills.proposal.submit",
    "knowledge.share.propose",
    "knowledge.share.decide",
    "knowledge.share.read",
    "knowledge.share.lineage",
    "task_context.export",
    "task_context.export.read",
    "outcome.request.create",
    "outcome.request.read",
    "project.context.read",
    "project.context.switch",
)

#: Advertised schemas that belong to no operation. One entry: the canonical
#: idempotency key the mutation wrapper requires. Mirrored by
#: ``omnivia_core_mcp.manifest.IDEMPOTENCY_KEY_SCHEMA_REF`` and held to it by the
#: same test, because this script must not import the MCP package.
IDEMPOTENCY_KEY_REF = (
    "https://contracts.omnivia.dev/application/v1/common.schema.json"
    "#/$defs/IdempotencyKey"
)
WRAPPER_REFS: tuple[str, ...] = (IDEMPOTENCY_KEY_REF,)

#: The only ref form this generator resolves. Anything else -- a relative ref, a
#: pointer that is not a ``$defs`` member, a host that is not the Application
#: Contract v1 base, a fragment-less document ref -- fails to match and is
#: refused rather than guessed at.
CANONICAL_REF = re.compile(
    r"^https://contracts\.omnivia\.dev/application/v1/"
    r"(?P<document>[a-z0-9]+(?:-[a-z0-9]+)*)\.schema\.json"
    r"#/\$defs/(?P<name>[A-Za-z][A-Za-z0-9]*)$"
)

JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"

HEADER = '''\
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
verbatim: the generator narrows ``evidence.capture`` to text capture.
"""

from __future__ import annotations

from typing import Any, Final

__all__ = ["SCHEMAS"]

#: Canonical schema reference -> the self-contained document advertised for it.
SCHEMAS: Final[dict[str, dict[str, Any]]] = '''


class ProjectionError(Exception):
    """A canonical schema this generator cannot project, stated as a refusal."""


def load_documents() -> dict[str, dict[str, Any]]:
    """Every canonical schema document, keyed by the name a ref spells."""
    documents: dict[str, dict[str, Any]] = {}
    for path in sorted(SCHEMA_DIR.glob("*.schema.json")):
        parsed: Any = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(parsed, dict):
            raise ProjectionError(f"{path.name}: expected a JSON object at the root")
        documents[path.name.removesuffix(".schema.json")] = parsed
    if not documents:
        raise ProjectionError(f"no canonical schema documents under {SCHEMA_DIR}")
    return documents


def generated_key(document: str, name: str) -> str:
    """The ``$defs`` key one canonical definition is namespaced under.

    Document and definition, joined by a separator neither can contain: a
    document name is lower-case with hyphens, a definition name is
    alphanumeric, and ``__`` appears in neither. So the mapping is injective by
    construction -- and :func:`project` still checks, because "by construction"
    is an argument and a collision is a fact.
    """
    return f"{document.replace('-', '_')}__{name}"


def resolve(documents: dict[str, dict[str, Any]], ref: str) -> tuple[str, str, Any]:
    """The (document, name, definition) one canonical ref points at."""
    matched = CANONICAL_REF.match(ref)
    if matched is None:
        raise ProjectionError(
            f"{ref!r} is not a canonical Application Contract v1 $defs reference; "
            "this generator resolves "
            "https://contracts.omnivia.dev/application/v1/<document>.schema.json"
            "#/$defs/<Name> and nothing else"
        )
    document, name = matched.group("document"), matched.group("name")
    if document not in documents:
        raise ProjectionError(f"{ref}: no canonical document named {document!r}")
    definitions = documents[document].get("$defs")
    if not isinstance(definitions, dict) or name not in definitions:
        raise ProjectionError(f"{ref}: {document}.schema.json declares no {name!r}")
    return document, name, definitions[name]


def rewrite(node: Any, mapping: dict[str, str]) -> Any:
    """A deep copy of `node` with every canonical ref rewritten to a local one.

    Copying rather than mutating: the loaded documents are shared across every
    projection, and a rewrite in place would leave the second projection reading
    refs the first had already localised.
    """
    if isinstance(node, dict):
        rewritten: dict[str, Any] = {}
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                rewritten[key] = f"#/$defs/{mapping[value]}"
            else:
                rewritten[key] = rewrite(value, mapping)
        return rewritten
    if isinstance(node, list):
        return [rewrite(item, mapping) for item in node]
    return node


def canonical_refs(node: Any) -> list[str]:
    """Every ``$ref`` value anywhere under `node`, in document order."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                found.append(value)
            else:
                found.extend(canonical_refs(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(canonical_refs(item))
    return found


def local_refs(node: Any) -> set[str]:
    """Every local ``#/$defs/<key>`` target under `node`."""
    return {ref.removeprefix("#/$defs/") for ref in canonical_refs(node)}


def project(documents: dict[str, dict[str, Any]], root_ref: str) -> dict[str, Any]:
    """One canonical ref as a closed, self-contained JSON Schema document."""
    _, _, root = resolve(documents, root_ref)
    if isinstance(root, dict) and "$defs" in root:
        raise ProjectionError(
            f"{root_ref}: the referenced definition declares its own $defs, which "
            "would collide with the generated closure"
        )

    # Breadth-first over the closure, seeded from the root's own references. The
    # root itself joins `$defs` only if something in the closure refers back to
    # it, which is what keeps a recursive definition closed without duplicating a
    # definition nothing points at.
    mapping: dict[str, str] = {}
    closure: dict[str, Any] = {}
    pending = list(canonical_refs(root))
    while pending:
        ref = pending.pop(0)
        if ref in mapping:
            continue
        document, name, definition = resolve(documents, ref)
        key = generated_key(document, name)
        collision = next((other for other, k in mapping.items() if k == key), None)
        if collision is not None:
            raise ProjectionError(
                f"{ref} and {collision} both generate the $defs key {key!r}"
            )
        mapping[ref] = key
        closure[key] = definition
        pending.extend(canonical_refs(definition))

    projected: dict[str, Any] = {"$schema": JSON_SCHEMA_DIALECT}
    projected.update(rewrite(root, mapping))
    if closure:
        projected["$defs"] = {
            key: rewrite(closure[key], mapping) for key in sorted(closure)
        }

    declared = set(projected.get("$defs", {}))
    referenced = local_refs(projected)
    unclosed = sorted(referenced - declared)
    if unclosed:
        raise ProjectionError(f"{root_ref}: generated refs resolve to nothing: {unclosed}")
    unused = sorted(declared - referenced)
    if unused:
        raise ProjectionError(f"{root_ref}: generated definitions nothing references: {unused}")
    return projected


def narrow_to_text_capture(documents: dict[str, dict[str, Any]]) -> None:
    """Narrow `evidence.capture`, in place and before projection, to text.

    The canonical contract also admits audio (R151 row 23), from trusted service-level
    callers only. MCP authoring stays text only: the two claim fields audio requires are
    not advertised (their definition leaves the closure with them), `media_type` is
    pinned to the contract's own text set, the prose that mentions audio is restated and
    the result's length bound is text's. `omnivia_core_mcp.server` refuses the same at
    the call. A canonical field this expects and no longer finds is a `KeyError`, so the
    narrowing is reviewed again.
    """
    capture = documents["evidence"]["$defs"]["EvidenceCaptureInput"]
    properties = capture["properties"]
    del properties["content_length_bytes"], properties["content_checksum"]
    capture["description"] = (
        "Input for `evidence.capture`: one caller-supplied UTF-8 text or Markdown "
        "artifact to record synchronously as immutable L0 evidence in the selected "
        "workspace, for small direct submissions such as notes, excerpts, and "
        "model-visible source material. Workspace-scoped: the workspace is the request "
        "envelope's selected workspace; this payload never carries a second, "
        "independent workspace identifier, nor any path, URL, credential, principal, "
        "grant, parser, layer, governance, or storage option. Carries exactly one of "
        "`text`/`content_base64`; enforcing that exclusivity, the strict base64/UTF-8 "
        "decode, and the decoded-byte bound is a semantic-validation concern, not a "
        "wire-shape one."
    )
    properties["media_type"]["enum"] = sorted(EVIDENCE_CAPTURE_TEXT_MEDIA_TYPES)
    properties["media_type"]["description"] = (
        "Media type of the submitted content. Restricted to `text/plain` or "
        "`text/markdown`; parameters such as `charset=` are forbidden."
    )
    properties["text"]["description"] = (
        "UTF-8 text form of the content. Exactly one of `text`/`content_base64` is "
        "required."
    )
    properties["content_base64"]["description"] = (
        "Strict RFC 4648 base64 of UTF-8 bytes. Exactly one of "
        "`text`/`content_base64` is required."
    )
    length = documents["evidence"]["$defs"]["EvidenceCaptureResult"]["properties"][
        "content_length_bytes"
    ]
    length["maximum"] = EVIDENCE_CAPTURE_MAX_CONTENT_BYTES
    length["description"] = "Length of the decoded content in bytes."


def projections() -> dict[str, dict[str, Any]]:
    """Every advertised schema, keyed by the canonical ref the catalogue names."""
    documents = load_documents()
    narrow_to_text_capture(documents)
    refs: list[str] = list(WRAPPER_REFS)
    for operation in EXPOSED_OPERATIONS:
        entry = get_operation_metadata(operation)
        refs.extend((entry.input_schema_ref, entry.result_schema_ref))
    return {ref: project(documents, ref) for ref in sorted(set(refs))}


def python_literal(value: Any, indent: int) -> str:
    """`value` as a deterministic Python literal, one mapping entry per line.

    Written out rather than delegated to ``pprint``, whose line-breaking is a
    presentation choice that has changed between interpreter versions: the
    ``--check`` gate compares bytes, so the rendering has to depend on the input
    alone.
    """
    pad = "    " * indent
    if isinstance(value, dict):
        if not value:
            return "{}"
        body = "".join(
            f"{pad}    {json.dumps(key)}: {python_literal(item, indent + 1)},\n"
            for key, item in value.items()
        )
        return "{\n" + body + pad + "}"
    if isinstance(value, list):
        if not value:
            return "[]"
        body = "".join(
            f"{pad}    {python_literal(item, indent + 1)},\n" for item in value
        )
        return "[\n" + body + pad + "]"
    if isinstance(value, bool):
        return "True" if value else "False"
    if value is None:
        return "None"
    if isinstance(value, str):
        # JSON string escaping is a subset of Python's, and `ensure_ascii`
        # keeps the emitted module pure ASCII whatever the schemas hold.
        return json.dumps(value)
    if isinstance(value, int | float):
        return repr(value)
    raise ProjectionError(f"cannot emit {type(value).__name__} as a Python literal")


def render() -> str:
    return f"{HEADER}{python_literal(projections(), 0)}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed module instead of writing it",
    )
    args = parser.parse_args(argv)

    try:
        rendered = render()
    except ProjectionError as refusal:
        print(f"MCP exposure schema generation FAILED: {refusal}", file=sys.stderr)
        return 1

    relative = TARGET.relative_to(REPO_ROOT)
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.is_file() else None
        if current != rendered:
            print(f"{relative} is out of date.", file=sys.stderr)
            print(
                "Regenerate with: python scripts/generate-mcp-exposure-schemas.py",
                file=sys.stderr,
            )
            return 1
        print(f"{relative} is up to date ({len(projections())} advertised schemas).")
        return 0

    TARGET.write_text(rendered, encoding="utf-8")
    print(f"wrote {relative}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
