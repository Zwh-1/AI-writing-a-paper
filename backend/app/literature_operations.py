"""Page repair checkpoints and scoped source history for the literature workspace."""
from pathlib import Path
import tempfile
from fastapi import HTTPException
from . import db, security, literature_library as library, literature_projection as projection
from . import knowledge_units as units, reference_service, material_policy


def retry_page(pid, identity, number, body):
    from . import local_ocr
    from services.pdfium_runtime import render_page
    library.require_enabled(pid)
    review=db.one('SELECT * FROM literature_parse_reviews WHERE project_id=? AND parse_id=?',(pid,identity))
    if not review:raise HTTPException(404,'未找到候选版本')
    library.identity_note(body)
    original = units.file_record(pid, review['file_id'])
    if original['extension'] != '.pdf' or not 1 <= number <= original['pages']:
        raise HTTPException(422, '请指定有效的 PDF 物理页')
    page = db.one('SELECT id FROM pages WHERE file_id=? AND page_number=?', (original['id'], number))
    if not page:
        raise HTTPException(409, '原页记录缺失，请先重新导入核对')
    try:
        language = local_ocr.recognition_language(original, body.get('language'))
        config = {'language':language,'engine':local_ocr.OCR_VERSION,'runtime':local_ocr.recognition_runtime(language)['fingerprint'],'scale':2}
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    fingerprint = projection.digest(config)
    source = projection.digest([original['sha256'],number,review['base_input_hash']])
    run, now = db.uid(), db.now()
    with db.transaction():
        saved = db.one('SELECT * FROM literature_page_runs WHERE parse_id=? AND page_number=? AND configuration_hash=? AND input_hash=?',(identity,number,fingerprint,source))
        if saved and saved['state']=='complete' and not body.get('force'):
            return {**db.loads(saved['result_json'],{}),'cached':True}
        library.candidate(pid, identity, body.get('expected_revision'))
        if saved and saved['state']=='running' and not body.get('force'):
            raise HTTPException(409,'该页正在识别，确认中断后可以强制重试')
        if saved:
            run=saved['id']
            db.execute("UPDATE literature_page_runs SET state='running',updated_at=?,error=NULL WHERE id=?",(now,run))
        else:
            db.execute("INSERT INTO literature_page_runs(id,project_id,parse_id,page_number,configuration_hash,input_hash,state,created_at,updated_at) VALUES(?,?,?,?,?,?,'running',?,?)",(run,pid,identity,number,fingerprint,source,now,now))
    try:
        with tempfile.TemporaryDirectory(dir=security.DATA/'tmp') as tmp:
            path=Path(tmp)/'page.png'
            image,_=render_page(str(security.safe_object(original['sha256'])),number-1,config['scale'])
            try:image.save(path,format='PNG')
            finally:image.close()
            recognized=local_ocr._recognize_image(path,projection.digest(path.read_bytes()),language,force=body.get('force') is True)
        text=recognized.get('text','').strip()
        if not text:raise ValueError('本页未识别出有效文字，请核对原件或更换语言')
        with db.transaction():
            library.candidate(pid,identity,body.get('expected_revision'))
            new_id=library.clone(pid,identity,body)['parse']['id']
            from .parsers import tokens
            old=db.rows("SELECT id,ordinal,origin FROM knowledge_units WHERE parse_id=? AND json_extract(locator,'$.page')=? ORDER BY ordinal",(new_id,number))
            for unit in old:
                if unit['origin']=='literature_page_ocr':db.execute("UPDATE knowledge_units SET review_state='excluded' WHERE id=?",(unit['id'],))
            uid=db.uid()
            ordinal=db.one("SELECT COALESCE(MAX(ordinal),0)+1 n FROM knowledge_units WHERE parse_id=? AND json_extract(locator,'$.page')<=?",(new_id,number))['n']
            db.execute('UPDATE knowledge_units SET ordinal=-ordinal WHERE parse_id=? AND ordinal>=?',(new_id,ordinal))
            db.execute('UPDATE knowledge_units SET ordinal=1-ordinal WHERE parse_id=? AND ordinal<0',(new_id,))
            loc={'page':number,'physical_page':True,'char_start':0,'char_end':len(text),'block_id':uid,'ocr_config':config,'page_run':run,'context_stream':'page-ocr:'+str(number)}
            db.execute('INSERT INTO knowledge_units(id,parse_id,ordinal,kind,text,content_hash,locator,heading_path,origin,issues) VALUES(?,?,?,?,?,?,?,?,?,?)', (uid,new_id,ordinal,'image_observation',text,units.digest(text),db.dumps(loc),'[]','literature_page_ocr',db.dumps(['transcript_needs_original_comparison'])))
            db.execute('INSERT INTO knowledge_unit_fts VALUES(?,?)',(uid,tokens(text)))
            units.index_chunks(uid,text)
            data=db.loads(db.one('SELECT data_json FROM literature_parse_reviews WHERE parse_id=?',(new_id,))['data_json'],{})
            state=data.setdefault('machine_quality',{}).setdefault('page_states',{}).setdefault(page['id'],{})
            state.update(ocr_state='complete',ocr_config=config,previous_errors=state.get('errors',[]),errors=[e for e in state.get('errors',[]) if 'OCR' not in str(e).upper() and '识别' not in str(e)])
            db.execute('UPDATE literature_parse_reviews SET data_json=? WHERE parse_id=?',(db.dumps(data),new_id))
            db.execute("UPDATE literature_parse_reviews SET state='superseded',revision=revision+1 WHERE parse_id=?",(identity,))
            result={'parse_id':new_id,'page':number,'unit_id':uid,'configuration':config,'external_requests':False}
            db.execute("UPDATE literature_page_runs SET state='complete',result_json=?,updated_at=? WHERE id=?",(db.dumps(result),db.now(),run))
            return result
    except Exception as exc:
        message=security.redact(str(getattr(exc,'detail',exc)))[:400]
        db.execute("UPDATE literature_page_runs SET state='failed',error=?,updated_at=? WHERE id=?",(message,db.now(),run))
        if isinstance(exc,HTTPException):raise
        raise HTTPException(422,message) from exc


@db.atomic
def metadata(pid,fid,body):
    library.require_enabled(pid)
    original=units.file_record(pid,fid)
    reason,reviewer=library.identity_note(body)
    rid=body.get('reference_id')
    book=reference_service.get(pid,rid) if rid else None
    if book and (book['file_id']!=fid or book['revision']!=body.get('expected_revision')):
        raise HTTPException(409,'书目或原件已变化')
    if not book and db.one('SELECT id FROM bibliography WHERE project_id=? AND file_id=?',(pid,fid)):
        raise HTTPException(409,'已有书目，请刷新后修订')
    fields=body.get('fields',{})
    if not isinstance(fields,dict) or not fields or set(fields)-{'title','authors','year','doi','journal','publisher','language','category'}:
        raise HTTPException(422,'书目字段无效')
    confirmed=body.get('confirm',[])
    if not isinstance(confirmed,list) or any(not isinstance(key,str) or key not in fields for key in confirmed):raise HTTPException(422,'核对字段无效')
    data=dict(book['metadata']) if book else {'title':Path(original['name']).stem,'scope':'full_text','year':None}
    record=data.setdefault('field_sources',{})
    for key,value in fields.items():
        if key=='year':
            value=str(value).strip() if value else None
            if value and (not value.isdigit() or len(value)!=4):raise HTTPException(422,'年份应为四位数字或留空')
        elif key=='authors' and isinstance(value,list):
            if not all(isinstance(x,str) for x in value):raise HTTPException(422,'作者格式无效')
        elif not isinstance(value,str):raise HTTPException(422,'书目内容无效')
        if key=='title' and not value.strip():raise HTTPException(422,'请提供文献标题')
        if value!=data.get(key) or key not in record or key in body.get('confirm',[]):
            record[key]={'source':reason,'reviewer':reviewer,'time':db.now(),'status':'missing' if not value else 'confirmed' if key in body.get('confirm',[]) else 'pending'}
        data[key]=value
    saved=reference_service.save(pid,data,fid,rid,'unverified',book['revision'] if book else None)
    db.execute("UPDATE literature_parse_reviews SET state='superseded',revision=revision+1 WHERE file_id=? AND state='candidate'",(fid,))
    return saved


def history(pid,cid):
    security.require_project(pid)
    row=db.one('SELECT ci.* FROM citations ci JOIN bibliography b ON b.id=ci.reference_id WHERE b.project_id=? AND ci.id=?',(pid,cid))
    if not row:raise HTTPException(404,'引用不属于当前项目')
    links=db.rows('SELECT u.id,u.text,u.locator,u.parse_id,u.content_hash,l.unit_hash,p.file_id,f.active,f.name,h.parse_id current_id FROM citation_knowledge_links l JOIN knowledge_units u ON u.id=l.unit_id JOIN knowledge_parses p ON p.id=u.parse_id JOIN files f ON f.id=p.file_id LEFT JOIN knowledge_heads h ON h.file_id=f.id WHERE l.citation_id=? AND p.project_id=? AND f.project_id=?',(cid,pid,pid))
    sources=db.rows('SELECT s.id,s.text,s.locator,s.file_id,f.name,f.active,p.page_number FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id WHERE f.project_id=? AND s.id IN (SELECT value FROM json_each(?))',(pid,row['source_ids'] or '[]'))
    for item in links+sources:
        item['locator']=db.loads(item['locator'],{})
        if not item['active']:item.pop('text',None)
        if 'unit_hash' in item:item['hash_verified']=item['unit_hash']==item['content_hash']
    return {'citation_id':cid,'reference_snapshot':db.loads(row['reference_snapshot'],{}),'support':row['support'],'units':links,'sources':sources,'automatic_relink':False}


def reuse_options(pid):
    library.require_enabled(pid)
    from .security import require_project
    require_project(pid)
    return db.rows('SELECT p.id project_id,p.title,p.archived,b.id reference_id,b.revision,f.id file_id,f.name,f.sha256,EXISTS(SELECT 1 FROM files t WHERE t.project_id=? AND t.sha256=f.sha256) duplicate FROM bibliography b JOIN projects p ON p.id=b.project_id JOIN files f ON f.id=b.file_id AND f.project_id=b.project_id WHERE p.id<>? AND f.active=1 AND '+material_policy.research_sql()+" AND COALESCE(json_extract(b.metadata,'$._studio_deleted'),0)=0 ORDER BY p.title,f.name",(pid,pid))


@db.atomic
def reuse(pid,body):
    from . import parsers,tasks
    library.require_enabled(pid)
    choices=body.get('references')
    if body.get('confirmed') is not True or not isinstance(choices,list) or not 1<=len(choices)<=100:
        raise HTTPException(422,'请确认需复用的文献清单')
    available={r['reference_id']:r for r in reuse_options(pid)}
    result=[]
    for item in choices:
        row=available.get(item.get('reference_id')) if isinstance(item,dict) else None
        if not row or any(row[k]!=item.get(k) for k in ('project_id','sha256','revision')):raise HTTPException(409,'来源已变化，请重新选择')
        if row['duplicate']:
            result.append({'name':row['name'],'duplicate':True});continue
        source=reference_service.get(row['project_id'],row['reference_id'])
        content=security.safe_object(row['sha256']).read_bytes()
        if projection.digest(content)!=row['sha256']:raise HTTPException(409,'来源指纹变化')
        f,new=parsers.register_file(pid,row['name'],content,'research','local_only')
        if not new:continue
        data={k:v for k,v in source['metadata'].items() if k in {'title','authors','year','doi','journal','language','category','publisher','pages','type','volume'}}
        data.update(metadata_source='跨项目复用，待核对',year=data.get('year') or None)
        book=reference_service.save(pid,data,f['id'])
        task=tasks.enqueue(pid,'parse',{'file_id':f['id']})
        result.append({'file_id':f['id'],'reference_id':book['id'],'task_id':task['id']})
    return {'files':result,'external_requests':False}


@db.atomic
def record_manifests(pid, exports):
    """Persist compact provenance only. Download bytes always require a fresh projection."""
    from . import knowledge_lineage as lineage
    identities=[]
    for manifest, pack_hash in exports:
        view = projection.snapshot(pid, manifest['parse_id'])
        if (projection.access_stamp(view) != manifest['access_stamp'] or
                (view['review'] or {}).get('revision') != manifest['review_revision'] or
                projection.digest(security.safe_object(manifest['source_hash']).read_bytes()) != manifest['source_hash']):
            raise HTTPException(409, '导出期间原件、核对记录或权限已变化')
        identity = projection.digest([pid, 'reading-pack', pack_hash])[:32]
        identities.append(identity)
        if db.one('SELECT id FROM knowledge_artifacts WHERE project_id=? AND id=?',(pid,identity)):
            continue
        folder = security.DATA/'exports'/'literature'/pid
        folder.mkdir(parents=True, exist_ok=True)
        path = folder/(identity+'.json')
        raw = projection.encoded({'manifest':manifest,'pack_hash':pack_hash})
        path.write_bytes(raw)
        checksum = projection.digest(raw)
        db.execute('INSERT INTO knowledge_artifacts VALUES(?,?,?,?,?,?,?,?,?)',
                   (identity,pid,None,'literature_manifest',checksum,str(path),raw.decode(),'ready',db.now()))
        lineage.add_dependencies(pid,'artifact',identity,checksum,[lineage.ref(pid,'file',manifest['file_id'])])
    return identities


def retrieve_manifest_pack(pid, identity):
    security.require_project(pid)
    row=db.one("SELECT * FROM knowledge_artifacts WHERE project_id=? AND id=? AND kind='literature_manifest' AND state='ready'",(pid,identity))
    if not row:
        raise HTTPException(404,'阅读包记录不存在或已失效')
    try:
        saved=db.loads(row['manifest_json'],{})
        manifest=saved['manifest']
        raw=projection.encoded(saved)
        if projection.digest(raw)!=row['content_hash']:
            raise ValueError('manifest checksum mismatch')
        data,current=projection.reading_pack(pid,manifest['parse_id'],manifest.get('contains_original') is True)
        if current!=manifest or projection.digest(data)!=saved['pack_hash']:
            raise HTTPException(409,'原件、权限或发布状态已变化，不能重取旧阅读包')
        return data,manifest
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(409,'阅读包记录无效，无法安全重建') from exc
