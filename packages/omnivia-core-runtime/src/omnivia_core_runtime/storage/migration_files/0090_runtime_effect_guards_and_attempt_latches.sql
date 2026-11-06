-- The effect ledger's action guards and the durable Attempt latch (governed actions 2b).
--
-- Additive only. One append-only table with its three statement triggers, and three
-- further BEFORE INSERT triggers on the effect tables 0023 and 0024 added. No table,
-- index or column of 0023 or 0024 is altered, none of their triggers is replaced, and
-- this migration performs no DML: rows already written are not re-judged.
--
-- The guards, which slice 2a's writer already enforces and which now hold for every
-- writer:
--
--   * a receipt is retained only for an issued intent, one carrying an `unknown`
--     settlement -- the record, written before dispatch, that the effect may have left;
--   * an intent retains one receipt;
--   * `not_committed` is never written over a retained receipt;
--   * one settlement chain per intent. A later settlement is admitted only while the
--     intent's settlements form a single chain whose one end is `unknown`, the only
--     answer 0024 lets a later one supersede; a reconciliation may link only from that
--     end, never fork a settlement already superseded, and must leave the intent one
--     root. So a second issue after `not_committed`, any answer after `committed`, and
--     a second link from one source are refused.
--
-- What a trigger cannot see is the end of a transaction. 0024 requires a resulting
-- settlement to exist before its link, so a later settlement is necessarily unlinked
-- when it is inserted, and a writer that commits one without its link leaves two ends.
-- That is a branch: `runtime_effect_head` reads it as branched and stop obligations keep
-- it, and the guards above refuse every later settlement and link for that intent, so
-- the branch is never resolved by choosing a side. The writer links in the same
-- transaction; that remains its guard.
--
--   omnivia_runtime_attempt_latches  the durable stop of one Attempt
--
-- A latch is `MaterialDispatchCoordinator`'s refusal made durable: written before the
-- refusal is returned and re-read by every later decision, so a restart is not an
-- amnesty. It names a runtime Attempt, a bounded stop reason, whether reconciliation is
-- owed and, optionally, the intent it stopped on. UPDATE and DELETE abort
-- unconditionally, for the current fenced owner too: nothing clears a latch.
--
-- Every comment in this file sits between statements and never inside one, for the
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS omnivia_runtime_attempt_latches (
    workspace_id             TEXT    NOT NULL,
    attempt_id               TEXT    NOT NULL,
    stop_reason              TEXT    NOT NULL,
    reconciliation_required  INTEGER NOT NULL,
    effect_intent_id         TEXT,
    latched_at_us            INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, attempt_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(attempt_id) = 'text' AND length(attempt_id) BETWEEN 1 AND 128
           AND attempt_id GLOB '[A-Za-z0-9]*'
           AND attempt_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(attempt_id, char(0)) = 0),
    CHECK (typeof(stop_reason) = 'text' AND length(stop_reason) BETWEEN 1 AND 64
           AND stop_reason GLOB '[a-z]*'
           AND stop_reason NOT GLOB '*[^a-z_]*'),
    CHECK (typeof(reconciliation_required) = 'integer'
           AND reconciliation_required IN (0, 1)),
    CHECK (effect_intent_id IS NULL OR (typeof(effect_intent_id) = 'text'
           AND length(effect_intent_id) BETWEEN 1 AND 128
           AND effect_intent_id GLOB '[A-Za-z0-9]*'
           AND effect_intent_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(effect_intent_id, char(0)) = 0)),
    CHECK (typeof(latched_at_us) = 'integer' AND latched_at_us > 0),

    FOREIGN KEY (workspace_id, attempt_id)
        REFERENCES omnivia_runtime_attempts (workspace_id, attempt_id),
    FOREIGN KEY (workspace_id, effect_intent_id)
        REFERENCES omnivia_runtime_effect_intents (workspace_id, effect_intent_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_attempt_latches_insert
BEFORE INSERT ON omnivia_runtime_attempt_latches
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_attempt_latches')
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

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_attempt_latches_update
BEFORE UPDATE ON omnivia_runtime_attempt_latches
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_attempt_latches is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_attempt_latches_delete
BEFORE DELETE ON omnivia_runtime_attempt_latches
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_attempt_latches is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_effect_receipts_issued_once
BEFORE INSERT ON omnivia_runtime_effect_receipts
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an effect receipt requires an issued intent')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id
          AND outcome = 'unknown');
    SELECT RAISE(ABORT, 'omnivia: an effect intent retains one receipt')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_receipts
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_effect_settlements_one_chain
BEFORE INSERT ON omnivia_runtime_effect_settlements
BEGIN
    SELECT RAISE(ABORT, 'omnivia: not_committed is never written over a retained receipt')
    WHERE NEW.outcome = 'not_committed'
      AND EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_receipts
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: an effect intent has one settlement chain; a later settlement follows only its one unknown end')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id)
      AND (
        (SELECT COUNT(*) FROM omnivia_runtime_effect_settlements s
         WHERE s.workspace_id = NEW.workspace_id
           AND s.effect_intent_id = NEW.effect_intent_id
           AND NOT EXISTS (
             SELECT 1 FROM omnivia_runtime_effect_reconciliations r
             WHERE r.workspace_id = s.workspace_id
               AND r.resulting_effect_settlement_id = s.effect_settlement_id)) <> 1
        OR (SELECT COUNT(*) FROM omnivia_runtime_effect_settlements s
            WHERE s.workspace_id = NEW.workspace_id
              AND s.effect_intent_id = NEW.effect_intent_id
              AND NOT EXISTS (
                SELECT 1 FROM omnivia_runtime_effect_reconciliations r
                WHERE r.workspace_id = s.workspace_id
                  AND r.source_effect_settlement_id = s.effect_settlement_id)) <> 1
        OR EXISTS (
            SELECT 1 FROM omnivia_runtime_effect_settlements s
            WHERE s.workspace_id = NEW.workspace_id
              AND s.effect_intent_id = NEW.effect_intent_id
              AND s.outcome <> 'unknown'
              AND NOT EXISTS (
                SELECT 1 FROM omnivia_runtime_effect_reconciliations r
                WHERE r.workspace_id = s.workspace_id
                  AND r.source_effect_settlement_id = s.effect_settlement_id)));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_effect_reconciliations_one_chain
BEFORE INSERT ON omnivia_runtime_effect_reconciliations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an effect settlement is superseded at most once; a second link would branch its chain')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_reconciliations
        WHERE workspace_id = NEW.workspace_id
          AND source_effect_settlement_id = NEW.source_effect_settlement_id);
    SELECT RAISE(ABORT, 'omnivia: an effect reconciliation must leave its intent one settlement chain')
    WHERE (
        SELECT COUNT(*) FROM omnivia_runtime_effect_settlements s
        WHERE s.workspace_id = NEW.workspace_id
          AND s.effect_intent_id = NEW.effect_intent_id
          AND s.effect_settlement_id <> NEW.resulting_effect_settlement_id
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_runtime_effect_reconciliations r
            WHERE r.workspace_id = s.workspace_id
              AND r.resulting_effect_settlement_id = s.effect_settlement_id)) <> 1;
END;
