-- Frozen reporting window per scheduled Workspace Activity Summary occurrence (R151 Q3;
-- migration 0106).
--
-- Additive only. One append-only table on top of 0105 occurrences, 0104 artifact
-- references, 0019 artifact rows and the 0018 run/event substrate. Nothing here creates an
-- occurrence, a run, an artifact or a summary, and nothing activates the producer.
--
--   chat_summary_reporting_windows   one frozen [start, end) window per occurrence
--
-- Owner rule (27 November 2026). Each scheduled occurrence reports
-- [cutoff of the last SUCCESSFULLY produced summary, this occurrence's scheduled cutoff).
-- The cutoff is a scheduled instant, never a run's completion wall time. "Successfully
-- produced" means: an earlier occurrence of the same workspace and agent that admitted a
-- run, whose latest 0018 run status is `succeeded`, and whose 0104 reference (the
-- reference id is the occurrence id) holds a `ready` revision produced by that same run.
-- Any such revision counts, current or not: a later revision on the same reference (from
-- another run, or one left generating, failed or cancelled) never un-produces a summary
-- that was produced, so it can never rewind the cutoff to an older one or to history.
-- An empty, skipped, failed, cancelled or missed occurrence, ready bytes followed by a
-- failed or cancelled run, and a succeeded run with no ready artifact never qualify.
--
-- Start kinds. `history_start` is the first summary: the lower bound is unbounded and
-- stored as NULL, meaning the beginning of workspace history, including imported or
-- pre-bootstrap history. It is never a bootstrap instant, epoch 0 or a minimum row time.
-- `predecessor_cutoff` names the qualifying predecessor occurrence, its run, the exact
-- ready reference revision and its 0019 artifact id; `start_us` equals that
-- predecessor's scheduled instant and its own frozen window end.
--
-- Freezing. A window is inserted once, before the occurrence is admitted (the occurrence
-- must still be `pending`), `end_us` is the occurrence's scheduled instant, and it is
-- frozen no earlier than that instant, so the period it bounds has already closed. The
-- insert guard re-proves the owner rule against the committed rows: a `history_start`
-- window is refused while any qualifying earlier occurrence exists, and a
-- `predecessor_cutoff` window is refused unless its predecessor qualifies with exactly the
-- named run, revision and artifact, has its own frozen window ending at `start_us`, and no
-- qualifying occurrence lies strictly between it and `end_us`. A qualifying occurrence
-- with no frozen window of its own (one admitted before this migration) therefore blocks
-- both kinds: the composition refuses rather than guess what that summary covered. Byte
-- custody (catalogue and rehashed blob) is not expressible here; the service proves it
-- before the insert, outside the transaction. A window bounds the source query by
-- instants; it is not a snapshot of source rows.
--
-- Append-only and immutable. UPDATE and DELETE abort unconditionally, so a later success,
-- retry or wall-clock change can never move a frozen bound.
--
-- What is deliberately absent: any path, URL, credential, provider, conversation or
-- message content, and any summary text.
--
-- Every comment in this file sits between statements and never inside one, for the same
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS chat_summary_reporting_windows (
    workspace_id               TEXT    NOT NULL,
    occurrence_id              TEXT    NOT NULL,
    agent_id                   TEXT    NOT NULL,
    start_kind                 TEXT    NOT NULL,
    start_us                   INTEGER,
    end_us                     INTEGER NOT NULL,
    predecessor_occurrence_id  TEXT,
    predecessor_run_id         TEXT,
    predecessor_revision       INTEGER,
    predecessor_artifact_id    TEXT,
    frozen_at_us               INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, occurrence_id),

    CHECK (agent_id = 'workspace-activity-summary'),
    CHECK (start_kind IN ('history_start', 'predecessor_cutoff')),
    CHECK (typeof(end_us) = 'integer' AND end_us > 0),
    CHECK (typeof(frozen_at_us) = 'integer' AND frozen_at_us > 0),
    CHECK ((start_kind = 'history_start'
            AND start_us IS NULL
            AND predecessor_occurrence_id IS NULL
            AND predecessor_run_id IS NULL
            AND predecessor_revision IS NULL
            AND predecessor_artifact_id IS NULL)
           OR (start_kind = 'predecessor_cutoff'
               AND typeof(start_us) = 'integer' AND start_us > 0 AND start_us < end_us
               AND typeof(predecessor_occurrence_id) = 'text'
               AND typeof(predecessor_run_id) = 'text'
               AND typeof(predecessor_revision) = 'integer' AND predecessor_revision >= 1
               AND typeof(predecessor_artifact_id) = 'text')),

    FOREIGN KEY (workspace_id, occurrence_id)
        REFERENCES chat_scheduled_occurrences (workspace_id, occurrence_id),
    FOREIGN KEY (workspace_id, predecessor_occurrence_id)
        REFERENCES chat_scheduled_occurrences (workspace_id, occurrence_id),
    FOREIGN KEY (workspace_id, predecessor_occurrence_id, predecessor_revision)
        REFERENCES chat_artifact_references (workspace_id, reference_id, revision),
    FOREIGN KEY (workspace_id, predecessor_run_id)
        REFERENCES omnivia_runtime_runs (workspace_id, run_id),
    FOREIGN KEY (workspace_id, predecessor_artifact_id)
        REFERENCES omnivia_runtime_artifacts (workspace_id, artifact_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_summary_reporting_windows_insert
BEFORE INSERT ON chat_summary_reporting_windows
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on chat_summary_reporting_windows')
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
    SELECT RAISE(ABORT, 'omnivia: a reporting window is frozen for its own pending occurrence, ending at its scheduled instant')
    WHERE NOT EXISTS (
        SELECT 1 FROM chat_scheduled_occurrences o
        WHERE o.workspace_id = NEW.workspace_id
          AND o.occurrence_id = NEW.occurrence_id
          AND o.agent_id = NEW.agent_id
          AND o.state = 'pending'
          AND o.scheduled_for_us = NEW.end_us
          AND o.created_at_us <= NEW.frozen_at_us
          AND NEW.frozen_at_us >= NEW.end_us);
    SELECT RAISE(ABORT, 'omnivia: a history-start window is refused while an earlier summary was successfully produced')
    WHERE NEW.start_kind = 'history_start'
      AND EXISTS (
        SELECT 1 FROM chat_scheduled_occurrences o
        WHERE o.workspace_id = NEW.workspace_id
          AND o.agent_id = NEW.agent_id
          AND o.state = 'admitted'
          AND o.scheduled_for_us < NEW.end_us
          AND (SELECT e.run_status FROM omnivia_runtime_events e
               WHERE e.workspace_id = o.workspace_id AND e.run_id = o.run_id
               ORDER BY e.sequence DESC LIMIT 1) = 'succeeded'
          AND EXISTS (
            SELECT 1 FROM chat_artifact_references a
            WHERE a.workspace_id = o.workspace_id
              AND a.reference_id = o.occurrence_id
              AND a.run_id = o.run_id
              AND a.lifecycle = 'ready'));
    SELECT RAISE(ABORT, 'omnivia: a predecessor cutoff names a successfully produced summary exactly')
    WHERE NEW.start_kind = 'predecessor_cutoff'
      AND NOT EXISTS (
        SELECT 1 FROM chat_scheduled_occurrences p
        JOIN chat_artifact_references a
          ON a.workspace_id = p.workspace_id
         AND a.reference_id = p.occurrence_id
         AND a.revision = NEW.predecessor_revision
        JOIN chat_summary_reporting_windows w
          ON w.workspace_id = p.workspace_id
         AND w.occurrence_id = p.occurrence_id
        WHERE p.workspace_id = NEW.workspace_id
          AND p.occurrence_id = NEW.predecessor_occurrence_id
          AND p.agent_id = NEW.agent_id
          AND p.state = 'admitted'
          AND p.run_id = NEW.predecessor_run_id
          AND p.scheduled_for_us = NEW.start_us
          AND w.end_us = NEW.start_us
          AND a.lifecycle = 'ready'
          AND a.run_id = NEW.predecessor_run_id
          AND a.artifact_id = NEW.predecessor_artifact_id
          AND (SELECT e.run_status FROM omnivia_runtime_events e
               WHERE e.workspace_id = p.workspace_id AND e.run_id = p.run_id
               ORDER BY e.sequence DESC LIMIT 1) = 'succeeded');
    SELECT RAISE(ABORT, 'omnivia: a predecessor cutoff is the last successfully produced summary')
    WHERE NEW.start_kind = 'predecessor_cutoff'
      AND EXISTS (
        SELECT 1 FROM chat_scheduled_occurrences o
        WHERE o.workspace_id = NEW.workspace_id
          AND o.agent_id = NEW.agent_id
          AND o.state = 'admitted'
          AND o.scheduled_for_us > NEW.start_us
          AND o.scheduled_for_us < NEW.end_us
          AND (SELECT e.run_status FROM omnivia_runtime_events e
               WHERE e.workspace_id = o.workspace_id AND e.run_id = o.run_id
               ORDER BY e.sequence DESC LIMIT 1) = 'succeeded'
          AND EXISTS (
            SELECT 1 FROM chat_artifact_references a
            WHERE a.workspace_id = o.workspace_id
              AND a.reference_id = o.occurrence_id
              AND a.run_id = o.run_id
              AND a.lifecycle = 'ready'));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_summary_reporting_windows_update
BEFORE UPDATE ON chat_summary_reporting_windows
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a frozen reporting window is never rewritten');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_summary_reporting_windows_delete
BEFORE DELETE ON chat_summary_reporting_windows
BEGIN
    SELECT RAISE(ABORT, 'omnivia: chat_summary_reporting_windows is append-only; DELETE is never permitted');
END;
