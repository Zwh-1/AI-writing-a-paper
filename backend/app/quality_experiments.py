"""Registered paired trials; registration and reporting never invoke a model."""
from copy import deepcopy
import math
from typing import Literal
from pydantic import Field,model_validator
from fastapi import HTTPException
from . import db,security,resource_refs
from .ai_contracts import Contract,canonical,digest


class GoldRange(Contract):
    source_ref:dict
    start_cp:int=Field(ge=0)
    end_cp:int=Field(gt=0)
    conditions:list[str]=Field(default_factory=list)

    @model_validator(mode='after')
    def valid(self):
        if self.end_cp<=self.start_cp:raise ValueError('Gold range must be nonempty')
        return self


class QualityCaseV1(Contract):
    case_id:str=Field(min_length=1,max_length=120)
    task_kind:Literal['retrieval','reading','writing','revise']
    section_id:str
    question:str=Field(min_length=1,max_length=6000)
    source_refs:list[dict]
    answerability:Literal['answerable','partial','unanswerable','unlabelled']
    gold:list[GoldRange]=Field(default_factory=list)
    annotator:str|None=None

    @model_validator(mode='after')
    def labelled(self):
        if self.answerability!='unlabelled' and not self.annotator:raise ValueError('Human annotator required')
        if self.answerability in ('answerable','partial') and not self.gold:raise ValueError('Labelled answer requires gold')
        if self.answerability=='unanswerable' and self.gold:raise ValueError('Unanswerable gold must be empty')
        return self


class Thresholds(Contract):
    minimum_cases:int=Field(ge=1,le=1000)
    citation_support_delta_floor:float=Field(ge=-1,le=1)
    critical_omission_limit:int=Field(ge=0)
    unsupported_claim_limit:int=Field(ge=0)
    cost_ceiling:float=Field(ge=0)
    time_ceiling_seconds:float=Field(gt=0)


class Registration(Contract):
    cases:list[QualityCaseV1]=Field(min_length=1,max_length=1000)
    axis:Literal['retrieval','rerank','reading','memory','tokens','tools','context_mode','research_depth']
    budget_limit:float=Field(ge=0)
    repetitions:int=Field(default=1,ge=1,le=10)
    order:Literal['AB','BA','alternating']='alternating'
    thresholds:Thresholds


def _blob(value):return security.put_blob(canonical(value).encode())
def _load(ref):return db.loads(security.safe_object(ref).read_text(encoding='utf-8'))


def configuration_fingerprint(pid):
    from . import provider,model_routing,deepseek_pool,project_memory,skill_runtime,writing_flow
    from .mcp_integration.registry import snapshot as mcp_snapshot
    from .ai_runtime.policy import settings
    token=provider._REQUEST.set(None)
    try:
        pool=deepseek_pool.config()
        value={'primary':provider.config(),'backup':model_routing.config(),'pool':pool,
            'credential_hashes':[digest(provider.get_key()),digest(security.get_key(model_routing.PROFILE)),*[digest(deepseek_pool.endpoint_key(e)) for e in pool['endpoints']]],
            'runtime':settings(),'memory':project_memory.snapshot(pid),'skills':skill_runtime.snapshot(pid),'mcp':mcp_snapshot(pid),'writing_flow':writing_flow.settings(pid)}
        from .deepagent_runtime.policy import settings as research_settings
        value['research_policy']=research_settings(pid)
        return digest(value)
    finally:provider._REQUEST.reset(token)


@db.atomic
def register(pid,body):
    security.require_project(pid)
    try:spec=Registration.model_validate(body)
    except __import__('pydantic').ValidationError as e:raise HTTPException(422,e.errors(include_url=False,include_context=False)) from e
    if len({c.case_id for c in spec.cases})!=len(spec.cases):raise HTTPException(422,'样本编号不能重复')
    from .writing_continuity import collect
    from .writing_live import versions
    guards={}
    for case in spec.cases:
        section=security.require_section(case.section_id)
        if section['project_id']!=pid:raise HTTPException(404,'实验章节不属于项目')
        resource_refs.validate(pid,case.source_refs,remote=True)
        for gold in case.gold:
            if gold.source_ref not in case.source_refs:raise HTTPException(422,'gold不在登记材料中')
            if gold.source_ref['type']!='unit':raise HTTPException(422,'gold须定位到原文单元')
            from .knowledge_units import get
            unit=get(pid,gold.source_ref['id'],True)
            if gold.end_cp>len(unit['text']):raise HTTPException(422,'gold超出原文范围')
        _,guard,_=collect(pid,case.section_id,mode='full_manuscript')
        guard.update(live_input_versions=versions(pid),rule_package_id=security.require_project(pid)['rule_package_id'],configuration_hash=configuration_fingerprint(pid))
        guards[case.case_id]=guard
    from .optimization import snapshot,BASELINES
    variants={'A':snapshot(),'B':snapshot()}
    if spec.axis in BASELINES:variants['A'][spec.axis].update(BASELINES[spec.axis])
    identity=db.uid();dataset=spec.model_dump()['cases']
    from .expense_evidence import budget_currency
    db.execute('INSERT INTO quality_experiments VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (identity,pid,digest(dataset),_blob(dataset),_blob(guards),_blob(variants),_blob(spec.model_dump()),spec.budget_limit,budget_currency(pid),'registered',db.now()))
    # Explicit columns below intentionally leave execution and candidates empty.
    for repetition in range(spec.repetitions):
        order='BA' if spec.order=='BA' or spec.order=='alternating' and repetition%2 else 'AB'
        for case in spec.cases:
            for variant in order:
                db.execute('INSERT INTO quality_experiment_items(id,project_id,experiment_id,case_id,variant_id,repetition,status) VALUES(?,?,?,?,?,?,?)',
                    (db.uid(),pid,identity,case.case_id,variant,repetition,'registered'))
    db.audit(pid,'quality_experiment_registered',{'id':identity,'dataset_hash':digest(dataset),'axis':spec.axis})
    return report(pid,identity,blind=True)


def get(pid,identity):
    security.require_project(pid);row=db.one('SELECT * FROM quality_experiments WHERE id=? AND project_id=?',(identity,pid))
    if not row:raise HTTPException(404,'质量实验不存在')
    return row


def _guard(row,case_id):
    from .writing_live import validate
    from .writing_agent.impact import check_manifest
    guard=_load(row['input_guard_blob'])[case_id]
    if guard.get('configuration_hash')!=configuration_fingerprint(row['project_id']):raise HTTPException(409,'实验登记的模型、参数、记忆、技能或工具配置已变化')
    validate(row['project_id'],guard)
    if security.require_project(row['project_id'])['rule_package_id']!=guard['rule_package_id'] or check_manifest(row['project_id'],{**guard,'remote':True}):
        raise HTTPException(409,'实验冻结输入或权限已变化')


@db.atomic
def execute(pid,identity):
    from . import tasks
    from .ai_runtime.policy import new_protocol
    from .optimization import treatment
    row=get(pid,identity);spec=_load(row['policy_blob']);cases={c['case_id']:c for c in _load(row['dataset_blob'])};variants=_load(row['treatments_blob'])
    if any(c['task_kind'] in ('writing','revise') for c in cases.values()) and row['budget_limit']<=0:raise HTTPException(422,'模型实验须登记明确的共同费用上限')
    from .budget_usage import charge
    if charge(pid)+row['budget_limit']>security.require_project(pid)['budget']:raise HTTPException(422,'实验上限超过项目已有剩余预算')
    for item in db.rows('SELECT * FROM quality_experiment_items WHERE experiment_id=? ORDER BY repetition,case_id,rowid',(identity,)):
        if item['task_id']:continue
        case=cases[item['case_id']];_guard(row,item['case_id'])
        with treatment(variants[item['variant_id']]):
            protocol=new_protocol(pid)
            if spec['axis']=='context_mode':protocol['writing_flow_policy']['context_mode']='full_manuscript' if item['variant_id']=='A' else 'hierarchical_v1'
            if spec['axis']=='research_depth':protocol['deepagents']['depth']='standard' if item['variant_id']=='A' else 'deep'
            payload={'section_id':case['section_id'],'instruction':case['question'],'operation':'revise' if case['task_kind']=='revise' else 'generate',
                'base_revision_id':security.require_section(case['section_id'])['current_revision_id'],'ai_runtime':protocol,
                'quality_experiment_id':identity,'quality_item_id':item['id'],'quality_case_id':case['case_id'],'budget_limit':row['budget_limit'],
                'quality_source_refs':case['source_refs'],'quality_question':case['question'],'quality_task_kind':case['task_kind']}
            if spec['axis']=='research_depth':payload['research_depth']=protocol['deepagents']['depth']
            kind='write' if case['task_kind'] in ('writing','revise') else 'quality_case'
            if kind=='write':tasks.writing_preflight(pid,payload)
            task=tasks.enqueue(pid,kind,payload)
        db.execute("UPDATE quality_experiment_items SET task_id=?,status='queued' WHERE id=?",(task['id'],item['id']))
    db.execute("UPDATE quality_experiments SET status='queued' WHERE id=?",(identity,))
    return report(pid,identity,blind=True)


def guard(task,reservation=0,exclude_run_ids=()):
    payload=db.loads(task.get('payload'),{});identity=payload.get('quality_experiment_id')
    if not identity:return
    row=get(task['project_id'],identity);item=db.one('SELECT * FROM quality_experiment_items WHERE id=? AND experiment_id=?',(payload['quality_item_id'],identity))
    if not item or item['task_id']!=task['id'] or item['project_id']!=task['project_id']:raise HTTPException(409,'实验任务绑定不符')
    _guard(row,item['case_id']);resource_refs.validate(task['project_id'],payload['quality_source_refs'],remote=True)
    from .budget_usage import charge_tasks
    from .summary_billing import BudgetExceeded
    task_ids=[r['task_id'] for r in db.rows('SELECT task_id FROM quality_experiment_items WHERE experiment_id=? AND task_id IS NOT NULL',(identity,))]
    if charge_tasks(task['project_id'],task_ids,exclude_run_ids=exclude_run_ids)+reservation>row['budget_limit']:raise BudgetExceeded('配对实验全部样本、失败和修复已达到共同预算上限')


def scoped_refs(pid):
    """None means ordinary task; an empty list is an explicit empty scope."""
    from .task_transitions import active_owner
    owner=active_owner()
    if not owner or owner['project_id']!=pid:return None
    task=db.one('SELECT payload FROM tasks WHERE id=?',(owner['id'],))
    payload=db.loads(task['payload'],{})
    return payload.get('quality_source_refs') if payload.get('quality_experiment_id') else None


def scope_keys(pid):
    refs=scoped_refs(pid)
    return None if refs is None else {(r['type'],r['id']) for r in refs}


def process(task):
    payload=db.loads(task['payload'],{});guard(task)
    from .writing_retrieval import search,read
    result=search(task['project_id'],payload['section_id'],payload['quality_question'],limit=30,source_refs=payload['quality_source_refs'])
    if payload['quality_task_kind']=='reading':result={'search':result,'bundle':read(task['project_id'],payload['section_id'],result['items'],payload['quality_question'])}
    return result


@db.atomic
def assess(pid,identity,body):
    row=get(pid,identity);item=db.one('SELECT * FROM quality_experiment_items WHERE id=? AND experiment_id=? AND project_id=?',(body.get('item_id'),identity,pid))
    if not item or not item['task_id']:raise HTTPException(404,'实验样本尚未执行')
    task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(item['task_id'],pid))
    if task['status']!='succeeded':raise HTTPException(409,'只能评定已完成样本')
    candidate=digest(db.loads(task['result'],{}))
    if body.get('candidate_hash')!=candidate:raise HTTPException(409,'候选版本已变化')
    reviewer=body.get('reviewer');annotation=body.get('annotation',{})
    if not isinstance(reviewer,str) or not 1<=len(reviewer.strip())<=200 or not isinstance(annotation,dict):raise HTTPException(422,'评价人或标注无效')
    for field in ('checked_citations','supported_citations','critical_omissions','unsupported_claims'):
        if type(annotation.get(field)) is not int or annotation[field]<0:raise HTTPException(422,'评价数量须为非负整数')
    if annotation['supported_citations']>annotation['checked_citations']:raise HTTPException(422,'支持数超过核对数')
    if not isinstance(annotation.get('reasons'),list) or not annotation['reasons']:raise HTTPException(422,'须逐项登记评价理由和原文位置')
    for reason in annotation['reasons']:
        if not isinstance(reason,dict) or not isinstance(reason.get('reason'),str) or not reason['reason'].strip():raise HTTPException(422,'每条评价须填写reason和原文范围或缺失说明')
        if reason.get('source_ref'):
            resource_refs.validate(pid,[reason['source_ref']],remote=True)
            if reason['source_ref']['type']=='unit':
                from .knowledge_units import get as get_unit
                text=get_unit(pid,reason['source_ref']['id'],True)['text']
                if type(reason.get('start_cp')) is not int or type(reason.get('end_cp')) is not int or not 0<=reason['start_cp']<reason['end_cp']<=len(text):raise HTTPException(422,'评价原文范围无效')
        elif not reason.get('gap'):raise HTTPException(422,'无原文位置的评价须填写gap说明')
    if 'author_edit_characters' in annotation and (type(annotation['author_edit_characters']) is not int or annotation['author_edit_characters']<0):raise HTTPException(422,'作者修改量须为非负整数')
    annotation=deepcopy(annotation)
    if 'author_edit_seconds' in annotation:
        seconds=annotation['author_edit_seconds']
        if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds<0:raise HTTPException(422,'作者修改时间须为非负有限秒数')
        annotation['author_edit_time_basis']='human_recorded_seconds'
    if 'author_final_text' in annotation:
        final=annotation['author_final_text'];result=db.loads(task['result'],{})
        from .documents import plain
        original=result.get('text') or (plain(result['document']) if isinstance(result.get('document'),dict) else None)
        if not isinstance(final,str) or len(final)>100000 or not isinstance(original,str) or len(original)>100000:raise HTTPException(422,'自动计量须提供不超过十万字的原候选与作者最终文本')
        annotation['author_edit_characters']=edit_distance(original,final)
        annotation['author_edit_measurement']={'basis':'computed_levenshtein','preprocessing':'unicode_codepoints_raw.v1',
            'candidate_text_hash':digest(original),'final_text_hash':digest(final),'candidate_length_cp':len(original),'final_length_cp':len(final)}
    elif 'author_edit_characters' in annotation:annotation['author_edit_measurement']={'basis':'human_recorded_codepoints'}
    previous=body.get('supersedes_id')
    if previous and not db.one('SELECT id FROM quality_assessments WHERE id=? AND item_id=? AND project_id=?',(previous,item['id'],pid)):raise HTTPException(409,'评价修订来源不符')
    aid=db.uid();db.execute('INSERT INTO quality_assessments VALUES(?,?,?,?,?,?,?,?,?)',
        (aid,pid,item['id'],candidate,reviewer,_blob(annotation),digest(annotation),db.now(),previous))
    return {'id':aid,'candidate_hash':candidate,'basis':'human_recorded'}


def edit_distance(before,after):
    """Exact Unicode code point Levenshtein distance with a bit-vector DP."""
    if len(before)>len(after):before,after=after,before
    if not before:return len(after)
    masks={}
    for i,char in enumerate(before):masks[char]=masks.get(char,0)|(1<<i)
    positive=~0;negative=0;distance=len(before);high=1<<(len(before)-1)
    for char in after:
        mask=masks.get(char,0);x=mask|negative
        delta=(((mask&positive)+positive)^positive)|mask|negative
        plus=negative|~(delta|positive);minus=delta&positive
        distance+=bool(plus&high)-bool(minus&high)
        plus=(plus<<1)|1;positive=(minus<<1)|~(delta|plus);negative=delta&plus
    return distance


def evidence_metrics(pid,task,case):
    """Only actual wire delivery proves that a read range reached the model."""
    gold=case['gold'];provided={};receipt_rows=[];retrieved=set();retrieval_observed=False
    if task:
        result=db.loads(task.get('result'),{})
        search=result.get('search',result)
        if 'items' in search:
            retrieval_observed=True
            retrieved.update((h.get('source_ref',{}).get('type'),h.get('source_ref',{}).get('id')) for h in search['items'])
        for trace in result.get('evidence_bundle',{}).get('retrieval_trace',[]):
            if trace.get('action')=='search':
                retrieval_observed=True;retrieved.update((r['type'],r['id']) for r in trace.get('source_refs',[]))
    if task:receipt_rows=db.rows("SELECT result_blob FROM ai_context_receipts WHERE project_id=? AND task_id=? AND kind='input_delivery'",(pid,task['id']))
    from .context_receipts import load
    for row in receipt_rows:
        for reading in _load(row['result_blob']).get('reading_deliveries',[]):
            _,receipt=load(pid,reading['reading_receipt_ref'])
            delivered={p['passage_id'] for p in reading['passages'] if p['provided_to_model']}
            for part in receipt['provided_passages']:
                if part['passage_id'] in delivered:provided.setdefault(part['unit_id'],[]).append((part['start_cp'],part['end_cp']))
    retained=set()
    for index,entry in enumerate(gold):
        cursor=entry['start_cp']
        for start,end in sorted(provided.get(entry['source_ref']['id'],[])):
            if start>cursor:break
            cursor=max(cursor,end)
        if cursor>=entry['end_cp']:retained.add(index)
    recalled={i for i,g in enumerate(gold) if (g['source_ref']['type'],g['source_ref']['id']) in retrieved}
    return {'writing_input_evidence_recall':len(retained)/len(gold) if gold and receipt_rows else None,
        'recalled_evidence_retention':len(retained&recalled)/len(recalled) if recalled and receipt_rows else None,
        'retrieved_gold_ranges':len(recalled) if retrieval_observed else None,
        'delivered_gold_ranges':len(retained) if receipt_rows else None,'gold_ranges':len(gold),'delivery_observed':bool(receipt_rows),
        'basis':'complete_gold_range_in_actual_wire_reading_receipts'}


def ranking_metrics(result,case,k=10):
    hits=result.get('search',result).get('items',[])[:k]
    gold=case['gold'];matched=set();gains=[];seen=set()
    for hit in hits:
        ref=hit.get('source_ref',{});relevant=False
        for index,entry in enumerate(gold):
            if (ref.get('type'),ref.get('id'))!=(entry['source_ref']['type'],entry['source_ref']['id']):continue
            chunks=hit.get('matched_chunks',[])
            overlaps=not chunks or any(c.get('start_cp',c.get('char_start',0))<entry['end_cp'] and c.get('end_cp',c.get('char_end',10**12))>entry['start_cp'] for c in chunks)
            if overlaps:matched.add(index);relevant=True
        key=(ref.get('type'),ref.get('id'))
        gains.append(int(relevant and key not in seen));seen.add(key)
    gold_docs={(g['source_ref']['type'],g['source_ref']['id']) for g in gold}
    dcg=sum(g/math.log2(i+2) for i,g in enumerate(gains));ideal=sum(1/math.log2(i+2) for i in range(min(k,len(gold_docs))))
    return {'k':k,'recall':len(matched)/len(gold) if gold else None,'mrr':next((1/(i+1) for i,g in enumerate(gains) if g),0.) if gold else None,
        'ndcg':min(1.,dcg/ideal) if ideal else None,'returned_items':len(hits),'answerability':case['answerability']}


def _elapsed(task):
    if not task:return None
    from datetime import datetime
    events=db.one('SELECT MIN(e.created_at) first,MAX(e.created_at) last FROM request_execution_events e JOIN request_intents i ON i.id=e.intent_id WHERE i.task_id=?',(task['id'],))
    if events and events['first'] and events['last']:return max(0.,(datetime.fromisoformat(events['last'])-datetime.fromisoformat(events['first'])).total_seconds())
    return max(0.,(datetime.fromisoformat(task['updated_at'])-datetime.fromisoformat(task['created_at'])).total_seconds())


def _model_identity(pid,tid):
    from .provider_identity import effective
    identities=[]
    for run in db.rows("SELECT * FROM generation_runs WHERE project_id=? AND task_id=? AND status NOT IN ('failed_before_send','rejected') ORDER BY created_at,id",(pid,tid)):
        identity=effective(run)['effective']
        identities.append({k:identity.get(k) for k in ('base_url','model','protocol','credential_hash')})
    return sorted({canonical(i) for i in identities})


def _usage(pid,tid):
    runs=db.rows("SELECT usage,cost FROM generation_runs WHERE project_id=? AND task_id=? AND status NOT IN ('failed_before_send','rejected')",(pid,tid))
    def tokens(key):
        values=[db.loads(r['usage'],{}).get(key) for r in runs]
        return sum(values) if values and all(type(v) is int for v in values) else None
    return {'input_tokens':tokens('input_tokens'),'output_tokens':tokens('output_tokens'),
        'recorded_cost':sum(r['cost'] for r in runs) if runs and all(r['cost'] is not None for r in runs) else None,
        'cost_basis':'request_ledger_estimate_or_recorded_cost','model_calls':len(runs)}


def report(pid,identity,blind=True):
    row=get(pid,identity);spec=_load(row['policy_blob']);cases={c['case_id']:c for c in _load(row['dataset_blob'])};items=[]
    for item in db.rows('SELECT * FROM quality_experiment_items WHERE experiment_id=? ORDER BY case_id,repetition,rowid',(identity,)):
        current=True
        try:_guard(row,item['case_id']);resource_refs.validate(pid,cases[item['case_id']]['source_refs'],remote=True)
        except (HTTPException,ValueError):current=False
        task=db.one('SELECT * FROM tasks WHERE id=? AND project_id=?',(item['task_id'],pid)) if item['task_id'] else None
        candidate=digest(db.loads(task['result'],{})) if task and task['result'] else None
        assessments=db.rows('SELECT * FROM quality_assessments WHERE item_id=? AND candidate_hash=? ORDER BY created_at,id',(item['id'],candidate)) if candidate else []
        from .budget_usage import charge
        result=db.loads(task['result'],{}) if task and task['result'] else None
        if candidate:
            db.execute('UPDATE quality_experiment_items SET candidate_hash=?,result_ref=?,status=? WHERE id=?',
                (candidate,_blob(result),task['status'],item['id']))
        items.append({**item,'status':task['status'] if task else item['status'],'candidate_hash':candidate,'result':result if current else None,'input_current':current,
            'budget_occupancy':charge(pid,task_id=task['id']) if task else 0,'annotation':_load(assessments[-1]['annotation_blob']) if assessments else None,
            'elapsed_seconds':_elapsed(task),'model_identity':_model_identity(pid,task['id']) if task else [],
            'usage':_usage(pid,task['id']) if task else None,
            'research_metrics':research_metrics(task) if current and task else None,
            'evidence_metrics':evidence_metrics(pid,task,cases[item['case_id']]) if current else None,
            'retrieval_metrics':ranking_metrics(result,cases[item['case_id']]) if result and cases[item['case_id']]['task_kind'] in ('retrieval','reading') else None,
            'labelled':cases[item['case_id']]['answerability']!='unlabelled','blind_label':'样本 '+digest([identity,item['id']])[:10]})
    complete=all(i['status']=='succeeded' and i['annotation'] and i['labelled'] for i in items)
    pairs=[];groups={}
    for item in items:groups.setdefault((item['case_id'],item['repetition']),{})[item['variant_id']]=item
    for (case_id,repetition),pair in groups.items():
        a,b=pair.get('A'),pair.get('B');reasons=[];deltas={}
        if not a or not b or a['status']!='succeeded' or b['status']!='succeeded':reasons.append('pair_incomplete')
        if a and b:
            if not a['input_current'] or not b['input_current']:reasons.append('frozen_input_or_permission_changed')
            if a['model_identity']!=b['model_identity']:reasons.append('actual_model_identity_mismatch')
            for item in (a,b):
                if cases[case_id]['task_kind'] in ('writing','revise') and not item['model_identity']:reasons.append('model_identity_missing')
            for metric in ('critical_omissions','unsupported_claims','author_edit_characters','author_edit_seconds'):
                av=(a['annotation'] or {}).get(metric);bv=(b['annotation'] or {}).get(metric)
                deltas[metric]=bv-av if av is not None and bv is not None else None
            def support(i):
                an=i['annotation'] or {};return an['supported_citations']/an['checked_citations'] if an.get('checked_citations') else None
            av,bv=support(a),support(b);deltas['citation_support']=bv-av if av is not None and bv is not None else None
            for metric in ('recall','mrr','ndcg'):
                av=(a['retrieval_metrics'] or {}).get(metric);bv=(b['retrieval_metrics'] or {}).get(metric)
                deltas[metric]=bv-av if av is not None and bv is not None else None
            deltas['budget_occupancy']=b['budget_occupancy']-a['budget_occupancy']
            av=(a['evidence_metrics'] or {}).get('writing_input_evidence_recall');bv=(b['evidence_metrics'] or {}).get('writing_input_evidence_recall')
            deltas['writing_input_evidence_recall']=bv-av if av is not None and bv is not None else None
            deltas['elapsed_seconds']=b['elapsed_seconds']-a['elapsed_seconds'] if a['elapsed_seconds'] is not None and b['elapsed_seconds'] is not None else None
        pairs.append({'case_id':case_id,'repetition':repetition,'comparable':not reasons,'reasons':list(dict.fromkeys(reasons)),'deltas_B_minus_A':deltas})
    thresholds=spec['thresholds'];deltas=[p['deltas_B_minus_A'].get('citation_support') for p in pairs];known=[d for d in deltas if d is not None]
    total_cost=sum(i['budget_occupancy'] for i in items);total_time=sum(i['elapsed_seconds'] or 0 for i in items)
    reasons=[]
    if not complete:reasons.append('human_gold_or_assessments_incomplete')
    if any(cases[i['case_id']]['task_kind'] in ('writing','revise') and
           ((i['usage'] or {}).get('input_tokens') is None or (i['usage'] or {}).get('output_tokens') is None or (i['usage'] or {}).get('recorded_cost') is None) for i in items):
        reasons.append('actual_model_usage_or_cost_unknown')
    if len(cases)<thresholds['minimum_cases']:reasons.append('insufficient_cases')
    if not all(p['comparable'] for p in pairs):reasons.append('noncomparable_pairs')
    if len(known)!=len(pairs) or sum(known)/max(1,len(known))<thresholds['citation_support_delta_floor']:reasons.append('citation_support_threshold_unmet_or_unknown')
    if any((i['annotation'] or {}).get('critical_omissions',0)>thresholds['critical_omission_limit'] for i in items if i['variant_id']=='B'):reasons.append('critical_omission_threshold_unmet')
    if any((i['annotation'] or {}).get('unsupported_claims',0)>thresholds['unsupported_claim_limit'] for i in items if i['variant_id']=='B'):reasons.append('unsupported_claim_threshold_unmet')
    if any((p['deltas_B_minus_A'].get('critical_omissions') or 0)>0 or (p['deltas_B_minus_A'].get('citation_support') or 0)<0 for p in pairs):reasons.append('citation_support_or_critical_condition_regressed')
    if total_cost>thresholds['cost_ceiling']:reasons.append('cost_threshold_unmet')
    if total_time>thresholds['time_ceiling_seconds']:reasons.append('time_threshold_unmet')
    verified=not reasons
    status='completed' if all(i['status']=='succeeded' for i in items) else row['status']
    db.execute('UPDATE quality_experiments SET status=? WHERE id=?',(status,identity))
    reliability={'items':len(items),'failed_items':sum(i['status'] in ('failed','incomplete','budget_blocked','cancelled') for i in items),
        'unlabelled_items':sum(not i['labelled'] for i in items),'noncomparable_pairs':sum(not p['comparable'] for p in pairs),
        'outcome_unknown_attempts':db.one("SELECT COUNT(*) n FROM provider_attempts a JOIN request_intents r ON r.id=a.intent_id JOIN quality_experiment_items q ON q.task_id=r.task_id WHERE q.experiment_id=? AND a.state='outcome_unknown'",(identity,))['n'],
        'recoverable_tool_errors':db.one("SELECT COUNT(*) n FROM tool_observations o JOIN writing_steps s ON s.id=o.step_id JOIN quality_experiment_items q ON q.task_id=s.task_id WHERE q.experiment_id=? AND o.status='recoverable_error'",(identity,))['n']}
    if blind:
        def blind_result(result):
            if not result:return None
            if 'search' in result or 'items' in result:
                search=result.get('search',result)
                return {'items':[{k:h[k] for k in ('source_ref','text','preview','title','name') if k in h} for h in search.get('items',[])],
                    'reading':[{k:h[k] for k in ('text','source_ref','title','read_scope') if k in h} for lane in ('primary_evidence','guidance','derived_context') for h in result.get('bundle',{}).get(lane,[])]}
            return {k:result[k] for k in ('document','raw_text','paragraphs','citations','missing_materials','validation_error') if k in result}
        items=[{**{k:v for k,v in i.items() if k not in ('variant_id','model_identity','experiment_id','result_ref','retrieval_metrics','research_metrics','result')},'result':blind_result(i['result'])} for i in sorted(items,key=lambda x:x['blind_label'])]
    return {'id':identity,'dataset_hash':row['dataset_hash'],'status':status,'items':items,'budget_limit':row['budget_limit'],'currency':row['currency'],
        'axis':None if blind else spec['axis'],'treatments':None if blind else _load(row['treatments_blob']),
        'thresholds':thresholds,'human_evaluation_complete':bool(complete),'quality_verified':verified if not blind else False,
        'reliability':reliability,
        'pairs':None if blind else pairs,'decision':None if blind else {'passed':verified,'reasons':reasons,'citation_support_delta_mean':sum(known)/len(known) if known else None,'total_cost':total_cost,'total_elapsed_seconds':total_time},
        'note':'程序报告不代填人工质量收益；盲评标签仅在明确揭示时返回'}


def research_metrics(task):
    from .deepagent_runtime import journal
    runs=[]
    for row in db.rows('SELECT * FROM deepagent_runs WHERE task_id=? AND project_id=? ORDER BY created_at',(task['id'],task['project_id'])):
        result=journal.read(row['result_blob']) or {};questions=result.get('questions',[])
        if result.get('required_question_ids'):questions=[q for q in questions if q['id'] in result['required_question_ids']]
        runs.append({'run_id':row['id'],'status':row['status'],'counts':journal.counts(row['id']),
            'questions':len(questions),'covered':sum(q['coverage']=='covered' for q in questions),
            'partial':sum(q['coverage']=='partial' for q in questions),'gaps':len(result.get('gaps',[])),
            'blocking_gaps':sum(g['blocking'] for g in result.get('gaps',[]))})
    return {'runs':runs,'coverage_basis':'host_validated_research_report_not_human_quality_score'}
