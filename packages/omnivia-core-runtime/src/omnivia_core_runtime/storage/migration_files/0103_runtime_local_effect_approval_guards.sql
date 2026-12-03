-- Approval and task-completion guards for the local settlement path (re-refute C1/C4).
--
-- Additive only. 0102 is frozen and pinned in allocation 102, so its issue guard, its
-- allowlist clause and its audit-insert guard are left exactly as they are; this migration
-- adds the inverse facts those guards could not state. It creates no table, edits no
-- existing row and performs no DML.
--
--   the issue guard        a first `unknown` settlement on the local path needs its approval
--                          binding, and an intent whose settlement path is not one of the
--                          two closed values has no issue door at all
--   the commit guard       a `task.create` effect commits only once its task row and its
--                          receipt exist for that intent
--
-- Why the issue guard is needed. 0102 admits a `local_same_database` first `unknown`
-- settlement when the intent's effect kind is allowlisted and it carries no dispatch-audit
-- row. It does not require that the intent is bound to an approval, and `0101`'s rule is
-- approval-scoped for external intents only. So a local `task.create` could be issued with
-- no approval at all and, with the commit guard below absent, committed with no task: the
-- local path would record a governed action nobody approved and no row it claims to have
-- created. The approval binding is the fact the external path derives from `0101`'s audit
-- requirement; on the local path it is required directly here. Whether the bound approval
-- is approved, unexpired, unrevoked and unstopped remains the writer's issue-time recheck
-- (`record_local_effect` and the only caller that composes it, the dedicated local writer);
-- this guard states the structural fact a trigger can see.
--
-- Why the commit guard is needed. `link_effect_applied` appends the `committed` settlement
-- and its `0024` APPLIED link. For a `task.create` effect the write that proves the effect
-- is the insert-only task row, and the retained receipt names it; a `committed` answer
-- without both would be a success claim with nothing behind it. The guard is ordered for
-- the one transaction ADR-056 section 6 requires: the `unknown` issue fact, then the task
-- row, then the receipt, then this `committed` answer -- so by the time it fires, both rows
-- exist. `0023` already refuses a `committed` settlement with no receipt named; the new
-- condition is the task row, which `0023` cannot know about.
--
-- Defence in depth for a malformed path. `0023`'s column is `TEXT NOT NULL` with 0102's
-- closed CHECK, so a NULL or unknown value is not reachable through guarded SQL. The first
-- refusal below still treats that case as refused rather than letting both path clauses
-- fall through: a settlement path this build does not name is never an issue door.
--
-- Every comment in this file sits between statements and never inside one, for the
-- fingerprint-loader reason 0018 states.

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_local_issue_requires_approval
BEFORE INSERT ON omnivia_runtime_effect_settlements
BEGIN
    SELECT RAISE(ABORT, 'omnivia: an effect intent has no declared settlement path')
    WHERE NEW.outcome = 'unknown'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id)
      AND COALESCE((
        SELECT settlement_path FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id), '') NOT IN
          ('externally_dispatched', 'local_same_database');
    SELECT RAISE(ABORT, 'omnivia: a local_same_database issue requires its approval binding')
    WHERE NEW.outcome = 'unknown'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_settlements
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id)
      AND (
        SELECT settlement_path FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id) = 'local_same_database'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_approval_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id);
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_runtime_local_task_commit
BEFORE INSERT ON omnivia_runtime_effect_settlements
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a task.create effect commits only with its task and receipt')
    WHERE NEW.outcome = 'committed'
      AND EXISTS (
        SELECT 1 FROM omnivia_runtime_effect_intents
        WHERE workspace_id = NEW.workspace_id
          AND effect_intent_id = NEW.effect_intent_id
          AND effect_kind = 'task.create')
      AND (NOT EXISTS (
            SELECT 1 FROM omnivia_core_local_tasks
            WHERE workspace_id = NEW.workspace_id
              AND effect_intent_id = NEW.effect_intent_id)
        OR NOT EXISTS (
            SELECT 1 FROM omnivia_runtime_effect_receipts
            WHERE workspace_id = NEW.workspace_id
              AND effect_intent_id = NEW.effect_intent_id));
END;
