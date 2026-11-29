"""Policies are frozen at enqueue; recovery never upgrades old tasks implicitly."""
from copy import deepcopy
from contextlib import contextmanager
from contextvars import ContextVar
import sqlite3
from fastapi import HTTPException
from .. import db

VERSION = 'ai.runtime.v3'
GRAPH = 'chapter.graph.v4'
QUALITY = 'evidence.obligations.v1'
WRITING_KINDS=frozenset({'write','write_paper','agent_step'})
DEFAULTS = {'new_task_engine': 'langgraph_v1', 'new_task_quality': QUALITY,
            'max_parallel_checks': 3, 'telemetry_enabled': True}
_INHERITED=ContextVar('ai_protocol_inheritance',default=None)
_MEMORY_BRANCH=ContextVar('server_memory_experiment_branch',default=None)


@contextmanager
def memory_experiment_branch(snapshot):
    """Internal API registration scope; never accepted from client parameters."""
    token=_MEMORY_BRANCH.set(deepcopy(snapshot))
    try:yield
    finally:_MEMORY_BRANCH.reset(token)


@contextmanager
def inherit_protocol(task):
    """Internal enqueue scope; load the authoritative source, never a client blob.

    This does not claim a lease or authorize executing the source task. It only
    lets a resumed session create a step with its original frozen policy.
    """
    if task is None:
        yield
        return
    source=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(task['id'],task['project_id']))
    if not source:raise HTTPException(404,'运行协议继承来源不存在')
    token=_INHERITED.set((source['project_id'],deepcopy(frozen(source))))
    try:yield
    finally:_INHERITED.reset(token)


def settings():
    saved = db.setting('ai_runtime_policy', {})
    if not isinstance(saved,dict):saved={}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def payload(task):
    value = task.get('payload', {})
    return db.loads(value, {}) if isinstance(value, str) else value


def new_protocol(project_id=None):
    current=settings()
    from ..review_batching import VERSION as review_batching_version
    from ..unit_repair_policy import VERSION as unit_repair_version
    from ..paper_generation_policy import VERSION as paper_generation_version
    from ..writing_concurrency import VERSION as writing_parallel_version
    result={'version':VERSION,'engine':current['new_task_engine'],'quality':current['new_task_quality'],
            'graph_version':GRAPH,'max_parallel_checks':current['max_parallel_checks'],
            'review_batching_version':review_batching_version,'unit_repair_version':unit_repair_version,'paper_generation_version':paper_generation_version,'writing_parallel_version':writing_parallel_version,
            'writing_flow_policy':None,'skills':None,'memory':None,'mcp':None,'deepagents':None}
    from ..optimization import selected
    result['optimization']=selected()
    from .cooperation_policy import snapshot as cooperation_settings
    result['cooperation']=cooperation_settings(project_id)
    from ..task_agents import POLICY as task_agents_policy
    result['task_agents']=deepcopy(task_agents_policy)
    if project_id is not None:
        from ..deepagent_runtime.policy import settings as research_settings
        result['deepagents']=research_settings(project_id)
        inherited=_INHERITED.get()
        if inherited and inherited[0]==project_id:
            result.update(deepcopy(inherited[1]))
            if 'deepagents' not in inherited[1]:result.pop('deepagents',None)
            if 'cooperation' not in inherited[1]:result.pop('cooperation',None)
            if 'optimization' not in inherited[1]:result.pop('optimization',None)
            if 'task_agents' not in inherited[1]:result.pop('task_agents',None)
            if 'review_batching_version' not in inherited[1]:result.pop('review_batching_version',None)
            if 'unit_repair_version' not in inherited[1]:result.pop('unit_repair_version',None)
            if 'paper_generation_version' not in inherited[1]:result.pop('paper_generation_version',None)
            if 'writing_parallel_version' not in inherited[1]:result.pop('writing_parallel_version',None)
            for name in ('writing_flow_policy','skills','memory'):result[name]=deepcopy(inherited[1].get(name))
            return result
        from ..task_transitions import active_owner
        owner=active_owner()
        if owner and owner['project_id']==project_id:
            parent=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],))
            inherited=frozen(parent)
            result.update(deepcopy(inherited))
            if 'deepagents' not in inherited:result.pop('deepagents',None)
            if 'cooperation' not in inherited:result.pop('cooperation',None)
            if 'optimization' not in inherited:result.pop('optimization',None)
            if 'task_agents' not in inherited:result.pop('task_agents',None)
            if 'review_batching_version' not in inherited:result.pop('review_batching_version',None)
            if 'unit_repair_version' not in inherited:result.pop('unit_repair_version',None)
            if 'paper_generation_version' not in inherited:result.pop('paper_generation_version',None)
            if 'writing_parallel_version' not in inherited:result.pop('writing_parallel_version',None)
            for name in ('writing_flow_policy','skills','memory'):result[name]=deepcopy(inherited.get(name))
            return result
        from ..writing_flow import settings as writing_settings
        result['writing_flow_policy']=deepcopy(writing_settings(project_id))
        from ..skill_runtime import snapshot as skill_snapshot
        result['skills']=skill_snapshot(project_id)
        from ..project_memory import task_snapshot as memory_snapshot
        result['memory']=deepcopy(_MEMORY_BRANCH.get()) if _MEMORY_BRANCH.get() is not None else memory_snapshot(project_id)
        from ..mcp_integration.registry import snapshot as mcp_snapshot
        result['mcp']=mcp_snapshot(project_id)
    return result


def freeze(kind, body, project_id=None):
    result = deepcopy(body)
    supplied = result.get('ai_runtime')
    if supplied is not None and not isinstance(supplied, dict):
        raise HTTPException(422, 'AI运行协议必须为对象')
    if kind not in WRITING_KINDS|{'deep_research'} and supplied is None and result.get('research_depth') is None:return result
    frozen = new_protocol(project_id)
    if result.get('research_depth') is not None:
        if result['research_depth'] not in ('standard','deep','auto'):raise HTTPException(422,'研究深度无效')
        frozen['deepagents']={**frozen['deepagents'],'depth':result['research_depth']}
    if supplied:
        if set(supplied) - set(frozen):
            raise HTTPException(422, 'AI运行协议包含未知字段')
        if 'paper_generation_version' in supplied and supplied['paper_generation_version']!=frozen.get('paper_generation_version'):
            raise HTTPException(422,'整篇生成协议只能由服务端冻结')
        if 'writing_parallel_version' in supplied and supplied['writing_parallel_version']!=frozen.get('writing_parallel_version'):
            raise HTTPException(422,'写作并发协议只能由服务端冻结')
        if 'unit_repair_version' in supplied and supplied['unit_repair_version']!=frozen.get('unit_repair_version'):
            raise HTTPException(422,'单元修复协议只能由服务端冻结')
        if 'skills' in supplied and supplied['skills']!=frozen['skills']:
            raise HTTPException(422,'技能快照只能由服务端生成')
        if 'memory' in supplied and supplied['memory']!=frozen['memory']:
            raise HTTPException(422,'记忆快照只能由服务端生成')
        if 'mcp' in supplied and supplied['mcp']!=frozen['mcp']:
            raise HTTPException(422,'MCP快照只能由服务端生成')
        if 'cooperation' in supplied and supplied['cooperation']!=frozen.get('cooperation'):
            raise HTTPException(422,'协同执行快照只能由服务端生成')
        if 'optimization' in supplied and supplied['optimization']!=frozen.get('optimization'):
            raise HTTPException(422,'优化快照只能由服务端生成')
        if 'deepagents' in supplied and supplied['deepagents']!=frozen.get('deepagents'):
            raise HTTPException(422,'研究策略快照只能由服务端生成')
        if 'task_agents' in supplied and supplied['task_agents']!=frozen.get('task_agents'):
            raise HTTPException(422,'长任务子智能体策略只能由服务端生成')
        frozen.update(supplied)
        if frozen.get('version')=='ai.runtime.v1':frozen.pop('optimization',None)
        if frozen.get('version') in ('ai.runtime.v1','ai.runtime.v2'):frozen.pop('deepagents',None)
    if result.get('independent_regeneration') is True and frozen.get('memory') is not None:
        memory=frozen['memory']
        frozen['memory']={'policy':{**memory['policy'],'enabled':False},'entries':[],
                          'protocol':memory.get('protocol'),'watermark':memory.get('watermark',0)}
    validate(frozen)
    if kind in WRITING_KINDS|{'deep_research'} or supplied is not None or result.get('research_depth') is not None:
        result['ai_runtime'] = frozen
    return result


def bind_task(task_id,kind,body):
    """Internal metadata must not change legacy nonwriting payload contracts."""
    protocol=body.get('ai_runtime')
    if protocol is None:
        row=db.one('SELECT project_id FROM tasks WHERE id=?',(task_id,))
        protocol=new_protocol(row['project_id'])
    validate(protocol)
    db.execute('INSERT INTO ai_task_protocols(task_id,protocol) VALUES(?,?)',(task_id,db.dumps(protocol)))


def validate(value):
    from ..writing_concurrency import VERSION as writing_parallel_version
    if 'writing_parallel_version' in value and value['writing_parallel_version']!=writing_parallel_version:
        raise HTTPException(422,'未知的写作并发协议')
    if value.get('cooperation') is not None:
        from .cooperation_policy import validate as validate_cooperation
        validate_cooperation(value['cooperation'])
    from ..paper_generation_policy import VERSION as paper_generation_version
    if 'paper_generation_version' in value and value['paper_generation_version']!=paper_generation_version:
        raise HTTPException(422,'未知的整篇生成协议')
    from ..unit_repair_policy import VERSION as unit_repair_version
    if 'unit_repair_version' in value and value['unit_repair_version']!=unit_repair_version:
        raise HTTPException(422,'未知的单元修复协议')
    from ..review_batching import VERSION as review_batching_version
    if 'review_batching_version' in value and value['review_batching_version'] != review_batching_version:
        raise HTTPException(422, '未知的核验批次合并协议')
    if value.get('version') not in ('ai.runtime.v1','ai.runtime.v2',VERSION) or value.get('graph_version') not in ('chapter.graph.v1','chapter.graph.v2','chapter.graph.v3',GRAPH):
        raise HTTPException(422, '未知的AI运行或工作流版本')
    if value.get('engine') not in ('legacy', 'langgraph_v1'):
        raise HTTPException(422, '未知的AI执行引擎')
    if value.get('quality') not in ('legacy', QUALITY):
        raise HTTPException(422, '未知的AI质量协议')
    if type(value.get('max_parallel_checks')) is not int or not 1 <= value['max_parallel_checks'] <= 3:
        raise HTTPException(422, '并行检查数须为1至3')
    if value.get('optimization') is not None:
        from ..optimization import validate as validate_optimization
        validate_optimization(value['optimization'])
    if value.get('deepagents') is not None:
        from ..deepagent_runtime.policy import validate as validate_research
        validate_research(value['deepagents'])
    if value.get('task_agents') is not None:
        from ..task_agents import validate as validate_task_agents
        validate_task_agents(value['task_agents'])
    if value.get('writing_flow_policy') is not None:
        from ..writing_flow import validate_settings
        validate_settings(value['writing_flow_policy'], complete=True)
    if value.get('skills') is not None:
        from ..skill_runtime import validate_policy
        skill=value['skills']
        if not isinstance(skill,dict) or set(skill)!={'policy','catalogue'} or not isinstance(skill['catalogue'],list):
            raise HTTPException(422,'技能快照格式无效')
        validate_policy(skill['policy'],skill['catalogue'])
    if value.get('memory') is not None:
        from ..project_memory import validate_policy as validate_memory_policy
        memory=value['memory']
        if (not isinstance(memory,dict) or not {'policy','entries'}<=set(memory)
                or set(memory)-{'policy','entries','protocol','watermark','catalog_blob','entry_count','learning_protocol','learning_policy','learning_topics','learning_model_assessments'} or not isinstance(memory['entries'],list)):
            raise HTTPException(422,'记忆快照格式无效')
        if 'protocol' in memory and memory['protocol']!='memory.context.v2':raise HTTPException(422,'记忆上下文协议无效')
        if 'watermark' in memory and (type(memory['watermark']) is not int or memory['watermark']<0):raise HTTPException(422,'记忆读取水位无效')
        if 'catalog_blob' in memory:
            blob=memory['catalog_blob']
            if not isinstance(blob,str) or len(blob)!=64 or any(c not in '0123456789abcdef' for c in blob) or type(memory.get('entry_count')) is not int or memory['entry_count']<0:
                raise HTTPException(422,'记忆冻结目录标识无效')
        if 'learning_protocol' in memory:
            from ..memory_learning import VERSION as learning_version,DEFAULT as learning_defaults
            if memory['learning_protocol']!=learning_version or not isinstance(memory.get('learning_policy'),dict) or set(memory['learning_policy'])!=set(learning_defaults):
                raise HTTPException(422,'记忆学习快照无效')
            if not isinstance(memory.get('learning_model_assessments',[]),list):raise HTTPException(422,'模型记忆能力评估无效')
            if not isinstance(memory.get('learning_topics',[]),list):raise HTTPException(422,'记忆主题目录无效')
        validate_memory_policy(memory['policy'])


def frozen(task):
    value = payload(task).get('ai_runtime')
    if value is None and task.get('id'):
        try:saved=db.one('SELECT protocol FROM ai_task_protocols WHERE task_id=?',(task['id'],))
        except sqlite3.OperationalError as error:
            if 'no such table' not in str(error):raise
            saved=None
        value=db.loads(saved['protocol'],None) if saved else None
    if value is None:
        return {'engine': 'legacy', 'quality': 'legacy', 'max_parallel_checks': 1}
    validate(value)
    return value


def quality_enabled(task):
    return frozen(task)['quality'] == QUALITY


def save(body):
    if not body or set(body) - set(DEFAULTS):
        raise HTTPException(422, 'AI运行设置包含未知字段')
    proposed = {**settings(), **body}
    if type(proposed['telemetry_enabled']) is not bool:
        raise HTTPException(422, '运行观察开关须为布尔值')
    validate({'version': VERSION, 'graph_version': GRAPH,
              'engine': proposed['new_task_engine'], 'quality': proposed['new_task_quality'],
              'max_parallel_checks': proposed['max_parallel_checks']})
    with db.transaction():
        db.set_setting('ai_runtime_policy', proposed)
        db.audit(None, 'ai_runtime_policy_changed', proposed)
    return proposed
