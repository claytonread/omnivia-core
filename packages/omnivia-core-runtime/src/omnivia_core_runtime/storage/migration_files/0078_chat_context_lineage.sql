-- Context lineage: which governed memory went into a generation (migration 0078).
--
-- D6 slice 1 (owner decision 2026-10-27). A turn whose user message carries the
-- internal `memory.request` directive has Core select governed memory records
-- through the actor's label-permission view. The selection is written here once,
-- per generation job, before the first provider attempt; every attempt and every
-- replay reads this row back instead of selecting again, so what the provider was
-- given and what the transcript shows (`memory.reference`, `retrieval.chunks`)
-- are the same records at the same versions.
--
-- `selected_json` is Core's canonical JSON array of the selected records, in rank
-- order: record id, version, label, locator, the matched-terms score and the
-- excerpt Core injected. `query_terms_json` is the term list Core derived from the
-- user's message. Append-only: there is no update path and no delete.

CREATE TABLE IF NOT EXISTS omnivia_chat_context_lineage (
    workspace_id              TEXT    NOT NULL,
    conversation_id           TEXT    NOT NULL,
    generation_job_id         TEXT    NOT NULL,
    trigger_message_id        TEXT    NOT NULL,
    resolution_instant_us     INTEGER NOT NULL,
    query_terms_json          TEXT    NOT NULL,
    selected_json             TEXT    NOT NULL,
    lineage_digest            TEXT    NOT NULL,
    created_at_us             INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, generation_job_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(conversation_id) = 'text' AND length(conversation_id) BETWEEN 1 AND 128
           AND conversation_id GLOB '[A-Za-z0-9]*'
           AND conversation_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(conversation_id, char(0)) = 0),
    CHECK (typeof(generation_job_id) = 'text' AND length(generation_job_id) BETWEEN 1 AND 128
           AND generation_job_id GLOB '[A-Za-z0-9]*'
           AND generation_job_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(generation_job_id, char(0)) = 0),
    CHECK (typeof(trigger_message_id) = 'text' AND length(trigger_message_id) BETWEEN 1 AND 128
           AND trigger_message_id GLOB '[A-Za-z0-9]*'
           AND trigger_message_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(trigger_message_id, char(0)) = 0),
    CHECK (typeof(resolution_instant_us) = 'integer' AND resolution_instant_us >= 0),
    CHECK (typeof(query_terms_json) = 'text' AND json_valid(query_terms_json)
           AND json_type(query_terms_json) = 'array'
           AND length(CAST(query_terms_json AS BLOB)) <= 4096),
    CHECK (typeof(selected_json) = 'text' AND json_valid(selected_json)
           AND json_type(selected_json) = 'array'
           AND json_array_length(selected_json) <= 8
           AND length(CAST(selected_json AS BLOB)) <= 65536),
    CHECK (typeof(lineage_digest) = 'text' AND lineage_digest GLOB 'sha256:*'
           AND length(lineage_digest) = 71),
    CHECK (typeof(created_at_us) = 'integer' AND created_at_us >= 0)
);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_context_lineage_update
BEFORE UPDATE ON omnivia_chat_context_lineage
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_context_lineage is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_context_lineage_delete
BEFORE DELETE ON omnivia_chat_context_lineage
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_context_lineage forbids DELETE');
END;
