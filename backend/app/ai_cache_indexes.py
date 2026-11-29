"""Optional performance indexes and derived projections; raw history stays intact."""
import re

INDEXES = {
    # Metering reads current scalar amounts for every send. Cover these scans
    # so large immutable manifests are never paged in merely to check charges.
    'ai_budget_project_amounts': 'CREATE INDEX IF NOT EXISTS ai_budget_project_amounts ON generation_runs(project_id,status,cost,id,reserved)',
    'ai_budget_task_amounts': 'CREATE INDEX IF NOT EXISTS ai_budget_task_amounts ON generation_runs(project_id,task_id,status,cost,id,reserved)',
    'expense_ledger_project_created': 'CREATE INDEX IF NOT EXISTS expense_ledger_project_created ON generation_runs(project_id,created_at DESC,id)',
    'expense_evidence_project_kind': 'CREATE INDEX IF NOT EXISTS expense_evidence_project_kind ON expense_evidence(project_id,kind,run_id)',
    'expense_group_members': 'CREATE INDEX IF NOT EXISTS expense_group_members ON generation_billing_group_runs(group_id,run_id)',
    'expense_pricing_audit': "CREATE INDEX IF NOT EXISTS expense_pricing_audit ON audit(project_id,action,json_extract(detail,'$.evidence.captured_at')) WHERE action='autopilot_scoped_reference_pricing' AND json_valid(detail)",
    'ai_cache_agent_frame': "CREATE INDEX IF NOT EXISTS ai_cache_agent_frame ON generation_runs(task_id,json_extract(manifest,'$.agent_frame_hash'),created_at DESC) WHERE json_valid(manifest)",
    'ai_cache_task_created': 'CREATE INDEX IF NOT EXISTS ai_cache_task_created ON generation_runs(task_id,created_at DESC)',
    'ai_cache_knowledge_key': "CREATE INDEX IF NOT EXISTS ai_cache_knowledge_key ON generation_runs(project_id,json_extract(manifest,'$.knowledge_cache_key'),created_at DESC) WHERE json_valid(manifest)",
    'ai_cache_outgoing_hash': "CREATE INDEX IF NOT EXISTS ai_cache_outgoing_hash ON generation_runs(project_id,json_extract(manifest,'$.outgoing_context_hash'),created_at DESC) WHERE json_valid(manifest)",
    'ai_cache_project_task': 'CREATE INDEX IF NOT EXISTS ai_cache_project_task ON tasks(project_id,id)',
    'ai_cache_task_parent_revision': "CREATE INDEX IF NOT EXISTS ai_cache_task_parent_revision ON tasks(project_id,json_extract(payload,'$.revision_source_task_id')) WHERE json_valid(payload)",
    'ai_cache_task_parent_source': "CREATE INDEX IF NOT EXISTS ai_cache_task_parent_source ON tasks(project_id,json_extract(payload,'$.source_task_id')) WHERE json_valid(payload)",
    'ai_cache_task_parent_writing': "CREATE INDEX IF NOT EXISTS ai_cache_task_parent_writing ON tasks(project_id,json_extract(payload,'$.writing_task_id')) WHERE json_valid(payload)",
    'ai_cache_run_writing_parent': "CREATE INDEX IF NOT EXISTS ai_cache_run_writing_parent ON generation_runs(project_id,json_extract(manifest,'$.writing_task_id')) WHERE json_valid(manifest)",
    'ai_cache_attempt_health': "CREATE INDEX IF NOT EXISTS ai_cache_attempt_health ON provider_attempts(json_extract(identity,'$.base_url'),json_extract(identity,'$.model'),json_extract(identity,'$.protocol'),json_extract(identity,'$.credential_hash'),updated_at DESC)",
}


def _normalized(sql):
    return re.sub(r'\s+', '', sql.replace('IF NOT EXISTS', '').rstrip(';')).casefold()


def inspect(connection):
    return {'indexes': [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name IN ('generation_runs','tasks','provider_attempts','expense_evidence','audit','generation_billing_group_runs') ORDER BY name")],
            'response_cache_lookup_query_plan': [row[3] for row in connection.execute(
                'EXPLAIN QUERY PLAN SELECT * FROM generation_runs WHERE task_id=? ORDER BY created_at DESC', ('cache-index-check',))],
            'user_version': connection.execute('PRAGMA user_version').fetchone()[0]}


def manage(connection, remove=False):
    connection.execute('BEGIN IMMEDIATE')
    try:
        if (connection.execute("SELECT 1 FROM tasks WHERE status IN ('queued','running') LIMIT 1").fetchone()
                or connection.execute("SELECT 1 FROM generation_runs WHERE status IN ('pending','sent') LIMIT 1").fetchone()):
            raise RuntimeError('Cache index maintenance requires an idle task queue and no in-flight requests')
        from .expense_ledger_cache import manage as ledger_cache
        ledger_cache(connection, remove=remove)
        for name, sql in INDEXES.items():
            existing = connection.execute("SELECT sql FROM sqlite_master WHERE type='index' AND name=?", (name,)).fetchone()
            if existing and _normalized(existing[0]) != _normalized(sql):
                raise RuntimeError('Refusing to modify an index owned by another definition: ' + name)
            connection.execute('DROP INDEX IF EXISTS ' + name if remove else sql)
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    return inspect(connection)
