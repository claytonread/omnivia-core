-- Durable lifecycle stops for one exact governed action (governed actions 5).
--
-- Additive only. One append-only table records the first expiry, revocation or
-- cancellation request for an action approval and how it met the effect ledger.
-- Two guards make the race order structural: a lifecycle fact blocks a later
-- approval decision, and a fact that prevented issue blocks a later `unknown`
-- issue settlement while still allowing its paired `not_committed` answer.

CREATE TABLE IF NOT EXISTS omnivia_runtime_action_lifecycle (
    workspace_id       TEXT    NOT NULL,
    approval_id        TEXT    NOT NULL,
    effect_intent_id   TEXT    NOT NULL,
    request_digest     TEXT    NOT NULL,
    target_key         TEXT    NOT NULL,
    lifecycle_event_id TEXT    NOT NULL,
    lifecycle_kind     TEXT    NOT NULL,
    disposition        TEXT    NOT NULL,
    actor_reference    TEXT    NOT NULL,
    recorded_at_us     INTEGER NOT NULL,
    audit_reference    TEXT    NOT NULL,

    PRIMARY KEY (workspace_id, approval_id),
    UNIQUE (workspace_id, effect_intent_id),
    UNIQUE (workspace_id, lifecycle_event_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(approval_id) = 'text' AND length(approval_id) BETWEEN 1 AND 128
           AND approval_id GLOB '[A-Za-z0-9]*'
           AND approval_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(approval_id, char(0)) = 0),
    CHECK (typeof(effect_intent_id) = 'text' AND length(effect_intent_id) BETWEEN 1 AND 128
           AND effect_intent_id GLOB '[A-Za-z0-9]*'
           AND effect_intent_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(effect_intent_id, char(0)) = 0),
    CHECK (typeof(request_digest) = 'text' AND length(request_digest) = 71
           AND substr(request_digest, 1, 7) = 'sha256:'
           AND substr(request_digest, 8) NOT GLOB '*[^0-9a-f]*'),
    CHECK (typeof(target_key) = 'text' AND length(target_key) BETWEEN 1 AND 128
           AND target_key GLOB '[A-Za-z0-9]*'
           AND target_key NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(target_key, char(0)) = 0),
    CHECK (typeof(lifecycle_event_id) = 'text'
           AND length(lifecycle_event_id) BETWEEN 1 AND 128
           AND lifecycle_event_id GLOB '[A-Za-z0-9]*'
           AND lifecycle_event_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(lifecycle_event_id, char(0)) = 0),
    CHECK (lifecycle_kind IN ('expired', 'revoked', 'cancelled')),
    CHECK (disposition IN
           ('prevented_before_issue', 'requested_after_issue', 'terminal_unchanged')),
    CHECK (typeof(actor_reference) = 'text'
           AND length(actor_reference) BETWEEN 1 AND 256
           AND instr(actor_reference, char(0)) = 0
           AND instr(actor_reference, char(10)) = 0
           AND instr(actor_reference, char(13)) = 0),
    CHECK (typeof(recorded_at_us) = 'integer' AND recorded_at_us >= 0),
    CHECK (typeof(audit_reference) = 'text'
           AND length(audit_reference) BETWEEN 1 AND 256
           AND instr(audit_reference, char(0)) = 0
           AND instr(audit_reference, char(10)) = 0
           AND instr(audit_reference, char(13)) = 0),

    FOREIGN KEY (workspace_id, approval_id)
        REFERENCES omnivia_runtime_approval_intents (workspace_id, approval_id),
    FOREIGN KEY (workspace_id, effect_intent_id)
        REFERENCES omnivia_runtime_effect_intents (workspace_id, effect_intent_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_lifecycle_insert
BEFORE INSERT ON omnivia_runtime_action_lifecycle
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_action_lifecycle')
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
    SELECT RAISE(ABORT, 'omnivia: an action lifecycle is recorded once; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an action intent has one lifecycle; it is never taken')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a lifecycle event identifies one action; it is never reused')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle
        WHERE workspace_id = NEW.workspace_id
          AND lifecycle_event_id = NEW.lifecycle_event_id);
    SELECT RAISE(ABORT, 'omnivia: an action lifecycle names the exact approval binding')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents b
        WHERE b.workspace_id = NEW.workspace_id
          AND b.approval_id = NEW.approval_id
          AND b.effect_intent_id = NEW.effect_intent_id
          AND b.request_digest = NEW.request_digest
          AND b.target_key = NEW.target_key);
    SELECT RAISE(ABORT, 'omnivia: prevented_before_issue requires a predeclared intent')
    WHERE NEW.disposition = 'prevented_before_issue'
      AND EXISTS (
          SELECT 1 FROM omnivia_runtime_effect_settlements s
          WHERE s.workspace_id = NEW.workspace_id
            AND s.effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: requested_after_issue requires an issued intent')
    WHERE NEW.disposition = 'requested_after_issue'
      AND NOT EXISTS (
          SELECT 1 FROM omnivia_runtime_effect_settlements s
          WHERE s.workspace_id = NEW.workspace_id
            AND s.effect_intent_id = NEW.effect_intent_id
            AND s.outcome = 'unknown');
    SELECT RAISE(ABORT, 'omnivia: terminal_unchanged requires a terminal effect fact')
    WHERE NEW.disposition = 'terminal_unchanged'
      AND NOT EXISTS (
          SELECT 1 FROM omnivia_runtime_effect_settlements s
          WHERE s.workspace_id = NEW.workspace_id
            AND s.effect_intent_id = NEW.effect_intent_id
            AND s.outcome IN ('committed', 'not_committed'));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_lifecycle_update
BEFORE UPDATE ON omnivia_runtime_action_lifecycle
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_lifecycle is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_lifecycle_delete
BEFORE DELETE ON omnivia_runtime_action_lifecycle
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_lifecycle is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_decision_after_lifecycle
BEFORE INSERT ON omnivia_runtime_approval_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an action lifecycle fact prevents a later broker decision')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle l
        WHERE l.workspace_id = NEW.workspace_id
          AND l.approval_id = NEW.approval_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_issue_after_lifecycle
BEFORE INSERT ON omnivia_runtime_effect_settlements
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an action prevented before issue cannot later be issued')
    WHERE NEW.outcome = 'unknown'
      AND EXISTS (
          SELECT 1 FROM omnivia_runtime_action_lifecycle l
          WHERE l.workspace_id = NEW.workspace_id
            AND l.effect_intent_id = NEW.effect_intent_id
            AND l.disposition = 'prevented_before_issue');
END;
