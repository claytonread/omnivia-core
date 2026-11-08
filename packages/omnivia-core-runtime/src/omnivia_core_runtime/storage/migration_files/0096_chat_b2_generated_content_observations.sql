-- Durable B2 generated-content accounting at the local persistence boundary.
--
-- A row records the bytes observed for one stable producer event, whether those bytes were
-- admitted, the Run's cumulative admitted total after the decision, and any upstream
-- overshoot. It never stores the raw generated content. Text chunks and tool arguments keep
-- their existing canonical homes when admitted; a refused observation records only digest
-- and counts, so excess raw content has no path into this ledger.
--
-- This migration does not activate B2. Rows can exist only for an attempt already reserved
-- by migration 0095, and the service hooks remain dormant for ordinary observed-only Chat.

CREATE TABLE IF NOT EXISTS omnivia_b2_generated_content_observations (
    workspace_id             TEXT    NOT NULL,
    source_id                TEXT    NOT NULL,
    workflow_run_id          TEXT    NOT NULL,
    content_ordinal          INTEGER NOT NULL,
    generation_job_id        TEXT    NOT NULL,
    generation_attempt_id    TEXT    NOT NULL,
    content_kind             TEXT    NOT NULL,
    content_digest           TEXT    NOT NULL,
    observed_bytes           INTEGER NOT NULL,
    admitted_bytes           INTEGER NOT NULL,
    admitted_total_bytes     INTEGER NOT NULL,
    overshoot_bytes          INTEGER NOT NULL,
    outcome                  TEXT    NOT NULL,
    observed_at_us           INTEGER NOT NULL,
    schema_version           INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, source_id),
    UNIQUE (workspace_id, workflow_run_id, content_ordinal),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(source_id) = 'text' AND length(source_id) = 71
           AND source_id GLOB 'sha256:[0-9a-f]*'
           AND source_id NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(workflow_run_id) = 'text'
           AND length(workflow_run_id) BETWEEN 1 AND 128
           AND instr(workflow_run_id, char(0)) = 0),
    CHECK (typeof(content_ordinal) = 'integer' AND content_ordinal > 0),
    CHECK (typeof(generation_job_id) = 'text'
           AND length(generation_job_id) BETWEEN 1 AND 128
           AND instr(generation_job_id, char(0)) = 0),
    CHECK (typeof(generation_attempt_id) = 'text'
           AND length(generation_attempt_id) BETWEEN 1 AND 128
           AND instr(generation_attempt_id, char(0)) = 0),
    CHECK (content_kind IN ('text_delta', 'tool_arguments')),
    CHECK (typeof(content_digest) = 'text' AND length(content_digest) = 71
           AND content_digest GLOB 'sha256:[0-9a-f]*'
           AND content_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(observed_bytes) = 'integer' AND observed_bytes > 0),
    CHECK (typeof(admitted_bytes) = 'integer'
           AND admitted_bytes BETWEEN 0 AND 262144),
    CHECK (typeof(admitted_total_bytes) = 'integer'
           AND admitted_total_bytes BETWEEN 0 AND 262144),
    CHECK (typeof(overshoot_bytes) = 'integer' AND overshoot_bytes >= 0),
    CHECK (outcome IN ('admitted', 'limit_refused')),
    CHECK ((outcome = 'admitted'
            AND admitted_bytes = observed_bytes
            AND overshoot_bytes = 0)
           OR (outcome = 'limit_refused'
               AND admitted_bytes = 0
               AND overshoot_bytes > 0)),
    CHECK (typeof(observed_at_us) = 'integer' AND observed_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, workflow_run_id)
        REFERENCES omnivia_b2_run_dispatch_windows (workspace_id, workflow_run_id),
    FOREIGN KEY (workspace_id, generation_attempt_id)
        REFERENCES omnivia_b2_run_dispatch_attempts (workspace_id, generation_attempt_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS omnivia_idx_b2_generated_content_run
    ON omnivia_b2_generated_content_observations
        (workspace_id, workflow_run_id, content_ordinal);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_generated_content_observations_insert
BEFORE INSERT ON omnivia_b2_generated_content_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_b2_generated_content_observations')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: B2 generated content must name its exact reserved attempt')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_b2_run_dispatch_attempts
        WHERE workspace_id = NEW.workspace_id
          AND workflow_run_id = NEW.workflow_run_id
          AND generation_job_id = NEW.generation_job_id
          AND generation_attempt_id = NEW.generation_attempt_id);
    SELECT RAISE(ABORT, 'omnivia: B2 generated-content ordinal is not contiguous')
    WHERE NEW.content_ordinal IS NOT (
        SELECT COUNT(*) + 1
        FROM omnivia_b2_generated_content_observations
        WHERE workspace_id = NEW.workspace_id
          AND workflow_run_id = NEW.workflow_run_id);
    SELECT RAISE(ABORT, 'omnivia: B2 generated-content admitted total is not contiguous')
    WHERE NEW.admitted_total_bytes IS NOT (
        SELECT COALESCE(SUM(admitted_bytes), 0) + NEW.admitted_bytes
        FROM omnivia_b2_generated_content_observations
        WHERE workspace_id = NEW.workspace_id
          AND workflow_run_id = NEW.workflow_run_id);
    SELECT RAISE(ABORT, 'omnivia: B2 generated-content overshoot is not exact')
    WHERE NEW.overshoot_bytes IS NOT MAX(
        (
            SELECT COALESCE(SUM(admitted_bytes), 0)
            FROM omnivia_b2_generated_content_observations
            WHERE workspace_id = NEW.workspace_id
              AND workflow_run_id = NEW.workflow_run_id
        ) + NEW.observed_bytes - 262144,
        0
    );
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_generated_content_observations_update
BEFORE UPDATE ON omnivia_b2_generated_content_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_generated_content_observations is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_generated_content_observations_delete
BEFORE DELETE ON omnivia_b2_generated_content_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_generated_content_observations is append-only; DELETE is never permitted');
END;
