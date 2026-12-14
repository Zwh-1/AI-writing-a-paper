"""Domain subagents for long business tasks, independent of research depth.

The supervisor assigns registered business workflows and bounded model stages.
Each agent receives an isolated Context, keeps the parent's lease and budget,
and publishes durable state through the existing task event journal. Local
workers execute deterministic workflows without introducing model requests.
"""
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
import hashlib
import time
from . import db

VERSION='task.agents.v3'
LEGACY_POLICY={'version':'task.agents.v1','large_input_characters':12000,'max_depth':6}
from .agent_collaboration import LIMITS
from . import task_agent_registry as registry
COLLABORATION_POLICY={**LEGACY_POLICY,'version':'task.agents.v2','collaboration':dict(LIMITS)}
POLICY={**COLLABORATION_POLICY,'version':VERSION,'registry':registry.VERSION}
CURRENT=ContextVar('domain_task_agent',default=None)
EVENT='subagent'
LOCAL_KINDS=frozenset({'parse','ocr_local','ocr_local_batch','knowledge_index',
    'evidence_knowledge_build','knowledge_export','knowledge_bundle_export','export',
    'backup','extract_rules','review','agent_capture','agent_registered_check',
    'model_install','provider_install','mcp_setup','mcp_catalog'})
LONG_KINDS=frozenset({
    'paper_plan','paper_plan_review','paper_plan_prepare','paper_plan_check',
    'write_paper','material_summary','materials_rules_autopilot','autopilot_exception_repair',
    'rules_ai','rule_document_rebuild','literature_refresh','graph_wiki_build',
    'knowledge_refresh','knowledge_synthesize','knowledge_answer','knowledge_query',
    'knowledge_maintenance','knowledge_assess','knowledge_semantic_check','knowledge_compare',
    'knowledge_graphrag_build','knowledge_graphrag_query','deep_research',
    'semantic_review','support_check','outline_candidate_v2','writing_diagnostic','writing_numeric_benchmark',
    'writing_diagnostic_comparison','writing_disagreement','writing_arbitration',
    'writing_policy_evaluation','writing_blind_score','writing_real_diagnostic',
    'writing_real_diagnostic_review','writing_position_swap','agent_paper_review',
    'quality_case','paper_visual','paper_image','outline_ai','project_brief',*LOCAL_KINDS})
QUICK_KINDS=frozenset({'provider_probe','provider_image_probe','mcp_authorize'})


def validate(policy):
    if not isinstance(policy,dict) or policy not in (POLICY,COLLABORATION_POLICY,LEGACY_POLICY) or any(type(policy.get(k)) is not int for k in ('large_input_characters','max_depth')) or ('collaboration' in policy and any(type(v) is not int for v in policy['collaboration'].values())):
        from fastapi import HTTPException
        raise HTTPException(422,'长任务子智能体策略只能由服务端生成')
    return policy


def role(task):
    kind=task['kind']
    if kind in LOCAL_KINDS:return 'local_worker'
    if kind.startswith('mcp_'):return 'tool_agent'
    if 'rule' in kind:return 'rule_agent'
    if kind in ('material_summary','literature_refresh','ocr'):return 'document_agent'
    if kind.startswith(('knowledge_','graph_')):return 'knowledge_agent'
    if kind.startswith(('write','writing_','agent_')):return 'writing_agent'
    if kind in ('paper_visual','paper_image'):return 'visual_agent'
    return 'research_agent'


def assignment(task):
    from .ai_runtime.policy import frozen
    policy=frozen(task).get('task_agents')
    if not policy:return {'required':False,'reason':'historical_protocol'}
    validate(policy)
    from .ai_runtime.policy import payload
    kind=task['kind'];body=payload(task) or {}
    if policy['version']==VERSION:return registry.select(task,body,policy)
    # v1/v2 tasks retain their frozen assignment semantics on recovery.
    if kind in QUICK_KINDS:return {'required':False,'reason':'single_external_operation'}
    if kind in LONG_KINDS or kind.startswith('advanced_'):
        return {'required':True,'reason':'long_workflow','role':role(task)}
    if kind=='agent_step':return {'required':True,'reason':'writing_stage','role':'writing_agent'}
    if kind=='write' and body.get('operation','generate') not in ('polish','translate','compress'):
        return {'required':True,'reason':'chapter_workflow','role':'writing_agent'}
    if kind=='studio' and body.get('action') not in ('chat',None):
        return {'required':True,'reason':'studio_workflow','role':'research_agent'}
    if kind=='studio' and (body.get('use_knowledge') or (body.get('agent_snapshot') or {}).get('capabilities')):
        return {'required':True,'reason':'assistant_workflow','role':'research_agent'}
    many=any(isinstance(body.get(key),list) and len(body[key])>1 for key in ('file_ids','asset_ids','product_refs','source_refs','target_node_ids'))
    size=len(db.dumps(body));sid=body.get('section_id')
    if sid:
        text=db.one('SELECT length(r.text) n FROM sections s JOIN revisions r ON r.id=s.current_revision_id WHERE s.id=? AND s.project_id=?',(sid,task['project_id']))
        size+=text['n'] if text else 0
    if kind=='studio' and body.get('message_id'):
        message=db.one('SELECT data FROM studio_records WHERE id=? AND project_id=?',(body['message_id'],task['project_id']))
        if message:size+=len(message['data'])
    if many or size>=policy['large_input_characters']:
        return {'required':True,'reason':'large_input','role':role(task)}
    if kind in ('studio','write'):return {'required':False,'reason':'short_task'}
    # Historical v1/v2 tasks retain their original catch-all on recovery.
    return {'required':True,'reason':'domain_workflow','role':role(task)}


def _key(task,parent,key):
    from .ai_runtime.policy import frozen
    version=(frozen(task).get('task_agents') or LEGACY_POLICY)['version']
    return hashlib.sha256(db.dumps([version,task['id'],parent,key]).encode()).hexdigest()


def collaborative(task):
    from .ai_runtime.policy import frozen
    return (frozen(task).get('task_agents') or {}).get('version') in (COLLABORATION_POLICY['version'],VERSION)


def assert_active(task):
    from .task_transitions import assert_current
    row=db.one('SELECT project_id,kind FROM tasks WHERE id=?',(task['id'],))
    if not row or row['project_id']!=task['project_id'] or row['kind']!=task['kind']:
        raise InterruptedError('子智能体的父任务身份已变化')
    if assert_current(task)['status']!='running':
        raise InterruptedError('任务未取得运行租约，不能委派子智能体')


def _parent(task):
    parent=CURRENT.get()
    if parent and parent['task_id']==task['id']:
        if parent.get('project_id')!=task['project_id'] or parent['attempt']!=task.get('attempt',0):
            raise InterruptedError('子智能体上下文不属于当前任务代次或项目')
        assert_active(task)
        return parent
    return None


def handoff(task,agent,result):
    """Share safe workflow metadata, never arbitrary local/raw model text."""
    if not collaborative(task) or agent['execution']=='model_stage':return
    from . import agent_collaboration as shared
    if len(shared.items(task,'task'))>=LIMITS['max_messages']:return
    details={'stage':agent['label'],'complete':result_status(result)=='completed'}
    if isinstance(result,dict):
        details['counts']={k:len(v) for k,v in result.items() if isinstance(v,list) and k in ('findings','gaps','questions','artifacts','citations','items','results','source_refs','evidence_ids')}
        details['metrics']={k:v for k,v in result.items() if type(v) in (bool,int,float) and k in ('complete','count','processed','failed','total','updated','created','skipped')}
        from .resource_refs import make,validate
        artifacts=[]
        for key,kind in (('artifact_id','asset'),('revision_id','revision')):
            if isinstance(result.get(key),str):
                from fastapi import HTTPException
                try:
                    ref=make(task['project_id'],kind,result[key]);validate(task['project_id'],[ref],remote=agent['execution']!='local_worker')
                except HTTPException:continue
                artifacts.append(ref)
        details['artifacts']=artifacts
    shared.publish(task,'task',agent,'handoff:'+hashlib.sha256(db.dumps(details).encode()).hexdigest(),kind='report',
        body=db.dumps(details),remote=agent['execution']!='local_worker',source_refs=details.get('artifacts',[]))


def freeze_shared_context(task,key):
    agent=_parent(task)
    if not collaborative(task) or not agent:return {}
    from . import agent_collaboration as shared
    _,identity=shared.snapshot(task,'task',agent['id'],'prepared:'+key,
        lambda:shared.context(task,'task',agent['role']))
    return {'prepared_collaboration_receipt_id':identity}


def shared_context(task,manifest,system,request_hash):
    if manifest.get('prepared_collaboration_receipt_id'):
        from . import agent_collaboration as shared
        identity=manifest['prepared_collaboration_receipt_id']
        return shared.deliver_snapshot(task,system,identity),{**manifest,'agent_collaboration_receipt_id':identity}
    agent=_parent(task)
    if not collaborative(task) or not agent or agent['task_id']!=task['id'] or manifest.get('deepagent_prepared'):return system,manifest
    from . import agent_collaboration as shared
    value,identity=shared.snapshot(task,'task',agent['id'],request_hash,lambda:shared.context(task,'task',agent['role']))
    if value['messages'] or value['omitted']:system+='\n'+shared.INSTRUCTION+'\n<agent_collaboration>\n'+db.dumps(shared.prompt_value(value))+'\n</agent_collaboration>'
    return system,{**manifest,'agent_collaboration_receipt_id':identity}


def _state(task,agent,status,*,reconciled=False,**details):
    # Closing cancellation is allowed, but a superseded executor cannot publish.
    with db.transaction():
        live=db.one('SELECT project_id,attempt,status,cancel_requested FROM tasks WHERE id=?',(task['id'],))
        if not live or live['project_id']!=task['project_id'] or live['attempt']!=task.get('attempt',live['attempt']):
            if status=='running':raise InterruptedError('子智能体的父任务代次已变化')
            return
        if status=='running':
            assert_active(task)
            prior=db.one("SELECT payload FROM task_events WHERE task_id=? AND event_type=? AND json_extract(payload,'$.id')=? ORDER BY id DESC LIMIT 1",
                (task['id'],EVENT,agent['id']))
            prior=db.loads(prior['payload'],{}) if prior else {}
            if prior.get('attempt')==live['attempt'] and prior.get('status')=='running':
                from fastapi import HTTPException
                raise HTTPException(409,{'code':'SUBAGENT_IN_PROGRESS','message':'同一任务执行单元仍在运行，未重复执行'})
        elif live['cancel_requested'] or live['status']=='cancelled':status='cancelled'
        elif live['status']!='running' and not reconciled:return
        value={**agent,'status':status,'attempt':live['attempt'],**details}
        db.execute('INSERT INTO task_events(task_id,event_type,payload,created_at) VALUES(?,?,?,?)',
            (task['id'],EVENT,db.dumps(value),db.now()))


def _error_status(error):
    from .task_scheduling import WorkUnitYield
    from .deepagent_runtime.runner import _error_status as research_status
    if isinstance(error,WorkUnitYield):return 'paused'
    return research_status(error)


def result_status(result):
    if not isinstance(result,dict):return 'completed'
    state=result.get('state')
    status=result.get('status')
    if state in ('awaiting_input','continued') or status in ('awaiting_input','continued'):return 'awaiting_input'
    if state in ('outcome_unknown','unknown') or status in ('outcome_unknown','unknown'):return 'outcome_unknown'
    if state=='budget_blocked' or status=='budget_blocked':return 'budget_blocked'
    if state=='cancelled_before_send' or status=='cancelled_before_send':return 'cancelled'
    if state in ('rejected','failed','failed_before_send') or status in ('failed','failed_known'):return 'failed'
    if status=='incomplete':return 'limited'
    if state in ('needs_review','human_required') or status in ('needs_review','human_required'):return 'limited'
    if result.get('complete') is False or status in ('limited','partial') or result.get('passed') is False:return 'limited'
    if result.get('human_interpretation')=='pending' or result.get('human_approval_added') is False:return 'limited'
    return 'completed'


@contextmanager
def unit(task,key,label,*,agent_role=None,execution='domain_agent'):
    """A real domain workflow/stage boundary; state never caches business output.

    The domain's existing checkpoints remain authoritative for source validation,
    model replay and side effects, including after an executor changes epoch.
    """
    parent=_parent(task)
    if not parent:
        yield None;return
    role=agent_role or parent['role']
    if role not in registry.ROLES-{'supervisor'} or execution not in registry.EXECUTIONS-{'supervisor'}:
        raise ValueError('未注册的子智能体角色或执行类型')
    depth=parent['depth']+1
    if depth>POLICY['max_depth']:raise ValueError('长任务子智能体嵌套过深')
    agent={'id':_key(task,parent['id'],key),'parent_id':parent['id'],'task_id':task['id'],
        'project_id':task['project_id'],'role':role,'label':str(label)[:160],'depth':depth,
        'execution':execution,'version':parent['version'],'attempt':task.get('attempt',0)}
    _state(task,agent,'running');token=CURRENT.set(agent);started=time.perf_counter()
    try:
        yield agent
        assert_active(task)
    except BaseException as error:
        _state(task,agent,_error_status(error),duration_ms=round((time.perf_counter()-started)*1000,3),error_type=type(error).__name__)
        raise
    else:_state(task,agent,agent.pop('_result_status','completed'),duration_ms=round((time.perf_counter()-started)*1000,3))
    finally:CURRENT.reset(token)


def call(task,key,label,operation,*,agent_role=None,execution='domain_agent'):
    """Run in a private context without inheriting a caller's SQL read connection.

    Do not hold a read session around arbitrary domain code: its existing pools
    and LangGraph nodes may copy this context onto another thread. Individual
    business operations retain their own connection scopes.
    """
    def assigned():
        with unit(task,key,label,agent_role=agent_role,execution=execution) as agent:
            result=operation()
            if agent is not None:agent['_result_status']=result_status(result)
            if agent is not None:handoff(task,agent,result)
            return result
    def invoke():
        if db.transaction_active():return assigned()
        token=db.detach_read_session()
        try:
            return assigned()
        finally:db.restore_read_session(token)
    return copy_context().run(invoke)


def dispatch(task,execute):
    current=CURRENT.get()
    if current and current['task_id']==task['id'] and current['attempt']==task.get('attempt',0):
        _parent(task)
        return execute(task)
    selected=assignment(task)
    if not selected['required']:return execute(task)
    assert_active(task)
    from .ai_runtime.policy import frozen
    supervisor={'id':_key(task,None,'supervisor'),'task_id':task['id'],'project_id':task['project_id'],'parent_id':None,
        'role':'supervisor','label':'长任务协调','depth':0,'execution':'supervisor','version':frozen(task)['task_agents']['version'],'attempt':task.get('attempt',0)}
    _state(task,supervisor,'running',reason=selected['reason']);token=CURRENT.set(supervisor)
    try:
        local=deepcopy(task)
        result=call(task,'workflow',task['kind'],lambda:execute(local),agent_role=selected['role'],
            execution=selected.get('execution','local_worker' if selected['role']=='local_worker' else 'domain_agent'))
    except BaseException as error:
        _state(task,supervisor,_error_status(error),error_type=type(error).__name__);raise
    else:
        status=result_status(result)
        _state(task,supervisor,status);return result
    finally:CURRENT.reset(token)


def model(task,manifest,execute,*,request_hash=None):
    """Bind actual requests to their assigned agent without changing prompts."""
    agent=_parent(task)
    if not agent or agent['task_id']!=task['id']:return execute(manifest)
    from .ai_contracts import digest
    stage=manifest.get('writing_stage') or manifest.get('stage') or manifest.get('operation') or manifest.get('purpose') or task['kind']
    identity=digest([stage,request_hash,manifest.get('writing_unit_index'),manifest.get('batch_key')])
    def invoke():
        return execute(bind_manifest(task,manifest))
    return call(task,'model:'+identity,str(stage),invoke,execution='model_stage')


def bind_manifest(task,manifest):
    """Attribute dedicated transports (e.g. Images API) without rerouting them."""
    agent=_parent(task)
    if not agent:return manifest
    return {**manifest,'task_subagent_id':agent['id'],'task_subagent_role':agent['role'],
        'task_subagent_parent_id':agent['parent_id']}


def view(task):
    from fastapi import HTTPException
    live=db.one('SELECT project_id FROM tasks WHERE id=?',(task['id'],))
    if not live or live['project_id']!=task['project_id']:raise HTTPException(404,'子智能体任务不存在')
    latest={}
    for row in db.rows('SELECT id,payload,created_at FROM task_events WHERE task_id=? AND event_type=? ORDER BY id',(task['id'],EVENT)):
        item=db.loads(row['payload'],{});item.update(event_id=row['id'],updated_at=row['created_at']);latest[item['id']]=item
    from .agent_collaboration import view as collaboration_view
    from .ai_runtime.work_plan import view as cooperative_view
    return {'policy':assignment(task),'executions':list(latest.values()),'concurrency':'existing_domain_limits',
        'collaboration':collaboration_view(task,'task'),'cooperation':cooperative_view(task)}


def close_cancelled(task):
    with db.transaction():
        for agent in view(task)['executions']:
            if agent['status'] in ('running','queued','paused','awaiting_input','budget_blocked'):
                _state(task,{k:v for k,v in agent.items() if k not in ('status','attempt','event_id','updated_at')},'cancelled',reconciled=True)


def reconcile(task):
    """Close abandoned work after cancellation, worker exit or lease recovery."""
    live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    if not live or live['project_id']!=task['project_id'] or live['attempt']!=task.get('attempt',live['attempt']):return
    if live['cancel_requested'] or live['status']=='cancelled':return close_cancelled(live)
    if live['status']=='running':return
    status={'queued':'paused','succeeded':'completed','incomplete':'limited'}.get(live['status'],live['status'])
    for agent in view(live)['executions']:
        if agent['status'] in ('running','queued') or (agent['role']=='supervisor' and agent['status']=='completed' and status!='completed'):
            _state(live,{k:v for k,v in agent.items() if k not in ('status','attempt','event_id','updated_at')},status,reconciled=True)
