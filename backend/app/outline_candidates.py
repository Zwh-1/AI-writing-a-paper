"""Non-destructive outline and text-block import previews."""
from pathlib import Path
import re
from fastapi import APIRouter,HTTPException
from . import db,security,documents,outline_workspace as ow
router=APIRouter(prefix=ow.PREFIX)


def parse(file):
    ext=Path(file['name']).suffix.lower();path=security.safe_object(file['sha256']);entries=[];warnings=[];parents=[]
    def add(title,kind,text='',level=0):
        node={'id':db.uid(),'nodeId':db.uid(),'type':kind,'title':title,'text':text,'level':level}
        entries.append(node);return node
    if ext=='.docx':
        from docx import Document
        doc=Document(str(path))
        for p in doc.paragraphs:
            text=p.text.strip()
            if not text:continue
            match=re.search(r'(?:Heading|标题)\s*([1-6])',p.style.name if p.style else '',re.I)
            if match:
                level=int(match.group(1));node=add(text,'heading',level=level)
                while parents and parents[-1]['level']>=level:parents.pop()
                node['parent_source_id']=parents[-1]['id'] if parents else None;parents.append(node)
            else:add('', 'paragraph',text)
        for table in doc.tables:
            rows=[[cell.text.strip() for cell in row.cells] for row in table.rows]
            add('','table',rows)
        if doc.inline_shapes:warnings.append('Word 图片暂不导入预览，需在正文导入后手动重新关联资源。')
    elif ext in ('.md','.markdown','.txt'):
        text=path.read_text(encoding='utf-8-sig',errors='replace')
        for line in text.splitlines():
            match=re.match(r'^\s*(#{1,6})\s+(.+?)\s*#*\s*$',line)
            if match:
                level=len(match.group(1));node=add(match.group(2),'heading',level=level)
                while parents and parents[-1]['level']>=level:parents.pop()
                node['parent_source_id']=parents[-1]['id'] if parents else None;parents.append(node)
            elif line.strip():add('','paragraph',line.strip())
    elif ext=='.pdf':
        pages=db.rows('SELECT page_number,text FROM pages WHERE file_id=? ORDER BY page_number',(file['id'],))
        for page in pages:
            for line in page['text'].splitlines():
                line=line.strip()
                if not line:continue
                match=re.match(r'^(#{1,6})\s+(.+)|^(第[一二三四五六七八九十0-9]+章\s*.+)$',line)
                if match:
                    title=match.group(2) or match.group(3);level=len(match.group(1) or '#');node=add(title,'heading',level=level)
                    while parents and parents[-1]['level']>=level:parents.pop()
                    node['parent_source_id']=parents[-1]['id'] if parents else None;parents.append(node)
                else:add('','paragraph',line)
        warnings.append('PDF 标题识别属于启发式结果，请在预览逐项核对标题层级与页码。')
    else:raise HTTPException(422,'目录预览仅支持 DOCX、Markdown、TXT、PDF')
    if not entries:raise HTTPException(422,'文件中没有识别到标题或正文块')
    return entries,warnings


@router.post('/imports/preview')
@db.atomic
def import_preview(pid:str,body:dict):
    security.require_project(pid);f=db.one('SELECT * FROM files WHERE id=? AND project_id=?',(body.get('file_id'),pid))
    if not f or not f['active']:raise HTTPException(404,'导入资料不存在或已停用')
    if f['status']!='ready':raise HTTPException(409,'资料尚未解析完成')
    if f['role']!='draft':raise HTTPException(422,'请先将文件用途设为已有草稿，示例论文不能导入为本人正文')
    entries,warnings=parse(f);identity=db.uid();mode=body.get('mode','outline')
    if mode not in ('outline','body'):raise HTTPException(422,'导入模式须为 outline 或 body')
    payload={'file_id':f['id'],'file_version':f['sha256'],'mode':mode,'entries':entries,'warnings':warnings,'state':'preview'}
    db.execute('INSERT INTO outline_imports(id,project_id,payload,created_at) VALUES(?,?,?,?)',(identity,pid,db.dumps(payload),db.now()))
    return {'import_id':identity,**payload,'headings':[x for x in entries if x['type']=='heading'],'blocks':[x for x in entries if x['type']!='heading'],'requires_mapping':mode=='body','formal_writes':False}


@router.post('/imports/{import_id}/apply')
@db.atomic
def apply_import(pid:str,import_id:str,body:dict):
    from . import outline_checks
    r=db.one('SELECT * FROM outline_imports WHERE id=? AND project_id=?',(import_id,pid))
    if not r:raise HTTPException(404,'导入预览不存在')
    if r['applied_revision_id']:raise HTTPException(409,'该导入预览已应用，请新建预览后再操作')
    saved=db.loads(r['payload'],{});f=db.one('SELECT sha256,active FROM files WHERE id=? AND project_id=?',(saved['file_id'],pid))
    if not f or not f['active'] or f['sha256']!=saved['file_version']:raise HTTPException(409,'导入文件版本已变化，请重新预览')
    if saved.get('mode')=='body' and r['applied_revision_id']:raise HTTPException(409,'该正文导入预览已被使用，请重新预览')
    maps=body.get('node_targets',{});entries=saved['entries'];blocks=[x for x in entries if x['type']!='heading']
    nodes={n['id']:n for n in (ow.content(ow.linked(pid,'draft')) if ow.linked(pid,'draft') else outline_checks.discover(pid))['nodes']}
    if saved['mode']=='body':
        missing=[x['id'] for x in blocks if maps.get(x['id']) not in nodes]
        if missing:raise HTTPException(422,{'code':'OUTLINE_MIGRATION_INCOMPLETE','message':'每个导入正文块必须指定唯一目录目标','unassigned_node_ids':missing})
        imports=[{'import_id':import_id,'node_targets':{x['id']:maps[x['id']] for x in blocks},'source_file_id':saved['file_id']}]
        return {'import_id':import_id,'imports':imports,'block_count':len(blocks),'formal_writes':False}
    heading_map=body.get('heading_targets',{});created=[];source={x['id']:x for x in entries if x['type']=='heading'}
    for h in source.values():
        action=heading_map.get(h['id'])
        if not action:raise HTTPException(422,{'code':'OUTLINE_MIGRATION_INCOMPLETE','message':'每个导入标题须绑定、忽略或创建候选节点','source_node_id':h['id']})
        if action.get('operation')=='ignore':continue
        if action.get('operation')=='bind':
            if action.get('target_node_id') not in nodes:raise HTTPException(422,'标题目标节点不存在')
            created.append({'source_id':h['id'],'operation':'bind','target_node_id':action['target_node_id']})
        elif action.get('operation')=='create':
            parent=action.get('parent_node_id') or (next((x['target_node_id'] for x in created if x['source_id']==h.get('parent_source_id')),None))
            if not parent or parent not in nodes:raise HTTPException(422,'新目录节点必须指定已有父节点')
            n={'id':db.uid(),'parent_id':parent,'section_id':nodes[parent].get('section_id'),'binding_type':'planned_heading','title':h['title'],'purpose':action.get('purpose','待补充章节职责：'+h['title']),'heading_node_id':None,'heading_revision_id':None,'planned_words':0,'research_question_ids':[],'required_claims':[],'evidence_requirements':[],'planned_outputs':[],'scope_out':[],'dependencies':[],'owner_note':'来自目录导入预览'}
            created.append({'source_id':h['id'],'operation':'create','node':n});nodes[n['id']]=n
        else:raise HTTPException(422,'标题映射操作无效')
    return {'import_id':import_id,'mode':'outline','mapping':created,'warnings':saved['warnings'],'formal_writes':False,'next_step':'review_then_save_outline_draft'}


def import_blocks(pid,data,by,groups,blocks,rid):
    imports=[]
    for imp in data.get('imports',[]):
        row=db.one('SELECT * FROM outline_imports WHERE id=? AND project_id=?',(imp.get('import_id'),pid))
        if not row:raise HTTPException(404,'正文导入预览不存在')
        if row['applied_revision_id'] and row['applied_revision_id']!=rid:raise HTTPException(409,'该正文导入已应用到其他提纲版本')
        value=db.loads(row['payload'],{});file=db.one('SELECT sha256,active FROM files WHERE id=? AND project_id=?',(value['file_id'],pid))
        if not file or not file['active'] or file['sha256']!=value['file_version']:raise HTTPException(409,'导入文件版本已变化')
        entries={x['id']:x for x in value['entries']};mapping=imp.get('node_targets',{})
        block_ids={x['id'] for x in value['entries'] if x['type']!='heading'}
        if set(mapping)!=block_ids:raise HTTPException(422,'导入正文块映射不完整')
        for identity,target in mapping.items():
            if target not in by or by[target]['binding_type'] not in ('section_root','existing_heading','planned_heading'):raise HTTPException(422,'正文目标节点无效')
            src=entries[identity];typ=src['type']
            if typ=='paragraph':block={'type':'paragraph','attrs':{'nodeId':src['nodeId']},'content':[{'type':'text','text':src['text']}]}
            elif typ=='table':block={'type':'table','attrs':{'nodeId':src['nodeId']},'content':[{'type':'tableRow','content':[{'type':'tableCell','content':[{'type':'paragraph','attrs':{'nodeId':db.uid()},'content':[{'type':'text','text':cell}]}]} for cell in row]} for row in src['text']]}
            else:raise HTTPException(422,'导入正文块类型不支持 '+typ)
            block=documents.normalize({'type':'doc','content':[block]})['content'][0];groups[target].append(block)
        imports.append({'import_id':row['id'],'file_id':value['file_id'],'imported_blocks':len(block_ids),'state':'projected'})
        db.execute('UPDATE outline_imports SET applied_revision_id=? WHERE id=?',(rid,row['id']))
    return imports
