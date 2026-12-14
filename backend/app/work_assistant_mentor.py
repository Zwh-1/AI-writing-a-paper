"""Mentor feedback remains an author-reviewed workflow over immutable revisions."""
import difflib
import re
from fastapi import HTTPException
from pydantic import Field
from typing import Literal
from . import db, security
from .resource_contracts import WriteContract, Identifier
from .knowledge_lineage import digest
from . import work_assistant_store as store

class Import(WriteContract):
    text: str = Field(default='', max_length=30000)
    file_id: Identifier | None = None
    section_id: Identifier | None = None
    priority: Literal['high','normal','low'] = 'normal'
    criteria: str = Field(default='', max_length=4000)

class Transition(WriteContract):
    expected_stamp: str
    action: Literal['plan','ready','confirm','reopen','dismiss']
    resolution: str = Field(default='', max_length=4000)
    criteria: str = Field(default='', max_length=4000)
    priority: Literal['high','normal','low'] = 'normal'
    section_id: Identifier | None = None
    expected_revision_id: Identifier | None = None


def item(pid,row):
    meta=store.get(pid,'mentor',row['id'],{})
    section=db.one('SELECT * FROM sections WHERE id=? AND project_id=?',(row['section_id'],pid)) if row['section_id'] else None
    current=section['current_revision_id'] if section else None
    baseline=meta.get('baseline_revision_id')
    before=db.one('SELECT text FROM revisions WHERE id=?',(baseline,)) if baseline else None
    after=db.one('SELECT text FROM revisions WHERE id=?',(current,)) if current else None
    old_text=(before or {}).get('text','');new_text=(after or {}).get('text','')
    # Exact revisions identify the comparison; large diffs are explicitly bounded.
    diff=list(difflib.unified_diff(old_text.splitlines(),new_text.splitlines(),fromfile='修改前',tofile='当前正文',lineterm=''))
    output={**row,**meta,'section_title':section['title'] if section else '未关联章节',
            'current_revision_id':current,'changed':bool(current and current!=baseline),
            'diff':'\n'.join(diff[:300]),'diff_truncated':len(diff)>300,
            'confirmation_current':bool(current and meta.get('confirmed_revision_id')==current),
            'baseline_available':bool(before)}
    output['stamp']=digest([row,meta,current])
    return output


def listing(pid):
    security.require_project(pid)
    return {'items':[item(pid,r) for r in db.rows('SELECT * FROM mentor_tasks WHERE project_id=? ORDER BY created_at DESC,id',(pid,))]}


@db.atomic
def ingest(pid,body):
    security.require_project(pid)
    text=body.text.strip();annotations=[];original=None
    if body.section_id:store.section(pid,body.section_id)
    if body.file_id:
        original=store.original(pid,body.file_id)
        if original['role']!='supervisor':raise HTTPException(422,'请先把导师反馈文件用途确认为导师意见')
        from .work_assistant_feedback import comments
        annotations=comments(original)
        pages=db.rows("SELECT text FROM pages WHERE file_id=? AND review_state!='not_applicable' ORDER BY page_number",(body.file_id,)) if not annotations else []
        extracted='\n'.join(a['text'] for a in annotations) if annotations else '\n'.join(p['text'] for p in pages)
        if len(extracted)>30000:raise HTTPException(422,'反馈原文超过3万字，请选择一段反馈后粘贴导入')
        text='\n'.join(v for v in (text,extracted.strip()) if v)
    if not text or len(text)>30000:raise HTTPException(422,'请粘贴反馈内容，或等待反馈文件解析完成')
    chunks=[re.sub(r'^\s*(?:[-*•]|\d+[.、)）])\s*','',v).strip() for v in re.split(r'\n+',text)]
    chunks=[v for v in chunks if v]
    if len(chunks)>100:raise HTTPException(422,'一次最多拆分100条意见，请分批导入')
    if any(len(v)>6000 for v in chunks):raise HTTPException(422,'单条意见超过6000字，请按段拆分')
    key=digest([chunks,body.section_id,body.file_id,body.priority,body.criteria])
    previous=store.get(pid,'mentor_import',key)
    if previous:return previous
    section=store.section(pid,body.section_id) if body.section_id else None
    identities=[]
    for index,comment in enumerate(chunks):
        identity=db.uid()
        db.execute('INSERT INTO mentor_tasks VALUES(?,?,?,?,?,?,?)',(identity,pid,body.section_id,comment,'open','',db.now()))
        store.put(pid,'mentor',identity,{'priority':body.priority,'criteria':body.criteria,
                  'baseline_revision_id':section['current_revision_id'] if section else None,
                  'source_file_id':body.file_id,'source_sha256':original['sha256'] if original else None,
                  'source_comment_id':annotations[index]['id'] if annotations and not body.text.strip() and index<len(annotations) else None,
                  'updated_at':db.now()})
        identities.append(identity)
    result={'ids':identities,'count':len(identities)}
    store.put(pid,'mentor_import',key,result)
    db.audit(pid,'assistant_mentor_imported',{'task_ids':identities,'file_id':body.file_id})
    return result


@db.atomic
def transition(pid,identity,body):
    security.require_project(pid)
    row=db.one('SELECT * FROM mentor_tasks WHERE id=? AND project_id=?',(identity,pid))
    if not row:raise HTTPException(404,'修改意见不存在或不属于当前项目')
    previous=item(pid,row)
    if previous['stamp']!=body.expected_stamp:raise HTTPException(409,'意见或正文已变化，请重新核对当前版本')
    meta=store.get(pid,'mentor',identity,{})
    sid=body.section_id or row['section_id'];section=store.section(pid,sid) if sid else None
    current=section['current_revision_id'] if section else None
    if sid!=row['section_id']:
        meta['baseline_revision_id']=current
        meta.pop('confirmed_revision_id',None)
    elif 'baseline_revision_id' not in meta:meta['baseline_revision_id']=current
    criteria=body.criteria.strip() or meta.get('criteria','')
    if body.action in ('ready','confirm'):
        if not section or not current:raise HTTPException(422,'请先关联已有正文的章节')
        if body.expected_revision_id!=current:raise HTTPException(409,'正文版本已变化，请重新查看差异')
        if not criteria or not body.resolution.strip():raise HTTPException(422,'请填写验收条件与处理说明')
        if current==meta.get('baseline_revision_id'):raise HTTPException(422,'关联章节还没有新版本，请修改正文后再提交核对')
    if body.action=='dismiss' and not body.resolution.strip():raise HTTPException(422,'暂不处理需要填写理由')
    if body.action=='confirm':
        if row['status']!='candidate_ready' or meta.get('candidate_revision_id')!=current:
            raise HTTPException(409,'请先将当前正文标记为待确认，再核对并确认解决')
        meta['confirmed_revision_id']=current
    if body.action=='ready':meta['candidate_revision_id']=current
    if body.action in ('reopen','plan','dismiss'):meta.pop('confirmed_revision_id',None)
    status={'plan':'planned','ready':'candidate_ready','confirm':'rechecked','reopen':'open','dismiss':'dismissed'}[body.action]
    meta.update(criteria=criteria,priority=body.priority,updated_at=db.now())
    store.put(pid,'mentor',identity,meta)
    db.execute('UPDATE mentor_tasks SET section_id=?,status=?,resolution=? WHERE id=?',(sid,status,body.resolution,identity))
    db.audit(pid,'assistant_mentor_transition',{'mentor_id':identity,'action':body.action,'revision_id':current})
    return item(pid,db.one('SELECT * FROM mentor_tasks WHERE id=?',(identity,)))
