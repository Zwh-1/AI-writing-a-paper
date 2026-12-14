"""Move indivisible top-level blocks. Nested citations, rows and inline nodes follow their owner."""
from collections import defaultdict
from fastapi import APIRouter,HTTPException
from . import db, documents, security, outline_checks as checks, outline_workspace as ow
from .writing_agent.common import digest
router=APIRouter(prefix=ow.PREFIX)


def reject(message,code='OUTLINE_MIGRATION_INCOMPLETE',status=422,**details):
    raise HTTPException(status,{'code':code,'message':message,**details})


def root(by,key):
    for _ in range(6):
        if key not in by:break
        if by[key]['binding_type']=='section_root':return key
        key=by[key]['parent_id']
    reject('无法定位目标章',node_id=key)


def preview(pid,body):
    base=body.get('base_outline_revision_id');target=body.get('target_outline_revision_id');hd=ow.head(pid)
    r=ow.row(pid,target);ow.row(pid,base)
    if base!=(hd.get('projected_revision_id') or target) or target!=hd.get('draft_revision_id'):reject('目录基准已经变化','OUTLINE_BASE_CONFLICT',409)
    by={n['id']:n for n in ow.content(r)['nodes']};blocks=checks.catalogue(pid);lookup={b['node_id']:b for b in blocks}
    if len(lookup)!=len(blocks) or None in lookup:reject('存在重复或无标识的正文节点')
    items=[];targets={};nested={};risks=[];owners={};missing=[]
    for item in body.get('mapping',[]):
        if not isinstance(item,dict) or item.get('content_policy','move')!='move':reject('正文只能移动一次')
        to=item.get('target_node_id');dest=root(by,to)
        if item.get('target_section_id') and item['target_section_id']!=by[dest].get('section_id'):reject('目标章与小节不对应')
        for nid in item.get('source_node_ids',[]):
            if nid in targets:reject('正文节点不能有两个目标',node_id=nid)
            b=lookup.get(nid)
            if not b or b['section_id']!=item.get('source_section_id') or b['revision_id']!=item.get('source_revision_id'):reject('正文基准或节点归属已变化','OUTLINE_PROJECTION_DRIFT',409,node_id=nid)
            if b['type']=='heading' and by[to].get('heading_node_id')!=nid:reject('原小节标题必须绑定同一 nodeId，调整其父级即可移动',node_id=nid)
            targets[nid]=to
            for child in b['children']:
                if child['id'] in nested or child['id'] in lookup:reject('子节点标识重复',node_id=child['id'])
                nested[child['id']]=to
        items.append(item)
    missing=sorted(lookup.keys()-targets.keys())
    if missing:reject('请指定全部正文节点去向',unassigned_node_ids=missing)
    for b in blocks:
        for child in b['children']:
            if child['type']!='crossReference':continue
            dest=targets.get(child['target']) or nested.get(child['target'])
            if not dest:reject('交叉引用目标缺失',node_id=child['id'])
            if root(by,dest)!=root(by,targets[b['node_id']]):risks.append(child['id'])
    from .paper_plans import current,_cycle
    plan=current(pid);tasks=checks.ownership(pid,list(by.values()));assigned=body.get('task_targets',{})
    planned_ids={n['id'] for n in by.values()}
    for t in tasks:
        key=assigned.get(t['id'],t['outline_node_id'])
        if key not in by:reject('任务缺少内容所有者','OUTLINE_NODE_UNOWNED',task_id=t['id'])
        owners[t['id']]=key
    edges=(plan or {}).get('content',{}).get('edges',[])
    if plan:
        plan_targets={x['id']:x.get('outline_node_id') or x.get('section_id') for x in plan['content']['nodes']}
        for taskrow in plan['content']['tasks']:
            owner_task=next((t for t in tasks if t['id']==taskrow['id']),None)
            old_target=plan_targets.get(taskrow['node_id'])
            if owner_task and old_target in by and taskrow['id'] not in assigned:owners[taskrow['id']]=old_target
            elif owner_task and taskrow['id'] not in assigned:reject('计划任务需要作者明确映射到新提纲节点','PLAN_OUTLINE_MISMATCH',409,task_id=taskrow['id'])
    links=[(root(by,owners[e['producer']]),root(by,owners[e['consumer']])) for e in edges if e['producer'] in owners and e['consumer'] in owners]
    _cycle([(a,b) for a,b in links if a!=b],'迁移后的章节任务依赖成环')
    return {'base_outline_revision_id':base,'target_outline_revision_id':target,'mapping':items,'task_targets':owners,'plan_id':(plan or {}).get('id'),'targets':targets,'nested':nested,'cross_references':risks,'unassigned_node_ids':missing,'locks':ow.locked(target),'basis':{s['id']:s['current_revision_id'] for s in checks.sections(pid)},'digest':r['content_hash'],'body_hash':digest(blocks)}

@router.post('/migrations/preview')
@db.atomic
def migration_preview(pid:str,body:dict):
    data=preview(pid,body);mid=db.uid();key=digest(data)
    db.execute('INSERT INTO outline_migrations(id,project_id,base_outline_revision_id,target_outline_revision_id,state,mapping_json,preview_hash,created_at,applied_at) VALUES(?,?,?,?,?,?,?,?,?)',(mid,pid,data['base_outline_revision_id'],data['target_outline_revision_id'],'ready',db.dumps(data),key,db.now(),None))
    for x in data['mapping']:
        db.execute('INSERT INTO outline_migration_items VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(db.uid(),mid,x.get('source_section_id'),x.get('source_revision_id'),db.dumps(x['source_node_ids']),x['target_node_id'],x.get('target_section_id'),x.get('operation','move'),'move',db.dumps(x.get('selection',{})),'pending',x.get('reason','')))
    return {**data,'migration_id':mid,'preview_hash':key}

@router.post('/migrations/{migration_id}/preview')
@router.get('/migrations/{migration_id}')
def migration(pid:str,migration_id:str):
    r=db.one('SELECT * FROM outline_migrations WHERE project_id=? AND id=?',(pid,migration_id))
    if not r:raise HTTPException(404,'迁移记录不存在')
    return {**db.loads(r['mapping_json'],{}),'migration_id':migration_id,'state':r['state'],'preview_hash':r['preview_hash']}

@router.post('/migrations/{migration_id}/apply')
@db.atomic
def apply(pid:str,migration_id:str,body:dict):
    saved_row=db.one('SELECT * FROM outline_migrations WHERE project_id=? AND id=?',(pid,migration_id))
    if not saved_row:raise HTTPException(404,'迁移记录不存在')
    m={**db.loads(saved_row['mapping_json'],{}),'migration_id':migration_id,'state':saved_row['state'],'preview_hash':saved_row['preview_hash']};key=body.get('preview_hash')
    submitted={k:m[k] for k in ('base_outline_revision_id','target_outline_revision_id','mapping','task_targets') if k in m}
    if m['state']!='ready' or key!=m['preview_hash'] or digest(preview(pid,submitted))!=key:reject('预览、锁定或正文已变化，请重新核对','OUTLINE_PROJECTION_DRIFT',409)
    if m['cross_references'] and not body.get('confirm_cross_references'):reject('请确认跨章交叉引用',node_ids=m['cross_references'])
    result=materialize(pid,m['target_outline_revision_id'],m)
    db.execute("UPDATE outline_migrations SET state='applied',applied_at=? WHERE id=?",(db.now(),migration_id))
    db.execute("UPDATE outline_migration_items SET status='applied' WHERE migration_id=?",(migration_id,))
    return result

@router.post('/revisions/{revision_id}/project')
@db.atomic
def project_revision(pid:str,revision_id:str,body:dict):
    if body.get('migration_id'):
        saved=migration(pid,body['migration_id'])
        if saved['target_outline_revision_id']!=revision_id:reject('迁移目标不匹配')
        return apply(pid,body['migration_id'],body)
    return materialize(pid,revision_id)


def materialize(pid,rid,m=None):
    r=ow.row(pid,rid);hd=ow.head(pid);imp=ow.view(r)['impact'];data=ow.content(r)
    if r['state']!='confirmed' or hd['confirmed_revision_id']!=rid or hd['draft_revision_id']!=rid:reject('只能投影当前确认版','OUTLINE_BASE_CONFLICT',409)
    active={s['id']:s for s in checks.sections(pid)}
    if imp['baseline']!={k:v['current_revision_id'] for k,v in active.items()} or imp['counter']!=security.require_project(pid)['outline_revision']:reject('目录或正文有变化，请重新保存草稿','OUTLINE_PROJECTION_DRIFT',409)
    report=ow.recheck(pid,r)
    if not report['valid'] or ow.conflicts(rid,data):reject('检查结果已变化',findings=report['blocking'])
    from .paper_plans import current as current_plan
    plan=current_plan(pid)
    by={n['id']:n for n in data['nodes']};roots={k:n for k,n in by.items() if n['binding_type']=='section_root'};sids={k:n.get('section_id') or db.uid() for k,n in roots.items()};sources={v:k for k,v in sids.items()}
    anchors={n['heading_node_id']:k for k,n in by.items() if n.get('heading_node_id')};heads=defaultdict(list);groups=defaultdict(list);created=[];docs={};blocks={};origin={};targets={};imports=[]
    if not m and (set(active)-set(sources) or imp['requires_migration'] and hd.get('projected_revision_id')):reject('删除、拆分或合并前需要逐节点预览')
    for sid,s in active.items():
        rev=documents.current(s);doc=db.loads(rev['document'],{}) if rev else {'type':'doc','content':[]};docs[sid]=doc;owner=sources.get(sid)
        for b in doc.get('content',[]):
            nid=b['attrs']['nodeId'];blocks[nid]=b;origin[nid]=s['current_revision_id']
            if b['type']=='heading':
                owner=anchors.get(nid)
                if not owner:reject('已有标题缺少唯一映射',node_id=nid)
            if not m and (not owner or sids[root(by,owner)]!=sid):reject('跨章移动需要迁移预览',node_id=nid)
            targets[nid]=m['targets'][nid] if m else owner
    for nid in ([x for item in m['mapping'] for x in item['source_node_ids']] if m else blocks):
        if blocks[nid]['type']!='heading':groups[targets[nid]].append(blocks[nid])
    if data.get('imports'):
        from .outline_candidates import import_blocks
        imports=import_blocks(pid,data,by,groups,blocks,rid)
    def walk(parent,depth):
        for k,n in by.items():
            if n['parent_id']!=parent:continue
            if k not in roots:heads[root(by,k)].append((n,depth))
            walk(k,depth+1)
    walk(None,1)
    db.execute("UPDATE outline_revisions SET state='projecting' WHERE id=?",(rid,))
    for pos,(k,n) in enumerate(roots.items(),1):
        sid=sids[k];n['section_id']=sid
        if sid not in active:db.execute('INSERT INTO sections(id,project_id,title,kind,position,target_words,goal,dependencies) VALUES(?,?,?,?,?,?,?,?)',(sid,pid,n['title'],n.get('kind','body'),pos,n['planned_words'],n['purpose'],'[]'))
        created.append({'node_id':k,'section_id':sid,'operation':'update' if sid in active else 'create'})
    for pos,(k,n) in enumerate(roots.items(),1):
        sid=sids[k];deps={sids[root(by,d)] for key,x in by.items() if root(by,key)==k for d in x['dependencies'] if root(by,d)!=k}
        if m and m.get('task_targets'):
            taskrows=checks.ownership(pid,list(by.values()));owner_ids={tid:target for tid,target in m['task_targets'].items()}
            section_tasks=[t for t in taskrows if owner_ids.get(t['id']) and root(by,owner_ids[t['id']])==k]
            deps.update(sids[root(by,owner_ids[e['producer']])] for e in (plan or {'content':{'edges':[]}})['content']['edges'] if e['producer'] in owner_ids and e['consumer'] in owner_ids and root(by,owner_ids[e['consumer']])==k and root(by,owner_ids[e['producer']])!=k)
            pc=plan;p_nodes={x['id']:x for x in pc['content']['nodes']} if pc else {}
            for t in section_tasks:
                pnode=next((x for x in pc['content']['nodes'] if x['outline_node_id']==owner_ids[t['id']]),None) if pc else None
                if pnode:tasknode=next(x for x in pc['content']['tasks'] if x['id']==t['id']);tasknode['node_id']=pnode['id']
            words=sum((t['words_min']+t['words_max'])//2 for t in section_tasks)
        else:words=n['planned_words']
        db.execute('UPDATE sections SET title=?,kind=?,parent_id=?,position=?,target_words=?,goal=?,dependencies=? WHERE id=? AND project_id=?',(n['title'],n.get('kind','body'),sids.get(n['parent_id']),pos,words,n['purpose'],db.dumps(sorted(deps)),sid,pid))
        doc=docs.get(sid);before=digest(doc) if doc is not None else None;output=list(groups[k])
        for child,depth in heads[k]:
            anchor=child.get('heading_node_id') or db.uid();b=blocks.get(anchor,{'type':'heading','attrs':{'nodeId':anchor}})
            if documents.plain(b).strip()!=child['title']:
                if any(x['type'] not in ('text','heading') for x in documents.nodes(b)):reject('标题含有引用等内容，请先在正文编辑器处理',node_id=anchor)
                b['content']=[{'type':'text','text':child['title']}]
            b['attrs']['level']=depth;child.update(section_id=sid,heading_node_id=anchor,binding_type='existing_heading');output.extend([b,*groups[child['id']]])
        if m:
            for block in output:
                for x in documents.nodes(block):
                    if x['type']=='crossReference':
                        a=x['attrs'];to=targets.get(a.get('targetId')) or m['nested'].get(a.get('targetId'))
                        if to:a['targetSectionId']=sids[root(by,to)]
        doc={**(doc or {}),'type':'doc','content':output};after=digest(doc);changed=after!=before;s=security.require_section(sid);rev=s['current_revision_id'];force_import=bool(data.get('imports'))
        if changed or force_import:
            if doc.get('type')!='doc':doc={'type':'doc','content':output}
            doc=documents.normalize(doc)
            doc['type']='doc'
            previous={x['attrs']['nodeId']:origin[b['attrs']['nodeId']] for b in output if b['attrs']['nodeId'] in origin for x in documents.nodes(b) if x['type']=='citation'}
            if not isinstance(doc,dict) or doc.get('type')!='doc':doc={'type':'doc','content':output}
            doc['type']='doc'
            saved=documents.save(s,doc,rev,kind='outline_projection',citation_origins=previous);rev=saved['id']
            stored=db.one('SELECT document FROM revisions WHERE id=?',(rev,))
            if stored and db.loads(stored['document'],{}).get('type')!='doc':
                fixed=db.loads(stored['document'],{});fixed={'type':'doc','attrs':fixed.get('attrs',{}),'content':fixed.get('content',[])}
                db.execute('UPDATE revisions SET document=?,text=? WHERE id=?',(db.dumps(fixed),documents.plain(fixed),rev))
        for child,_ in heads[k]:child['heading_revision_id']=rev
        if sid in imp['affected_section_ids'] and rev:db.execute("UPDATE sections SET stale=1,stale_reason='提纲职责或依赖变化，待复核' WHERE id=?",(sid,))
    for sid in active.keys()-sources.keys():
        if db.one('SELECT node_id FROM locks WHERE section_id=?',(sid,)):reject('请先核对来源章的锁定段落',section_id=sid)
        db.execute("UPDATE sections SET state='archived' WHERE id=?",(sid,))
    from .paper_plans import _cycle
    for s in checks.sections(pid):
        parent=s['parent_id']
        if parent and db.one("SELECT id FROM sections WHERE id=? AND project_id=? AND state!='archived'",(parent,pid)) is None:reject('迁移后父章不存在',section_id=s['id'])
        _cycle([(d,s['id']) for d in db.loads(s['dependencies'],[]) if d in {x['id'] for x in checks.sections(pid)}],'章节依赖循环')
    from .completion import validate_outline
    validate_outline(checks.sections(pid))
    if plan:
        from .outline_binding import projection as current_author
        author=current_author(pid)
        if author:
            candidate=__import__('copy').deepcopy(plan['content'])
            current_nodes={n['id']:n for n in data['nodes']};mapped={tid:nid for tid,nid in (m or {}).get('task_targets',{}).items()}
            for node in candidate['nodes']:
                task_ids=[t['id'] for t in candidate['tasks'] if t['node_id']==node['id']]
                selected=next((current_nodes[mapped[tid]] for tid in task_ids if tid in mapped and mapped[tid] in current_nodes),None)
                if selected:
                    parent=current_nodes.get(selected.get('parent_id'))
                    node.update(section_id=selected.get('section_id'),heading_node_id=selected.get('heading_node_id'),outline_node_id=selected['id'],title=selected['title'],kind=selected.get('kind','body'),purpose=selected['purpose'],scope_out=selected.get('scope_out',[]),parent_id=next((x['id'] for x in candidate['nodes'] if x.get('outline_node_id')==selected.get('parent_id')),None))
                else:
                    target=next((n for n in current_author['content'].get('nodes',[]) if n.get('section_id')==node.get('section_id') and n['binding_type']=='section_root'),None)
                    if target:node.update(outline_node_id=target['id'],title=target['title'],kind=target.get('kind','body'),purpose=target['purpose'],scope_out=target.get('scope_out',[]),heading_node_id=None)
            try:
                if len({n.get('outline_node_id') for n in candidate['nodes']})!=len(candidate['nodes']) or any(not n.get('outline_node_id') for n in candidate['nodes']):raise ValueError('计划节点尚无完整且唯一的提纲目标映射')
                from .outline_binding import bind
                bind(pid,candidate)
                from .paper_plans import create as create_plan
                new_plan=create_plan(pid,candidate,mode='revision',parent=plan['id'],source_lineage=plan['lineage'])
                db.execute('INSERT INTO paper_plan_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,plan['id'],'outline_rebased_to_candidate',db.dumps({'candidate_plan_revision_id':new_plan['id'],'target_outline_revision_id':rid,'task_targets':(m or {}).get('task_targets',{}),'policy':'old accepted revision remains immutable; rebind candidate requires review and acceptance'}),db.now()))
            except Exception as error:
                db.execute('INSERT INTO paper_plan_events VALUES(?,?,?,?,?,?)',(db.uid(),pid,plan['id'],'outline_rebase_required',db.dumps({'target_outline_revision_id':rid,'task_targets':(m or {}).get('task_targets',{}),'reason':str(error),'policy':'accepted plan was not modified'}),db.now()))
    imp.update(projected_revisions={s['id']:s['current_revision_id'] for s in checks.sections(pid)},task_targets=(m or {}).get('task_targets',{}),imports=imports)
    db.execute("UPDATE outline_revisions SET state='projected',content_json=?,content_hash=?,impact_json=?,projected_at=? WHERE id=?",(db.dumps(data),digest(data),db.dumps(imp),db.now(),rid))
    db.execute('UPDATE outline_heads SET projected_revision_id=?,draft_revision_id=?,confirmed_revision_id=?,updated_at=? WHERE project_id=?',(rid,rid,rid,db.now(),pid))
    db.execute('UPDATE projects SET outline_revision=outline_revision+1,updated_at=? WHERE id=?',(db.now(),pid))
    return {'revision_id':rid,'state':'projected','created':created,'content':data}
