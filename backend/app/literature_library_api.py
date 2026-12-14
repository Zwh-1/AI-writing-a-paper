"""HTTP surface for the project-scoped reference preprocessing workflow."""
import io
from fastapi import APIRouter, HTTPException, UploadFile, File
from . import literature_operations as operations
from fastapi.responses import StreamingResponse, Response
from . import db, security, literature_library as library, literature_projection as projection

router = APIRouter(prefix='/projects/{pid}/literature-library')

@router.get('')
def catalogue(pid: str):
    security.require_project(pid)
    return library.catalogue(pid)

@router.put('/settings')
def settings(pid: str, body: dict):
    paused = body.get('paused', False)
    if type(paused) is not bool:
        from fastapi import HTTPException
        raise HTTPException(422, '暂停状态须为布尔值')
    return library.enable(pid, paused)

@router.post('/documents/{fid}/candidates')
def create_candidate(pid: str, fid: str, body: dict = None):
    return library.create_candidate(pid, fid, body or {})

@router.get('/documents/{fid}')
def document(pid: str, fid: str):
    return next((item for item in library.catalogue(pid)['documents'] if item['file']['id'] == fid), {'file_id': fid, 'versions': []})

@router.get('/versions/{identity}')
def version(pid: str, identity: str):
    return library.detail(pid, identity)

@router.get('/versions/{identity}/projection')
def version_projection(pid: str, identity: str, offset: int=0, limit: int=2000, page: int=0):
    view = projection.snapshot(pid, identity)
    result = projection.build(view)
    if offset<0 or not 1<=limit<=5000 or page<0:raise HTTPException(422,'分页参数无效')
    blocks=[b for b in result['blocks'] if not page or b['locator'].get('page')==page]
    return {'parse_id': identity, 'snapshot_hash': result['snapshot_hash'], 'markdown': result['markdown'] if not page and not offset else '',
            'blocks':blocks[offset:offset+limit], 'total':len(blocks), 'manifest': result['manifest'],
            'source_text':(db.one('SELECT text FROM pages WHERE file_id=? AND page_number=?',(view['original']['id'],page)) or {}).get('text','') if view['original']['extension']!='.pdf' else '',
            'pages':[{k:p.get(k) for k in ('id','page_number','review_state')} for p in view['pages']]}

@router.get('/versions/{identity}/quality')
def version_quality(pid: str, identity: str):
    return projection.quality(projection.snapshot(pid, identity))

@router.get('/versions/{identity}/impact')
def version_impact(pid: str, identity: str):
    return library.impact(pid, identity)

@router.post('/versions/{identity}/corrections')
def correction(pid: str, identity: str, body: dict):
    return library.correct(pid, identity, body)

@router.post('/versions/{identity}/deactivate')
def deactivate(pid: str, identity: str, body: dict):
    return library.deactivate(pid, identity, body)

@router.post('/versions/{identity}/publish')
def publish(pid: str, identity: str, body: dict):
    return library.publish(pid, identity, body)

@router.post('/versions/{identity}/reading-pack')
def reading_pack(pid: str, identity: str, body: dict = None):
    data, manifest = projection.reading_pack(pid, identity, (body or {}).get('include_original') is True)
    manifest_ids=operations.record_manifests(pid,[(manifest,projection.digest(data))])
    return StreamingResponse(io.BytesIO(data), media_type='application/zip', headers={'Content-Disposition': f'attachment; filename="literature-{identity}.zip"', 'X-Reading-Pack-Hash': projection.digest(data), 'X-Literature-Manifest-Id': manifest_ids[0]})

@router.get('/reading-packs/{manifest_id}')
def retrieve_reading_pack(pid: str, manifest_id: str):
    data,manifest=operations.retrieve_manifest_pack(pid,manifest_id)
    return StreamingResponse(io.BytesIO(data),media_type='application/zip',headers={'Content-Disposition': 'attachment; filename="literature-reading-pack.zip"','X-Reading-Pack-Hash':projection.digest(data),'X-Literature-Manifest-Id':manifest_id})

@router.get('/versions/{identity}/assets/{uid}')
def asset(pid: str, identity: str, uid: str):
    return StreamingResponse(io.BytesIO(projection.asset(projection.snapshot(pid, identity), uid)), media_type='image/png')


@router.post('/versions/{identity}/pages/{number}/ocr')
def repair(pid: str, identity: str, number: int, body: dict):
    return operations.retry_page(pid, identity, number, body)


@router.post('/versions/{identity}/restore')
def restore(pid: str, identity: str, body: dict):
    return library.clone(pid, identity, body)


@router.put('/documents/{fid}/metadata')
def metadata(pid: str, fid: str, body: dict):
    return operations.metadata(pid, fid, body)


@router.get('/citations/{cid}')
def citation(pid: str, cid: str):
    return operations.history(pid, cid)


@router.get('/reuse')
def reuse_options(pid: str):
    return {'references':operations.reuse_options(pid)}


@router.post('/reuse')
def reuse(pid: str, body: dict):
    return operations.reuse(pid, body)


@router.post('/search')
def search(pid: str, body: dict):
    from .knowledge_service import search as lookup
    from .material_policy import research_sql
    security.require_project(pid)
    files=db.rows('SELECT f.id,b.metadata FROM files f LEFT JOIN bibliography b ON b.file_id=f.id AND b.project_id=f.project_id WHERE f.project_id=? AND f.active=1 AND '+research_sql(),(pid,))
    ids=set()
    for item in files:
        meta=db.loads(item['metadata'],{})
        if all(not body.get(key) or str(body[key]).strip().casefold() in str(meta.get(key) or '').casefold() for key in ('authors','year','journal','category')):
            ids.add(item['id'])
    result=lookup(pid,body.get('query',''),limit=body.get('limit',10),state=body.get('state','all'),file_ids=sorted(ids))
    dense=result.get('unit_pipeline',{}).get('dense',{}).get('status')
    return {**result,'matches':result['items'],'retrieval_mode':'hybrid' if dense=='completed' else 'keyword'}


@router.post('/reading-packs')
def packs(pid: str, body: dict):
    import zipfile
    ids=body.get('versions')
    if not isinstance(ids,list) or not 1<=len(ids)<=100 or not all(isinstance(x,str) for x in ids) or len(set(ids))!=len(ids):
        raise HTTPException(422,'请选取 1 至 100 个不同版本')
    stream=io.BytesIO()
    index=['# 文献原文阅读包','']
    snapshots=[]
    total=0
    with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as archive:
        for identity in ids:
            data,manifest=projection.reading_pack(pid,identity,body.get('include_original') is True)
            snapshots.append((manifest,projection.digest(data)))
            with zipfile.ZipFile(io.BytesIO(data)) as part:
                for member in part.infolist():
                    total+=member.file_size
                    if total>600*1024*1024:raise HTTPException(413,'资料包超过 600MB，请分批导出')
                    archive.writestr(identity+'/'+member.filename,part.read(member))
            index.append(f'- [{manifest["display_title"]}]({identity}/document.md)')
        archive.writestr('index.md','\n'.join(index))
    manifest_ids=operations.record_manifests(pid,snapshots)
    stream.seek(0)
    return StreamingResponse(stream,media_type='application/zip',headers={'Content-Disposition':'attachment; filename="literature-library.zip"','X-Literature-Manifest-Ids':','.join(manifest_ids)})


@router.post('/versions/{identity}/check-pack')
def check_pack(pid: str, identity: str, file: UploadFile = File(...)):
    return projection.check_pack(pid,identity,file.file)


@router.get('/versions/{identity}/order')
def reading_order(pid: str,identity: str):
    return {'order':[u['id'] for u in projection.snapshot(pid,identity)['units']]}


@router.get('/versions/{identity}/diff')
def diff(pid: str,identity: str,other: str):
    left=projection.snapshot(pid,other)
    right=projection.snapshot(pid,identity)
    if left['original']['id']!=right['original']['id']:raise HTTPException(422,'请选择同一原件的版本')
    from itertools import zip_longest
    changes=[]
    for pos,(a,b) in enumerate(zip_longest(left['units'],right['units'],fillvalue={}),1):
        if any(a.get(k)!=b.get(k) for k in ('content_hash','review_state','issues','kind')) or a.get('locator',{}).get('printed_page')!=b.get('locator',{}).get('printed_page'):
            changes.append({'ordinal':pos,'before':a.get('text','')[:400],'after':b.get('text','')[:400],'before_state':a.get('review_state'),'after_state':b.get('review_state')})
    return {'other':other,'changes':changes[:100],'count':len(changes)}
