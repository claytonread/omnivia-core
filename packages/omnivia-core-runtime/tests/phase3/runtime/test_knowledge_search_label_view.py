"""`memory.search` and `knowledge.search` answer from the session principal's label view.

The same evidence-label view `memory.get`, `memory.list` and Chat's context references
answer from: the configured local owner holds every label in its workspace, any other
principal holds none, and a record whose supporting evidence carries no label is
admitted for everyone. Records are written through the real memory and governance
dispatchers, and read back through the production application path.
"""

from __future__ import annotations

import types
from datetime import UTC, datetime
from pathlib import Path

import pytest
import test_governed_truth_and_relations_migration as m3
import test_knowledge_search_vertical as kv
import test_v06_5_s2_memory_family as s2
import test_v06_5_s4_governance_family as s4
from omnivia_core_runtime.ownership.identity import FakeClock
from omnivia_core_runtime.service.application import (
    KNOWLEDGE_SEARCH_OPERATION,
    MEMORY_SEARCH_OPERATION,
    ApplicationDispatcher,
)
from omnivia_core_runtime.service.handlers import knowledge as knowledge_handlers
from omnivia_core_runtime.service.main import LOCAL_PRINCIPAL
from omnivia_core_runtime.storage import installation_migrations

from omnivia_core.contracts.v1 import SuccessResponseEnvelope

#: A workspace migrated through the memory and governance families.
owned = s4.owned

#: The dispatchers' fake clocks write in 2030; the handler's one clock read has to be later.
_RESOLVED_AT_NS = 2_000_000_000 * 1_000_000_000

#: Any session principal other than the configured local owner, e.g. an MCP client's.
_NOT_THE_OWNER = "mcp-not-the-owner"

#: A non-owner that is not an installed-MCP principal either, so no recorded exception applies.
_NOT_THE_OWNER_NOR_MCP = "principal-not-the-owner"

BOTH_OPERATIONS = pytest.mark.parametrize(
    "operation", [MEMORY_SEARCH_OPERATION, KNOWLEDGE_SEARCH_OPERATION]
)


@pytest.fixture(autouse=True)
def _after_the_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        knowledge_handlers,
        "time",
        types.SimpleNamespace(time_ns=lambda: _RESOLVED_AT_NS),
    )


def _found(
    holder: m3.m2.Owned, principal: str, operation: str, payload: dict[str, object]
) -> list[tuple[str, str]]:
    response = kv.answered(
        kv.production_path(holder, principal=principal).dispatch(
            kv.request_for(operation, payload)
        )
    )
    return sorted(
        (
            record["provenance"]["identity"]["record_id"],
            record["provenance"]["identity"]["version"],
        )
        for record in response.result["records"]
    )


def _approved(
    memory: ApplicationDispatcher,
    governance: ApplicationDispatcher,
    *,
    tag: str,
    source: dict[str, object],
) -> tuple[str, str]:
    """A memory.fact on `source`, taken through propose and approve."""
    created = memory.dispatch(
        s2._request(
            "memory.create",
            s2._available_memory_input(f"labelled view {tag}", source),
            request_id=f"req-label-view-{tag}",
            idempotency_key=f"idem-label-view-{tag}",
        )
    )
    assert isinstance(created, SuccessResponseEnvelope), created
    identity = created.result["record"]["provenance"]["identity"]
    proposed = s4._transition(
        governance,
        operation="knowledge.propose",
        record_id=identity["record_id"],
        version=identity["version"],
        tag=f"label-view-{tag}-propose",
    )
    approved = s4._transition(
        governance,
        operation="candidate.approve",
        record_id=identity["record_id"],
        version=s4._identity(proposed, "updated")["version"],
        tag=f"label-view-{tag}-approve",
    )
    current = s4._identity(approved, "updated")
    return current["record_id"], current["version"]


@BOTH_OPERATIONS
def test_only_the_local_owner_finds_a_record_on_labelled_evidence(
    owned: m3.m2.Owned, operation: str
) -> None:
    """`doc-1` carries M2's `group.engineering` label; `doc-2` carries none.

    Falsifier: read the governed view without the label grant and the non-owner
    principal finds the labelled record too.
    """
    m3.m2.seed_chain(owned)
    m3.m2.write(owned, m3.m2.EVIDENCE, **m3.m2.UNIQUE_IDS[m3.m2.EVIDENCE])
    memory, governance = s4._dispatchers(owned, tag="label-view")
    labelled = _approved(
        memory, governance, tag="labelled", source=s2._seeded_source()
    )
    unlabelled = _approved(
        memory,
        governance,
        tag="unlabelled",
        source={**s2._seeded_source(), "source_id": "doc-2"},
    )
    payload = {"query": "labelled view"}

    assert _found(owned, LOCAL_PRINCIPAL, operation, payload) == sorted(
        [labelled, unlabelled]
    )
    assert _found(owned, _NOT_THE_OWNER, operation, payload) == [unlabelled]


@BOTH_OPERATIONS
def test_the_candidates_view_leaves_out_governance_source_versions(
    owned: m3.m2.Owned, operation: str
) -> None:
    """A record taken through propose and approve leaves two transitioned candidate
    versions behind; only a still-pending candidate is on the `candidates` page.

    Falsifier: the unlabelled governed read returns those transitioned versions, and the
    contract's candidates rule refuses the page instead of answering it.
    """
    memory, governance = s4._dispatchers(owned, tag="candidates")
    s4._eligible_source(memory, governance, operation="record.supersede", tag="approved")
    pending = s4._create_source(memory, tag="pending").result["record"]["provenance"][
        "identity"
    ]

    assert _found(
        owned,
        LOCAL_PRINCIPAL,
        operation,
        {"query": "governance source", "view": "candidates"},
    ) == [(pending["record_id"], pending["version"])]


@BOTH_OPERATIONS
@pytest.mark.parametrize("view", ["candidates", "history"])
def test_only_the_local_owner_may_name_the_candidates_or_history_view(
    owned: m3.m2.Owned, operation: str, view: str
) -> None:
    """A non-owner is refused exactly as `memory.list` refuses it; the owner is answered.

    The principal is not an installed-MCP one, so the MCP candidates exception (tested
    below) does not reach it.

    Falsifier: validate the page against the constant owner grant instead of the session
    principal's, or extend the MCP exception to every non-owner, and the non-owner reads
    the view.
    """
    listed = s2._dispatcher(
        owned, principal=_NOT_THE_OWNER_NOR_MCP, allocator_tag="label-view-list"
    ).dispatch(
        s2._request("memory.list", {"view": view}, request_id="req-label-view-list")
    )
    payload = {"query": "governance source", "view": view}
    searched = kv.refused(
        kv.production_path(owned, principal=_NOT_THE_OWNER_NOR_MCP).dispatch(
            kv.request_for(operation, payload)
        )
    )

    assert kv.refused(listed).error.code == "authorization_denied"
    assert (searched.error.code, searched.error.message) == (
        listed.error.code,
        listed.error.message,
    )
    kv.answered(
        kv.production_path(owned, principal=LOCAL_PRINCIPAL).dispatch(
            kv.request_for(operation, payload)
        )
    )


def test_an_mcp_principal_reads_unlabelled_candidates_on_memory_search_and_nothing_wider(
    owned: m3.m2.Owned,
) -> None:
    """The recorded exception (owner decision, 31 Oct 2026): an installed-MCP principal may
    name `candidates` on `memory.search`.

    It reads the workspace's unlabelled candidates -- these two are the owner's, since a
    record carries no server-set author -- while its empty label grant keeps a candidate on
    labelled evidence from it. `history` and `knowledge.search` stay the owner's, and a
    principal that only resembles an MCP one is refused.

    Falsifier: drop the exception and the candidate is refused; widen it to `history`, to
    `knowledge.search` or to a near-miss prefix and those answer.
    """
    m3.m2.seed_chain(owned)
    m3.m2.write(owned, m3.m2.EVIDENCE, **m3.m2.UNIQUE_IDS[m3.m2.EVIDENCE])
    memory, _ = s4._dispatchers(owned, tag="mcp-candidates")

    def create(tag: str, source: dict[str, object]) -> tuple[str, str]:
        created = memory.dispatch(
            s2._request(
                "memory.create",
                s2._available_memory_input(f"mcp candidates {tag}", source),
                request_id=f"req-mcp-candidates-{tag}",
                idempotency_key=f"idem-mcp-candidates-{tag}",
            )
        )
        assert isinstance(created, SuccessResponseEnvelope), created
        identity = created.result["record"]["provenance"]["identity"]
        return identity["record_id"], identity["version"]

    labelled = create("labelled", s2._seeded_source())
    unlabelled = create("unlabelled", {**s2._seeded_source(), "source_id": "doc-2"})
    payload = {"query": "mcp candidates", "view": "candidates"}

    assert _found(owned, _NOT_THE_OWNER, MEMORY_SEARCH_OPERATION, payload) == [unlabelled]
    assert _found(owned, LOCAL_PRINCIPAL, MEMORY_SEARCH_OPERATION, payload) == sorted([labelled, unlabelled])
    for operation, view in ((MEMORY_SEARCH_OPERATION, "history"), (KNOWLEDGE_SEARCH_OPERATION, "candidates")):
        refused = kv.refused(
            kv.production_path(owned, principal=_NOT_THE_OWNER).dispatch(
                kv.request_for(operation, {"query": "mcp candidates", "view": view})
            )
        )
        assert refused.error.code == "authorization_denied", (operation, view)
    near_miss = kv.refused(
        kv.production_path(owned, principal="mcpx-not-an-mcp-principal").dispatch(
            kv.request_for(MEMORY_SEARCH_OPERATION, payload)
        )
    )
    assert near_miss.error.code == "authorization_denied"


def test_the_mcp_prefix_is_the_one_the_installation_schema_mints() -> None:
    """The exception keys on the prefix every installed-MCP principal is minted with, and the
    installation schema refuses any other, so the two are pinned together."""
    schema = (
        Path(installation_migrations.__file__).parent
        / "installation_migration_files/0002_mcp_principals_and_authoring_intent.sql"
    ).read_text()
    assert "principal_id GLOB 'mcp-*'" in schema
    assert knowledge_handlers._MCP_PRINCIPAL_PREFIX == "mcp-"


@pytest.mark.parametrize("step_seconds", [1, 0], ids=["a-second-apart", "one-microsecond"])
def test_the_owners_label_view_reads_application_records_as_the_governed_view(
    owned: m3.m2.Owned, monkeypatch: pytest.MonkeyPatch, step_seconds: int
) -> None:
    """e151184c's owner claim on what today's writers make, which `stocked` never holds.

    `memory.create` records on labelled and unlabelled evidence, taken through propose,
    approve, reject and two supersedes, each write a second after the one before, so every
    settled transition and replacement has its own instant to read either side of -- or
    every write in one microsecond, so a version and its replacement share their instant.
    One superseded record's validity window closed before it was superseded, and another's
    had not yet opened; history must hold each exactly while it is valid.

    Falsifier: hydrate the label view without its application transitions, and the owner's
    read of an approved record fails instead of matching the governed view.
    """
    clock = FakeClock(wall=datetime.fromtimestamp(1_900_000_000, tz=UTC))
    # s2's and s4's dispatchers each make their own fixed clock; share one the test advances.
    monkeypatch.setattr(s2, "FakeClock", lambda wall: clock)
    monkeypatch.setattr(s4, "FakeClock", lambda wall: clock)
    m3.m2.seed_chain(owned)
    m3.m2.write(owned, m3.m2.EVIDENCE, **m3.m2.UNIQUE_IDS[m3.m2.EVIDENCE])
    memory, governance = s4._dispatchers(owned, tag="owner-readers")
    steps = iter(range(100))

    def create(tag: str, source: dict[str, object] | None, **assertion: str) -> tuple[str, str]:
        clock.advance_wall(step_seconds)
        text = f"owner readers {tag}"
        body = s2._memory_input(text) if source is None else s2._available_memory_input(text, source)
        base_assertion = body["assertion"]
        assert isinstance(base_assertion, dict)
        body["assertion"] = {**base_assertion, **assertion}
        created = memory.dispatch(
            s2._request(
                "memory.create",
                body,
                request_id=f"req-owner-readers-{tag}",
                idempotency_key=f"idem-owner-readers-{tag}",
            )
        )
        assert isinstance(created, SuccessResponseEnvelope), created
        identity = created.result["record"]["provenance"]["identity"]
        return identity["record_id"], identity["version"]

    def move(operation: str, record_id: str, version: str, replacement: dict[str, object] | None = None) -> str:
        clock.advance_wall(step_seconds)
        moved = s4._transition(
            governance,
            operation=operation,
            record_id=record_id,
            version=version,
            tag=f"owner-readers-{next(steps)}",
            replacement=replacement,
        )
        return str(s4._identity(moved, "updated")["version"])

    labelled = s2._seeded_source()
    for tag, source in (("labelled", labelled), ("unlabelled", {**labelled, "source_id": "doc-2"})):
        record_id, version = create(tag, source)
        move("candidate.approve", record_id, move("knowledge.propose", record_id, version))
    record_id, version = create("superseded", labelled, proposed_valid_until="2025-01-01T00:00:00Z")
    version = move("candidate.approve", record_id, move("knowledge.propose", record_id, version))
    for number in (1, 2):
        version = move("record.supersede", record_id, version, s2._memory_input(f"owner readers replacement {number}"))
    # Valid throughout and replaced twice: in the one-microsecond run its versions share an
    # instant with their replacements.
    record_id, version = create("replaced", labelled)
    version = move("candidate.approve", record_id, move("knowledge.propose", record_id, version))
    for number in (1, 2):
        version = move("record.supersede", record_id, version, s2._memory_input(f"owner readers plain replacement {number}"))
    record_id, version = create("future-valid", labelled, proposed_valid_from="2099-01-01T00:00:00Z")
    version = move("candidate.approve", record_id, move("knowledge.propose", record_id, version))
    move("record.supersede", record_id, version, s2._memory_input("owner readers future replacement"))
    record_id, version = create("rejected", labelled)
    move("candidate.reject", record_id, move("knowledge.propose", record_id, version))
    record_id, version = create("proposed", None)
    move("knowledge.propose", record_id, version)
    create("pending", labelled)

    seen = kv.assert_owner_readers_agree(owned.connection)
    assert all(seen.values())
