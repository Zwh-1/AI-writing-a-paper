from copy import deepcopy
from fastapi import HTTPException
from .. import db

VERSION='research.policy.v3'
DEFAULTS={'version':VERSION,'depth':'standard','max_model_responses':18,
    'max_business_tool_calls':24,'max_harness_tool_calls':24,'max_total_tool_calls':48,
    'max_delegations':3,'max_depth':1,'max_concurrency':1,'max_summary_calls':12,
    'max_final_format_repairs':1,'deadline_seconds':900,'checkpoint_snapshot_bytes':96*1024*1024,
    'rpc_frame_bytes':40*1024*1024,'budget_limit':None,'parent_budget_fraction':0.35}

def validate(value):
    if not isinstance(value,dict) or set(value)!=set(DEFAULTS):raise HTTPException(422,'研究策略字段不完整或未知')
    if value['version'] not in ('research.policy.v1','research.policy.v2',VERSION) or value['depth'] not in ('standard','deep','auto'):raise HTTPException(422,'研究模式无效')
    if value['version']=='research.policy.v1' and value['depth']=='auto':raise HTTPException(422,'旧研究协议不支持自动模式')
    for key in ('max_model_responses','max_business_tool_calls','max_harness_tool_calls','max_total_tool_calls','max_delegations','deadline_seconds','checkpoint_snapshot_bytes','rpc_frame_bytes'):
        if type(value[key]) is not int or not 1<=value[key]<=DEFAULTS[key]:raise HTTPException(422,'研究额度超出上限：'+key)
    if type(value['max_summary_calls']) is not int or not 1<=value['max_summary_calls']<=12:raise HTTPException(422,'摘要额度须为1至12次')
    for key in ('max_depth','max_concurrency','max_final_format_repairs'):
        if type(value[key]) is not int or value[key]!=DEFAULTS[key]:raise HTTPException(422,'当前版本不支持修改：'+key)
    limit=value['budget_limit']
    if limit is not None and (type(limit) not in (int,float) or not 0<limit<1e7):raise HTTPException(422,'研究费用上限无效')
    if type(value['parent_budget_fraction']) not in (int,float) or not 0<value['parent_budget_fraction']<=0.35:raise HTTPException(422,'研究预算比例须大于0且不超过35%')
    return value

def settings(pid):
    return validate({**deepcopy(DEFAULTS),**db.setting('research_policy:'+pid,{}),'version':VERSION})

def save(pid,body):
    if not isinstance(body,dict) or set(body)-set(DEFAULTS):raise HTTPException(422,'研究策略包含未知字段')
    result=validate({**settings(pid),**body})
    with db.transaction():
        db.set_setting('research_policy:'+pid,result);db.audit(pid,'research_policy_changed',result)
    return result

def selected(task):
    from ..ai_runtime.policy import frozen
    # Tasks without a frozen research policy retain the historical behavior.
    return frozen(task).get('deepagents') or {**deepcopy(DEFAULTS),'version':'research.policy.v1','depth':'standard'}

def decision(task,*,context=None,manifest=None):
    policy=selected(task)
    if policy['depth']=='auto' and task.get('id') and db.one('SELECT id FROM deepagent_runs WHERE task_id=? LIMIT 1',(task['id'],)):
        return {'enabled':True,'reason':'existing_research_run'}
    result=_decision(task,policy)
    if not result['enabled'] and result['reason']=='no_research_scope' and policy['depth']=='auto' and task.get('kind')=='write':
        source=context or {};source=source.get('context') or source
        if any(source.get(key) for key in ('sources','knowledge_units','project_evidence','evidence','requests')) or (manifest or {}).get('target_snapshot_id'):
            result={'enabled':True,'reason':'prepared_writing_materials'}
    if result['enabled'] and policy['depth']=='auto':
        body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{})
        from . import health
        readiness=health.status()
        if not readiness['installed'] or not readiness['dependency_integrity_verified']:
            return {'enabled':False,'reason':'research_runtime_unavailable'}
        from .. import provider,model_routing
        route=body.get('provider_profile','primary')
        if task.get('kind')=='agent_step':
            session=db.one('SELECT s.profile_id,s.policy_json FROM writing_steps st JOIN writing_sessions s ON s.id=st.session_id WHERE st.id=?',(body.get('step_id'),))
            if session:
                identity=db.loads(session['policy_json'],{}).get('stage_profiles',{}).get('investigate',session['profile_id'])
                profile=db.one('SELECT configuration_json FROM writing_profiles WHERE id=? AND project_id=?',(identity,task['project_id']))
                if profile:route=db.loads(profile['configuration_json'],{}).get('route','primary')
        config=model_routing.config() if route=='gpt' else provider.config()
        if config.get('protocol')=='responses':return {'enabled':False,'reason':'protocol_requires_direct_path'}
    return result

def _decision(task,policy):
    if policy['depth']!='auto':return {'enabled':policy['depth']=='deep','reason':'explicit_'+policy['depth']}
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{})
    kind=task.get('kind');scope=body.get('investigation_context') or {}
    if kind=='deep_research':return {'enabled':True,'reason':'research_request'}
    if kind=='write_paper':return {'enabled':True,'reason':'paper_coordination'}
    if kind=='write':
        operation=body.get('operation','generate')
        if operation in ('polish','translate','compress'):return {'enabled':False,'reason':'focused_text_operation'}
        if scope.get('source_refs') or scope.get('file_refs'):return {'enabled':True,'reason':'writing_with_materials'}
    if kind=='agent_step':
        step=db.one('SELECT stage FROM writing_steps WHERE id=?',(body.get('step_id'),))
        if step and step['stage']=='investigate':
            return {'enabled':True,'reason':'evidence_workflow'}
    if kind=='studio' and body.get('action')=='chat':
        if body.get('asset_ids') or any(ref.get('type')=='asset' for ref in body.get('product_refs',[])):return {'enabled':False,'reason':'asset_chat'}
        agent=body.get('agent_snapshot') or {};capabilities=set(agent.get('capabilities',[]))
        if scope.get('source_refs') or body.get('product_refs') or (body.get('file_ids') and 'document' in capabilities) or (body.get('section_id') and 'document' in capabilities):
            return {'enabled':True,'reason':'assistant_with_materials'}
    return {'enabled':False,'reason':'no_research_scope'}

def enabled(task,*,context=None,manifest=None):return decision(task,context=context,manifest=manifest)['enabled']
