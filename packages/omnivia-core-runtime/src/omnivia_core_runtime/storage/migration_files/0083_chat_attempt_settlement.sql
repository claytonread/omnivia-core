-- A generation attempt records its own end (migration 0083, A4 finding 1).
--
-- 0029 gives `omnivia_chat_generation_attempts` an `ended_at_us` column and a CHECK that
-- binds it to the state: a running attempt records no end, and every other state records
-- one. That is the shape of a row that settles. 0029's UPDATE guard then refuses every
-- UPDATE, so no row could ever reach that shape: an attempt was inserted `running` and
-- stayed `running` after its terminal outcome was recorded on the outcome row, which left
-- `ended_at_us` a column nothing maintained. The A4 extractor measured the consequence --
-- active time had to come from the outcome's `occurred_at_us`, and every attempt claimed to
-- be running forever.
--
-- This replaces the blanket append-only guard with a one-way settlement guard. An attempt
-- moves from `running` to exactly one terminal state, once, and records its end in the same
-- update. Every other update is refused: a second settlement, a return to `running`, and
-- any change to identity, attempt number, retry link, invocation link, schema version or
-- start time. Whether the end is present and ordered is already 0029's CHECK, so this
-- trigger only has to decide whether an update is a settlement at all.
--
-- What this does not decide: when an attempt settles. That belongs to the writer that
-- records the terminal generation fact, and settlement is written in that same transaction
-- so "the generation ended" and "the attempt says when" cannot disagree.
--
-- Comments stay outside the trigger body because the migration runner splits SQL statements
-- and the schema fingerprint covers the stored trigger text.

DROP TRIGGER IF EXISTS omnivia_guard_chat_generation_attempts_update;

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
               AND NEW.state IN ('succeeded', 'failed', 'cancelled'));
END;
