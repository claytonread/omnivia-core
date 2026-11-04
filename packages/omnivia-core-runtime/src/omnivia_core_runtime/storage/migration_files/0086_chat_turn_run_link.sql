-- Every attempt and turn of one admitted execution links to its one Workflow Run (B2 D2).
--
-- The resolution states the invariant: "Every attempt/turn pair in a new admitted execution
-- links to the same Workflow Run." A retry or a continuation does not create a Run; it
-- continues the one the submission was admitted under. This table is that link, and it is
-- append-only for the same reason the admission rows are: a link is a fact about what ran,
-- not a field somebody updates later.
--
-- One row per (run, attempt): an attempt belongs to exactly one Run, so a second link for
-- the same attempt is a conflict rather than an amendment. `turn_id` is nullable because an
-- attempt that never reached a provider has no turn (7805cbdb), and inventing one to fill
-- the column is exactly what the resolution forbids.

CREATE TABLE IF NOT EXISTS omnivia_chat_turn_run_links (
    workspace_id             TEXT    NOT NULL,
    run_id                   TEXT    NOT NULL,
    generation_job_id        TEXT    NOT NULL,
    generation_attempt_id    TEXT    NOT NULL,
    turn_id                  TEXT,
    linked_at_us             INTEGER NOT NULL,
    schema_version           INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, generation_attempt_id),
    UNIQUE (workspace_id, run_id, generation_attempt_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(run_id) = 'text' AND length(run_id) BETWEEN 1 AND 128
           AND instr(run_id, char(0)) = 0),
    CHECK (typeof(generation_job_id) = 'text' AND length(generation_job_id) BETWEEN 1 AND 128
           AND instr(generation_job_id, char(0)) = 0),
    CHECK (typeof(generation_attempt_id) = 'text' AND length(generation_attempt_id) BETWEEN 1 AND 128
           AND instr(generation_attempt_id, char(0)) = 0),
    CHECK (turn_id IS NULL OR (typeof(turn_id) = 'text' AND length(turn_id) BETWEEN 1 AND 128)),
    CHECK (typeof(linked_at_us) = 'integer' AND linked_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, generation_job_id, generation_attempt_id)
        REFERENCES omnivia_chat_generation_attempts
            (workspace_id, generation_job_id, generation_attempt_id)
);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_turn_run_links_insert
BEFORE INSERT ON omnivia_chat_turn_run_links
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_turn_run_links')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_turn_run_links_update
BEFORE UPDATE ON omnivia_chat_turn_run_links
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_turn_run_links is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_turn_run_links_delete
BEFORE DELETE ON omnivia_chat_turn_run_links
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_turn_run_links is append-only; DELETE is never permitted');
END;
