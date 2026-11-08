-- Durable B2 admitted-input qualification, bound to the exact provider request.
--
-- This is an inactive pre-dispatch prerequisite. It records either an exact provider
-- input-token count or a conservative upper bound supplied by a separately qualified
-- counter. It does not qualify a counter, activate B2, or authorise a provider call.
-- The qualification, provider invocation identity, and token reservation are committed
-- by one fenced service transaction; the request manifest may follow in the same dispatch
-- preparation sequence and is held to the digest recorded here.

CREATE TABLE IF NOT EXISTS omnivia_b2_admitted_input_qualifications (
    workspace_id              TEXT    NOT NULL,
    qualification_id          TEXT    NOT NULL,
    workflow_run_id           TEXT    NOT NULL,
    generation_job_id         TEXT    NOT NULL,
    generation_attempt_id     TEXT    NOT NULL,
    provider_invocation_id    TEXT    NOT NULL,
    request_manifest_id       TEXT    NOT NULL,
    request_manifest_digest   TEXT    NOT NULL,
    policy_digest             TEXT    NOT NULL,
    count_kind                TEXT    NOT NULL,
    input_tokens              INTEGER NOT NULL,
    counter_id                TEXT    NOT NULL,
    counter_version           TEXT    NOT NULL,
    evidence_ref              TEXT    NOT NULL,
    qualified_at_us           INTEGER NOT NULL,
    schema_version            INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, qualification_id),
    UNIQUE (workspace_id, provider_invocation_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(qualification_id) = 'text'
           AND length(qualification_id) BETWEEN 1 AND 128
           AND qualification_id GLOB '[A-Za-z0-9]*'
           AND qualification_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(qualification_id, char(0)) = 0),
    CHECK (typeof(workflow_run_id) = 'text'
           AND length(workflow_run_id) BETWEEN 1 AND 128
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
    CHECK (typeof(request_manifest_id) = 'text'
           AND length(request_manifest_id) BETWEEN 1 AND 128
           AND request_manifest_id GLOB '[A-Za-z0-9]*'
           AND request_manifest_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(request_manifest_id, char(0)) = 0),
    CHECK (typeof(request_manifest_digest) = 'text'
           AND length(request_manifest_digest) = 71
           AND request_manifest_digest GLOB 'sha256:[0-9a-f]*'
           AND request_manifest_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (typeof(policy_digest) = 'text' AND length(policy_digest) = 71
           AND policy_digest GLOB 'sha256:[0-9a-f]*'
           AND policy_digest NOT GLOB 'sha256:*[^0-9a-f]*'),
    CHECK (count_kind IN ('exact', 'conservative_upper_bound')),
    CHECK (typeof(input_tokens) = 'integer'
           AND input_tokens BETWEEN 0 AND 100000000),
    CHECK (typeof(counter_id) = 'text' AND length(counter_id) BETWEEN 1 AND 128
           AND counter_id = trim(counter_id) AND instr(counter_id, char(0)) = 0),
    CHECK (typeof(counter_version) = 'text'
           AND length(counter_version) BETWEEN 1 AND 128
           AND counter_version = trim(counter_version)
           AND instr(counter_version, char(0)) = 0),
    CHECK (typeof(evidence_ref) = 'text' AND length(evidence_ref) BETWEEN 1 AND 256
           AND evidence_ref = trim(evidence_ref) AND instr(evidence_ref, char(0)) = 0),
    CHECK (typeof(qualified_at_us) = 'integer' AND qualified_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, provider_invocation_id)
        REFERENCES omnivia_provider_invocations (workspace_id, invocation_id),
    FOREIGN KEY (workspace_id, generation_attempt_id)
        REFERENCES omnivia_b2_run_dispatch_attempts
            (workspace_id, generation_attempt_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS omnivia_idx_b2_admitted_input_run
    ON omnivia_b2_admitted_input_qualifications
        (workspace_id, workflow_run_id, qualified_at_us, qualification_id);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_admitted_input_qualifications_insert
BEFORE INSERT ON omnivia_b2_admitted_input_qualifications
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_b2_admitted_input_qualifications')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
    SELECT RAISE(ABORT, 'omnivia: admitted input must name its exact provider invocation')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_provider_invocations
        WHERE workspace_id = NEW.workspace_id
          AND invocation_id = NEW.provider_invocation_id
          AND job_id = NEW.generation_job_id
          AND generation_attempt_id = NEW.generation_attempt_id);
    SELECT RAISE(ABORT, 'omnivia: admitted input must name its exact B2 dispatch attempt')
    WHERE NOT EXISTS (
        SELECT 1
        FROM omnivia_b2_run_dispatch_attempts AS attempt
        JOIN omnivia_b2_run_dispatch_windows AS window
          ON window.workspace_id = attempt.workspace_id
         AND window.workflow_run_id = attempt.workflow_run_id
        WHERE attempt.workspace_id = NEW.workspace_id
          AND attempt.workflow_run_id = NEW.workflow_run_id
          AND attempt.generation_job_id = NEW.generation_job_id
          AND attempt.generation_attempt_id = NEW.generation_attempt_id
          AND NEW.qualified_at_us <= attempt.reserved_at_us
          AND window.policy_digest = NEW.policy_digest);
    SELECT RAISE(ABORT, 'omnivia: admitted input conflicts with the request manifest')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_chat_request_manifests AS manifest
        WHERE manifest.workspace_id = NEW.workspace_id
          AND manifest.generation_attempt_id = NEW.generation_attempt_id
          AND (manifest.provider_invocation_id IS NOT NEW.provider_invocation_id
               OR manifest.request_manifest_id IS NOT NEW.request_manifest_id
               OR manifest.manifest_digest IS NOT NEW.request_manifest_digest));
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_admitted_input_qualifications_update
BEFORE UPDATE ON omnivia_b2_admitted_input_qualifications
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_admitted_input_qualifications is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_b2_admitted_input_qualifications_delete
BEFORE DELETE ON omnivia_b2_admitted_input_qualifications
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_b2_admitted_input_qualifications is append-only; DELETE is never permitted');
END;

-- A B2 token reservation cannot be written from a naked integer after this migration.
CREATE TRIGGER IF NOT EXISTS omnivia_require_b2_admitted_input_for_token_reservation
BEFORE INSERT ON omnivia_provider_token_reservations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a token reservation requires admitted-input qualification')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_b2_admitted_input_qualifications AS qualified
        WHERE qualified.workspace_id = NEW.workspace_id
          AND qualified.workflow_run_id = NEW.workflow_run_id
          AND qualified.generation_job_id = NEW.generation_job_id
          AND qualified.generation_attempt_id = NEW.generation_attempt_id
          AND qualified.provider_invocation_id = NEW.provider_invocation_id
          AND qualified.policy_digest = NEW.policy_digest
          AND qualified.qualified_at_us <= NEW.reserved_at_us
          AND qualified.input_tokens = NEW.input_tokens);
END;

-- The manifest is allowed to follow the atomic reservation, but it must be the exact
-- preimage whose id and digest the qualification counted.
CREATE TRIGGER IF NOT EXISTS omnivia_guard_request_manifest_admitted_input
BEFORE INSERT ON omnivia_chat_request_manifests
WHEN EXISTS (
    SELECT 1 FROM omnivia_b2_admitted_input_qualifications AS qualified
    WHERE qualified.workspace_id = NEW.workspace_id
      AND qualified.generation_attempt_id = NEW.generation_attempt_id)
BEGIN
    SELECT RAISE(ABORT, 'omnivia: request manifest conflicts with admitted-input qualification')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_b2_admitted_input_qualifications AS qualified
        WHERE qualified.workspace_id = NEW.workspace_id
          AND qualified.generation_job_id = NEW.generation_job_id
          AND qualified.generation_attempt_id = NEW.generation_attempt_id
          AND qualified.provider_invocation_id = NEW.provider_invocation_id
          AND qualified.request_manifest_id = NEW.request_manifest_id
          AND qualified.request_manifest_digest = NEW.manifest_digest);
END;
