-- R151: the cancellation lineage the deterministic summary's own budget stop settles under,
-- and a pending-stop exclusion on summary slot releases (migration 0109).
--
-- Additive in effect: no table, index or column is created, altered or dropped, and no
-- DML is performed. Migrations 0036, 0107 and 0108 stay byte-immutable.
--
-- 1. `omnivia_guard_job_terminal_observations_insert`, last defined by 0036, is replaced
-- by a restatement whose every refusal is 0036's, unchanged, but one: a `cancelled`
-- observation that neither an accepted `job.cancel` control nor an accepted
-- `workflow.control` cancellation explains may also be admitted by the settlement of a
-- deterministic summary Run's own budget stop -- and by nothing else. All together:
--
--   * the job carries a `workflow` Run sealed under exactly the Workspace Activity
--     Summary plan and bound (append-only, 0035) to exactly the candidate release
--     material: its policy, execution profile and single component implementation
--     digests, no resource binding and no model policy; with a frozen summary execution
--     budget under that candidate policy whose limits are exactly the policy's (0108);
--   * that binding repeats no top-level member name, compared as decoded (so an escaped
--     spelling is a repeat too), and holds the component pins as an object and the
--     resource bindings as an array. 0035 stores a repeated name, SQLite's path reads
--     take its first value where `json.loads` takes the last, and they return a string
--     holding an object's or array's text as that very text. The component pins need no
--     nested count: their exact-text comparison renders every member of the object;
--   * that binding's `releaseRef` has the shape `is_adopted_summary_release` requires:
--     one such member, an object of exactly `releaseId` and `manifestIdentity`, the first
--     an Identifier (1..128, `[A-Za-z0-9][A-Za-z0-9._:-]*`) and the second
--     `sha256:<64 lowercase hex>`, both text whose character length is their byte length
--     (an escaped NUL ends `length` and GLOB early, and that comparison is what refuses
--     it). This is shape only. A well-formed releaseRef naming any other release is
--     admitted here exactly as the service admits it: storage keeps no release store, and
--     the first binding is the only record (trust on first binding). No signature is
--     re-verified, and JCS canonical spelling stays the service reader's proof;
--   * no effect of the Run is still an obligation, read as `runtime_effect_head` reads
--     it: an intent carrying an `unknown` settlement whose chain does not end in exactly
--     one leaf of its own intent answered `committed` or `not_committed`. An unknown
--     superseded by one such answer is settled and admissible; an unresolved or branched
--     chain refuses. (A leaf only a cycle reaches also counts, which can only refuse more.)
--   * the Run's stop request is that Run's own budget stop: the identifier and audit
--     reference derived from the workspace and Run, requested by `core-service`, for one
--     of the four `summary.<limit>` reasons, with that audit a succeeded
--     `summary.execution.budget` event by `core-service` at the request's own instant;
--   * its outcome is `accepted`, carries the request's reason, and names the Run's own
--     derived settlement audit: a succeeded `summary.execution.budget.settlement` event by
--     `core-service`, at the same instant as the outcome and this observation, so the
--     request audit and actor stay immutable and the settlement has its own truthful time;
--   * the accounting still states the limit: a content refusal recorded for the Run, or
--     the attempt allowance spent (the window reasons are proved by the service's clock);
--   * at least one local execution entered the Run, every entered execution proved its
--     0107 exit, and none exited after this observation's instant; and
--   * the observation's reason is the stop's, and the previous-observation bound holds.
--
-- A user stop, an operator stop, a stop whose identifier, audit, principal, reason or
-- instants differ, an outcome that kept the request's audit, a v1 or unbudgeted Run, a
-- Run with an unexited or no entered execution, and a foreign Run's lineage are refused
-- exactly as an unrelated `job.cancel` control always was.
--
-- 2. A new trigger refuses a summary slot release while its Run carries any unsettled
-- stop, alongside 0107's release guard (which still requires a terminal Run and every
-- entered exit). A Run closed by another terminal writer while a stop is pending keeps
-- its slot. Chat B2 releases are untouched.
--
-- Every comment in this file sits between statements and never inside one, for the same
-- fingerprint-loader reason 0018 states.

DROP TRIGGER omnivia_guard_job_terminal_observations_insert;

CREATE TRIGGER omnivia_guard_job_terminal_observations_insert
BEFORE INSERT ON omnivia_job_terminal_observations
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_job_terminal_observations')
    WHERE omnivia_service_writer() IS NOT 1
       OR NEW.provenance_kind <> 'service_committed'
       OR NOT EXISTS (
            SELECT 1 FROM omnivia_mutation_guard g
            JOIN omnivia_workspace_state s ON s.singleton = 1
            JOIN omnivia_workspace_lease l ON l.singleton = 1
            WHERE g.singleton = 1 AND g.fencing_generation = s.fencing_generation
              AND g.workspace_id = s.workspace_id
              AND l.fencing_generation = g.fencing_generation
              AND l.workspace_id = g.workspace_id
              AND l.service_instance_id = g.service_instance_id
              AND l.lifecycle IN ('acquiring', 'held', 'draining')
              AND NEW.fencing_generation = g.fencing_generation
       )
       OR NEW.workspace_id IS NOT (
            SELECT workspace_id FROM omnivia_workspace_state WHERE singleton = 1
       );
    SELECT RAISE(ABORT, 'omnivia: terminal observation number must be contiguous')
    WHERE NEW.terminal_observation_number IS NOT (
        SELECT COALESCE(MAX(terminal_observation_number), 0) + 1
        FROM omnivia_job_terminal_observations
        WHERE workspace_id = NEW.workspace_id AND job_id = NEW.job_id
    );
    SELECT RAISE(ABORT, 'omnivia: terminal observation time must not regress')
    WHERE NEW.terminal_observation_number > 1
      AND NEW.finished_at_us < (
        SELECT finished_at_us FROM omnivia_job_terminal_observations
        WHERE workspace_id = NEW.workspace_id AND job_id = NEW.job_id
          AND terminal_observation_number = NEW.terminal_observation_number - 1
      );
    SELECT RAISE(ABORT, 'omnivia: terminal observation does not match scheduler and final event')
    WHERE NOT EXISTS (
        SELECT 1 FROM omnivia_durable_jobs j
        JOIN omnivia_job_events e ON e.job_id = j.job_id
        WHERE j.job_id = NEW.job_id AND j.state = NEW.terminal_state
          AND e.workspace_id = NEW.workspace_id AND e.state = NEW.terminal_state
          AND e.occurred_at_us = NEW.finished_at_us
          AND e.sequence = (
              SELECT MAX(e2.sequence) FROM omnivia_job_events e2
              WHERE e2.workspace_id = NEW.workspace_id AND e2.job_id = NEW.job_id
          )
    );
    SELECT RAISE(ABORT, 'omnivia: terminal observation attempt history is inconsistent')
    WHERE (NEW.terminal_state IN ('succeeded', 'failed') AND NOT EXISTS (
            SELECT 1 FROM omnivia_job_attempts a
            WHERE a.workspace_id = NEW.workspace_id AND a.job_id = NEW.job_id
              AND a.attempt_number = NEW.attempt_number
              AND a.attempt_number = (
                  SELECT MAX(a2.attempt_number) FROM omnivia_job_attempts a2
                  WHERE a2.workspace_id = NEW.workspace_id AND a2.job_id = NEW.job_id
              )
              AND a.state = NEW.terminal_state
              AND a.finished_at_us = NEW.finished_at_us
          ))
       OR (NEW.terminal_state = 'cancelled' AND (
            (NOT EXISTS (
                SELECT 1 FROM omnivia_job_attempts a3
                WHERE a3.workspace_id = NEW.workspace_id AND a3.job_id = NEW.job_id
             ) AND NEW.attempt_number IS NOT NULL)
            OR (EXISTS (
                SELECT 1 FROM omnivia_job_attempts a4
                WHERE a4.workspace_id = NEW.workspace_id AND a4.job_id = NEW.job_id
             ) AND NOT EXISTS (
                SELECT 1 FROM omnivia_job_attempts a5
                WHERE a5.workspace_id = NEW.workspace_id AND a5.job_id = NEW.job_id
                  AND a5.attempt_number = NEW.attempt_number
                  AND a5.attempt_number = (
                      SELECT MAX(a6.attempt_number) FROM omnivia_job_attempts a6
                      WHERE a6.workspace_id = NEW.workspace_id AND a6.job_id = NEW.job_id
                  )
                  AND a5.state = 'cancelled'
                  AND a5.finished_at_us = NEW.finished_at_us
             ))
          ));
    SELECT RAISE(ABORT, 'omnivia: terminal observation does not follow accepted recovery')
    WHERE NEW.terminal_observation_number > 1
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_application_job_controls c
        WHERE c.workspace_id = NEW.workspace_id AND c.job_id = NEW.job_id
          AND ((c.operation = 'job.retry'
                AND c.disposition IN ('retry_scheduled', 'resume_scheduled')
                AND c.source_terminal_observation_number = NEW.terminal_observation_number - 1)
               OR (c.control_kind = 'system'
                   AND c.operation = 'system.recovery'
                   AND c.disposition = 'recovery_requeued'))
          AND EXISTS (
              SELECT 1 FROM omnivia_job_events q
              WHERE q.workspace_id = NEW.workspace_id AND q.job_id = NEW.job_id
                AND q.state = 'queued' AND q.occurred_at_us = c.settled_at_us
          )
      );
    SELECT RAISE(ABORT, 'omnivia: cancelled observation has no accepted cancellation control')
    WHERE NEW.terminal_state = 'cancelled'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_application_job_controls c
        WHERE c.workspace_id = NEW.workspace_id AND c.job_id = NEW.job_id
          AND c.operation = 'job.cancel'
          AND c.disposition = 'cancellation_requested'
          AND c.settled_at_us <= NEW.finished_at_us
          AND (NEW.terminal_observation_number = 1 OR c.settled_at_us >= (
              SELECT o.finished_at_us FROM omnivia_job_terminal_observations o
              WHERE o.workspace_id = NEW.workspace_id AND o.job_id = NEW.job_id
                AND o.terminal_observation_number = NEW.terminal_observation_number - 1
          ))
      )
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_runs r
        JOIN omnivia_runtime_stop_requests q
          ON q.workspace_id = r.workspace_id AND q.run_id = r.run_id
        JOIN omnivia_runtime_stop_outcomes s
          ON s.workspace_id = q.workspace_id AND s.stop_request_id = q.stop_request_id
        JOIN omnivia_idempotency_claims c
          ON c.claim_id = q.stop_request_id AND c.workspace_id = q.workspace_id
        JOIN omnivia_application_audit_events a
          ON a.audit_ref = q.audit_ref AND a.workspace_id = q.workspace_id
        WHERE r.workspace_id = NEW.workspace_id AND r.job_id = NEW.job_id
          AND r.definition_kind = 'workflow'
          AND s.outcome = 'accepted'
          AND s.audit_ref = q.audit_ref
          AND s.reason = q.reason
          AND c.operation = 'workflow.control'
          AND c.audit_ref = q.audit_ref
          AND c.principal_id = q.requested_by
          AND a.operation = 'workflow.control'
          AND a.purpose = 'workflow_control'
          AND a.principal_id = q.requested_by
          AND a.outcome_class = 'succeeded'
          AND a.error_code IS NULL
          AND a.recorded_at_us = NEW.finished_at_us
          AND q.requested_at_us = NEW.finished_at_us
          AND s.completed_at_us = NEW.finished_at_us
          AND NEW.cancellation_reason = q.reason
          AND (NEW.terminal_observation_number = 1 OR q.requested_at_us >= (
              SELECT o.finished_at_us FROM omnivia_job_terminal_observations o
              WHERE o.workspace_id = NEW.workspace_id AND o.job_id = NEW.job_id
                AND o.terminal_observation_number = NEW.terminal_observation_number - 1
          ))
      )
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_runtime_runs r
        JOIN omnivia_runtime_stop_requests q
          ON q.workspace_id = r.workspace_id AND q.run_id = r.run_id
        JOIN omnivia_runtime_stop_outcomes s
          ON s.workspace_id = q.workspace_id AND s.stop_request_id = q.stop_request_id
        JOIN omnivia_application_audit_events a
          ON a.audit_ref = q.audit_ref AND a.workspace_id = q.workspace_id
        JOIN omnivia_application_audit_events z
          ON z.audit_ref = s.audit_ref AND z.workspace_id = q.workspace_id
        JOIN omnivia_summary_execution_budgets b
          ON b.workspace_id = r.workspace_id AND b.run_id = r.run_id
        JOIN omnivia_summary_budget_policies p
          ON p.policy_digest = b.policy_digest
         AND p.execution_window_ms = b.execution_window_ms
         AND p.attempt_limit = b.attempt_limit
         AND p.content_limit_bytes = b.content_limit_bytes
        JOIN omnivia_workflow_runs w
          ON w.workspace_id = r.workspace_id AND w.run_id = r.run_id
        JOIN omnivia_workflow_runtime_bindings wb
          ON wb.workspace_id = r.workspace_id AND wb.run_id = r.run_id
        WHERE r.workspace_id = NEW.workspace_id AND r.job_id = NEW.job_id
          AND r.definition_kind = 'workflow'
          AND w.plan_hash = 'sha256:2d21ea65f2f438d0a224eb9f3141187aa0770d84ab4e174758a8de23b936aca7'
          AND b.policy_digest = 'sha256:e080843ae8e6266657a2cdbe8613dd94548c25d5d0b89f82d6f7a293d2aaebec'
          AND NOT EXISTS (
              SELECT 1 FROM json_each(wb.binding_json) m
              GROUP BY m.key HAVING COUNT(*) > 1)
          AND json_extract(wb.binding_json, '$.effectivePolicyDigest') = b.policy_digest
          AND json_extract(wb.binding_json, '$.executionProfileDigest')
              = 'sha256:bdcb13c148cb835a2a5473d5f488bb24d144216982dc7d18dcf4aeb7e275a42a'
          AND json_type(wb.binding_json, '$.componentImplementationDigests') = 'object'
          AND json_extract(wb.binding_json, '$.componentImplementationDigests')
              = '{"workspace.activity.summary.write":"sha256:c7cde3e102c3b0919f3d8f8a91da3b9cb28a1cc662ed19d9ceef6cc2c230a975"}'
          AND json_type(wb.binding_json, '$.resourceBindingSnapshots') = 'array'
          AND json_extract(wb.binding_json, '$.resourceBindingSnapshots') = '[]'
          AND json_type(wb.binding_json, '$.modelPolicySnapshotRef') IS NULL
          AND json_type(wb.binding_json, '$.releaseRef') = 'object'
          AND (SELECT COUNT(*) FROM json_each(wb.binding_json, '$.releaseRef')) = 2
          AND EXISTS (
              SELECT 1 FROM json_each(wb.binding_json, '$.releaseRef') k
              WHERE k.key = 'releaseId' AND k.type = 'text'
                AND length(k.value) BETWEEN 1 AND 128
                AND length(k.value) = length(CAST(k.value AS BLOB))
                AND k.value GLOB '[A-Za-z0-9]*'
                AND k.value NOT GLOB '*[^A-Za-z0-9._:-]*')
          AND EXISTS (
              SELECT 1 FROM json_each(wb.binding_json, '$.releaseRef') k
              WHERE k.key = 'manifestIdentity' AND k.type = 'text'
                AND length(k.value) = 71
                AND length(CAST(k.value AS BLOB)) = 71
                AND substr(k.value, 1, 7) = 'sha256:'
                AND substr(k.value, 8) NOT GLOB '*[^0-9a-f]*')
          AND NOT EXISTS (
              SELECT 1 FROM omnivia_runtime_effect_intents i
              WHERE i.workspace_id = r.workspace_id AND i.run_id = r.run_id
                AND EXISTS (
                  SELECT 1 FROM omnivia_runtime_effect_settlements u
                  WHERE u.workspace_id = i.workspace_id
                    AND u.effect_intent_id = i.effect_intent_id AND u.outcome = 'unknown')
                AND ((SELECT COUNT(*) FROM omnivia_runtime_effect_settlements l
                      WHERE l.workspace_id = i.workspace_id
                        AND l.effect_intent_id = i.effect_intent_id
                        AND NOT EXISTS (
                          SELECT 1 FROM omnivia_runtime_effect_reconciliations k
                          WHERE k.workspace_id = l.workspace_id
                            AND k.source_effect_settlement_id = l.effect_settlement_id)) <> 1
                  OR EXISTS (
                    SELECT 1 FROM omnivia_runtime_effect_settlements l
                    WHERE l.workspace_id = i.workspace_id
                      AND l.effect_intent_id = i.effect_intent_id
                      AND l.outcome NOT IN ('committed', 'not_committed')
                      AND NOT EXISTS (
                        SELECT 1 FROM omnivia_runtime_effect_reconciliations k
                        WHERE k.workspace_id = l.workspace_id
                          AND k.source_effect_settlement_id = l.effect_settlement_id))
                  OR EXISTS (
                    SELECT 1 FROM omnivia_runtime_effect_settlements l
                    JOIN omnivia_runtime_effect_reconciliations k
                      ON k.workspace_id = l.workspace_id
                     AND k.source_effect_settlement_id = l.effect_settlement_id
                    WHERE l.workspace_id = i.workspace_id
                      AND l.effect_intent_id = i.effect_intent_id
                      AND NOT EXISTS (
                        SELECT 1 FROM omnivia_runtime_effect_settlements t
                        WHERE t.workspace_id = k.workspace_id
                          AND t.effect_settlement_id = k.resulting_effect_settlement_id
                          AND t.effect_intent_id = i.effect_intent_id))))
          AND q.stop_request_id = 'stop-summary-budget-'
              || substr(omnivia_sha256_hex(r.workspace_id || char(31) || r.run_id), 1, 48)
          AND q.audit_ref = 'aud-summary-budget-'
              || substr(omnivia_sha256_hex(r.workspace_id || char(31) || r.run_id), 1, 48)
          AND s.audit_ref = 'aud-summary-budget-settled-'
              || substr(omnivia_sha256_hex(r.workspace_id || char(31) || r.run_id), 1, 48)
          AND q.requested_by = 'core-service'
          AND q.reason IN ('summary.execution_window_expired', 'summary.clock_continuity_lost',
                           'summary.attempts_exhausted', 'summary.content_budget_exceeded')
          AND s.outcome = 'accepted'
          AND s.reason = q.reason
          AND a.principal_id = 'core-service'
          AND a.operation = 'summary.execution.budget'
          AND a.purpose = 'summary.execution.budget'
          AND a.outcome_class = 'succeeded'
          AND a.error_code IS NULL
          AND a.recorded_at_us = q.requested_at_us
          AND z.principal_id = 'core-service'
          AND z.operation = 'summary.execution.budget.settlement'
          AND z.purpose = 'summary.execution.budget.settlement'
          AND z.outcome_class = 'succeeded'
          AND z.error_code IS NULL
          AND z.recorded_at_us = NEW.finished_at_us
          AND s.completed_at_us = NEW.finished_at_us
          AND q.requested_at_us <= NEW.finished_at_us
          AND NEW.cancellation_reason = q.reason
          AND (q.reason <> 'summary.content_budget_exceeded' OR EXISTS (
              SELECT 1 FROM omnivia_summary_execution_observations o
              WHERE o.workspace_id = r.workspace_id AND o.run_id = r.run_id
                AND o.decision = 'refused_content_budget'))
          AND (q.reason <> 'summary.attempts_exhausted' OR (
              SELECT COUNT(*) FROM omnivia_summary_execution_attempts x
              WHERE x.workspace_id = r.workspace_id AND x.run_id = r.run_id) >= b.attempt_limit)
          AND EXISTS (
              SELECT 1 FROM omnivia_workspace_execution_entries e
              WHERE e.workspace_id = r.workspace_id AND e.run_id = r.run_id)
          AND NOT EXISTS (
              SELECT 1 FROM omnivia_workspace_execution_entries e
              WHERE e.workspace_id = r.workspace_id AND e.run_id = r.run_id
                AND NOT EXISTS (
                  SELECT 1 FROM omnivia_workspace_execution_exits x
                  WHERE x.workspace_id = e.workspace_id
                    AND x.exit_token_digest = e.exit_token_digest))
          AND NOT EXISTS (
              SELECT 1 FROM omnivia_workspace_execution_entries e
              JOIN omnivia_workspace_execution_exits x
                ON x.workspace_id = e.workspace_id AND x.exit_token_digest = e.exit_token_digest
              WHERE e.workspace_id = r.workspace_id AND e.run_id = r.run_id
                AND x.exited_at_us > NEW.finished_at_us)
          AND (NEW.terminal_observation_number = 1 OR q.requested_at_us >= (
              SELECT o.finished_at_us FROM omnivia_job_terminal_observations o
              WHERE o.workspace_id = NEW.workspace_id AND o.job_id = NEW.job_id
                AND o.terminal_observation_number = NEW.terminal_observation_number - 1
          ))
      );
    SELECT RAISE(ABORT, 'omnivia: terminal success result kind does not match job metadata')
    WHERE NEW.terminal_state = 'succeeded'
      AND EXISTS (
        SELECT 1 FROM omnivia_job_application_metadata m
        WHERE m.workspace_id = NEW.workspace_id AND m.job_id = NEW.job_id
          AND m.terminal_result_kind IS NOT NULL
          AND m.terminal_result_kind <> NEW.result_kind
      );
    SELECT RAISE(ABORT, 'omnivia: terminal failure must repeat the final attempt error')
    WHERE NEW.terminal_state = 'failed'
      AND NOT EXISTS (
        SELECT 1 FROM omnivia_job_attempts a
        WHERE a.workspace_id = NEW.workspace_id AND a.job_id = NEW.job_id
          AND a.attempt_number = NEW.attempt_number
          AND a.error_json = NEW.error_json
      );
END;

CREATE TRIGGER IF NOT EXISTS omnivia_guard_workspace_execution_slot_releases_summary_stop
BEFORE INSERT ON omnivia_workspace_execution_slot_releases
WHEN (SELECT workload_kind FROM omnivia_workspace_execution_slots
      WHERE workspace_id = NEW.workspace_id AND run_id = NEW.run_id)
     = 'workspace_activity_summary'
BEGIN
    SELECT RAISE(ABORT, 'omnivia: a summary slot is not released while its Run carries an unsettled stop')
    WHERE EXISTS (
        SELECT 1 FROM omnivia_runtime_stop_requests q
        WHERE q.workspace_id = NEW.workspace_id AND q.run_id = NEW.run_id
          AND NOT EXISTS (
            SELECT 1 FROM omnivia_runtime_stop_outcomes o
            WHERE o.workspace_id = q.workspace_id AND o.stop_request_id = q.stop_request_id));
END;
