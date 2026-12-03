-- Two intent settlement paths, and the Core-local task record (PM ADR-056 slice 1).
--
-- Additive only, except for the one successor control this lane is authorised to make: the
-- `0101` issue guard is dropped and recreated below so it still binds externally dispatched
-- intents unchanged while it admits an intent whose declared settlement path is
-- `local_same_database` and whose effect kind is on the closed local allowlist -- whose
-- first and only entry is `task.create`. No `0101` file, table, CHECK or enabled rule is
-- edited, no audit row is written, and this migration performs no DML.
--
-- The conflict this closes. ADR-056 section 6 requires the row-15 create-task effect's first
-- `unknown` issue fact, the task row, the retained receipt and the `0024` APPLIED link to
-- commit in one fenced transaction. `0101`'s
-- `omnivia_guard_runtime_action_issue_requires_dispatch_audit` refuses every first `unknown`
-- settlement of an approval-bound intent unless a matching `allowed = 1` dispatch-audit row
-- already exists. A Core-local write is never dispatched, has no worker, provider or
-- destination origin, and cannot produce that row truthfully, so ADR-056 and `0101` could
-- not both hold. The owner accepted candidate A of
-- `2026-11-10-HANDOFF-r151-local-effect-settlement-0101.md` on 10 November 2026: every
-- intent declares exactly one immutable settlement path, and the durable declaration is the
-- explicit successor control for the issue guard on the local path. Implementation is
-- disabled by default; activation, the independent action/security review of the narrowed
-- B1 finding-2 invariant, and both matrix rows remain separate gates.
--
--   omnivia_runtime_effect_intents.settlement_path   one closed path declared by Core
--   omnivia_core_local_tasks                         one insert-only Core-local task row
--
-- The path column. `externally_dispatched` is the default and the only value a workspace
-- that predates this migration can hold, so every intent that existed before the successor
-- control is an external one and keeps the `0101` rule exactly. `local_same_database` is
-- declared only by the dedicated Core-internal declarer in `storage/agent_runtime.py`; the
-- generic intent-declaration path cannot choose it. `0023` already refuses every UPDATE of
-- an intent row, and the column-specific guard below restates that rule for this column so
-- the path is immutable even if a later migration were to widen the table's UPDATE rule.
--
-- The successor issue guard. The external clause is `0101`'s rule, condition for condition:
-- a first `unknown` settlement of an approval-bound externally dispatched intent requires the
-- same matching `allowed = 1` audit row, and its refusal message is unchanged. The local
-- clause adds the only thing `0101` could not express -- an allowlisted intent on the local
-- path is admitted with no dispatch audit, and is refused if one exists. A local intent that
-- carries an audit row is therefore refused at its issue, and a further new trigger refuses
-- writing such a row against a local intent in the first place, so the two paths cannot both
-- be claimed by one intent. A third refusal in the same guard confines the local path to the
-- allowlist: a locally declared intent of any other effect kind has no issue door at all.
--
-- The task row. Per ADR-056 section 2 it holds exactly the workspace, the Core-minted task
-- identifier, the one intent that created it, the reviewed title, the closed due union, the
-- closed assignment union and Core's commit instant. There is no description, external
-- destination, arbitrary metadata, free-text due value or free-text assignee, and none is
-- optional: `CHECK` refuses any other shape, and the insert guard refuses a row that does
-- not name a `task.create` intent on the local path with its issue fact already appended in
-- this same transaction. The approved, unexpired, unrevoked binding is re-proved here as
-- well, and an `approving_owner` row can only carry the principal the approval decision's
-- `decided_by` fact names. UPDATE and DELETE abort unconditionally.
--
-- A task row cannot itself prove that the writer retained the receipt and linked APPLIED
-- afterwards; no SQLite trigger sees a later statement. What the schema states is the
-- ordering precondition it can state -- issue first, task before receipt -- and the writer's
-- single fenced transaction is what makes the rest all-or-nothing, proved by failure
-- injection in `tests/phase3/runtime/test_local_task_record.py`.
--
-- Every comment in this file sits between statements and never inside one, for the
-- fingerprint-loader reason 0018 states.

ALTER TABLE omnivia_runtime_effect_intents
    ADD COLUMN settlement_path TEXT NOT NULL DEFAULT 'externally_dispatched'
    CHECK (settlement_path IN ('externally_dispatched', 'local_same_database'));

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_effect_intents_settlement_path_update
BEFORE UPDATE ON omnivia_runtime_effect_intents
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an effect intent settlement path is declared once; UPDATE is never permitted');
END;

DROP TRIGGER IF EXISTS omnivia_guard_runtime_action_issue_requires_dispatch_audit;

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
      AND (
        SELECT settlement_path FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id) = 'externally_dispatched'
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
    SELECT RAISE(ABORT, 'omnivia: only task.create is issued on the local_same_database path')
    WHERE NEW.outcome = 'unknown'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id)
      AND (
        SELECT settlement_path FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id) = 'local_same_database'
      AND (
        SELECT effect_kind FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id) IS NOT 'task.create';
    SELECT RAISE(ABORT, 'omnivia: a local_same_database effect is never dispatched; it carries no dispatch audit')
    WHERE NEW.outcome = 'unknown'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id)
      AND (
        SELECT settlement_path FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id) = 'local_same_database'
      AND EXISTS (
        SELECT 1 FROM omnivia_runtime_action_dispatch_audit
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_action_dispatch_audit_local_path
BEFORE INSERT ON omnivia_runtime_action_dispatch_audit
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a local_same_database intent has no dispatch audit')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id
          AND settlement_path = 'local_same_database');
END;

CREATE TABLE IF NOT EXISTS omnivia_core_local_tasks (
    workspace_id        TEXT    NOT NULL,
    task_id             TEXT    NOT NULL,
    effect_intent_id    TEXT    NOT NULL,
    title               TEXT    NOT NULL,
    due_kind            TEXT    NOT NULL,
    due_date            TEXT,
    due_instant         TEXT,
    due_time_zone       TEXT,
    assignee_kind       TEXT    NOT NULL,
    assignee_principal  TEXT,
    created_at_us       INTEGER NOT NULL,

    PRIMARY KEY (workspace_id, task_id),

    CHECK (typeof(workspace_id) = 'text' AND length(workspace_id) BETWEEN 1 AND 128
           AND workspace_id GLOB '[A-Za-z0-9]*'
           AND workspace_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(workspace_id, char(0)) = 0),
    CHECK (typeof(task_id) = 'text' AND length(task_id) = 36
           AND substr(task_id, 1, 4) = 'tsk-'
           AND substr(task_id, 5) NOT GLOB '*[^0-9a-f]*'),
    CHECK (typeof(effect_intent_id) = 'text'
           AND length(effect_intent_id) BETWEEN 1 AND 128
           AND effect_intent_id GLOB '[A-Za-z0-9]*'
           AND effect_intent_id NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(effect_intent_id, char(0)) = 0),
    CHECK (typeof(title) = 'text'
           AND length(CAST(title AS BLOB)) BETWEEN 1 AND 256
           AND instr(title, char(0)) = 0
           AND instr(title, char(10)) = 0
           AND instr(title, char(13)) = 0),
    CHECK (due_kind IN ('none', 'date', 'date_time')),
    CHECK ((due_kind = 'none'
            AND due_date IS NULL AND due_instant IS NULL AND due_time_zone IS NULL)
           OR (due_kind = 'date'
               AND due_date IS NOT NULL AND due_instant IS NULL
               AND due_time_zone IS NOT NULL)
           OR (due_kind = 'date_time'
               AND due_instant IS NOT NULL AND due_date IS NULL
               AND due_time_zone IS NOT NULL)),
    CHECK (due_date IS NULL OR (typeof(due_date) = 'text' AND length(due_date) = 10
           AND due_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]')),
    CHECK (due_instant IS NULL OR (typeof(due_instant) = 'text'
           AND length(due_instant) BETWEEN 20 AND 27
           AND substr(due_instant, 11, 1) = 'T'
           AND substr(due_instant, -1) = 'Z'
           AND instr(due_instant, char(0)) = 0)),
    CHECK (due_time_zone IS NULL OR (typeof(due_time_zone) = 'text'
           AND length(due_time_zone) BETWEEN 1 AND 64
           AND due_time_zone GLOB '[A-Za-z]*'
           AND due_time_zone NOT GLOB '*[^A-Za-z0-9_+./-]*'
           AND instr(due_time_zone, char(0)) = 0)),
    CHECK (assignee_kind IN ('unassigned', 'approving_owner')),
    CHECK ((assignee_kind = 'unassigned' AND assignee_principal IS NULL)
           OR (assignee_kind = 'approving_owner' AND assignee_principal IS NOT NULL)),
    CHECK (assignee_principal IS NULL OR (typeof(assignee_principal) = 'text'
           AND length(assignee_principal) BETWEEN 1 AND 128
           AND assignee_principal GLOB '[A-Za-z0-9]*'
           AND assignee_principal NOT GLOB '*[^A-Za-z0-9._:-]*'
           AND instr(assignee_principal, char(0)) = 0)),
    CHECK (typeof(created_at_us) = 'integer' AND created_at_us > 0),

    UNIQUE (workspace_id, effect_intent_id),

    FOREIGN KEY (workspace_id, effect_intent_id)
        REFERENCES omnivia_runtime_effect_intents (workspace_id, effect_intent_id)
) WITHOUT ROWID;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_core_local_tasks_insert
BEFORE INSERT ON omnivia_core_local_tasks
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_core_local_tasks')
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
    SELECT RAISE(ABORT, 'omnivia: a Core-local task is recorded once; it is never replaced')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_core_local_tasks
        WHERE workspace_id = NEW.workspace_id AND task_id = NEW.task_id);
    SELECT RAISE(ABORT, 'omnivia: an effect intent creates at most one Core-local task')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_core_local_tasks
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a Core-local task names a task.create intent on the local settlement path')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_intents i
        WHERE i.workspace_id = NEW.workspace_id
          AND i.effect_intent_id = NEW.effect_intent_id
          AND i.effect_kind = 'task.create'
          AND i.settlement_path = 'local_same_database');
    SELECT RAISE(ABORT, 'omnivia: a Core-local task is inserted only after its one unknown issue fact')
    WHERE (SELECT COUNT(*) FROM omnivia_runtime_effect_settlements s
           WHERE s.workspace_id = NEW.workspace_id
             AND s.effect_intent_id = NEW.effect_intent_id) <> 1
       OR NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements s
        WHERE s.workspace_id = NEW.workspace_id
          AND s.effect_intent_id = NEW.effect_intent_id
          AND s.outcome = 'unknown');
    SELECT RAISE(ABORT, 'omnivia: a Core-local task is inserted before its receipt, not after one')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_receipts r
        WHERE r.workspace_id = NEW.workspace_id
          AND r.effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a Core-local task requires the approved, unexpired binding it names')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents b
        JOIN omnivia_runtime_approvals a
          ON a.workspace_id = b.workspace_id AND a.approval_id = b.approval_id
        JOIN omnivia_runtime_approval_decisions d
          ON d.workspace_id = b.workspace_id AND d.approval_id = b.approval_id
         AND d.decision = 'approved'
        JOIN omnivia_runtime_effect_intents i
          ON i.workspace_id = b.workspace_id AND i.effect_intent_id = b.effect_intent_id
        WHERE b.workspace_id = NEW.workspace_id
          AND b.effect_intent_id = NEW.effect_intent_id
          AND b.request_digest = i.request_digest
          AND a.expires_at_us IS NOT NULL
          AND NEW.created_at_us < a.expires_at_us);
    SELECT RAISE(ABORT, 'omnivia: a Core-local task requires an approval with no lifecycle fact')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_lifecycle l
        WHERE l.workspace_id = NEW.workspace_id
          AND l.effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: an approving-owner task binds the principal from the approval decision')
    WHERE NEW.assignee_kind = 'approving_owner'
      AND NEW.assignee_principal IS NOT (
        SELECT d.decided_by FROM omnivia_runtime_approval_decisions d
        JOIN omnivia_runtime_approval_intents b
          ON b.workspace_id = d.workspace_id AND b.approval_id = d.approval_id
        WHERE d.workspace_id = NEW.workspace_id
          AND b.effect_intent_id = NEW.effect_intent_id);
    SELECT RAISE(ABORT, 'omnivia: a Core-local task has no dispatch audit')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_action_dispatch_audit u
        WHERE u.workspace_id = NEW.workspace_id
          AND u.effect_intent_id = NEW.effect_intent_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_core_local_tasks_update
BEFORE UPDATE ON omnivia_core_local_tasks
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_core_local_tasks is append-only; UPDATE is never permitted');
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_core_local_tasks_delete
BEFORE DELETE ON omnivia_core_local_tasks
BEGIN
    SELECT RAISE(ABORT, 'omnivia: omnivia_core_local_tasks is append-only; DELETE is never permitted');
END;
