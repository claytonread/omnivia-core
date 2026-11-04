-- D6: who requested a Review, and the withdrawal of an authorisation as its own fact.
--
-- Two additions, both promised by the owner's 4 November resolution.
--
-- 1. `requester_kind` on the wait. The wait already carried `requester_actor_id`, so the
--    requesting party was recorded -- but not WHAT it is, and the resolution distinguishes
--    three parties that must not be conflated: the user or automation that initiated the
--    Run, the Agent/component that requested the tool operation, and the person or policy
--    that decides the permission. A nullable column is the honest shape: NULL means the row
--    predates provenance, and the projection says `unrecorded` rather than guessing a kind
--    for it. Nothing is backfilled -- in particular not the current viewer, who is not a
--    substitute for the requester.
--
-- 2. `omnivia_chat_tool_review_revocations`. A denial refuses a pending request; revocation
--    withdraws an authorisation that was already given. Those are different facts about
--    different moments, so this is a second append-only table rather than a mutation of the
--    decision: `omnivia_chat_wait_decisions` stays immutable, and the revocation references
--    the exact authorisation (wait id), its scope, the authorisation revision it withdraws,
--    the actor whose authority is withdrawn, who withdrew it, when, and an optional
--    bounded reason code. One revocation per authorisation: withdrawing twice is the same
--    fact, not a second one.
--
-- The first scope is one reviewed call, and it is the only member of the closed vocabulary.
-- Session-wide and permanent grants need their own model and are not activated here.

ALTER TABLE omnivia_chat_wait_interactions ADD COLUMN requester_kind TEXT
    CHECK (requester_kind IS NULL
           OR requester_kind IN ('human', 'agent', 'automation', 'system'));

-- 0071's update guard lists every immutable column by name, so a new oneshape column is not
-- guarded until the trigger says so. Rebuilt here rather than left to a later migration: an
-- UPDATE that rewrote the requester's kind would be exactly the forged provenance this
-- column exists to prevent.
DROP TRIGGER IF EXISTS omnivia_guard_chat_wait_interactions_update;

CREATE TRIGGER omnivia_guard_chat_wait_interactions_update
BEFORE UPDATE ON omnivia_chat_wait_interactions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded UPDATE on omnivia_chat_wait_interactions')
    WHERE omnivia_service_writer() IS NOT 1;
    SELECT RAISE(ABORT, 'omnivia: chat wait identity is immutable')
    WHERE NEW.workspace_id <> OLD.workspace_id
       OR NEW.conversation_id <> OLD.conversation_id
       OR NEW.wait_id <> OLD.wait_id
       OR NEW.kind <> OLD.kind
       OR NEW.requester_actor_id <> OLD.requester_actor_id
       OR NEW.requester_kind IS NOT OLD.requester_kind
       OR NEW.resume_token_digest <> OLD.resume_token_digest
       OR NEW.created_at_us <> OLD.created_at_us
       OR NEW.schema_version <> OLD.schema_version
       OR NEW.target_action_digest IS NOT OLD.target_action_digest
       OR NEW.target_resource_ref IS NOT OLD.target_resource_ref
       OR NEW.target_resource_revision IS NOT OLD.target_resource_revision
       OR NEW.expires_at_us IS NOT OLD.expires_at_us
       OR NEW.authorised_responder_policy_json <> OLD.authorised_responder_policy_json
       OR NEW.prompt_json <> OLD.prompt_json;
    SELECT RAISE(ABORT, 'omnivia: chat wait version must advance by one')
    WHERE NEW.version <> OLD.version + 1;
    SELECT RAISE(ABORT, 'omnivia: chat wait transition is invalid')
    WHERE NOT ((OLD.state = 'asked' AND NEW.state IN ('asked', 'decided', 'expired', 'failed'))
            OR (OLD.state IN ('decided', 'expired', 'failed') AND NEW.state = OLD.state));
END;

-- No comments inside the CREATE TABLE body: the stored `sqlite_master.sql` is what the
-- canonical schema fingerprint hashes, and the replay path keeps a statement's inline
-- comments while the migration path strips them -- so an inline comment makes the two
-- schemas differ by a digest that names nothing. Each constraint is explained above the
-- statement instead.
--
--   PRIMARY KEY (workspace_id, revocation_id)  -- one revocation, by its own identity
--   UNIQUE (workspace_id, wait_id)             -- one authorisation is withdrawn ONCE: a
--                                                second withdrawal is the same fact
--                                                restated, and is refused
--   UNIQUE (workspace_id, command_id)          -- one command id names one revocation, so a
--                                                replayed command returns the recorded fact
--   revocation_scope IN ('call')               -- the first scope is one reviewed call, and
--                                                the only member: a wider grant has no model
--   reason_code is a CODE                      -- lower-case, bounded; a sentence written by
--                                                a caller would reach a reviewer as though
--                                                an authority had said it
CREATE TABLE IF NOT EXISTS omnivia_chat_tool_review_revocations (
    workspace_id          TEXT    NOT NULL,
    revocation_id         TEXT    NOT NULL,
    wait_id               TEXT    NOT NULL,
    command_id            TEXT    NOT NULL,
    revocation_scope      TEXT    NOT NULL,
    revoked_by_actor_id   TEXT    NOT NULL,
    authorised_actor_id   TEXT    NOT NULL,
    authorised_version    INTEGER NOT NULL,
    reason_code           TEXT,
    revocation_digest     TEXT    NOT NULL,
    audit_ref             TEXT,
    revoked_at_us         INTEGER NOT NULL,
    schema_version        INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, revocation_id),
    UNIQUE (workspace_id, wait_id),
    UNIQUE (workspace_id, command_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(revocation_id) = 'text' AND length(revocation_id) BETWEEN 1 AND 128
           AND instr(revocation_id, char(0)) = 0),
    CHECK (typeof(wait_id) = 'text' AND length(wait_id) BETWEEN 1 AND 128
           AND instr(wait_id, char(0)) = 0),
    CHECK (typeof(command_id) = 'text' AND length(command_id) BETWEEN 1 AND 200
           AND instr(command_id, char(0)) = 0),
    CHECK (revocation_scope IN ('call')),
    CHECK (typeof(authorised_version) = 'integer' AND authorised_version >= 1),
    CHECK (reason_code IS NULL
           OR (typeof(reason_code) = 'text'
               AND length(reason_code) BETWEEN 1 AND 64
               AND reason_code NOT GLOB '*[^a-z0-9_.-]*')),
    CHECK (revocation_digest GLOB 'sha256:[0-9a-f]*' AND length(revocation_digest) = 71),
    CHECK (audit_ref IS NULL OR length(audit_ref) BETWEEN 1 AND 200),
    CHECK (typeof(revoked_at_us) = 'integer' AND revoked_at_us > 0),
    CHECK (typeof(schema_version) = 'integer' AND schema_version = 1),

    FOREIGN KEY (workspace_id, wait_id)
        REFERENCES omnivia_chat_wait_interactions (workspace_id, wait_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_tool_review_revocations_insert
BEFORE INSERT ON omnivia_chat_tool_review_revocations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_tool_review_revocations')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_tool_review_revocations_update
BEFORE UPDATE ON omnivia_chat_tool_review_revocations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_tool_review_revocations is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_tool_review_revocations_delete
BEFORE DELETE ON omnivia_chat_tool_review_revocations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_tool_review_revocations is append-only; DELETE is never permitted');
END;
