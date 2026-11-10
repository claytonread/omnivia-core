-- Scheduled occurrence record for the Workspace Activity Summary (R151 Q3/P0.9, Q8/P0.4;
-- migration 0098).
--
-- Additive only. One append-only occurrence table on top of the workflow-run substrate
-- (0018 runs, steps and events). Nothing here creates a run, an artifact or a summary; the
-- producer composition that owns that work is disabled by default and nothing in this
-- migration activates, registers or schedules it.
--
--   chat_scheduled_occurrences   one recorded occurrence of one fixed agent schedule
--
-- Identity and the rolling window. An occurrence is the fixed agent's Monday 09:00
-- Australia/Sydney slot, stored as the UTC microsecond instant its declared zone computes.
-- `occurrence_id` is deterministic over (workspace, agent, scheduled instant), so a replay
-- of one slot names the same occurrence and can never mint a second. The insert guard
-- enforces the owner's occurrence budget at the schema: two occurrences of the same agent
-- must be at least one rolling 24 hours apart, and one scheduled instant has one row.
--
-- Zero catch-up. The only forward transition out of `pending` that names a run requires
-- the admission instant to lie inside `[scheduled_for_us, scheduled_for_us + 24 hours]`:
-- an admission recorded before the slot, or later than the occurrence window, is refused,
-- and after that window the only truthful end is `skipped`. A recorded terminal occurrence
-- never transitions again, so a later pass cannot resurrect or retro-run it.
--
-- One run per occurrence, one occurrence per run. `run_id` is a single nullable column and
-- `UNIQUE (workspace_id, run_id)` means a run is claimed by at most one occurrence; a
-- second admission of the same occurrence has nowhere to live. A run is referenced by the
-- existing 0018 run row, never copied.
--
-- Append-only, with the minimum forward transition the contract requires. DELETE aborts
-- unconditionally. UPDATE is the one exception, permitted only from `pending` and only to
-- `admitted` (with its run and admission instant) or to `skipped`/`failed`/`cancelled`
-- (with its settled instant); every identity, schedule and creation fact is immutable, and
-- a committed occurrence is frozen. 0018 remains the owner of the run's own state; this
-- table records only the schedule's answer for one occurrence.
--
-- What is deliberately absent: any path, URL, credential, provider, conversation or
-- message content, and any summary text. The summary artifact itself lives in the existing
-- 0097 reference and 0019 artifact records, never here.
--
-- Every comment in this file sits between statements and never inside one, for the same
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS chat_scheduled_occurrences (
    workspace_id      TEXT    NOT NULL,
    occurrence_id     TEXT    NOT NULL,
    agent_id          TEXT    NOT NULL,
    scheduled_for_us  INTEGER NOT NULL,
    schedule_label    TEXT    NOT NULL,
    time_zone         TEXT    NOT NULL,
    run_id            TEXT,
    state             TEXT    NOT NULL,
    created_at_us     INTEGER NOT NULL,
    admitted_at_us    INTEGER,
    settled_at_us     INTEGER,

    PRIMARY KEY (workspace_id, occurrence_id),
    UNIQUE (workspace_id, run_id),
    UNIQUE (workspace_id, agent_id, scheduled_for_us),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(occurrence_id) = 'text' AND length(occurrence_id) = 68
           AND substr(occurrence_id, 1, 4) = 'occ-'
           AND substr(occurrence_id, 5) NOT GLOB '*[^0-9a-f]*'),
    CHECK (agent_id = 'workspace-activity-summary'),
    CHECK (typeof(scheduled_for_us) = 'integer' AND scheduled_for_us > 0),
    CHECK (schedule_label = 'MON 09:00'),
    CHECK (time_zone = 'Australia/Sydney'),
    CHECK (run_id IS NULL OR (typeof(run_id) = 'text'
           AND length(run_id) BETWEEN 1 AND 128
           AND run_id GLOB '[A-Za-z0-9]*'
           AND run_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(run_id, char(0)) = 0)),
    CHECK (state IN ('pending', 'admitted', 'skipped', 'failed', 'cancelled')),
    CHECK (typeof(created_at_us) = 'integer' AND created_at_us > 0),
    CHECK (admitted_at_us IS NULL OR (typeof(admitted_at_us) = 'integer'
           AND admitted_at_us >= created_at_us)),
    CHECK (settled_at_us IS NULL OR (typeof(settled_at_us) = 'integer'
           AND settled_at_us >= created_at_us)),
    CHECK ((state = 'pending'
            AND run_id IS NULL AND admitted_at_us IS NULL AND settled_at_us IS NULL)
           OR (state = 'admitted'
               AND run_id IS NOT NULL AND admitted_at_us IS NOT NULL
               AND settled_at_us IS NULL)
           OR (state IN ('skipped', 'failed', 'cancelled')
               AND run_id IS NULL AND admitted_at_us IS NULL
               AND settled_at_us IS NOT NULL)),

    FOREIGN KEY (workspace_id, run_id)
        REFERENCES omnivia_runtime_runs (workspace_id, run_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS omnivia_idx_chat_scheduled_occurrences_current
    ON chat_scheduled_occurrences (workspace_id, agent_id, scheduled_for_us DESC);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_scheduled_occurrences_insert
BEFORE INSERT ON chat_scheduled_occurrences
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on chat_scheduled_occurrences')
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
    SELECT RAISE(ABORT, 'omnivia: a scheduled occurrence is recorded pending')
    WHERE NEW.state IS NOT 'pending';
    SELECT RAISE(ABORT, 'omnivia: at most one scheduled occurrence per rolling 24 hours')
    WHERE EXISTS (
        SELECT 1 FROM chat_scheduled_occurrences
        WHERE workspace_id = NEW.workspace_id
          AND agent_id = NEW.agent_id
          AND scheduled_for_us > NEW.scheduled_for_us - 86400000000
          AND scheduled_for_us < NEW.scheduled_for_us + 86400000000);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_scheduled_occurrences_update
BEFORE UPDATE ON chat_scheduled_occurrences
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a scheduled occurrence identity and schedule are never rewritten')
    WHERE NEW.workspace_id IS NOT OLD.workspace_id
       OR NEW.occurrence_id IS NOT OLD.occurrence_id
       OR NEW.agent_id IS NOT OLD.agent_id
       OR NEW.scheduled_for_us IS NOT OLD.scheduled_for_us
       OR NEW.schedule_label IS NOT OLD.schedule_label
       OR NEW.time_zone IS NOT OLD.time_zone
       OR NEW.created_at_us IS NOT OLD.created_at_us;
    SELECT RAISE(ABORT, 'omnivia: a committed scheduled occurrence is never rewritten')
    WHERE OLD.state IS NOT 'pending'
       OR NEW.state NOT IN ('admitted', 'skipped', 'failed', 'cancelled');
    SELECT RAISE(ABORT, 'omnivia: a scheduled occurrence is never admitted before its scheduled instant')
    WHERE NEW.state = 'admitted'
      AND NEW.admitted_at_us < NEW.scheduled_for_us;
    SELECT RAISE(ABORT, 'omnivia: a missed occurrence is never admitted late; it is skipped')
    WHERE NEW.state = 'admitted'
      AND NEW.admitted_at_us > NEW.scheduled_for_us + 86400000000;
    SELECT RAISE(ABORT, 'omnivia: an admitted occurrence names the run it admitted')
    WHERE NEW.state = 'admitted'
      AND (NEW.run_id IS NULL OR NEW.admitted_at_us IS NULL);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_scheduled_occurrences_delete
BEFORE DELETE ON chat_scheduled_occurrences
BEGIN
    SELECT RAISE(ABORT, 'omnivia: chat_scheduled_occurrences is append-only; DELETE is never permitted');
END;
