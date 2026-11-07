-- An action approval's binding to its intent, and its broker decision (governed actions 4).
--
-- Additive only. Three append-only tables with their statement triggers, and two further
-- BEFORE INSERT triggers on 0022's decisions table. No table, index or column of 0022 or
-- 0023 is altered, none of their triggers is replaced, and this migration performs no
-- DML: no existing approval is honestly an action approval, so none is made one, and no
-- existing intent is given a target.
--
--   omnivia_runtime_effect_intent_targets      the resolved target an action intent declares
--   omnivia_runtime_approval_intents           an approval's binding to one intent
--   omnivia_runtime_approval_broker_decisions  the native broker decision it was decided by
--
-- A governed action's intent declares the target Core resolved for it, in the intent's
-- own transaction (EffectIntent.target_key). It is a table of its own rather than a
-- column on 0023's intents so that 0023 is untouched and a workspace stopped before
-- this migration reads and declares exactly as before; an intent with no row here is a
-- legacy or non-action intent, and states no target.
--
-- Every action needs an approval bound to it (CB30.A1, UI29.Q23). The binding is part
-- of the request: the declared effect intent of the approval's own run, that intent's
-- exact `request_digest`, and that intent's declared target -- an intent that declared
-- none is not an action and is never bound. It is written before the
-- approval is decided and never after, and an intent is bound at most once, so one
-- approval confirms one intent and one intent is confirmed by at most one approval: a
-- changed request is a new intent and needs a new approval.
--
-- Under B1 the native broker owns an action's permission prompt and its decision, so an
-- approval bound to an intent is decided only with the broker decision it was recorded
-- from: the broker row lands before the decision, on an undecided bound approval, and
-- a decision on a bound approval with no broker row aborts. A broker decision decides
-- one approval. Whether the broker's attestation is genuine is the verifier's, which
-- the B1-0 gate builds; this schema only refuses a decision with no broker behind it.
--
-- What a trigger cannot see is a transaction. The binding is written in the request's
-- transaction by the writer, which also refuses a new approval while an effect of the
-- same kind on the same target is unresolved or branched (N5): every intent of that
-- kind declaring that target, bound or not; that check reads settlement heads and stays
-- the writer's.
--
-- A binding is recorded while its intent is still only predeclared: once the intent has
-- any settlement (issue appends `unknown`; every later outcome counts too), an approval
-- bound to it would confirm an effect already in the world, so none is bound after.
--
-- UPDATE and DELETE abort unconditionally on all three tables, for the current fenced
-- owner too. With recursive_triggers off, INSERT OR REPLACE / REPLACE INTO deletes a
-- conflicting row without running a DELETE trigger (0011 states the same), so each
-- insert guard also refuses an identity that already exists -- every primary and
-- unique key of the three tables, and 0022's decision key -- before conflict handling
-- runs. Every comment in this file sits between statements and never inside one, for
-- the fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS omnivia_runtime_effect_intent_targets (
    workspace_id      TEXT NOT NULL,
    effect_intent_id  TEXT NOT NULL,
    target_key        TEXT NOT NULL,

    PRIMARY KEY (workspace_id, effect_intent_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(effect_intent_id) = 'text' AND length(effect_intent_id) BETWEEN 1 AND 128
           AND effect_intent_id GLOB '[A-Za-z0-9]*'
           AND effect_intent_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(effect_intent_id, char(0)) = 0),
    CHECK (typeof(target_key) = 'text' AND length(target_key) BETWEEN 1 AND 128
           AND target_key GLOB '[A-Za-z0-9]*'
           AND target_key NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(target_key, char(0)) = 0),

    FOREIGN KEY (workspace_id, effect_intent_id)
        REFERENCES omnivia_runtime_effect_intents (workspace_id, effect_intent_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_effect_intent_targets_insert
BEFORE INSERT ON omnivia_runtime_effect_intent_targets
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_effect_intent_targets')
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
    SELECT RAISE(ABORT, 'omnivia: an effect intent declares its target once; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_intent_targets
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_effect_intent_targets_update
BEFORE UPDATE ON omnivia_runtime_effect_intent_targets
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_effect_intent_targets is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_effect_intent_targets_delete
BEFORE DELETE ON omnivia_runtime_effect_intent_targets
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_effect_intent_targets is append-only; DELETE is never permitted');
END;

CREATE TABLE IF NOT EXISTS omnivia_runtime_approval_intents (
    workspace_id      TEXT NOT NULL,
    approval_id       TEXT NOT NULL,
    effect_intent_id  TEXT NOT NULL,
    request_digest    TEXT NOT NULL,
    target_key        TEXT NOT NULL,

    PRIMARY KEY (workspace_id, approval_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(approval_id) = 'text' AND length(approval_id) BETWEEN 1 AND 128
           AND approval_id GLOB '[A-Za-z0-9]*'
           AND approval_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(approval_id, char(0)) = 0),
    CHECK (typeof(effect_intent_id) = 'text'
           AND length(effect_intent_id) BETWEEN 1 AND 128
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

    UNIQUE (workspace_id, effect_intent_id),

    FOREIGN KEY (workspace_id, approval_id)
        REFERENCES omnivia_runtime_approvals (workspace_id, approval_id),
    FOREIGN KEY (workspace_id, effect_intent_id)
        REFERENCES omnivia_runtime_effect_intents (workspace_id, effect_intent_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_runtime_approval_broker_decisions (
    workspace_id        TEXT NOT NULL,
    approval_id         TEXT NOT NULL,
    broker_decision_id  TEXT NOT NULL,

    PRIMARY KEY (workspace_id, approval_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(approval_id) = 'text' AND length(approval_id) BETWEEN 1 AND 128
           AND approval_id GLOB '[A-Za-z0-9]*'
           AND approval_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(approval_id, char(0)) = 0),
    CHECK (typeof(broker_decision_id) = 'text'
           AND length(broker_decision_id) BETWEEN 1 AND 128
           AND broker_decision_id GLOB '[A-Za-z0-9]*'
           AND broker_decision_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(broker_decision_id, char(0)) = 0),

    UNIQUE (workspace_id, broker_decision_id),

    FOREIGN KEY (workspace_id, approval_id)
        REFERENCES omnivia_runtime_approval_intents (workspace_id, approval_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_intents_insert
BEFORE INSERT ON omnivia_runtime_approval_intents
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_approval_intents')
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
    SELECT RAISE(ABORT, 'omnivia: an approval is bound once; its binding is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an effect intent is bound to at most one approval; its binding is never taken')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: an approval is bound only to an effect intent of its own run')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approvals a
        JOIN omnivia_runtime_effect_intents i
          ON i.workspace_id = a.workspace_id AND i.run_id = a.run_id
        WHERE a.workspace_id = NEW.workspace_id AND a.approval_id = NEW.approval_id
          AND i.effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: an approval is bound to the exact request digest of its intent')
    WHERE NEW.request_digest IS NOT (
        SELECT request_digest FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: an approval is bound to the declared target of its intent')
    WHERE NEW.target_key IS NOT (
        SELECT target_key FROM omnivia_runtime_effect_intent_targets
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: an approval is bound to its intent before it is decided')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_decisions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an approval is bound to its intent while the intent is only predeclared')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_intents_update
BEFORE UPDATE ON omnivia_runtime_approval_intents
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_approval_intents is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_intents_delete
BEFORE DELETE ON omnivia_runtime_approval_intents
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_approval_intents is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_broker_decisions_insert
BEFORE INSERT ON omnivia_runtime_approval_broker_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_approval_broker_decisions')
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
    SELECT RAISE(ABORT, 'omnivia: an approval has one broker decision; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_broker_decisions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: a broker decision decides one approval; it is never taken')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_broker_decisions
        WHERE workspace_id = NEW.workspace_id
          AND broker_decision_id = NEW.broker_decision_id);
    SELECT RAISE(ABORT, 'omnivia: a broker decision lands only on an undecided approval')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_decisions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_broker_decisions_update
BEFORE UPDATE ON omnivia_runtime_approval_broker_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_approval_broker_decisions is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_broker_decisions_delete
BEFORE DELETE ON omnivia_runtime_approval_broker_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_approval_broker_decisions is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_decisions_through_broker
BEFORE INSERT ON omnivia_runtime_approval_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an approval bound to an effect intent is decided only through the native broker')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id)
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_broker_decisions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
END;

-- 0022 keys a decision by its approval so a second one has nowhere to live, and its
-- DELETE guard refuses removing one; a REPLACE skips that guard, so a rejected approval
-- could otherwise be re-answered approved. 0022's triggers are left exactly as they are.
CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_approval_decisions_never_replaced
BEFORE INSERT ON omnivia_runtime_approval_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an approval receives one decision; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_decisions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
END;
