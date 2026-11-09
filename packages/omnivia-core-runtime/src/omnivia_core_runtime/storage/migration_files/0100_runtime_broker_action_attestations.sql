-- Native broker action-review challenges and replay consumption (R151 B1 finding 2).
--
-- Additive only. Two append-only tables with their statement triggers, and two further
-- BEFORE INSERT triggers on 0092's broker-decision table and 0022's decisions table. No
-- existing table, column or trigger is altered and this migration performs no DML.
--
--   omnivia_runtime_action_review_challenges   one closed review challenge Core registers for a pending action approval
--   omnivia_runtime_action_review_consumptions  the single consumption of that challenge by a signed broker decision
--
-- Before the native broker is asked to review an action, Core registers the challenge:
-- the exact approval, intent, request digest, target, target revision, effect
-- fingerprint, run, attempt, destination, requesting and broker sessions, nonce and the
-- frozen broker identity, generation, protocol and algorithm. Every one is Core-owned
-- and immutable from then on; nothing is reconstructed from Chat or display state. A
-- challenge is registered only for a bound, still-pending approval that has no
-- lifecycle fact, on an intent that is still only predeclared, whose run and attempt are
-- the intent's own, while the attempt is open and before the approval's own deadline.
--
-- A signed decision consumes its challenge exactly once. The consumption repeats the
-- challenge's approval, intent, nonce and both sessions and must equal them, and it
-- lands before the approval is decided. A broker decision id, a nonce and an intent can
-- each be consumed once, so a restart replay or a substitution of any of them aborts.
-- From this migration on, a broker decision row (action-only) lands only behind its
-- consumption, and 0022's decision for an approval bound to an intent lands only behind
-- that consumption and broker row, with the same decision and the same instant. That
-- holds whether or not a challenge was ever registered; a generic approval with no
-- intent binding is unaffected. The consumption also stores `verified_at_us`, the
-- instant the verifier ran: it is not signed and not part of the challenge, but both it
-- and the signed `decided_at_us` must be coherent and strictly before the deadline, and
-- `decided_at_us` is never earlier than the challenge's `registered_at_us`.
--
-- UPDATE and DELETE abort unconditionally on both tables. With recursive_triggers off,
-- INSERT OR REPLACE skips a DELETE trigger (0011 states the same), so each insert guard
-- also refuses every primary and unique key that already exists before conflict
-- handling runs. Every comment in this file sits between statements and never inside
-- one, for the fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS omnivia_runtime_action_review_challenges (
    workspace_id           TEXT    NOT NULL,
    approval_id            TEXT    NOT NULL,
    effect_intent_id       TEXT    NOT NULL,
    request_digest         TEXT    NOT NULL,
    target_key             TEXT    NOT NULL,
    target_revision        TEXT    NOT NULL,
    effect_fingerprint     TEXT    NOT NULL,
    run_id                 TEXT    NOT NULL,
    attempt_id             TEXT    NOT NULL,
    destination_id         TEXT    NOT NULL,
    requesting_session_id  TEXT    NOT NULL,
    broker_session_id      TEXT    NOT NULL,
    nonce                  TEXT    NOT NULL,
    team_id                TEXT    NOT NULL,
    broker_bundle_id       TEXT    NOT NULL,
    broker_generation      TEXT    NOT NULL,
    protocol               TEXT    NOT NULL,
    algorithm              TEXT    NOT NULL,
    registered_at_us       INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, approval_id),
    UNIQUE (workspace_id, effect_intent_id),
    UNIQUE (workspace_id, nonce),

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
    CHECK (typeof(target_revision) = 'text' AND length(target_revision) BETWEEN 1 AND 256
           AND instr(target_revision, char(0)) = 0
           AND instr(target_revision, char(10)) = 0
           AND instr(target_revision, char(13)) = 0),
    CHECK (typeof(effect_fingerprint) = 'text' AND length(effect_fingerprint) = 64
           AND effect_fingerprint NOT GLOB '*[^0-9a-f]*'),
    CHECK (typeof(run_id) = 'text' AND length(run_id) BETWEEN 1 AND 128
           AND run_id GLOB '[A-Za-z0-9]*'
           AND run_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(run_id, char(0)) = 0),
    CHECK (typeof(attempt_id) = 'text' AND length(attempt_id) BETWEEN 1 AND 128
           AND attempt_id GLOB '[A-Za-z0-9]*'
           AND attempt_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(attempt_id, char(0)) = 0),
    CHECK (typeof(destination_id) = 'text' AND length(destination_id) BETWEEN 1 AND 256
           AND instr(destination_id, char(0)) = 0
           AND instr(destination_id, char(10)) = 0
           AND instr(destination_id, char(13)) = 0),
    CHECK (typeof(requesting_session_id) = 'text' AND length(requesting_session_id) BETWEEN 1 AND 256
           AND instr(requesting_session_id, char(0)) = 0
           AND instr(requesting_session_id, char(10)) = 0
           AND instr(requesting_session_id, char(13)) = 0),
    CHECK (typeof(broker_session_id) = 'text' AND length(broker_session_id) BETWEEN 1 AND 256
           AND instr(broker_session_id, char(0)) = 0
           AND instr(broker_session_id, char(10)) = 0
           AND instr(broker_session_id, char(13)) = 0),
    CHECK (typeof(nonce) = 'text' AND length(nonce) BETWEEN 1 AND 256
           AND instr(nonce, char(0)) = 0
           AND instr(nonce, char(10)) = 0
           AND instr(nonce, char(13)) = 0),
    CHECK (typeof(team_id) = 'text' AND length(team_id) BETWEEN 1 AND 256
           AND instr(team_id, char(0)) = 0
           AND instr(team_id, char(10)) = 0
           AND instr(team_id, char(13)) = 0),
    CHECK (typeof(broker_bundle_id) = 'text' AND length(broker_bundle_id) BETWEEN 1 AND 256
           AND instr(broker_bundle_id, char(0)) = 0
           AND instr(broker_bundle_id, char(10)) = 0
           AND instr(broker_bundle_id, char(13)) = 0),
    CHECK (typeof(broker_generation) = 'text' AND length(broker_generation) BETWEEN 1 AND 256
           AND instr(broker_generation, char(0)) = 0
           AND instr(broker_generation, char(10)) = 0
           AND instr(broker_generation, char(13)) = 0),
    CHECK (protocol = 'omnivia.b1.action-review.v1'),
    CHECK (algorithm = 'ecdsa-p256-sha256-der'),
    CHECK (typeof(registered_at_us) = 'integer' AND registered_at_us >= 0),

    FOREIGN KEY (workspace_id, approval_id)
        REFERENCES omnivia_runtime_approval_intents (workspace_id, approval_id),
    FOREIGN KEY (workspace_id, effect_intent_id)
        REFERENCES omnivia_runtime_effect_intents (workspace_id, effect_intent_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_runtime_action_review_consumptions (
    workspace_id           TEXT    NOT NULL,
    approval_id            TEXT    NOT NULL,
    effect_intent_id       TEXT    NOT NULL,
    broker_decision_id     TEXT    NOT NULL,
    nonce                  TEXT    NOT NULL,
    requesting_session_id  TEXT    NOT NULL,
    broker_session_id      TEXT    NOT NULL,
    decision               TEXT    NOT NULL,
    trusted_presence_result TEXT   NOT NULL,
    decided_at_us          INTEGER NOT NULL,
    verified_at_us         INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, approval_id),
    UNIQUE (workspace_id, effect_intent_id),
    UNIQUE (workspace_id, broker_decision_id),
    UNIQUE (workspace_id, nonce),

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
    CHECK (typeof(broker_decision_id) = 'text' AND length(broker_decision_id) BETWEEN 1 AND 128
           AND broker_decision_id GLOB '[A-Za-z0-9]*'
           AND broker_decision_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(broker_decision_id, char(0)) = 0),
    CHECK (typeof(nonce) = 'text' AND length(nonce) BETWEEN 1 AND 256
           AND instr(nonce, char(0)) = 0
           AND instr(nonce, char(10)) = 0
           AND instr(nonce, char(13)) = 0),
    CHECK (typeof(requesting_session_id) = 'text' AND length(requesting_session_id) BETWEEN 1 AND 256
           AND instr(requesting_session_id, char(0)) = 0
           AND instr(requesting_session_id, char(10)) = 0
           AND instr(requesting_session_id, char(13)) = 0),
    CHECK (typeof(broker_session_id) = 'text' AND length(broker_session_id) BETWEEN 1 AND 256
           AND instr(broker_session_id, char(0)) = 0
           AND instr(broker_session_id, char(10)) = 0
           AND instr(broker_session_id, char(13)) = 0),
    CHECK (decision IN ('approved', 'rejected')),
    CHECK (trusted_presence_result = 'present'),
    CHECK (typeof(decided_at_us) = 'integer' AND decided_at_us >= 0),
    CHECK (typeof(verified_at_us) = 'integer' AND verified_at_us >= decided_at_us),

    FOREIGN KEY (workspace_id, approval_id)
        REFERENCES omnivia_runtime_action_review_challenges (workspace_id, approval_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_challenges_insert
BEFORE INSERT ON omnivia_runtime_action_review_challenges
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_action_review_challenges')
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
    SELECT RAISE(ABORT, 'omnivia: an approval has one review challenge; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_challenges
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an effect intent has one review challenge; it is never taken')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_challenges
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a review nonce is registered once; it is never reused')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_challenges
        WHERE workspace_id = NEW.workspace_id AND nonce = NEW.nonce);
    SELECT RAISE(ABORT, 'omnivia: a review challenge names the exact approval binding')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents b
        WHERE b.workspace_id = NEW.workspace_id
          AND b.approval_id = NEW.approval_id
          AND b.effect_intent_id = NEW.effect_intent_id
          AND b.request_digest = NEW.request_digest
          AND b.target_key = NEW.target_key);
    SELECT RAISE(ABORT, 'omnivia: a review challenge names the run and attempt of its intent')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_intents i
        WHERE i.workspace_id = NEW.workspace_id
          AND i.effect_intent_id = NEW.effect_intent_id
          AND i.run_id = NEW.run_id
          AND i.attempt_id = NEW.attempt_id
          AND i.request_digest = NEW.request_digest);
    SELECT RAISE(ABORT, 'omnivia: a review challenge is registered for a pending approval')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_decisions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: a review challenge is not registered after an action lifecycle fact')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: a review challenge is registered while its intent is only predeclared')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a review challenge is registered while its attempt is open')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_attempt_outcomes
        WHERE workspace_id = NEW.workspace_id AND attempt_id = NEW.attempt_id);
    SELECT RAISE(ABORT, 'omnivia: a review challenge is registered before its approval expires')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approvals a
        WHERE a.workspace_id = NEW.workspace_id
          AND a.approval_id = NEW.approval_id
          AND a.expires_at_us IS NOT NULL
          AND NEW.registered_at_us >= a.requested_at_us
          AND NEW.registered_at_us < a.expires_at_us);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_challenges_update
BEFORE UPDATE ON omnivia_runtime_action_review_challenges
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_review_challenges is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_challenges_delete
BEFORE DELETE ON omnivia_runtime_action_review_challenges
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_review_challenges is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_consumptions_insert
BEFORE INSERT ON omnivia_runtime_action_review_consumptions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_action_review_consumptions')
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
    SELECT RAISE(ABORT, 'omnivia: a review challenge is consumed once; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_consumptions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an effect intent consumes one review challenge; it is never taken')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_consumptions
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a broker decision is consumed once; it is never replayed')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_consumptions
        WHERE workspace_id = NEW.workspace_id
          AND broker_decision_id = NEW.broker_decision_id);
    SELECT RAISE(ABORT, 'omnivia: a review nonce is consumed once; it is never replayed')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_consumptions
        WHERE workspace_id = NEW.workspace_id AND nonce = NEW.nonce);
    SELECT RAISE(ABORT, 'omnivia: a consumption names the exact review challenge')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_challenges c
        WHERE c.workspace_id = NEW.workspace_id
          AND c.approval_id = NEW.approval_id
          AND c.effect_intent_id = NEW.effect_intent_id
          AND c.nonce = NEW.nonce
          AND c.requesting_session_id = NEW.requesting_session_id
          AND c.broker_session_id = NEW.broker_session_id);
    SELECT RAISE(ABORT, 'omnivia: a review challenge is consumed only by a pending approval')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_decisions
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an action lifecycle fact prevents a review consumption')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: a review is consumed before its approval expires')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approvals a
        WHERE a.workspace_id = NEW.workspace_id
          AND a.approval_id = NEW.approval_id
          AND a.expires_at_us IS NOT NULL
          AND NEW.decided_at_us < a.expires_at_us
          AND NEW.verified_at_us < a.expires_at_us);
    SELECT RAISE(ABORT, 'omnivia: a review decision is signed no earlier than its challenge was registered')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_challenges c
        WHERE c.workspace_id = NEW.workspace_id
          AND c.approval_id = NEW.approval_id
          AND NEW.decided_at_us >= c.registered_at_us);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_consumptions_update
BEFORE UPDATE ON omnivia_runtime_action_review_consumptions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_review_consumptions is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_consumptions_delete
BEFORE DELETE ON omnivia_runtime_action_review_consumptions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_review_consumptions is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_broker_decision
BEFORE INSERT ON omnivia_runtime_approval_broker_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an action approval is decided only by the broker decision that consumed its challenge')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_consumptions
        WHERE workspace_id = NEW.workspace_id
          AND approval_id = NEW.approval_id
          AND broker_decision_id = NEW.broker_decision_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_review_decision
BEFORE INSERT ON omnivia_runtime_approval_decisions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an action approval is decided only as its consumed review decided')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id)
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_action_review_consumptions k
        JOIN omnivia_runtime_approval_broker_decisions b
          ON b.workspace_id = k.workspace_id AND b.approval_id = k.approval_id
         AND b.broker_decision_id = k.broker_decision_id
        WHERE k.workspace_id = NEW.workspace_id
          AND k.approval_id = NEW.approval_id
          AND k.decision = NEW.decision
          AND k.decided_at_us = NEW.decided_at_us);
END;
