from contextlib import contextmanager
from contextvars import ContextVar
"""Commit editable source state, its history and derived evidence together."""
from fastapi import HTTPException
from . import db, documents, parsers, security


def file_record(fid):
    row=db.one('SELECT * FROM files WHERE id=?',(fid,))
    if not row:raise HTTPException(404,'文件不存在')
    return row


def source_kind(role):
    return {'rules':'rule_candidate','example':'example','draft':'commentary','supervisor':'commentary'}.get(role,'evidence')


@db.atomic
def patch_file(fid,values):
    previous=file_record(fid)
    changes={key:value for key,value in values.items() if value!=previous[key]}
    if not changes:return previous
    if changes.get('active') == 0 and previous['id'] not in _MANAGED_DEACTIVATION.get():
        from .literature_library import managed
        if managed(previous):
            raise HTTPException(409, '管理式文献须通过影响预览与确认流程停用')
    db.execute('UPDATE files SET '+','.join(key+'=?' for key in changes)+' WHERE id=?',(*changes.values(),fid))
    if 'role' in changes:
        db.execute('UPDATE sources SET kind=? WHERE file_id=? AND kind=?',
                   (source_kind(changes['role']),fid,source_kind(previous['role'])))
    from .reference_knowledge import sync_document
    from .knowledge_lineage import changed,access_changed
    sync_document(fid)
    if {'role','active'} & changes.keys():changed(previous['project_id'],'file',fid,'原件用途或有效状态变化')
    if 'egress' in changes:access_changed(previous['project_id'],fid)
    documents.fact_changed(previous['project_id'],fid)
    db.audit(previous['project_id'],'file_updated',{'file_id':fid,'previous':previous,'changes':changes})
    return file_record(fid)


@db.atomic
def review_page(page_id,values):
    previous=db.one('SELECT * FROM pages WHERE id=?',(page_id,))
    if not previous:raise HTTPException(404,'页面不存在')
    original=file_record(previous['file_id'])
    state=values.get('review_state',previous['review_state'])
    note=values.get('review_note',previous['review_note'])
    if state=='not_applicable' and not note.strip():raise HTTPException(422,'排除页面需要填写理由')
    transcript=values.get('transcript','').strip()
    inserted=False
    if transcript and not db.one("SELECT id FROM sources WHERE page_id=? AND method='manual' AND text=?",(page_id,transcript)):
        sid=db.uid()
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',
            (sid,original['id'],page_id,db.dumps({'kind':'manual_transcript','page':previous['page_number']}),
             transcript,transcript,source_kind(original['role']),'manual',int(state=='reviewed')))
        db.execute('INSERT INTO source_fts VALUES(?,?)',(sid,parsers.tokens(transcript)))
        db.execute('UPDATE pages SET text=text||? WHERE id=?',('\n[人工核对转录]\n'+transcript,page_id))
        inserted=True
    db.execute('UPDATE pages SET review_state=?,review_note=? WHERE id=?',(state,note,page_id))
    from .document_observations import current_source_sql
    db.execute('UPDATE sources AS s SET verified=? WHERE page_id=? AND '+current_source_sql(),(int(state=='reviewed'),page_id))
    from .reference_knowledge import sync_document
    sync_document(original['id'])
    if inserted or state=='not_applicable' or previous['review_state']=='not_applicable':
        from .knowledge_lineage import changed
        changed(original['project_id'],'file',original['id'],'原页转录或适用范围变化')
    db.audit(original['project_id'],'page_reviewed',{'page_id':page_id,'state':state,'transcript_added':inserted})


def validate_fact_links(pid,values):
    if values.get('artifact_id') and not db.one('SELECT id FROM artifacts WHERE id=? AND project_id=?',(values['artifact_id'],pid)):
        raise HTTPException(422,'研究产物不属于当前项目')
    for sid in values.get('source_ids',[]):
        if not db.one('SELECT s.id FROM sources s JOIN files f ON f.id=s.file_id WHERE s.id=? AND f.project_id=?',(sid,pid)):
            raise HTTPException(422,'来源不属于项目')


@db.atomic
def save_fact(pid,values,fid=None):
    security.require_project(pid)
    validate_fact_links(pid,values)
    stamp=db.now()
    if fid:
        previous=db.one('SELECT * FROM facts WHERE id=? AND project_id=?',(fid,pid))
        if not previous:raise HTTPException(404,'事实不存在')
        changes={key:(db.dumps(value) if key=='source_ids' else value) for key,value in values.items()}
        changes={key:value for key,value in changes.items() if previous[key]!=value}
        if not changes:return previous
        db.execute('INSERT INTO fact_revisions VALUES(?,?,?,?)',(db.uid(),fid,db.dumps(previous),stamp))
        db.execute('UPDATE facts SET '+','.join(key+'=?' for key in changes)+',revision=revision+1,updated_at=? WHERE id=?',
                   (*changes.values(),stamp,fid))
    else:
        fid=db.uid()
        db.execute('INSERT INTO facts(id,project_id,label,statement,status,verification,source_ids,artifact_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
            (fid,pid,values['label'],values['statement'],values['status'],values['verification'],db.dumps(values['source_ids']),values['artifact_id'],stamp,stamp))
    from .writing_agent.evidence import sync_fact
    sync_fact(pid,fid)
    documents.fact_changed(pid,fid)
    if 'previous' in locals():
        from .knowledge_lineage import changed
        changed(pid,'fact',fid,'研究事实已修改，复用内容需复查')
    db.audit(pid,'fact_updated' if 'previous' in locals() else 'fact_created',{'fact_id':fid})
    return db.one('SELECT * FROM facts WHERE id=?',(fid,))
_MANAGED_DEACTIVATION = ContextVar('managed_literature_deactivation', default=frozenset())

@contextmanager
def managed_deactivation(fid):
    current = _MANAGED_DEACTIVATION.get()
    token = _MANAGED_DEACTIVATION.set(current | {fid})
    try:
        yield
    finally:
        _MANAGED_DEACTIVATION.reset(token)
