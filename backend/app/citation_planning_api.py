"""Planning, reading, review and version endpoints."""
from fastapi import APIRouter, Query
from . import db, security, research_cards, citation_sources as sources, citation_plans as plans, citation_audit as checks
from .citation_sources import require,digest,version

router=APIRouter(prefix='/projects/{pid}/citation-planning')


@router.get('/matrix')
@db.read_session()
def matrix(pid:str,section_id:str='',reference_id:str='',task_id:str='',status:str='',offset:int=Query(0,ge=0),limit:int=Query(200,ge=1,le=500)):
    w=plans.working(pid);approved,gaps=plans.assess(pid,w);result=[]
    old=version(pid,w['head']['revision_id']) if w['head']['revision_id'] else {}
    for c in w['claims'].values():
        if section_id and c['section_id']!=section_id or task_id and c.get('task_id')!=task_id:continue
        selected=[a for a in w['assignments'].values() if a['claim_id']==c['id']]
        if reference_id and not any(a['reference_id']==reference_id for a in selected):continue
        if status and not any(a['status']==status for a in selected) and c['status']!=status:continue
        result.append(c)
    diff={k:[i for i in sorted(set(w[k])|set(old.get(k,{}))) if w[k].get(i)!=old.get(k,{}).get(i)] for k in ('claims','assignments')}
    return {**w,'archived':bool(security.require_project(pid)['archived']),'claims':result[offset:offset+limit], 'count':len(result),
            'gaps':gaps,'gaps_hash':digest(gaps),'empty_sections':plans.empty_sections(w),'diff':diff,
            'valid_ids':[x['id'] for x in approved],'history':db.rows('SELECT id,reviewer,created_at FROM citation_plan_revisions WHERE project_id=? ORDER BY rowid DESC',(pid,))}


@router.get('/gaps')
@db.read_session()
def gaps(pid:str,section_id:str='',offset:int=Query(0,ge=0),limit:int=Query(100,ge=1,le=500)):
    items=[x for x in plans.assess(pid,plans.working(pid))[1] if not section_id or x['section_id']==section_id]
    return {'count':len(items),'items':items[offset:offset+limit]}


@router.get('/cards/{rid}')
@db.read_session()
def card(pid:str,rid:str):
    b=sources.catalogue(pid).get(rid);require(b,'书目不存在',404)
    extracted=(research_cards.current(pid,b['file_id']) or {}) if b['eligible'] and b['parse_id'] else {}
    return {'extracted':extracted.get('items',[]),'history':[db.loads(r['content'],{}) for r in db.rows('SELECT content FROM reading_card_revisions WHERE project_id=? AND reference_id=? ORDER BY rowid DESC',(pid,rid))]}


@router.get('/originals/{rid}')
@db.read_session()
def originals(pid:str,rid:str,query:str='',origin:str='source',identity:str='',offset:int=Query(0,ge=0),citation_id:str=''):
    b=sources.catalogue(pid).get(rid);require(b,'书目不存在',404)
    if identity:
        if citation_id:
            row=db.one('SELECT source_ids FROM citations WHERE id=? AND reference_id=?',(citation_id,rid))
            require(row and (identity in db.loads(row['source_ids'],[]) if origin=='source' else db.one('SELECT 1 FROM citation_knowledge_links WHERE citation_id=? AND unit_id=?',(citation_id,identity))),'无此历史关联',404)
        return {'items':[sources.source(pid,b,origin,identity,bool(citation_id))]}
    return {'items':sources.excerpts(pid,b,query,offset,20,origin)}


@router.put('/cards/{rid}')
@db.atomic
def put_card(pid:str,rid:str,body:dict):return plans.save_card(pid,rid,body)


@router.put('/claims/{key}')
@db.atomic
def put_claim(pid:str,key:str,body:dict):return plans.save_claim(pid,key,body)


@router.post('/suggestions')
@db.read_session()
def suggest(pid:str,body:dict):
    w=plans.working(pid);c=w['claims'].get(sources.text(body,'claim_id',True));require(c and c['evidence_type']=='literature','请选择文献需求')
    return sources.suggestions(pid,c,w['books'],body.get('neural') is True)


@router.put('/assignments/{key}')
@db.atomic
def put_assignment(pid:str,key:str,body:dict):return plans.save_assignment(pid,key,body)


@router.post('/assignments/{key}/reviews')
@db.atomic
def review(pid:str,key:str,body:dict):return plans.review_assignment(pid,key,body)


@router.post('/revisions/confirm')
@db.atomic
def confirm(pid:str,body:dict):return plans.confirm(pid,body)


@router.get('/revisions/{rid}')
def revision(pid:str,rid:str):return version(pid,rid)


@router.get('/occurrences')
@router.post('/audit')
@db.read_session()
def report(pid:str):
    security.require_project(pid)
    return checks.audit(pid)


@router.post('/occurrences/{cid}/reviews')
@db.atomic
def occurrence(pid:str,cid:str,body:dict):return checks.review_occurrence(pid,cid,body)


@router.get('/preview/{sid}')
@db.read_session()
def preview(pid:str,sid:str):
    from .citation_writing import packet
    require(security.require_section(sid)['project_id']==pid,'章节不属于当前项目',404)
    return packet(pid,sid,remote=False) or {'status':'unconfirmed'}


@router.put('/pause')
@db.atomic
def pause(pid:str,body:dict):
    w=plans.working(pid);require(not security.require_project(pid)['archived'] and body.get('token')==w['token'],'请刷新或切换至在用项目',409)
    require(type(body.get('paused')) is bool,'暂停状态无效')
    db.execute('INSERT INTO citation_plan_heads(project_id,paused) VALUES(?,?) ON CONFLICT(project_id) DO UPDATE SET paused=excluded.paused',(pid,int(body['paused'])))
    db.audit(pid,'citation_pause',{'paused':body['paused']});return {'paused':body['paused']}
