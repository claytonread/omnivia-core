-- One immutable delegation handoff after a child Agent Run has been admitted.
--
-- The row records only the facts the delegating owner can state: the parent Chat
-- Workflow Run and Generation Job, the admitted child Agent Run, the reason for the
-- delegation, and at most sixteen display-safe carried-context labels. Mailbox payloads
-- are deliberately not reused: they are routing content, not a reviewed handoff record.

CREATE TABLE IF NOT EXISTS omnivia_chat_agent_handoffs (
    workspace_id                 TEXT    NOT NULL,
    conversation_id              TEXT    NOT NULL,
    parent_run_id                TEXT    NOT NULL,
    parent_generation_job_id     TEXT    NOT NULL,
    child_agent_run_id           TEXT    NOT NULL,
    reason                       TEXT    NOT NULL,
    carried_context_labels_json  TEXT    NOT NULL,
    settled_at_us                INTEGER NOT NULL,
    schema_version               INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, child_agent_run_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(conversation_id) = 'text' AND length(conversation_id) BETWEEN 1 AND 128
           AND conversation_id GLOB '[A-Za-z0-9]*'
           AND conversation_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(conversation_id, char(0)) = 0),
    CHECK (typeof(parent_run_id) = 'text' AND length(parent_run_id) BETWEEN 1 AND 128
           AND parent_run_id GLOB '[A-Za-z0-9]*'
           AND parent_run_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(parent_run_id, char(0)) = 0),
    CHECK (typeof(parent_generation_job_id) = 'text'
           AND length(parent_generation_job_id) BETWEEN 1 AND 128
           AND parent_generation_job_id GLOB '[A-Za-z0-9]*'
           AND parent_generation_job_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(parent_generation_job_id, char(0)) = 0),
    CHECK (typeof(child_agent_run_id) = 'text'
           AND length(child_agent_run_id) BETWEEN 1 AND 128
           AND child_agent_run_id GLOB '[A-Za-z0-9]*'
           AND child_agent_run_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(child_agent_run_id, char(0)) = 0),
    CHECK (typeof(reason) = 'text' AND length(reason) BETWEEN 1 AND 4096),
    CHECK (json_valid(carried_context_labels_json)
           AND json_type(carried_context_labels_json) = 'array'
           AND json_array_length(carried_context_labels_json) BETWEEN 0 AND 16),
    CHECK (typeof(settled_at_us) = 'integer' AND settled_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, child_agent_run_id)
        REFERENCES omnivia_chat_agent_runs (workspace_id, agent_run_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS omnivia_idx_chat_agent_handoffs_conversation
    ON omnivia_chat_agent_handoffs
        (workspace_id, conversation_id, settled_at_us, child_agent_run_id);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_agent_handoffs_insert
BEFORE INSERT ON omnivia_chat_agent_handoffs
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_agent_handoffs')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: an Agent Run has one immutable handoff')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_chat_agent_handoffs
        WHERE workspace_id = NEW.workspace_id
          AND child_agent_run_id = NEW.child_agent_run_id);
    SELECT RAISE(ABORT, 'omnivia: a handoff child must be admitted under its stated parent job')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_chat_agent_runs
        WHERE workspace_id = NEW.workspace_id
          AND conversation_id = NEW.conversation_id
          AND agent_run_id = NEW.child_agent_run_id
          AND parent_generation_job_id = NEW.parent_generation_job_id);
    SELECT RAISE(ABORT, 'omnivia: a handoff parent must be the Chat Workflow Run for its stated job')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_runs
        WHERE workspace_id = NEW.workspace_id
          AND run_id = NEW.parent_run_id
          AND job_id = NEW.parent_generation_job_id
          AND definition_kind = 'workflow'
          AND definition_id = 'chat.turn');
    SELECT RAISE(ABORT, 'omnivia: handoff labels are non-empty bounded text')
    WHERE EXISTS (
        SELECT 1 FROM json_each(NEW.carried_context_labels_json)
        WHERE type <> 'text' OR length(value) NOT BETWEEN 1 AND 1024);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_agent_handoffs_update
BEFORE UPDATE ON omnivia_chat_agent_handoffs
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_agent_handoffs is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_agent_handoffs_delete
BEFORE DELETE ON omnivia_chat_agent_handoffs
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_agent_handoffs is append-only; DELETE is never permitted');
END;
