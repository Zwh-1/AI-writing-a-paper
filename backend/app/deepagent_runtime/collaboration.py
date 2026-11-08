"""Host controlled specialist mailboxes, report delivery and bounded followups."""
from .. import db, agent_collaboration as shared, task_agents
from . import journal, reports, delegation
from .contracts import ResearchStop, digest

SEND='send_agent_message'
READ='read_agent_messages'
TOOLS=[{'type':'function','function':{'name':SEND,'description':'向协调者或指定专家报告进展、提问、答复或报告冲突。answer/resolution必须提供原消息ID；仅协调者可确认冲突处理结果。内容是待核验分析。','parameters':{
    'type':'object','properties':{'recipient':{'type':'string','enum':['coordinator','literature','project','evidence_critic','all']},
    'kind':{'type':'string','enum':['report','question','answer','conflict','resolution']},'body':{'type':'string','minLength':1,'maxLength':4000},'reply_to':{'type':'string'}},
    'required':['recipient','kind','body'],'additionalProperties':False}}},
    {'type':'function','function':{'name':READ,'description':'读取本研究发给你或由你发出的协作消息。message_id可读取指定完整消息；目录和答复不能代替原文证据。','parameters':{
        'type':'object','properties':{'message_id':{'type':'string'}},'additionalProperties':False}}}]


def enabled(task):return task_agents.collaborative(task)
def scope(run):return 'research:'+run['id']


def owner(run,operation):
    execution=db.one('SELECT id,role FROM deepagent_executions WHERE id=? AND run_id=?',(operation['execution_id'],run['id']))
    if not execution:raise ResearchStop('failed','协作执行身份无效')
    return execution


def invoke(task,run,operation,name,args,adapter):
    if not enabled(task):raise ResearchStop('failed','冻结协议未启用专家协作')
    sender=owner(run,operation);messages=shared.items(task,scope(run))
    if name==READ:
        messages=[m for m in messages if shared.visible(m,sender['role'])]
        if args.get('message_id'):
            messages=[m for m in messages if m['id']==args['message_id']]
            if not messages:raise ValueError('协作消息不存在或不属于当前收件范围')
        selected=messages[-20:]
        from ..resource_refs import validate
        refs=list({digest(r):r for m in selected for r in m['source_refs']}.values())
        validate(task['project_id'],refs,remote=True)
        return {'data':{'messages':selected,'source_refs':refs,'omitted':len(messages)-len(selected),'unresolved_ids':[m['id'] for m in shared.pending(messages)],'classification':'unverified_agent_analysis'}}
    recipients={'coordinator','all',*[s['name'] for s in delegation.specialists(adapter)]}
    if args['recipient'] not in recipients:raise ValueError('收件人不属于当前研究专家范围')
    value=shared.publish(task,scope(run),sender,operation['id'],**args,source_refs=adapter.validate())
    return {'data':value}


def prepare(task,run,operation,payload,adapter):
    if not enabled(task):return payload
    consumer=owner(run,operation)
    def build():
        value=shared.context(task,scope(run),consumer['role'])
        catalog=reports.catalog(run,include_critic=True)
        selected=[];size=len(db.dumps(shared.prompt_value(value)));omitted=0
        for report in reversed(catalog['items']):
            if size+len(db.dumps(report))>shared.LIMITS['context_characters']-1000:omitted+=1;continue
            selected.append(report);size+=len(db.dumps(report))
        value['reports']=selected;value['omitted_reports']=omitted
        value['report_instruction']=catalog['instruction']
        # All report inputs are reauthorized by adapter.validate on each RPC.
        value['source_refs']=list({digest(r):r for r in [*value['source_refs'],*adapter.validate()]}.values())
        return value
    value,identity=shared.snapshot(task,scope(run),consumer['id'],operation['id'],build)
    if not value['messages'] and not value['reports'] and not value['omitted'] and not value['omitted_reports']:return payload
    content=shared.INSTRUCTION+'\n使用read_research_report读取完整报告；使用send_agent_message答复。协调者应确认冲突的处理结果。\n'+db.dumps(shared.prompt_value(value))
    return {**payload,'messages':[*payload['messages'],{'role':'user','content':'<agent_collaboration>\n'+content+'\n</agent_collaboration>'}],
        'agent_collaboration_receipt_id':identity}


def publish_report(task,run,operation,result,adapter):
    """Automatically surface validated conclusions even without a send tool call."""
    if not enabled(task):return
    sender=owner(run,operation)
    if sender['role']=='coordinator':return
    messages=shared.items(task,scope(run))
    key='report:'+operation['id'];identity=digest([task['id'],scope(run),sender['id'],key])
    existing=next((m for m in messages if m['id']==identity),None)
    if existing:
        from ..resource_refs import validate
        validate(task['project_id'],existing['source_refs'],remote=True)
        return
    if len(messages)>=shared.LIMITS['max_messages']:return
    def brief(value):return db.dumps(value)[:600]
    body={'report_id':operation['id'],'summary':result['summary'][:800],
        'findings':[{'id':f['id'],'statement':f['statement'][:180],'support':f['support']} for f in result['findings'][:3]],
        'gaps':[{'id':g['id'],'reason':g['reason'][:220],'blocking':g['blocking']} for g in result['gaps'][:3]],
        'contradictions':[brief(c) for c in result['contradictions'][:2]],
        'counts':{k:len(result[k]) for k in ('findings','gaps','contradictions')},
        'instruction':'这是待核验分析。完整命题、条件与引用见read_research_report，不可将摘要视为读完报告或原文。'}
    text=db.dumps(body)
    # Preserve complete JSON and explicit omission even for heavily escaped text.
    if len(text)>shared.LIMITS['message_characters']:
        body.update(findings=[],contradictions=[],summary=result['summary'][:400]);text=db.dumps(body)
    if len(text)>shared.LIMITS['message_characters']:
        body.update(gaps=[],summary=result['summary'][:200]);text=db.dumps(body)
    shared.publish(task,scope(run),sender,key,kind='report',body=text,source_refs=adapter.validate())


def next_followup(task,run,adapter,policy):
    if not enabled(task):return None
    messages=shared.items(task,scope(run));pending=shared.pending(messages)
    operations=db.rows("SELECT result_blob,resume_segment FROM deepagent_operations WHERE run_id=? AND purpose='task'",(run['id'],))
    previous=[{**(journal.read(o['result_blob']) or {}).get('delegation',{}),'resume_segment':o['resume_segment']} for o in operations]
    # An admitted but interrupted followup retains its original identity.
    for item in previous:
        if item.get('followup_message_id'):
            execution=db.one('SELECT status FROM deepagent_executions WHERE id=?',(item['execution_id'],))
            if execution and (execution['status']!='completed' or item['resume_segment']==run['resume_segment']):return item['followup']
    if any(p.get('followup_message_id') for p in previous) or len(operations)>=policy['max_delegations']:return None
    counts=journal.counts(run['id'])
    # Leave room for a specialist answer/tool round and coordinator synthesis.
    if counts['model_responses']+3>policy['max_model_responses'] or counts['business_tools']>=policy['max_business_tool_calls'] or counts['harness_tools']>=policy['max_harness_tool_calls'] or counts['business_tools']+counts['harness_tools']+2>policy['max_total_tool_calls']:return None
    from .timing import remaining
    if remaining(run,policy)<=0:return None
    if policy.get('budget_limit') is not None:
        from ..budget_usage import charge
        if charge(task['project_id'],manifest_scope={'research_run_id':run['id']})>=policy['budget_limit']:return None
    completed={e['role'] for e in db.rows("SELECT role FROM deepagent_executions WHERE run_id=? AND status='completed'",(run['id'],))}
    available={s['name'] for s in delegation.specialists(adapter)}
    message=next((m for m in pending if m['recipient'] in completed & available),None)
    if not message:return None
    return {'id':'managed_followup_'+message['id'][:24],'role':message['recipient'],'message_id':message['id'],
        'description':'定向补核：'+db.dumps(message)+'。读取原消息与相关报告，只处理这个问题；用send_agent_message向原发件人答复并注明reply_to，仍有冲突则保留缺口。'}


def view(task,run):return shared.view(task,scope(run))


def gaps(task,run):
    return [{'id':'coordination:'+m['id'],'question_ids':[],'reason':'专家协作尚未解决：'+m['body'],
        'blocking':m['kind']=='conflict','required_action':'由协调者核对原文并答复或确认冲突处理结果'} for m in shared.pending(shared.items(task,scope(run)))]
