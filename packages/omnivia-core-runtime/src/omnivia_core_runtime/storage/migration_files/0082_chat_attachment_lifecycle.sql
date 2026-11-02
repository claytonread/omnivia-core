-- Core owns the staging and attachment lifecycle (migration 0082, R151.D7 / R151.C1).
--
-- 0070 counted every `active` staged row against the 64-file cap -- in the tray, in a draft, in a
-- waiting queue row or already sent -- so Platform released sent rows to stay under it, and a Retry
-- or Regenerate whose trigger needed that row then found its file "no longer available" (L1, L2).
-- R151.D7: only files not yet durably bound to a message count; a draft or queue reference keeps
-- its file and still counts; binding happens in the message's own commit; abandoned unreferenced
-- stages expire under one declared policy (accounting only -- no bytes are deleted).
--
-- Two columns, the lifecycle derived from them and `state`:
--   active,  bound_at_us NULL       -- staged, unbound: counts toward 64 (tray, draft, queue row)
--   active,  bound_at_us set        -- bound: a committed message pinned it; never counts, never
--                                      leaves `active` (RemoveStagedAttachment refuses it)
--   removed, expired_at_us NULL     -- released by its owner before binding
--   removed, expired_at_us set      -- expired: unreferenced and unbound past the policy
-- The two guard triggers are 0070's text with three changes: the cap counts unbound rows only and
-- is checked only when a row becomes active (so binding a row at the cap is never refused); binding
-- is the one same-state update (active -> active, bound_at_us set once, never cleared); expiry is set
-- only on an unbound active -> removed transition and cleared only by a re-stage.
--
-- Backfill: an `active` row that a committed message part of its own author in its own conversation
-- already references is bound at that message's first commit. It runs between dropping 0070's UPDATE
-- guard and creating this one, so it neither needs nor bypasses a writer: no other statement runs.
-- A row already `removed` stays removed -- a release that happened is not undone.
-- Comments stay outside the trigger bodies because the migration runner splits SQL statements and
-- the schema fingerprint covers the stored trigger text.

ALTER TABLE omnivia_chat_staged_attachments ADD COLUMN bound_at_us INTEGER
CHECK (bound_at_us IS NULL OR (typeof(bound_at_us) = 'integer' AND bound_at_us > 0));

ALTER TABLE omnivia_chat_staged_attachments ADD COLUMN expired_at_us INTEGER
CHECK (expired_at_us IS NULL OR (typeof(expired_at_us) = 'integer' AND expired_at_us > 0));

DROP TRIGGER IF EXISTS omnivia_guard_chat_staged_attachments_insert;

DROP TRIGGER IF EXISTS omnivia_guard_chat_staged_attachments_update;

UPDATE omnivia_chat_staged_attachments
SET bound_at_us = (
    SELECT MIN(m.committed_at_us)
    FROM omnivia_chat_message_parts p
    JOIN omnivia_chat_messages m
      ON m.workspace_id = p.workspace_id AND m.message_id = p.message_id
    WHERE p.workspace_id = omnivia_chat_staged_attachments.workspace_id
      AND p.conversation_id = omnivia_chat_staged_attachments.conversation_id
      AND p.part_type = 'attachment'
      AND m.author_id = omnivia_chat_staged_attachments.actor_id
      AND json_extract(p.payload_json, '$.attachmentReference.referenceId')
          = omnivia_chat_staged_attachments.attachment_reference_id)
WHERE state = 'active' AND EXISTS (
    SELECT 1
    FROM omnivia_chat_message_parts p
    JOIN omnivia_chat_messages m
      ON m.workspace_id = p.workspace_id AND m.message_id = p.message_id
    WHERE p.workspace_id = omnivia_chat_staged_attachments.workspace_id
      AND p.conversation_id = omnivia_chat_staged_attachments.conversation_id
      AND p.part_type = 'attachment'
      AND m.author_id = omnivia_chat_staged_attachments.actor_id
      AND json_extract(p.payload_json, '$.attachmentReference.referenceId')
          = omnivia_chat_staged_attachments.attachment_reference_id);

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_staged_attachments_insert
BEFORE INSERT ON omnivia_chat_staged_attachments
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_staged_attachments')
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
    SELECT RAISE(ABORT, 'omnivia: staged attachments are inserted only active at version one')
    WHERE NEW.state <> 'active' OR NEW.version <> 1 OR NEW.updated_at_us <> NEW.staged_at_us
       OR NEW.bound_at_us IS NOT NULL OR NEW.expired_at_us IS NOT NULL;
    SELECT RAISE(ABORT, 'omnivia: a staged attachment needs an active conversation')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_chat_conversations c
        WHERE c.workspace_id = NEW.workspace_id
          AND c.conversation_id = NEW.conversation_id
          AND c.state = 'active');
    SELECT RAISE(ABORT, 'omnivia: a staged attachment must pin its evidence revision and blob address')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_evidence_artifacts a
        WHERE a.evidence_id = NEW.attachment_reference_id
          AND a.workspace_id = NEW.workspace_id
          AND a.content_checksum = NEW.source_revision
          AND a.blob_content_digest = NEW.blob_content_digest);
    SELECT RAISE(ABORT, 'omnivia: a tombstoned evidence artifact cannot be staged')
    WHERE (SELECT p.tombstoned_observation FROM omnivia_evidence_provenance_events p
           WHERE p.workspace_id = NEW.workspace_id
             AND p.evidence_id = NEW.attachment_reference_id
             AND p.tombstoned_observation IS NOT NULL
           ORDER BY p.provenance_sequence DESC LIMIT 1) IS 1;
    SELECT RAISE(ABORT, 'omnivia: an actor stages at most 64 active attachments per conversation')
    WHERE (SELECT COUNT(*) FROM omnivia_chat_staged_attachments q
           WHERE q.workspace_id = NEW.workspace_id
             AND q.conversation_id = NEW.conversation_id
             AND q.actor_id = NEW.actor_id
             AND q.state = 'active'
             AND q.bound_at_us IS NULL) >= 64;
    SELECT RAISE(ABORT, 'omnivia: a draft binding must name a draft of the same conversation and actor')
    WHERE NEW.draft_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM omnivia_chat_drafts d
        WHERE d.workspace_id = NEW.workspace_id
          AND d.draft_id = NEW.draft_id
          AND d.conversation_id = NEW.conversation_id
          AND d.actor_id = NEW.actor_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_staged_attachments_update
BEFORE UPDATE ON omnivia_chat_staged_attachments
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded UPDATE on omnivia_chat_staged_attachments')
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
       OR NEW.workspace_id <> OLD.workspace_id;
    SELECT RAISE(ABORT, 'omnivia: staged attachment identity, scope, revision and staging time are immutable')
    WHERE NEW.workspace_id <> OLD.workspace_id
       OR NEW.conversation_id <> OLD.conversation_id
       OR NEW.actor_id <> OLD.actor_id
       OR NEW.attachment_reference_id <> OLD.attachment_reference_id
       OR NEW.source_revision <> OLD.source_revision
       OR NEW.blob_content_digest <> OLD.blob_content_digest
       OR NEW.staged_at_us <> OLD.staged_at_us;
    SELECT RAISE(ABORT, 'omnivia: staged attachment version must advance by one')
    WHERE NEW.version <> OLD.version + 1 OR NEW.updated_at_us < OLD.updated_at_us;
    SELECT RAISE(ABORT, 'omnivia: a staged attachment moves only between active and removed, or is bound')
    WHERE NEW.state = OLD.state
      AND NOT (OLD.state = 'active' AND OLD.bound_at_us IS NULL AND NEW.bound_at_us IS NOT NULL);
    SELECT RAISE(ABORT, 'omnivia: a bound staged attachment stays bound and active')
    WHERE OLD.bound_at_us IS NOT NULL
      AND (NEW.bound_at_us IS NOT OLD.bound_at_us OR NEW.state <> 'active');
    SELECT RAISE(ABORT, 'omnivia: a staged attachment expires only from active and unbound, and an active one carries no expiry')
    WHERE (NEW.state = 'active' AND NEW.expired_at_us IS NOT NULL)
       OR (NEW.expired_at_us IS NOT NULL AND NEW.expired_at_us IS NOT OLD.expired_at_us
           AND NOT (OLD.state = 'active' AND NEW.state = 'removed' AND OLD.bound_at_us IS NULL));
    SELECT RAISE(ABORT, 'omnivia: a staged attachment draft binding changes only when it is staged again')
    WHERE NEW.draft_id IS NOT OLD.draft_id AND NOT (OLD.state = 'removed' AND NEW.state = 'active');
    SELECT RAISE(ABORT, 'omnivia: a staged attachment needs an active conversation')
    WHERE NEW.state = 'active' AND NOT EXISTS (
        SELECT 1 FROM omnivia_chat_conversations c
        WHERE c.workspace_id = NEW.workspace_id
          AND c.conversation_id = NEW.conversation_id
          AND c.state = 'active');
    SELECT RAISE(ABORT, 'omnivia: a staged attachment must pin its evidence revision and blob address')
    WHERE NEW.state = 'active' AND NOT EXISTS (
        SELECT 1 FROM omnivia_evidence_artifacts a
        WHERE a.evidence_id = NEW.attachment_reference_id
          AND a.workspace_id = NEW.workspace_id
          AND a.content_checksum = NEW.source_revision
          AND a.blob_content_digest = NEW.blob_content_digest);
    SELECT RAISE(ABORT, 'omnivia: a tombstoned evidence artifact cannot be staged')
    WHERE NEW.state = 'active'
      AND (SELECT p.tombstoned_observation FROM omnivia_evidence_provenance_events p
           WHERE p.workspace_id = NEW.workspace_id
             AND p.evidence_id = NEW.attachment_reference_id
             AND p.tombstoned_observation IS NOT NULL
           ORDER BY p.provenance_sequence DESC LIMIT 1) IS 1;
    SELECT RAISE(ABORT, 'omnivia: an actor stages at most 64 active attachments per conversation')
    WHERE NEW.state = 'active' AND OLD.state = 'removed'
      AND (SELECT COUNT(*) FROM omnivia_chat_staged_attachments q
           WHERE q.workspace_id = NEW.workspace_id
             AND q.conversation_id = NEW.conversation_id
             AND q.actor_id = NEW.actor_id
             AND q.state = 'active'
             AND q.bound_at_us IS NULL) >= 64;
    SELECT RAISE(ABORT, 'omnivia: a draft binding must name a draft of the same conversation and actor')
    WHERE NEW.state = 'active' AND NEW.draft_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM omnivia_chat_drafts d
        WHERE d.workspace_id = NEW.workspace_id
          AND d.draft_id = NEW.draft_id
          AND d.conversation_id = NEW.conversation_id
          AND d.actor_id = NEW.actor_id);
END;
