"""Thesis visuals: validated source, local preview, immutable assets and AI candidates."""
import base64
import copy
import io
import math
import re
import hashlib
import json
from .visual_generation import is_raster
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from . import db, documents, provider, security, tasks
from .paper_tables import table_document, table_node
from .paper_visual_render import render_diagram

router = APIRouter()
KINDS = {'flowchart':'流程图','use_case':'用例图','er':'ER 图','three_line_table':'三线表'}
TEMPLATES = {
    'flowchart': {'kind':'flowchart','title':'成绩录入流程','nodes':[
        {'id':'start','label':'开始','shape':'start'},
        {'id':'input','label':'用户提交学生与课程成绩','shape':'process'},
        {'id':'check','label':'后端校验成绩是否有效','shape':'decision'},
        {'id':'save','label':'后端保存成绩','shape':'process'},
        {'id':'fix','label':'提示错误并由用户修正','shape':'process'},
        {'id':'end','label':'向用户返回处理结果','shape':'end'}
    ],'edges':[
        {'source':'start','target':'input'}, {'source':'input','target':'check'},
        {'source':'check','target':'save','label':'是'}, {'source':'check','target':'fix','label':'否'},
        {'source':'fix','target':'input'}, {'source':'save','target':'end'}]},
    'use_case': {'kind':'use_case','title':'学生成绩管理系统','nodes':[
        {'id':'admin','label':'管理员','shape':'actor'},
        {'id':'student','label':'学生管理','shape':'use_case'},
        {'id':'teacher','label':'教师管理','shape':'use_case'},
        {'id':'course','label':'课程管理','shape':'use_case'},
        {'id':'score','label':'成绩管理','shape':'use_case'},
        {'id':'check','label':'成绩校验','shape':'use_case'},
        {'id':'export','label':'成绩导出','shape':'use_case'}
    ],'edges':[
        {'source':'admin','target':'student','relation':'association'},
        {'source':'admin','target':'teacher','relation':'association'},
        {'source':'admin','target':'course','relation':'association'},
        {'source':'admin','target':'score','relation':'association'},
        {'source':'score','target':'check','relation':'include'},
        {'source':'export','target':'score','relation':'extend'}]},
    'er': {'kind':'er','title':'学生课程成绩关系','entities':[
        {'id':'student','label':'学生','fields':[{'name':'student_id','data_type':'int','key':'PK'},{'name':'name','data_type':'varchar(50)'}]},
        {'id':'score','label':'成绩','fields':[{'name':'score_id','data_type':'int','key':'PK'},{'name':'student_id','data_type':'int','key':'FK'},{'name':'course_id','data_type':'int','key':'FK'},{'name':'score','data_type':'decimal'}]},
        {'id':'course','label':'课程','fields':[{'name':'course_id','data_type':'int','key':'PK'},{'name':'title','data_type':'varchar(100)'}]}
    ],'edges':[
        {'source':'student','target':'score','label':'取得','source_cardinality':'1','target_cardinality':'N'},
        {'source':'course','target':'score','label':'对应','source_cardinality':'1','target_cardinality':'N'}]},
    'three_line_table': {'kind':'three_line_table','title':'学生信息表字段说明','headers':['字段名','数据类型','约束','说明'],'rows':[
        ['student_id','int','主键','学生编号'],['name','varchar(50)','非空','学生姓名'],['class_id','int','外键','所属班级']
    ],'note':''}
}
from .additional_visuals import LABELS as EXTRA_KINDS,TEMPLATES as EXTRA_TEMPLATES
KINDS.update(EXTRA_KINDS);TEMPLATES.update(EXTRA_TEMPLATES)


def _text(value, name, maximum=100, empty=False):
    if not isinstance(value,str) or (not empty and not value.strip()) or len(value)>maximum:
        raise ValueError(f'{name}须为{1 if not empty else 0}–{maximum}字的文字')
    if any((ord(c)<32 and c not in '\n\t') or 0xD800<=ord(c)<=0xDFFF or ord(c) in (0xFFFE,0xFFFF) for c in value):
        raise ValueError(name+'含有不支持的控制字符')
    return value.strip()


def _identifier(value):
    if not isinstance(value,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,50}',value):
        raise ValueError('节点 id 须为1–50位英文字母、数字、下划线或短横线')
    return value


def validate_spec(raw):
    if not isinstance(raw,dict) or len(db.dumps(raw).encode('utf-8',errors='surrogatepass'))>200_000:
        raise ValueError('图表代码须为不超过200KB的 JSON 对象')
    kind = raw.get('kind')
    if not isinstance(kind,str) or kind not in KINDS:
        raise ValueError('请选择支持的论文图表类型')
    if kind in EXTRA_KINDS:
        from .additional_visuals import validate
        return validate(raw,_text,_identifier)
    spec = {'kind':kind,'title':_text(raw.get('title'),'图表标题',100)}
    if kind == 'three_line_table':
        headers, rows = raw.get('headers'), raw.get('rows')
        if not isinstance(headers,list) or not 1<=len(headers)<=10:
            raise ValueError('三线表须有1–10列')
        spec['headers'] = [_text(x,'表头',100) for x in headers]
        if len(set(spec['headers']))!=len(headers):raise ValueError('表头名称不能重复，请明确区分列的含义和单位')
        if not isinstance(rows,list) or not 1<=len(rows)<=100:
            raise ValueError('三线表须有1–100行数据')
        spec['rows'] = []
        for index,row in enumerate(rows):
            if not isinstance(row,list) or len(row)!=len(headers):
                raise ValueError(f'第{index+1}行列数与表头不一致')
            values = []
            for value in row:
                if value is None:
                    value = ''
                if isinstance(value,bool) or not isinstance(value,(str,int,float)) or isinstance(value,float) and not math.isfinite(value):
                    raise ValueError('单元格只接受文字和有限数值')
                values.append(_text(str(value),'单元格',1000,True))
            spec['rows'].append(values)
        spec['note'] = _text(raw.get('note',''),'表注',1500,True)
        return spec
    key = 'entities' if kind == 'er' else 'nodes'
    nodes = raw.get(key)
    limit = 9 if kind == 'er' else 16 if kind == 'use_case' else 20
    if not isinstance(nodes,list) or not 1<=len(nodes)<=limit or any(not isinstance(x,dict) for x in nodes):
        raise ValueError(f'{KINDS[kind]}须有1–{limit}个节点')
    spec[key] = []
    identities = set()
    for node in nodes:
        identity = _identifier(node.get('id'))
        if identity in identities:
            raise ValueError('节点 id 重复：'+identity)
        identities.add(identity)
        item = {'id':identity,'label':_text(node.get('label'),'节点名称',80)}
        if kind == 'er':
            fields = node.get('fields')
            if not isinstance(fields,list) or not 1<=len(fields)<=20 or any(not isinstance(x,dict) for x in fields):
                raise ValueError('每个实体须有1–20个字段')
            item['fields'] = []
            field_names=set()
            for field in fields:
                field_key = field.get('key','')
                if field_key not in ('','PK','FK','PK/FK'):
                    raise ValueError('字段约束使用 PK、FK 或 PK/FK')
                field_name=_text(field.get('name'),'字段名',60)
                if field_name in field_names:raise ValueError('实体中存在重复字段名：'+field_name)
                field_names.add(field_name)
                item['fields'].append({'name':field_name,'data_type':_text(field.get('data_type',''),'数据类型',40,True),'key':field_key})
        else:
            shape = node.get('shape','use_case' if kind == 'use_case' else 'process')
            if not isinstance(shape,str) or shape not in ({'actor','use_case'} if kind == 'use_case' else {'process','decision','start','end'}):
                raise ValueError('不支持的节点形状：'+str(shape))
            item['shape'] = shape
        if kind=='flowchart' and node.get('location') is not None:
            if node['location'] not in ('user','off_chain','on_chain','external'):raise ValueError('流程节点位置标注无效')
            item['location']=node['location']
        spec[key].append(item)
    if kind == 'use_case':
        actor_count = sum(n['shape']=='actor' for n in spec[key])
        if not 1<=actor_count<=4 or not 1<=len(nodes)-actor_count<=12:
            raise ValueError('用例图须有1–4个参与者和1–12个用例')
    edges = raw.get('edges',[])
    if not isinstance(edges,list) or len(edges)>40 or any(not isinstance(x,dict) for x in edges):
        raise ValueError('关系须为不超过40项的数组')
    spec['edges'] = []
    seen_edges = set()
    actor_ids = {n['id'] for n in spec[key] if n.get('shape')=='actor'}
    for edge in edges:
        source, target = edge.get('source'), edge.get('target')
        if not isinstance(source,str) or not isinstance(target,str) or source not in identities or target not in identities or source==target and kind=='use_case':
            raise ValueError('关系须指向两个不同的现有节点')
        item = {'source':source,'target':target,'label':_text(edge.get('label',''),'关系文字',60,True)}
        if kind == 'use_case':
            relation = edge.get('relation','association')
            if relation not in ('association','include','extend'):
                raise ValueError('用例关系使用 association、include 或 extend')
            if relation != 'association' and ({source,target} & actor_ids):
                raise ValueError('include / extend 只能连接用例；参与者使用 association')
            if source in actor_ids and target in actor_ids:
                raise ValueError('关联须连接参与者与用例，或两个用例')
            if relation == 'association' and source not in actor_ids and target not in actor_ids:
                raise ValueError('association 须连接参与者与用例；两个用例请使用 include 或 extend')
            item['relation'] = relation
        elif kind == 'er':
            for field,default in (('source_cardinality','1'),('target_cardinality','N')):
                value = edge.get(field,default)
                value={'*':'N','0..*':'0..N','1..*':'1..N'}.get(value,value) if isinstance(value,str) else value
                if value not in ('1','N','0..1','0..N','1..N'):
                    raise ValueError('基数使用 1、N、0..1、0..N 或 1..N')
                item[field] = value
        identity = db.dumps(item)
        if kind=='use_case' and item['relation']=='association':
            identity = db.dumps({**item,'source':min(source,target),'target':max(source,target)})
        if identity in seen_edges:
            raise ValueError('存在完全重复的连线，请删除重复关系')
        seen_edges.add(identity)
        spec['edges'].append(item)
    if kind=='er' and not spec['edges']:raise ValueError('ER 图必须包含实体之间的关系，不能只有实体与属性')
    return spec


def visual_asset(pid, aid, version_id=None):
    if not isinstance(aid,str):
        raise ValueError('图表标识须为文字')
    if version_id is not None and (not isinstance(version_id,str) or not version_id):
        raise ValueError('固定图表版本标识无效')
    item = db.one('SELECT * FROM artifacts WHERE id=? AND project_id=?',(aid,pid))
    if not item:
        raise HTTPException(404,'图表不属于当前项目')
    if version_id:
        from .asset_service import version
        frozen = version(pid,aid,version_id)
        item = {**item,**{key:frozen[key] for key in ('sha256','metadata','name','kind')}}
    item['metadata'] = db.loads(item['metadata'],{})
    if item['metadata'].get('generator') not in ('paper-visuals-v1','paper-image-v1'):
        raise HTTPException(422,'该产物没有可编辑的图表源代码')
    spec=item['metadata'].get('spec')
    if not isinstance(spec,dict) or not isinstance(spec.get('kind'),str) or spec['kind'] not in KINDS:
        raise HTTPException(422,'该产物的图表源代码已损坏，请重新导入有效 JSON')
    return item


def _revision(pid, rid):
    row = db.one('SELECT r.* FROM revisions r JOIN sections s ON s.id=r.section_id WHERE r.id=? AND s.project_id=?',(rid,pid))
    if not row:
        raise HTTPException(404,'图表来源正文不属于当前项目')
    return row


def source_context(pid, value=None):
    if value is None:value={}
    if not isinstance(value,dict):raise ValueError('图表来源上下文须为对象')
    identities=value.get('revision_ids',[])
    if not isinstance(identities,list) or len(identities)>20 or any(not isinstance(rid,str) for rid in identities):
        raise ValueError('图表来源正文版本须为不超过20项的编号数组')
    aid=value.get('source_artifact_id')
    if aid is not None and (not isinstance(aid,str) or not aid):raise ValueError('来源图表标识无效')
    version_id=value.get('source_asset_version_id')
    if version_id is not None and (not isinstance(version_id,str) or not version_id):raise ValueError('固定图表版本标识无效')
    if version_id and not aid:raise ValueError('固定图表版本须关联来源图表')
    if aid:identities=[*identities,*visual_asset(pid,aid,version_id)['metadata'].get('source_revision_ids',[])]
    identities=list(dict.fromkeys(identities))
    if len(identities)>20:raise ValueError('图表来源过多，请按章节拆分')
    sources=[]
    for rid in identities:
        revision=_revision(pid,rid)
        section=security.require_section(revision['section_id'])
        sources.append({'revision_id':rid,'section_id':section['id'],'title':section['title'],
                        'current':section['current_revision_id']==rid})
    result={'revision_ids':identities,'source_artifact_id':aid,'sources':sources}
    if version_id:result['source_asset_version_id']=version_id
    return result


def check_context(pid, context):
    context=source_context(pid,context)
    from .writing_agent.provenance import revision_permissions
    for rid in context.get('revision_ids',[]):
        revision_permissions(pid,rid)
    aid = context.get('source_artifact_id')
    if aid:
        item = visual_asset(pid,aid)
        if item['metadata'].get('egress','local_only') == 'local_only':
            raise HTTPException(403,'该图表设为仅本机使用，不能发送模型')
        from .resource_refs import validate
        validate(pid,item['metadata'].get('source_refs',[]),True)
        if context.get('source_asset_version_id'):
            selected=visual_asset(pid,aid,context['source_asset_version_id'])
            if selected['metadata'].get('egress','local_only') == 'local_only':
                raise HTTPException(403,'所选历史图表版本仅限本机使用，不能发送模型')
            validate(pid,selected['metadata'].get('source_refs',[]),True)
        for rid in item['metadata'].get('source_revision_ids',[]):
            revision_permissions(pid,rid)


@router.get('/paper-visuals/templates')
def templates():
    return {'templates':copy.deepcopy(TEMPLATES),'labels':KINDS}


@router.post('/projects/{pid}/paper-visuals/preview')
def preview(pid, body:dict):
    security.require_project(pid)
    spec = validate_spec(body.get('spec'))
    if spec['kind'] == 'three_line_table':
        return {'spec':spec,'node':table_node(spec),'renderer_version':8}
    data, size = render_diagram(spec)
    return {'spec':spec,'image':'data:image/png;base64,'+base64.b64encode(data).decode(),'width':size[0],'height':size[1],
            'render_hash':hashlib.sha256(data).hexdigest(),'renderer_version':8}


@router.post('/projects/{pid}/paper-visuals/explanation-draft')
def explanation_draft(pid,body:dict):
    security.require_project(pid);spec=validate_spec(body.get('spec'))
    if spec['kind']=='three_line_table':raise ValueError('表格说明请写入正文分析，表注仅在适用规则明确要求时填写')
    nodes=spec.get('nodes',spec.get('entities',spec.get('classes',spec.get('participants',[]))))
    if spec['kind']=='architecture':nodes=[n for layer in spec['layers'] for n in layer['components']]
    names={n['id']:n['label'] for n in nodes}
    edges=spec.get('edges',spec.get('messages',[]))
    labels='、'.join(names.values())
    relations='；'.join(names[e['source']]+'→'+names[e['target']]+('（'+e['label']+'）' if e.get('label') else '') for e in edges)
    details=[]
    if spec['kind']=='architecture':details=[layer['label']+'包括'+'、'.join(n['label'] for n in layer['components']) for layer in spec['layers']]
    elif spec['kind']=='er':details=[n['label']+'实体包含'+ '、'.join(f['name']+('（'+f.get('key','')+' '+f.get('data_type','')+'）' if f.get('key') or f.get('data_type') else '') for f in n['fields']) for n in nodes]
    elif spec['kind']=='class_diagram':details=[n['label']+'类的属性为'+('、'.join(n['attributes']) or '无已列属性')+'，操作为'+('、'.join(n['operations']) or '无已列操作') for n in nodes]
    elif spec['kind']=='data_flow':details=[e['label']+'的处理步骤为'+(e.get('processing') or '【待补处理步骤】') for e in edges]
    text='本图展示'+spec['title']+'的设计结构。图中包含'+labels+'。'+('；'.join(details)+'。' if details else '')+('各元素之间的关系或交互为：'+relations+'。' if relations else '')
    if len(text)>6000:raise ValueError('结构较多，图后说明草稿超过6000字，请拆分图或自行精炼说明')
    return {'explanation':text,'method':'deterministic_spec','needs_review':True,'statement':'仅对给定结构作文字展开，需核对元素含义和项目实际设计；不证明功能已经实现。'}


@router.post('/projects/{pid}/paper-visuals/data-flow-table')
def data_flow_table(pid,body:dict):
    security.require_project(pid)
    from .additional_visuals import flow_table
    return {'spec':flow_table(validate_spec(body.get('spec')))}


@router.post('/projects/{pid}/paper-visuals')
def create_visual(pid, body:dict):
    from .visual_generation import create
    return create(pid,body)


def _store_visual(pid, body:dict):
    security.require_project(pid)
    spec = validate_spec(body.get('spec'))
    context = source_context(pid,body.get('source_context'))
    revision_ids = context['revision_ids'][:]
    parent = body.get('parent_artifact_id') or context.get('source_artifact_id')
    parent_version = body.get('parent_asset_version_id') or context.get('source_asset_version_id')
    if parent:
        original = visual_asset(pid,parent,parent_version)
        revision_ids += original['metadata'].get('source_revision_ids',[])
    request_id=body.get('request_id')
    if request_id is not None and (not isinstance(request_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',request_id)):
        raise ValueError('保存请求标识无效')
    from .figure_standards import metadata as figure_metadata,PROTECTED
    annotations=figure_metadata(pid,body)
    from .visual_delivery import specification
    delivery=specification(body.get('delivery_spec'))
    if spec['kind']!='three_line_table' and annotations['figure_purpose'] in PROTECTED:raise HTTPException(422,'真实结果与截图请上传实际产物，不用结构示意图替代')
    inputs={'spec':spec,'revision_ids':sorted(set(revision_ids)),'parent':parent,'annotations':annotations,'delivery_spec':delivery}
    if parent_version:inputs['parent_asset_version_id']=parent_version
    fingerprint=hashlib.sha256(db.dumps(inputs).encode()).hexdigest()
    def prior():
        if not request_id:return None
        found=db.one("SELECT * FROM artifacts WHERE project_id=? AND json_extract(metadata,'$.visual_request_id')=?",(pid,request_id))
        if found:
            meta=db.loads(found['metadata'],{})
            if meta.get('input_hash')!=fingerprint:raise HTTPException(409,'同一保存请求不能对应不同图表内容')
            return _asset_result({**found,'metadata':meta})
    existing=prior()
    if existing:return existing
    from .visual_quality import prompt_check,require_prompt,target_context
    target=target_context(pid,body) or body.get('target_context')
    before=prompt_check({'kind':spec['kind'],'instruction':body.get('instruction','按明确结构生成图表'),
        'current_spec':spec,'source_context':context,'target_context':target},db.dumps(spec))
    require_prompt(before)
    aid = db.uid()
    metadata = {'generator':'paper-visuals-v1','spec':spec,'egress':'selected_content',**annotations,
                'source_revision_ids':sorted(set(revision_ids)),'parent_artifact_id':parent,'illustrative':not revision_ids,
                'visual_request_id':request_id,'input_hash':fingerprint,'renderer_version':8,'delivery_spec':delivery}
    if target:metadata['visual_target']=target
    if body.get('visual_scope') is not None:metadata['visual_scope']=body['visual_scope']
    if parent_version:metadata['parent_asset_version_id']=parent_version
    if parent and (original['metadata'].get('egress') == 'local_only' or visual_asset(pid,parent)['metadata'].get('egress') == 'local_only'):
        metadata['egress'] = 'local_only'
    if spec['kind'] == 'three_line_table':
        from .paper_format import resolve as resolve_format
        table_format=resolve_format(pid)['components'].get('table_body',{})
        metadata['table_format']=table_format
        data, kind = table_document(spec,table_format), 'table'
        node = table_node(spec,aid)
        metadata['media_type'] = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    else:
        from .visual_generation import render_bundle
        bundle = render_bundle(spec, delivery)
        data, size = bundle['png'], bundle['size']
        kind = 'figure'
        metadata.update({'media_type':'image/png','width':size[0],'height':size[1]})
        from .visual_delivery import render_vector,vector_metadata,quality
        svg=bundle['svg']
        metadata.update(svg_sha256=security.put_blob(svg),**bundle['vector_metadata'])
        from .font_provenance import diagram_fonts
        metadata['font_provenance']=diagram_fonts()
        from .visual_delivery import svg_pdf
        metadata['pdf_sha256']=security.put_blob(bundle['pdf'])
        metadata['delivery_quality']=quality(metadata)
        node = {'type':'figure','attrs':{'artifactId':aid,'caption':spec['title'],'nodeId':db.uid()}}
    sha = security.put_blob(data)
    from .visual_quality import attach
    attach(metadata,data,sha,before)
    with db.transaction():
        existing=prior()
        if existing:return existing
        db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,pid,spec['title'],kind,sha,db.dumps(metadata),db.now()))
    return _asset_result({**db.one('SELECT * FROM artifacts WHERE id=?',(aid,)),'metadata':metadata})


def _asset_result(asset):
    spec=asset['metadata']['spec']
    node=table_node(spec,asset['id']) if spec['kind']=='three_line_table' else {'type':'figure','attrs':{'artifactId':asset['id'],'caption':spec['title'],'nodeId':db.uid()}}
    from .figure_standards import insert_nodes
    return {**asset,'node':node,'insert_nodes':insert_nodes(asset,node)}


@router.post('/projects/{pid}/paper-visuals/{aid}/annotate')
def annotate_visual(pid,aid,body:dict):
    from .figure_standards import metadata
    old=visual_asset(pid,aid);annotations=metadata(pid,body,old['metadata']);meta={**old['metadata'],**annotations}
    request_id=body.get('request_id')
    if request_id is not None and (not isinstance(request_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',request_id)):raise ValueError('保存请求标识无效')
    fingerprint=hashlib.sha256(db.dumps({'parent':aid,'annotations':annotations}).encode()).hexdigest()
    new_id=db.uid();meta['parent_artifact_id']=aid
    meta.pop('visual_request_id',None);meta.pop('input_hash',None)
    meta.update(annotation_request_id=request_id,annotation_input_hash=fingerprint)
    from .visual_quality import attach
    attach(meta,security.safe_object(old['sha256']).read_bytes(),old['sha256'])
    with db.transaction():
        existing=db.one("SELECT * FROM artifacts WHERE project_id=? AND json_extract(metadata,'$.annotation_request_id')=?",(pid,request_id)) if request_id else None
        if existing:
            existing['metadata']=db.loads(existing['metadata'],{})
            if existing['metadata'].get('annotation_input_hash')!=fingerprint:raise HTTPException(409,'同一保存请求不能对应不同图文说明')
            return _asset_result(existing)
        db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(new_id,pid,old['name'],old['kind'],old['sha256'],db.dumps(meta),db.now()))
    return _asset_result({**db.one('SELECT * FROM artifacts WHERE id=?',(new_id,)),'metadata':meta})


@router.get('/projects/{pid}/paper-visuals/{aid}')
def get_visual(pid,aid):
    asset=visual_asset(pid,aid)
    return {**_asset_result(asset),'source_context':source_context(pid,{'source_artifact_id':aid})}


@router.get('/projects/{pid}/paper-visuals/{aid}/download')
def download(pid, aid, format:str='source'):
    item = visual_asset(pid,aid)
    spec = item['metadata']['spec']
    if format == 'source':
        record=spec
        if is_raster(item['metadata']):
            record={**spec,'image_brief':item['metadata'].get('image_brief'),
                    'revised_prompt':item['metadata'].get('revised_prompt'),
                    'source_revision_ids':item['metadata'].get('source_revision_ids',[]),
                    'alignment_status':item['metadata'].get('alignment_status')}
        data, media, extension = json.dumps(record,ensure_ascii=False,indent=2).encode('utf-8'),'application/json','.json'
    elif format=='record':
        data=json.dumps({'artifact_id':item['id'],'sha256':item['sha256'],'metadata':item['metadata']},ensure_ascii=False,indent=2).encode('utf-8')
        media,extension='application/json','.record.json'
    elif format in ('svg','pdf') and spec['kind']!='three_line_table' and not is_raster(item['metadata']):
        from .visual_delivery import render_vector,svg_pdf,specification
        saved_pdf=item['metadata'].get('pdf_sha256') if format=='pdf' else None
        vector_hash=saved_pdf or item['metadata'].get('svg_sha256')
        if vector_hash:
            data=security.safe_object(vector_hash).read_bytes()
            if hashlib.sha256(data).hexdigest()!=vector_hash:raise HTTPException(409,'图表矢量版本完整性校验失败')
            if format=='pdf' and not saved_pdf:data=svg_pdf(data,specification(item['metadata'].get('delivery_spec'))['width_mm'])
        else:data=render_vector(spec,format,item['metadata'].get('delivery_spec'))
        media,extension=('image/svg+xml' if format=='svg' else 'application/pdf'),'.'+format
    elif format == ('docx' if spec['kind']=='three_line_table' else 'png'):
        path=security.safe_object(item['sha256'])
        if not path.is_file():raise HTTPException(404,'图表导出文件缺失，请打开源代码后重新保存')
        data = path.read_bytes()
        media, extension = item['metadata']['media_type'],'.'+format
    else:
        raise HTTPException(422,'该图表不支持所选导出格式')
    from urllib.parse import quote
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',item['name']).strip()[:100] or '图表'
    return StreamingResponse(io.BytesIO(data),media_type=media,headers={
        'Content-Disposition':"attachment; filename*=UTF-8''"+quote(name+extension)})


@router.post('/projects/{pid}/paper-visuals/ai-tasks')
def ai_task(pid, body:dict):
    security.require_project(pid)
    kind = body.get('kind')
    if not isinstance(kind,str) or kind not in KINDS:
        raise ValueError('图表类型无效')
    from .image_generation import config as image_config,enqueue_image
    method=body.get('method','auto')
    if method not in ('auto','image','structured'):raise HTTPException(422,'图表生成方式无效')
    if kind!='three_line_table' and (method=='image' or method=='auto' and image_config()['default_method']=='chatgpt'):
        return enqueue_image(pid,body)
    instruction = _text(body.get('instruction',''),'配图要求',4000,True)
    inherited=body.get('source_context')
    context = source_context(pid,inherited)
    if body.get('source_artifact_id') is not None:
        context=source_context(pid,{**context,'source_artifact_id':body['source_artifact_id']})
    section_id = body.get('section_id')
    if section_id is not None and (not isinstance(section_id,str) or not section_id.strip()):
        raise ValueError('配图章节标识无效')
    if section_id:
        section = security.require_section(section_id)
        if section['project_id'] != pid or section['state']=='archived':
            raise HTTPException(404,'章节不属于当前项目或已归档')
        if not section['current_revision_id']:
            raise ValueError('请先保存本节正文，再根据正文生成图表')
        context=source_context(pid,{**context,'revision_ids':list(dict.fromkeys([*context['revision_ids'],section['current_revision_id']]))})
    current_spec = validate_spec(body['current_spec']) if body.get('current_spec') is not None else None
    if current_spec and current_spec['kind'] != kind:
        raise ValueError('修改目标与所选图表类型不一致')
    if not instruction and not context['revision_ids'] and not current_spec:
        raise ValueError('请填写实际设计或选择已有正文章节')
    check_context(pid,context)
    return tasks.enqueue(pid,'paper_visual',{'kind':kind,'section_id':section_id,'instruction':instruction,'current_spec':current_spec,'source_context':context})


def generate_candidate(task):
    from .visual_generation import plan
    return plan(task)
