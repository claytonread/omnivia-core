-- Durable pre-dispatch clock, workspace slot, and attempt reservations for B2.
--
-- These rows are a fail-closed prerequisite, not B2 activation. The current Chat binding
-- remains observed-only and no production caller uses this seam. A first reservation starts
-- the B2 v1 five-minute execution window and occupies the workspace's one execution slot;
-- each provider-dispatch attempt consumes one of the policy's eight attempt positions.
--
-- A slot release is a separate append-only fact. This migration intentionally adds no
-- producer for one: local Run termination alone does not prove external provider/tool
-- exposure ended, so future wiring must reconcile that exposure before recording the only
-- accepted release reason.

CREATE TABLE IF NOT EXISTS omnivia_b2_run_dispatch_windows (
    workspace_id           TEXT    NOT NULL,
    workflow_run_id        TEXT    NOT NULL,
    generation_job_id      TEXT    NOT NULL,
    policy_digest          TEXT    NOT NULL,
    first_dispatch_at_us   INTEGER NOT NULL,
    deadline_at_us         INTEGER NOT NULL,
    schema_version         INTEGER NOT NULL,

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
    CHECK (typeof(first_dispatch_at_us) = 'integer' AND first_dispatch_at_us > 0),
    -- B2 v1's existing 300,000 ms bound, expressed in microseconds.
    CHECK (typeof(deadline_at_us) = 'integer'
           AND deadline_at_us = first_dispatch_at_us + 300000000),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, workflow_run_id)
        REFERENCES omnivia_runtime_runs (workspace_id, run_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_b2_run_dispatch_slot_releases (
    workspace_id           TEXT    NOT NULL,
    workflow_run_id        TEXT    NOT NULL,
    release_reason         TEXT    NOT NULL,
    released_at_us         INTEGER NOT NULL,
    schema_version         INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, workflow_run_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(workflow_run_id) = 'text'
           AND length(workflow_run_id) BETWEEN 1 AND 128
           AND instr(workflow_run_id, char(0)) = 0),
    CHECK (release_reason = 'exposure_reconciled'),
    CHECK (typeof(released_at_us) = 'integer' AND released_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, workflow_run_id)
        REFERENCES omnivia_b2_run_dispatch_windows (workspace_id, workflow_run_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_b2_run_dispatch_attempts (
    workspace_id           TEXT    NOT NULL,
    workflow_run_id        TEXT    NOT NULL,
    generation_job_id      TEXT    NOT NULL,
    generation_attempt_id  TEXT    NOT NULL,
    dispatch_ordinal       INTEGER NOT NULL,
    reserved_at_us         INTEGER NOT NULL,
    schema_version         INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, generation_attempt_id),
    UNIQUE (workspace_id, workflow_run_id, dispatch_ordinal),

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
    CHECK (typeof(generation_attempt_id) = 'text'
           AND length(generation_attempt_id) BETWEEN 1 AND 128
           AND instr(generation_attempt_id, char(0)) = 0),
    -- B2 v1's existing attempt bound; the trigger below also requires contiguous ordinals.
    CHECK (typeof(dispatch_ordinal) = 'integer' AND dispatch_ordinal BETWEEN 1 AND 8),
    CHECK (typeof(reserved_at_us) = 'integer' AND reserved_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, workflow_run_id)
        REFERENCES omnivia_b2_run_dispatch_windows (workspace_id, workflow_run_id),
    FOREIGN KEY (workspace_id, generation_job_id, generation_attempt_id)
        REFERENCES omnivia_chat_generation_attempts
            (workspace_id, generation_job_id, generation_attempt_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_windows_insert
BEFORE INSERT ON omnivia_b2_run_dispatch_windows
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_b2_run_dispatch_windows')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: a B2 dispatch window must name its exact Workflow Run job')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_runs
        WHERE workspace_id = NEW.workspace_id
          AND run_id = NEW.workflow_run_id
          AND job_id = NEW.generation_job_id);
    SELECT RAISE(ABORT, 'omnivia: the B2 workspace execution slot is occupied')
    WHERE EXISTS (
        SELECT 1
        FROM omnivia_b2_run_dispatch_windows AS active
        LEFT JOIN omnivia_b2_run_dispatch_slot_releases AS released
          ON released.workspace_id = active.workspace_id
         AND released.workflow_run_id = active.workflow_run_id
        WHERE active.workspace_id = NEW.workspace_id
          AND released.workflow_run_id IS NULL);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_windows_update
BEFORE UPDATE ON omnivia_b2_run_dispatch_windows
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_dispatch_windows is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_windows_delete
BEFORE DELETE ON omnivia_b2_run_dispatch_windows
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_dispatch_windows is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_attempts_insert
BEFORE INSERT ON omnivia_b2_run_dispatch_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_b2_run_dispatch_attempts')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: a B2 dispatch attempt must already link to its Workflow Run')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_chat_turn_run_links
        WHERE workspace_id = NEW.workspace_id
          AND run_id = NEW.workflow_run_id
          AND generation_job_id = NEW.generation_job_id
          AND generation_attempt_id = NEW.generation_attempt_id);
    SELECT RAISE(ABORT, 'omnivia: B2 dispatch attempt ordinals must be contiguous')
    WHERE NEW.dispatch_ordinal IS NOT (
        SELECT COUNT(*) + 1 FROM omnivia_b2_run_dispatch_attempts
        WHERE workspace_id = NEW.workspace_id
          AND workflow_run_id = NEW.workflow_run_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_attempts_update
BEFORE UPDATE ON omnivia_b2_run_dispatch_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_dispatch_attempts is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_attempts_delete
BEFORE DELETE ON omnivia_b2_run_dispatch_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_dispatch_attempts is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_slot_releases_insert
BEFORE INSERT ON omnivia_b2_run_dispatch_slot_releases
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_b2_run_dispatch_slot_releases')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: a B2 slot cannot be released before its first dispatch')
    WHERE NEW.released_at_us < (
        SELECT first_dispatch_at_us FROM omnivia_b2_run_dispatch_windows
        WHERE workspace_id = NEW.workspace_id
          AND workflow_run_id = NEW.workflow_run_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_slot_releases_update
BEFORE UPDATE ON omnivia_b2_run_dispatch_slot_releases
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_dispatch_slot_releases is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_run_dispatch_slot_releases_delete
BEFORE DELETE ON omnivia_b2_run_dispatch_slot_releases
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_run_dispatch_slot_releases is append-only; DELETE is never permitted');
END;
