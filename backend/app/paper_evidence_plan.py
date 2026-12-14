"""Reuse located mechanism observations, never reuse a source permission grant."""
from copy import deepcopy
from . import db
from .writing_agent.common import digest
from .paper_delivery_policy import policy, payload

CHAPTER_TERMS={'system_design':'架构 模块 数据库 接口 设计','implementation':'实现 功能 模块 代码',
    'requirements':'需求 用户 业务 功能','results':'实验 测试 样本 指标 结果 性能',
    'methods':'研究方法 实验 过程 技术路线','literature':'文献 研究 方法 比较 局限',
    'introduction':'研究背景 意义 问题 现状','abstract':'研究 问题 方法 结果 结论',
    'conclusion':'结果 结论 不足 展望'}


def query(task,section,instruction):
    result=section['title']+' '+section['goal']+' '+instruction+' '+CHAPTER_TERMS.get(section['kind'],'')
    if task['kind']=='write_paper':
        body=payload(task)
        result+=' '+body.get('revision_instruction','')
        result+=' '+' '.join(row['message'] for row in body.get('revision_findings',[]) if section['id'] in row['section_ids'])
    return result


def _plan_key(task,section,question):
    body=payload(task)
    return digest([body.get('snapshot_hash'),section['id'],question,
        body.get('recovery_evidence_ids_by_section',{}).get(section['id'],[])])


def prepare_paper(task,output):
    """Collect frozen code inputs once before drafting; never call a model."""
    if not policy(task):return
    from . import writing_live,tasks,paper_writing
    from .writing_agent.common import blob
    from .paper_delivery_policy import check
    body=payload(task)
    plan=output.setdefault('delivery_evidence_plan',{'version':'paper.evidence.plan.v1','sections':{},'model_requests':0})
    completed={row['section_id'] for row in output.get('paper_sections',[])}
    for section in body.get('snapshot',{}).get('sections',[]):
        if section['id'] in completed or section['kind'] in ('abstract','abstract_en','conclusion'):continue
        check(task)
        question=query(task,section,body.get('instruction',''))
        key=_plan_key(task,section,question)
        cached=plan['sections'].get(section['id'],{})
        if cached.get('key')==key:
            from fastapi import HTTPException
            try:
                reused=prepared(task,section,question)
            except HTTPException as error:
                if error.status_code!=409 or not isinstance(error.detail,dict) or error.detail.get('code')!='WRITING_INPUT_CHANGED':
                    raise
                plan.setdefault('superseded_sections',[]).append({
                    'section_id':section['id'],**deepcopy(cached),'reason':'WRITING_INPUT_CHANGED',
                    'attempt':task.get('attempt'),'superseded_at':db.now()})
            else:
                if reused is not None:continue
        tasks.event(task['id'],'集中准备章节代码与证据：'+section['title'],3)
        context,manifest,originals=writing_live.prepare(task['project_id'],section,question,task['id'])
        manifest={**manifest,'writing_task_id':task['id']}
        packet={'key':key,'section_id':section['id'],'project_id':task['project_id'],
                'task_id':task['id'],'context':context,'manifest':manifest,'originals':originals}
        plan['sections'][section['id']]={'key':key,'blob':blob(packet),'evidence_count':len(originals)}
        paper_writing.checkpoint(task['id'],output)
    plan['prepared']=True
    paper_writing.checkpoint(task['id'],output)


def prepared(task,section,question):
    if not policy(task):return None
    from .writing_agent.common import unblob
    row=db.one('SELECT result FROM tasks WHERE id=? AND project_id=?',(task['id'],task['project_id']))
    output=db.loads(row['result'],{}) if row else {}
    saved=(output or {}).get('delivery_evidence_plan',{}).get('sections',{}).get(section['id'])
    expected=_plan_key(task,section,question)
    if not saved or saved.get('key')!=expected:return None
    packet=unblob(saved['blob'])
    if (packet.get('key')!=expected or packet.get('section_id')!=section['id']
            or packet.get('project_id')!=task['project_id'] or packet.get('task_id')!=task['id']):
        from fastapi import HTTPException
        raise HTTPException(409,'整篇证据准备检查点身份不一致')
    from . import tasks,writing_live
    manifest=deepcopy(packet['manifest'])
    # This cache holds located project evidence, not future literature reads.
    # Pin every original it actually reused before refreshing the envelope.
    if manifest.get('live_input_versions') is not None:
        from .resource_refs import source_files
        original_refs=[{'type':'evidence','id':row['id'],'version':row['origin_version']}
                       for row in packet['originals']]
        manifest['file_ids']=sorted(set(manifest.get('file_ids',[])) |
                                    set(source_files(task['project_id'],original_refs)))
    tasks._validate_model_source_inputs(task['project_id'],manifest)
    tasks._validate_model_presend(task,manifest)
    if manifest.get('live_input_versions') is not None:
        observed=writing_live.versions(task['project_id'],task['id'])
        # Keep actual cached inputs authoritative, including formatting and
        # access changes during the live observation. No old blob is rewritten.
        writing_live.validate(task['project_id'],manifest,task['id'])
        manifest['live_input_versions']=observed
    return deepcopy((packet['context'],manifest,packet['originals']))


def _scope(task, context, grounding):
    body=payload(task)
    return digest({'project_id':task['project_id'],'snapshot_id':grounding['snapshot_id'],
        'project':context.get('project'),'core':context.get('thesis_core'),
        'instruction':body.get('instruction'),'revision_instruction':body.get('revision_instruction'),
        'rule_package_id':body.get('snapshot',{}).get('rule_package_id')})


def _evidence_stamps(originals, identities):
    selected={row['id']:row for row in originals}
    if any(identity not in selected for identity in identities):return None
    return {identity:digest(selected[identity]) for identity in sorted(identities)}


def save(task, context, grounding, originals, understanding):
    if not policy(task):return
    from .paper_delivery_policy import accelerated
    if accelerated(task):
        return _save_partial_cards(task,context,grounding,originals,understanding)
    scope=_scope(task,context,grounding)
    questions={row['id']:row for row in grounding['questions']}
    pending={row.get('question_id') for row in [*understanding.get('read_requests',[]),*understanding.get('unresolved_read_requests',[])]}
    for observation in understanding['observations']:
        if observation['status']!='observed' or observation['question_id'] in pending or not observation.get('evidence_ids'):continue
        question=questions[observation['question_id']]
        stamps=_evidence_stamps(originals,observation['evidence_ids'])
        if stamps is None:continue
        flows=[flow for flow in understanding.get('workflows',[]) if
            all(_evidence_stamps(originals,step['evidence_ids']) is not None for step in flow['steps'])]
        identities=set(observation['evidence_ids'])
        identities.update(identity for flow in flows for step in flow['steps'] for identity in step['evidence_ids'])
        stamps=_evidence_stamps(originals,identities)
        key='paper_mechanism_card:'+digest([scope,question.get('question'),question['id']])
        db.set_setting(key,{'scope':scope,'question':question.get('question'),
            'question_evidence_ids':question.get('evidence_ids',[]),
            'observation':deepcopy(observation),'evidence_stamps':stamps,
            'workflows':deepcopy(flows),'identity_gaps':understanding.get('identity_gaps',[]),
            'run_ids':understanding.get('run_ids',[]),
            'policy':'派生机制观察；论文主张仍必须核对所关联原文。'})


def restore(task, context, grounding, originals):
    if not policy(task):return None
    from .paper_delivery_policy import accelerated
    if accelerated(task):
        return _restore_partial_cards(task,context,grounding,originals)
    scope=_scope(task,context,grounding)
    observations=[];flows=[];run_ids=[];gaps=[]
    for question in grounding['questions']:
        key='paper_mechanism_card:'+digest([scope,question.get('question'),question['id']])
        saved=db.setting(key)
        if not saved or saved.get('scope')!=scope or saved.get('question')!=question.get('question'):
            return None
        if saved.get('observation',{}).get('status')!='observed' or set(question.get('evidence_ids',[]))-set(saved.get('question_evidence_ids',[])):
            return None
        stamps=saved.get('evidence_stamps',{})
        if not stamps or _evidence_stamps(originals,stamps)!=stamps:return None
        # Originals were just read by prepare_live; additionally revalidate the
        # actual registry objects before trusting a previously derived card.
        from .writing_agent.evidence import get
        for identity in stamps:get(task['project_id'],identity,remote=True)
        observation=deepcopy(saved['observation']);observation['question_id']=question['id']
        observations.append(observation)
        for flow in saved.get('workflows',[]):
            if (flow not in flows and all(_evidence_stamps(originals,step['evidence_ids']) is not None
                                         for step in flow['steps'])):
                flows.append(flow)
        run_ids.extend(saved.get('run_ids',[]));gaps.extend(saved.get('identity_gaps',[]))
    if not observations:return None
    understanding={'schema':'project_understanding.v1','snapshot_id':grounding['snapshot_id'],
        'observations':observations,'workflows':flows[:6],'identity_gaps':list(dict.fromkeys(gaps)),
        'unresolved_read_requests':[],'status':'model_assisted_requires_verification',
        'run_ids':list(dict.fromkeys(run_ids)),'shared_mechanism_cache_hit':True,
        'policy':'精确问题和实际原文身份匹配的共享观察；不认证新事实，不等于章节审查完成。'}
    understanding['hash']=digest(understanding)
    return {'packet':{'status':'complete'},'grounding':deepcopy(grounding),
        'originals':deepcopy(originals),'understanding':understanding,
        'run_ids':understanding['run_ids'],'persistent_cache_hit':True}


def _fact_scope(task,context,grounding):
    return digest(['mechanism.facts.v2',task['project_id'],grounding['snapshot_id'],
                   context.get('project'),context.get('thesis_core')])


def _question_key(scope,question):
    return 'paper_mechanism_card_v2:'+digest([scope,{k:v for k,v in question.items() if k!='id'}])


def _save_partial_cards(task,context,grounding,originals,understanding):
    scope=_fact_scope(task,context,grounding)
    questions={row['id']:row for row in grounding['questions']}
    pending={row.get('question_id') for row in [*understanding.get('read_requests',[]),*understanding.get('unresolved_read_requests',[])]}
    for observation in understanding['observations']:
        if observation['status']!='observed' or observation['question_id'] in pending or not observation.get('evidence_ids'):continue
        stamps=_evidence_stamps(originals,observation['evidence_ids'])
        if not stamps:continue
        db.set_setting(_question_key(scope,questions[observation['question_id']]),{
            'observation':deepcopy(observation),'evidence_stamps':stamps,
            'run_ids':understanding.get('run_ids',[]),'identity_gaps':understanding.get('identity_gaps',[])})
    # Workflows have their own source closure; they never invalidate unrelated facts.
    key='paper_mechanism_flows_v2:'+scope
    with db.transaction():
        flows=db.setting(key,{})
        for flow in understanding.get('workflows',[]):
            ids={eid for step in flow['steps'] for eid in step['evidence_ids']}
            stamps=_evidence_stamps(originals,ids)
            if stamps:
                flows[digest(flow)]={'flow':deepcopy(flow),'evidence_stamps':stamps,
                                     'run_ids':understanding.get('run_ids',[])}
        db.set_setting(key,flows)


def _restore_partial_cards(task,context,grounding,originals):
    from .writing_agent.evidence import get
    scope=_fact_scope(task,context,grounding)
    observations=[];missing=[];runs=[];gaps=[];validated=set();flows=[]
    def valid(saved):
        stamps=saved.get('evidence_stamps',{}) if saved else {}
        if not stamps or _evidence_stamps(originals,stamps)!=stamps:return False
        for identity in stamps:
            if identity not in validated:
                get(task['project_id'],identity,remote=True);validated.add(identity)
        return True
    for question in grounding['questions']:
        saved=db.setting(_question_key(scope,question))
        if not saved or saved.get('observation',{}).get('status')!='observed' or not valid(saved):
            missing.append(question['id']);continue
        observation=deepcopy(saved['observation']);observation['question_id']=question['id']
        observations.append(observation)
        runs.extend(saved.get('run_ids',[]));gaps.extend(saved.get('identity_gaps',[]))
    if not observations:return None
    for saved in db.setting('paper_mechanism_flows_v2:'+scope,{}).values():
        if valid(saved):
            flows.append(deepcopy(saved['flow']));runs.extend(saved.get('run_ids',[]))
    understanding={'schema':'project_understanding.v1','snapshot_id':grounding['snapshot_id'],
        'observations':observations,'workflows':flows[:6],'identity_gaps':list(dict.fromkeys(gaps)),
        'unresolved_read_requests':[],'status':'model_assisted_requires_verification',
        'run_ids':list(dict.fromkeys(runs)),'shared_mechanism_cache_hit':True,
        'missing_question_ids':missing,'policy':'精确问题与直接原文版本复用；缺项仍须理解与独立核验。'}
    understanding['hash']=digest(understanding)
    return {'packet':{'status':'partial' if missing else 'complete'},
        'grounding':deepcopy(grounding),'originals':deepcopy(originals),
        'understanding':understanding,'missing_question_ids':missing,
        'run_ids':understanding['run_ids'],'persistent_cache_hit':True}
