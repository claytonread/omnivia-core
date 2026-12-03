-- Deterministic Workspace Activity Summary execution budget (R151; migration 0108).
--
-- Additive only: four append-only tables and their guards, plus one extra guard on 0107's
-- execution entries. Inactive: the summary worker stays disabled and nothing in production
-- reserves a budget. Chat's 0095/0096 ledgers are untouched and never receive summary rows.
--
--   omnivia_summary_budget_policies         the budgeted policy addresses and their limits
--   omnivia_summary_execution_budgets       one per Run, frozen at its first dispatch
--   omnivia_summary_execution_attempts      one per runtime attempt, contiguous ordinals
--   omnivia_summary_execution_observations  one per attempt and producer source
--
-- Owner rule (4 November 2026, section 5). The first actual dispatch starts one 300,000 ms
-- window for the Run; retries, waits and restarts consume it and cannot enlarge it. Eight
-- attempts in total, a replay never counting twice. 262,144 aggregate admitted UTF-8 bytes
-- across all attempts. The deterministic route has no provider, so no token row exists.
--
-- Policies. Seeded here with exactly one row, the candidate policy
-- `workspace-activity-summary-v2` by its canonical digest, and never written again. A
-- budget's limits must equal its policy's row, so no writer can seed an enlarged
-- allowance. A Run bound to any other policy (v1 included) is not budgeted here.
--
-- Budget. Written in the same fenced transaction that holds the Run's unreleased summary
-- slot, under the slot's own budgeted policy digest and its exact limits, by the current
-- guard. It freezes the wall
-- instant of first dispatch, the deadline (first dispatch plus the window), and the
-- process-local clock continuity identity and monotonic anchor that alone may measure the
-- elapsed time. A different continuity identity proves nothing about elapsed time, so the
-- service refuses further effects rather than reading remaining time off a wall clock.
--
-- Attempts. An attempt is reserved by the current guard for a running attempt of the Run's
-- step, at the next contiguous ordinal, never above the budget's limit, while the slot is
-- held. Its key is the runtime attempt, so an exact replay is the stored row.
--
-- Observations. Keyed by reserved attempt and producer source, carrying the content digest
-- and the observed and admitted byte lengths and a decision. Only digests and lengths are
-- stored, never content. The aggregate admitted total across every attempt of the Run is
-- re-proved here inside the writer lock, so no stale read can oversubscribe it. An
-- `admitted` row additionally needs a running attempt, the held slot, no pending stop and a
-- wall instant before the deadline (the service also proves monotonic elapsed time). A
-- refusal row needs none of these: accounting stays writable after the limits.
--
-- Entries. For a Run with a budget, or bound to a budgeted policy, a local execution enters
-- only under its budget and a reserved attempt that has no other unexited entry, so a replay
-- never creates a second execution authority and a candidate Run cannot skip its budget.
--
-- Every comment in this file sits between statements and never inside one, for the same
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS omnivia_summary_budget_policies (
    policy_digest                      TEXT    NOT NULL PRIMARY KEY,
    execution_window_ms                INTEGER NOT NULL,
    attempt_limit                      INTEGER NOT NULL,
    content_limit_bytes                INTEGER NOT NULL,
    schema_version                     INTEGER NOT NULL,

    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1)
) WITHOUT ROWID;

INSERT INTO omnivia_summary_budget_policies (policy_digest, execution_window_ms, attempt_limit, content_limit_bytes, schema_version)
VALUES ('sha256:e080843ae8e6266657a2cdbe8613dd94548c25d5d0b89f82d6f7a293d2aaebec', 300000, 8, 262144, 1);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_budget_policies_insert
BEFORE INSERT ON omnivia_summary_budget_policies
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_budget_policies is fixed by its migration; INSERT is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_budget_policies_update
BEFORE UPDATE ON omnivia_summary_budget_policies
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_budget_policies is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_budget_policies_delete
BEFORE DELETE ON omnivia_summary_budget_policies
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_budget_policies is append-only; DELETE is never permitted');
END;

CREATE TABLE IF NOT EXISTS omnivia_summary_execution_budgets (
    workspace_id                       TEXT    NOT NULL,
    run_id                             TEXT    NOT NULL,
    policy_digest                      TEXT    NOT NULL,
    execution_window_ms                INTEGER NOT NULL,
    attempt_limit                      INTEGER NOT NULL,
    content_limit_bytes                INTEGER NOT NULL,
    first_dispatch_at_us               INTEGER NOT NULL,
    deadline_at_us                     INTEGER NOT NULL,
    clock_continuity_id                TEXT    NOT NULL,
    monotonic_anchor_ns                INTEGER NOT NULL,
    established_by_service_instance_id TEXT    NOT NULL,
    established_under_generation       INTEGER NOT NULL,
    schema_version                     INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, run_id),

    CHECK (typeof(policy_digest) = 'text' AND length(policy_digest) = 71
           AND policy_digest GLOB 'sha256:[0-9a-f]*'
           AND policy_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(execution_window_ms) = 'integer' AND execution_window_ms > 0),
    CHECK (typeof(attempt_limit) = 'integer' AND attempt_limit > 0),
    CHECK (typeof(content_limit_bytes) = 'integer' AND content_limit_bytes > 0),
    CHECK (typeof(first_dispatch_at_us) = 'integer' AND first_dispatch_at_us > 0),
    CHECK (typeof(deadline_at_us) = 'integer'
           AND deadline_at_us = first_dispatch_at_us + execution_window_ms * 1000),
    CHECK (typeof(clock_continuity_id) = 'text' AND length(clock_continuity_id) BETWEEN 1 AND 128),
    CHECK (typeof(monotonic_anchor_ns) = 'integer'),
    CHECK (typeof(established_by_service_instance_id) = 'text'
           AND length(established_by_service_instance_id) BETWEEN 1 AND 128),
    CHECK (typeof(established_under_generation) = 'integer' AND established_under_generation >= 1),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, run_id)
        REFERENCES omnivia_workspace_execution_slots (workspace_id, run_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_summary_execution_attempts (
    workspace_id                    TEXT    NOT NULL,
    attempt_id                      TEXT    NOT NULL,
    run_id                          TEXT    NOT NULL,
    run_step_id                     TEXT    NOT NULL,
    ordinal                         INTEGER NOT NULL,
    reserved_at_us                  INTEGER NOT NULL,
    reserved_by_service_instance_id TEXT    NOT NULL,
    reserved_under_generation       INTEGER NOT NULL,
    schema_version                  INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, attempt_id),
    UNIQUE (workspace_id, run_id, ordinal),

    CHECK (typeof(ordinal) = 'integer' AND ordinal >= 1),
    CHECK (typeof(reserved_at_us) = 'integer' AND reserved_at_us > 0),
    CHECK (typeof(reserved_by_service_instance_id) = 'text'
           AND length(reserved_by_service_instance_id) BETWEEN 1 AND 128),
    CHECK (typeof(reserved_under_generation) = 'integer' AND reserved_under_generation >= 1),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, run_id)
        REFERENCES omnivia_summary_execution_budgets (workspace_id, run_id),
    FOREIGN KEY (workspace_id, attempt_id)
        REFERENCES omnivia_runtime_attempts (workspace_id, attempt_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_summary_execution_observations (
    workspace_id                    TEXT    NOT NULL,
    attempt_id                      TEXT    NOT NULL,
    source_id                       TEXT    NOT NULL,
    run_id                          TEXT    NOT NULL,
    run_step_id                     TEXT    NOT NULL,
    content_digest                  TEXT    NOT NULL,
    observed_length_bytes           INTEGER NOT NULL,
    admitted_length_bytes           INTEGER NOT NULL,
    decision                        TEXT    NOT NULL,
    observed_at_us                  INTEGER NOT NULL,
    observed_by_service_instance_id TEXT    NOT NULL,
    observed_under_generation       INTEGER NOT NULL,
    schema_version                  INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, attempt_id, source_id),

    CHECK (source_id = 'summary_text'),
    CHECK (typeof(content_digest) = 'text' AND length(content_digest) = 71
           AND content_digest GLOB 'sha256:[0-9a-f]*'
           AND content_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(observed_length_bytes) = 'integer' AND observed_length_bytes > 0),
    CHECK (typeof(admitted_length_bytes) = 'integer'),
    CHECK (decision IN ('admitted', 'refused_content_budget', 'refused_window')),
    CHECK ((decision = 'admitted' AND admitted_length_bytes = observed_length_bytes)
           OR (decision <> 'admitted' AND admitted_length_bytes = 0)),
    CHECK (typeof(observed_at_us) = 'integer' AND observed_at_us > 0),
    CHECK (typeof(observed_by_service_instance_id) = 'text'
           AND length(observed_by_service_instance_id) BETWEEN 1 AND 128),
    CHECK (typeof(observed_under_generation) = 'integer' AND observed_under_generation >= 1),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, attempt_id)
        REFERENCES omnivia_summary_execution_attempts (workspace_id, attempt_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_budgets_insert
BEFORE INSERT ON omnivia_summary_execution_budgets
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_summary_execution_budgets')
    WHERE omnivia_service_writer() IS NOT 1
       OR NOT EXISTS (
            SELECT 1 FROM omnivia_mutation_guard g
            JOIN omnivia_workspace_state s ON s.singleton = 1
            JOIN omnivia_workspace_lease l ON l.singleton = 1
            WHERE g.singleton = 1 AND g.fencing_generation = s.fencing_generation
              AND g.workspace_id = s.workspace_id
              AND l.fencing_generation = g.fencing_generation
              AND l.workspace_id = g.workspace_id
              AND l.service_instance_id = g.service_instance_id
              AND l.lifecycle IN ('acquiring', 'held', 'draining')
              AND g.workspace_id = NEW.workspace_id
              AND g.service_instance_id = NEW.established_by_service_instance_id
              AND g.fencing_generation = NEW.established_under_generation);
    SELECT RAISE(ABORT, 'omnivia: a summary budget needs its Run''s unreleased summary slot under the same policy')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_workspace_execution_slots slot
        WHERE slot.workspace_id = NEW.workspace_id
          AND slot.run_id = NEW.run_id
          AND slot.workload_kind = 'workspace_activity_summary'
          AND slot.policy_digest = NEW.policy_digest
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_slot_releases r
            WHERE r.workspace_id = slot.workspace_id AND r.run_id = slot.run_id));
    SELECT RAISE(ABORT, 'omnivia: a summary budget carries exactly its budgeted policy''s limits')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_summary_budget_policies p
        WHERE p.policy_digest = NEW.policy_digest
          AND p.execution_window_ms = NEW.execution_window_ms
          AND p.attempt_limit = NEW.attempt_limit
          AND p.content_limit_bytes = NEW.content_limit_bytes);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_budgets_update
BEFORE UPDATE ON omnivia_summary_execution_budgets
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_execution_budgets is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_budgets_delete
BEFORE DELETE ON omnivia_summary_execution_budgets
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_execution_budgets is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_attempts_insert
BEFORE INSERT ON omnivia_summary_execution_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_summary_execution_attempts')
    WHERE omnivia_service_writer() IS NOT 1
       OR NOT EXISTS (
            SELECT 1 FROM omnivia_mutation_guard g
            JOIN omnivia_workspace_state s ON s.singleton = 1
            JOIN omnivia_workspace_lease l ON l.singleton = 1
            WHERE g.singleton = 1 AND g.fencing_generation = s.fencing_generation
              AND g.workspace_id = s.workspace_id
              AND l.fencing_generation = g.fencing_generation
              AND l.workspace_id = g.workspace_id
              AND l.service_instance_id = g.service_instance_id
              AND l.lifecycle IN ('acquiring', 'held', 'draining')
              AND g.workspace_id = NEW.workspace_id
              AND g.service_instance_id = NEW.reserved_by_service_instance_id
              AND g.fencing_generation = NEW.reserved_under_generation);
    SELECT RAISE(ABORT, 'omnivia: a summary attempt is a running attempt of its Run''s step under the held slot')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_attempts a
        JOIN omnivia_workspace_execution_slots slot
          ON slot.workspace_id = a.workspace_id AND slot.run_id = a.run_id
        WHERE a.workspace_id = NEW.workspace_id
          AND a.attempt_id = NEW.attempt_id
          AND a.run_id = NEW.run_id
          AND a.run_step_id = NEW.run_step_id
          AND slot.workload_kind = 'workspace_activity_summary'
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_runtime_attempt_outcomes o
            WHERE o.workspace_id = a.workspace_id AND o.attempt_id = a.attempt_id)
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_slot_releases r
            WHERE r.workspace_id = slot.workspace_id AND r.run_id = slot.run_id));
    SELECT RAISE(ABORT, 'omnivia: summary attempt ordinals are contiguous and within the budget')
    WHERE NEW.ordinal IS NOT (
            SELECT COUNT(*) + 1 FROM omnivia_summary_execution_attempts x
            WHERE x.workspace_id = NEW.workspace_id AND x.run_id = NEW.run_id)
       OR NEW.ordinal > (
            SELECT attempt_limit FROM omnivia_summary_execution_budgets b
            WHERE b.workspace_id = NEW.workspace_id AND b.run_id = NEW.run_id)
       OR NEW.reserved_at_us >= (
            SELECT deadline_at_us FROM omnivia_summary_execution_budgets b
            WHERE b.workspace_id = NEW.workspace_id AND b.run_id = NEW.run_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_attempts_update
BEFORE UPDATE ON omnivia_summary_execution_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_execution_attempts is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_attempts_delete
BEFORE DELETE ON omnivia_summary_execution_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_execution_attempts is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_observations_insert
BEFORE INSERT ON omnivia_summary_execution_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_summary_execution_observations')
    WHERE omnivia_service_writer() IS NOT 1
       OR NOT EXISTS (
            SELECT 1 FROM omnivia_mutation_guard g
            JOIN omnivia_workspace_state s ON s.singleton = 1
            JOIN omnivia_workspace_lease l ON l.singleton = 1
            WHERE g.singleton = 1 AND g.fencing_generation = s.fencing_generation
              AND g.workspace_id = s.workspace_id
              AND l.fencing_generation = g.fencing_generation
              AND l.workspace_id = g.workspace_id
              AND l.service_instance_id = g.service_instance_id
              AND l.lifecycle IN ('acquiring', 'held', 'draining')
              AND g.workspace_id = NEW.workspace_id
              AND g.service_instance_id = NEW.observed_by_service_instance_id
              AND g.fencing_generation = NEW.observed_under_generation);
    SELECT RAISE(ABORT, 'omnivia: an observation names its own reserved attempt, Run and step')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_summary_execution_attempts x
        WHERE x.workspace_id = NEW.workspace_id AND x.attempt_id = NEW.attempt_id
          AND x.run_id = NEW.run_id AND x.run_step_id = NEW.run_step_id);
    SELECT RAISE(ABORT, 'omnivia: content is admitted only under a running attempt, the held slot, no pending stop and before the deadline')
    WHERE NEW.decision = 'admitted'
      AND (EXISTS (
            SELECT 1 FROM omnivia_runtime_attempt_outcomes o
            WHERE o.workspace_id = NEW.workspace_id AND o.attempt_id = NEW.attempt_id)
        OR EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_slot_releases r
            WHERE r.workspace_id = NEW.workspace_id AND r.run_id = NEW.run_id)
        OR EXISTS (
            SELECT 1 FROM omnivia_runtime_stop_requests q
            WHERE q.workspace_id = NEW.workspace_id AND q.run_id = NEW.run_id
              AND NOT EXISTS (
                SELECT 1 FROM omnivia_runtime_stop_outcomes so
                WHERE so.workspace_id = q.workspace_id
                  AND so.stop_request_id = q.stop_request_id))
        OR NEW.observed_at_us >= (
            SELECT deadline_at_us FROM omnivia_summary_execution_budgets b
            WHERE b.workspace_id = NEW.workspace_id AND b.run_id = NEW.run_id));
    SELECT RAISE(ABORT, 'omnivia: admitted summary content stays within the Run''s aggregate allowance')
    WHERE NEW.decision = 'admitted'
      AND (SELECT COALESCE(SUM(o.admitted_length_bytes), 0)
           FROM omnivia_summary_execution_observations o
           WHERE o.workspace_id = NEW.workspace_id AND o.run_id = NEW.run_id)
          + NEW.admitted_length_bytes
          > (SELECT content_limit_bytes FROM omnivia_summary_execution_budgets b
             WHERE b.workspace_id = NEW.workspace_id AND b.run_id = NEW.run_id);
    SELECT RAISE(ABORT, 'omnivia: a content-budget refusal is recorded only when the content does not fit')
    WHERE NEW.decision = 'refused_content_budget'
      AND (SELECT COALESCE(SUM(o.admitted_length_bytes), 0)
           FROM omnivia_summary_execution_observations o
           WHERE o.workspace_id = NEW.workspace_id AND o.run_id = NEW.run_id)
          + NEW.observed_length_bytes
          <= (SELECT content_limit_bytes FROM omnivia_summary_execution_budgets b
              WHERE b.workspace_id = NEW.workspace_id AND b.run_id = NEW.run_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_observations_update
BEFORE UPDATE ON omnivia_summary_execution_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_execution_observations is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_summary_execution_observations_delete
BEFORE DELETE ON omnivia_summary_execution_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_summary_execution_observations is append-only; DELETE is never permitted');
END;

-- A budgeted Run's execution enters only under its budget and a reserved attempt with no
-- unexited entry; a Run bound to a budgeted policy is budgeted even before its first row.

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_entries_summary_budget
BEFORE INSERT ON omnivia_workspace_execution_entries
WHEN EXISTS (
    SELECT 1 FROM omnivia_summary_execution_budgets b
    WHERE b.workspace_id = NEW.workspace_id AND b.run_id = NEW.run_id)
  OR EXISTS (
    SELECT 1 FROM omnivia_workflow_runtime_bindings wb
    JOIN omnivia_summary_budget_policies p
      ON p.policy_digest = json_extract(wb.binding_json, '$.effectivePolicyDigest')
    WHERE wb.workspace_id = NEW.workspace_id AND wb.run_id = NEW.run_id)
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a budgeted summary execution enters only under its budget')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_summary_execution_budgets b
        WHERE b.workspace_id = NEW.workspace_id AND b.run_id = NEW.run_id);
    SELECT RAISE(ABORT, 'omnivia: a budgeted summary execution enters only under its reserved attempt')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_summary_execution_attempts x
        WHERE x.workspace_id = NEW.workspace_id AND x.attempt_id = NEW.attempt_id
          AND x.run_id = NEW.run_id);
    SELECT RAISE(ABORT, 'omnivia: a summary attempt holds at most one unexited execution')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_workspace_execution_entries e
        WHERE e.workspace_id = NEW.workspace_id AND e.attempt_id = NEW.attempt_id
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_exits x
            WHERE x.workspace_id = e.workspace_id AND x.exit_token_digest = e.exit_token_digest));
END;
