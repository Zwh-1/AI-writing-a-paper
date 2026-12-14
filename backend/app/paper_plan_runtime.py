"""Compile accepted plans into writer inputs; never promote plans to facts."""
from copy import deepcopy
from . import db, documents, security, paper_plans as plans
from .paper_plan_models import COMPILER, PROTOCOL, CoverageReview
from .writing_agent.common import digest, fail

WRITING_KINDS={'write_paper','write','agent_step'}


def bind_payload(pid, kind, payload):
    if not pid or kind not in WRITING_KINDS:return payload
    from .outline_binding import projection
    author=projection(pid,True)
    result=deepcopy(payload); active=plans.head(pid)
    if author and not active:fail('PLAN_NOT_ACCEPTED','请先采用当前提纲的全文方案',409)
    from .task_transitions import active_owner
    owner=active_owner()
    if owner and owner['project_id']==pid:
        parent=db.one('SELECT kind,payload FROM tasks WHERE id=?',(owner['id'],))
        parent_body=db.loads((parent or {}).get('payload'),{})
        if parent and parent['kind'] in WRITING_KINDS and not parent_body.get('paper_plan_revision'):
            if active:fail('PLAN_LEGACY_SESSION','原任务保留旧协议；采用方案后请建立明确的新执行，不能混合版本',409)
            return result
    required=db.setting('paper_plan_required:'+pid,False)
    if not active:
        if required:
            # Queue creation may be used by recovery/audit callers before a
            # plan exists. Keep the task explicitly blocked at dispatch time;
            # do not silently bind it to a guessed or foreign plan.
            if kind=='write_paper' and not result.get('paper_plan_revision') and not result.get('section_id'):
                result['paper_plan_pending']=True
                return result
            fail('PLAN_NOT_ACCEPTED','请先完成并采用全文写作方案，材料缺口会按任务显示',409)
        return result
    requested=result.get('paper_plan_revision')
    if requested and requested!=active['revision_id']:fail('PLAN_VERSION_CONFLICT','请求使用的方案已被替代',409)
    plan=plans.validate_current(pid,active['revision_id'],independent=result.get('independent_regeneration') is True)
    result.update(paper_plan_revision=plan['id'],paper_plan_protocol=PROTOCOL,paper_plan_compiler=COMPILER)
    return result


def from_task(task, *, remote=False):
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload') or {}
    revision=body.get('paper_plan_revision')
    if not revision:return None
    if body.get('paper_plan_compiler')!=COMPILER:fail('PLAN_PROTOCOL_CHANGED','计划编译协议不匹配，请保留原任务并建立兼容执行',409)
    return plans.validate_current(task['project_id'],revision,remote=remote,independent=body.get('independent_regeneration') is True)


def section_tasks(plan,sid):
    nodes={n['id']:n for n in plan['content']['nodes']}
    selected=[t for t in plan['content']['tasks'] if nodes[t['node_id']]['section_id']==sid]
    remaining={t['id']:t for t in selected};ordered=[]
    while remaining:
        ready=[t for t in selected if t['id'] in remaining and not any(e['relation']=='follows_output' and e['consumer']==t['id'] and e['producer'] in remaining for e in plan['content']['edges'])]
        if not ready:fail('PLAN_DEPENDENCY_CYCLE','节内任务依赖无法形成执行顺序')
        for t in ready:ordered.append(t);remaining.pop(t['id'])
    return ordered


def dependencies(plan,sid):
    tasks={t['id']:t for t in plan['content']['tasks']}; nodes={n['id']:n for n in plan['content']['nodes']}
    section_of=lambda tid:nodes[tasks[tid]['node_id']]['section_id']
    deps={section_of(e['producer']) for e in plan['content']['edges'] if e['relation']=='follows_output' and section_of(e['consumer'])==sid and section_of(e['producer'])!=sid}
    sections={n['section_id']:n['kind'] for n in nodes.values() if not n['heading_node_id']}
    if sections.get(sid) in ('conclusion','abstract','abstract_en'):
        deps|={identity for identity,kind in sections.items() if kind not in ('conclusion','abstract','abstract_en') and section_tasks(plan,identity)}
    if sections.get(sid) in ('abstract','abstract_en'):deps|={identity for identity,kind in sections.items() if kind=='conclusion'}
    if sections.get(sid)=='abstract_en':deps|={identity for identity,kind in sections.items() if kind=='abstract'}
    return deps


def semantic_hash(plan,sid):
    content=plan['content']; tasks=section_tasks(plan,sid)
    req_ids={r for t in tasks for r in t['evidence_requirement_ids']}; visual_ids={v for t in tasks for v in t['visual_ids']}
    visuals=[v for v in content['visuals'] if v['id'] in visual_ids]
    req_ids.update(r for v in visuals for r in v['requirement_ids'])
    requirements=[r for r in content['requirements'] if r['id'] in req_ids]
    evidence_ids={eid for r in requirements for eid in r['evidence_ids']}
    from .outline_binding import meaning
    return digest({'compiler':COMPILER,'research_question':content['research_question'],'work_scope':content['work_scope'],
        'terminology':{**{r['zh']:r['en'] for r in plan['basis'].get('terms',[])},**content['terminology']},'tasks':tasks,'requirements':requirements,'visuals':visuals,
        'node_semantics':[{**meaning(plan,n),**{k:n[k] for k in ('id','section_id','parent_id','heading_node_id','purpose','receives','delivers','scope_out')}} for n in content['nodes'] if n['section_id']==sid],
        'edges':[e for e in content['edges'] if e['consumer'] in {t['id'] for t in tasks}],
        'evidence_versions':{eid:plan['lineage'].get('evidence_versions',{}).get(eid) for eid in evidence_ids},
        'method':content['abstract_plan']['approach'],'edge_inputs':_edge_inputs(plan,sid),
        'summary_plan':content['abstract_plan'] if any(n['section_id']==sid and n['kind'] in ('abstract','abstract_en','conclusion') for n in content['nodes']) else None,
        'rule_package_id':plan['basis']['rule_package_id']})


def _source_type(item):
    kind=item['kind']; origin=item['origin_type']
    use=item.get('payload',{}).get('material_use') or {}
    if kind=='guidance_observation' or use.get('intent')=='guidance':return 'guidance'
    if origin=='code':return 'test_definition' if kind=='test_definition' else 'code'
    if origin=='artifact' and kind in ('test_run','data_result','deployment'):
        return {'test_run':'execution','data_result':'data','deployment':'deployment'}[kind]
    if kind=='literature':return 'literature'
    if kind=='test_definition':return 'test_definition'
    if origin=='author':return 'author'
    return 'material'


def requirement_status(pid,plan,req,remote=False):
    from .writing_agent import evidence
    observations=[];issues=[]
    for eid in req['evidence_ids']:
        try:
            item=evidence.get(pid,eid,remote=remote)
            if not item['version_current'] or item['validity']!='current':issues.append('观察版本已过期：'+eid);continue
            typ=_source_type(item)
            if typ not in req['source_types']:issues.append('来源类型不适用：'+eid);continue
            if item['origin_type']=='code' and not req['expected_scope'].get('snapshot_id') and plan['basis'].get('target_snapshot_id') and item['origin_id']!=plan['basis']['target_snapshot_id']:
                issues.append('代码观察不属于本方案选定的项目快照：'+eid);continue
            payload=item['payload']; metadata=payload.get('metadata') or {}
            actual={**payload,**metadata,'origin_id':item['origin_id']}
            if item['origin_type']=='code':actual.setdefault('snapshot_id',item['origin_id'])
            def scope_value(key):
                cursor=actual
                for part in key.split('.'):
                    if not isinstance(cursor,dict) or part not in cursor:return None
                    cursor=cursor[part]
                return cursor
            if any(scope_value(key) is None or expected not in (str(scope_value(key)),db.dumps(scope_value(key))) for key,expected in req['expected_scope'].items()):
                issues.append('版本、环境或适用范围不匹配：'+eid);continue
            if typ in ('execution','deployment') and plan['basis'].get('target_snapshot_id') and not req['expected_scope'].get('snapshot_id'):
                recorded=metadata.get('snapshot_id') or metadata.get('target_snapshot_id') or payload.get('snapshot_id')
                if recorded!=plan['basis']['target_snapshot_id']:
                    issues.append('运行记录尚未与本方案项目版本对应：'+eid);continue
            if typ in ('execution','data','deployment') and not req['expected_scope']:
                issues.append('结果要求尚未明确适用版本或环境：'+req['id']);continue
            observations.append(item)
        except __import__('fastapi').HTTPException as error:
            if error.status_code==403:raise
            issues.append(str(error.detail))
    binding=next((b for b in plan['validation'].get('semantic',{}).get('bindings',[]) if b['requirement_id']==req['id']),None)
    if not observations:issues.append('未取得适用的原始依据')
    if not binding or binding['status']!='supports':issues.append('语义支持尚未成立或仅部分支持')
    elif set(binding['evidence_ids'])!={r['id'] for r in observations}:issues.append('核验范围与实际可用依据不一致')
    return {'id':req['id'],'ready':not issues,'issues':issues,'evidence_ids':[r['id'] for r in observations],
            'support':binding['status'] if binding else 'not_checked','observations':observations}


def readiness(pid,plan,remote=False,candidates=None):
    statuses={r['id']:requirement_status(pid,plan,r,remote) for r in plan['content']['requirements']}
    reqs={r['id']:r for r in plan['content']['requirements']}; prepared={r['preparation_id']:r for r in db.rows('SELECT * FROM paper_plan_preparation WHERE project_id=? AND plan_revision=?',(pid,plan['id']))}
    nodes={n['id']:n for n in plan['content']['nodes']}; task_states=[]
    prep_map={p['id']:p for p in plan['content']['preparations']};visual_map={v['id']:v for v in plan['content']['visuals']}
    from .paper_plan_preparation_receipts import ready as preparation_ready
    def prep_ready(identity):return preparation_ready(pid,plan,prep_map[identity],statuses)
    for task in plan['content']['tasks']:
        gaps=[{'requirement_id':rid,'issues':statuses[rid]['issues']} for rid in task['evidence_requirement_ids'] if reqs[rid]['required'] and not statuses[rid]['ready']]
        for edge in plan['content']['edges']:
            if edge['consumer']!=task['id'] or edge['relation'] not in ('needs_evidence','needs_result'):continue
            producer=edge['producer']
            if producer in statuses and not statuses[producer]['ready']:gaps.append({'requirement_id':producer,'issues':statuses[producer]['issues']})
            elif producer not in statuses and not prep_ready(producer):gaps.append({'preparation_id':producer,'issues':['准备产物尚未满足完成条件']})
        task_states.append({'id':task['id'],'section_id':nodes[task['node_id']]['section_id'],'ready':not gaps,'gaps':gaps})
    from .paper_plan_upstream import collect
    local={sid:{t['id'] for t in task_states if t['section_id']==sid and t['ready']} for sid in {t['section_id'] for t in task_states}}
    for item in task_states:
        _,_,gaps=collect(pid,plan,item['section_id'],[item['id']],candidates,batch_ids=local[item['section_id']])
        item['gaps'].extend(gaps);item['ready']=not item['gaps']
    by_id={t['id']:t for t in task_states}
    for _ in task_states:
        changed=False
        for edge in plan['content']['edges']:
            if edge['relation']!='follows_output':continue
            before=by_id[edge['producer']];after=by_id[edge['consumer']]
            if before['section_id']==after['section_id'] and not before['ready'] and after['ready']:
                after['ready']=False;after['gaps'].append({'task_id':before['id'],'issues':['前置任务尚不可执行']});changed=True
        if not changed:break
    return {'tasks':task_states,'requirements':[{k:v for k,v in r.items() if k!='observations'} for r in statuses.values()],
            'planned_tasks':len(task_states),'ready_tasks':sum(t['ready'] for t in task_states),
            'core_gaps':plan['content']['unresolved_core']}


def attach_context(task,section,context,manifest,task_ids=None,seed_id=None):
    plan=from_task(task,remote=True)
    if not plan:return
    from .paper_plan_sources import assert_current
    assert_current(task['project_id'])
    sid=section['id'];all_tasks=section_tasks(plan,sid)
    if not all_tasks:return
    if task.get('kind')=='write_paper' and not context.get('paper_draft_sections'):
        from .paper_writing import candidate_context
        context.update(candidate_context(task,sid))
    candidates={row.get('section_id') or row.get('id'):row for row in [*context.get('related_sections',[]),*context.get('paper_draft_sections',[])]}
    status=readiness(task['project_id'],plan,remote=True,candidates=candidates)
    from .paper_plan_selection import select
    selected,previous=select(task,section,plan,status,task_ids,seed_id)
    if previous:context['_paper_plan_previous']=previous
    manifest.update(section_id=sid,core_version_id=plan['adopted_output']['scope'].get('core_version_id'),contract_version_id=plan['adopted_output']['contract_heads'].get(sid),rule_package_id=plan['adopted_output']['scope']['rule_package_id'],target_snapshot_id=plan['adopted_output']['scope'].get('target_snapshot_id'))
    content=plan['content']; required={rid for t in selected for rid in t['evidence_requirement_ids']}; selected_visuals=[v for v in content['visuals'] if v['anchor_task_id'] in {t['id'] for t in selected}]
    required.update(rid for v in selected_visuals for rid in v['requirement_ids'])
    selected_ids={t['id'] for t in selected};req_map={r['id']:r for r in content['requirements']};preps={p['id']:p for p in content['preparations']}
    for edge in content['edges']:
        if edge['consumer'] not in selected_ids or edge['relation'] not in ('needs_evidence','needs_result'):continue
        if edge['producer'] in req_map:required.add(edge['producer'])
        elif edge['producer'] in preps:required.update(preps[edge['producer']]['requirement_ids'])
    reqs=[r for r in content['requirements'] if r['id'] in required]
    eids={eid for r in reqs for eid in r['evidence_ids']}
    from .writing_agent import evidence
    actual=[evidence.get(task['project_id'],eid,remote=True) for eid in sorted(eids)]
    existing={r['id']:r for r in context.get('project_evidence',[])}
    existing.update({r['id']:r for r in actual});context['project_evidence']=list(existing.values())
    for row in actual:
        manifest.setdefault('evidence_versions',{})[row['id']]=row['origin_version']
        manifest.setdefault('permission_stamps',{})[row['id']]=evidence.permission_stamp(task['project_id'],row['id'])
    payload={'revision_id':plan['id'],'semantic_hash':semantic_hash(plan,sid),'compiler':COMPILER,
             'research_question':content['research_question'],'work_scope':content['work_scope'],
             'terminology':content['terminology'],'tasks':selected,'all_tasks':all_tasks,'requirements':reqs,'visuals':selected_visuals,'dependencies':_edge_inputs(plan,sid),
             'nodes':[n for n in content['nodes'] if n['section_id']==sid],
             'abstract_plan':content['abstract_plan'] if section['kind'] in ('abstract','abstract_en','conclusion') else None}
    from .writing_concurrency import enabled as parallel_writing
    if parallel_writing(task):
        payload['draft_dependencies']=[{'producer':edge['producer'],'consumer':edge['consumer']}
            for edge in content['edges'] if edge['relation']=='follows_output']
    context['paper_plan']=payload
    points=[{'id':t['id'],'text':t['question'],'source':'accepted_paper_plan','required':True} for t in selected]
    brief=context.setdefault('writing_brief',{})
    brief.update(points=points,target_words=sum((t['words_min']+t['words_max'])//2 for t in selected),
        paragraph_plan={'advisory':True,'count':len(selected),'total_words':sum((t['words_min']+t['words_max'])//2 for t in selected),
                        'paragraphs':[{'index':i,'purpose':t['question'],'target_words':(t['words_min']+t['words_max'])//2,'point_ids':[t['id']]} for i,t in enumerate(selected)]})
    brief['hash']=digest({k:v for k,v in brief.items() if k!='hash'})
    materials=context.get('chapter_materials')
    if materials is not None:
        allowed={v['existing_plan_id'] for v in selected_visuals if v['existing_plan_id']}
        materials['visual_plans']=[v for v in materials.get('visual_plans',[]) if v['id'] in allowed]
        missing=allowed-{v['id'] for v in materials['visual_plans']}
        if missing or any(not isinstance(v.get('spec'),dict) or not v['spec'].get('kind') for v in materials['visual_plans']):
            fail('PLAN_VISUAL_PLAN_INCOMPLETE','已选图表缺少当前实际规格或来源，请刷新材料后修订计划',409,visual_plan_ids=sorted(missing))
    from .paper_plan_upstream import collect
    upstream,outputs,gaps=collect(task['project_id'],plan,sid,[t['id'] for t in selected],candidates)
    if gaps:fail('PLAN_UPSTREAM_MISSING','所需上游实际正文尚未产生，未派发模型请求',409,tasks=gaps)
    context['paper_plan_upstream']=outputs
    selected_ids=[t['id'] for t in selected]
    manifest['paper_plan']={'upstream_inputs':upstream,'upstream_text_hashes':{},'revision_id':plan['id'],'section_id':sid,'semantic_hash':payload['semantic_hash'],
        'task_ids':selected_ids,'partial':set(selected_ids)!={t['id'] for t in all_tasks},'required_evidence_ids':sorted(eids),'compiler':COMPILER}
    if previous:manifest['paper_plan']['seed_execution_id']=previous['id']


def argument_plan(pid,section,context,brief):
    select_visuals(context,complete=True)
    p=context['paper_plan']; rows=[]
    for t in p['tasks']:
        reqs=[r for r in p['requirements'] if r['id'] in t['evidence_requirement_ids']]
        rows.append({'id':t['id'],'point_ids':[t['id']],'question':t['question'],'role':'analysis',
            'claim_ids':t['claim_ids'],'candidate_sources':[{'id':eid,'type':'evidence','support':'requires_final_verification'} for r in reqs for eid in r['evidence_ids']],
            'relation_to_previous':None,'analysis_goal':'；'.join(t['analysis'] or t['required_points']),
            'expected_information_gain':t['question'],'required_points':t['required_points'],'acceptance':t['acceptance'],
            'evidence_requirement':reqs,'gaps':[], 'visual_plan_ids':[v['existing_plan_id'] for v in p['visuals'] if v['id'] in t['visual_ids'] and v['existing_plan_id']],
            'plan_visual_requirement_ids':t['visual_ids'],'atomic_group':t['atomic_group']})
    value={'schema':'writing.argument_plan.v1','project_id':pid,'section_id':section['id'],'base_revision_id':section.get('current_revision_id'),
        'research_question':p['research_question'],'section_goal':section['goal'],'claims':context.get('thesis_core',{}).get('claims',[]),
        'argument_edges':[],'paragraph_cards':rows,'forbidden':brief.get('forbidden',[]),'basis':'accepted_paper_plan',
        'support_status':'requires_final_verification','brief_hash':brief.get('hash'),'source_versions':{'paper_plan':p['revision_id']},'basis_hash':p['semantic_hash']}
    value['hash']=digest(value)
    return value


def _canonical_wire_context(value):
    """Validate reversible aliases before inspecting actual source records."""
    if not isinstance(value,dict):return value
    from .writing_request import WIRE_FIELD,expand_model_context
    if WIRE_FIELD in value:return expand_model_context(value)
    from .paper_review_wire import FIELD,expand
    return expand(value) if FIELD in value else value


def validate_manifest(pid,manifest,*,remote=True,context=None,frozen_plan_revision=None):
    ref=manifest.get('paper_plan')
    if not ref:return
    if frozen_plan_revision:
        if frozen_plan_revision!=ref['revision_id']:fail('EXECUTION_FROZEN_VERSION','正文来源计划与任务冻结快照不一致',409)
        plan=plans.get(pid,frozen_plan_revision)
        if plan.get('state') not in ('accepted','superseded'):
            fail('EXECUTION_FROZEN_VERSION','冻结计划状态不可用',409)
        plans.validate_lineage(pid,plan['lineage'],remote=remote)
    else:plan=plans.validate_current(pid,ref['revision_id'],remote=remote)
    if ref.get('semantic_hash')!=semantic_hash(plan,ref['section_id']):fail('PLAN_VERSION_CONFLICT','当前任务的计划语义已变化',409)
    if context is not None:
        context=_canonical_wire_context(context)
        provided=set()
        def visit(value):
            if isinstance(value,dict):
                if value.get('id') and isinstance(value.get('payload'),dict):provided.add(value['id'])
                for nested in value.values():visit(nested)
            elif isinstance(value,list):
                for nested in value:visit(nested)
            elif isinstance(value,str) and value.startswith(('{','[')):
                parsed=db.loads(value,None)
                if parsed is not None:visit(parsed)
        visit(context)
        if set(ref.get('required_evidence_ids',[]))-provided:
            fail('PLAN_CONTEXT_INCOMPLETE','实际请求缺少计划所要求的原始依据，不能仅按目录写作',409,
                 missing_evidence_ids=sorted(set(ref['required_evidence_ids'])-provided))


def container_candidate(task,section,payload):
    plan=from_task(task)
    if not plan or section_tasks(plan,section['id']):return None
    doc={'type':'doc','content':[]};ref={'revision_id':plan['id'],'section_id':section['id'],'semantic_hash':semantic_hash(plan,section['id']),'required_evidence_ids':[],'compiler':COMPILER}
    return {'section_id':section['id'],'base_revision_id':section.get('current_revision_id'),'document':doc,'text':'',
        'paper_plan_container':True,'missing_materials':[],'citation_proposals':[],'manifest':{'paper_plan':ref},'notes':'目录容器由子节持有正文，未重复生成。','validation_attempts':[]}


def is_container(item,pid=None):
    if not isinstance(item,dict) or item.get('paper_plan_container') is not True:return False
    ref=item.get('manifest',{}).get('paper_plan')
    if not ref:return False
    row=db.one('SELECT project_id FROM paper_plan_revisions WHERE id=?',(ref['revision_id'],))
    if not row or pid and row['project_id']!=pid:return False
    plan=plans.get(row['project_id'],ref['revision_id'])
    return not section_tasks(plan,item.get('section_id')) and any(n['section_id']==item.get('section_id') for n in plan['content']['nodes']) and not documents.plain(item.get('document',{})).strip()


def review_document(task,section,doc,context,manifest):
    ref=manifest.get('paper_plan')
    if not ref:return None
    plan=from_task(task,remote=True);all_tasks=section_tasks(plan,section['id'])
    selected_ids=set(ref.get('task_ids',[t['id'] for t in all_tasks]))
    previous=context.get('_paper_plan_previous')
    carried={i['task_id'] for i in previous['coverage']['items'] if i['status']=='covered'} if previous else set()
    tasks=[t for t in all_tasks if t['id'] in selected_ids|carried]
    if not tasks:return None
    from .writing_flow import _cached_call
    system='独立核对正文是否实际完成已采用任务。任务编号出现不证明覆盖。逐项核对问题、必需解释、限定和完成标准，不能根据作者自报宣布完成。返回符合schema的JSON；每项列出实际正文node_ids、covered/partial/missing和具体原因。指出无依据的额外效果断言、图文冲突及占位，放入findings，严重问题severity=blocker。只有完整核对所给全部正文，coverage_complete才可为true。'
    from .writing_agent import evidence
    carried_reqs={rid for t in tasks for rid in t['evidence_requirement_ids']}
    all_evidence={r['id']:r for r in context.get('project_evidence',context.get('evidence',[]))}
    for requirement in plan['content']['requirements']:
        if requirement['id'] not in carried_reqs:continue
        for eid in requirement['evidence_ids']:
            item=evidence.get(task['project_id'],eid,remote=True);all_evidence[eid]=item
            manifest.setdefault('evidence_versions',{})[eid]=item['origin_version']
            manifest.setdefault('permission_stamps',{})[eid]=evidence.permission_stamp(task['project_id'],eid)
    request={'tasks':tasks,'document':doc,'requirements':context.get('paper_plan',{}).get('requirements',[]),'current_project_basis':plan['adopted_output'].get('scope',plan['basis']),
             'evidence':list(all_evidence.values()),'source_originals':context.get('sources',[]),'knowledge_units':context.get('knowledge_units',[]),'document_readings':context.get('document_readings',[]),'upstream_outputs':context.get('paper_plan_upstream',[]),'schema':CoverageReview.model_json_schema()}
    response=_cached_call(task,system,request,{**manifest,'plan_coverage_document_hash':digest(doc)},stage='paper_plan_coverage')
    from .provider import parse_json
    review=CoverageReview.model_validate(parse_json(response['text'])).model_dump()
    if {r['task_id'] for r in review['items']}!={t['id'] for t in tasks} or len(review['items'])!=len(tasks):
        fail('PLAN_COVERAGE_INCOMPLETE','任务覆盖审查遗漏或重复了任务',409)
    nodes={n.get('attrs',{}).get('nodeId'):n for n in documents.nodes(doc) if n.get('attrs',{}).get('nodeId')}
    plan_nodes={n['id']:n for n in plan['content']['nodes'] if n['section_id']==section['id']}
    anchors={n['heading_node_id']:n['id'] for n in plan_nodes.values() if n['heading_node_id']}
    owners={};owner=next((n['id'] for n in plan_nodes.values() if not n['heading_node_id']),None)
    for block in doc.get('content',[]):
        identity=block.get('attrs',{}).get('nodeId')
        if identity in anchors:owner=anchors[identity]
        for nested in documents.nodes(block):owners[nested.get('attrs',{}).get('nodeId')]=owner
    by_task={t['id']:t for t in tasks}
    for item in review['items']:
        if set(item['node_ids'])-set(nodes) or item['status']=='covered' and not item['node_ids']:
            fail('PLAN_COVERAGE_INVALID','覆盖报告没有定位真实正文节点',409)
        if anchors and any(owners.get(nid)!=by_task[item['task_id']]['node_id'] for nid in item['node_ids']):
            item['status']='partial';item['reason']+='；段落不在该任务所属的小节下'
        item['spans']=[{'node_id':nid,'start_cp':0,'end_cp':len(documents.plain(nodes[nid])),'text_hash':digest(documents.plain(nodes[nid]))} for nid in item['node_ids']]
    from .paper_plan_upstream import task_meaning
    identity=db.uid(); report={'task_semantic_hashes':{t['id']:task_meaning(plan,t['id']) for t in tasks},**review,'document_hash':digest(doc),'plan_revision':plan['id'],'semantic_hash':ref['semantic_hash'],'run_id':response.get('run_id')}
    for finding in review['findings']:
        if finding.get('severity') not in ('blocker','warning','info'):fail('PLAN_COVERAGE_INVALID','覆盖核对返回未知问题等级')
    checked=review['coverage_complete'] and all(i['status']=='covered' for i in review['items']) and not any(f['severity']=='blocker' for f in review['findings']) and not manifest.get('paper_plan_unresolved_fields')
    from .task_transitions import assert_current
    assert_current(task)
    manifest['paper_plan_coverage']={'execution_id':identity,'document_hash':digest(doc),'covered':checked,'complete':checked and len(tasks)==len(all_tasks),'task_ids':[t['id'] for t in tasks],'plan_revision':plan['id']}
    db.execute('INSERT INTO paper_plan_execution VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(identity,task['project_id'],plan['id'],task['id'],section['id'],ref['semantic_hash'],digest(doc),db.dumps(doc),db.dumps(manifest),db.dumps(report),('checked' if len(tasks)==len(all_tasks) else 'partial_checked') if checked else 'needs_revision',db.now()))
    if not checked:manifest.setdefault('writing_quality_blockers',[]).append({'code':'PLAN_TASKS_NOT_COVERED','message':'部分规划任务未完成','items':review['items']})
    return report


def validate_coverage(pid,doc,manifest,strict=True,*,frozen_plan_revision=None):
    ref=manifest.get('paper_plan')
    if not ref:return
    validate_manifest(pid,manifest,remote=False,frozen_plan_revision=frozen_plan_revision)
    if strict:validate_execution_inputs(pid,manifest)
    plan=plans.get(pid,ref['revision_id'])
    if not section_tasks(plan,ref['section_id']):return
    report=manifest.get('paper_plan_coverage') or {}
    row=db.one('SELECT * FROM paper_plan_execution WHERE id=? AND project_id=? AND plan_revision=?',(report.get('execution_id'),pid,ref['revision_id']))
    if not row or row['document_hash']!=digest(doc) or row['semantic_hash']!=ref['semantic_hash'] or strict and row['state'] not in ('checked','partial_checked'):
        fail('PLAN_COVERAGE_STALE','实际正文尚未完成对应方案的覆盖核对，或人工编辑/合并后检查已过期',409)


def export_status(pid,frozen,strict=False):
    plan=plans.validate_current(pid)
    if not plan:return {'protocol':'legacy','complete':False,'findings':[]}
    findings=[]; status=readiness(pid,plan)
    for section in frozen['sections']:
        if not section_tasks(plan,section['id']):continue
        revision=frozen['revisions'].get(section['id']) or frozen['revisions'].get(section.get('current_revision_id'))
        if not revision:
            findings.append({'section_id':section['id'],'code':'PLAN_BODY_MISSING','message':'对应正文尚未生成或采用'});continue
        doc=db.loads(revision['document'],{})
        match=db.one("SELECT * FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND section_id=? AND document_hash=? AND semantic_hash=? AND state='checked' ORDER BY created_at DESC LIMIT 1",
            (pid,plan['id'],section['id'],digest(doc),semantic_hash(plan,section['id'])))
        if match:
            try:validate_execution_inputs(pid,db.loads(match['manifest'],{}))
            except __import__('fastapi').HTTPException as error:findings.append({'section_id':section['id'],'code':'PLAN_UPSTREAM_CHANGED','message':str(error.detail)})
        if not match:findings.append({'section_id':section['id'],'code':'PLAN_COVERAGE_STALE','message':'当前实际正文没有有效覆盖报告'})
    findings.extend({'code':'PLAN_MATERIAL_MISSING','task_id':t['id'],'message':'关键材料未就绪','gaps':t['gaps']} for t in status['tasks'] if not t['ready'])
    for v in plan['content']['visuals']:
        if not v['required']:continue
        from .paper_plan_visuals import status as visual_status
        finding=visual_status(pid,plan,v,frozen)
        if finding:findings.append(finding)
    report={'plan_revision':plan['id'],'complete':not findings,'findings':findings}
    if strict and findings:fail('PLAN_EXPORT_BLOCKED','正式导出前请处理方案、材料、图表和当前正文的未决项',409,report=report)
    return report

def task_groups(context):
    """Deterministic contiguous groups; an atomic task cluster is never sliced."""
    tasks=(context.get('paper_plan') or {}).get('tasks',[])
    if not tasks:return []
    clusters=[]
    for task in tasks:
        identity=task.get('atomic_group') or task['id']
        if clusters and clusters[-1][0]==identity:clusters[-1][1].append(task)
        else:clusters.append((identity,[task]))
    identities=[key for key,_ in clusters]
    if len(identities)!=len(set(identities)):fail('PLAN_GROUPING_INVALID','不可拆任务簇在顺序中不连续，请调整计划')
    groups=[];pending=[];words=0
    for _,cluster in clusters:
        size=sum(t['words_max'] for t in cluster)
        if size>6000:fail('PLAN_CLUSTER_TOO_LARGE','不可拆任务簇超过单次可验收范围，请先拆成明确子任务；原任务未截断',409,task_ids=[t['id'] for t in cluster],words_max=size)
        if pending and (words+size>1500 or len(pending)+len(cluster)>6):groups.append(pending);pending=[];words=0
        pending.extend(cluster);words+=size
    if pending:groups.append(pending)
    return groups


def unit_context(section,context,cards,index,total,previous,delegate):
    groups=task_groups(context)
    if total!=len(groups) or not 0<=index<len(groups):fail('PLAN_GROUPING_INVALID','恢复时任务分组与已固定计划不一致',409)
    selected=groups[index];ids={t['id'] for t in selected};local=deepcopy(context)
    local['_paper_plan_unit_compiled']=True;local['paper_plan']['tasks']=selected
    local['paper_plan_unit']={'index':index,'total':total,'task_ids':[t['id'] for t in selected]}
    wanted=[c for c in cards if c['id'] in ids]
    target=sum((t['words_min']+t['words_max'])//2 for t in selected)
    result=delegate({**section,'target_words':target},local,wanted,0,1,previous)
    result['paper_plan_unit']=local['paper_plan_unit']
    return result


def ensure_candidate(task,item,section=None,context=None):
    if not isinstance(item,dict) or not item.get('document') or item.get('validation_error'):return item
    plan=from_task(task)
    if not plan:return item
    section=section or security.require_section(item['section_id'])
    if is_container(item,task['project_id']):return item
    manifest=item.setdefault('manifest',{})
    old=manifest.get('paper_plan_coverage') or {}
    if old.get('document_hash')==digest(item['document']) and old.get('plan_revision')==plan['id']:return item
    if item.get('delivery_review',{}).get('status')=='pending':return item
    local=context or {}
    attach_context(task,section,local,manifest)
    item['paper_plan_coverage']=review_document(task,section,item['document'],local,manifest)
    return item


def attach_agent_context(pid,sid,payload,manifest):
    active=plans.head(pid)
    if not active:
        from .task_transitions import active_owner
        if db.setting('paper_plan_required:'+pid,False) and active_owner() is None:fail('PLAN_NOT_ACCEPTED','请先采用全文方案',409)
        return
    from .task_transitions import active_owner
    owner=active_owner();task=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],)) if owner else None
    if task and not db.loads(task['payload'],{}).get('paper_plan_revision'):
        fail('PLAN_LEGACY_SESSION','此旧会话没有采用方案快照，请建立基于当前方案的新会话',409)
    task=task or {'project_id':pid,'payload':{'paper_plan_revision':active['revision_id'],'paper_plan_compiler':COMPILER}}
    section=security.require_section(sid)
    attach_context(task,section,payload,manifest)
    actual={r['id']:r for r in payload.get('evidence',[])}
    actual.update({r['id']:r for r in payload.pop('project_evidence',[])})
    payload['evidence']=list(actual.values())
    payload['argument_plan']=argument_plan(pid,section,payload,payload.get('writing_brief',{}))
    manifest['pinned_evidence_ids']=sorted(set(manifest.get('pinned_evidence_ids',[]))|set(manifest.get('paper_plan',{}).get('required_evidence_ids',[])))

def validate_wire(pid,manifest,user):
    """Prompt aliases may change identifiers, but cannot replace actual originals."""
    ref=manifest.get('paper_plan')
    if not ref:return
    parsed=_canonical_wire_context(db.loads(user,None));strings=[]
    def visit(value):
        if isinstance(value,str):strings.append(value)
        elif isinstance(value,dict):
            for nested in value.values():visit(nested)
        elif isinstance(value,list):
            for nested in value:visit(nested)
    visit(parsed if parsed is not None else user)
    from .writing_agent import evidence
    for upstream in ref.get('upstream_inputs',[]):
        if not any(digest(text)==upstream['text_hash'] for text in strings):
            fail('PLAN_CONTEXT_INCOMPLETE','最终发送内容缺少实际消费的上游正文',409,section_id=upstream['section_id'])
    for eid in ref.get('required_evidence_ids',[]):
        item=evidence.get(pid,eid,remote=True);payload=item['payload']
        fragments=[]
        if isinstance(payload.get('text'),str) and payload['text'].strip():fragments.append(payload['text'])
        else:
            fragments=[p['text'] for p in payload.get('passages',[]) if isinstance(p,dict) and p.get('text')]
        if fragments and any(not any(fragment in text for text in strings) for fragment in fragments):
            fail('PLAN_CONTEXT_INCOMPLETE','最终发送内容未保留本任务必需的原始材料',409,evidence_id=eid)

def arrange_document(task,section,doc,data,paragraph_node_ids,manifest,context=None):
    """Bind declared tasks to actual blocks and preserve one real heading tree."""
    ref=manifest.get('paper_plan')
    if not ref:return doc
    manifest['paper_plan_unresolved_fields']=list(data.get('unresolved_claims',[]))
    plan=from_task(task);nodes={n['id']:n for n in plan['content']['nodes'] if n['section_id']==section['id']}
    selected=section_tasks(plan,section['id']);known={t['id']:t for t in selected};bindings={}
    anchored={n['heading_node_id']:n['id'] for n in nodes.values() if n['heading_node_id']}
    for index,paragraph in enumerate(data.get('paragraphs',[])):
        nid=paragraph_node_ids[index] if index<len(paragraph_node_ids) else None
        if not nid:continue
        declared=paragraph.get('plan_task_ids') or paragraph.get('brief_points') or []
        if set(declared)-set(ref.get('task_ids',known)):fail('PLAN_TASK_BINDING_INVALID','段落引用未知规划任务，已保留原始响应')
        allowed=ref.get('task_ids',list(known))
        if not declared and len(allowed)==1:declared=list(allowed)
        if not declared and (ref.get('partial') or (context or {}).get('_paper_plan_previous')) and not paragraph.get('preserve_node_id'):
            fail('PLAN_TASK_BINDING_MISSING','局部起草必须声明实际任务，不能丢失健康任务的归属与正文')
        if not declared and anchored and not paragraph.get('preserve_node_id'):
            fail('PLAN_TASK_BINDING_MISSING','章内小节起草必须声明段落所属任务，不能按位置猜测')
        if len({known[tid]['node_id'] for tid in declared})>1:
            fail('PLAN_PARAGRAPH_OWNER','一个段落不能跨多个小节持有正文')
        if declared:bindings[nid]=list(dict.fromkeys(declared))
    from .paper_plan_selection import merge_partial
    doc,bindings=merge_partial(section,doc,bindings,context or {'paper_plan':{'all_tasks':selected}},manifest)
    manifest['paper_plan_task_bindings']=bindings
    if not anchored:return doc
    roots=[n['id'] for n in nodes.values() if not n['heading_node_id']]
    if len(roots)!=1:fail('PLAN_HEADING_INVALID','章内规划需要一个明确的正文根所有者')
    root=roots[0];existing=documents.current(section);old=db.loads(existing['document'],{}) if existing else {}
    old_owner={};owner=root
    for block in old.get('content',[]):
        identity=block.get('attrs',{}).get('nodeId')
        if identity in anchored:owner=anchored[identity]
        old_owner[identity]=owner
    groups={nid:[] for nid in nodes};headings={};by_id={b.get('attrs',{}).get('nodeId'):b for b in doc.get('content',[])}
    if plan.get('outline_revision_id'):
        headings.update({b['attrs']['nodeId']:b for b in old.get('content',[]) if b['type']=='heading' and b['attrs']['nodeId'] in anchored})
    owners={nid:known[ids[0]]['node_id'] for nid,ids in bindings.items()}
    for block in doc.get('content',[]):
        identity=block.get('attrs',{}).get('nodeId');attrs=block.get('attrs',{})
        if identity in anchored:headings.setdefault(identity,block);continue
        if block['type']=='heading' and plan.get('outline_revision_id'):fail('PLAN_HEADING_INVALID','候选包含未确认的小节标题',409)
        explanation=attrs.get('explanationNodeId')
        assigned=owners.get(identity) or owners.get(explanation) or old_owner.get(identity) or root
        groups[assigned].append(block)
    result=[]
    for node in plan['content']['nodes']:
        if node['id'] not in nodes:continue
        anchor=node['heading_node_id']
        if anchor:
            if anchor not in headings:fail('PLAN_HEADING_MISSING','生成结果丢失已登记的小节标题',409)
            result.append(headings[anchor])
        result.extend(groups[node['id']])
    return documents.normalize({'type':'doc','content':result})

def _edge_inputs(plan,sid):
    content=plan['content'];nodes={n['id']:n for n in content['nodes']};tasks={t['id']:t for t in content['tasks']}
    entities={r['id']:r for key in ('nodes','tasks','requirements','visuals','preparations') for r in content[key]}
    selected={t['id'] for t in section_tasks(plan,sid)};result=[]
    for edge in content['edges']:
        if edge['consumer'] not in selected or edge['relation']=='references':continue
        producer=entities[edge['producer']]
        fields=edge['consumed_fields']
        if any(field not in producer for field in fields):fail('PLAN_DEPENDENCY_FIELD','依赖声明了不存在的消费字段')
        result.append({'relation':edge['relation'],'producer':edge['producer'],
                       'value':{k:producer[k] for k in fields} if fields else producer})
    return result


def reuse_unchanged(pid,old_plan,new_plan):
    """Copy an auditable check receipt only for identical local meaning and text."""
    count=0
    sections=db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived'",(pid,))
    for section in sections:
        sid=section['id']
        if not section_tasks(new_plan,sid) or not section_tasks(old_plan,sid):continue
        meaning=semantic_hash(new_plan,sid)
        if semantic_hash(old_plan,sid)!=meaning:continue
        revision=documents.current(section)
        if not revision:continue
        doc=db.loads(revision['document'],{})
        old=db.one("SELECT * FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND section_id=? AND semantic_hash=? AND document_hash=? AND state='checked' ORDER BY created_at DESC LIMIT 1",(pid,old_plan['id'],sid,meaning,digest(doc)))
        if not old:continue
        manifest=db.loads(old['manifest'],{});manifest['paper_plan']['revision_id']=new_plan['id']
        state=manifest.get('writing_state')
        if state:
            state['contract_version_id']=new_plan['adopted_output']['contract_heads'].get(sid)
            state['core_version_id']=new_plan['adopted_output']['scope'].get('core_version_id')
            state['paper_plan']=dict(manifest['paper_plan'])
        from .writing_agent.impact import check_manifest
        guard={**manifest,**(state or {})}
        if check_manifest(pid,guard):continue
        try:validate_execution_inputs(pid,manifest)
        except __import__('fastapi').HTTPException:continue
        report=db.loads(old['coverage'],{});report.update(plan_revision=new_plan['id'],inherited_from_execution=old['id'])
        identity=db.uid();manifest['paper_plan_coverage']={'execution_id':identity,'document_hash':digest(doc),'covered':True,'plan_revision':new_plan['id']}
        db.execute('INSERT INTO paper_plan_execution VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(identity,pid,new_plan['id'],old['task_id'],sid,meaning,digest(doc),db.dumps(doc),db.dumps(manifest),db.dumps(report),'checked',db.now()))
        count+=1
    return count


from contextvars import ContextVar
_ADOPTION_DOCUMENTS=ContextVar('paper_plan_adoption_documents',default=None)


def whole_adoption(function):
    from functools import wraps
    @wraps(function)
    def wrapped(pid,tid,body,request):
        task=db.one('SELECT result FROM tasks WHERE id=? AND project_id=?',(tid,pid))
        output=db.loads((task or {}).get('result'),{}) or {}
        candidates={s['section_id']:s for s in output.get('paper_sections',[])}
        partial=[sid for sid,s in candidates.items() if s.get('manifest',{}).get('paper_plan_coverage',{}).get('complete') is False]
        if partial:fail('PLAN_COVERAGE_PARTIAL','整篇采用前需完成全部规划任务；部分成果仍可保留或单章草稿采用',409,section_ids=partial)
        token=_ADOPTION_DOCUMENTS.set(candidates)
        try:return function(pid,tid,body,request)
        finally:_ADOPTION_DOCUMENTS.reset(token)
    return wrapped


def validate_execution_inputs(pid,manifest):
    ref=manifest.get('paper_plan') or {};candidates=_ADOPTION_DOCUMENTS.get() or {}
    if ref.get('upstream_inputs'):
        from .paper_plan_upstream import validate
        validate(pid,plans.validate_current(pid,ref['revision_id']),ref['upstream_inputs'],candidates)
    for sid,expected in ref.get('upstream_text_hashes',{}).items():
        candidate=candidates.get(sid)
        if candidate:text=candidate.get('text','')
        else:
            section=db.one("SELECT * FROM sections WHERE id=? AND project_id=? AND state!='archived'",(sid,pid))
            rev=documents.current(section) if section else None;text=rev['text'] if rev else None
        if text is None or digest(text)!=expected:
            fail('PLAN_UPSTREAM_CHANGED','正文消费的上游内容已变化，需要重新核对相关任务',409,section_id=sid)

def select_visuals(context,complete=False):
    p=context.get('paper_plan')
    if not isinstance(p,dict) or p.get('compiler')!=COMPILER:return
    tasks={t['id'] for t in p['tasks']};allowed={v['existing_plan_id'] for v in p['visuals'] if v['anchor_task_id'] in tasks and v['existing_plan_id']}
    materials=context.get('chapter_materials')
    if materials is None:
        if complete and allowed:fail('PLAN_VISUAL_PLAN_INCOMPLETE','当前执行单元缺少已选图表的实际规格')
        return
    materials['visual_plans']=[v for v in materials.get('visual_plans',[]) if v['id'] in allowed]
    from .chapter_visual_plans import figure_requirements
    materials['picture_requirements']=figure_requirements(materials)
    if complete and allowed-{v['id'] for v in materials['visual_plans']}:fail('PLAN_VISUAL_PLAN_INCOMPLETE','补读后未保留全部已采用图表规格')

def progress(pid,plan):
    latest={};candidate_tasks=set();current_tasks=set();stale=[]
    for row in db.rows('SELECT id,section_id,document_hash,manifest,coverage,state FROM paper_plan_execution WHERE project_id=? AND plan_revision=? ORDER BY created_at DESC,rowid DESC LIMIT 2000',(pid,plan['id'])):
        latest.setdefault(row['section_id'],row)
    for sid,row in latest.items():
        report=db.loads(row['coverage'],{});covered={i['task_id'] for i in report.get('items',[]) if i['status']=='covered'}
        if row['state'] in ('checked','partial_checked'):candidate_tasks.update(covered)
        section=db.one('SELECT * FROM sections WHERE id=? AND project_id=?',(sid,pid));revision=documents.current(section) if section else None
        if revision and digest(db.loads(revision['document'],{}))==row['document_hash'] and row['state'] in ('checked','partial_checked'):
            try:validate_execution_inputs(pid,db.loads(row['manifest'],{}));current_tasks.update(covered)
            except __import__('fastapi').HTTPException:stale.append(sid)
        elif revision:stale.append(sid)
    return {'planned_tasks':len(plan['content']['tasks']),'candidate_checked_tasks':len(candidate_tasks),'current_body_checked_tasks':len(current_tasks),
            'stale_section_ids':stale,'scope':'candidate_and_current_body_are_counted_separately'}

def seed_verified_current(task,output,payload):
    """Continue from checked current text; explicit full regeneration stays explicit."""
    if payload.get('force_new_generation') or payload.get('independent_regeneration') or payload.get('revision_source_task_id'):return
    plan=from_task(task)
    if not plan:return
    present={s['section_id'] for s in output.get('paper_sections',[])}
    from .writing_agent.impact import check_manifest
    for section in payload['snapshot']['sections']:
        sid=section['id']
        if sid in present or not section_tasks(plan,sid):continue
        current=security.require_section(sid);revision=documents.current(current)
        if not revision:
            partial=db.one("SELECT * FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND section_id=? AND state='partial_checked' ORDER BY created_at DESC,rowid DESC LIMIT 1",(task['project_id'],plan['id'],sid))
            if partial:
                try:
                    from .paper_plan_selection import seed
                    saved=seed(task['project_id'],plan,sid,partial['id'])
                except __import__('fastapi').HTTPException:continue
                output.setdefault('paper_sections',[]).append({'section_id':sid,'document':saved['document'],'text':documents.plain(saved['document']),'manifest':saved['manifest'],
                    'base_revision_id':None,'citation_proposals':[],'missing_materials':[],'title':current['title'],'kind':current['kind'],'position':current['position'],
                    'delivery_review':{'status':'reviewed','scope':'checked_partial_tasks_only'}})
            continue
        doc=db.loads(revision['document'],{})
        row=db.one("SELECT * FROM paper_plan_execution WHERE project_id=? AND plan_revision=? AND section_id=? AND document_hash=? AND semantic_hash=? AND state='checked' ORDER BY created_at DESC LIMIT 1",
            (task['project_id'],plan['id'],sid,digest(doc),semantic_hash(plan,sid)))
        if not row:continue
        manifest=db.loads(row['manifest'],{});guard={**manifest,**manifest.get('writing_state',{})}
        if check_manifest(task['project_id'],guard):continue
        try:validate_coverage(task['project_id'],doc,manifest)
        except __import__('fastapi').HTTPException:continue
        item={'section_id':sid,'base_revision_id':revision['id'],'document':doc,'text':revision['text'],'manifest':manifest,
              'citation_proposals':[],'missing_materials':[],'notes':'复用当前已核对正文，未重新请求起草。',
              'title':current['title'],'kind':current['kind'],'position':current['position'],'reused_current_revision_id':revision['id'],
              'delivery_review':{'status':'reviewed','scope':'existing_current_document_with_exact_plan_and_provenance_checks'}}
        output.setdefault('paper_sections',[]).append(item);present.add(sid)
    output['completed_sections']=len(output.get('paper_sections',[]))
