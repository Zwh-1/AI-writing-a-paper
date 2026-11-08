"""Frozen questions, citation checks and durable, explicitly partial reports."""
from .. import db, provider
from . import journal
from .contracts import ResearchResultV1, digest

TOOL={'type':'function','function':{'name':'read_research_report','description':'读取本研究前序专家完整报告，空report_id返回目录；长报告按字符分页，分析须反查原文。','parameters':{'type':'object','properties':{'report_id':{'type':'string'},'start_cp':{'type':'integer','minimum':0},'end_cp':{'type':'integer','minimum':1}},'additionalProperties':False}}}

def catalog(run,*,include_critic=False):
    items=[]
    for row in db.rows("SELECT o.id,o.result_blob,e.role FROM deepagent_operations o JOIN deepagent_executions e ON e.id=o.execution_id WHERE o.run_id=? AND o.kind='model' AND o.state='completed' AND e.execution_path!='root'"+("" if include_critic else " AND e.role!='evidence_critic'")+" ORDER BY o.rowid",(run['id'],)):
        value=journal.read(row['result_blob']) or {};text=value.get('text','')
        if text and not value.get('tool_calls'):items.append({'report_id':row['id'],'role':row['role'],'total_cp':len(text),'preview':text[:1000],'omitted':len(text)>1000})
    return {'items':items,'instruction':'preview只作导航；用read_research_report逐页核对全部命题、条件、引用与缺口。未核对部分必须保留缺口。'}

def page(run,args,*,include_critic=False):
    if not args.get('report_id'):return {'data':catalog(run,include_critic=include_critic)}
    row=db.one("SELECT o.result_blob FROM deepagent_operations o JOIN deepagent_executions e ON e.id=o.execution_id WHERE o.run_id=? AND o.id=? AND o.kind='model' AND o.state='completed' AND e.execution_path!='root'",(run['id'],args['report_id']))
    if not row:raise ValueError('专家报告不属于当前研究')
    text=(journal.read(row['result_blob']) or {}).get('text','')
    from .reading import excerpt
    part=excerpt(text,args.get('start_cp',0),args.get('end_cp'),report_id=args['report_id'])
    return {'data':{**part,'classification':'unverified_expert_analysis','complete':part['end_cp']==len(text),'next_start_cp':part['end_cp'] if part['end_cp']<len(text) else None}}

def review_scope(run):
    required=catalog(run)['items'];ranges={}
    for row in db.rows("SELECT o.result_blob FROM deepagent_operations o JOIN deepagent_executions e ON e.id=o.execution_id WHERE o.run_id=? AND o.purpose='read_research_report' AND o.state='completed' AND e.role='evidence_critic'",(run['id'],)):
        data=(journal.read(row['result_blob']) or {}).get('data',{})
        if data.get('report_id'):ranges.setdefault(data['report_id'],[]).append((data['start_cp'],data['end_cp']))
    unchecked=[]
    for report in required:
        end=0
        for start,stop in sorted(ranges.get(report['report_id'],[])):
            if start>end:break
            end=max(end,stop)
        if end<report['total_cp']:unchecked.append(report['report_id'])
    return unchecked


def questions(payload):
    supplied=payload.get('required_questions') or payload.get('research_questions')
    if supplied and isinstance(supplied,list):
        values=[{'id':item.get('id') or 'Q'+str(i+1),'question':item.get('question','')} for i,item in enumerate(supplied) if isinstance(item,dict) and item.get('question')]
        if values:return values
    text=payload.get('question') or payload.get('research_question') or payload.get('query') or payload.get('contract',{}).get('goal')
    return [{'id':'Q1','question':str(text)}] if text else []


def normalize(value,required):
    data=ResearchResultV1.model_validate(value).model_dump()
    for name in ('questions','findings','gaps'):
        ids=[item['id'] for item in data[name]]
        if len(ids)!=len(set(ids)):raise ValueError('研究报告ID重复：'+name)
    qids={q['id'] for q in data['questions']};gids={g['id'] for g in data['gaps']}
    for q in data['questions']:
        if set(q['gap_ids'])-gids:raise ValueError('问题引用了不存在的缺口')
        if q['coverage']=='covered' and not (q['evidence_ids'] or q['passage_ids']):raise ValueError('已覆盖问题必须引用实际读取的原文')
    for gap in data['gaps']:
        if set(gap['question_ids'])-qids:raise ValueError('缺口引用了不存在的问题')
        for qid in gap['question_ids']:
            question=next(q for q in data['questions'] if q['id']==qid)
            if gap['id'] not in question['gap_ids']:question['gap_ids'].append(gap['id'])
    for q in data['questions']:
        for gid in q['gap_ids']:
            gap=next(g for g in data['gaps'] if g['id']==gid)
            if q['id'] not in gap['question_ids']:gap['question_ids'].append(q['id'])
            if q['coverage']=='covered' and gap['blocking']:raise ValueError('存在阻塞缺口的问题不能标记为已覆盖')
    # Preserve the host's denominator even when the model omits a required question.
    for item in required:
        if item['id'] in qids:
            next(q for q in data['questions'] if q['id']==item['id'])['question']=item['question']
            continue
        gid='unanswered:'+item['id']
        while gid in gids:gid+=':required'
        data['questions'].append({**item,'coverage':'missing','evidence_ids':[],'passage_ids':[],'gap_ids':[gid]})
        data['gaps'].append({'id':gid,'question_ids':[item['id']],'reason':'冻结的研究问题尚未形成完整回答','blocking':False,'required_action':'补读原文并继续核查'})
        gids.add(gid)
    data['required_question_ids']=[q['id'] for q in required]
    return data


def record_model(task,run,operation,result,adapter):
    """Persist only validated structure; free-text expert notes remain unverified."""
    if not isinstance(result.get('text'),str):return
    try:
        raw=provider.parse_json(result['text'])
        if not isinstance(raw,dict) or not any(k in raw for k in ('findings','questions','gaps')):return
        from .runner import validate_result
        value=validate_result(adapter,raw,[])
    except (ValueError,TypeError,provider.ProviderError):return
    if not result.get('tool_calls'):
        from .collaboration import publish_report
        publish_report(task,run,operation,value,adapter)
    old=journal.read(run.get('partial_blob')) or {'summary':'','questions':[],'findings':[],'gaps':[],'contradictions':[]}
    # Expert IDs are local; namespace them before merging separate reports.
    prefix=operation['execution_id']+':'
    required={q['id'] for q in journal.read(run.get('question_manifest_blob')) or []}
    mappings={name:{item['id']:item['id'] if name=='questions' and item['id'] in required else prefix+item['id'] for item in value[name]} for name in ('questions','findings','gaps')}
    def rewrite(value):
        if isinstance(value,list):return [rewrite(v) for v in value]
        if not isinstance(value,dict):return value
        result={}
        for key,child in value.items():
            collection={'question_ids':'questions','gap_ids':'gaps','finding_ids':'findings'}.get(key)
            result[key]=[mappings[collection][i] for i in child] if collection else rewrite(child)
        return result
    for name in ('questions','findings','gaps'):
        known={x['id']:x for x in old[name]}
        for item in value[name]:
            item={**rewrite(item),'id':mappings[name][item['id']]}
            known[item['id']]=item
        old[name]=list(known.values())
    old['summary']='已保存部分专家的结构化研究结果，尚待协调和完整核验。'
    old['contradictions']=list({digest(c):c for c in [*old['contradictions'],*rewrite(value['contradictions'])]}.values())
    blocked={qid for gap in old['gaps'] if gap['blocking'] for qid in gap['question_ids']}
    for question in old['questions']:
        if question['id'] in blocked and question['coverage']=='covered':question['coverage']='partial'
    with db.transaction():
        journal.fence(task,run)
        ref=journal.blob(old);db.execute('UPDATE deepagent_runs SET partial_blob=? WHERE id=?',(ref,run['id']))
    run['partial_blob']=ref


def partial(run,adapter,reason):
    required=journal.read(run.get('question_manifest_blob')) or questions(adapter.payload)
    value=journal.read(run.get('partial_blob')) or {'summary':'研究已到达执行额度，以下仅列出实际读取和已保存的范围。','questions':[],'findings':[],'gaps':[]}
    value=normalize(value,required)
    gid='limit:'+digest(reason)[:16]
    while gid in {g['id'] for g in value['gaps']}:gid+=':host'
    value['gaps'].append({'id':gid,'question_ids':[q['id'] for q in required],
        'reason':reason,'blocking':False,'required_action':'保留部分结果，增加额度后新建研究或补充核查'})
    value['read_scope']=read_scope(adapter)
    value['verification']={'status':'incomplete','independent_review':False}
    value['expert_reports']=catalog(run)['items']
    return value


def read_scope(adapter):
    evidence,passages=adapter.provided_ids()
    citations=adapter.citations() if hasattr(adapter,'citations') else []
    known={c['id'] for c in citations}
    return [*citations,*[{'id':i,'kind':'evidence'} for i in sorted(evidence-known)],*[{'id':i,'kind':'passage'} for i in sorted(passages-known-evidence)]]
