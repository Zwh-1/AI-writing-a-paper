"""Manuscript revisions, approvals and review endpoints for the local author."""
from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from . import db, documents, security, manuscript_markdown as md

router=APIRouter(tags=['manuscript'])


def features(pid):
    stored=db.setting('manuscript_features:'+pid,{})
    return {key:stored.get(key,True) is True for key in ('editing','publication')}


@router.patch('/projects/{pid}/manuscript-features')
@db.atomic
def configure(pid:str,body:dict):
    security.require_project(pid)
    if set(body)-{'editing','publication'} or any(type(v)!=bool for v in body.values()):raise HTTPException(422,'功能开关无效')
    result={**features(pid),**body}
    db.set_setting('manuscript_features:'+pid,result)
    db.audit(pid,'manuscript_features',result)
    return result


def decision(sid):
    return db.one("SELECT * FROM section_approval_events WHERE section_id=? AND action!='submit' ORDER BY rowid DESC LIMIT 1",(sid,)) or {}


def view(s,rev=None):
    rev=rev or documents.current(s)
    doc=db.loads(rev['document'],{}) if rev else {'type':'doc','attrs':{'nodeId':s['id']},'content':[]}
    return doc,md.digest([md.SYNTAX,s['id'],s['current_revision_id'],doc])


def assert_current(s,body):
    if 'base_revision_id' not in body or body['base_revision_id']!=s['current_revision_id']:
        raise HTTPException(409,{'code':'REVISION_CONFLICT','message':'服务端已更新，请比较基线、本地和最新版本','current_revision_id':s['current_revision_id']})


@router.get('/sections/{sid}/markdown')
def read(sid:str,revision_id:str|None=None):
    s=security.require_section(sid)
    if revision_id:
        if not db.one('SELECT id FROM revisions WHERE section_id=? AND id=?',(sid,revision_id)):raise HTTPException(404,'修订不存在')
        s['current_revision_id']=revision_id
    doc,key=view(s);rid=s['current_revision_id']
    saved=db.one('SELECT * FROM revision_markdown WHERE revision_id=?',(rid,))
    approved=decision(sid)
    return {'title':s['title'],'editable':features(s['project_id'])['editing'],'syntax':md.SYNTAX,'base_revision_id':rid,'mapping_hash':key,'current_source':md.serialize(doc),'source':saved['source'] if saved and saved['structure_hash']==md.digest(doc) else md.serialize(doc),
            'approval':approved,'last_event':db.one('SELECT * FROM section_approval_events WHERE section_id=? ORDER BY rowid DESC LIMIT 1',(sid,)),
            'protected':[{'node_id':md.identity(n),'type':n['type'],'caption':n['attrs'].get('caption')} for n in doc.get('content',[]) if md.block(n).startswith(':::')],
            'versions':db.rows('SELECT r.id,r.created_at,r.kind,m.reason FROM revisions r LEFT JOIN revision_markdown m ON m.revision_id=r.id WHERE section_id=? ORDER BY r.rowid DESC',(sid,))}


def parse_request(s,body):
    assert_current(s,body);base,key=view(s)
    if body.get('mapping_hash')!=key:raise HTTPException(409,'章节映射已变化，请刷新后合并')
    doc=md.parse(body.get('source'),base);diff=md.changes(base,doc)
    pid=s['project_id'];known={r['id'] for r in db.rows('SELECT id FROM bibliography WHERE project_id=?',(pid,))}
    targets={};locks={r['node_id'] for r in db.rows('SELECT node_id FROM locks WHERE section_id=?',(s['id'],))}
    for n in documents.nodes(doc):
        a=n.get('attrs',{})
        if n['type']=='citation' and a.get('citationId') not in known:md.fail('引用书目不存在或属于其他项目')
        if n['type']=='crossReference':
            sid=a.get('targetSectionId') or s['id']
            if sid not in targets:
                row=db.one("SELECT r.document FROM sections s JOIN revisions r ON r.id=s.current_revision_id WHERE s.project_id=? AND s.id=? AND s.state!='archived'",(pid,sid))
                target=doc if sid==s['id'] else db.loads(row['document'],{}) if row else {}
                targets[sid]={md.identity(x) for x in documents.nodes(target) if x.get('type') in ('table','figure')}
            if a.get('targetId') not in targets[sid]:md.fail('图表引用目标缺失，请重新选择')
    if any(x['node_id'] in locks for x in diff):raise HTTPException(409,'修改涉及锁定段落')
    return base,doc,diff


@router.get('/sections/{sid}/markdown/citations/{node_id}')
def citation_details(sid:str,node_id:str,revision_id:str|None=None):
    section=security.require_section(sid);rid=section['current_revision_id'];pid=section['project_id']
    row=db.one('SELECT * FROM citations WHERE revision_id=? AND node_id=?',(rid,node_id))
    if not row:raise HTTPException(404,'当前修订没有此引用记录')
    if revision_id!=rid:raise HTTPException(409,'引用版本已变化，请重新预览')
    reference=db.one('SELECT id,metadata FROM bibliography WHERE project_id=? AND id=?',(pid,row['reference_id']))
    if not reference:raise HTTPException(404,'引用书目不属于当前项目')
    sources=db.loads(row['source_ids'],[])
    units=[x['unit_id'] for x in db.rows('SELECT unit_id FROM citation_knowledge_links WHERE citation_id=? ORDER BY rowid',(row['id'],))]
    readings=[{'id':x['reading_id'],'version':x['reading_version'],'scope':x['read_scope']} for x in db.rows('SELECT reading_id,reading_version,read_scope FROM citation_reading_links WHERE citation_id=? ORDER BY rowid',(row['id'],))]
    return {'citation_record_id':row['id'],'reference_id':row['reference_id'],'support':row['support'],'excerpt':row['excerpt'],
            'sources':sources,'units':units,'readings':readings,'adopted':db.loads(row['reference_snapshot'],{}),
            'current':db.loads(reference['metadata'],{})}


@router.post('/sections/{sid}/markdown/preview')
def preview(sid:str,body:dict):
    from .figure_standards import inventory
    s=security.require_section(sid);base,doc,diff=parse_request(s,body);pid=s['project_id']
    nums={};parts=[]
    rows=db.rows("SELECT s.id,s.kind,s.title,s.parent_id,s.current_revision_id,r.document FROM sections s LEFT JOIN revisions r ON r.id=s.current_revision_id WHERE s.project_id=? AND s.state!='archived' ORDER BY s.position,s.id",(pid,))
    for row in rows:
        part=doc if row['id']==sid else db.loads(row['document'],{})
        parts.append({'section':row,'revision':{'id':row['current_revision_id']},'document':part})
        for n in documents.nodes(part):
            if n.get('type')=='citation':nums.setdefault(n['attrs']['citationId'],len(nums)+1)
    figures=[{k:v for k,v in r.items() if k in ('section_id','section_title','node_id','label','caption','kind')} for r in inventory(pid,snapshots=parts,section_plan=rows)]
    old={r['node_id']:r for r in db.rows('SELECT node_id,reference_id,reference_snapshot,support,source_ids FROM citations WHERE revision_id=?',(s['current_revision_id'],))}
    current={r['id']:db.loads(r['metadata'],{}) for r in db.rows('SELECT id,metadata FROM bibliography WHERE project_id=?',(pid,))}
    refs={}
    for n in documents.nodes(doc):
        if n['type']!='citation':continue
        key=md.identity(n);rid=n['attrs']['citationId'];prior=old.get(key,{})
        adopted=db.loads(prior.get('reference_snapshot'),{}) if prior.get('reference_id')==rid else {}
        refs[key]={'current':current.get(rid,{}),'adopted':adopted,'sources':db.loads(prior.get('source_ids'),[]),'prior_support':prior.get('support'),'changed':bool(adopted and adopted!=current.get(rid))}
    count=documents.counts(documents.plain(doc))
    return {'document':doc,'figures':figures,'citation_details':refs,'citations':nums,'changes':diff,'counts':count,
            'word_delta':count['total']-documents.counts(documents.plain(base))['total'], 'target_words':s['target_words']}


@router.put('/sections/{sid}/markdown')
@db.atomic
def save(sid:str,body:dict):
    s=security.require_section(sid)
    if not features(s['project_id'])['editing']:raise HTTPException(409,'项目已关闭 Markdown 保存，仍可下载本地草稿')
    base,doc,diff=parse_request(s,body)
    if doc==base:return {**read(sid),'revision':documents.current(s),'unchanged':True}
    if any(d['evidence_review'] or not d['after'] for d in diff) and body.get('confirm_changes') is not True:
        raise HTTPException(409,'请核对删除项和受影响的证据，再确认保存')
    rev=documents.save(s,doc,s['current_revision_id']);actual=db.loads(rev['document'],{})
    # Canonical block markers bind new paragraphs to their server-assigned identity.
    source=md.serialize(actual)
    db.execute('INSERT INTO revision_markdown VALUES(?,?,?,?,?,?)',(rev['id'],md.SYNTAX,source,md.digest(actual),str(body.get('reason') or '作者使用 Markdown 编辑')[:1000],db.now()))
    db.audit(s['project_id'],'markdown_revision',{'revision_id':rev['id'],'base':s['current_revision_id'],'changed':[d['node_id'] for d in diff]})
    return {**read(sid),'revision':rev,'unchanged':False}


@router.post('/sections/{sid}/approval-events')
@db.atomic
def approve(sid:str,body:dict):
    s=security.require_section(sid);prior=decision(sid);action=body.get('action');rid=s['current_revision_id']
    if action not in ('submit','approve','revoke'):raise HTTPException(422,'无效审阅操作')
    if 'previous_id' not in body or body.get('previous_id')!=prior.get('id'):raise HTTPException(409,'确认记录已变化，请重新核对')
    if action=='revoke':
        if prior.get('action')!='approve':raise HTTPException(409,'没有可撤销的确认')
        rid=prior['revision_id']
    if not rid or rid!=body.get('revision_id'):raise HTTPException(409,'请核对决定所对应的修订')
    if action=='approve' and (s['stale'] or not documents.current(s)['text'].strip()):raise HTTPException(409,'章节为空或需要重新核对依据')
    actor=str(body.get('actor') or '本机作者')[:100];note=str(body.get('note') or '')[:1000]
    eid=db.uid();pid=s['project_id'];key=md.digest([rid,s['title'],s['goal'],s['target_words'],s['dependencies']])
    db.execute('INSERT INTO section_approval_events VALUES(?,?,?,?,?,?,?,?,?,?)',(eid,pid,sid,rid,action,prior.get('id'),actor,note,key,db.now()))
    db.audit(pid,'manuscript_'+action,{'section_id':sid,'revision_id':rid,'event_id':eid})
    return read(sid)


@router.get('/projects/{pid}/manuscript-head')
def head(pid:str):
    from .delivery_snapshot import head as current
    return current(pid)


@router.get('/projects/{pid}/export-attempts')
def attempts(pid:str):
    security.require_project(pid)
    return db.rows('SELECT * FROM export_attempts WHERE project_id=? ORDER BY rowid DESC LIMIT 80',(pid,))


@router.post('/exports/{eid}/page-reviews')
def review_page(eid:str,body:dict):
    from .delivery_release import page_review
    return page_review(eid,body)


@router.post('/exports/{eid}/publish')
def publish(eid:str,body:dict):
    from .delivery_release import release
    return release(eid,body)


@router.post('/exports/{eid}/word-edits')
def edited(eid:str,file:UploadFile=File(...),reason:str=Form(...),actor:str=Form('本机作者')):
    from .delivery_release import hand_edit
    return hand_edit(eid,file,reason,actor)
