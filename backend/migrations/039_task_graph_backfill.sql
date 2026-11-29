-- Backfill graph metadata for tasks created before task.runtime.v1.
UPDATE tasks SET root_task_id=COALESCE(root_task_id,id), task_relation=COALESCE(task_relation,'root'), required=COALESCE(required,1), join_policy=COALESCE(join_policy,'all_required');
UPDATE tasks SET execution_state=CASE status
  WHEN 'queued' THEN 'queued' WHEN 'running' THEN 'running' WHEN 'outcome_unknown' THEN 'outcome_unknown'
  WHEN 'cancelled' THEN 'cancelled' WHEN 'failed' THEN 'failed_known' WHEN 'blocked' THEN 'failed_known'
  WHEN 'budget_blocked' THEN 'failed_known' ELSE 'committed' END
WHERE execution_state='queued' AND status!='queued';
UPDATE tasks SET acceptance_state=CASE status
  WHEN 'succeeded' THEN 'passed' WHEN 'failed' THEN 'failed' WHEN 'blocked' THEN 'blocked'
  WHEN 'outcome_unknown' THEN 'blocked' WHEN 'cancelled' THEN 'blocked' WHEN 'budget_blocked' THEN 'blocked'
  WHEN 'waiting_review' THEN 'human_required' WHEN 'waiting_input' THEN 'pending' WHEN 'incomplete' THEN 'pending'
  ELSE acceptance_state END
WHERE acceptance_state='not_required' AND status!='queued';
CREATE INDEX IF NOT EXISTS idx_tasks_execution_acceptance ON tasks(execution_state,acceptance_state,status);
