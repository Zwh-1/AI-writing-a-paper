"""Material preparation with versioned bindings; plan readiness remains authoritative."""
from copy import deepcopy
from fastapi import HTTPException
from pydantic import Field
from typing import Literal
from . import db, security, resource_refs
from .resource_contracts import WriteContract, Identifier
from .knowledge_lineage import digest
from . import work_assistant_store as store

MaterialKind = Literal['literature','material','execution','data','code','author','test_definition','deployment','screenshot','rules']

class GapCreate(WriteContract):
    title: str = Field(min_length=1, max_length=500)
    section_id: Identifier | None = None
    kind: MaterialKind = 'material'
    criteria: str = Field(min_length=1, max_length=4000)

class Binding(WriteContract):
    type: Literal['file','source','evidence','asset']
    id: Identifier

class GapUpdate(WriteContract):
    expected_stamp: str
    bindings: list[Binding] = Field(default_factory=list, max_length=40)
    checked: bool = False
    note: str = Field(default='', max_length=4000)


def freeze(pid, ref):
    kind, identity = ref['type'], ref['id']
    if kind == 'evidence':
        from .writing_agent import evidence
        item = evidence.get(pid,identity)
        if not item['version_current'] or item['validity']!='current':raise HTTPException(409,'证据已过期，请重新核对来源')
        if item['origin_type']=='source':resource_refs.version_of(pid,'source',item['origin_id'])
        return {**ref,'version':digest([item['origin_version'],item['payload_hash'],evidence.permission_stamp(pid,identity)])}
    if kind=='file':store.original(pid,identity)
    return {**ref,'version':resource_refs.version_of(pid,kind,identity)}


def valid_binding(pid, ref):
    try:return freeze(pid,{'type':ref['type'],'id':ref['id']})['version']==ref['version']
    except HTTPException:return False


def compatible(pid, kind, ref):
    if ref['type']=='evidence':
        from .writing_agent import evidence
        from .paper_plan_runtime import _source_type
        actual=_source_type(evidence.get(pid,ref['id']))
        return actual==kind or kind=='material'
    if kind in ('execution','deployment','code','test_definition','author'):return False
    if ref['type']=='file':row=store.original(pid,ref['id'])
    elif ref['type']=='source':row=db.one('SELECT f.* FROM files f JOIN sources s ON s.file_id=f.id WHERE s.id=? AND f.project_id=?',(ref['id'],pid))
    elif ref['type']=='asset':
        row=db.one('SELECT * FROM artifacts WHERE id=? AND project_id=?',(ref['id'],pid))
        return kind in ('material','screenshot','data') and (kind!='screenshot' or row['kind'] in ('screenshot','image'))
    else:return False
    if kind=='screenshot':return row['extension'].lower() in ('.png','.jpg','.jpeg','.webp','.bmp')
    if kind=='rules':return row['role']=='rules'
    if kind=='literature':return row['role']=='research'
    if kind=='data':return row['role']=='data'
    return True


def manual(pid, item):
    bindings=item.get('bindings',[])
    current=all(valid_binding(pid,r) for r in bindings)
    state='ready' if item.get('checked') and bindings and current else ('stale' if bindings and not current else 'open')
    return {**item,'origin':'manual','state':state,'stamp':digest(item),'binding_current':current}


def plan_rows(pid):
    from . import paper_plans, paper_plan_runtime
    plan=paper_plans.current(pid)
    if not plan:return [],None
    nodes={n['id']:n for n in plan['content']['nodes']};uses={}
    for task in plan['content']['tasks']:
        for rid in task['evidence_requirement_ids']:uses.setdefault(rid,set()).add(nodes[task['node_id']]['section_id'])
    rows=[]
    for req in plan['content']['requirements']:
        status=paper_plan_runtime.requirement_status(pid,plan,req)
        identity='plan:'+plan['id']+':'+req['id']
        supplement=store.get(pid,'gap_binding',identity,{})
        item={'id':identity,'title':req['question'],'criteria':'；'.join(req.get('limitations',[])) or '满足方案中的来源类型、适用范围和语义支持要求',
              'kind':req['source_types'][0],'section_ids':sorted(uses.get(req['id'],set())),
              'origin':'plan','plan_id':plan['id'],'requirement_id':req['id'],
              'state':'ready' if status['ready'] else 'open','issues':status['issues'],
              'bindings':supplement.get('bindings',[]),'note':supplement.get('note',''),
              'evidence_ids':req['evidence_ids'],'required':req['required']}
        item['stamp']=digest([plan['content_hash'],req,supplement])
        rows.append(item)
    return rows,plan


def listing(pid):
    security.require_project(pid)
    rows,plan=plan_rows(pid)
    rows += [manual(pid,item) for item in store.records(pid,'gap')]
    sections={s['id']:s['title'] for s in db.rows('SELECT id,title FROM sections WHERE project_id=?',(pid,))}
    for item in rows:
        item['section_ids']=item.get('section_ids') or ([item['section_id']] if item.get('section_id') else [])
        item['section_titles']=[sections.get(s,'已移除章节') for s in item['section_ids']]
    return {'items':rows,'plan_id':plan['id'] if plan else None,'open':sum(r['state']!='ready' for r in rows)}


@db.atomic
def create(pid,body):
    security.require_project(pid)
    if not body.title.strip() or not body.criteria.strip():raise HTTPException(422,'材料名称和完成条件不能为空')
    if body.section_id:store.section(pid,body.section_id)
    if len(store.records(pid,'gap'))>=500:raise HTTPException(422,'每个项目最多保留500项手动材料要求')
    item={'id':db.uid(),**body.model_dump(),'bindings':[],'checked':False,'note':'','created_at':db.now()}
    store.put(pid,'gap',item['id'],item)
    db.audit(pid,'assistant_gap_created',{'gap_id':item['id']})
    return manual(pid,item)


@db.atomic
def update(pid,identity,body):
    security.require_project(pid)
    if identity.startswith('plan:'):
        rows,_=plan_rows(pid);row=next((r for r in rows if r['id']==identity),None)
        if not row:raise HTTPException(409,'全文方案已变化，请重新读取材料缺口')
    else:
        item=store.get(pid,'gap',identity)
        if not item:raise HTTPException(404,'材料要求不存在')
        row=manual(pid,item)
    if row['stamp']!=body.expected_stamp:raise HTTPException(409,'材料要求已变化，请刷新后再保存')
    refs=[freeze(pid,b.model_dump()) for b in body.bindings]
    if body.checked:
        if row['origin']=='plan':raise HTTPException(422,'方案材料需生成候选并经过原有核验，不能直接标记完成')
        if not refs or not body.note.strip():raise HTTPException(422,'确认完成需要绑定材料并填写核对说明')
        if not any(compatible(pid,row['kind'],ref) for ref in refs):raise HTTPException(422,'绑定的来源类型不满足材料要求；运行结果需要真实执行证据')
    value={'bindings':refs,'checked':body.checked,'note':body.note,'updated_at':db.now()}
    if row['origin']=='plan':store.put(pid,'gap_binding',identity,value)
    else:store.put(pid,'gap',identity,{**item,**value})
    db.audit(pid,'assistant_gap_updated',{'gap_id':identity,'checked':body.checked})
    return {'saved':True}


@db.atomic
def plan_candidate(pid,identity,expected_stamp):
    from . import paper_plans
    rows,plan=plan_rows(pid);row=next((r for r in rows if r['id']==identity),None)
    if not row:raise HTTPException(404,'当前方案中没有此要求')
    if row['stamp']!=expected_stamp:raise HTTPException(409,'材料绑定已变化，请刷新后再生成候选')
    refs=row['bindings']
    if not refs or any(not valid_binding(pid,r) for r in refs):raise HTTPException(409,'请先绑定当前有效的证据')
    if any(r['type']!='evidence' for r in refs):raise HTTPException(422,'方案要求需绑定已登记的证据，普通文件请先在有据写作中登记证据')
    content=deepcopy(plan['content'])
    req=next(r for r in content['requirements'] if r['id']==row['requirement_id'])
    req['evidence_ids']=list(dict.fromkeys([*req['evidence_ids'],*(r['id'] for r in refs)]))
    candidate=paper_plans.change(pid,plan['id'],content,plan['content_hash'],reason='材料缺口助手补充依据')
    return {'candidate_id':candidate['id'],'state':candidate['state'],'requires_validation':True}


def catalogue(pid):
    security.require_project(pid)
    items=[]
    for row in db.rows('SELECT id,name,role FROM files WHERE project_id=? AND active=1 ORDER BY created_at DESC LIMIT 500',(pid,)):
        items.append({'type':'file','id':row['id'],'title':row['name'],'kind':row['role']})
    from .writing_agent import evidence
    for row in db.rows("SELECT id,kind FROM evidence_items WHERE project_id=? AND validity='current' ORDER BY created_at DESC LIMIT 500",(pid,)):
        try:
            item=evidence.get(pid,row['id'])
            if item['version_current']:items.append({'type':'evidence','id':row['id'],'title':item['payload'].get('title') or item['payload'].get('text','')[:100] or row['kind'], 'kind':row['kind']})
        except HTTPException:continue
    return {'items':items,'limit':500}
