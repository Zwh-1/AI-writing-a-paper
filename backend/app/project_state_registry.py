"""Ownership and recovery rules for project state stored outside domain tables.

Global credentials, local service/process state and sharing grants are never
portable. Hashed cache/checkpoint keys require an owning project record.
"""
from copy import deepcopy
from . import db

VERSION='project.state.registry.v1'
PROJECT_CONFIG=(
    'project_retrieval:','project_retrieval_aliases:','project_retrieval_mode:',
    'rule_source_precedence:','rule_source_policy:','research_policy:','format:','template:',
    'graph_wiki_enabled:','knowledge_auto_refresh:','knowledge_refresh_mode:','knowledge_refresh_budget:',
    'knowledge_release:','knowledge_release_locked:','reference_knowledge:','retrieval:',
    'expense_policy:','expense_currency:','studio:parsing:','studio:execution:','studio:zotero:',
    'memory_policy:','context_archives:','csv_reading:','frontmatter:','manuscript_features:','writing_flow:',
    'project_rule_skill_summary:','project_skill_bundles:','academic_standards:','figure_policy:',
    'execution_budget_policy:','ai_autopilot_policy:','writing_checks:','rule_candidate_repair:',
    'rule_text_integrity:','retired_rule_ids:','skills:')
PROJECT_RECORDS=('writing_retrieval_receipt:','ai_autopilot:','automatic_writing_readings:',
                 'context_experiment:','context_assessments:','studio:reading:','duplicate_review:',
                 'duplicate_review_head:', 'work_assistant:')
TASK_RECORDS=('document_rule_rebuild:','rule_review_task_receipt:','review_output_density_v2:', 'task_stop:')
HASHED_RECORDS=('paper_work_unit:','paper_check_receipt_v2:','paper_review_scope:',
                'review_batch_plan:','paper_coverage_plan:','writing_blind_packet:')


def _owned(tables,table,identity,pid):
    return any(row.get('id')==identity and row.get('project_id')==pid for row in tables.get(table,[]))


def owner_kind(key,pid,value=None,tables=None):
    if any(key==prefix+pid for prefix in PROJECT_CONFIG):return 'project_configuration'
    if any(key.startswith(prefix+pid+':') for prefix in PROJECT_RECORDS):return 'project_record'
    tables=tables or {}
    for prefix in TASK_RECORDS:
        if key.startswith(prefix) and _owned(tables,'tasks',key[len(prefix):].split(':',1)[0],pid):
            return 'task_checkpoint'
    if key.startswith('paper_work_unit:'):
        if isinstance(value,dict) and value.get('project_id')==pid and _owned(tables,'tasks',value.get('task_id'),pid):
            return 'task_checkpoint'
    elif key.startswith('paper_review_scope:'):
        if isinstance(value,str) and _owned(tables,'writing_verification_runs',value,pid):return 'review_receipt'
    elif key.startswith('paper_check_receipt_v2:'):
        if isinstance(value,dict) and _owned(tables,'generation_runs',value.get('run_id'),pid):return 'review_receipt'
    elif key.startswith(('review_batch_plan:','paper_coverage_plan:')):
        if isinstance(value,dict) and value.get('project_id')==pid and _owned(tables,'tasks',value.get('task_id'),pid):
            return 'task_checkpoint'
        # Older immutable plans predate explicit owner columns. Their prepared
        # requests carry the exact key, which supplies authoritative ownership.
        for row in tables.get('generation_runs',[]):
            metadata=db.loads(row.get('manifest'),{})
            if row.get('project_id')==pid and key in (
                    metadata.get('review_batch_plan_key'),metadata.get('coverage_batch_plan_key')):
                return 'task_checkpoint'
            if key.startswith('paper_coverage_plan:') and isinstance(value,dict) and value.get('node_ids'):
                from .writing_agent.common import digest
                if row.get('project_id')==pid and key=='paper_coverage_plan:'+digest([row['task_id'],row['id'],value['node_ids']]):
                    return 'task_checkpoint'
    elif key.startswith('writing_blind_packet:'):
        if isinstance(value,dict) and value.get('project_id')==pid:return 'project_record'
    elif key.startswith('writing_claim_mapping:'):
        identity=key.partition(':')[2]
        sections={row['id'] for row in tables.get('sections',[]) if row.get('project_id')==pid}
        if any(row.get('id')==identity and row.get('section_id') in sections for row in tables.get('revisions',[])):
            return 'project_record'
    elif key.startswith('material_parse:'):
        if _owned(tables,'files',key.partition(':')[2],pid):return 'file_checkpoint'
    return None


def collect(connection,pid,tables):
    result={}
    for row in connection.execute('SELECT key,value FROM settings'):
        key=row['key'];value=db.loads(row['value'])
        if owner_kind(key,pid,value,tables):result[key]=value
    return result


def restored(key,value):
    result=deepcopy(value)
    if key.startswith('paper_work_unit:') and isinstance(result,dict) and result.get('state')=='running':
        result.update(state='blocked',parent_attempt=None,
                      restored_execution='requires_new_parent_lease',restored_at=db.now())
    return result


def describe(settings,pid,tables):
    return [{'key':key,'kind':owner_kind(key,pid,value,tables),
             'restore':'requires_new_parent_lease' if key.startswith('paper_work_unit:') else 'preserve'}
            for key,value in settings.items() if owner_kind(key,pid,value,tables)]
