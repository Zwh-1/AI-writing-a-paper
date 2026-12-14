"""Explicit host assignments; registering a task never opts it into AI research.

Only real worker entry points belong here. Local workflows and external tool
workflows share lifecycle tracking without acquiring model/tool permissions.
"""
from dataclasses import dataclass
from types import MappingProxyType
from . import db

VERSION = 'task.agent.registry.v1'
ROLES = frozenset({'supervisor', 'local_worker', 'tool_agent', 'rule_agent',
    'document_agent', 'knowledge_agent', 'writing_agent', 'visual_agent', 'research_agent'})
EXECUTIONS = frozenset({'supervisor', 'local_worker', 'domain_agent', 'model_stage'})


@dataclass(frozen=True)
class Workflow:
    role: str
    selection: str = 'always'

    @property
    def execution(self):
        return 'local_worker' if self.role == 'local_worker' else 'domain_agent'


def _catalog(groups):
    result = {}
    for role, names in groups:
        if role not in ROLES - {'supervisor'}:
            raise ValueError('Invalid workflow role: ' + role)
        for name in names.split():
            if name in result:
                raise ValueError('Duplicate workflow: ' + name)
            result[name] = Workflow(role)
    return result


_workflows = _catalog([
    ('local_worker', 'parse ocr_local ocr_local_batch knowledge_index evidence_knowledge_build '
        'knowledge_export knowledge_bundle_export export backup extract_rules review memory_consolidate '
        'agent_capture agent_registered_check mcp_setup mcp_catalog '
        'advanced_index advanced_benchmark advanced_statistics advanced_screenshot advanced_execute '
        'advanced_model_download advanced_office advanced_http_test advanced_sandbox_install advanced_objects advanced_tables'),
    ('rule_agent', 'materials_rules_autopilot autopilot_exception_repair rules_ai rule_document_rebuild rule_skill_summary'),
    ('document_agent', 'material_summary material_summary_batch literature_refresh ocr'),
    ('knowledge_agent', 'graph_wiki_build knowledge_refresh knowledge_synthesize knowledge_answer '
        'knowledge_query knowledge_maintenance knowledge_assess knowledge_semantic_check knowledge_compare '
        'knowledge_graphrag_build knowledge_graphrag_query'),
    ('writing_agent', 'paper_plan paper_plan_review paper_plan_prepare paper_plan_check write_paper agent_step agent_paper_review write_paper_review agent_joint_review '
        'writing_diagnostic writing_diagnostic_review writing_real_diagnostic_review writing_position_swap'),
    ('visual_agent', 'paper_visual paper_image visual'),
    ('research_agent', 'deep_research semantic_review support_check quality_case outline_ai project_brief'),
    ('writing_agent', 'outline_candidate_v2'),
    ('tool_agent', 'mcp_call mcp_free_operation'),
])
_workflows.update(write=Workflow('writing_agent', 'editing'), studio=Workflow('research_agent', 'studio'))
WORKFLOWS = MappingProxyType(_workflows)
DIRECT = frozenset({'provider_probe', 'provider_image_probe', 'mcp_authorize'})
STUDIO = MappingProxyType({
    **_catalog([
        ('local_worker', 'latex metadata_graph execute install_execution'),
        ('tool_agent', 'parse import_url zotero webpage'),
        ('document_agent', 'guide translate'), ('research_agent', 'literature'),
        ('writing_agent', 'note complete comment_reply'),
    ]),
    'chat': Workflow('research_agent', 'scoped'),
    'abstract': Workflow('document_agent', 'scoped'),
})


def _input_size(task, body):
    # Frozen skills, memory, agent configuration and navigation receipts are
    # control metadata; their size must not delegate a short text edit/chat.
    size = sum(len(body[k]) for k in ('text', 'instruction', 'question', 'content')
        if isinstance(body.get(k), str))
    if body.get('section_id'):
        row = db.one('SELECT length(r.text) n FROM sections s JOIN revisions r ON r.id=s.current_revision_id '
            'WHERE s.id=? AND s.project_id=?', (body['section_id'], task['project_id']))
        size += (row['n'] or 0) if row else 0
    if body.get('message_id'):
        row = db.one('SELECT data FROM studio_records WHERE id=? AND project_id=?',
            (body['message_id'], task['project_id']))
        text = db.loads(row['data'], {}).get('text', '') if row else ''
        size += len(text) if isinstance(text, str) else 0
    if body.get('reference_id') and body.get('action')=='abstract':
        row=db.one('SELECT metadata FROM bibliography WHERE id=? AND project_id=?',
            (body['reference_id'],task['project_id']))
        text=db.loads(row['metadata'],{}).get('abstract','') if row else ''
        size += len(text) if isinstance(text,str) else 0
    return size


def select(task, body, policy):
    kind = task['kind']
    if kind in DIRECT:
        return {'required': False, 'reason': 'single_external_operation'}
    spec = WORKFLOWS.get(kind)
    if spec is None:
        return {'required': False, 'reason': 'unregistered_workflow'}
    if spec.selection == 'studio':
        spec = STUDIO.get(body.get('action') or 'chat')
        if spec is None:
            return {'required': False, 'reason': 'unregistered_workflow'}
    reason = 'long_workflow'
    if spec.selection == 'editing' and body.get('operation', 'generate') not in ('polish', 'translate', 'compress'):
        reason = 'chapter_workflow'
    elif spec.selection in ('editing', 'scoped'):
        capabilities = (body.get('agent_snapshot') or {}).get('capabilities')
        def permitted(capability):
            return capabilities is None or capability in capabilities
        scope = body.get('investigation_context') or {}
        resources = (permitted('document') and (body.get('file_ids') or body.get('section_id') or scope.get('file_refs') or scope.get('source_refs'))
            or body.get('product_refs') or permitted('assets') and body.get('asset_ids')
            or permitted('notes') and body.get('note_ids'))
        knowledge = body.get('use_knowledge') and permitted('knowledge')
        if kind == 'studio' and (resources or knowledge):
            reason = 'assistant_workflow'
        elif (_input_size(task, body) >= policy['large_input_characters'] or
              any(isinstance(body.get(k), list) and len(body[k]) > 1
                  for k in ('file_ids', 'asset_ids', 'product_refs', 'source_refs', 'target_node_ids'))):
            reason = 'large_input'
        else:
            return {'required': False, 'reason': 'short_task'}
    return {'required': True, 'reason': reason, 'role': spec.role, 'execution': spec.execution}
