import re,io,csv,zipfile,posixpath
from pathlib import Path
from xml.etree import ElementTree as ET
from . import db
from .config import MAX_FILE,MAX_UNPACKED
from .security import put_blob,safe_object
NS={'a':'http://schemas.openxmlformats.org/drawingml/2006/main','p':'http://schemas.openxmlformats.org/presentationml/2006/main','r':'http://schemas.openxmlformats.org/officeDocument/2006/relationships'}
SUPPORTED={'.pptx','.pdf','.docx','.doc','.txt','.md','.csv','.xlsx','.bib','.ris','.json','.png','.jpg','.jpeg','.webp','.bmp'}
def tokens(text):
    text=text.lower()
    try:
        import jieba
        return ' '.join(w for w in jieba.cut(text) if w.strip())
    except ImportError:
        return ' '.join(re.findall(r'[a-z0-9_]+',text)+[s[i:i+2] for s in re.findall(r'[\u4e00-\u9fff]+',text) for i in range(max(1,len(s)-1))])
def relationships(z,path):
    rp=posixpath.join(posixpath.dirname(path),'_rels',posixpath.basename(path)+'.rels')
    if rp not in z.namelist(): return {}
    return {r.get('Id'):(posixpath.normpath(posixpath.join(posixpath.dirname(path),r.get('Target',''))) if not r.get('Target','').startswith('/') else r.get('Target').lstrip('/'),r.get('Type','')) for r in ET.fromstring(z.read(rp)) if r.get('TargetMode')!='External'}
def pptx_pages(data):
    """Follow presentation order, keep table cells and include inherited image assets."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names=set(z.namelist())
        if sum(i.file_size for i in z.infolist())>MAX_UNPACKED: raise ValueError('文档解压体积超过上限')
        root=ET.fromstring(z.read('ppt/presentation.xml'));rels=relationships(z,'ppt/presentation.xml')
        order=[rels[n.get('{'+NS['r']+'}id')][0] for n in root.findall('./p:sldIdLst/p:sldId',NS)]
        for number,path in enumerate(order,1):
            page=ET.fromstring(z.read(path));pr=relationships(z,path);parts=[];images=[];notes=[]
            # XML document order also preserves grouped shapes; tables retain row/cell boundaries.
            for node in page.iter():
                if node.tag=='{'+NS['p']+'}sp':
                    lines=[''.join(t.text or '' for t in p.findall('.//a:t',NS)) for p in (node.findall('./p:txBody/a:p',NS) or node.findall('.//a:p',NS))]
                    if any(line.strip() for line in lines):parts.append('\n'.join(lines).strip())
                elif node.tag=='{'+NS['a']+'}tbl':
                    rows=[]
                    for row in node.findall('./a:tr',NS):
                        cells=[' / '.join(''.join(t.text or '' for t in p.findall('.//a:t',NS)) for p in cell.findall('./a:txBody/a:p',NS)) for cell in row.findall('./a:tc',NS)]
                        rows.append(' | '.join(cells))
                    if rows:parts.append('\n'.join(rows))
            seen=set()
            def collect_images(part,depth=0):
                if part in seen or part not in names or depth>2:return
                seen.add(part);tree=ET.fromstring(z.read(part));rr=relationships(z,part)
                for blip in tree.findall('.//a:blip',NS):
                    rid=blip.get('{'+NS['r']+'}embed');link=rr.get(rid)
                    if not link or link[0] not in names:continue
                    target=link[0];sha=put_blob(z.read(target))
                    if any(x['sha256']==sha for x in images):continue
                    images.append({'sha256':sha,'extension':Path(target).suffix.lower(),'name':Path(target).name,'source_part':part,'asset_part':target,'inherited':part!=path})
                for target,typ in rr.values():
                    if typ.endswith(('/slideLayout','/slideMaster')):collect_images(target,depth+1)
            collect_images(path)
            for target,typ in pr.values():
                if typ.endswith('/notesSlide') and target in names:
                    n=ET.fromstring(z.read(target))
                    for shape in n.findall('.//p:sp',NS):
                        ph=shape.find('.//p:ph',NS)
                        if ph is not None and ph.get('type') in ('sldNum','dt','hdr','ftr','sldImg'): continue
                        notes.extend(''.join(t.text or '' for t in p.findall('.//a:t',NS)) for p in shape.findall('.//a:p',NS))
            from .rule_source_objects import graph as object_graph,blocks as object_blocks
            text='\n\n'.join(parts);note='\n'.join(notes);objects=object_graph(z,path,pr,text,note)
            yield {'number':number,'title':parts[0].split('\n')[0][:150] if parts else f'第 {number} 页','text':text,'images':images,'notes':note,'visual':bool(images),'object_graph':objects,'blocks':object_blocks(objects)}

def parse_pages(data,ext,csv_options=None):
    if ext=='.doc':
        from .word_conversion import convert_doc
        yield from parse_pages(convert_doc(data),'.docx')
        return
    if ext in ('.docx','.xlsx'):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist())>MAX_UNPACKED:raise ValueError('文档解压体积超过上限')
    if ext in {'.png','.jpg','.jpeg','.webp','.bmp'}:
        from .image_original import page
        yield page(data,ext)
    elif ext=='.pptx': yield from pptx_pages(data)
    elif ext=='.pdf':
        from .pdf_extraction import extract_pdf
        yield from extract_pdf(data,store_images=True)
    elif ext=='.docx':
        from .docx_structure import extract_docx
        page=extract_docx(data);images=[]
        from docx import Document
        document=Document(io.BytesIO(data))
        for rel in document.part.rels.values():
            if not rel.is_external and rel.reltype.endswith('/image'):
                image=rel.target_part;images.append({'sha256':put_blob(image.blob),'extension':Path(str(image.partname)).suffix.lower(),'name':Path(str(image.partname)).name,'source_part':'word/document.xml'})
        yield {**page,'title':'文档段落与表格（非固定页码）','images':images,'notes':'','visual':bool(images)}
    elif ext=='.xlsx':
        import openpyxl
        book=openpyxl.load_workbook(io.BytesIO(data),read_only=True,data_only=True)
        for n,s in enumerate(book.worksheets,1): yield {'number':n,'title':s.title,'text':'\n'.join(' | '.join('' if v is None else str(v) for v in r) for r in s.iter_rows(values_only=True)),'images':[],'notes':'','visual':False}
        book.close()
    else:
        text=None
        encodings=('utf-16','utf-8-sig','gb18030') if data.startswith((b'\xff\xfe',b'\xfe\xff')) or data[:200].count(b'\x00')>20 else ('utf-8-sig','gb18030','utf-16')
        for enc in encodings:
            try: text=data.decode(enc);break
            except UnicodeError: pass
        if text is None: raise ValueError('无法识别文本编码')
        if ext=='.csv':
            from .csv_reading import rows
            records,_=rows(data,csv_options)
            text='\n'.join(f'{i+1}: '+' | '.join(r) for i,r in enumerate(records))
        for n,start in enumerate(range(0,max(len(text),1),12000),1): yield {'number':n,'title':f'文本片段 {n}','text':text[start:start+12000],'images':[],'notes':'','visual':False}
@db.atomic
def register_file(pid,name,data,role='research',egress='selected_content'):
    ext=Path(name).suffix.lower()
    if ext not in SUPPORTED: raise ValueError(f'不支持 {ext}，请先转换')
    if not data or len(data)>MAX_FILE: raise ValueError('文件为空或超过120MB')
    if role not in ('rules','example','research','draft','data','supervisor') or egress not in ('local_only','selected_content','allowed'): raise ValueError('资料用途或权限无效')
    sha=put_blob(data);old=db.one('SELECT * FROM files WHERE project_id=? AND sha256=? AND role=?',(pid,sha,role))
    if old:
        # A repeated upload may tighten access; widening requires an explicit edit.
        rank={'local_only':0,'selected_content':1,'allowed':2}
        if rank[egress]<rank[old['egress']]:
            db.execute('UPDATE files SET egress=? WHERE id=?',(egress,old['id']))
            from .reference_knowledge import sync_document
            from .knowledge_lineage import access_changed
            from .documents import fact_changed
            sync_document(old['id']);access_changed(pid,old['id']);fact_changed(pid,old['id'])
            old=db.one('SELECT * FROM files WHERE id=?',(old['id'],))
        from .reference_knowledge import register_document
        register_document(old['id'])
        return old,False
    fid=db.uid();db.execute('INSERT INTO files(id,project_id,name,sha256,extension,size,role,egress,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(fid,pid,Path(name).name,sha,ext,len(data),role,egress,db.now()))
    from .reference_knowledge import register_document
    register_document(fid)
    return db.one('SELECT * FROM files WHERE id=?',(fid,)),True
def parse_file(fid,progress=lambda *a:None,repair=False,native_only=False):
    """Add missing extraction without deleting stable page/source identities."""
    from . import material_quality
    f=db.one('SELECT * FROM files WHERE id=?',(fid,))
    if not f:raise ValueError('文件不存在')
    from . import literature_library
    if literature_library.managed(f) and db.one('SELECT 1 FROM knowledge_heads WHERE file_id=?',(fid,)):
        if repair:
            candidate=literature_library.create_candidate(f['project_id'],fid)
            return {'file_id':fid,'candidate':candidate['parse']['id'],'external_requests':False}
        return {'file_id':fid,'pages':f['pages'],'cached':True,'quality':material_quality.summary(f)}
    if f['status']=='ready' and not repair and not material_quality.summary(f)['repair_needed']:
        return {'file_id':fid,'pages':f['pages'],'cached':True,'quality':material_quality.summary(f)}
    db.execute('UPDATE files SET status=?,error=NULL WHERE id=?',('parsing',fid))
    record=db.setting(material_quality.key(fid),{})
    record.pop('object_error',None)
    if record.get('sha256')!=f['sha256']:record={'sha256':f['sha256'],'page_states':{}}
    try:
        progress('提取原生文字、表格和备注',3)
        data=safe_object(f['sha256']).read_bytes()
        if f['extension']=='.csv':
            from .csv_reading import decode_csv,registered_options,remember_options
            _,selected=decode_csv(data,registered_options(f))
            parsed=list(parse_pages(data,f['extension'],selected))
            remember_options(f,selected)
        else:parsed=list(parse_pages(data,f['extension']))
        if not parsed:raise ValueError('未提取到任何页面，文件内容需要检查')
        with db.transaction() as c:
            superseded=db.setting('document_observation_supersessions',{})
            for p in parsed:
                old=c.execute('SELECT * FROM pages WHERE file_id=? AND page_number=?',(fid,p['number'])).fetchone()
                page_id=old['id'] if old else db.uid()
                raw=p['text']+('\n[备注]\n'+p['notes'] if p['notes'] else '')
                kind='example' if f['role']=='example' else 'rule_candidate' if f['role']=='rules' else 'commentary' if f['role'] in ('draft','supervisor') else 'evidence'
                replaced=[]
                if old:
                    # Append recovered native content; existing citations, OCR and manual transcripts survive.
                    old_native='\n'.join(r['text'] for r in c.execute("SELECT text FROM sources WHERE page_id=? AND method IN ('native','native_supplement')",(page_id,)).fetchall())
                    known=re.sub(r'\s+','',old['text']+'\n'+old['notes']+'\n'+old_native)
                    additional=[block for block in raw.split('\n\n') if block.strip() and re.sub(r'\s+','',block) not in known]
                    new_raw='\n\n'.join(additional)
                    displayed=old['text']+('\n[补充原生内容]\n'+new_raw if new_raw else '')
                    state=old['review_state']
                    notes=old['notes'] or ''
                    if p['notes'].strip() and p['notes'].strip() not in notes:notes+=('\n[解析备注]\n' if notes else '')+p['notes']
                    images=p['images']
                    previous_assets=db.loads(old['images'],[]) if old['images'] else []
                    known_shas={item.get('sha256') for item in images}
                    # Derived full-page renders survive a re-parse; the native extraction only knows embedded assets.
                    images=images+[item for item in previous_assets if item.get('rendered') and item.get('sha256') not in known_shas]
                    if images!=p['images']:p=dict(p,images=images,visual=True)
                    c.execute('UPDATE pages SET title=?,text=?,images=?,notes=?,has_visual=?,review_state=? WHERE id=?',(p['title'],displayed,db.dumps(p['images']),notes,int(p['visual']),state,page_id))
                    source_method='native_supplement'
                    if f['extension']=='.pdf' and old['review_state']!='unreviewed':
                        new_raw=''
                        c.execute('UPDATE pages SET text=?,review_state=? WHERE id=?',(old['text'],old['review_state'],page_id))
                    if f['extension']=='.pdf' and old['review_state']=='unreviewed':
                        candidates=[dict(row) for row in c.execute("SELECT * FROM sources WHERE page_id=? AND method IN ('native','native_supplement')",(page_id,)).fetchall() if row['id'] not in superseded]
                        if candidates and not any(row['verified'] for row in candidates):
                            ordered=sorted(candidates,key=lambda row:db.loads(row['locator'],{}).get('char_start',0))
                            assembled=''
                            for row in ordered:
                                start=db.loads(row['locator'],{}).get('char_start',0)
                                if start<=len(assembled):assembled+=row['text'][max(0,len(assembled)-start):]
                            if assembled!=raw:
                                replaced=candidates;new_raw=raw;source_method='native'
                                # Preserve user annotations after the old machine text.
                                if assembled and old['text'].startswith(assembled):displayed=raw+old['text'][len(assembled):]
                                else:displayed=old['text']+'\n[按版面重新提取的正文]\n'+raw
                                c.execute('UPDATE pages SET text=? WHERE id=?',(displayed,page_id))
                else:
                    c.execute('INSERT INTO pages(id,file_id,page_number,title,text,images,notes,has_visual) VALUES(?,?,?,?,?,?,?,?)',(page_id,fid,p['number'],p['title'],p['text'],db.dumps(p['images']),p['notes'],int(p['visual'])))
                    new_raw=raw;source_method='native'
                replacement_ids=[]
                for start in range(0,len(new_raw),800):
                    fragment=new_raw[start:start+1000]
                    if not fragment.strip():continue
                    sid=db.uid();c.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,fid,page_id,db.dumps({'kind':f['extension'][1:],'page':p['number'],'char_start':start,'parser_version':material_quality.PARSER_VERSION}),fragment,fragment.strip(),kind,source_method,0))
                    c.execute('INSERT INTO source_fts VALUES(?,?)',(sid,tokens(fragment)))
                    replacement_ids.append(sid)
                if replaced:
                    if not replacement_ids:
                        sid=db.uid();c.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(sid,fid,page_id,db.dumps({'kind':'pdf','page':p['number'],'projection_kind':'pdf_body'}),'','',kind,'native',0));replacement_ids.append(sid)
                    for row in replaced:superseded[row['id']]={'replacement_source_id':replacement_ids[0],'reason':'pdf_layout_reparse'}
                previous=record['page_states'].get(page_id,{})
                previous.update({'native_chars':len(raw),'asset_count':len(p['images']),'ocr_state':'not_needed' if not p['visual'] or p.get('ocr_required') is False else ('pending' if previous.get('ocr_state')=='not_needed' else previous.get('ocr_state','pending')),'errors':[],
                                 'warnings':p.get('warnings',[]),'visual_regions':p.get('visual_regions',[]),'parser_contract':p.get('parser_contract'),'native_issues':p.get('issues',[]),'excluded_marginalia':p.get('excluded_marginalia',[])})
                record['page_states'][page_id]=previous
            c.execute('UPDATE files SET pages=? WHERE id=?',(len(parsed),fid))
            db.set_setting('document_observation_supersessions',superseded)
        record['native_version']=material_quality.PARSER_VERSION
        material_quality.save(fid,record)
        structure_errors={}
        # Complex objects are opt-in by presence and are read without activation.
        if f['extension']=='.pptx':
            from .ppt_objects import extract
            with zipfile.ZipFile(safe_object(f['sha256'])) as z:
                complex_objects=any(name.startswith(('ppt/charts/','ppt/diagrams/','ppt/embeddings/')) for name in z.namelist())
            if complex_objects:
                progress('提取图表、SmartArt和嵌入表格',12)
                try:
                    extracted=extract(f)
                    for obj in extracted['objects']:
                        if obj['kind']=='embedded_object' and 'sheets' not in obj and 'document_blocks' not in obj:
                            structure_errors.setdefault(obj['page'],[]).append('嵌入对象仅登记原件，尚未解析其内部内容：'+obj['source_part'])
                except InterruptedError:raise
                except Exception as error:record['object_error']=str(error)[:300]
        from .local_ocr import page_ocr,capabilities
        visual=db.rows('SELECT * FROM pages WHERE file_id=? AND has_visual=1 ORDER BY page_number',(fid,))
        available=capabilities()['available'] if visual and not native_only else True
        pending_ocr=[]
        for page in ([] if native_only else visual):
            state=record['page_states'][page['id']]
            if page['review_state']=='not_applicable':state['ocr_state']='excluded'
            elif page['review_state']=='reviewed':state['ocr_state']='reviewed'
            elif state.get('ocr_state')=='not_needed':continue
            elif not available:state.update({'ocr_state':'unavailable','errors':['本机OCR引擎或所需语言不可用，请安装语言包后重试或人工转录']})
            else:pending_ocr.append(page)
        from .task_transitions import active_owner
        owner=active_owner();ocr_task=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],)) if owner and owner['project_id']==f['project_id'] else None
        completed_ocr=[]
        def ocr_done(identity,result):
            completed_ocr.append(identity)
            diagnostic=result.get('diagnostic',{})
            diagnostic['warnings']=list(dict.fromkeys(record['page_states'][identity].get('warnings',[])+diagnostic.get('warnings',[])))
            record['page_states'][identity].update(diagnostic)
            material_quality.save(fid,record)
            progress(f'本地图片识别 {len(completed_ocr)}/{len(pending_ocr)}',15+int(80*len(completed_ocr)/max(1,len(pending_ocr))))
        from .local_ocr import run_batch
        if pending_ocr:run_batch(ocr_task,pending_ocr,on_result=ocr_done,scope='parse-ocr:'+fid)
        if f['extension']=='.pdf' and not native_only:
            from .local_ocr import clean_pdf_ocr_margins
            clean_pdf_ocr_margins(fid)
        for p in parsed:
            page=db.one('SELECT id FROM pages WHERE file_id=? AND page_number=?',(fid,p['number']))
            if page:
                state=record['page_states'][page['id']]
                state.setdefault('warnings',[])
                if p.get('native_error'):state['warnings'].append(p['native_error'])
                state.setdefault('errors',[]).extend(structure_errors.get(p['number'],[]))
        if record.get('object_error') and record['page_states']:

            next(iter(record['page_states'].values())).setdefault('errors',[]).append(record['object_error'])
        db.execute('UPDATE files SET status=?,error=NULL WHERE id=?',('ready',fid))
        from .reference_knowledge import sync_document
        sync_document(fid)
        material_quality.save(fid,record)
        quality=material_quality.summary(db.one('SELECT * FROM files WHERE id=?',(fid,)))
        progress('解析完成，图片候选仍需人工核对' if quality['state']=='extracted' else '解析结束，仍有缺项需要处理',98)
        return {'file_id':fid,'pages':len(parsed),'quality':quality,'external_requests':False}
    except InterruptedError:
        db.execute('UPDATE files SET status=? WHERE id=?',('ready' if db.one('SELECT id FROM pages WHERE file_id=?',(fid,)) else 'queued',fid))
        material_quality.save(fid,record)
        raise
    except Exception as e:
        from .provider import ProviderError
        from .summary_billing import BudgetExceeded
        retained=bool(isinstance(e,(ProviderError,BudgetExceeded)) and db.one('SELECT id FROM pages WHERE file_id=?',(fid,)))
        if retained:
            for state in record.get('page_states',{}).values():
                if state.get('ocr_state') not in ('complete','no_text','not_needed','reviewed','excluded'):
                    state.update(ocr_state='partial',errors=list(dict.fromkeys([*state.get('errors',[]),'补充识别尚未完成：'+str(e)[:400]])))
            material_quality.save(fid,record)
        db.execute('UPDATE files SET status=?,error=? WHERE id=?',('ready' if retained else 'failed',str(e)[:1000],fid));raise

def keyword_search(pid,query,kind='research',limit=12,remote=False,knowledge=False,file_ids=None,_raw=False,_include_tokens=False,_rule_sources_only=False,_guidance_sources_only=False,include_inactive=False,_source_spec=None,_include_titles=False):
    from .search_query import validate, file_scope, expanded_terms, KINDS
    from fastapi import HTTPException
    query=validate(query,limit)
    if not isinstance(kind,str) or kind not in KINDS:raise HTTPException(422,'检索范围无效')
    if type(include_inactive) is not bool:raise HTTPException(422,'包含停用资料须为布尔值')
    file_ids=file_scope(pid,file_ids)
    if file_ids==[]:return []
    if kind in {'rules','guidance'} and not _raw:
        from .rule_source_search import search as source_search
        return source_search(pid,query,limit,remote,rules_only=kind=='rules',file_ids=file_ids)
    from .document_observations import current_source_sql
    terms=expanded_terms(pid,query)
    if not terms: return []
    match=' OR '.join('"'+t.replace('"','')+'"' for t in terms);limit=min(max(int(limit),1),100)
    role="s.kind='evidence'" if kind=='research' and not knowledge else ("s.kind IN ('example','counterexample')" if kind=='example' else '1=1')
    if _rule_sources_only:role="f.role='rules'"
    elif _guidance_sources_only:
        role="(f.role IN ('rules','example') OR EXISTS (SELECT 1 FROM file_usage_additions fu WHERE fu.file_id=f.id AND fu.usage IN ('example','writing_guidance','grading')))"
        from .writing_isolation import enabled as independent_writing
        if independent_writing(project_id=pid):role+=" AND f.role!='draft'"
    permission="AND f.egress!='local_only' AND NOT EXISTS (WITH RECURSIVE origin(id) AS (SELECT parent_file_id FROM file_derivations WHERE child_file_id=f.id UNION SELECT d.parent_file_id FROM file_derivations d JOIN origin o ON d.child_file_id=o.id) SELECT 1 FROM origin o JOIN files p ON p.id=o.id WHERE p.egress='local_only' OR p.active=0 OR p.project_id!=f.project_id)" if remote else ''
    scope=__import__('app.reference_knowledge',fromlist=['scope_sql']).scope_sql() if knowledge else ''
    file_filter=' AND f.id IN (SELECT value FROM json_each(?))' if file_ids is not None else ''
    active_filter='1=1' if include_inactive else 'f.active=1'
    from .search_ranking import rank,title_match
    pool=min(1000,max(80,limit*8));per_file=max(3,limit)
    joins='FROM source_fts JOIN sources s ON s.id=source_fts.source_id JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id'
    filters=f"f.project_id=? AND {active_filter} AND (p.review_state IS NULL OR p.review_state!='not_applicable') AND {current_source_sql()} AND {role} {permission} {scope} {file_filter}"
    args=(pid,*([db.dumps(file_ids)] if file_ids is not None else []))
    extra=[];extra_args=[]
    if _source_spec:
        if _source_spec.get('boolean_ast'):
            from .rule_query import sql_predicate
            clause,values=sql_predicate(_source_spec['boolean_ast']);extra.append(clause);extra_args.extend(values)
        for phrase in _source_spec.get('phrases',[]):
            extra.append('_literal_contains(s.text,?)=1');extra_args.append(phrase)
        if _source_spec.get('filetypes'):
            extra.append("lower(ltrim(f.extension,'.')) IN (SELECT value FROM json_each(?))")
            extra_args.append(db.dumps([x.lower() for x in _source_spec['filetypes']]))
        if _source_spec.get('sites'):
            extra.append('('+' OR '.join('_literal_contains(s.text,?)=1' for _ in _source_spec['sites'])+')')
            extra_args.extend(_source_spec['sites'])
    from .document_observations import original_search_scope
    original_filter,original_args=original_search_scope(pid)
    extra.append(original_filter);extra_args.extend(original_args)
    if extra:filters+=' AND '+' AND '.join('('+clause+')' for clause in extra);args=(*args,*extra_args)
    indexed_tokens=',source_fts.tokens AS indexed_tokens' if _include_tokens else ''
    token_column='c.indexed_tokens,' if _include_tokens else ''
    # Compute FTS scores in their MATCH context, then diversify document keys
    # before loading bodies. One large document cannot exhaust the whole pool.
    sql=f"""WITH ranked AS MATERIALIZED (
        SELECT s.id,f.id AS file_id,bm25(source_fts) AS rank {indexed_tokens} {joins}
        WHERE source_fts MATCH ? AND {filters}), numbered AS (
        SELECT *,row_number() OVER (PARTITION BY file_id ORDER BY rank,id) AS position FROM ranked),
        chosen AS (SELECT * FROM numbered WHERE position<=? ORDER BY position,rank,id LIMIT ?)
        SELECT {token_column}s.*,f.name,f.role,f.egress,f.extension,p.page_number,p.title AS page_title,p.review_state,c.rank
        FROM chosen c JOIN sources s ON s.id=c.id JOIN files f ON f.id=s.file_id
        LEFT JOIN pages p ON p.id=s.page_id ORDER BY c.rank,s.id"""
    results=db.rows(sql,(match,*args,per_file,pool))
    if not _raw or _include_titles:
        titles=db.rows('SELECT id,name FROM files WHERE project_id=?'+(' AND active=1' if not include_inactive else ''),(pid,))
        ids=[row['id'] for row in titles if (file_ids is None or row['id'] in file_ids) and title_match(row['name'],query)]
        if ids:
            sql=f"""WITH matches AS (SELECT s.id,f.id AS file_id,row_number() OVER (
                PARTITION BY f.id ORDER BY p.page_number,s.id) AS position
                FROM sources s JOIN files f ON f.id=s.file_id LEFT JOIN pages p ON p.id=s.page_id
                WHERE {filters} AND f.id IN (SELECT value FROM json_each(?)))
                SELECT s.*,f.name,f.role,f.egress,f.extension,p.page_number,p.title AS page_title,p.review_state,0.0 AS rank
                FROM matches m JOIN sources s ON s.id=m.id JOIN files f ON f.id=s.file_id
                LEFT JOIN pages p ON p.id=s.page_id WHERE m.position<=3 ORDER BY f.name,p.page_number,s.id"""
            title_hits=db.rows(sql,(*args,db.dumps(ids)))
            known={row['id'] for row in results}
            for row in results:
                if row['file_id'] in ids:row['match_details']={'channels':['original_text','document_title']}
            results.extend({**row,'match_details':{'channels':['document_title']}} for row in title_hits if row['id'] not in known)
    return rank(results,query,limit,diversify=not _raw)


def search(pid,query,kind='research',limit=12,remote=False,*,file_ids=None,include_inactive=False):
    from . import retrieval
    from .search_query import validate, file_scope, KINDS
    from fastapi import HTTPException
    from .security import require_project
    require_project(pid)
    query=validate(query,limit)
    if not isinstance(kind,str) or kind not in KINDS:raise HTTPException(422,'检索范围无效')
    if type(include_inactive) is not bool:raise HTTPException(422,'包含停用资料须为布尔值')
    file_ids=file_scope(pid,file_ids)
    if file_ids==[]:return []
    from .search_query import excerpt
    def previews(items):return [{**hit,'preview_text':excerpt(hit['text'],query,320)} for hit in items]
    options={'file_ids':file_ids} if file_ids is not None else {}
    if kind=='research':
        from .knowledge_service import search as knowledge_search
        from .literature_library import enabled as literature_enabled
        if not include_inactive or literature_enabled(pid):
            # Managed literature must never fall back to raw source FTS, even
            # through the legacy include-inactive search option.
            return previews(knowledge_search(pid,query,min(limit,30),remote,include_units=False,**options)['items'])
    if kind in {'rules','guidance'}:
        return previews(keyword_search(pid,query,kind,limit,remote,**options))
    if retrieval.config(pid)['enabled'] and not include_inactive:
        try:return previews(retrieval.hybrid(pid,query,kind,limit,remote,**options)['items'])
        except (ValueError,RuntimeError,ImportError):pass
    return previews(keyword_search(pid,query,kind,limit,remote,include_inactive=include_inactive,**options))
