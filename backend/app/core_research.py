"""Shared, local research readiness and evidence preparation for the four workspaces."""
from fastapi import APIRouter, HTTPException
from . import db, security, research_cards, rule_precedence

router=APIRouter(prefix='/projects/{pid}/core-research')


@router.get('/matrix')
def matrix(pid: str,offset:int=0,limit:int=60):
    return research_cards.matrix(pid,offset=offset,limit=limit)


@router.get('/rule-precedence')
def precedence(pid: str):
    return rule_precedence.status(pid)


@router.put('/rule-precedence')
def save_precedence(pid: str, body: dict):
    return rule_precedence.save(pid, body)


@router.get('/readiness')
@db.read_session()
def readiness(pid: str):
    security.require_project(pid)
    from .writing_continuity import outline
    from .ai_runtime.policy import settings
    from .deepagent_runtime.policy import settings as research_settings
    from .optimization import selected
    rows=outline(pid); by_id={r['id']:r for r in rows}; ordered=[]; visiting=set(); visited=set(); gaps=[]
    def visit(identity):
        if identity in visited:return
        if identity in visiting:
            gaps.append({'section_id':identity,'reason':'章节依赖存在循环'});return
        if identity not in by_id:
            gaps.append({'section_id':identity,'reason':'章节依赖不存在或已归档'});return
        visiting.add(identity)
        for dependency in by_id[identity]['dependencies']:visit(dependency)
        visiting.remove(identity);visited.add(identity);ordered.append(identity)
    for row in rows:visit(row['id'])
    return {'schema':'research.readiness.v1','runtime':{
                'writing_engine':settings()['new_task_engine'],
                'research_depth':research_settings(pid)['depth'],
                'retrieval_optimization_enabled':selected() is not None},
            'sections':[{'section_id':r['id'],'title':r['title'],'goal':r['goal'],
                'revision_id':r['current_revision_id'],'dependencies':r['dependencies'],
                'missing_dependency_drafts':[d for d in r['dependencies'] if d in by_id and not by_id[d]['current_revision_id']],
                'questions':research_cards.chapter_questions(r)} for r in rows],
            'suggested_generation_order':ordered if not gaps else [],'gaps':gaps,
            'external_requests':False}


@router.post('/prepare')
def prepare(pid: str, body: dict):
    if set(body)-{'section_id','query','max_chars','source_refs'} or not isinstance(body.get('section_id'),str):
        raise HTTPException(422,'请选择本项目章节及取材问题')
    section=security.require_section(body['section_id'])
    if section['project_id']!=pid:raise HTTPException(404,'章节不属于当前项目')
    from .writing_retrieval import prepare as read
    return read(pid,section['id'],body.get('query') or section['title']+' '+section.get('goal',''),
                max_chars=body.get('max_chars',24000),source_refs=body.get('source_refs'))


@router.get('/documents/{fid}/research-record')
def research_record(pid:str,fid:str):
    security.require_project(pid)
    from .literature_evidence import compile_document
    return compile_document(pid,fid)


@router.post('/documents/{fid}/bibliography-check')
def bibliography_check(pid:str,fid:str,body:dict):
    security.require_project(pid)
    from .bibliography_checks import check
    return {'checks':check(pid,fid,use_public_metadata=body.get('use_public_metadata') is True)}


@router.get('/parse-results/{identity}/images/{sha}')
def parse_result_image(pid:str,identity:str,sha:str):
    import json,io
    from PIL import Image
    from fastapi.responses import Response
    from . import research_records as store
    security.require_project(pid)
    record=store.get(pid,identity,'parse_result');original=store.require_file(pid,record['owner_id'])
    if record['data'].get('file_hash')!=original['sha256']:raise HTTPException(409,'解析图像原件版本已变化')
    blob=json.loads(security.safe_object(record['data']['blob_sha256']).read_bytes())
    allowed={b.get('image_asset',{}).get('sha256') for b in blob.get('blocks',[]) if isinstance(b.get('image_asset'),dict)}
    if sha not in allowed:raise HTTPException(404,'图像不属于指定解析结果')
    with Image.open(security.safe_object(sha)) as image:
        output=io.BytesIO();image.convert('RGB').save(output,format='PNG')
    return Response(output.getvalue(),media_type='image/png',headers={'Cache-Control':'private, max-age=60'})
