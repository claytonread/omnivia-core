-- One durable pre-dispatch provider-token reservation for a B2-qualified invocation.
--
-- The row is written in the same fenced transaction as the provider invocation identity.
-- It is exposure, not usage: provider-reported usage remains migration 0085's append-only
-- fact. A reported observation reconciles the reservation at read time; unavailable or
-- missing usage retains the full reservation, so uncertainty never restores allowance.
--
-- This table does not qualify an adapter and does not activate the B2 profile. It records
-- only the reservation made after a caller has independently established a trustworthy
-- input count and an enforced output allowance.

CREATE TABLE IF NOT EXISTS omnivia_provider_token_reservations (
    workspace_id             TEXT    NOT NULL,
    reservation_id           TEXT    NOT NULL,
    workflow_run_id          TEXT    NOT NULL,
    generation_job_id        TEXT    NOT NULL,
    generation_attempt_id    TEXT    NOT NULL,
    provider_invocation_id   TEXT    NOT NULL,
    policy_digest            TEXT    NOT NULL,
    input_tokens             INTEGER NOT NULL,
    output_tokens            INTEGER NOT NULL,
    total_tokens             INTEGER NOT NULL,
    reserved_at_us           INTEGER NOT NULL,
    schema_version           INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, reservation_id),
    UNIQUE (workspace_id, provider_invocation_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(reservation_id) = 'text' AND length(reservation_id) BETWEEN 1 AND 128
           AND reservation_id GLOB '[A-Za-z0-9]*'
           AND reservation_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(reservation_id, char(0)) = 0),
    CHECK (typeof(workflow_run_id) = 'text' AND length(workflow_run_id) BETWEEN 1 AND 128
           AND instr(workflow_run_id, char(0)) = 0),
    CHECK (typeof(generation_job_id) = 'text'
           AND length(generation_job_id) BETWEEN 1 AND 128
           AND instr(generation_job_id, char(0)) = 0),
    CHECK (typeof(generation_attempt_id) = 'text'
           AND length(generation_attempt_id) BETWEEN 1 AND 128
           AND instr(generation_attempt_id, char(0)) = 0),
    CHECK (typeof(provider_invocation_id) = 'text'
           AND length(provider_invocation_id) BETWEEN 1 AND 128
           AND instr(provider_invocation_id, char(0)) = 0),
    CHECK (typeof(policy_digest) = 'text' AND length(policy_digest) = 71
           AND policy_digest GLOB 'sha256:[0-9a-f]*'
           AND policy_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(input_tokens) = 'integer'
           AND input_tokens BETWEEN 0 AND 100000000),
    CHECK (typeof(output_tokens) = 'integer'
           AND output_tokens BETWEEN 1 AND 100000000),
    CHECK (typeof(total_tokens) = 'integer'
           AND total_tokens = input_tokens + output_tokens
           AND total_tokens BETWEEN 1 AND 100000000),
    CHECK (typeof(reserved_at_us) = 'integer' AND reserved_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, provider_invocation_id)
        REFERENCES omnivia_provider_invocations (workspace_id, invocation_id),
    FOREIGN KEY (workspace_id, generation_job_id, generation_attempt_id)
        REFERENCES omnivia_chat_generation_attempts
            (workspace_id, generation_job_id, generation_attempt_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS omnivia_idx_provider_token_reservations_run
    ON omnivia_provider_token_reservations
        (workspace_id, workflow_run_id, reserved_at_us, reservation_id);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_provider_token_reservations_insert
BEFORE INSERT ON omnivia_provider_token_reservations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_provider_token_reservations')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: a token reservation must name its exact provider invocation')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_provider_invocations
        WHERE workspace_id = NEW.workspace_id
          AND invocation_id = NEW.provider_invocation_id
          AND job_id = NEW.generation_job_id
          AND generation_attempt_id = NEW.generation_attempt_id);
    SELECT RAISE(ABORT, 'omnivia: a token reservation must name the Workflow Run for its job')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_runs
        WHERE workspace_id = NEW.workspace_id
          AND run_id = NEW.workflow_run_id
          AND job_id = NEW.generation_job_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_provider_token_reservations_update
BEFORE UPDATE ON omnivia_provider_token_reservations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_provider_token_reservations is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_provider_token_reservations_delete
BEFORE DELETE ON omnivia_provider_token_reservations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_provider_token_reservations is append-only; DELETE is never permitted');
END;
