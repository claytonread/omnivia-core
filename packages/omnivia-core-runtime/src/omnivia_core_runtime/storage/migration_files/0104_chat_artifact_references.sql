-- Chat artifact references: one reference, monotonic revisions, one 0019 row each
-- (R151 Q8/P0.4, packet section 6, row 11; migration 0104).
--
-- Additive only. One append-only table, two indexes and three statement triggers on top of
-- the existing `omnivia_runtime_artifacts` rows migration 0019 records. Nothing here
-- creates an artifact, a run or a step, and no DML runs: an artifact reference is a
-- semantic layer over the 0019 row the named producing Run step already wrote, and it
-- never rewrites that row.
--
--   chat_artifact_references   one reference; one row per revision; one 0019 row at most
--
-- Identity. A reference is workspace-scoped and opaque: `reference_id` follows the same
-- bounded Core id grammar as the 0019 artifact id and is unique only within its workspace.
-- A revision is Core-assigned, one per declaration, strictly monotonic and gapless from 1:
-- the insert guard refuses a revision that is not the current maximum + 1. A revise is
-- revision n+1 of the same reference; it never overwrites revision n, and it is never a
-- second logical artifact.
--
-- One row per revision, and one 0019 row per applied revision. `UNIQUE (workspace_id,
-- artifact_id)` makes the mapping one-to-one in the row direction as well: a 0019 output
-- row can be named by at most one revision of at most one reference. The 0019 row is
-- checked against the revision's producing run, step, media type, length and checksum by
-- the ready guard; an output row from another run or step is a refusal, never a mapping.
--
-- Append-only. The declaration row is inserted exactly once and is never moved or deleted:
-- DELETE aborts unconditionally. UPDATE is the one exception this contract requires and
-- permits exactly one transition -- a `generating` declaration may become `ready`,
-- `failed` or `cancelled` once -- after which the revision is committed and every further
-- UPDATE aborts. The transition may not change the reference, revision, producing run or
-- step, title, title provenance or declaration instant, may only run for the current
-- maximum revision (a superseded declaration can never be completed), and may only claim
-- `ready` when the matching 0019 row already exists. `words` is therefore only ever a
-- `generating` fact and is cleared by the transition; absence of words is not zero.
--
-- Title provenance. A revision's title is either the name the named producing step
-- declared (`title_provenance = 'declared'`, 1-256 UTF-8 bytes after the writer trims and
-- NFC-normalises it) or the explicit declaration that the step supplied no title
-- (`title_provenance = 'declared_none'`, stored as the empty string). An empty title is
-- only ever the latter; a declared title is never empty. The writer refuses a raw empty
-- or whitespace-only title because it cannot distinguish the two, and the pair of columns
-- is what makes the "fixed empty-title presentation" truthful rather than an accident.
--
-- Title text enforcement is writer-fronted. SQLite's GLOB cannot express Unicode general
-- categories, so the column CHECKs below deliberately enforce only the structural part the
-- database can state: for a declared title the 1-256-byte bound, and for every stored title
-- the NUL, LF and CR exclusions. The service writer
-- (`service/chat_artifact_reference.py`) additionally enforces trim, NFC normalisation and
-- the display/wire unsafe-text set Cc/Cf/Cs/Zl/Zp, and it is the only insert path -- a
-- title a Platform display would refuse is refused here before it is committed. No fragile
-- SQL Unicode check is attempted.
--
-- What is deliberately absent: any filesystem path, URL, bucket, provider id, credential,
-- byte-store locator, raw content or conversation/message id. `media_type` and
-- `content_length_bytes` are copied from the 0019 row only to derive the bounded `meta`
-- display fact; the card's payload never carries them. Lifecycle display is derived at
-- read time from these rows plus the 0018 run/step/attempt facts and the 0019 row, so a
-- `generating` receipt can never be advanced by a local timer.
--
-- Every comment in this file sits between statements and never inside one, for the same
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS chat_artifact_references (
    workspace_id          TEXT    NOT NULL,
    reference_id          TEXT    NOT NULL,
    revision              INTEGER NOT NULL,
    lifecycle             TEXT    NOT NULL,
    run_id                TEXT    NOT NULL,
    run_step_id           TEXT    NOT NULL,
    title                 TEXT    NOT NULL,
    title_provenance      TEXT    NOT NULL,
    artifact_id           TEXT,
    content_digest        TEXT,
    content_length_bytes  INTEGER,
    media_type            TEXT,
    words                 INTEGER,
    declared_at_us        INTEGER NOT NULL,
    completed_at_us       INTEGER,

    PRIMARY KEY (workspace_id, reference_id, revision),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(reference_id) = 'text' AND length(reference_id) BETWEEN 1 AND 128
           AND reference_id GLOB '[A-Za-z0-9]*'
           AND reference_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(reference_id, char(0)) = 0),
    CHECK (typeof(revision) = 'integer' AND revision BETWEEN 1 AND 2147483647),
    CHECK (lifecycle IN ('generating', 'ready', 'failed', 'cancelled')),
    CHECK (typeof(run_id) = 'text' AND length(run_id) BETWEEN 1 AND 128
           AND run_id GLOB '[A-Za-z0-9]*'
           AND run_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(run_id, char(0)) = 0),
    CHECK (typeof(run_step_id) = 'text' AND length(run_step_id) BETWEEN 1 AND 128
           AND run_step_id GLOB '[A-Za-z0-9]*'
           AND run_step_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(run_step_id, char(0)) = 0),
    CHECK (title_provenance IN ('declared', 'declared_none')),
    CHECK ((title_provenance = 'declared'
            AND length(CAST(title AS BLOB)) BETWEEN 1 AND 256)
           OR (title_provenance = 'declared_none' AND title = '')),
    CHECK (instr(title, char(0)) = 0
           AND instr(title, char(10)) = 0
           AND instr(title, char(13)) = 0),
    CHECK (artifact_id IS NULL OR (typeof(artifact_id) = 'text'
           AND length(artifact_id) BETWEEN 1 AND 128
           AND artifact_id GLOB '[A-Za-z0-9]*'
           AND artifact_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(artifact_id, char(0)) = 0)),
    CHECK (content_digest IS NULL OR (typeof(content_digest) = 'text'
           AND length(content_digest) = 71
           AND substr(content_digest, 1, 7) = 'sha256:'
           AND substr(content_digest, 8) NOT GLOB '*[^0-9a-f]*')),
    CHECK (content_length_bytes IS NULL OR (typeof(content_length_bytes) = 'integer'
           AND content_length_bytes >= 0)),
    CHECK (media_type IS NULL OR (
        typeof(media_type) = 'text'
        AND length(media_type) BETWEEN 3 AND 255
        AND length(media_type) - length(replace(media_type, '/', '')) = 1
        AND substr(media_type, 1, instr(media_type, '/') - 1) GLOB '[A-Za-z0-9]*'
        AND substr(media_type, 1, instr(media_type, '/') - 1)
            NOT GLOB '*[^A-Za-z0-9!#$&^_.+-]*'
        AND substr(media_type, instr(media_type, '/') + 1) GLOB '[A-Za-z0-9]*'
        AND substr(media_type, instr(media_type, '/') + 1)
            NOT GLOB '*[^A-Za-z0-9!#$&^_.+-]*'
        AND instr(media_type, char(0)) = 0
    )),
    CHECK (words IS NULL OR (typeof(words) = 'integer'
           AND words BETWEEN 0 AND 100000000
           AND lifecycle = 'generating')),
    CHECK (typeof(declared_at_us) = 'integer' AND declared_at_us > 0),
    CHECK (completed_at_us IS NULL OR (typeof(completed_at_us) = 'integer'
           AND completed_at_us > 0
           AND completed_at_us >= declared_at_us)),
    CHECK ((lifecycle = 'generating'
            AND artifact_id IS NULL
            AND content_digest IS NULL
            AND content_length_bytes IS NULL
            AND media_type IS NULL
            AND completed_at_us IS NULL)
           OR (lifecycle = 'ready'
               AND artifact_id IS NOT NULL
               AND content_digest IS NOT NULL
               AND content_length_bytes IS NOT NULL
               AND media_type IS NOT NULL
               AND completed_at_us IS NOT NULL)
           OR (lifecycle IN ('failed', 'cancelled')
               AND artifact_id IS NULL
               AND content_digest IS NULL
               AND content_length_bytes IS NULL
               AND media_type IS NULL
               AND completed_at_us IS NOT NULL)),

    UNIQUE (workspace_id, artifact_id),

    FOREIGN KEY (workspace_id, run_id)
        REFERENCES omnivia_runtime_runs (workspace_id, run_id),
    FOREIGN KEY (workspace_id, run_step_id)
        REFERENCES omnivia_runtime_run_steps (workspace_id, run_step_id),
    FOREIGN KEY (workspace_id, artifact_id)
        REFERENCES omnivia_runtime_artifacts (workspace_id, artifact_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS omnivia_idx_chat_artifact_references_current
    ON chat_artifact_references (workspace_id, reference_id, revision DESC);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_artifact_references_insert
BEFORE INSERT ON chat_artifact_references
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on chat_artifact_references')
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
    SELECT RAISE(ABORT, 'omnivia: an artifact reference revision is declared generating')
    WHERE NEW.lifecycle IS NOT 'generating';
    SELECT RAISE(ABORT, 'omnivia: artifact reference revisions are declared consecutively')
    WHERE NEW.revision IS NOT (
        COALESCE((SELECT MAX(revision) FROM chat_artifact_references
                  WHERE workspace_id = NEW.workspace_id
                    AND reference_id = NEW.reference_id), 0) + 1);
    SELECT RAISE(ABORT, 'omnivia: an artifact reference names the run of its producing step')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_run_steps
        WHERE workspace_id = NEW.workspace_id AND run_step_id = NEW.run_step_id
          AND run_id = NEW.run_id);
    SELECT RAISE(ABORT, 'omnivia: an artifact reference is declared only before its producing step is terminal')
    WHERE (SELECT status FROM omnivia_runtime_run_step_states
           WHERE workspace_id = NEW.workspace_id
             AND run_step_id = NEW.run_step_id
           ORDER BY state_sequence DESC LIMIT 1)
          NOT IN ('pending', 'running', 'waiting');
    SELECT RAISE(ABORT, 'omnivia: an artifact reference revision is not declared before its step')
    WHERE NEW.declared_at_us < (
        SELECT created_at_us FROM omnivia_runtime_run_steps
        WHERE workspace_id = NEW.workspace_id AND run_step_id = NEW.run_step_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_artifact_references_update
BEFORE UPDATE ON chat_artifact_references
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an artifact reference transition never changes its declaration')
    WHERE NEW.workspace_id IS NOT OLD.workspace_id
       OR NEW.reference_id IS NOT OLD.reference_id
       OR NEW.revision IS NOT OLD.revision
       OR NEW.run_id IS NOT OLD.run_id
       OR NEW.run_step_id IS NOT OLD.run_step_id
       OR NEW.title IS NOT OLD.title
       OR NEW.title_provenance IS NOT OLD.title_provenance
       OR NEW.declared_at_us IS NOT OLD.declared_at_us;
    SELECT RAISE(ABORT, 'omnivia: a committed artifact reference revision is never rewritten; UPDATE is never permitted')
    WHERE OLD.lifecycle IS NOT 'generating'
       OR NEW.lifecycle NOT IN ('ready', 'failed', 'cancelled');
    SELECT RAISE(ABORT, 'omnivia: only the current artifact reference revision can complete or fail')
    WHERE OLD.revision IS NOT (
        SELECT MAX(revision) FROM chat_artifact_references
        WHERE workspace_id = OLD.workspace_id AND reference_id = OLD.reference_id);
    SELECT RAISE(ABORT, 'omnivia: a ready artifact reference names its 0019 row exactly')
    WHERE NEW.lifecycle = 'ready'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_artifacts a
        WHERE a.workspace_id = NEW.workspace_id
          AND a.artifact_id = NEW.artifact_id
          AND a.run_id = NEW.run_id
          AND a.run_step_id = NEW.run_step_id
          AND a.media_type = NEW.media_type
          AND a.content_length_bytes = NEW.content_length_bytes
          AND a.content_checksum = NEW.content_digest);
    SELECT RAISE(ABORT, 'omnivia: a failed or cancelled artifact reference carries no 0019 row')
    WHERE NEW.lifecycle IN ('failed', 'cancelled')
      AND (NEW.artifact_id IS NOT NULL
           OR NEW.content_digest IS NOT NULL
           OR NEW.content_length_bytes IS NOT NULL
           OR NEW.media_type IS NOT NULL);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_artifact_references_delete
BEFORE DELETE ON chat_artifact_references
BEGIN
    SELECT RAISE(ABORT, 'omnivia: chat_artifact_references is append-only; DELETE is never permitted');
END;
