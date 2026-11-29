"""Shared learning policy and authority boundaries; no model calls at capture."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import datetime, timezone
import re
from fastapi import HTTPException
from . import db,security

VERSION='memory.learning.v1'
DEFAULT={'enabled':True,'capture_episodes':True,'auto_local':True,'model_enabled':False,
         'batch_size':16,'max_input_bytes':16000,'max_model_calls':1,'review_days':30}
_INTERNAL=ContextVar('memory_learning_internal',default=False)
NEW_KINDS={'episode','procedural_experience'}
METADATA={'schema','origin','applicability','lifecycle','conflict_status','validation',
          'review_after','episode_key','outcome','topic','independent_case_count','file_ids'}

@contextmanager
def internal():
    token=_INTERNAL.set(True)
    try:yield
    finally:_INTERNAL.reset(token)

def policy(pid):
    security.require_project(pid)
    saved=db.setting('memory_learning_policy:'+pid,{})
    return {**DEFAULT,**{key:value for key,value in saved.items() if key in DEFAULT}} if isinstance(saved,dict) else dict(DEFAULT)

@db.atomic
def save_policy(pid,body):
    if not isinstance(body,dict) or set(body)-set(DEFAULT):raise HTTPException(422,'记忆学习策略字段无效')
    previous=policy(pid)
    value={**previous,**body}
    for key in ('enabled','capture_episodes','auto_local','model_enabled'):
        if type(value[key]) is not bool:raise HTTPException(422,'记忆学习开关须为布尔值')
    for key,lo,hi in (('batch_size',1,100),('max_input_bytes',2000,64000),('max_model_calls',1,3),('review_days',1,365)):
        if type(value[key]) is not int or not lo<=value[key]<=hi:raise HTTPException(422,'记忆学习参数超范围：'+key)
    if value!=previous:
        from . import memory_store
        db.set_setting('memory_learning_policy:'+pid,value)
        db.execute('INSERT INTO memory_events VALUES(?,?,?,?,?,?,?,?,?,?)',
            (memory_store.watermark(pid)+1,db.uid(),pid,None,0,'learning_policy','local_author',db.uid(),db.dumps(value),db.now()))
        dirty(pid)
        db.audit(pid,'memory_learning_policy_saved',value)
    return value

def classification(kind):
    return {'author_decision':'author_intent','chapter_navigation':'derived_navigation',
            'episode':'historical_episode','procedural_experience':'conditional_procedure'}.get(kind,'unverified_working_memory')

def redact(text):
    value=security.redact_text(str(text))
    value=re.sub(r'(?i)(api[_ -]?key|authorization|password|secret|token)\s*[:=]\s*[^\s,;]+',r'\1=[REDACTED]',value)
    return re.sub(r'\bsk-[A-Za-z0-9_-]{12,}\b','[REDACTED]',value)

def fingerprint(pid,data):
    from .memory_store import digest
    return digest([pid,data.get('memory_kind'),data.get('subject'),data.get('text')])

def derivation_fingerprint(pid,data):
    refs=data.get('source_refs') or []
    if data.get('memory_kind')!='procedural_experience' or not refs:return None
    from .memory_store import digest
    sources=sorted({(ref.get('type'),ref.get('id'),ref.get('version')) for ref in refs})
    return digest([pid,'procedure_derivation_sources',sources])

def content_key(pid,data):
    import unicodedata
    from .memory_store import command_hash
    text=re.sub(r'\s+','',unicodedata.normalize('NFKC',data.get('text',''))).casefold()
    return command_hash([pid,'memory_content_v2',data.get('memory_kind'),text,data.get('scope',{'kind':'project'}),data.get('applicability',{})])

def suppressed(pid,data):
    stamps=[fingerprint(pid,data),content_key(pid,data)]
    for stamp in stamps:
        blocked=db.one('SELECT record_id FROM memory_suppressions WHERE project_id=? AND fingerprint=?',(pid,stamp))
        if not blocked:continue
        original=db.one('SELECT data FROM studio_records WHERE id=? AND project_id=?',(blocked['record_id'],pid))
        if original:
            old=db.loads(original['data'],{})
            if old.get('scope',{'kind':'project'})!=data.get('scope',{'kind':'project'}) or (data.get('applicability') and old.get('applicability',{})!=data.get('applicability',{})):continue
        return True
    return False

def suppress(pid,row,reason='author_forget'):
    # Source-combination keys only fence automatic re-derivation, never other live knowledge.
    for stamp in (fingerprint(pid,row['data']),content_key(pid,row['data']),derivation_fingerprint(pid,row['data'])):
        if stamp:db.execute('INSERT OR IGNORE INTO memory_suppressions VALUES(?,?,?,?,?)',(pid,stamp,row['id'],reason,db.now()))
    if row['data'].get('episode_key'):
        from .memory_store import digest
        db.execute('INSERT OR IGNORE INTO memory_suppressions VALUES(?,?,?,?,?)',(pid,digest([pid,'episode_key',row['data']['episode_key']]),row['id'],reason,db.now()))

def topic(pid,row):
    saved=db.one('SELECT topic FROM memory_metadata WHERE project_id=? AND record_id=?',(pid,row['id']))
    return saved['topic'] if saved else row['data'].get('topic',row['data'].get('memory_kind','workflow'))


def dirty(pid):
    db.execute('INSERT INTO memory_learning_dirty(project_id,updated_at) VALUES(?,?) ON CONFLICT(project_id) '
               'DO UPDATE SET generation=generation+1,updated_at=excluded.updated_at',(pid,db.now()))

def applicability(pid,row,task=None,operation=None):
    data=row['data']
    if suppressed(pid,data):return 'suppressed'
    if data.get('lifecycle') in ('retracted','archived'):return data['lifecycle']
    if data.get('conflict_status')=='unresolved':return 'conflict'
    at=data.get('review_after')
    if at:
        try:
            when=datetime.fromisoformat(at)
            if when.tzinfo is None:when=when.replace(tzinfo=timezone.utc)
            if when<=datetime.now(timezone.utc):return 'review_due'
        except (ValueError,TypeError):return 'invalid'
    conditions=data.get('applicability') or {}
    body=db.loads((task or {}).get('payload'),{}) if isinstance((task or {}).get('payload'),str) else (task or {}).get('payload',{}) or {}
    op=operation or body.get('operation')
    if conditions.get('operations') and op not in conditions['operations']:return 'scope_mismatch'
    versions=conditions.get('protocol_versions') or {}
    if versions:
        from .ai_runtime.policy import frozen
        actual=frozen(task) if task else {}
        for key,expected in versions.items():
            if actual.get(key)!=expected and body.get(key)!=expected:return 'scope_mismatch'
    if conditions.get('snapshot_id'):
        current=db.one('SELECT target_snapshot_id FROM writing_project_state WHERE project_id=?',(pid,))
        if not current or current['target_snapshot_id']!=conditions['snapshot_id']:return 'stale'
    if data.get('memory_kind')=='procedural_experience':
        check=db.one("SELECT status FROM memory_validations WHERE project_id=? AND record_id=? AND record_revision=? AND status IN ('reproduced','human_reviewed','contradicted','inconclusive') "
                     'ORDER BY rowid DESC LIMIT 1',(pid,row['id'],row['revision']))
        if not check or check['status'] not in ('reproduced','human_reviewed'):return 'unverified'
    return 'applicable'

def create(pid,kind,subject,text,*,refs=(),scope=None,metadata=None,active=False,key=None):
    from .project_memory import save_memory
    from . import research_records as records,memory_store
    if not isinstance(subject,str) or not 1<=len(subject.strip())<=200 or not isinstance(text,str) or not 1<=len(text.strip())<=6000:
        raise HTTPException(422,'原子记忆须保留完整内容，主题限200字、正文限6000字')
    body={'kind':kind,'subject':subject,'text':redact(text),
          'source_refs':list(refs),'scope':scope or {'kind':'project'},'candidate':not active}
    if key:body['idempotency_key']=key
    probe={'memory_kind':kind,'subject':body['subject'],'text':body['text'],'source_refs':list(refs),'scope':body['scope'],'applicability':(metadata or {}).get('applicability',{})}
    if suppressed(pid,probe):return None
    source_key=derivation_fingerprint(pid,probe)
    if (metadata or {}).get('origin',{}).get('actor_type')=='model' and source_key and db.one('SELECT 1 FROM memory_suppressions WHERE project_id=? AND fingerprint=?',(pid,source_key)):return None
    with internal():
        row=save_memory(pid,body)
        if key:
            current=records.get(pid,row['id'],'note')
            if current['data'].get('schema')=='memory.item.v3':return current
            row=current
        extra={k:deepcopy(v) for k,v in (metadata or {}).items() if k in METADATA}
        if 'file_ids' in extra:extra['file_ids']=sorted(set(extra['file_ids'])|set(row['data'].get('file_ids',[])))
        extra.update(schema='memory.item.v3',lifecycle='active' if active else 'candidate')
        if all(row['data'].get(k)==v for k,v in extra.items()):return row
        with memory_store.command('learning'):
            return records.save(pid,'note',{**row['data'],**extra},identity=row['id'],expected_revision=row['revision'])


def independent_cases(pid,identities):
    """Count root execution objectives, never summaries, retries or repeated refs."""
    seen=set();tasks=set();pending=list(identities)
    while pending and len(seen)<500:
        identity=pending.pop()
        if identity in seen:continue
        seen.add(identity)
        row=db.one("SELECT data FROM studio_records WHERE id=? AND project_id=? AND deleted_at IS NULL",(identity,pid))
        if not row:continue
        data=db.loads(row['data'],{})
        if data.get('memory_kind')=='episode' and (data.get('origin') or {}).get('task_id'):
            tasks.add(data['origin']['task_id'])
        pending.extend(ref['id'] for ref in data.get('source_refs',[]) if ref.get('type')=='note')
    return sorted(tasks)
