-- Fence the chat context lineage's INSERT (migration 0079).
--
-- 0078 created `omnivia_chat_context_lineage` refusing UPDATE and DELETE by
-- trigger but with no INSERT guard, so a writer without the workspace's write
-- authority could append a lineage row. This adds the fenced INSERT guard every
-- other chat ledger carries (0077's pattern). It is a migration of its own, not an
-- edit to 0078, because a workspace that ran 0078 records that file's checksum.

CREATE TRIGGER IF NOT EXISTS omnivia_guard_chat_context_lineage_insert
BEFORE INSERT ON omnivia_chat_context_lineage
BEGIN
    SELECT RAISE(ABORT, 'omnivia: unguarded INSERT on omnivia_chat_context_lineage')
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
END;
