from .. import db,provider
from ..writing_agent import provider_adapter,profiles
from .contracts import ResearchStop

def check_budget(task,run,policy,amount):
    from ..budget_usage import charge
    limit=policy.get('budget_limit')
    if limit is not None and charge(task['project_id'],manifest_scope={'research_run_id':run['id']})+float(amount)>limit:
        raise ResearchStop('budget_blocked','研究费用上限不足，已保留已读材料与检查点')

def call_frame(task,run,operation,payload,manifest,profile,policy):
    _,cfg,_=profiles.for_session(task['project_id'],profile['id'])
    if cfg['protocol']=='responses':raise ResearchStop('failed','当前Deep研究版本尚未验证Responses工具协议，请选择Chat Completions端点')
    messages=payload['messages'];system='\n'.join(str(m['content']) for m in messages if m['role']=='system')
    messages=[m for m in messages if m['role']!='system']
    # SDK prompts are already assembled, but host frozen skills remain authoritative.
    from ..skill_runtime import enrich
    system,meta=enrich(task,system,'',{**manifest,'stage':'deep_research'})
    meta.update(deepagent_prepared=True,response_contract='chat_envelope.v1',research_run_id=run['id'],
        research_execution_id=operation['execution_id'],research_operation_id=operation['id'],deepagent_operation_id=operation['id'])
    if payload.get('agent_collaboration_receipt_id'):meta['agent_collaboration_receipt_id']=payload['agent_collaboration_receipt_id']
    from .timing import remaining
    seconds=remaining(run,policy)
    if seconds<=0:raise ResearchStop('limited','研究活动执行时限已到')
    meta['research_remaining_seconds']=seconds
    return provider_adapter.call(task,profile,system,{},meta,tools=payload.get('tools',[]),messages=messages)
