-- Predecessor attempts and turns settle as `continued` (migration 0084, B2 D5).
--
-- A Direction taken in at an iteration boundary closes the attempt that reached the
-- boundary and stages a successor under the same job. Nothing recorded that the
-- predecessor had ended: 0029 and 0032 admit only `running`, `waiting` and the three
-- generation outcomes, so a continued attempt -- and the turn 7805cbdb opens for it --
-- kept saying `running` for ever while the generation moved on to work that was really
-- happening. The owner's 4 November resolution selects a terminal `continued` for that
-- fact: this attempt ended at a durable boundary that continues the same logical work in
-- an identified successor attempt.
--
-- It is NOT success. The Run stays active until its own completion, and `succeeded`
-- here would report finished work that had not finished. Both tables are rebuilt because
-- SQLite cannot alter a CHECK in place: 0029's exact definition and 0032's, every column,
-- every other CHECK, every reference and every guard carried over unaltered, with each
-- table's state vocabulary widened by one word. 0083's one-way settlement guard is
-- recreated with `continued` admitted from `running` and nothing else relaxed.
--
-- The rebuild needs enforcement off, which `apply_pending_migrations` provides for the
-- migration window and closes with its own `foreign_key_check` before the ledger row:
-- `DROP TABLE` on a referenced parent is an FK violation that cannot be deferred across
-- the rebuild, and `PRAGMA foreign_keys` is a no-op inside a transaction.
--
-- Two triggers on OTHER tables name these tables in their bodies, and SQLite re-resolves
-- every trigger body when a table it names is dropped -- so they are lifted first and
-- restored verbatim last. Measured against the schema at 0083, there are exactly two.
--
-- Historical repair. A predecessor is settled only where an `omnivia_chat_generation_continuations` row names it as the
-- prior attempt, because that row is the durable boundary fact and carries the boundary
-- time; the attempt and any open turn end at it. `running` rows with no such evidence
-- stay `running` -- they are unresolved history, not something to backfill with repair
-- time -- and no turn is fabricated for an attempt that never had one. Every terminal
-- row is untouched, and no `running` row is given an end it cannot evidence.
--
-- Comments stay outside trigger bodies because the migration runner splits SQL statements
-- and the schema fingerprint covers the stored trigger text.

-- 0. Lift the two triggers that name these tables from other tables.

DROP TRIGGER IF EXISTS omnivia_guard_chat_directions_update;

DROP TRIGGER IF EXISTS omnivia_guard_chat_generation_continuations_insert;

-- 1. Generation attempts, rebuilt with `continued` admitted.

CREATE TABLE omnivia_chat_generation_attempts_0084 (
    workspace_id             TEXT    NOT NULL,
    conversation_id          TEXT    NOT NULL,
    generation_job_id        TEXT    NOT NULL,
    generation_attempt_id    TEXT    NOT NULL,
    attempt_number           INTEGER NOT NULL,
    retry_of_attempt_id      TEXT,
    state                    TEXT    NOT NULL,
    provider_invocation_id   TEXT,
    schema_version           INTEGER NOT NULL,
    started_at_us            INTEGER NOT NULL,
    ended_at_us              INTEGER,

    PRIMARY KEY (workspace_id, generation_attempt_id),
    UNIQUE (workspace_id, generation_job_id, attempt_number),
    UNIQUE (workspace_id, generation_job_id, generation_attempt_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(conversation_id) = 'text'
           AND length(conversation_id) BETWEEN 1 AND 128
           AND conversation_id GLOB '[A-Za-z0-9]*'
           AND conversation_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(conversation_id, char(0)) = 0),
    CHECK (typeof(generation_job_id) = 'text'
           AND length(generation_job_id) BETWEEN 1 AND 128
           AND generation_job_id GLOB '[A-Za-z0-9]*'
           AND generation_job_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(generation_job_id, char(0)) = 0),
    CHECK (typeof(generation_attempt_id) = 'text'
           AND length(generation_attempt_id) BETWEEN 1 AND 128
           AND generation_attempt_id GLOB '[A-Za-z0-9]*'
           AND generation_attempt_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(generation_attempt_id, char(0)) = 0),
    CHECK (typeof(attempt_number) = 'integer'
           AND attempt_number BETWEEN 1 AND 1000),
    CHECK (retry_of_attempt_id IS NULL OR (typeof(retry_of_attempt_id) = 'text'
           AND length(retry_of_attempt_id) BETWEEN 1 AND 128
           AND retry_of_attempt_id GLOB '[A-Za-z0-9]*'
           AND retry_of_attempt_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(retry_of_attempt_id, char(0)) = 0)),
    CHECK ((attempt_number = 1 AND retry_of_attempt_id IS NULL)
           OR (attempt_number > 1 AND retry_of_attempt_id IS NOT NULL)),
    CHECK (state IN ('running', 'succeeded', 'failed', 'cancelled', 'continued')),
    CHECK (provider_invocation_id IS NULL
           OR (typeof(provider_invocation_id) = 'text'
               AND length(provider_invocation_id) BETWEEN 1 AND 128
               AND provider_invocation_id GLOB '[A-Za-z0-9]*'
               AND provider_invocation_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(provider_invocation_id, char(0)) = 0)),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),
    CHECK (typeof(started_at_us) = 'integer' AND started_at_us > 0),
    CHECK (ended_at_us IS NULL OR (typeof(ended_at_us) = 'integer'
           AND ended_at_us >= started_at_us)),
    CHECK ((state = 'running' AND ended_at_us IS NULL)
           OR (state <> 'running' AND ended_at_us IS NOT NULL)),

    FOREIGN KEY (workspace_id, conversation_id, generation_job_id)
        REFERENCES omnivia_chat_generation_jobs
            (workspace_id, conversation_id, generation_job_id),
    FOREIGN KEY (workspace_id, generation_job_id, retry_of_attempt_id)
        REFERENCES omnivia_chat_generation_attempts
            (workspace_id, generation_job_id, generation_attempt_id),
    FOREIGN KEY (workspace_id, provider_invocation_id)
        REFERENCES omnivia_provider_invocations (workspace_id, invocation_id)
) WITHOUT ROWID;

INSERT INTO omnivia_chat_generation_attempts_0084 (workspace_id, conversation_id, generation_job_id, generation_attempt_id, attempt_number, retry_of_attempt_id, state, provider_invocation_id, schema_version, started_at_us, ended_at_us)
SELECT workspace_id, conversation_id, generation_job_id, generation_attempt_id, attempt_number, retry_of_attempt_id, state, provider_invocation_id, schema_version, started_at_us, ended_at_us FROM omnivia_chat_generation_attempts;

DROP TABLE omnivia_chat_generation_attempts;

ALTER TABLE omnivia_chat_generation_attempts_0084 RENAME TO omnivia_chat_generation_attempts;

-- 2. Historical repair: only the attempts a durable continuation names, at its own time.

UPDATE omnivia_chat_generation_attempts
SET state = 'continued',
    ended_at_us = (
        SELECT c.created_at_us FROM omnivia_chat_generation_continuations c
        WHERE c.workspace_id = omnivia_chat_generation_attempts.workspace_id
          AND c.generation_job_id = omnivia_chat_generation_attempts.generation_job_id
          AND c.prior_attempt_id = omnivia_chat_generation_attempts.generation_attempt_id
        ORDER BY c.created_at_us ASC, c.continuation_id ASC
        LIMIT 1
    )
WHERE state = 'running'
  AND EXISTS (
        SELECT 1 FROM omnivia_chat_generation_continuations c
        WHERE c.workspace_id = omnivia_chat_generation_attempts.workspace_id
          AND c.generation_job_id = omnivia_chat_generation_attempts.generation_job_id
          AND c.prior_attempt_id = omnivia_chat_generation_attempts.generation_attempt_id);

-- 3. The attempts guards: 0029's INSERT and DELETE verbatim, 0083's UPDATE widened.

CREATE TRIGGER omnivia_guard_chat_generation_attempts_insert
BEFORE INSERT ON omnivia_chat_generation_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_generation_attempts')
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
    SELECT RAISE(ABORT, 'omnivia: generation attempts must be contiguous from one')
    WHERE NEW.attempt_number IS NOT (
        SELECT COALESCE(MAX(attempt_number), 0) + 1
        FROM omnivia_chat_generation_attempts
        WHERE workspace_id = NEW.workspace_id
          AND generation_job_id = NEW.generation_job_id);
    SELECT RAISE(ABORT, 'omnivia: generation attempt cannot start before its job')
    WHERE NEW.started_at_us < (
        SELECT created_at_us FROM omnivia_chat_generation_jobs
        WHERE workspace_id = NEW.workspace_id
          AND generation_job_id = NEW.generation_job_id);
    SELECT RAISE(ABORT, 'omnivia: generation attempt provider invocation must name the same job and attempt')
    WHERE NEW.provider_invocation_id IS NOT NULL
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_provider_invocations
        WHERE workspace_id = NEW.workspace_id
          AND invocation_id = NEW.provider_invocation_id
          AND conversation_id = NEW.conversation_id
          AND job_id = NEW.generation_job_id
          AND generation_attempt_id = NEW.generation_attempt_id);
END;

CREATE TRIGGER omnivia_guard_chat_generation_attempts_update
BEFORE UPDATE ON omnivia_chat_generation_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded UPDATE on omnivia_chat_generation_attempts')
    WHERE omnivia_service_writer() IS NOT 1;
    SELECT RAISE(ABORT, 'omnivia: generation attempt identity is immutable')
    WHERE NEW.workspace_id <> OLD.workspace_id
       OR NEW.conversation_id <> OLD.conversation_id
       OR NEW.generation_job_id <> OLD.generation_job_id
       OR NEW.generation_attempt_id <> OLD.generation_attempt_id
       OR NEW.attempt_number <> OLD.attempt_number
       OR NEW.retry_of_attempt_id IS NOT OLD.retry_of_attempt_id
       OR NEW.provider_invocation_id IS NOT OLD.provider_invocation_id
       OR NEW.schema_version <> OLD.schema_version
       OR NEW.started_at_us <> OLD.started_at_us;
    SELECT RAISE(ABORT, 'omnivia: a generation attempt settles once, from running')
    WHERE NOT (OLD.state = 'running'
               AND NEW.state IN ('succeeded', 'failed', 'cancelled', 'continued'));
END;

CREATE TRIGGER omnivia_guard_chat_generation_attempts_delete
BEFORE DELETE ON omnivia_chat_generation_attempts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_generation_attempts forbids DELETE');
END;

-- 4. Turns, rebuilt with `continued` admitted and an end required, as for every terminal state.

CREATE TABLE omnivia_chat_turns_0084 (
    workspace_id              TEXT    NOT NULL,
    conversation_id           TEXT    NOT NULL,
    branch_id                 TEXT    NOT NULL,
    generation_job_id         TEXT    NOT NULL,
    generation_attempt_id     TEXT    NOT NULL,
    turn_id                   TEXT    NOT NULL,
    state                     TEXT    NOT NULL,
    current_step_id           TEXT,
    version                   INTEGER NOT NULL,
    schema_version            INTEGER NOT NULL,
    created_at_us             INTEGER NOT NULL,
    updated_at_us             INTEGER NOT NULL,
    finished_at_us            INTEGER,

    PRIMARY KEY (workspace_id, turn_id),
    UNIQUE (workspace_id, generation_job_id, generation_attempt_id),
    UNIQUE (workspace_id, conversation_id, turn_id),

    CHECK (state IN ('running', 'waiting', 'succeeded', 'failed', 'cancelled', 'continued')),
    CHECK (typeof(version) = 'integer' AND version >= 1),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),
    CHECK (typeof(created_at_us) = 'integer' AND created_at_us > 0),
    CHECK (typeof(updated_at_us) = 'integer' AND updated_at_us >= created_at_us),
    CHECK (finished_at_us IS NULL OR (typeof(finished_at_us) = 'integer'
           AND finished_at_us >= updated_at_us)),
    CHECK ((state IN ('succeeded', 'failed', 'cancelled', 'continued')
            AND finished_at_us IS NOT NULL)
           OR (state NOT IN ('succeeded', 'failed', 'cancelled', 'continued')
               AND finished_at_us IS NULL)),

    FOREIGN KEY (workspace_id, conversation_id)
        REFERENCES omnivia_chat_conversations (workspace_id, conversation_id),
    FOREIGN KEY (workspace_id, branch_id)
        REFERENCES omnivia_chat_message_branches (workspace_id, branch_id),
    FOREIGN KEY (workspace_id, generation_job_id)
        REFERENCES omnivia_chat_generation_jobs (workspace_id, generation_job_id),
    FOREIGN KEY (workspace_id, generation_job_id, generation_attempt_id)
        REFERENCES omnivia_chat_generation_attempts
            (workspace_id, generation_job_id, generation_attempt_id)
) WITHOUT ROWID;

INSERT INTO omnivia_chat_turns_0084 (workspace_id, conversation_id, branch_id, generation_job_id, generation_attempt_id, turn_id, state, current_step_id, version, schema_version, created_at_us, updated_at_us, finished_at_us)
SELECT workspace_id, conversation_id, branch_id, generation_job_id, generation_attempt_id, turn_id, state, current_step_id, version, schema_version, created_at_us, updated_at_us, finished_at_us FROM omnivia_chat_turns;

DROP TABLE omnivia_chat_turns;

ALTER TABLE omnivia_chat_turns_0084 RENAME TO omnivia_chat_turns;

-- 5. The turns of the repaired attempts end at the same boundary, floored at the turn's
--    own creation so a turn opened after the boundary still records an ordered interval.

UPDATE omnivia_chat_turns
SET state = 'continued',
    updated_at_us = MAX((
        SELECT c.created_at_us FROM omnivia_chat_generation_continuations c
        WHERE c.workspace_id = omnivia_chat_turns.workspace_id
          AND c.generation_job_id = omnivia_chat_turns.generation_job_id
          AND c.prior_attempt_id = omnivia_chat_turns.generation_attempt_id
        ORDER BY c.created_at_us ASC, c.continuation_id ASC
        LIMIT 1), omnivia_chat_turns.created_at_us),
    finished_at_us = MAX((
        SELECT c.created_at_us FROM omnivia_chat_generation_continuations c
        WHERE c.workspace_id = omnivia_chat_turns.workspace_id
          AND c.generation_job_id = omnivia_chat_turns.generation_job_id
          AND c.prior_attempt_id = omnivia_chat_turns.generation_attempt_id
        ORDER BY c.created_at_us ASC, c.continuation_id ASC
        LIMIT 1), omnivia_chat_turns.created_at_us)
WHERE state IN ('running', 'waiting')
  AND EXISTS (
        SELECT 1 FROM omnivia_chat_generation_continuations c
        WHERE c.workspace_id = omnivia_chat_turns.workspace_id
          AND c.generation_job_id = omnivia_chat_turns.generation_job_id
          AND c.prior_attempt_id = omnivia_chat_turns.generation_attempt_id);

-- 6. The turn's index and guards, 0032's text with `continued` admitted.

CREATE INDEX omnivia_idx_chat_turns_conversation
    ON omnivia_chat_turns (workspace_id, conversation_id, created_at_us, turn_id);

CREATE TRIGGER omnivia_guard_chat_turns_insert
BEFORE INSERT ON omnivia_chat_turns
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_turns')
    WHERE omnivia_service_writer() IS NOT 1;
END;

CREATE TRIGGER omnivia_guard_chat_turns_update
BEFORE UPDATE ON omnivia_chat_turns
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded UPDATE on omnivia_chat_turns')
    WHERE omnivia_service_writer() IS NOT 1;
    SELECT RAISE(ABORT, 'omnivia: chat turn identity is immutable')
    WHERE NEW.workspace_id <> OLD.workspace_id
       OR NEW.conversation_id <> OLD.conversation_id
       OR NEW.branch_id <> OLD.branch_id
       OR NEW.generation_job_id <> OLD.generation_job_id
       OR NEW.generation_attempt_id <> OLD.generation_attempt_id
       OR NEW.turn_id <> OLD.turn_id
       OR NEW.schema_version <> OLD.schema_version
       OR NEW.created_at_us <> OLD.created_at_us;
    SELECT RAISE(ABORT, 'omnivia: chat turn version must advance by one')
    WHERE NEW.version <> OLD.version + 1;
    SELECT RAISE(ABORT, 'omnivia: chat turn transition is invalid')
    WHERE NOT ((OLD.state = 'running'
                AND NEW.state IN ('running', 'waiting', 'succeeded', 'failed', 'cancelled', 'continued'))
            OR (OLD.state = 'waiting'
                AND NEW.state IN ('waiting', 'running', 'succeeded', 'failed', 'cancelled'))
            OR (OLD.state IN ('succeeded', 'failed', 'cancelled', 'continued')
                AND NEW.state = OLD.state));
END;

CREATE TRIGGER omnivia_guard_chat_turns_delete
BEFORE DELETE ON omnivia_chat_turns
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_turns forbids DELETE');
END;

-- 7. The lifted triggers, restored verbatim.

CREATE TRIGGER omnivia_guard_chat_directions_update
BEFORE UPDATE ON omnivia_chat_directions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded UPDATE on omnivia_chat_directions')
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
    SELECT RAISE(ABORT, 'omnivia: direction identity, scope, content and requested boundary are immutable')
    WHERE NEW.workspace_id IS NOT OLD.workspace_id
       OR NEW.conversation_id IS NOT OLD.conversation_id
       OR NEW.branch_id IS NOT OLD.branch_id
       OR NEW.generation_job_id IS NOT OLD.generation_job_id
       OR NEW.target_attempt_id IS NOT OLD.target_attempt_id
       OR NEW.direction_id IS NOT OLD.direction_id
       OR NEW.direction_sequence IS NOT OLD.direction_sequence
       OR NEW.actor_id IS NOT OLD.actor_id
       OR NEW.content_json IS NOT OLD.content_json
       OR NEW.content_digest IS NOT OLD.content_digest
       OR NEW.requested_boundary IS NOT OLD.requested_boundary
       OR NEW.supersedes_direction_id IS NOT OLD.supersedes_direction_id
       OR NEW.schema_version IS NOT OLD.schema_version
       OR NEW.created_at_us IS NOT OLD.created_at_us;
    SELECT RAISE(ABORT, 'omnivia: a terminal direction is immutable')
    WHERE OLD.state <> 'pending';
    SELECT RAISE(ABORT, 'omnivia: direction transition is invalid')
    WHERE NEW.state NOT IN ('applied', 'superseded', 'rejected', 'cancelled');
    SELECT RAISE(ABORT, 'omnivia: direction version must advance by exactly one')
    WHERE NEW.version IS NOT OLD.version + 1;
    SELECT RAISE(ABORT, 'omnivia: direction update time cannot move backwards')
    WHERE NEW.updated_at_us < OLD.updated_at_us;
    SELECT RAISE(ABORT, 'omnivia: an applying attempt must directly follow and retry the targeted attempt on the applied provider invocation')
    WHERE NEW.state = 'applied' AND NOT EXISTS (
        SELECT 1
        FROM omnivia_chat_generation_attempts a
        JOIN omnivia_chat_generation_attempts t
          ON t.workspace_id = a.workspace_id
         AND t.generation_job_id = a.generation_job_id
        WHERE a.workspace_id = NEW.workspace_id
          AND a.conversation_id = NEW.conversation_id
          AND a.generation_job_id = NEW.generation_job_id
          AND a.generation_attempt_id = NEW.applied_attempt_id
          AND a.provider_invocation_id = NEW.applied_provider_invocation_id
          AND a.retry_of_attempt_id = NEW.target_attempt_id
          AND t.generation_attempt_id = NEW.target_attempt_id
          AND a.attempt_number = t.attempt_number + 1);
    SELECT RAISE(ABORT, 'omnivia: a direction applies only while the job status projection is running on its target attempt')
    WHERE NEW.state = 'applied' AND NOT EXISTS (
        SELECT 1 FROM omnivia_chat_generation_job_status_projection p
        WHERE p.workspace_id = NEW.workspace_id
          AND p.conversation_id = NEW.conversation_id
          AND p.generation_job_id = NEW.generation_job_id
          AND p.state = 'running'
          AND p.current_attempt_id = NEW.target_attempt_id);
    SELECT RAISE(ABORT, 'omnivia: a direction applies only to the committed request manifest that binds it')
    WHERE NEW.state = 'applied' AND NOT EXISTS (
        SELECT 1 FROM omnivia_chat_request_manifests m
        WHERE m.workspace_id = NEW.workspace_id
          AND m.conversation_id = NEW.conversation_id
          AND m.branch_id = NEW.branch_id
          AND m.generation_job_id = NEW.generation_job_id
          AND m.generation_attempt_id = NEW.applied_attempt_id
          AND m.provider_invocation_id = NEW.applied_provider_invocation_id
          AND m.request_manifest_id = NEW.applied_request_manifest_id
          AND m.created_at_us >= OLD.created_at_us
          AND m.created_at_us <= NEW.terminal_at_us
          AND (CASE WHEN json_valid(m.request_manifest_body_json) IS NOT 1 THEN 0
                    WHEN json_type(m.request_manifest_body_json) IS NOT 'object' THEN 0
                    WHEN json(m.request_manifest_body_json) IS NOT m.request_manifest_body_json THEN 0
                    WHEN json_type(m.request_manifest_body_json, '$.direction') IS NOT 'object' THEN 0
                    WHEN json_remove(json_extract(m.request_manifest_body_json, '$.direction'),
                                     '$.contentDigest', '$.directionId', '$.directionVersion') IS NOT '{}' THEN 0
                    WHEN json_type(m.request_manifest_body_json, '$.direction.directionId') IS NOT 'text' THEN 0
                    WHEN json_type(m.request_manifest_body_json, '$.direction.directionVersion') IS NOT 'integer' THEN 0
                    WHEN json_type(m.request_manifest_body_json, '$.direction.contentDigest') IS NOT 'text' THEN 0
                    WHEN json_extract(m.request_manifest_body_json, '$.direction.directionId') IS NOT OLD.direction_id THEN 0
                    WHEN json_extract(m.request_manifest_body_json, '$.direction.directionVersion') IS NOT OLD.version THEN 0
                    WHEN json_extract(m.request_manifest_body_json, '$.direction.contentDigest') IS NOT OLD.content_digest THEN 0
                    ELSE 1 END) = 1);
    SELECT RAISE(ABORT, 'omnivia: a direction applies only after the target attempt committed its iteration_completed event for the preceding iteration')
    WHERE NEW.state = 'applied' AND NOT EXISTS (
        SELECT 1 FROM omnivia_chat_generation_events e
        WHERE e.workspace_id = NEW.workspace_id
          AND e.conversation_id = NEW.conversation_id
          AND e.generation_job_id = NEW.generation_job_id
          AND e.generation_attempt_id = NEW.target_attempt_id
          AND e.event_type = 'chat.generation.iteration_completed'
          AND e.occurred_at_us <= NEW.terminal_at_us
          AND json_extract(e.payload_json, '$.iteration') = NEW.applied_iteration - 1);
    SELECT RAISE(ABORT, 'omnivia: direction terminal reason must be an exact canonical JSON object')
    WHERE NEW.terminal_reason_json IS NOT NULL AND (CASE WHEN json_valid(NEW.terminal_reason_json) IS NOT 1 THEN 1
                WHEN json(NEW.terminal_reason_json) <> NEW.terminal_reason_json OR json_type(NEW.terminal_reason_json) <> 'object' THEN 1
                ELSE 0 END) = 1;
END;

CREATE TRIGGER omnivia_guard_chat_generation_continuations_insert
BEFORE INSERT ON omnivia_chat_generation_continuations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_generation_continuations')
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
    SELECT RAISE(ABORT, 'omnivia: a continuation must follow an applied direction of the same job at its applied version')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_chat_directions d
        WHERE d.workspace_id = NEW.workspace_id
          AND d.conversation_id = NEW.conversation_id
          AND d.generation_job_id = NEW.generation_job_id
          AND d.direction_id = NEW.direction_id
          AND d.state = 'applied'
          AND d.version = NEW.direction_version
          AND d.target_attempt_id = NEW.prior_attempt_id
          AND d.applied_attempt_id = NEW.next_attempt_id
          AND d.terminal_at_us <= NEW.created_at_us);
    SELECT RAISE(ABORT, 'omnivia: a continuation must advance to the very next attempt that retries the prior attempt')
    WHERE NOT EXISTS (
        SELECT 1
        FROM omnivia_chat_generation_attempts p
        JOIN omnivia_chat_generation_attempts n
          ON n.workspace_id = p.workspace_id
         AND n.generation_job_id = p.generation_job_id
        WHERE p.workspace_id = NEW.workspace_id
          AND p.conversation_id = NEW.conversation_id
          AND p.generation_job_id = NEW.generation_job_id
          AND p.generation_attempt_id = NEW.prior_attempt_id
          AND n.generation_attempt_id = NEW.next_attempt_id
          AND n.retry_of_attempt_id = p.generation_attempt_id
          AND n.attempt_number = p.attempt_number + 1);
    SELECT RAISE(ABORT, 'omnivia: a continuation must be backed by the prior attempt committed iteration_completed event')
    WHERE NOT EXISTS (
        SELECT 1
        FROM omnivia_chat_generation_events e
        JOIN omnivia_chat_directions d
          ON d.workspace_id = e.workspace_id
         AND d.generation_job_id = e.generation_job_id
        WHERE e.workspace_id = NEW.workspace_id
          AND e.conversation_id = NEW.conversation_id
          AND e.generation_job_id = NEW.generation_job_id
          AND e.generation_attempt_id = NEW.prior_attempt_id
          AND e.event_type = 'chat.generation.iteration_completed'
          AND e.provider_event_id = NEW.provider_finish_id
          AND e.occurred_at_us <= NEW.created_at_us
          AND d.direction_id = NEW.direction_id
          AND json_extract(e.payload_json, '$.priorOutputDigest') = NEW.prior_output_digest
          AND json_extract(e.payload_json, '$.iteration') = d.applied_iteration - 1);
END;
