"""Host-owned specialist plans and tool boundaries, shared with the SDK worker."""
from .contracts import ResearchStop

ROLES={
    'literature':'按研究问题读取文献原文，保留归属、条件和局限',
    'project':'核对冻结代码快照和已登记运行证据',
    'evidence_critic':'反查候选命题的原文、条件、矛盾与证据不足',
}
CODE_TOOLS={'list_repository','search_code','read_code','resolve_symbol','get_run_evidence'}
SHARED_TOOLS={'get_evidence','load_skill','search_prior_research','read_research_report','send_agent_message','read_agent_messages'}

def specialists(adapter):
    names={tool['function']['name'] for tool in adapter.catalog}
    result=[]
    for role,description in ROLES.items():
        if role=='project' and not adapter.manifest.get('target_snapshot_id'):continue
        allowed=names&(CODE_TOOLS|SHARED_TOOLS) if role=='project' else names-CODE_TOOLS if role=='literature' else names
        if not allowed:continue
        result.append({'name':role,'description':description,'tools':sorted(allowed)})
    return result

def plan(adapter,mode,policy):
    # Frozen v1 checkpoints keep their original model-directed orchestration.
    if policy['version']=='research.policy.v1':return []
    available={item['name'] for item in specialists(adapter)}
    primary='project' if 'project' in available else 'literature'
    roles=[primary]
    if primary=='project' and 'literature' in available and any(item.get('origin_type') in ('source','knowledge_unit','document_reading') for item in adapter.payload.get('evidence_catalog',[])):
        roles.append('literature')
    if 'evidence_critic' in available:roles.append('evidence_critic')
    roles=[role for role in roles if role in available]
    limit=policy['max_delegations']
    if len(roles)>limit and limit>=2 and 'evidence_critic' in roles:
        return [primary,'evidence_critic']
    return roles[:limit]

def committed_roles(run):
    from .. import db
    from . import journal
    roles=[]
    for operation in db.rows("SELECT result_blob FROM deepagent_operations WHERE run_id=? AND purpose='task' AND state='completed' AND resume_segment<?",(run['id'],run['resume_segment'])):
        metadata=journal.read(operation['result_blob']) or {}
        role=metadata.get('delegation',{}).get('role')
        if role:roles.append(role)
    return roles

def validate_call(adapter,packet,*,allow_replay=False):
    """A child can only execute a role admitted by its parent's task tool."""
    from .. import db
    payload=packet['payload'];path=packet['execution_path']
    if payload.get('execution_path',path)!=path:raise ResearchStop('failed','研究工具执行身份不匹配')
    if path=='root':
        if packet['type']=='model.generate' and payload.get('role')!='coordinator':raise ResearchStop('failed','协调者角色不匹配')
        return
    execution=db.one('SELECT * FROM deepagent_executions WHERE run_id=? AND execution_path=?',(packet['run_id'],path))
    if not execution or not execution['delegation_call_id']:raise ResearchStop('failed','子智能体尚未经过委派核准')
    from . import journal
    admitted=False;active=False
    for operation in db.rows("SELECT state,result_blob FROM deepagent_operations WHERE run_id=? AND purpose='task'",(packet['run_id'],)):
        metadata=journal.read(operation['result_blob']) or {}
        if metadata.get('delegation',{}).get('execution_id')==execution['id']:
            admitted=True;active=operation['state']=='running';break
    if not admitted:raise ResearchStop('failed','子智能体尚未经过委派核准')
    if not allow_replay and not active:raise ResearchStop('failed','子智能体委派已结束，不能新增调用')
    if packet['type']=='model.generate' and payload.get('role')!=execution['role']:raise ResearchStop('failed','子智能体角色不匹配')
    allowed=next((set(item['tools']) for item in specialists(adapter) if item['name']==execution['role']),set())
    if packet['type']=='tool.invoke' and payload['name'] not in allowed:raise ResearchStop('failed','工具超出子智能体角色权限')
