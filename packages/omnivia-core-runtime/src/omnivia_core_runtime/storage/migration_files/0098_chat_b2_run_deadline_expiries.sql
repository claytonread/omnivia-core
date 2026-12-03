-- Durable observation that B2's immutable execution deadline has been reached.
--
-- This is an inactive enforcement prerequisite.  It records the start of local
-- deadline handling and nothing stronger: it does not say a provider stopped, a
-- Generation or Workflow Run ended, usage reconciled, or the workspace slot became
-- releasable.  Those facts retain their existing owners and reconciliation paths.

CREATE TABLE IF NOT EXISTS omnivia_b2_run_deadline_expiries (
    workspace_id          TEXT    NOT NULL,
    workflow_run_id       TEXT    NOT NULL,
    generation_job_id     TEXT    NOT NULL,
    policy_digest         TEXT    NOT NULL,
    deadline_at_us        INTEGER NOT NULL,
    handling_started_at_us INTEGER NOT NULL,
    reason                TEXT    NOT NULL,
    schema_version        INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, workflow_run_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(workflow_run_id) = 'text'
           AND length(workflow_run_id) BETWEEN 1 AND 128
           AND instr(workflow_run_id, char(0)) = 0),
    CHECK (typeof(generation_job_id) = 'text'
           AND length(generation_job_id) BETWEEN 1 AND 128
           AND instr(generation_job_id, char(0)) = 0),
    CHECK (typeof(policy_digest) = 'text' AND length(policy_digest) = 71
           AND policy_digest GLOB 'sha256:[0-9a-f]*'
           AND policy_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(deadline_at_us) = 'integer' AND deadline_at_us > 0),
    CHECK (typeof(handling_started_at_us) = 'integer'
           AND handling_started_at_us >= deadline_at_us),
    CHECK (reason = 'execution_window_expired'),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, workflow_run_id)
        REFERENCES omnivia_b2_run_dispatch_windows (workspace_id, workflow_run_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_deadline_expiries_insert
BEFORE INSERT ON omnivia_b2_run_deadline_expiries
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_b2_run_deadline_expiries')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: a B2 deadline expiry must name its exact dispatch window')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_b2_run_dispatch_windows AS window
        WHERE window.workspace_id = NEW.workspace_id
          AND window.workflow_run_id = NEW.workflow_run_id
          AND window.generation_job_id = NEW.generation_job_id
          AND window.policy_digest = NEW.policy_digest
          AND window.deadline_at_us = NEW.deadline_at_us);
    SELECT RAISE(ABORT, 'omnivia: a released B2 dispatch window cannot newly expire')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_b2_run_dispatch_slot_releases AS released
        WHERE released.workspace_id = NEW.workspace_id
          AND released.workflow_run_id = NEW.workflow_run_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_deadline_expiries_update
BEFORE UPDATE ON omnivia_b2_run_deadline_expiries
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_deadline_expiries is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_deadline_expiries_delete
BEFORE DELETE ON omnivia_b2_run_deadline_expiries
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_deadline_expiries is append-only; DELETE is never permitted');
END;
