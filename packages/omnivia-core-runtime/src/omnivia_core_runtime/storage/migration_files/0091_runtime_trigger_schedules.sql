-- Schedule specs and the schedule dispatcher's own records (R151 schedule slice 6).
--
-- Additive only. Two append-only tables beside 0043's trigger telemetry, and six
-- statement triggers. Owner decisions A10 (the scheduling design and its missed rule)
-- and A11 (the first schedule is a chat turn, posted as a service author) are what
-- these rows record. Nothing here starts work: the dispatcher that writes the second
-- table is built but not switched on, and an accepted dispatch is still recorded as a
-- 0043 observation linked to its chat-turn job and run.
--
--   omnivia_runtime_trigger_schedules         what one schedule declaration runs, and when
--   omnivia_runtime_trigger_dispatch_records  a gap of missed occurrences, or one refused
--
-- A schedule row
-- --------------
--
-- 0043 holds only a digest of a trigger's configuration. A `schedule` declaration that
-- carries a schedule records it here, in the declaration's own write (the same audit
-- event), against that exact declaration: the RFC 5545 rule, its IANA time zone and
-- local start, the opt-in catch-up window, the Conversation and the message text, as
-- canonical JSON. The declaring principal is recorded beside it, because a 0043
-- declaration carries no principal and every dispatch re-checks that principal's
-- current authority. The dispatcher re-hashes `schedule_json` against the
-- declaration's `configuration_digest` and refuses a schedule that does not match.
-- `schedule_json` is at most 262655 bytes, the largest schedule Core admits: its message
-- text fills the one text part chat stores in 0029's 262144-byte `editable_parts_json`
-- (262081 bytes of JSON-escaped text), and every other field is at its schema bound (574
-- bytes of keys, punctuation and fields).
-- `occurrence_nonce` is 256 random bits Core draws for each schedule row and never
-- projects. Every occurrence key is a digest over it, so nobody who knows only the
-- schedule can compute an occurrence's ids before its post, and a new declaration
-- gets a new nonce.
--
-- A dispatch record
-- -----------------
--
-- 0043's delivery-reason CHECK is closed and its rows refuse UPDATE, so two facts the
-- missed rule needs have no home there:
--
--   `missed`  -- a gap of occurrences that were due while the subscription was active
--               and were not posted, recorded once: the first and last due instant and
--               how many. Skipped by default; never run-all.
--   `refused` -- one occurrence the dispatcher would have posted and did not, because
--               the principal's authority is no longer current, the Conversation is no
--               longer available, or the chat-turn release is no longer the declared one.
--
-- Records of one trigger move forward: each starts after the last one ended, and none
-- is recorded before its own last due instant. A due instant is recorded at most once.
--
-- UPDATE and DELETE abort unconditionally, for the current fenced owner too.
--
-- Every comment in this file sits between statements and never inside one, for the
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS omnivia_runtime_trigger_schedules (
    workspace_id          TEXT    NOT NULL,
    trigger_id            TEXT    NOT NULL,
    declaration_sequence  INTEGER NOT NULL,
    principal_id          TEXT    NOT NULL,
    schedule_json         TEXT    NOT NULL,
    occurrence_nonce      TEXT    NOT NULL,
    recorded_at_us        INTEGER NOT NULL,
    audit_ref             TEXT    NOT NULL,

    PRIMARY KEY (workspace_id, trigger_id, declaration_sequence),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(trigger_id) = 'text' AND length(trigger_id) BETWEEN 1 AND 128
           AND trigger_id GLOB '[A-Za-z0-9]*'
           AND trigger_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(trigger_id, char(0)) = 0),
    CHECK (typeof(declaration_sequence) = 'integer' AND declaration_sequence > 0),
    CHECK (typeof(principal_id) = 'text' AND length(principal_id) BETWEEN 1 AND 128
           AND principal_id GLOB '[A-Za-z0-9]*'
           AND principal_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(principal_id, char(0)) = 0),
    CHECK (typeof(schedule_json) = 'text' AND length(CAST(schedule_json AS BLOB)) BETWEEN 2 AND 262655
           AND json_valid(schedule_json) AND json_type(schedule_json) = 'object'),
    CHECK (typeof(occurrence_nonce) = 'text' AND length(occurrence_nonce) = 64
           AND occurrence_nonce NOT GLOB '*[^0-9a-f]*'),
    CHECK (typeof(recorded_at_us) = 'integer' AND recorded_at_us > 0),
    CHECK (typeof(audit_ref) = 'text' AND length(audit_ref) BETWEEN 1 AND 128
           AND audit_ref GLOB '[A-Za-z0-9]*'
           AND audit_ref NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(audit_ref, char(0)) = 0),

    FOREIGN KEY (workspace_id, trigger_id, declaration_sequence)
        REFERENCES omnivia_runtime_trigger_declarations (workspace_id, trigger_id, declaration_sequence),
    FOREIGN KEY (audit_ref, workspace_id)
        REFERENCES omnivia_application_audit_events (audit_ref, workspace_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS omnivia_runtime_trigger_dispatch_records (
    workspace_id          TEXT    NOT NULL,
    dispatch_record_id    TEXT    NOT NULL,
    trigger_id            TEXT    NOT NULL,
    declaration_sequence  INTEGER NOT NULL,
    record_kind           TEXT    NOT NULL,
    first_due_at_us       INTEGER NOT NULL,
    last_due_at_us        INTEGER NOT NULL,
    occurrence_count      INTEGER NOT NULL,
    reason                TEXT,
    recorded_at_us        INTEGER NOT NULL,
    audit_ref             TEXT    NOT NULL,

    PRIMARY KEY (workspace_id, dispatch_record_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(dispatch_record_id) = 'text' AND length(dispatch_record_id) BETWEEN 1 AND 128
           AND dispatch_record_id GLOB '[A-Za-z0-9]*'
           AND dispatch_record_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(dispatch_record_id, char(0)) = 0),
    CHECK (typeof(trigger_id) = 'text' AND length(trigger_id) BETWEEN 1 AND 128
           AND trigger_id GLOB '[A-Za-z0-9]*'
           AND trigger_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(trigger_id, char(0)) = 0),
    CHECK (typeof(declaration_sequence) = 'integer' AND declaration_sequence > 0),
    CHECK (record_kind IN ('missed', 'refused')),
    CHECK (typeof(first_due_at_us) = 'integer' AND first_due_at_us > 0),
    CHECK (typeof(last_due_at_us) = 'integer' AND last_due_at_us >= first_due_at_us),
    CHECK (typeof(occurrence_count) = 'integer' AND occurrence_count > 0),
    CHECK ((occurrence_count = 1) = (first_due_at_us = last_due_at_us)),
    CHECK (
        (record_kind = 'missed' AND reason IS NULL)
        OR (record_kind = 'refused' AND occurrence_count = 1 AND reason IN (
            'authority_not_current', 'conversation_unavailable', 'release_not_current'))),
    CHECK (typeof(recorded_at_us) = 'integer' AND recorded_at_us >= last_due_at_us),
    CHECK (typeof(audit_ref) = 'text' AND length(audit_ref) BETWEEN 1 AND 128
           AND audit_ref GLOB '[A-Za-z0-9]*'
           AND audit_ref NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(audit_ref, char(0)) = 0),

    UNIQUE (workspace_id, trigger_id, last_due_at_us),

    FOREIGN KEY (workspace_id, trigger_id, declaration_sequence)
        REFERENCES omnivia_runtime_trigger_schedules (workspace_id, trigger_id, declaration_sequence),
    FOREIGN KEY (audit_ref, workspace_id)
        REFERENCES omnivia_application_audit_events (audit_ref, workspace_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_trigger_schedules_insert
BEFORE INSERT ON omnivia_runtime_trigger_schedules
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_trigger_schedules')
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
    SELECT RAISE(ABORT, 'omnivia: a schedule is recorded in the write of its own schedule declaration')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_trigger_declarations d
        WHERE d.workspace_id = NEW.workspace_id
          AND d.trigger_id = NEW.trigger_id
          AND d.declaration_sequence = NEW.declaration_sequence
          AND d.trigger_kind = 'schedule'
          AND d.audit_ref = NEW.audit_ref
          AND d.declared_at_us = NEW.recorded_at_us);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_trigger_schedules_update
BEFORE UPDATE ON omnivia_runtime_trigger_schedules
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_trigger_schedules is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_trigger_schedules_delete
BEFORE DELETE ON omnivia_runtime_trigger_schedules
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_trigger_schedules is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_trigger_dispatch_records_insert
BEFORE INSERT ON omnivia_runtime_trigger_dispatch_records
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_trigger_dispatch_records')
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
    SELECT RAISE(ABORT, 'omnivia: a dispatch record must name the latest declaration')
    WHERE NEW.declaration_sequence IS NOT (
        SELECT MAX(declaration_sequence) FROM omnivia_runtime_trigger_declarations
        WHERE workspace_id = NEW.workspace_id AND trigger_id = NEW.trigger_id);
    SELECT RAISE(ABORT, 'omnivia: a dispatch record must start after the last one ended')
    WHERE NEW.first_due_at_us <= COALESCE((
        SELECT MAX(last_due_at_us) FROM omnivia_runtime_trigger_dispatch_records
        WHERE workspace_id = NEW.workspace_id AND trigger_id = NEW.trigger_id), 0);
    SELECT RAISE(ABORT, 'omnivia: dispatch record time must not regress')
    WHERE NEW.recorded_at_us < COALESCE((
        SELECT MAX(recorded_at_us) FROM omnivia_runtime_trigger_dispatch_records
        WHERE workspace_id = NEW.workspace_id AND trigger_id = NEW.trigger_id), 0);
    SELECT RAISE(ABORT, 'omnivia: dispatch record audit reference must belong to its workspace')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_application_audit_events
        WHERE audit_ref = NEW.audit_ref AND workspace_id = NEW.workspace_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_trigger_dispatch_records_update
BEFORE UPDATE ON omnivia_runtime_trigger_dispatch_records
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_trigger_dispatch_records is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_trigger_dispatch_records_delete
BEFORE DELETE ON omnivia_runtime_trigger_dispatch_records
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_trigger_dispatch_records is append-only; DELETE is never permitted');
END;
