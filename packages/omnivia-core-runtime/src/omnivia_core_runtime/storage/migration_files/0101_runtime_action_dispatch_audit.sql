-- Durable dispatch audit for governed actions (R151 B1 finding 2).
--
-- Additive only. One append-only table with its statement triggers; no existing table,
-- column or trigger is altered and this migration performs no DML.
--
--   omnivia_runtime_action_dispatch_audit   one row per dispatch decision, allowed or refused
--
-- A row is the immutable record of one decision the dispatch authority took. A refusal
-- keeps whatever bounded, canonical identities were proved before it refused and leaves
-- the rest NULL: it names no request body, no credential and no destination address.
-- An allowed row is complete, and it names a currently approved, review-consumed exact
-- action: the approval, the broker decision that consumed its challenge, the intent,
-- digest, target, run, attempt, capability and effect kind Core stored. It lands only
-- while the approval is unexpired and has no lifecycle fact, the intent is still only
-- predeclared and its attempt is open, and one approval, one intent and one broker
-- decision can each produce at most one allowed row. The `unknown` issue settlement is
-- appended in the same transaction by the writer, never by this table.
--
-- One further trigger closes the other door: the initial `unknown` settlement of an
-- intent that an approval binds cannot be appended unless a matching allowed audit row
-- already exists in the same transaction, so neither the public issue path nor raw
-- guarded SQL can issue an approved action without its dispatch audit. An intent no
-- approval binds is untouched and keeps its direct issue path.
--
-- UPDATE and DELETE abort unconditionally. With recursive_triggers off, INSERT OR
-- REPLACE skips a DELETE trigger (0011 states the same), so the insert guard also
-- refuses an audit event id that already exists before conflict handling runs. Every
-- comment in this file sits between statements and never inside one, for the
-- fingerprint-loader reason 0018 states.

CREATE TABLE IF NOT EXISTS omnivia_runtime_action_dispatch_audit (
    workspace_id         TEXT    NOT NULL,
    audit_event_id       TEXT    NOT NULL,
    allowed              INTEGER NOT NULL,
    reason               TEXT    NOT NULL,
    transport_kind       TEXT,
    process_id           TEXT,
    worker_id            TEXT,
    tenant_id            TEXT,
    project_id           TEXT,
    run_id               TEXT,
    attempt_id           TEXT,
    capability_id        TEXT,
    binding_id           TEXT,
    approval_id          TEXT,
    effect_intent_id     TEXT,
    request_digest       TEXT,
    target_key           TEXT,
    effect_kind          TEXT,
    destination_origin   TEXT,
    decision_id          TEXT,
    permission_revision  TEXT,
    recorded_at_us       INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, audit_event_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(audit_event_id) = 'text' AND length(audit_event_id) BETWEEN 1 AND 128
           AND audit_event_id GLOB '[A-Za-z0-9]*'
           AND audit_event_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(audit_event_id, char(0)) = 0),
    CHECK (process_id IS NULL OR (typeof(process_id) = 'text' AND length(process_id) BETWEEN 1 AND 128
               AND process_id GLOB '[A-Za-z0-9]*'
               AND process_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(process_id, char(0)) = 0)),
    CHECK (worker_id IS NULL OR (typeof(worker_id) = 'text' AND length(worker_id) BETWEEN 1 AND 128
               AND worker_id GLOB '[A-Za-z0-9]*'
               AND worker_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(worker_id, char(0)) = 0)),
    CHECK (tenant_id IS NULL OR (typeof(tenant_id) = 'text' AND length(tenant_id) BETWEEN 1 AND 128
               AND tenant_id GLOB '[A-Za-z0-9]*'
               AND tenant_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(tenant_id, char(0)) = 0)),
    CHECK (project_id IS NULL OR (typeof(project_id) = 'text' AND length(project_id) BETWEEN 1 AND 128
               AND project_id GLOB '[A-Za-z0-9]*'
               AND project_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(project_id, char(0)) = 0)),
    CHECK (run_id IS NULL OR (typeof(run_id) = 'text' AND length(run_id) BETWEEN 1 AND 128
               AND run_id GLOB '[A-Za-z0-9]*'
               AND run_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(run_id, char(0)) = 0)),
    CHECK (attempt_id IS NULL OR (typeof(attempt_id) = 'text' AND length(attempt_id) BETWEEN 1 AND 128
               AND attempt_id GLOB '[A-Za-z0-9]*'
               AND attempt_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(attempt_id, char(0)) = 0)),
    CHECK (binding_id IS NULL OR (typeof(binding_id) = 'text' AND length(binding_id) BETWEEN 1 AND 128
               AND binding_id GLOB '[A-Za-z0-9]*'
               AND binding_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(binding_id, char(0)) = 0)),
    CHECK (approval_id IS NULL OR (typeof(approval_id) = 'text' AND length(approval_id) BETWEEN 1 AND 128
               AND approval_id GLOB '[A-Za-z0-9]*'
               AND approval_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(approval_id, char(0)) = 0)),
    CHECK (effect_intent_id IS NULL OR (typeof(effect_intent_id) = 'text' AND length(effect_intent_id) BETWEEN 1 AND 128
               AND effect_intent_id GLOB '[A-Za-z0-9]*'
               AND effect_intent_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(effect_intent_id, char(0)) = 0)),
    CHECK (target_key IS NULL OR (typeof(target_key) = 'text' AND length(target_key) BETWEEN 1 AND 128
               AND target_key GLOB '[A-Za-z0-9]*'
               AND target_key NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(target_key, char(0)) = 0)),
    CHECK (decision_id IS NULL OR (typeof(decision_id) = 'text' AND length(decision_id) BETWEEN 1 AND 128
               AND decision_id GLOB '[A-Za-z0-9]*'
               AND decision_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(decision_id, char(0)) = 0)),
    CHECK (permission_revision IS NULL OR (typeof(permission_revision) = 'text' AND length(permission_revision) BETWEEN 1 AND 128
               AND permission_revision GLOB '[A-Za-z0-9]*'
               AND permission_revision NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(permission_revision, char(0)) = 0)),
    CHECK (capability_id IS NULL OR (typeof(capability_id) = 'text' AND length(capability_id) BETWEEN 1 AND 128
               AND capability_id GLOB '[A-Za-z0-9]*'
               AND capability_id NOT GLOB '*[^A-Za-z0-9._:-]*'
               AND instr(capability_id, char(0)) = 0)),
    CHECK (typeof(allowed) = 'integer' AND allowed IN (0, 1)),
    CHECK (typeof(reason) = 'text' AND length(reason) BETWEEN 1 AND 96
           AND reason GLOB '[a-z]*' AND reason NOT GLOB '*[^a-z0-9_]*'),
    CHECK ((allowed = 1) = (reason = 'current_permission_allows_dispatch')),
    CHECK (transport_kind IS NULL
           OR transport_kind IN ('authenticated_local_ipc', 'authenticated_cloud_service')),
    CHECK (request_digest IS NULL
           OR (typeof(request_digest) = 'text' AND length(request_digest) = 71
               AND substr(request_digest, 1, 7) = 'sha256:'
               AND substr(request_digest, 8) NOT GLOB '*[^0-9a-f]*')),
    CHECK (effect_kind IS NULL
           OR (typeof(effect_kind) = 'text' AND length(effect_kind) BETWEEN 1 AND 128
               AND effect_kind GLOB '[a-z]*'
               AND effect_kind NOT GLOB '*[^a-z0-9_.]*')),
    CHECK (destination_origin IS NULL
           OR (typeof(destination_origin) = 'text'
               AND length(destination_origin) BETWEEN 9 AND 255
               AND substr(destination_origin, 1, 8) = 'https://'
               AND substr(destination_origin, 9) NOT GLOB '*[^A-Za-z0-9._:-]*')),
    CHECK (allowed = 0 OR (transport_kind IS NOT NULL
           AND process_id IS NOT NULL
           AND worker_id IS NOT NULL
           AND tenant_id IS NOT NULL
           AND project_id IS NOT NULL
           AND run_id IS NOT NULL
           AND attempt_id IS NOT NULL
           AND capability_id IS NOT NULL
           AND binding_id IS NOT NULL
           AND approval_id IS NOT NULL
           AND effect_intent_id IS NOT NULL
           AND request_digest IS NOT NULL
           AND target_key IS NOT NULL
           AND effect_kind IS NOT NULL
           AND destination_origin IS NOT NULL
           AND decision_id IS NOT NULL
           AND permission_revision IS NOT NULL)),
    CHECK (typeof(recorded_at_us) = 'integer' AND recorded_at_us >= 0)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_dispatch_audit_insert
BEFORE INSERT ON omnivia_runtime_action_dispatch_audit
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_runtime_action_dispatch_audit')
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
    SELECT RAISE(ABORT, 'omnivia: a dispatch audit event is recorded once; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_dispatch_audit
        WHERE workspace_id = NEW.workspace_id AND audit_event_id = NEW.audit_event_id);
    SELECT RAISE(ABORT, 'omnivia: an approval produces at most one allowed dispatch')
    WHERE NEW.allowed = 1 AND EXISTS (
        SELECT 1 FROM omnivia_runtime_action_dispatch_audit
        WHERE workspace_id = NEW.workspace_id AND allowed = 1
          AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an effect intent produces at most one allowed dispatch')
    WHERE NEW.allowed = 1 AND EXISTS (
        SELECT 1 FROM omnivia_runtime_action_dispatch_audit
        WHERE workspace_id = NEW.workspace_id AND allowed = 1
          AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a broker decision produces at most one allowed dispatch')
    WHERE NEW.allowed = 1 AND EXISTS (
        SELECT 1 FROM omnivia_runtime_action_dispatch_audit
        WHERE workspace_id = NEW.workspace_id AND allowed = 1
          AND decision_id = NEW.decision_id);
    SELECT RAISE(ABORT, 'omnivia: an allowed dispatch names an approved, review-consumed exact action')
    WHERE NEW.allowed = 1 AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents b
        JOIN omnivia_runtime_approvals a
          ON a.workspace_id = b.workspace_id AND a.approval_id = b.approval_id
        JOIN omnivia_runtime_approval_decisions d
          ON d.workspace_id = b.workspace_id AND d.approval_id = b.approval_id
         AND d.decision = 'approved'
        JOIN omnivia_runtime_approval_broker_decisions k
          ON k.workspace_id = b.workspace_id AND k.approval_id = b.approval_id
         AND k.broker_decision_id = NEW.decision_id
        JOIN omnivia_runtime_action_review_consumptions c
          ON c.workspace_id = b.workspace_id AND c.approval_id = b.approval_id
         AND c.broker_decision_id = NEW.decision_id
         AND c.effect_intent_id = b.effect_intent_id
         AND c.decision = 'approved'
        JOIN omnivia_runtime_action_review_challenges h
          ON h.workspace_id = b.workspace_id AND h.approval_id = b.approval_id
         AND h.effect_intent_id = b.effect_intent_id
         AND h.request_digest = NEW.request_digest
         AND h.target_key = NEW.target_key
         AND h.run_id = NEW.run_id
         AND h.attempt_id = NEW.attempt_id
        JOIN omnivia_runtime_effect_intents i
          ON i.workspace_id = b.workspace_id AND i.effect_intent_id = b.effect_intent_id
         AND i.run_id = NEW.run_id
         AND i.attempt_id = NEW.attempt_id
         AND i.capability_id = NEW.capability_id
         AND i.effect_kind = NEW.effect_kind
         AND i.request_digest = NEW.request_digest
        WHERE b.workspace_id = NEW.workspace_id
          AND b.approval_id = NEW.approval_id
          AND b.effect_intent_id = NEW.effect_intent_id
          AND b.request_digest = NEW.request_digest
          AND b.target_key = NEW.target_key
          AND a.run_id = NEW.run_id
          AND a.expires_at_us IS NOT NULL
          AND NEW.recorded_at_us < a.expires_at_us);
    SELECT RAISE(ABORT, 'omnivia: an action lifecycle fact prevents an allowed dispatch')
    WHERE NEW.allowed = 1 AND EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle
        WHERE workspace_id = NEW.workspace_id AND approval_id = NEW.approval_id);
    SELECT RAISE(ABORT, 'omnivia: an allowed dispatch requires a still-predeclared intent')
    WHERE NEW.allowed = 1 AND EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: an allowed dispatch requires an open attempt')
    WHERE NEW.allowed = 1 AND EXISTS (
        SELECT 1 FROM omnivia_runtime_attempt_outcomes
        WHERE workspace_id = NEW.workspace_id AND attempt_id = NEW.attempt_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_dispatch_audit_update
BEFORE UPDATE ON omnivia_runtime_action_dispatch_audit
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_dispatch_audit is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_dispatch_audit_delete
BEFORE DELETE ON omnivia_runtime_action_dispatch_audit
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_runtime_action_dispatch_audit is append-only; DELETE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_issue_requires_dispatch_audit
BEFORE INSERT ON omnivia_runtime_effect_settlements
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an approved action is issued only after its allowed dispatch audit')
    WHERE NEW.outcome = 'unknown'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id)
      AND EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id)
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents b
        JOIN omnivia_runtime_effect_intents i
          ON i.workspace_id = b.workspace_id AND i.effect_intent_id = b.effect_intent_id
        JOIN omnivia_runtime_approval_broker_decisions k
          ON k.workspace_id = b.workspace_id AND k.approval_id = b.approval_id
        JOIN omnivia_runtime_action_dispatch_audit u
          ON u.workspace_id = b.workspace_id AND u.allowed = 1
         AND u.approval_id = b.approval_id
         AND u.effect_intent_id = b.effect_intent_id
         AND u.request_digest = b.request_digest
         AND u.target_key = b.target_key
         AND u.decision_id = k.broker_decision_id
         AND u.run_id = i.run_id
         AND u.attempt_id = i.attempt_id
         AND u.capability_id = i.capability_id
         AND u.effect_kind = i.effect_kind
        WHERE b.workspace_id = NEW.workspace_id
          AND b.effect_intent_id = NEW.effect_intent_id
          AND i.run_id = NEW.run_id);
END;
