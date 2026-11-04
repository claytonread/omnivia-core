-- Provider usage observations: one append-only row per invocation (B2 D4, migration 0085).
--
-- Before this, Core recorded no provider usage at all: the provider wire carries input and
-- output counts, `_durable_event` builds the finish payload field by field and never copies
-- them, the `chat.generation.*` transport schema is closed, and
-- `omnivia_provider_invocations` is append-only and written before the finish. So the
-- resolution's "usage must not be inferred from elapsed time or output length" could not
-- be met by measuring: there was nothing to measure.
--
-- The row is an OBSERVATION, not a denominator the pilot assumes. `usage_state` is the
-- point: `reported` carries the counts, and `unavailable` carries NULLs. Missing usage is
-- not zero, and a schema that made it 0 would turn "we do not know" into "it was free".
--
-- Subsets are kept separate and never summed twice: `cached_input_tokens` and
-- `reasoning_tokens` are recorded as their own columns because providers report them
-- alongside, not inside, the totals, and the resolution requires that semantics be
-- preserved rather than flattened.
--
-- `workflow_run_id` is nullable on purpose. Run identity arrives with admission (D2), and
-- backfilling a Run onto an invocation that never had one would invent ancestry the
-- resolution explicitly forbids reconstructing.
--
-- Append-only in the strong sense: no UPDATE, no DELETE, one row per invocation. A second
-- report for the same invocation is a conflicting fact, not an amendment.

CREATE TABLE IF NOT EXISTS omnivia_provider_usage_observations (
    workspace_id             TEXT    NOT NULL,
    usage_id                 TEXT    NOT NULL,
    generation_job_id        TEXT    NOT NULL,
    generation_attempt_id    TEXT    NOT NULL,
    provider_invocation_id   TEXT    NOT NULL,
    workflow_run_id          TEXT,
    usage_state              TEXT    NOT NULL,
    input_tokens             INTEGER,
    output_tokens            INTEGER,
    cached_input_tokens      INTEGER,
    reasoning_tokens         INTEGER,
    reported_at_us           INTEGER NOT NULL,
    schema_version           INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, usage_id),
    UNIQUE (workspace_id, provider_invocation_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(usage_id) = 'text' AND length(usage_id) BETWEEN 1 AND 128
           AND usage_id GLOB '[A-Za-z0-9]*'
           AND usage_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(usage_id, char(0)) = 0),
    CHECK (typeof(generation_job_id) = 'text' AND length(generation_job_id) BETWEEN 1 AND 128
           AND generation_job_id GLOB '[A-Za-z0-9]*'
           AND generation_job_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(generation_job_id, char(0)) = 0),
    CHECK (typeof(generation_attempt_id) = 'text' AND length(generation_attempt_id) BETWEEN 1 AND 128
           AND generation_attempt_id GLOB '[A-Za-z0-9]*'
           AND generation_attempt_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(generation_attempt_id, char(0)) = 0),
    CHECK (typeof(provider_invocation_id) = 'text' AND length(provider_invocation_id) BETWEEN 1 AND 128
           AND provider_invocation_id GLOB '[A-Za-z0-9]*'
           AND provider_invocation_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(provider_invocation_id, char(0)) = 0),
    CHECK (workflow_run_id IS NULL OR (typeof(workflow_run_id) = 'text'
           AND length(workflow_run_id) BETWEEN 1 AND 128)),
    CHECK (usage_state IN ('reported', 'unavailable')),
    CHECK ((usage_state = 'reported' AND input_tokens IS NOT NULL
            AND output_tokens IS NOT NULL)
           OR (usage_state = 'unavailable' AND input_tokens IS NULL
               AND output_tokens IS NULL)),
    CHECK (input_tokens IS NULL OR (typeof(input_tokens) = 'integer' AND input_tokens >= 0)),
    CHECK (output_tokens IS NULL OR (typeof(output_tokens) = 'integer' AND output_tokens >= 0)),
    CHECK (cached_input_tokens IS NULL
           OR (typeof(cached_input_tokens) = 'integer' AND cached_input_tokens >= 0)),
    CHECK (reasoning_tokens IS NULL
           OR (typeof(reasoning_tokens) = 'integer' AND reasoning_tokens >= 0)),
    CHECK (typeof(reported_at_us) = 'integer' AND reported_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, provider_invocation_id)
        REFERENCES omnivia_provider_invocations (workspace_id, invocation_id),
    FOREIGN KEY (workspace_id, generation_job_id, generation_attempt_id)
        REFERENCES omnivia_chat_generation_attempts
            (workspace_id, generation_job_id, generation_attempt_id)
);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_provider_usage_observations_insert
BEFORE INSERT ON omnivia_provider_usage_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_provider_usage_observations')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_provider_usage_observations_update
BEFORE UPDATE ON omnivia_provider_usage_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_provider_usage_observations is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_provider_usage_observations_delete
BEFORE DELETE ON omnivia_provider_usage_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_provider_usage_observations is append-only; DELETE is never permitted');
END;
