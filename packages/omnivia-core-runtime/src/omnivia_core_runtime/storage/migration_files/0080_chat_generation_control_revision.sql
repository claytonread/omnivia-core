-- Steering against a control revision, not the streamed-output version (migration 0080, R151.C2).
--
-- `SubmitSteeringInput` matched the job status projection's `version`, which advances on every
-- durable change -- each streamed text delta, reasoning summary, structured output and lease
-- renewal -- so a caller's version was stale one delta after it read it. R151.C2 separates the two:
-- `control_revision` advances only when the job's lifecycle does, so a steering caller can name
-- the run it saw without racing the stream.
--
-- One integer column on `omnivia_chat_generation_job_status_projection`, 1 on every existing row
-- and on every inserted one. The trigger fixes its meaning rather than trusting writers: on every
-- UPDATE it advances by exactly one when the state, current attempt, result message, error code,
-- error detail or finish time changes, and stays otherwise. 0030's own UPDATE guard is unchanged.
-- Comments stay outside the trigger body because the migration runner splits SQL statements and
-- the schema fingerprint covers the stored trigger text.

ALTER TABLE omnivia_chat_generation_job_status_projection ADD COLUMN control_revision INTEGER
NOT NULL DEFAULT 1
CHECK (typeof(control_revision) = 'integer' AND control_revision >= 1);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_generation_job_control_revision
BEFORE UPDATE ON omnivia_chat_generation_job_status_projection
BEGIN
    SELECT RAISE(ABORT, 'omnivia: job control revision advances by one exactly when the lifecycle changes')
    WHERE NEW.control_revision <> OLD.control_revision + (
        CASE WHEN NEW.state IS NOT OLD.state
                  OR NEW.current_attempt_id IS NOT OLD.current_attempt_id
                  OR NEW.result_message_id IS NOT OLD.result_message_id
                  OR NEW.sanitized_error_code IS NOT OLD.sanitized_error_code
                  OR NEW.sanitized_error_detail IS NOT OLD.sanitized_error_detail
                  OR NEW.finished_at_us IS NOT OLD.finished_at_us
             THEN 1 ELSE 0 END);
END;
