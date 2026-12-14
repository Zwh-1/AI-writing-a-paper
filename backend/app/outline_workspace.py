from copy import deepcopy
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse
from . import db, security, outline_checks as checks
from .writing_agent.common import digest as h

router=APIRouter()
PREFIX='/projects/{pid}/outline-workspace'
LOCK_FIELDS={'title','purpose','research_question_ids','required_claims','scope_out','planned_outputs','evidence_requirements'}


def head(pid):return db.one('SELECT * FROM outline_heads WHERE project_id=?',(pid,)) or {}

def guard(pid):
    if head(pid):raise HTTPException(409,{'code':'OUTLINE_BASE_CONFLICT','message':'此项目已启用作者提纲，请先保存候选并确认投影'})

def row(pid,rid):
    r=db.one('SELECT * FROM outline_revisions WHERE id=? AND project_id=?',(rid,pid))
    if not r:raise HTTPException(404,'提纲版本不存在')
    return r

def content(r):return db.loads(r['content_json'],{})

def locked(rid):return db.rows('SELECT * FROM outline_locks WHERE outline_revision_id=? ORDER BY node_id,field',(rid,))

def view(r):
    if not r:return None
    v=dict(r)
    for key in ('content','check','impact'):v[key]=db.loads(v.pop(key+'_json'),{})
    v['locks']=locked(v['id']);return v

def linked(pid,which='projected'):
    rid=head(pid).get(which+'_revision_id');return row(pid,rid) if rid else None

def snapshot(pid,sid):
    r=db.one('SELECT * FROM requirement_snapshots WHERE project_id=? AND id=?',(pid,sid))
    if not r:raise HTTPException(404,'找不到本项目的要求快照')
    return content(r)

@router.post(PREFIX+'/requirement-snapshots')
@db.atomic
def create_snapshot(pid:str,body:dict):
    value=checks.inputs(pid);custom=body.get('content') or {}
    if not isinstance(custom,dict):raise HTTPException(422,'要求必须是对象')
    value.update(author=custom,conflicts=custom.get('conflicts',[]),source_items=custom.get('source_items',[]))
    if not isinstance(value['conflicts'],list) or any(not isinstance(x,dict) for x in value['conflicts']):raise HTTPException(422,'要求冲突格式错误')
    key=h(value);sid=db.uid()
    db.execute('INSERT OR IGNORE INTO requirement_snapshots VALUES(?,?,?,?,?,?)',(sid,pid,db.dumps(value),key,db.dumps(body.get('source_manifest',{})),db.now()))
    sid=db.one('SELECT id FROM requirement_snapshots WHERE project_id=? AND content_hash=?',(pid,key))['id']
    return {'requirement_snapshot_id':sid,'content_hash':key,'content':value}

def impact(pid,old,new):
    a={x['id']:x for x in old.get('nodes',[])};b={x['id']:x for x in new['nodes']};changed=[];affected=set();migration=False
    order=[k for k in a if k in b];after=[k for k in b if k in a]
    for k in sorted(a.keys()|b.keys()):
        x=a.get(k,{});y=b.get(k,{});fields=sorted(f for f in x.keys()|y.keys() if x.get(f)!=y.get(f) and f not in ('readiness','heading_revision_id'))
        if k in order and order.index(k)!=after.index(k):fields.append('order')
        if not fields:continue
        kind='added' if not x else 'removed' if not y else 'arrangement' if set(fields)<={'title','order'} else 'changed'
        changed.append({'node_id':k,'kind':kind,'fields':fields})
        if kind=='removed' or x and 'section_id' in fields:migration=True
        if kind!='arrangement':affected.update(n['section_id'] for n in (x,y) if n.get('section_id'))
    sections=checks.sections(pid);active={s['id'] for s in sections};removed=active-{n.get('section_id') for n in b.values() if n['binding_type']=='section_root'}
    affected.update(removed)
    while True:
        more={s['id'] for s in sections if set(db.loads(s['dependencies'],[]))&affected}-affected
        if not more:break
        affected.update(more)
    objects=[]
    def add(s,k,i):objects.append({'section_id':s,'kind':k,'object_id':i})
    tasks=checks.ownership(pid,list(a.values()))
    for s in sections:
        sid=s['id']
        if sid not in affected:continue
        for key in ('budget','context','export','citation_plan'):add(sid,key,sid)
        if s['current_revision_id']:add(sid,'manuscript',s['current_revision_id'])
        for c in db.rows('SELECT id FROM citation_claims WHERE project_id=? AND section_id=?',(pid,sid)):add(sid,'claim',c['id'])
        for t in tasks:
            if t['section_id']==sid:
                add(sid,'task',t['id'])
                for v in t['visual_ids']:add(sid,'visual',v)
    return {'changed_nodes':changed,'affected_section_ids':sorted(affected),'objects':objects,'requires_migration':bool(removed or migration),'removed_sections':sorted(removed),'rebuild_export':bool(changed)}

def conflicts(rid,data):
    by={n['id']:n for n in data['nodes']}
    return [dict(x,proposed=by.get(x['node_id'],{}).get(x['field'])) for x in locked(rid) if x['node_id'] not in by or db.dumps(by[x['node_id']].get(x['field']))!=x['locked_value_json']]

def baseline(pid,expected,proposed=None):
    actual=head(pid).get('draft_revision_id')
    if expected!=actual:
        base=db.one('SELECT content_json FROM outline_revisions WHERE project_id=? AND id=?',(pid,expected))
        raise HTTPException(409,{'code':'OUTLINE_BASE_CONFLICT','message':'其他编辑已推进版本，请比较后再保存','current_revision_id':actual,'base':content(base) if base else None,'current':content(row(pid,actual)) if actual else None,'proposed':proposed})

@router.post(PREFIX+'/drafts')
@db.atomic
def save_draft(pid:str,body:dict):
    parent=body.get('base_revision_id');data=checks.normalize(deepcopy(body.get('content',{})));baseline(pid,parent,data)
    data['protocol']='paper.outline.v1';bad=conflicts(parent,data)
    if bad:raise HTTPException(409,{'code':'OUTLINE_LOCK_CONFLICT','conflicts':bad})
    sid=body.get('requirement_snapshot_id') or create_snapshot(pid,{})['requirement_snapshot_id'];snap=snapshot(pid,sid)
    report=checks.check(pid,data,snap);rid=db.uid();prev=linked(pid) or linked(pid,'draft');imp=impact(pid,content(prev) if prev else {},data)
    imp['baseline']={s['id']:s['current_revision_id'] for s in checks.sections(pid)};imp['counter']=security.require_project(pid)['outline_revision']
    db.execute('INSERT INTO outline_revisions(id,project_id,parent_id,requirement_snapshot_id,source_kind,state,content_json,content_hash,check_json,impact_json,author_note,created_at,confirmed_at,projected_at,actor_id,based_project_counter,basis_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(rid,pid,parent,sid,str(body.get('source_kind','author')),'draft',db.dumps(data),h(data),db.dumps(report),db.dumps(imp),str(body.get('author_note','')),db.now(),None,None,str(body.get('actor_id','author')),imp['counter'],db.dumps(imp['baseline'])))
    for x in locked(parent):db.execute('INSERT INTO outline_locks VALUES(?,?,?,?,?,?,?,?)',(db.uid(),pid,rid,x['node_id'],x['field'],x['locked_value_json'],x['locked_by'],x['created_at']))
    db.execute('INSERT INTO outline_heads(project_id,draft_revision_id,draft_generation,updated_at) VALUES(?,?,1,?) ON CONFLICT(project_id) DO UPDATE SET draft_revision_id=excluded.draft_revision_id,draft_generation=draft_generation+1,updated_at=excluded.updated_at',(pid,rid,db.now()))
    return view(row(pid,rid))

@router.get(PREFIX+'/workspace')
@router.get(PREFIX)
def workspace(pid:str):
    p=security.require_project(pid);dr=linked(pid,'draft');blocks=checks.catalogue(pid);data=content(dr) if dr else checks.discover(pid);tasks=checks.ownership(pid,data['nodes']);info=checks.inputs(pid)
    frozen=snapshot(pid,dr['requirement_snapshot_id']) if dr else {}
    return {'project':{k:p[k] for k in ('id','title','paper_type','target_words','rule_package_id','outline_revision')},'head':head(pid),'draft':view(dr),'confirmed':view(linked(pid,'confirmed')),'projected':view(linked(pid)),
        'basis':info,'blocks':blocks,'changes':[k for k,v in info.items() if dr and frozen.get(k)!=v],'candidate':data,'blocks':blocks,'headings':[b for b in blocks if b['type']=='heading'],'sections':checks.sections(pid),'tasks':tasks,'unmapped_tasks':[t['id'] for t in tasks if not t['outline_node_id']],
        'history':db.rows('SELECT id,parent_id,state,created_at,source_kind,author_note,requirement_snapshot_id FROM outline_revisions WHERE project_id=? ORDER BY rowid DESC',(pid,)),
        'plans':db.rows('SELECT id,state,mode,content_hash,outline_revision_id,created_at,accepted_at FROM paper_plan_revisions WHERE project_id=? ORDER BY rowid DESC LIMIT 20',(pid,)),
        'executions':db.rows('SELECT e.task_id,e.outline_revision_id,e.plan_revision_id,t.status,e.state FROM writing_execution_snapshots e JOIN tasks t ON t.id=e.task_id WHERE e.project_id=? ORDER BY e.rowid DESC',(pid,)),
        'reviews':db.rows("SELECT * FROM outline_review_items WHERE project_id=? AND state='pending'",(pid,))}

@router.get(PREFIX+'/revisions/{revision_id}')
def get_revision(pid:str,revision_id:str):
    r=view(row(pid,revision_id));r['requirements']=snapshot(pid,r['requirement_snapshot_id']);r['migrations']=db.rows('SELECT id,state,preview_hash FROM outline_migrations WHERE target_outline_revision_id=?',(revision_id,));return r

def recheck(pid,r):
    snap=snapshot(pid,r['requirement_snapshot_id']);report=checks.check(pid,content(r),snap);current=checks.inputs(pid)
    for k in current:
        if k!='research' and current[k]!=snap.get(k):
            finding={'code':'OUTLINE_REQUIREMENT_DRIFT','message':'要求依据变化，请重新保存草稿并复核 '+k,'severity':'blocker'}
            report['blocking'].append(finding);report['findings'].append(finding);report['valid']=False
    return report

@router.post(PREFIX+'/revisions/{revision_id}/check')
@db.atomic
def check_revision(pid:str,revision_id:str):
    r=row(pid,revision_id);report=recheck(pid,r)
    if r['state'] in ('draft','checked'):db.execute('UPDATE outline_revisions SET state=?,check_json=? WHERE id=?',('checked' if report['valid'] else 'draft',db.dumps(report),revision_id))
    return {'revision_id':revision_id,**report}

@router.post(PREFIX+'/revisions/{revision_id}/confirm')
@db.atomic
def confirm_revision(pid:str,revision_id:str,body:dict):
    baseline(pid,body.get('base_revision_id'));r=row(pid,revision_id)
    if revision_id!=head(pid)['draft_revision_id'] or r['state']!='checked':raise HTTPException(409,'请先检查当前草稿')
    report=recheck(pid,r)
    if not report['valid']:raise HTTPException(422,{'code':'OUTLINE_CHECK_BLOCKED','findings':report['blocking']})
    db.execute("UPDATE outline_revisions SET state='superseded' WHERE project_id=? AND state IN ('confirmed','projected')",(pid,))
    db.execute("UPDATE outline_revisions SET state='confirmed',confirmed_at=?,check_json=? WHERE id=?",(db.now(),db.dumps(report),revision_id))
    db.execute('UPDATE outline_heads SET confirmed_revision_id=?,generation=generation+1,updated_at=? WHERE project_id=?',(revision_id,db.now(),pid))
    for x in view(r)['impact']['objects']:db.execute('INSERT OR IGNORE INTO outline_review_items(project_id,revision_id,section_id,kind,object_id) VALUES(?,?,?,?,?)',(pid,revision_id,x['section_id'],x['kind'],x['object_id']))
    return view(row(pid,revision_id))

@router.post(PREFIX+'/revisions/{revision_id}/locks')
@db.atomic
def locks(pid:str,revision_id:str,body:dict):
    baseline(pid,revision_id);nodes={x['id']:x for x in content(row(pid,revision_id))['nodes']}
    for x in body.get('locks',[]):
        nid=x.get('node_id');field=x.get('field')
        if nid not in nodes or field not in LOCK_FIELDS:raise HTTPException(422,'锁定节点或字段无效')
        if x.get('unlock') is True:db.execute('DELETE FROM outline_locks WHERE outline_revision_id=? AND node_id=? AND field=?',(revision_id,nid,field))
        else:db.execute('INSERT OR REPLACE INTO outline_locks VALUES(?,?,?,?,?,?,?,?)',(db.uid(),pid,revision_id,nid,field,db.dumps(nodes[nid].get(field)),str(body.get('locked_by','作者')),db.now()))
    return locked(revision_id)

@router.post(PREFIX+'/revisions/{revision_id}/impact')
def impact_revision(pid:str,revision_id:str,body:dict):
    r=row(pid,revision_id);old=r if body.get('content') else (row(pid,r['parent_id']) if r['parent_id'] else None)
    result=impact(pid,content(old) if old else {},checks.normalize(body.get('content') or content(r)))
    return {**result,'preview_hash':h(result)}

@router.post(PREFIX+'/revisions/{revision_id}/rollback')
@db.atomic
def rollback(pid:str,revision_id:str,body:dict):
    old=view(row(pid,revision_id));data=old['content'];active={s['id']:s for s in checks.sections(pid)};blocks={b['node_id']:b for b in checks.catalogue(pid) if b['type']=='heading'};compat=[]
    for n in data['nodes']:
        sid=n.get('section_id');s=active.get(sid);anchor=n.get('heading_node_id')
        if n['binding_type']=='section_root':
            compat.append({'section_id':sid,'state':'compatible' if s else 'needs_migration','current':s and s['current_revision_id'],'historical':old['impact'].get('projected_revisions',{}).get(sid),'budget_delta':n['planned_words']-(s or {}).get('target_words',0)})
            if not s:n.pop('section_id',None)
        elif anchor in blocks:n.update(section_id=blocks[anchor]['section_id'],heading_revision_id=blocks[anchor]['revision_id'])
        else:n.update(binding_type='planned_heading',heading_node_id=None,heading_revision_id=None,section_id=None)
    current_id=head(pid).get('draft_revision_id');current_content=content(row(pid,current_id)) if current_id else {}
    report=checks.check(pid,data,snapshot(pid,old['requirement_snapshot_id']))
    report['valid']=False;report['blocking'].append({'code':'OUTLINE_ROLLBACK_REQUIRES_REVIEW','message':'回退仅生成候选草稿，必须重新检查和作者确认后才可投影','severity':'blocker'});report['findings'].extend(report['blocking'][-1:])
    return save_draft(pid,{'base_revision_id':current_id,'requirement_snapshot_id':old['requirement_snapshot_id'],'content':data,'source_kind':'rollback','author_note':'从历史版本生成的回退候选；需重新检查与确认。'})

@router.get(PREFIX+'/revisions/{revision_id}/export')
def export(pid:str,revision_id:str,format:str='json'):
    r=get_revision(pid,revision_id)
    if format=='json':return r
    if format!='md':raise HTTPException(422,'仅支持 md 或 json')
    lines=['# '+r['requirements']['title'],'提纲版本 '+revision_id+' · '+r['state'],'要求快照 '+r['requirement_snapshot_id']]
    for q in r['content']['research_questions']:lines.append('- '+q['id']+' '+q.get('text',q.get('question','')))
    for n in r['content']['nodes']:
        lines+=['','## '+n['title'],n['purpose']]
        for key,label in [('id','标识'),('parent_id','父级'),('scope_out','范围外'),('required_claims','论点'),('research_question_ids','研究问题'),('evidence_requirements','证据'),('planned_outputs','产出'),('planned_words','字数'),('owner_note','作者备注')]:lines.append('- '+label+' '+db.dumps(n.get(key)))
        lines.append('- 就绪情况 '+db.dumps(r['check']['readiness'].get(n['id'])))
    lines+=['','## 检查报告',*[x['message'] for x in r['check']['findings']]]
    return PlainTextResponse('\n'.join(lines),media_type='text/markdown',headers={'Content-Disposition':f'attachment; filename="outline-{revision_id}.md"'})

@router.post(PREFIX+'/ai-candidates')
def create_ai_candidate(pid:str,body:dict):
    security.require_project(pid)
    if body.get('confirm_model_call') is not True:raise HTTPException(422,{'code':'OUTLINE_AI_CONFIRMATION_REQUIRED','message':'AI 提纲建议会调用模型，请显式确认后再提交'})
    from . import tasks
    task=tasks.enqueue(pid,'outline_candidate_v2',{'author_requested':True,'base_outline_revision_id':head(pid).get('draft_revision_id'),'instruction':str(body.get('instruction',''))[:4000]})
    return task

@router.post(PREFIX+'/ai-candidates/{task_id}/adopt')
@db.atomic
def adopt_ai_candidate(pid:str,task_id:str,body:dict):
    security.require_project(pid)
    task=db.one("SELECT * FROM tasks WHERE id=? AND project_id=? AND kind='outline_candidate_v2'",(task_id,pid))
    if not task or task['status']!='succeeded':raise HTTPException(409,'AI 提纲候选尚未完成或不存在')
    result=db.loads(task['result'],{});candidate=result.get('content')
    if not candidate or result.get('protocol')!='outline.candidate.v2':raise HTTPException(422,'任务结果不是版本化 AI 提纲候选')
    expected=body.get('base_revision_id')
    if expected!=head(pid).get('draft_revision_id'):raise HTTPException(409,{'code':'OUTLINE_BASE_CONFLICT','message':'候选生成期间草稿已变化，请重新比较后再采用'})
    report=checks.check(pid,candidate,snapshot(pid,body.get('requirement_snapshot_id') or create_snapshot(pid,{})['requirement_snapshot_id']))
    value=checks.normalize(candidate);value['conflicts']=value.get('conflicts',[])
    return save_draft(pid,{'base_revision_id':expected,'requirement_snapshot_id':body.get('requirement_snapshot_id'),'content':value,'source_kind':'ai_candidate','author_note':'AI 候选已由作者选择采用为草稿；检查结果须另行复核。'})

from . import outline_projection, outline_candidates, outline_execution
router.include_router(outline_projection.router)
router.include_router(outline_candidates.router)
router.include_router(outline_execution.router)
