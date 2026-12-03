"""Mutation tests for the T-0660 migration allocation authority and its guard.

Two halves.

The first is the pinned allocation itself. `scripts/check-migration-allocations.py`
deliberately does not restate which lane owns which number -- doing so would make
the authority file decorative -- so the exact Option B table lives here instead,
as the independently reviewed second copy. Reallocating a reserved number in the
authority keeps that file internally consistent and fails this module, the same
way `REQUIRED_RUFF_TARGETS` in `test_core_acceptance_workflow.py` fails when the
workflow's lint scope moves.

The second is the guard. Every failure class it claims to close is exercised by
mutating a copy of the real authority and the real migration directory listing,
because a checker whose rejection paths are never executed is a checker that
reports "passed" for reasons nobody has verified. The mutations go through the
pure `check()` seam rather than the filesystem, so nothing here writes to the
tree the guard is protecting.

The two effectful seams are covered separately, because they cannot be pure:
`migration_files()` reads bytes off disk (exercised against a temporary
directory, including a CRLF copy and invalid UTF-8), and `check_history()` asks
Git about the authority's commit pins (exercised against this repository's real
history, read-only, with no network and no rewriting).

The gate registration is *not* re-checked here. `GATE_STEPS` in
`test_core_acceptance_workflow.py` is the ordered contract for the merge-blocking
job, and it pins this step's exact name, exact command, place in the order and
fail-closed shape structurally. A second, weaker substring test beside it would
only be able to pass where that one already fails.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD = REPO_ROOT / "scripts" / "check-migration-allocations.py"
AUTHORITY = REPO_ROOT / "contracts" / "migrations" / "v1" / "allocations.json"

# The exact T-0660 successor allocation: number, filename, semantic owner, state.
# 0018-0020 are the Agent Runtime lane, accepted at the PR #88 default-branch
# landing. 0021-0022 are the already-replayed FND-F3 diff, candidates pinned to
# their exact introducing commits but not yet accepted. 0023 is the next
# 0024 and 0025 are the next materialized Agent Runtime candidates. 0026 is the
# materialized Context Models candidate. 0027 is the materialized Workflow Runtime
# candidate. 0028 is the materialized Provider Service candidate. 0029 is the
# materialized Chat foundation candidate. 0030 is the materialized Chat Gate B
# successor-state candidate. 0031 is the Chat request-manifest candidate. 0032
# is the durable Chat turn/step/tool lifecycle candidate. 0033 is the durable
# Chat compaction/waits/agent-run candidate. 0034 is the durable Chat
# generation-text/transport-event candidate. 0035 is the materialized T-0688
# Workflow Runtime hardening candidate. 0036 is the materialized T-0693 Workflow
# Runtime cancellation-lineage candidate. 0037-0040 are the ordered Semantic
# Registry Phase 1/2 candidates integrated after the current mainline sequence.
# 0041 is the materialized evidence source-identity candidate, appended after them.
# 0042 is reserved to Workflow Runtime for the runtime stop-progress contract (C05a): an
# allocation, not a file -- its SQL stays absent until a later change deliberately advances
# this entry from reserved to candidate, with its content hash and introducing commit
# recorded here.
# 0043 is the Workflow Runtime trigger-telemetry candidate (C21-A, founder Decision 4A),
# advanced from reserved to candidate with its content hash and introducing commit.
# 0044-0046 are the Decision Runtime candidates (ADR-042, plan PR-3): settings,
# immutable definition versions/qualifications, and the evaluation/attempt/
# result/outcome/subscription/outbox record families, advanced from reservation
# to candidate in the same change that introduced their SQL.
EXPECTED_ALLOCATION = (
    (18, "0018_agent_runtime_records.sql", "Agent Runtime", "accepted"),
    (19, "0019_artifact_evidence_cleanup_records.sql", "Agent Runtime", "accepted"),
    (20, "0020_runtime_run_summary_projection.sql", "Agent Runtime", "accepted"),
    (21, "0021_runtime_policy_budget_snapshots.sql", "Agent Runtime", "candidate"),
    (22, "0022_runtime_approvals_capability_grants.sql", "Agent Runtime", "candidate"),
    (23, "0023_runtime_effect_transactions.sql", "Agent Runtime", "candidate"),
    (24, "0024_runtime_effect_reconciliations.sql", "Agent Runtime", "candidate"),
    (25, "0025_runtime_stop_and_admission_control.sql", "Agent Runtime", "candidate"),
    (26, "0026_context_models.sql", "Context Models", "candidate"),
    (27, "0027_workflow_runs.sql", "Workflow Runtime", "candidate"),
    (28, "0028_provider_invocations.sql", "Provider Service", "candidate"),
    (29, "0029_chat_foundation.sql", "Chat", "candidate"),
    (30, "0030_chat_gate_b_successor_state.sql", "Chat", "candidate"),
    (31, "0031_chat_request_manifests.sql", "Chat", "candidate"),
    (32, "0032_chat_turn_step_tool_lifecycle.sql", "Chat", "candidate"),
    (33, "0033_chat_compaction_waits_agent_runs.sql", "Chat", "candidate"),
    (34, "0034_chat_generation_text_transport_events.sql", "Chat", "candidate"),
    (35, "0035_t0688_workflow_runtime_hardening.sql", "Workflow Runtime", "candidate"),
    (
        36,
        "0036_workflow_control_cancellation_lineage.sql",
        "Workflow Runtime",
        "candidate",
    ),
    (37, "0037_semantic_registry.sql", "Semantic Registry", "candidate"),
    (
        38,
        "0038_semantic_evidence_observations.sql",
        "Semantic Registry",
        "candidate",
    ),
    (
        39,
        "0039_semantic_retention_recovery.sql",
        "Semantic Registry",
        "candidate",
    ),
    (
        40,
        "0040_semantic_temporal_source_metadata.sql",
        "Semantic Registry",
        "candidate",
    ),
    (41, "0041_evidence_source_identity.sql", "Evidence Runtime", "candidate"),
    (42, "0042_runtime_stop_progress.sql", "Workflow Runtime", "candidate"),
    (43, "0043_runtime_trigger_telemetry.sql", "Workflow Runtime", "candidate"),
    (44, "0044_decision_settings.sql", "Decision Runtime", "candidate"),
    (45, "0045_decision_definitions.sql", "Decision Runtime", "candidate"),
    (46, "0046_decision_records.sql", "Decision Runtime", "candidate"),
    (47, "0047_engineering_repository_identity.sql", "Engineering Memory", "candidate"),
    (48, "0048_engineering_continuity.sql", "Engineering Memory", "candidate"),
    (49, "0049_engineering_applicability.sql", "Engineering Memory", "candidate"),
    (50, "0050_engineering_source_coverage.sql", "Engineering Memory", "candidate"),
    (51, "0051_engineering_dependency_carry.sql", "Engineering Memory", "candidate"),
    (52, "0052_engineering_dependency_lookup.sql", "Engineering Memory", "candidate"),
    (53, "0053_engineering_preview_projection.sql", "Engineering Memory", "candidate"),
    (54, "0054_engineering_invalidation.sql", "Engineering Memory", "candidate"),
    (55, "0055_engineering_conflict_discovery.sql", "Engineering Memory", "candidate"),
    (
        56,
        "0056_engineering_conflict_scan_progress.sql",
        "Engineering Memory",
        "candidate",
    ),
    (
        57,
        "0057_engineering_captured_source_coverage.sql",
        "Engineering Memory",
        "candidate",
    ),
    (
        58,
        "0058_engineering_relation_assessments.sql",
        "Engineering Memory",
        "candidate",
    ),
    (
        59,
        "0059_engineering_source_producer_queue.sql",
        "Engineering Memory",
        "candidate",
    ),
    (
        60,
        "0060_engineering_continuity_lifecycle.sql",
        "Engineering Memory",
        "candidate",
    ),
    (
        61,
        "0061_engineering_legacy_identity.sql",
        "Engineering Memory",
        "candidate",
    ),
    (62, "0062_analysis_dataset_state.sql", "Structured Data", "candidate"),
    (
        63,
        "0063_engineering_scoped_difference.sql",
        "Engineering Memory",
        "candidate",
    ),
    (64, "0064_managed_skills_registry.sql", "Agent Runtime", "candidate"),
    (65, "0065_review_finding_quarantine.sql", "Agent Runtime", "candidate"),
    (66, "0066_completion_decisions.sql", "Agent Runtime", "candidate"),
    (67, "0067_knowledge_shares.sql", "Agent Runtime", "candidate"),
    (68, "0068_task_context_outcomes.sql", "Agent Runtime", "candidate"),
    (69, "0069_chat_generation_directions.sql", "Chat", "candidate"),
    (70, "0070_chat_staged_attachments.sql", "Chat", "candidate"),
    (71, "0071_chat_tool_review_lifecycle.sql", "Chat", "candidate"),
    (72, "0072_chat_tool_call_transport_events.sql", "Chat", "candidate"),
    (73, "0073_chat_tool_human_input_waits.sql", "Chat", "candidate"),
    (74, "0074_chat_provider_route.sql", "Chat", "candidate"),
    (75, "0075_chat_reasoning_summaries.sql", "Chat", "candidate"),
    (76, "0076_chat_message_feedback.sql", "Chat", "candidate"),
    (77, "0077_chat_structured_outputs.sql", "Chat", "candidate"),
    (78, "0078_chat_context_lineage.sql", "Chat", "candidate"),
    (79, "0079_chat_context_lineage_insert_guard.sql", "Chat", "candidate"),
    (80, "0080_chat_generation_control_revision.sql", "Chat", "candidate"),
    (81, "0081_chat_queue_pause.sql", "Chat", "candidate"),
    (82, "0082_chat_attachment_lifecycle.sql", "Chat", "candidate"),
    (83, "0083_chat_attempt_settlement.sql", "Chat", "candidate"),
    (84, "0084_chat_continued_settlement.sql", "Chat", "candidate"),
    (85, "0085_chat_provider_usage.sql", "Chat", "candidate"),
    (86, "0086_chat_turn_run_link.sql", "Chat", "candidate"),
    (87, "0087_chat_review_provenance_revocation.sql", "Chat", "candidate"),
    (88, "0088_chat_attachment_display_name.sql", "Chat", "candidate"),
    (89, "0089_chat_voice_sessions.sql", "Chat", "candidate"),
    (90, "0090_runtime_effect_guards_and_attempt_latches.sql", "Agent Runtime", "candidate"),
    (91, "0091_runtime_trigger_schedules.sql", "Workflow Runtime", "candidate"),
    (92, "0092_runtime_action_approvals.sql", "Agent Runtime", "candidate"),
    (93, "0093_chat_agent_handoffs.sql", "Chat", "candidate"),
    (94, "0094_chat_provider_token_reservations.sql", "Chat", "candidate"),
    (95, "0095_chat_b2_run_dispatch_reservations.sql", "Chat", "candidate"),
    (96, "0096_chat_b2_generated_content_observations.sql", "Chat", "candidate"),
    (97, "0097_chat_b2_admitted_input_qualifications.sql", "Chat", "candidate"),
    (98, "0098_chat_b2_run_deadline_expiries.sql", "Chat", "candidate"),
    (99, "0099_runtime_action_lifecycle.sql", "Agent Runtime", "candidate"),
    (100, "0100_runtime_broker_action_attestations.sql", "Agent Runtime", "candidate"),
    (101, "0101_runtime_action_dispatch_audit.sql", "Agent Runtime", "candidate"),
    (102, "0102_runtime_local_effect_and_task_record.sql", "Agent Runtime", "candidate"),
    (103, "0103_runtime_local_effect_approval_guards.sql", "Agent Runtime", "candidate"),
    # The owner-approved allocation (30 November) moved the Workspace Activity
    # Summary line behind line B's block: line B keeps 0097-0103 committed; the
    # summary line's six files carry 0104-0109 with identical bytes.
    (104, "0104_chat_artifact_references.sql", "Chat", "candidate"),
    (105, "0105_chat_scheduled_occurrences.sql", "Chat", "candidate"),
    (106, "0106_chat_summary_reporting_windows.sql", "Chat", "candidate"),
    (107, "0107_workspace_execution_slots.sql", "Chat", "candidate"),
    (108, "0108_summary_execution_budgets.sql", "Chat", "candidate"),
    (109, "0109_summary_budget_stop_settlement.sql", "Chat", "candidate"),
)

ACCEPTED_PREDECESSOR = (17, "0017_connector_sync_state.sql")
# PR #88's default-branch merge commit: the frozen landing this authority
# accepts 0018-0020 against.
FROZEN_SOURCE_HEAD = "23c6a82dc8128ceec202fc6202b65abf4e2b2aa3"
ACCEPTED_COMMIT = FROZEN_SOURCE_HEAD
DECISION = (
    "T-0660 / Option B successor / Runtime Execution Planes FND-F3 / "
    "SPEC-CORE-SEM-001 v0.2 / Clayton Read"
)

# The candidates' exact introducing commits, each pinned as the commit that
# carries the authority's pinned content for that migration file in the checked
# head -- the fact `check_history` verifies. For a migration whose content is
# later repaired that is the repairing commit, not its first appearance: 0035 was
# first written by 1326b10, repinned to the T-0688 release repair 8873985, and
# repinned again to the T-0691 quarantine-write repair 5177d67, and repinned to
# the T-0692 retry-idempotency repair 0ca4ddf, which is where its bb268eb7…
# content lives. None are accepted, so none carries an accepted_commit.
CANDIDATE_INTRODUCED_COMMITS = {
    21: "0b0d8ba56466debfaa440dcb39ad4f5ebd6077b2",
    22: "0b0d8ba56466debfaa440dcb39ad4f5ebd6077b2",
    23: "44e3ed256c38dadc54203994e209380d6e6f439f",
    24: "e9827ae9f83188f9e9c4fc848597edf04aa67416",
    25: "af25779a66e41a32dc268940caf0abc2d699ffc9",
    26: "40348d38bde2dc3ad098b68cf9637eb8a8445535",
    27: "348bb389f4b5a7b27769ba5224afb43031a6127f",
    28: "0178c4a4aad8e92eeccc22500ab2a9432d099e27",
    29: "192e88b28a89c6740b302cc3646d732f45086c70",
    30: "0c72b6651789f7695fc2afb326f4809654a4c43b",
    31: "dbc23280be010318b6e0d1a2e5ae0fc43a1bbf47",
    32: "73aa21696bfe10d56141d4945475d77dfc631f5d",
    33: "0741a368a39815ee01397980b3da5e6b17ffe4a0",
    34: "84fabceec3f832f7e2e40fe1e6794f98786e134e",
    35: "0ca4ddfa6fc37cec315e640e32ffe6f3a4c3d462",
    36: "9c6a83ea966e8aa4456bed6f05e0a00693069d17",
    37: "90841d13ed2fa96cf4ac350f3d55b06014c1032a",
    38: "90841d13ed2fa96cf4ac350f3d55b06014c1032a",
    39: "90841d13ed2fa96cf4ac350f3d55b06014c1032a",
    40: "90841d13ed2fa96cf4ac350f3d55b06014c1032a",
    41: "a550759bc3026027b3965f44dc0e588d4c4645e8",
    42: "0373e229d2ded9b4c48fdba48fc8e760054f58a6",
    43: "5395d463e7b172f39ced4a28f272ae9700afe989",
    # 0044-0046 were introduced by 72b84cf6 and repinned to the whitespace
    # repair b16217f6, which is where their current content lives.
    44: "b16217f679b304e80daf2af9566e26057d4a9049",
    45: "b16217f679b304e80daf2af9566e26057d4a9049",
    46: "b16217f679b304e80daf2af9566e26057d4a9049",
    47: "8485039908791e4cb39d45f3f9039e971dbe79be",
    48: "0fe2b2a42963f1f49fa3530305d3e5e116c894c5",
    49: "752ce7a5d768b4d5a585502d8db9c10abd209c40",
    50: "c3aca0a50fd0b5d675b4d5389a3ff99cfb765b7f",
    51: "3fcc8d5a9c618b201c9223c19f4b381d555911d9",
    52: "4e4a6ed3ef4b1d8ce0145e8ffe52325fde0f80be",
    53: "97ada9ba23e3a8ef890cfdd1ee0bd03a468bf34d",
    # 0054 was introduced by the durable invalidation worker (PR #150); the
    # #155 renumber landed 0055-0057 at b4f89ef4; the durable-queue lane's
    # renumber commit d68f6a7a and main's post-merge repair fc2ab5e6 both
    # carry the renumbered 0058-0059 content, so the allocation follows
    # main's pushed history (fc2ab5e6).
    54: "f481702094db91779f9052de53ef48d7635560b2",
    55: "b4f89ef4a11755c0e5d8436f54a659ea36c272e7",
    56: "b4f89ef4a11755c0e5d8436f54a659ea36c272e7",
    57: "b4f89ef4a11755c0e5d8436f54a659ea36c272e7",
    58: "fc2ab5e6ee96cf536d03523d4c062f6f111be41f",
    59: "fc2ab5e6ee96cf536d03523d4c062f6f111be41f",
    # 0062 was introduced by 4c0e9798 and repinned to its evidence-escape repair
    # 80d67b6a, then to its closed-evidence repair ee187e1a, then to its portability
    # repair 97d1e8db, then to its evaluation-order repair d54b3f44, which is where
    # its current content lives.
    62: "d54b3f447456534b4e436225233b0ab858eae49e",
    63: "2ed5e6a67763be23629eaaf392db70fd2b526084",
    # 0064 was introduced by 29ae6c85 and repinned to its binding-generations
    # repair cecb879b, which is where its current content lives.
    64: "cecb879bda649e8323d218d0c7927a50cc299b9e",
    # 0065 is the C13 review-finding quarantine candidate, pinned to the commit that
    # introduced its SQL. 0066 was introduced by de6724f0, repinned to its
    # completion-authority hardening a3319bd2, its exact-lineage repair 32fe9562,
    # then its closed-event-shape repair b1193aaa, where its current content lives.
    65: "f89a7bd06ff074f1775a75c8b2a7379976c714ba",
    66: "b1193aaa9d76ff6370df5d1a934339977b06ddcd",
    # 0067 is the DEV-REQ-081 knowledge-share candidate, pinned to its introducing commit.
    67: "a2a7651dea4a69fe295a1659506cdd68c1eeb165",
    # 0068 is the governed task-context outcomes candidate. It was introduced by c42e41d1 and
    # repinned to its current-content repair 9807ce91, which is where its current content lives.
    68: "9807ce91bcfe25db29d09757364105378fd58bda",
    # 0069 is the C6 Chat Directions/continuations candidate, pinned to the commit that
    # introduced its SQL.
    69: "c9e839d9b0b9c2bb1de051072fe2807d5cfa3a0c",
    # 0070 is the C7A Chat staged-attachment candidate, pinned to the commit that
    # introduced its SQL.
    70: "331a8661004638d3dc81a873d1696078b1c198a2",
    # 0071-0073 are the Chat tool-review/tool-call/human-input candidates,
    # pinned to the commits carrying their current SQL. 0074 is the per-job
    # provider-route candidate and 0075 is the explicit provider
    # reasoning-summary ledger candidate.
    71: "d535b520495bcb640e5e87e85aaa35a7c882411e",
    72: "b1f0297609ce4c36f82ea091cf9ccd96f26e0157",
    73: "72b71dc19678f320c1db173da175546676219bf8",
    74: "3f6d47ee5b83107a01c337cedd5911e1b7037631",
    75: "d25c00013a87d47de4c2e37aed0b4cea2525fa74",
    76: "992721540e95f08b20cdfa400b5999c8e3a7d2aa",
    77: "68878a2b9176a63148dfd95b86828b5d2098d9d6",
    # 0093 is the settled Chat Agent handoff candidate, pinned to the commit that
    # introduced its immutable handoff record.
    93: "d6e531ddda4390609ed1452fe40957ed53087e2b",
    # 0094 is the B2 pre-dispatch provider-token reservation candidate.
    94: "8fc05bee3a7bdc1bb353f37a8713bc621a6b66cf",
    # 0095 reserves the B2 Run window, workspace slot, and attempt positions.
    95: "af6377a6245b6595145a4755657fc046a343f15b",
    # 0096 accounts generated text and tool arguments at the persistence boundary.
    96: "0412704d619a68eb7fb1c9b425ec15cce39bfe2b",
    # 0097 binds admitted-input qualification to the exact B2 provider request.
    97: "79654d1dc4eb92978e3c567141414e50ce42d994",
    # 0098 records the start of truthful local handling at B2's durable deadline.
    98: "169c029bf85067d5577c84d3fa603c1eba335c5a",
    # 0100 binds native broker action attestations to the exact action.
    100: "446d81cab886765659598179bc4e294fe65a6097",
    # 0101 audits the governed action dispatch authorization.
    101: "488682eee576c3dacb14ee1ce929a593d1af2b51",
    # 0102 declares the two intent settlement paths and the Core-local task record.
    102: "af65bb0e769004a4ad244894dec33f1ceaddd261",
    # 0103 requires the approval binding at local issue and the task+receipt at commit.
    103: "5cda8d13828553648458e0d9ca9c4eede1b388c9",
    # The summary line under the approved allocation: same SQL bytes at the new
    # numbers, so the carrying commit is the renumber commit that renamed them.
    104: "1b9e5ef20fc1d255c71c5c2703160a8c009f6e93",
    105: "1b9e5ef20fc1d255c71c5c2703160a8c009f6e93",
    106: "1b9e5ef20fc1d255c71c5c2703160a8c009f6e93",
    107: "1b9e5ef20fc1d255c71c5c2703160a8c009f6e93",
    108: "1b9e5ef20fc1d255c71c5c2703160a8c009f6e93",
    109: "1b9e5ef20fc1d255c71c5c2703160a8c009f6e93",
}


# The Agent Runtime lane's three introducing commits, each preserved as a
# the commit that first introduced the migration file in ACCEPTED_COMMIT.
INTRODUCED_COMMITS = {
    18: "a2da96a8fee541b9e18475f2753060f7e5bf6ff5",
    19: "b1c5b43a5e5adbe578f9379d134d6d7c6baefa70",
    20: "29ab1c4da90a8ac80f6711474c171fb0883d7381",
}

GUARD_COMMAND = "python scripts/check-migration-allocations.py"
PREFLIGHT = REPO_ROOT / "scripts" / "preflight"


def _load_guard() -> Any:
    """Import the hyphen-named script as a module."""
    spec = importlib.util.spec_from_file_location("check_migration_allocations", GUARD)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load_guard()


def _document() -> dict[str, Any]:
    return json.loads(AUTHORITY.read_text(encoding="utf-8"))


def _present() -> dict[str, str]:
    return guard.migration_files()


def _findings(document: dict[str, Any], present: dict[str, str]) -> list[str]:
    return guard.check(json.dumps(document), present)


# ---------------------------------------------------------------------------
# The allocation itself.
# ---------------------------------------------------------------------------


def test_the_authority_records_the_option_b_decision_and_frozen_head() -> None:
    document = _document()
    assert document["schema_version"] == 1
    assert document["decision"] == DECISION
    assert document["frozen_source_head"] == FROZEN_SOURCE_HEAD
    assert (
        document["accepted_predecessor"]["number"],
        document["accepted_predecessor"]["filename"],
    ) == ACCEPTED_PREDECESSOR
    # The rule reserved numbers are held to, stated in the authority rather than
    # only in the guard that enforces it.
    assert "reserved" in document["reserved_rule"]
    assert "absent" in document["reserved_rule"]


def test_the_exact_option_b_allocation_is_pinned() -> None:
    actual = tuple(
        (entry["number"], entry["filename"], entry["owner"], entry["state"])
        for entry in _document()["allocations"]
    )
    assert actual == EXPECTED_ALLOCATION


def test_every_allocation_belongs_to_this_repository() -> None:
    assert {entry["repository"] for entry in _document()["allocations"]} == {"omnivia-core"}


def test_agent_runtime_migrations_are_accepted_at_the_frozen_landing() -> None:
    """T-0660 accepts 0018-0020 at PR #88's default-branch merge; 0021-0036 are
    candidates pinned to their introducing commits but not accepted."""
    document = _document()
    for entry in document["allocations"]:
        if entry["number"] in INTRODUCED_COMMITS:
            assert entry["accepted_commit"] == ACCEPTED_COMMIT
            assert entry["introduced_commit"] == INTRODUCED_COMMITS[entry["number"]]
        else:
            assert entry["accepted_commit"] is None

    for number, commit in CANDIDATE_INTRODUCED_COMMITS.items():
        entry = _entry(document, number)
        assert entry["state"] == "candidate"
        assert entry["introduced_commit"] == commit
        assert entry["accepted_commit"] is None


def test_reserved_sql_is_absent_from_the_tree() -> None:
    """If this authority carries a reservation, the file is not there."""
    directory = guard.MIGRATION_DIR
    for number, filename, _owner, state in EXPECTED_ALLOCATION:
        if state == "reserved":
            assert not (directory / filename).exists(), f"{number} is reserved, not written"


def test_the_repository_authority_passes_the_guard() -> None:
    assert guard.check(AUTHORITY.read_text(encoding="utf-8"), _present()) == []


def test_the_guard_runs_clean_as_a_process() -> None:
    """The `main()` path -- canonical paths, exit code and all -- not just `check()`."""
    completed = subprocess.run(
        [sys.executable, str(GUARD)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "passed" in completed.stdout


def test_the_guard_takes_no_authority_path_from_the_command_line() -> None:
    """An oracle supplied by the caller certifies whatever it is handed.

    The script reads the repository's canonical authority and nothing else, so it
    parses no arguments at all.
    """
    source = GUARD.read_text(encoding="utf-8")
    assert "argparse" not in source
    assert "sys.argv" not in source


# ---------------------------------------------------------------------------
# The guard's failure classes.
# ---------------------------------------------------------------------------

Mutation = Callable[[dict[str, Any], dict[str, str]], None]


def _drop_entry(document: dict[str, Any], number: int) -> None:
    document["allocations"] = [
        entry for entry in document["allocations"] if entry["number"] != number
    ]


def _entry(document: dict[str, Any], number: int) -> dict[str, Any]:
    return next(entry for entry in document["allocations"] if entry["number"] == number)


def _as_candidate(document: dict[str, Any], number: int) -> dict[str, Any]:
    entry = _entry(document, number)
    entry.update({"state": "candidate", "accepted_commit": None})
    return entry


def _append_reserved_30(document: dict[str, Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "number": 30,
        "filename": "0030_reserved_followup.sql",
        "owner": "Future Lane",
        "repository": "omnivia-core",
        "state": "reserved",
        "predecessor": 29,
        "sha256": None,
        "introduced_commit": None,
        "accepted_commit": None,
    }
    document["allocations"].append(entry)
    return entry


def _remove_candidate_file(document: dict[str, Any], present: dict[str, str]) -> None:
    _as_candidate(document, 18)
    present.pop("0018_agent_runtime_records.sql")


def _drift_candidate_file(document: dict[str, Any], present: dict[str, str]) -> None:
    _as_candidate(document, 18)
    present["0018_agent_runtime_records.sql"] = "b" * 64


MUTATIONS: tuple[tuple[str, Mutation, str], ...] = (
    (
        "extra top-level field",
        lambda document, present: document.update({"note": "handy"}),
        "field drift",
    ),
    (
        "missing top-level field",
        lambda document, present: document.pop("reserved_rule"),
        "field drift",
    ),
    (
        "extra allocation field",
        lambda document, present: _entry(document, 21).update({"eta": "soon"}),
        "field drift",
    ),
    (
        "missing allocation field",
        lambda document, present: _entry(document, 21).pop("owner"),
        "field drift",
    ),
    (
        "wrong schema version",
        lambda document, present: document.update({"schema_version": 2}),
        "schema_version",
    ),
    (
        "frozen source head is not a commit id",
        lambda document, present: document.update({"frozen_source_head": "HEAD"}),
        "frozen_source_head",
    ),
    (
        "empty decision identity",
        lambda document, present: document.update({"decision": "  "}),
        "decision must be a non-empty string",
    ),
    (
        "duplicate number",
        lambda document, present: _entry(document, 22).update({"number": 21}),
        "expected migration 22, got 21",
    ),
    (
        "duplicate filename",
        lambda document, present: _entry(document, 22).update(
            {"filename": "0021_runtime_policy_budget_snapshots.sql"}
        ),
        "is already allocated to migration 21",
    ),
    (
        "gap in the sequence",
        lambda document, present: _drop_entry(document, 21),
        "expected migration 21, got 22",
    ),
    (
        "sequence does not start at the accepted predecessor",
        lambda document, present: _drop_entry(document, 18),
        "expected migration 18, got 19",
    ),
    (
        "broken predecessor link",
        lambda document, present: _entry(document, 20).update({"predecessor": 17}),
        "must follow 19",
    ),
    (
        "filename does not name its number",
        lambda document, present: _entry(document, 21).update(
            {"filename": "0031_context_models.sql"}
        ),
        "does not name migration 0021",
    ),
    (
        "filename is not an ordered migration name",
        lambda document, present: _entry(document, 21).update({"filename": "context_models.sql"}),
        "not of the form NNNN_name.sql",
    ),
    (
        "semantic owner erased",
        lambda document, present: _entry(document, 24).update({"owner": ""}),
        "owner must be a non-empty string",
    ),
    (
        "repository erased",
        lambda document, present: _entry(document, 24).update({"repository": None}),
        "repository must be a non-empty string",
    ),
    (
        "unknown state",
        lambda document, present: _entry(document, 21).update({"state": "effective"}),
        "state must be",
    ),
    (
        "candidate pins no hash",
        lambda document, present: _as_candidate(document, 18).update({"sha256": None}),
        "must pin a 64-character sha256",
    ),
    (
        "candidate pins no introducing commit",
        lambda document, present: _as_candidate(document, 18).update(
            {"introduced_commit": None}
        ),
        "must pin a 40-character introducing commit",
    ),
    (
        "accepted allocation pins no hash",
        lambda document, present: _entry(document, 18).update({"sha256": None}),
        "accepted allocation must pin a 64-character sha256",
    ),
    (
        "accepted allocation pins no introducing commit",
        lambda document, present: _entry(document, 18).update({"introduced_commit": None}),
        "accepted allocation must pin a 40-character introducing commit",
    ),
    (
        "accepted allocation pins no accepted commit",
        lambda document, present: _entry(document, 18).update({"accepted_commit": None}),
        "accepted allocation must pin a 40-character accepted commit",
    ),
    (
        "accepted allocation pins malformed accepted commit",
        lambda document, present: _entry(document, 18).update({"accepted_commit": "HEAD"}),
        "accepted allocation must pin a 40-character accepted commit",
    ),
    (
        "reserved entry pins a hash",
        lambda document, present: _append_reserved_30(document).update(
            {"sha256": "0" * 64}
        ),
        "must pin neither sha256 nor introduced_commit",
    ),
    (
        "candidate carries an accepted commit",
        lambda document, present: _entry(document, 18).update({"state": "candidate"}),
        "accepted_commit must be null",
    ),
    (
        "reserved allocation carries an accepted commit",
        lambda document, present: _append_reserved_30(document).update(
            {"accepted_commit": "a" * 40}
        ),
        "accepted_commit must be null",
    ),
    (
        "candidate sql is missing",
        _remove_candidate_file,
        "candidate file is missing",
    ),
    (
        "candidate sql content drifted",
        _drift_candidate_file,
        "content drifted",
    ),
    (
        "accepted sql is missing",
        lambda document, present: present.pop("0018_agent_runtime_records.sql"),
        "accepted file is missing",
    ),
    (
        "accepted sql content drifted",
        lambda document, present: present.update(
            {"0018_agent_runtime_records.sql": "b" * 64}
        ),
        "content drifted",
    ),
    (
        "reserved sql appears early",
        lambda document, present: (
            _append_reserved_30(document),
            present.update({"0030_reserved_followup.sql": "c" * 64}),
        ),
        "already exists; advance this allocation",
    ),
    (
        "unallocated migration beyond the predecessor",
        lambda document, present: present.update({"0030_rogue_lane.sql": "d" * 64}),
        "allocated to nobody",
    ),
    (
        "colliding file under an unallocated name",
        lambda document, present: present.update({"0021_chat_foundation.sql": "e" * 64}),
        "allocated to nobody",
    ),
    (
        "accepted predecessor is not in the tree",
        lambda document, present: present.pop("0017_connector_sync_state.sql"),
        "anchored to a migration that does not exist",
    ),
    (
        "accepted predecessor filename is not a name",
        lambda document, present: document["accepted_predecessor"].update({"filename": ["x"]}),
        "filename must be a non-empty string",
    ),
    (
        "accepted predecessor number is not an integer",
        lambda document, present: document["accepted_predecessor"].update({"number": "17"}),
        "number must be an integer",
    ),
    (
        "accepted predecessor filename does not name its own number",
        lambda document, present: document["accepted_predecessor"].update({"number": 20}),
        "does not name migration 0020",
    ),
    (
        "accepted predecessor filename is not an ordered migration name",
        lambda document, present: document["accepted_predecessor"].update(
            {"filename": "connector_sync_state.sql"}
        ),
        "not of the form NNNN_name.sql",
    ),
    (
        "migration file with no ordered prefix",
        lambda document, present: present.update({"rogue_lane.sql": "f" * 64}),
        "no ordered numeric prefix",
    ),
    (
        "migration file whose prefix is not four digits",
        lambda document, present: present.update({"21_context_models.sql": "f" * 64}),
        "no ordered numeric prefix",
    ),
    (
        "migration file whose prefix is not separated from its name",
        lambda document, present: present.update({"0021context-models.sql": "f" * 64}),
        "no ordered numeric prefix",
    ),
    (
        "duplicate historical number at the predecessor",
        lambda document, present: present.update({"0017_connector_sync.sql": "f" * 64}),
        "migration 0017 is claimed by more than one file",
    ),
    (
        "duplicate historical number below the predecessor",
        lambda document, present: present.update({"0009_governed_truth.sql": "f" * 64}),
        "migration 0009 is claimed by more than one file",
    ),
    (
        "duplicate number above the predecessor",
        lambda document, present: present.update({"0018_agent_runtime.sql": "f" * 64}),
        "migration 0018 is claimed by more than one file",
    ),
)


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [pytest.param(mutate, expected, id=name) for name, mutate, expected in MUTATIONS],
)
def test_the_guard_rejects(mutate: Mutation, expected: str) -> None:
    document = _document()
    present = _present()
    mutate(document, present)
    findings = _findings(document, present)
    assert any(expected in finding for finding in findings), (
        f"expected a finding containing {expected!r}, got: {findings}"
    )


def test_malformed_json_is_rejected_rather_than_parsed_leniently() -> None:
    findings = guard.check('{"schema_version": 1,}', _present())
    assert findings and "not valid JSON" in findings[0]


def test_an_authority_that_is_not_an_object_is_rejected() -> None:
    findings = guard.check("[]", _present())
    assert findings and "expected an object" in findings[0]


def test_the_unmutated_baseline_is_clean() -> None:
    """The control for every rejection above: the mutations are what fail, not the
    round-trip through `json.dumps` or the directory listing."""
    assert _findings(_document(), _present()) == []


def test_raising_the_accepted_predecessor_cannot_orphan_pinned_migrations() -> None:
    """The anchor has to name its own number, not merely exist.

    While the guard only checked that `accepted_predecessor.filename` was present
    in the tree, this exact mutation passed it: move `number` from 17 to 20, drop
    the three allocations that now fall below the base, and the authority is still
    internally consistent -- the sequence starts at base + 1, every predecessor
    link holds, the named file is still in the migration directory. What is gone
    is the enforcement. 0018, 0019 and 0020 are pinned by nothing, and the orphan
    scan (`number > base`) no longer asks who owns them, so their content could
    then drift or be replaced freely.

    One finding, and it is the anchor: everything else about the mutated document
    is consistent, which is precisely why the naming rule is the only thing that
    can catch it.
    """
    document = _document()
    document["accepted_predecessor"]["number"] = 20
    for number in (18, 19, 20):
        _drop_entry(document, number)

    findings = _findings(document, _present())
    assert findings == [
        (
            "accepted_predecessor: filename '0017_connector_sync_state.sql' does not name "
            "migration 0020"
        )
    ]


# ---------------------------------------------------------------------------
# Content digests: the runtime's semantics, not the bytes on disk.
# ---------------------------------------------------------------------------


def test_the_pinned_hashes_are_the_runtime_checksum_of_the_migration_text() -> None:
    """`Migration.checksum` is `sha256(read_text(encoding="utf-8").encode("utf-8"))`.

    The authority pins what the runtime will compare against, so it has to be the
    same function of the same content. Recomputed here from the files rather than
    restated, so a pin that is merely *self-consistent* with a differently-derived
    digest fails.
    """
    document = _document()
    for number, filename, _owner, state in EXPECTED_ALLOCATION:
        if state not in ("candidate", "accepted"):
            continue
        text = (guard.MIGRATION_DIR / filename).read_text(encoding="utf-8")
        expected = hashlib.sha256(text.encode("utf-8")).hexdigest()
        assert _entry(document, number)["sha256"] == expected, filename


def test_the_digest_is_newline_normalized_so_a_crlf_checkout_still_matches(
    tmp_path: Path,
) -> None:
    """Same text, three line endings, one digest -- and it is the LF digest.

    Git can hand a Windows checkout CRLF, and the runtime never sees that: it
    reads the file in text mode, which translates CRLF and CR to LF before it
    hashes. A guard that digested raw bytes would call every pinned hash wrong on
    that checkout while the runtime's own checksums stayed right, which is a
    cross-platform false failure rather than a caught drift.
    """
    body = "-- ordered migration\nCREATE TABLE t (id TEXT NOT NULL);\n"
    (tmp_path / "0001_lf.sql").write_bytes(body.encode("utf-8"))
    (tmp_path / "0002_crlf.sql").write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
    (tmp_path / "0003_cr.sql").write_bytes(body.replace("\n", "\r").encode("utf-8"))

    lf_digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    assert guard.migration_files(tmp_path) == {
        "0001_lf.sql": lf_digest,
        "0002_crlf.sql": lf_digest,
        "0003_cr.sql": lf_digest,
    }


def test_a_migration_that_is_not_valid_utf8_fails_rather_than_hashing_anyway(
    tmp_path: Path,
) -> None:
    """The runtime would fail to read it. The guard says so, by name, instead of
    falling back to a byte digest that would quietly pass a file the runtime
    cannot execute."""
    (tmp_path / "0001_broken.sql").write_bytes(b"CREATE TABLE t (id TEXT);\n\xff\xfe")
    with pytest.raises(guard.GuardError) as error:
        guard.migration_files(tmp_path)
    assert "0001_broken.sql" in str(error.value)
    assert "not valid UTF-8" in str(error.value)


# ---------------------------------------------------------------------------
# Commit pins: real commits, real ancestry, real content.
# ---------------------------------------------------------------------------


def _rev_parse(revision: str) -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "--verify", revision],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=True,
    )
    return completed.stdout.strip()


def test_the_commit_pins_hold_against_this_repository() -> None:
    """The control for the rejections below, and the fact itself: `frozen_source_head`
    is a commit this checkout descends from, each accepted allocation's introducing
    commit really carries the pinned content, and its accepted commit preserves it."""
    assert guard.check_history(AUTHORITY.read_text(encoding="utf-8")) == []


def test_a_frozen_source_head_that_is_not_a_commit_is_rejected() -> None:
    document = _document()
    document["frozen_source_head"] = "0" * 40
    findings = guard.check_history(json.dumps(document))
    assert findings == [
        f"authority: frozen_source_head {'0' * 40} is not a commit in this repository"
    ]


def test_a_frozen_source_head_this_checkout_does_not_descend_from_is_rejected() -> None:
    """Syntax is not ancestry. Checked against the frozen head's own parent as the
    head revision -- a real commit in this repository -- rather than by rewriting
    any history."""
    parent = _rev_parse(f"{FROZEN_SOURCE_HEAD}~1")
    findings = guard.check_history(AUTHORITY.read_text(encoding="utf-8"), head=parent)
    assert any("is not an ancestor of" in finding for finding in findings), findings


def test_an_introducing_commit_that_does_not_exist_is_rejected() -> None:
    document = _document()
    _entry(document, 18)["introduced_commit"] = "1" * 40
    findings = guard.check_history(json.dumps(document))
    assert findings == [
        f"allocations[0]: introduced_commit {'1' * 40} is not a commit in this repository"
    ]


def test_an_introducing_commit_that_never_carried_the_file_is_rejected() -> None:
    """The pin has to be the commit that introduced *this pathname*, not merely a
    commit that exists somewhere in the history."""
    document = _document()
    _entry(document, 18)["filename"] = "0018_never_written.sql"
    findings = guard.check_history(json.dumps(document))
    assert len(findings) == 1, findings
    assert "does not contain" in findings[0]
    assert findings[0].endswith("migration_files/0018_never_written.sql")


def test_content_at_the_introducing_commit_must_match_the_pinned_digest() -> None:
    document = _document()
    _entry(document, 18)["sha256"] = "0" * 64
    findings = guard.check_history(json.dumps(document))
    assert len(findings) == 1, findings
    assert "the authority pins 000000000000" in findings[0]


def test_an_accepted_commit_that_does_not_exist_is_rejected() -> None:
    document = _document()
    _entry(document, 18)["accepted_commit"] = "2" * 40
    findings = guard.check_history(json.dumps(document))
    assert findings == [
        f"allocations[0]: accepted_commit {'2' * 40} is not a commit in this repository"
    ]


def test_the_introducing_commit_must_ancestor_the_accepted_commit() -> None:
    document = _document()
    accepted_before_introduction = _rev_parse(f"{INTRODUCED_COMMITS[18]}^")
    _entry(document, 18)["accepted_commit"] = accepted_before_introduction
    findings = guard.check_history(json.dumps(document))
    assert findings == [
        (
            f"allocations[0]: introduced_commit {INTRODUCED_COMMITS[18]} is not an "
            f"ancestor of accepted_commit {accepted_before_introduction}"
        )
    ]


def test_the_checked_head_must_descend_from_the_accepted_commit() -> None:
    document = _document()
    head_before_acceptance = _rev_parse(f"{ACCEPTED_COMMIT}^1")
    document["frozen_source_head"] = head_before_acceptance
    findings = guard.check_history(json.dumps(document), head=head_before_acceptance)
    assert len(findings) == 3, findings
    assert all("does not descend from the accepted lineage" in finding for finding in findings)


def test_the_accepted_commit_must_contain_the_migration_blob(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_git = guard._git
    path = f"{guard.MIGRATION_PATH}/0018_agent_runtime_records.sql"

    def missing_accepted_blob(arguments: list[str], cwd: Path) -> tuple[int, bytes]:
        if arguments == ["cat-file", "blob", f"{ACCEPTED_COMMIT}:{path}"]:
            return 128, b""
        return original_git(arguments, cwd)

    monkeypatch.setattr(guard, "_git", missing_accepted_blob)
    findings = guard.check_history(AUTHORITY.read_text(encoding="utf-8"))
    assert findings == [
        f"allocations[0]: accepted_commit {ACCEPTED_COMMIT} does not contain {path}"
    ]


def test_content_at_the_accepted_commit_must_match_the_pinned_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_git = guard._git
    path = f"{guard.MIGRATION_PATH}/0018_agent_runtime_records.sql"

    def mismatched_accepted_blob(arguments: list[str], cwd: Path) -> tuple[int, bytes]:
        if arguments == ["cat-file", "blob", f"{ACCEPTED_COMMIT}:{path}"]:
            return 0, b"-- mismatched accepted content\n"
        return original_git(arguments, cwd)

    monkeypatch.setattr(guard, "_git", mismatched_accepted_blob)
    findings = guard.check_history(AUTHORITY.read_text(encoding="utf-8"))
    assert len(findings) == 1, findings
    assert f"{path} at accepted_commit {ACCEPTED_COMMIT} hashes to" in findings[0]


def test_history_findings_reach_the_process_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`main()` runs the history seam, not only `check()`. Substituted rather than
    provoked, because provoking it for real would mean writing a false pin into the
    repository's own authority file."""
    monkeypatch.setattr(
        guard, "check_history", lambda text: ["authority: frozen_source_head is a fiction"]
    )
    assert guard.main() == 1
    assert "frozen_source_head is a fiction" in capsys.readouterr().err


def test_a_fact_the_guard_cannot_establish_fails_the_process(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No best-effort path: an unreadable file or an unrunnable `git` is a failure
    with a message, not a check that is quietly skipped."""

    def unavailable(*_arguments: object, **_keywords: object) -> dict[str, str]:
        raise guard.GuardError("git could not be run: [Errno 2] No such file or directory")

    monkeypatch.setattr(guard, "migration_files", unavailable)
    assert guard.main() == 1
    assert "git could not be run" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Registration: the local half.
#
# The merge-blocking half is pinned by `GATE_STEPS` and
# `test_the_migration_allocation_gate_step_is_fail_closed` in
# `test_core_acceptance_workflow.py`, structurally and in order. Only preflight
# is asserted here, so the two files do not hold two versions of one claim.
# ---------------------------------------------------------------------------


def test_the_guard_is_registered_in_preflight() -> None:
    """A guard that only runs on the gate is first discovered on the pull request.

    Active lines only: preflight documents its steps in comments directly above
    them, so a plain substring search over the raw text would pass on the
    explanation after the command itself had been deleted.
    """
    active = "\n".join(
        line
        for line in PREFLIGHT.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    )
    assert GUARD_COMMAND in active
