-- The queue pauses after a failed answer and waits for Resume (migration 0081, R151.D3).
--
-- R151.D3: automatic queue advancement stops after a failed, policy-denied, stopped or uncertain
-- answer, the paused state survives a restart, and an explicit Resume -- never Retry -- lets the
-- next waiting row go. A queued row is dispatched only by a `SubmitMessage` drain naming it, so the
-- pause is enforced where Core admits a drain: a paused path refuses one. A plain send, Retry and
-- Stop are untouched.
--
-- `omnivia_chat_queue_pauses` holds one row per path (conversation and branch) and answer (the job
-- whose answer paused it), kept after Resume as history: a path is paused while any of its rows has
-- no `resumed_at_us`. The trigger writes the row in the very transaction that moves a job's status
-- projection to `failed` (policy denial included), `retryable` or `cancelled` (stopped), but only
-- while that branch has a waiting row -- one no `SubmitMessage` has dispatched yet -- so a failure
-- with nothing queued leaves later work alone; the same job failing again after a Resume pauses the
-- path again. Each new pause or re-pause takes the path's next `pause_sequence`, so "the latest pause"
-- never depends on a wall clock, and `ResumeQueue` must state the one its caller saw: a pause set
-- after that view -- a newer answer, or the same answer failing again -- is never lifted unseen.
-- An uncertain answer -- a job still `running` when the service starts, which nothing
-- else recovers -- is paused once by the service's startup recovery with cause `outcome_unknown`,
-- and never again for that job once resumed, so a restart cannot undo a Resume. `ResumeQueue`
-- stamps `resumed_at_us` on the path's open rows. Rows are never deleted.
-- Comments stay outside the trigger bodies because the migration runner splits SQL statements and
-- the schema fingerprint covers the stored trigger text.

CREATE TABLE IF NOT EXISTS omnivia_chat_queue_pauses (
    workspace_id            TEXT    NOT NULL,
    conversation_id         TEXT    NOT NULL,
    branch_id               TEXT    NOT NULL,
    generation_job_id       TEXT    NOT NULL,
    cause                   TEXT    NOT NULL,
    paused_at_us            INTEGER NOT NULL,
    resumed_at_us           INTEGER,
    pause_sequence          INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, conversation_id, branch_id, generation_job_id),
    UNIQUE (workspace_id, conversation_id, branch_id, pause_sequence),

    CHECK (cause IN ('failed', 'stopped', 'outcome_unknown')),
    CHECK (typeof(paused_at_us) = 'integer' AND paused_at_us >= 0),
    CHECK (resumed_at_us IS NULL
           OR (typeof(resumed_at_us) = 'integer' AND resumed_at_us >= paused_at_us)),
    CHECK (typeof(pause_sequence) = 'integer' AND pause_sequence >= 1),

    FOREIGN KEY (workspace_id, conversation_id, branch_id)
        REFERENCES omnivia_chat_message_branches (workspace_id, conversation_id, branch_id),
    FOREIGN KEY (workspace_id, conversation_id, generation_job_id)
        REFERENCES omnivia_chat_generation_jobs (workspace_id, conversation_id, generation_job_id)
);

CREATE INDEX IF NOT EXISTS omnivia_chat_queue_pauses_open
    ON omnivia_chat_queue_pauses (workspace_id, conversation_id, branch_id)
    WHERE resumed_at_us IS NULL;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_queue_pauses_insert
BEFORE INSERT ON omnivia_chat_queue_pauses
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_queue_pauses')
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
              AND l.lifecycle IN ('acquiring', 'held', 'draining'))
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_queue_pauses_update
BEFORE UPDATE ON omnivia_chat_queue_pauses
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded UPDATE on omnivia_chat_queue_pauses')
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
              AND l.lifecycle IN ('acquiring', 'held', 'draining'));
    SELECT RAISE(ABORT, 'omnivia: a queue pause keeps its path and its answer')
    WHERE NEW.workspace_id <> OLD.workspace_id
       OR NEW.conversation_id <> OLD.conversation_id
       OR NEW.branch_id <> OLD.branch_id
       OR NEW.generation_job_id <> OLD.generation_job_id;
    SELECT RAISE(ABORT, 'omnivia: a queue pause sequence never goes back')
    WHERE NEW.pause_sequence < OLD.pause_sequence;
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_queue_pauses_delete
BEFORE DELETE ON omnivia_chat_queue_pauses
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_queue_pauses forbids DELETE');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_chat_queue_pause_after_answer
AFTER UPDATE OF state ON omnivia_chat_generation_job_status_projection
WHEN NEW.state IN ('failed', 'retryable', 'cancelled') AND NEW.state IS NOT OLD.state
BEGIN
    INSERT INTO omnivia_chat_queue_pauses (
        workspace_id, conversation_id, branch_id, generation_job_id, cause, paused_at_us,
        pause_sequence)
    SELECT j.workspace_id, j.conversation_id, j.branch_id, j.generation_job_id,
           CASE NEW.state WHEN 'cancelled' THEN 'stopped' ELSE 'failed' END,
           NEW.updated_at_us,
           (SELECT COALESCE(MAX(p.pause_sequence), 0) + 1 FROM omnivia_chat_queue_pauses p
            WHERE p.workspace_id = j.workspace_id
              AND p.conversation_id = j.conversation_id
              AND p.branch_id = j.branch_id)
    FROM omnivia_chat_generation_jobs j
    WHERE j.workspace_id = NEW.workspace_id
      AND j.generation_job_id = NEW.generation_job_id
      AND EXISTS (
            SELECT 1 FROM omnivia_chat_queued_submissions q
            WHERE q.workspace_id = j.workspace_id
              AND q.conversation_id = j.conversation_id
              AND q.branch_id = j.branch_id
              AND q.state = 'queued'
              AND NOT EXISTS (
                    SELECT 1 FROM omnivia_chat_generation_jobs g
                    WHERE g.workspace_id = q.workspace_id
                      AND g.conversation_id = q.conversation_id
                      AND g.branch_id = q.branch_id
                      AND g.idempotency_key = q.idempotency_key))
    ON CONFLICT (workspace_id, conversation_id, branch_id, generation_job_id) DO UPDATE SET
        cause = excluded.cause,
        paused_at_us = excluded.paused_at_us,
        resumed_at_us = NULL,
        pause_sequence = excluded.pause_sequence;
END;
