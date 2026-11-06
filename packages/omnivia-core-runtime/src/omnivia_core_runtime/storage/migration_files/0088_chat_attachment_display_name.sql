-- A staged attachment's bounded safe display name (migration 0088, R151.D13 / F1-2).
--
-- D13: store a bounded safe name with authorised Core metadata; it is descriptive text, not a
-- path, identifier or capability. StageAttachment's optional `displayName` is sanitised by the
-- service to a base name with no control, format or line-separator character, at most 120 UTF-16
-- code units (Platform's CHAT_ATTACHMENT_NAME_MAX), and kept on the actor's own stage row. It is
-- never copied into a committed Message part: ReferenceResolveQuery serves it, and only when the
-- read authority passes, so a later revocation hides it.
--
-- The column's CHECK is the database's half of that bound: text of 1 to 120 characters with no
-- `/`, `\` or NUL. A row staged before 0088 has no name and is not backfilled, because Core never
-- held one. A name is set once, by the INSERT that first stages the row, and the trigger refuses
-- any later change, so a re-stage cannot rename a file a viewer already showed.
-- The trigger is a plain BEFORE UPDATE guard with a WHEN condition, the form the guard-coverage scan reads.
-- Comments stay outside the trigger body because the migration runner splits SQL statements and
-- the schema fingerprint covers the stored trigger text.

ALTER TABLE omnivia_chat_staged_attachments ADD COLUMN display_name TEXT
CHECK (display_name IS NULL OR (typeof(display_name) = 'text' AND length(display_name) BETWEEN 1 AND 120 AND instr(display_name, '/') = 0 AND instr(display_name, char(92)) = 0 AND instr(display_name, char(0)) = 0));

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_staged_attachments_display_name
BEFORE UPDATE ON omnivia_chat_staged_attachments
WHEN NEW.display_name IS NOT OLD.display_name
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a staged attachment display name is set once, when it is first staged');
END;
