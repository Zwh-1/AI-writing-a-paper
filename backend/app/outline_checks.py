"""Local, versioned inputs and checks for the author outline."""
import re
from fastapi import HTTPException
from . import db, security, documents
from .writing_agent.common import digest


def inputs(pid):
    p=security.require_project(pid)
    def query(sql):return db.rows(sql,(pid,))
    package=db.one('SELECT id,version,source_manifest FROM rule_packages WHERE project_id=? AND id=?',(pid,p['rule_package_id']))
    return {**{k:p[k] for k in ('title','paper_type','target_words','rule_package_id')},'project_id':pid,'brief':db.loads(p['brief'],{}),
        'package':package,'rules':query("SELECT id,source_id,scope,modality,state,rule_key,value,decision_note FROM rules WHERE project_id=? AND state IN ('accepted','conflict','confirmed') ORDER BY id"),
        'mentor':query('SELECT * FROM mentor_tasks WHERE project_id=? ORDER BY id'),
        'research':db.one('SELECT core_version_id,target_snapshot_id FROM writing_project_state WHERE project_id=?',(pid,)) or {},
        'snapshots':query('SELECT id,manifest_hash,head_commit,state FROM repository_snapshots WHERE project_id=? ORDER BY id'),
        'references':query('SELECT id,file_id,revision,verification FROM bibliography WHERE project_id=? ORDER BY id'),
        'readings':query('SELECT id,file_id,parse_id,state,updated_at FROM document_readings WHERE project_id=? ORDER BY id'),
        'parses':query('SELECT parse_id,file_id,revision,state FROM literature_parse_reviews WHERE project_id=? ORDER BY parse_id'),
        'files':query('SELECT id,name,role,sha256,active,egress FROM files WHERE project_id=? ORDER BY id')}


def sections(pid):return db.rows("SELECT * FROM sections WHERE project_id=? AND state!='archived' ORDER BY position,id",(pid,))


def catalogue(pid):
    result=[]
    for s in sections(pid):
        rev=documents.current(s)
        if not rev:continue
        owner=None
        for i,b in enumerate(db.loads(rev['document'],{})['content']):
            a=b.get('attrs',{});nid=a.get('nodeId')
            if b['type']=='heading':owner=nid
            result.append({'section_id':s['id'],'revision_id':rev['id'],'section_title':s['title'],'node_id':nid,'index':i,'owner':owner,'type':b['type'],
                'level':a.get('level',2),'title':documents.plain(b).strip()[:300],'children':[{'id':n['attrs']['nodeId'],'type':n['type'],'target':n['attrs'].get('targetId')} for n in documents.nodes(b) if n is not b and n.get('attrs',{}).get('nodeId')]})
    return result


def ownership(pid,nodes):
    from .paper_plans import current
    plan=current(pid);out=[]
    if not plan:return out
    old={n['id']:n for n in plan['content']['nodes']}
    bindings={(n.get('section_id'),n.get('heading_node_id')):n['id'] for n in nodes if n.get('section_id')}
    for task in plan['content']['tasks']:
        n=old[task['node_id']];key=(n['section_id'],n.get('heading_node_id'))
        out.append({**task,'section_id':key[0],'outline_node_id':bindings.get(key),'plan_id':plan['id']})
    return out


def discover(pid):
    from .paper_plans import current
    plan=(current(pid) or {}).get('content',{});nodes=[];blocks=catalogue(pid)
    for s in sections(pid):
        root={'id':s['id'],'section_id':s['id'],'parent_id':s['parent_id'],'binding_type':'section_root','title':s['title'],'kind':s['kind'],'purpose':s['goal'],'planned_words':s['target_words'],'dependencies':db.loads(s['dependencies'],[])}
        nodes.append(root);stack=[(0,root['id'])]
        for b in blocks:
            if b['section_id']!=s['id'] or b['type']!='heading':continue
            level=b['level'] or 2
            while len(stack)>1 and stack[-1][0]>=level:stack.pop()
            nodes.append({'id':b['node_id'],'section_id':s['id'],'parent_id':stack[-1][1],'binding_type':'existing_heading','title':b['title'],'purpose':'说明'+b['title'],'heading_node_id':b['node_id'],'heading_revision_id':b['revision_id']})
            stack.append((level,b['node_id']))
    tasks=ownership(pid,nodes)
    for n in nodes:
        local=[t for t in tasks if t['outline_node_id']==n['id']]
        n['required_claims']=[t['question'] for t in local]
        n['evidence_requirements']=[r for r in plan.get('requirements',[]) if any(r['id'] in t['evidence_requirement_ids'] for t in local)]
        n['planned_outputs']=[v['title'] for v in plan.get('visuals',[]) if any(v['anchor_task_id']==t['id'] for t in local)]
        if n.get('kind')=='results':
            for r in plan.get('requirements',[]):
                if set(r['source_types']) & {'execution','data','deployment'} and r not in n['evidence_requirements']:n['evidence_requirements'].append(r)
    questions=[]
    if plan.get('research_question'):
        questions=[{'id':'main','text':plan['research_question']}]
        for n in nodes:
            if n.get('kind') in ('introduction','conclusion'):n['research_question_ids']=['main']
    return {'nodes':nodes,'research_questions':questions}


def normalize(data):
    if not isinstance(data,dict) or len(db.dumps(data))>2000000:raise HTTPException(422,'请提供有效的提纲对象')
    for key in ('nodes','research_questions','conflicts'):
        rows=data.setdefault(key,[])
        if not isinstance(rows,list) or len(rows)>500 or any(not isinstance(n,dict) for n in rows):raise HTTPException(422,'提纲列表无效 '+key)
        for n in rows:
            for field in ('id','section_id','parent_id','heading_node_id','heading_revision_id','binding_type','kind','title','purpose','text'):
                if n.get(field) is not None and not isinstance(n[field],str):raise HTTPException(422,'提纲字段类型错误 '+field)
            if key=='conflicts':continue
            if not re.fullmatch(r'[\w.:-]{1,100}',n.get('id') or ''):raise HTTPException(422,'节点和问题需要稳定标识')
            if key!='nodes':continue
            n.pop('readiness',None);n.setdefault('binding_type','section_root');n.setdefault('parent_id',None)
            for field in ('dependencies','research_question_ids','scope_out','planned_outputs','required_claims','evidence_requirements'):
                items=n.setdefault(field,[])
                if not isinstance(items,list) or any(not isinstance(x,str) and not (field=='evidence_requirements' and isinstance(x,dict)) for x in items):raise HTTPException(422,'节点列表无效 '+field)
            for i,r in enumerate(n['evidence_requirements']):
                if isinstance(r,str):r={'question':r,'source_types':['material']};n['evidence_requirements'][i]=r
                r.setdefault('id',n['id']+'.'+str(i));r.setdefault('expected_scope',{});r.setdefault('required',True)
                for f in ('source_types','evidence_ids'):
                    if not isinstance(r.setdefault(f,[]),list) or any(not isinstance(x,str) for x in r[f]):raise HTTPException(422,'证据列表无效')
                if not isinstance(r['expected_scope'],dict) or not isinstance(r['id'],str):raise HTTPException(422,'证据范围无效')
            w=n.get('planned_words',n.get('target_words',0));w=w.get('max',0) if isinstance(w,dict) else w
            if type(w)!=int or not 0<=w<=300000:raise HTTPException(422,'目标字数无效')
            n['planned_words']=w
    return data


def check(pid,data,snap=None):
    from .paper_plans import current
    from .paper_plan_runtime import requirement_status
    from .input_validation import SECTION_KINDS
    nodes=normalize(data)['nodes'];by={n['id']:n for n in nodes};issues=[];ready={};titles={};anchors=set();roots=set()
    active={s['id']:s for s in sections(pid)};headings={(b['section_id'],b['node_id']):b['revision_id'] for b in catalogue(pid) if b['type']=='heading'}
    q={x['id']:[] for x in data['research_questions']};plan=current(pid) or {'validation':{},'basis':{}}
    def issue(code,msg,nid=None,severity='blocker',**extra):issues.append({'code':code,'message':msg,'node_id':nid,'severity':severity,**extra})
    if not nodes or len(nodes)!=len(by) or len(q)!=len(data['research_questions']):issue('OUTLINE_NODE_ID_INVALID','目录为空或节点和问题 ID 重复')
    if any(not (x.get('text') or x.get('question') or '').strip() for x in data['research_questions']):issue('OUTLINE_QUESTION_EMPTY','请填写研究问题')
    snap=snap or {};pending=[x for x in snap.get('conflicts',[])+data['conflicts'] if not (x.get('status')=='resolved' and x.get('resolution'))]
    for x in pending:issue('OUTLINE_REQUIREMENT_UNRESOLVED',x.get('message','要求冲突需要作者裁决'),x.get('node_id'))
    for ident,n in by.items():
        title=(n.get('title') or '').strip();parent=n.get('parent_id');sid=n.get('section_id');anchor=n.get('heading_node_id');binding=n.get('binding_type');rev=n.get('heading_revision_id')
        if not title or len(title)>300 or not (n.get('purpose') or '').strip() or len(n['purpose'])>10000:issue('OUTLINE_DUTY_MISSING','请填写有效标题和职责',ident)
        if (parent,title) in titles:issue('OUTLINE_DUPLICATE_TITLE','同级标题重复，请改名或合并',ident,other_id=titles[parent,title],source=n.get('source'))
        titles[parent,title]=ident
        if parent and parent not in by:issue('OUTLINE_PARENT_MISSING','缺少父节点',ident)
        path=set();cur=ident
        while cur in by:
            if cur in path:issue('OUTLINE_PARENT_CYCLE','父级存在循环',ident);break
            path.add(cur);cur=by[cur].get('parent_id')
        if len(path)>6:issue('OUTLINE_DEPTH_EXCEEDED','目录最多六层',ident)
        if sid and sid not in active:issue('OUTLINE_SECTION_FOREIGN','章节不属于当前活动目录',ident)
        if binding=='section_root':
            if anchor or rev or (parent and by.get(parent,{}).get('binding_type')!='section_root') or n.get('kind','body') not in SECTION_KINDS:issue('OUTLINE_BINDING_INVALID','章不能绑定小节或使用无效类型',ident)
            if sid and sid in roots:issue('OUTLINE_NODE_UNOWNED','同章有多个根节点',ident)
            if sid:roots.add(sid)
        elif binding=='existing_heading':
            if not parent or not rev or not anchor or headings.get((sid,anchor))!=rev or anchor in anchors:issue('OUTLINE_PROJECTION_DRIFT','标题不在指定章节和正文版本中，或重复绑定',ident,heading_node_id=anchor)
            anchors.add(anchor)
        elif binding!='planned_heading' or not parent or anchor or rev:issue('OUTLINE_BINDING_INVALID','新小节需要父节点且不能预绑定正文标题',ident)
        for question in n['research_question_ids']:
            if question in q:q[question].append(ident)
            else:issue('OUTLINE_QUESTION_UNKNOWN','未定义研究问题 '+question,ident)
        reasons=[];blocked=False;result_types={'execution','data','deployment'};proven=False
        for req in n['evidence_requirements']:
            try:status=requirement_status(pid,plan,req)
            except HTTPException as e:status={'ready':False,'issues':[str(e.detail)]};blocked=True
            if status['ready'] and set(req['source_types']) and set(req['source_types'])<=result_types:proven=True
            if not status['ready']:
                why=str(req.get('question') or req['id'])+' · '+' / '.join(status.get('issues',[]))
                if req['required']:reasons.append(why)
                if any('过期' in x or '不适用' in x for x in status.get('issues',[])):blocked=True
                issue('EVIDENCE_SCOPE_MISMATCH',why,ident,'warning',requirement_id=req['id'])
        if (n.get('assertion')=='result' or re.search('性能提升|显著改善|提高了|实测结果',title)) and not proven:
            blocked=True;reasons.append('结果承诺缺少适用版本的执行、数据或部署记录');issue('OUTLINE_RESULT_UNPROVEN',reasons[-1],ident,'warning')
        if n.get('kind')=='results' and not proven:
            reasons.append('尚无已核验的真实执行结果，仅可说明测试设计和限制');issue('OUTLINE_EXECUTION_GAP',reasons[-1],ident,'warning')
        if n.get('kind') in ('implementation','literature') and not n['evidence_requirements']:reasons.append('请补充源码观察或文献依据')
        ready[ident]={'state':'blocked' if blocked else 'pending_confirmation' if pending else 'material_incomplete' if reasons else 'write_ready','reasons':reasons}
    for key,v in q.items():
        if not v:issue('OUTLINE_QUESTION_UNOWNED','研究问题没有承接章节',question_id=key)
    done=set()
    def walk(k,path):
        if k in path:issue('OUTLINE_DEPENDENCY_CYCLE','章节依赖循环',k);return
        if k in done:return
        for d in by[k]['dependencies']:
            if d not in by:issue('OUTLINE_DEPENDENCY_MISSING','依赖节点不存在 '+d,k);continue
            walk(d,path|{k})
            if ready[d]['state']!='write_ready' and ready[k]['state']=='write_ready':ready[k].update(state='material_incomplete',reasons=['依赖节点尚未就绪 '+d])
        done.add(k)
    for k in by:walk(k,set())
    words=sum(n['planned_words'] for n in nodes if n['binding_type']=='section_root')
    if words and snap.get('target_words') and words!=snap['target_words']:issue('OUTLINE_WORD_BUDGET','章节合计与全文目标不同',severity='warning',words=words)
    blocking=[x for x in issues if x['severity']=='blocker']
    for x in blocking:
        if x['node_id'] in ready:ready[x['node_id']].update(state='blocked',reasons=[x['message']])
    return {'valid':not blocking,'blocking':blocking,'findings':issues,'readiness':ready,'question_coverage':q,'words':words,'node_count':len(nodes)}
