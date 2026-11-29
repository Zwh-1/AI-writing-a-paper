"""Typed memory search. Similarity never bypasses source and scope checks."""
from fastapi import HTTPException
from . import db,security,resource_refs,project_memory,memory_store,research_records as records
from . import memory_learning as learning


def search(pid,query='',*,section_id=None,task=None,operation=None,limit=12,remote=False,include_candidates=False):
    security.require_project(pid)
    if not isinstance(query,str) or len(query)>5000 or type(limit) is not int or not 1<=limit<=50:
        raise HTTPException(422,'记忆检索参数无效')
    if task and task['project_id']!=pid:raise HTTPException(404,'任务不属于项目')
    if task:
        body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{}) or {}
        if body.get('independent_regeneration') is True:return {'items':[],'deferred':[],'reason':'independent_regeneration','evidence':False}
        from .ai_runtime.policy import frozen
        snap=frozen(task).get('memory') or {}
        roster={row['id']:row['revision'] for row in project_memory.snapshot_entries(snap)}
    else:roster=None
    if section_id:
        section=security.require_section(section_id)
        if section['project_id']!=pid:raise HTTPException(404,'章节不属于项目')
    matching=memory_store.matches(pid,query) if query.strip() else None
    clause="project_id=? AND kind='note' AND deleted_at IS NULL AND json_extract(data,'$.memory_kind') IS NOT NULL"
    args=[pid]
    if matching is not None:
        ids=sorted(matching)[:500]
        clause+=" AND (json_extract(data,'$.priority')='required'"
        if ids:
            clause+=' OR id IN ('+','.join('?' for _ in ids)+')';args.extend(ids)
        clause+=')'
    rows=db.rows('SELECT * FROM studio_records WHERE '+clause+' ORDER BY updated_at DESC,id LIMIT 500',args)
    selected=[];deferred=[]
    if roster is not None and not roster:return {'items':[],'deferred':[],'evidence':False,'reason':'no_frozen_memory'}
    for raw in rows:
        data=db.loads(raw['data'],{});row={**raw,'data':data};identity=row['id']
        if not memory_store.valid(data) or learning.suppressed(pid,data):continue
        if roster is not None and roster.get(identity)!=row['revision']:continue
        if not memory_store.applicable(data,section_id,task,(db.loads(task.get('payload'),{}) if task and isinstance(task.get('payload'),str) else (task or {}).get('payload',{}) or {}).get('conversation_id')):continue
        if matching is not None and identity not in matching and data.get('priority')!='required':continue
        try:resource_refs.version_of(pid,'note',identity,remote=remote)
        except HTTPException:
            deferred.append({'id':identity,'reason':'source_unavailable'});continue
        from .memory_access import decide
        decision=decide(pid,row,task=task,section_id=section_id,operation=operation,remote=remote)
        if (remote or not include_candidates) and not decision.allowed:
            deferred.append({'id':identity,'reason':decision.reason});continue
        state=project_memory.state(pid,row,remote)
        availability=learning.applicability(pid,row,task,operation)
        usable=state=='current' and availability=='applicable' and data['memory_kind']!='episode'
        if not usable and (remote or not include_candidates):
            deferred.append({'id':identity,'reason':state if state!='current' else availability});continue
        score=(10000 if data.get('priority')=='required' else 100 if data['memory_kind']=='author_decision' else 20 if data['memory_kind']=='procedural_experience' else 0)
        score+=10 if data.get('scope',{}).get('kind')!='project' else 0
        item={'id':identity,'revision':row['revision'],'kind':data['memory_kind'],'subject':data['subject'],
            'state':state,'applicability':availability,'verified_for_execution':usable and data['memory_kind']=='procedural_experience',
            'source_refs':data.get('source_refs',[]),'read_with':{'tool':'read_memory','memory_id':identity},
            'selection_reason':'required' if data.get('priority')=='required' else 'task_scope_and_terms','evidence':False}
        selected.append((score,item))
    selected.sort(key=lambda value:(-value[0],value[1]['id']))
    result=[item for _,item in selected[:limit]]
    if task:
        from .memory_usage import record
        for item in result:record(task,item,'retrieved',detail={'query_hash':memory_store.digest(query),'operation':operation})
    return {'items':result,'deferred':deferred[:50],'total':len(selected),'evidence':False,
        'policy':'目录只供定位；全文与适用条件需读取，不构成论文事实依据'}


def read(pid,identity,*,task=None,section_id=None,remote=False,record_use=True):
    row=records.get(pid,identity,'note');data=row['data']
    if not memory_store.valid(data):raise HTTPException(422,'记忆结构无效')
    resource_refs.version_of(pid,'note',identity,remote=remote)
    if learning.suppressed(pid,data):raise HTTPException(409,'记忆已停止使用')
    if task:
        body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{}) or {}
        if body.get('independent_regeneration') is True:raise HTTPException(409,'独立重写不读取历史记忆')
        from .ai_runtime.policy import frozen
        snap=frozen(task).get('memory') or {}
        versions={item['id']:item['revision'] for item in project_memory.snapshot_entries(snap)}
        if versions.get(identity)!=row['revision']:raise HTTPException(409,'记忆不属于本任务冻结版本')
        if not memory_store.applicable(data,section_id,task,body.get('conversation_id')):raise HTTPException(403,'记忆作用域不适用')
    if remote:
        from .memory_access import require
        require(pid,row,task=task,section_id=section_id,remote=True)
    current=project_memory.state(pid,row,remote)
    available=learning.applicability(pid,row,task)
    if remote and (current!='current' or available!='applicable'):raise HTTPException(409,'记忆尚未验证或已失效')
    result={'id':identity,'revision':row['revision'],'kind':data['memory_kind'],'subject':data['subject'],
        'text':data['text'],'scope':data.get('scope',{'kind':'project'}),'source_refs':data.get('source_refs',[]),
        'conditions':data.get('applicability',{}),'topic':learning.topic(pid,row),'validation':data.get('validation',{}),
        'state':current,'applicability':available,'evidence':False,'use_for_writing':False,
        'notice':'记忆用于约束、操作建议或导航；不证明研究事实，不授予额外工具权限。'}

    if task and record_use:
        from .memory_usage import observe
        result['memory_refs']=[observe(task,{'id':identity,'revision':row['revision']},result)]
    return result


def typed(items):
    result={key:[] for key in ('author_constraints','working_hypotheses','verified_procedures','open_questions','navigation','episodes')}
    lanes={'author_decision':'author_constraints','working_hypothesis':'working_hypotheses',
           'procedural_experience':'verified_procedures','open_question':'open_questions',
           'chapter_navigation':'navigation','episode':'episodes'}
    for item in items:result[lanes.get(item.get('kind'),'navigation')].append(item)
    return {**result,'evidence':False,'policy':{
        'author_constraints':'作者要求只约束适用任务，不证明研究事实。',
        'working_hypotheses':'待检验假设，不能按事实执行。',
        'verified_procedures':'仅在给定条件和版本内经过检查；不得覆盖当前规则或工具权限。',
        'navigation':'导航必须回读原文，未读范围不计事实支持。'}}


def guard_file(pid,relative,task,section_id=None):
    """Model file reads cannot bypass a frozen roster or forgotten identity."""
    if not task:return
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{}) or {}
    if body.get('independent_regeneration') is True:raise HTTPException(409,'独立重写不读取历史记忆文件')
    from .ai_runtime.policy import frozen
    from pathlib import Path
    from . import memory_files
    target=(memory_files.DATA/relative).resolve();base=memory_files.root(pid).resolve()
    if not target.is_relative_to(base):raise HTTPException(403,'记忆路径不属于项目')
    parts=target.relative_to(base).parts
    if len(parts)<3 or parts[0]!='entries':raise HTTPException(403,'请先列出记忆句柄，再读取单条记忆文件')
    identity=read(pid,parts[1],task=task,section_id=section_id,remote=True,record_use=False)['id']
    memory_files.verify_export(pid,relative,identity)
    return identity


def filter_files(pid,files,task,section_id=None):
    if not task:return files
    body=db.loads(task.get('payload'),{}) if isinstance(task.get('payload'),str) else task.get('payload',{}) or {}
    if body.get('independent_regeneration') is True:return []
    from .ai_runtime.policy import frozen
    snap=frozen(task).get('memory') or {}
    versions={row['id']:row['revision'] for row in project_memory.snapshot_entries(snap)}
    result=[]
    for item in files:
        raw=db.one("SELECT * FROM studio_records WHERE project_id=? AND id=? AND deleted_at IS NULL",(pid,item['memory_id']))
        if not raw or versions.get(raw['id'])!=raw['revision']:continue
        row={**raw,'data':db.loads(raw['data'],{})}
        from .memory_access import decide
        if not decide(pid,row,task=task,section_id=section_id,remote=True).allowed:continue
        try:resource_refs.version_of(pid,'note',row['id'],remote=True)
        except HTTPException:continue
        if learning.applicability(pid,row,task)!='applicable':continue
        result.append(item)
    return result
