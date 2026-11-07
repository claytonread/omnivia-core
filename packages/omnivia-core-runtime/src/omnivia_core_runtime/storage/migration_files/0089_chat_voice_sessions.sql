-- Core's voice session, pinned to its destination (migration 0089, R151.D14 / V1-3c).
--
-- Core owns voice session semantics -- identity, lifecycle and valid transitions -- and
-- Platform owns capture and presentation (owner answer A6). One row is one actor's session,
-- pinned when it starts to one Conversation and one branch of it -- or, in a new chat that has
-- no branch yet, to the Conversation and no branch (`branch_id` NULL); the actor's `normal`
-- draft there receives its transcripts through the ordinary SaveDraft, which names no branch
-- (D2). The service holds the transition table and moves a row only on a fact Platform
-- acknowledged, or ends it when its Conversation is archived or deleted, interrupts it
-- (`owner`) when another of the actor's sessions starts capturing while it is still
-- `listening`, and ends a branch-less session in the transaction of the first send that
-- gives the Conversation its first branch: a session is never retargeted, so the next press starts a new session pinned
-- to that branch.
--
-- Playback is its own column, separate from the session's capture state (spec §1 item 2,
-- §5.2): a turn settles while read-aloud plays, and stopping read-aloud stops only
-- read-aloud. So is the turn (owner decision B10 (c)): a press while a reply streams
-- captures from `thinking`, and the reply settling mid-capture moves only `turn`, never the
-- capture; `thinking` is exactly `ready` while the turn runs. The session id is
-- server-issued, never the caller's command id.
--
-- The database's half: the destination, actor and identity never change (a session never
-- moves to another Conversation or branch, and a branch-less one never gains a branch), the
-- branch belongs to the Conversation (the foreign keys), a branch-less session starts only in
-- a Conversation that has no branch, every change advances the version by one, a session starts `connecting` with
-- playback and turn idle, `ended` is terminal with playback idle, a reason is stated exactly
-- in the state it explains, `thinking` holds a running turn and `ready` none, the microphone
-- never captures while read-aloud plays, an actor has at
-- most one live session per Conversation, and at most one capturing (`listening`) session in
-- the Workspace -- one capture owner (spec §1 item 4). There is deliberately no column for
-- audio, a transcript, a device or a path: Core records none of them.
--
-- Named limits, not closed here:
-- * `INSERT OR REPLACE` and `UPDATE OR REPLACE` resolve a key conflict by deleting the other
--   row without firing the DELETE guard (recursive triggers are off) -- the same pre-existing
--   gap as 0029's tables. This table's two partial unique indexes widen it: a fenced
--   `UPDATE OR REPLACE ... SET state = 'listening'` on session B deletes the actor's live
--   capturing session A, and one into a Conversation's live slot deletes that slot's session.
--   The service never issues either.
-- * The session records Platform's turn facts but is not linked to the Chat turn itself. A
--   session started while Chat's turn runs (the successor of a new chat's first send, or a new
--   session after an explicit `ended` mid-turn) starts with its turn idle, and Platform reports
--   `turn_submitted` on it right after `readiness_confirmed` (`ready`/idle -> `thinking`/
--   running); Core never clears a running turn on its own, so after a reload Platform
--   reconciles with Chat's turn and reports `turn_settled` if that turn no longer runs; and
--   Chat's own turn admission, not this table, is what refuses a second Send.
-- * The destination pin binds nothing at delivery: SaveDraft carries no branchId and there is
--   one draft per Conversation and actor (owner decision B7), so "no retarget at Send" is
--   Platform's V1-3 to hold.
-- Comments stay outside the trigger bodies because the migration runner splits SQL
-- statements and the schema fingerprint covers the stored trigger text.

CREATE TABLE IF NOT EXISTS omnivia_chat_voice_sessions (
    workspace_id       TEXT    NOT NULL,
    voice_session_id   TEXT    NOT NULL,
    conversation_id    TEXT    NOT NULL,
    branch_id          TEXT,
    actor_id           TEXT    NOT NULL,
    state              TEXT    NOT NULL,
    playback           TEXT    NOT NULL,
    turn               TEXT    NOT NULL,
    interruption       TEXT,
    failure            TEXT,
    version            INTEGER NOT NULL,
    created_at_us      INTEGER NOT NULL,
    updated_at_us      INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, voice_session_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(voice_session_id) = 'text' AND length(voice_session_id) BETWEEN 1 AND 128
           AND voice_session_id GLOB '[A-Za-z0-9]*'
           AND voice_session_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(voice_session_id, char(0)) = 0),
    CHECK (typeof(conversation_id) = 'text' AND length(conversation_id) BETWEEN 1 AND 128
           AND conversation_id GLOB '[A-Za-z0-9]*'
           AND conversation_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(conversation_id, char(0)) = 0),
    CHECK (branch_id IS NULL OR (typeof(branch_id) = 'text' AND length(branch_id) BETWEEN 1 AND 128
           AND branch_id GLOB '[A-Za-z0-9]*'
           AND branch_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(branch_id, char(0)) = 0)),
    CHECK (typeof(actor_id) = 'text' AND length(actor_id) BETWEEN 1 AND 128
           AND actor_id GLOB '[A-Za-z0-9]*'
           AND actor_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(actor_id, char(0)) = 0),
    CHECK (state IN ('connecting', 'ready', 'listening', 'review', 'thinking', 'interrupted',
                     'failed', 'ended')),
    CHECK (playback IN ('idle', 'speaking', 'paused', 'failed')),
    CHECK (state <> 'listening' OR playback IN ('idle', 'failed')),
    CHECK (state <> 'ended' OR playback = 'idle'),
    CHECK (turn IN ('idle', 'running')),
    CHECK (state <> 'thinking' OR turn = 'running'),
    CHECK (state <> 'ready' OR turn = 'idle'),
    CHECK (interruption IS NULL
           OR interruption IN ('owner', 'device', 'permission', 'lock', 'sleep')),
    CHECK ((state = 'interrupted') = (interruption IS NOT NULL)),
    CHECK (failure IS NULL OR failure IN ('readiness', 'transcriber')),
    CHECK ((state = 'failed') = (failure IS NOT NULL)),
    CHECK (typeof(version) = 'integer' AND version >= 1),
    CHECK (typeof(created_at_us) = 'integer' AND created_at_us > 0),
    CHECK (typeof(updated_at_us) = 'integer' AND updated_at_us >= created_at_us),

    FOREIGN KEY (workspace_id, conversation_id)
        REFERENCES omnivia_chat_conversations (workspace_id, conversation_id),
    FOREIGN KEY (workspace_id, conversation_id, branch_id)
        REFERENCES omnivia_chat_message_branches (workspace_id, conversation_id, branch_id)
) WITHOUT ROWID;

CREATE UNIQUE INDEX IF NOT EXISTS omnivia_idx_chat_voice_sessions_live
    ON omnivia_chat_voice_sessions (workspace_id, actor_id, conversation_id)
    WHERE state <> 'ended';

CREATE UNIQUE INDEX IF NOT EXISTS omnivia_idx_chat_voice_sessions_capturing
    ON omnivia_chat_voice_sessions (workspace_id, actor_id)
    WHERE state = 'listening';

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_voice_sessions_insert
BEFORE INSERT ON omnivia_chat_voice_sessions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_voice_sessions')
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
    SELECT RAISE(ABORT, 'omnivia: a voice session starts connecting at version 1')
    WHERE NEW.state IS NOT 'connecting' OR NEW.playback IS NOT 'idle' OR NEW.turn IS NOT 'idle'
       OR NEW.version IS NOT 1
       OR NEW.updated_at_us IS NOT NEW.created_at_us;
    SELECT RAISE(ABORT, 'omnivia: a branch-less voice session starts only in a conversation with no branch')
    WHERE NEW.branch_id IS NULL AND EXISTS (
        SELECT 1 FROM omnivia_chat_message_branches b
        WHERE b.workspace_id = NEW.workspace_id AND b.conversation_id = NEW.conversation_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_voice_sessions_update
BEFORE UPDATE ON omnivia_chat_voice_sessions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded UPDATE on omnivia_chat_voice_sessions')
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
    SELECT RAISE(ABORT, 'omnivia: a voice session never moves to another destination or actor')
    WHERE NEW.workspace_id IS NOT OLD.workspace_id
       OR NEW.voice_session_id IS NOT OLD.voice_session_id
       OR NEW.conversation_id IS NOT OLD.conversation_id
       OR NEW.branch_id IS NOT OLD.branch_id
       OR NEW.actor_id IS NOT OLD.actor_id
       OR NEW.created_at_us IS NOT OLD.created_at_us;
    SELECT RAISE(ABORT, 'omnivia: an ended voice session is terminal')
    WHERE OLD.state = 'ended';
    SELECT RAISE(ABORT, 'omnivia: a voice session version must advance by one')
    WHERE NEW.version IS NOT OLD.version + 1 OR NEW.updated_at_us < OLD.updated_at_us;
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_voice_sessions_delete
BEFORE DELETE ON omnivia_chat_voice_sessions
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_chat_voice_sessions forbids DELETE');
END;
