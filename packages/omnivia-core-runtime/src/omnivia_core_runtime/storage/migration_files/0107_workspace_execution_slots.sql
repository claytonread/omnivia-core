-- One shared workspace execution slot for Chat B2 and the deterministic Workspace
-- Activity Summary (R151; migration 0107).
--
-- Additive only. Four append-only tables, their guards, a backfill of unresolved 0095
-- windows, and two extra guards on the existing 0095 tables. This is an inactive
-- prerequisite: no production caller reserves a slot, the summary worker stays disabled,
-- and nothing here is a production-wide admission cap.
--
--   omnivia_workspace_execution_slots           one occupied slot per Run, at acquisition
--   omnivia_workspace_execution_entries         one local summary execution, at its start
--   omnivia_workspace_execution_exits           that execution's single proved exit
--   omnivia_workspace_execution_slot_releases   that slot's single proved release
--
-- Owner rule (4 November 2026, section 5). One slot is held while its Run is active or
-- its external execution is unresolved, even after local termination, through retries,
-- waits and continuations. A slot is keyed by its Run, so a retry replays it. The insert
-- guard refuses a second unreleased slot in the workspace for any workload; SQLite's
-- writer lock makes that check and the insert one atomic step.
--
-- Releases. Nothing releases on a timeout, a cancellation request or process absence.
-- A `chat_b2` slot is released only as `exposure_reconciled` and only once 0095's own
-- reconciled-exposure release exists for the Run. A summary slot is released only as
-- `local_execution_settled`, only once the Run's latest status is terminal (never
-- `uncertain`), and only once every local execution entered against the Run has a proved
-- exit. A terminal status alone is not that proof: a cancellation can settle a Run while
-- its summariser is still running.
--
-- Execution exit. Each summary execution enters in the same fenced transaction that
-- acquires or replays its Run's slot, under the running attempt it executes, storing only
-- the SHA-256 of a random exit token that the executing frame alone holds. Its exit is
-- recorded after that execution returned, by presenting the token, and the guard
-- recomputes the digest and requires the entry's own service instance and fencing
-- generation to be the current guard. Another writer, even the same owner's, cannot
-- forge an exit it holds no token for, and a token is never stored before its exit. A
-- process that dies, is superseded, or restarts under a reused identity loses its token,
-- so its entry never exits and the slot stays held: no reconciliation exists for that yet.
--
-- Lineage. A summary slot names the running attempt of the deterministic step of the
-- Workflow Run it was acquired under, and its policy is that Run's bound effective policy.
-- Every acquirer and releaser is the current mutation guard, never a caller-named one.
--
-- Legacy. A 0095 window with no 0095 release is unresolved exposure. It is backfilled as
-- an occupied `chat_b2` slot with no recorded acquirer (unknown before 0107), before any
-- guard below exists, so an upgrade never erases it or assumes it ended. A released 0095
-- window gets no slot, and the 0095 guards below then refuse any further attempt for it.
--
-- Every comment in this file sits between statements and never inside one, for the same
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS omnivia_workspace_execution_slots (
    workspace_id                    TEXT    NOT NULL,
    run_id                          TEXT    NOT NULL,
    workload_kind                   TEXT    NOT NULL,
    policy_digest                   TEXT    NOT NULL,
    acquired_at_us                  INTEGER NOT NULL,
    acquired_by_service_instance_id TEXT,
    acquired_under_generation       INTEGER,
    acquired_by_run_step_id         TEXT,
    acquired_by_attempt_id          TEXT,
    schema_version                  INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, run_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(run_id) = 'text' AND length(run_id) BETWEEN 1 AND 128
           AND instr(run_id, char(0)) = 0),
    CHECK (workload_kind IN ('chat_b2', 'workspace_activity_summary')),
    CHECK (typeof(policy_digest) = 'text' AND length(policy_digest) = 71
           AND policy_digest GLOB 'sha256:[0-9a-f]*'
           AND policy_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(acquired_at_us) = 'integer' AND acquired_at_us > 0),
    CHECK ((acquired_by_service_instance_id IS NULL AND acquired_under_generation IS NULL)
           OR (typeof(acquired_by_service_instance_id) = 'text'
               AND length(acquired_by_service_instance_id) BETWEEN 1 AND 128
               AND typeof(acquired_under_generation) = 'integer'
               AND acquired_under_generation >= 1)),
    CHECK ((workload_kind = 'chat_b2'
            AND acquired_by_run_step_id IS NULL AND acquired_by_attempt_id IS NULL)
           OR (workload_kind = 'workspace_activity_summary'
               AND acquired_by_service_instance_id IS NOT NULL
               AND typeof(acquired_by_run_step_id) = 'text'
               AND typeof(acquired_by_attempt_id) = 'text')),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, run_id)
        REFERENCES omnivia_runtime_runs (workspace_id, run_id),
    FOREIGN KEY (workspace_id, acquired_by_attempt_id)
        REFERENCES omnivia_runtime_attempts (workspace_id, attempt_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_workspace_execution_entries (
    workspace_id                    TEXT    NOT NULL,
    exit_token_digest               TEXT    NOT NULL,
    run_id                          TEXT    NOT NULL,
    attempt_id                      TEXT    NOT NULL,
    service_instance_id             TEXT    NOT NULL,
    fencing_generation              INTEGER NOT NULL,
    entered_at_us                   INTEGER NOT NULL,
    schema_version                  INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, exit_token_digest),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(exit_token_digest) = 'text' AND length(exit_token_digest) = 64
           AND exit_token_digest NOT GLOB '*[^0-9a-f]*'),
    CHECK (typeof(service_instance_id) = 'text'
           AND length(service_instance_id) BETWEEN 1 AND 128),
    CHECK (typeof(fencing_generation) = 'integer' AND fencing_generation >= 1),
    CHECK (typeof(entered_at_us) = 'integer' AND entered_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, run_id)
        REFERENCES omnivia_workspace_execution_slots (workspace_id, run_id),
    FOREIGN KEY (workspace_id, attempt_id)
        REFERENCES omnivia_runtime_attempts (workspace_id, attempt_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_workspace_execution_exits (
    workspace_id                    TEXT    NOT NULL,
    exit_token_digest               TEXT    NOT NULL,
    exit_token                      TEXT    NOT NULL,
    exited_at_us                    INTEGER NOT NULL,
    schema_version                  INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, exit_token_digest),

    CHECK (typeof(exit_token) = 'text' AND length(exit_token) = 64
           AND exit_token NOT GLOB '*[^0-9a-f]*'),
    CHECK (typeof(exited_at_us) = 'integer' AND exited_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, exit_token_digest)
        REFERENCES omnivia_workspace_execution_entries (workspace_id, exit_token_digest)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_workspace_execution_slot_releases (
    workspace_id                    TEXT    NOT NULL,
    run_id                          TEXT    NOT NULL,
    release_reason                  TEXT    NOT NULL,
    released_at_us                  INTEGER NOT NULL,
    released_by_service_instance_id TEXT    NOT NULL,
    released_under_generation       INTEGER NOT NULL,
    schema_version                  INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, run_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (release_reason IN ('exposure_reconciled', 'local_execution_settled')),
    CHECK (typeof(released_at_us) = 'integer' AND released_at_us > 0),
    CHECK (typeof(released_by_service_instance_id) = 'text'
           AND length(released_by_service_instance_id) BETWEEN 1 AND 128),
    CHECK (typeof(released_under_generation) = 'integer' AND released_under_generation >= 1),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, run_id)
        REFERENCES omnivia_workspace_execution_slots (workspace_id, run_id)
) WITHOUT ROWID;

-- Legacy: every unresolved 0095 window keeps occupying the workspace.

INSERT INTO omnivia_workspace_execution_slots (workspace_id, run_id, workload_kind, policy_digest, acquired_at_us, acquired_by_service_instance_id, acquired_under_generation, acquired_by_run_step_id, acquired_by_attempt_id, schema_version)
SELECT w.workspace_id, w.workflow_run_id, 'chat_b2', w.policy_digest, w.first_dispatch_at_us, NULL, NULL, NULL, NULL, 1
FROM omnivia_b2_run_dispatch_windows AS w
WHERE NOT EXISTS (
    SELECT 1 FROM omnivia_b2_run_dispatch_slot_releases AS r
    WHERE r.workspace_id = w.workspace_id AND r.workflow_run_id = w.workflow_run_id);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_slots_insert
BEFORE INSERT ON omnivia_workspace_execution_slots
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_workspace_execution_slots')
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
              AND g.service_instance_id = NEW.acquired_by_service_instance_id
              AND g.fencing_generation = NEW.acquired_under_generation);
    SELECT RAISE(ABORT, 'omnivia: the workspace execution slot is occupied')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_workspace_execution_slots AS held
        WHERE held.workspace_id = NEW.workspace_id
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_slot_releases AS r
            WHERE r.workspace_id = held.workspace_id AND r.run_id = held.run_id));
    SELECT RAISE(ABORT, 'omnivia: a summary slot names the running deterministic attempt and bound policy of its Workflow Run')
    WHERE NEW.workload_kind = 'workspace_activity_summary'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_attempts a
        JOIN omnivia_runtime_run_steps st
          ON st.workspace_id = a.workspace_id AND st.run_step_id = a.run_step_id
        JOIN omnivia_runtime_runs run
          ON run.workspace_id = a.workspace_id AND run.run_id = a.run_id
        JOIN omnivia_workflow_runtime_bindings b
          ON b.workspace_id = a.workspace_id AND b.run_id = a.run_id
        WHERE a.workspace_id = NEW.workspace_id
          AND a.attempt_id = NEW.acquired_by_attempt_id
          AND a.run_id = NEW.run_id
          AND a.run_step_id = NEW.acquired_by_run_step_id
          AND st.run_id = NEW.run_id
          AND st.step_kind = 'workflow.deterministic'
          AND run.definition_kind = 'workflow'
          AND json_extract(b.binding_json, '$.effectivePolicyDigest') = NEW.policy_digest
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_runtime_attempt_outcomes o
            WHERE o.workspace_id = a.workspace_id AND o.attempt_id = a.attempt_id));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_slots_update
BEFORE UPDATE ON omnivia_workspace_execution_slots
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_slots is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_slots_delete
BEFORE DELETE ON omnivia_workspace_execution_slots
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_slots is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_entries_insert
BEFORE INSERT ON omnivia_workspace_execution_entries
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_workspace_execution_entries')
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
              AND g.service_instance_id = NEW.service_instance_id
              AND g.fencing_generation = NEW.fencing_generation);
    SELECT RAISE(ABORT, 'omnivia: a local execution enters under its Run''s unreleased summary slot and a running attempt of that Run')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_workspace_execution_slots slot
        JOIN omnivia_runtime_attempts a
          ON a.workspace_id = slot.workspace_id AND a.run_id = slot.run_id
        WHERE slot.workspace_id = NEW.workspace_id
          AND slot.run_id = NEW.run_id
          AND slot.workload_kind = 'workspace_activity_summary'
          AND a.attempt_id = NEW.attempt_id
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_runtime_attempt_outcomes o
            WHERE o.workspace_id = a.workspace_id AND o.attempt_id = a.attempt_id)
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_slot_releases r
            WHERE r.workspace_id = slot.workspace_id AND r.run_id = slot.run_id));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_entries_update
BEFORE UPDATE ON omnivia_workspace_execution_entries
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_entries is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_entries_delete
BEFORE DELETE ON omnivia_workspace_execution_entries
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_entries is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_exits_insert
BEFORE INSERT ON omnivia_workspace_execution_exits
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_workspace_execution_exits')
    WHERE omnivia_service_writer() IS NOT 1
       OR NOT EXISTS (
            SELECT 1 FROM omnivia_mutation_guard g
            JOIN omnivia_workspace_state s ON s.singleton = 1
            JOIN omnivia_workspace_lease l ON l.singleton = 1
            JOIN omnivia_workspace_execution_entries e
              ON e.workspace_id = NEW.workspace_id
             AND e.exit_token_digest = NEW.exit_token_digest
            WHERE g.singleton = 1 AND g.fencing_generation = s.fencing_generation
              AND g.workspace_id = s.workspace_id
              AND l.fencing_generation = g.fencing_generation
              AND l.workspace_id = g.workspace_id
              AND l.service_instance_id = g.service_instance_id
              AND l.lifecycle IN ('acquiring', 'held', 'draining')
              AND g.workspace_id = NEW.workspace_id
              AND g.service_instance_id = e.service_instance_id
              AND g.fencing_generation = e.fencing_generation);
    SELECT RAISE(ABORT, 'omnivia: a local execution exits only by presenting its own exit token')
    WHERE omnivia_sha256_hex(NEW.exit_token) IS NOT NEW.exit_token_digest;
    SELECT RAISE(ABORT, 'omnivia: a local execution exits no earlier than it entered')
    WHERE NEW.exited_at_us < (
        SELECT entered_at_us FROM omnivia_workspace_execution_entries
        WHERE workspace_id = NEW.workspace_id AND exit_token_digest = NEW.exit_token_digest);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_exits_update
BEFORE UPDATE ON omnivia_workspace_execution_exits
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_exits is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_exits_delete
BEFORE DELETE ON omnivia_workspace_execution_exits
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_exits is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_slot_releases_insert
BEFORE INSERT ON omnivia_workspace_execution_slot_releases
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_workspace_execution_slot_releases')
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
              AND g.service_instance_id = NEW.released_by_service_instance_id
              AND g.fencing_generation = NEW.released_under_generation);
    SELECT RAISE(ABORT, 'omnivia: a workspace execution slot is released no earlier than it was acquired')
    WHERE NEW.released_at_us < (
        SELECT acquired_at_us FROM omnivia_workspace_execution_slots
        WHERE workspace_id = NEW.workspace_id AND run_id = NEW.run_id);
    SELECT RAISE(ABORT, 'omnivia: a Chat B2 slot is released only after its exposure is reconciled')
    WHERE (SELECT workload_kind FROM omnivia_workspace_execution_slots
           WHERE workspace_id = NEW.workspace_id AND run_id = NEW.run_id) = 'chat_b2'
      AND (NEW.release_reason IS NOT 'exposure_reconciled'
           OR NOT EXISTS (
             SELECT 1 FROM omnivia_b2_run_dispatch_slot_releases r
             WHERE r.workspace_id = NEW.workspace_id
               AND r.workflow_run_id = NEW.run_id
               AND r.release_reason = 'exposure_reconciled'));
    SELECT RAISE(ABORT, 'omnivia: a summary slot is released only once its Run is terminal and every local execution proved its exit')
    WHERE (SELECT workload_kind FROM omnivia_workspace_execution_slots
           WHERE workspace_id = NEW.workspace_id AND run_id = NEW.run_id)
          = 'workspace_activity_summary'
      AND (NEW.release_reason IS NOT 'local_execution_settled'
           OR NOT EXISTS (
             SELECT 1 FROM omnivia_workspace_execution_entries e
             WHERE e.workspace_id = NEW.workspace_id AND e.run_id = NEW.run_id)
           OR EXISTS (
             SELECT 1 FROM omnivia_workspace_execution_entries e
             WHERE e.workspace_id = NEW.workspace_id AND e.run_id = NEW.run_id
               AND NOT EXISTS (
                 SELECT 1 FROM omnivia_workspace_execution_exits x
                 WHERE x.workspace_id = e.workspace_id
                   AND x.exit_token_digest = e.exit_token_digest))
           OR COALESCE((SELECT e.run_status FROM omnivia_runtime_events e
                        WHERE e.workspace_id = NEW.workspace_id AND e.run_id = NEW.run_id
                        ORDER BY e.sequence DESC LIMIT 1), '')
              NOT IN ('succeeded', 'partially_completed', 'failed', 'cancelled'));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_slot_releases_update
BEFORE UPDATE ON omnivia_workspace_execution_slot_releases
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_slot_releases is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_slot_releases_delete
BEFORE DELETE ON omnivia_workspace_execution_slot_releases
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_workspace_execution_slot_releases is append-only; DELETE is never permitted');
END;

-- Chat's 0095 reservations stay subordinate accounting: neither a window nor an attempt
-- is written without this Run's unreleased shared slot, whatever writer issues it.

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_windows_shared_slot
BEFORE INSERT ON omnivia_b2_run_dispatch_windows
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a B2 dispatch window needs its Run''s unreleased workspace execution slot')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_workspace_execution_slots slot
        WHERE slot.workspace_id = NEW.workspace_id
          AND slot.run_id = NEW.workflow_run_id
          AND slot.workload_kind = 'chat_b2'
          AND slot.policy_digest = NEW.policy_digest
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_slot_releases r
            WHERE r.workspace_id = slot.workspace_id AND r.run_id = slot.run_id));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_attempts_shared_slot
BEFORE INSERT ON omnivia_b2_run_dispatch_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a B2 dispatch attempt needs its Run''s unreleased workspace execution slot')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_workspace_execution_slots slot
        WHERE slot.workspace_id = NEW.workspace_id
          AND slot.run_id = NEW.workflow_run_id
          AND slot.workload_kind = 'chat_b2'
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_workspace_execution_slot_releases r
            WHERE r.workspace_id = slot.workspace_id AND r.run_id = slot.run_id));
END;
