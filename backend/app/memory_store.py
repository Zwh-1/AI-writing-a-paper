"""Memory invariants and durable events over the existing versioned records."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from copy import deepcopy
import hashlib
import json
import re
import time
import unicodedata
from fastapi import HTTPException
from . import db, security

PROTOCOL='memory.context.v2'
GENERATOR='memory.extractive.v1'
KINDS={'author_decision','working_hypothesis','open_question','chapter_navigation','episode','procedural_experience'}
_COMMAND=ContextVar('memory_command',default=None)
FIELDS={'memory_kind','memory_state','subject','section_versions','binding_source_refs','priority',
        'classification','selection_version','superseded_by','use_for_writing','evidence','origin',
        'scope','confirmation','actor','source_event','source_refs'}
LINEAGE_FIELDS={'message_id','annotation_id','source_revision_id','file_ids','citations','source_ids','unit_id','parse_id','source_hash'}
FIELDS|=LINEAGE_FIELDS
from .memory_learning import METADATA
FIELDS|=METADATA


def digest(value):return hashlib.sha256(db.dumps(value).encode('utf-8')).hexdigest()


def command_hash(value):return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def conflict_key(data):
    text=data.get('subject','');text=text if isinstance(text,str) else ''
    subject=re.sub(r'\s+','',unicodedata.normalize('NFKC',text).casefold())
    scope=data.get('scope',{'kind':'project'})
    if not isinstance(scope,dict):scope={'kind':'project'}
    return (scope.get('kind'),scope.get('id'),subject,scope.get('message_id'))


@contextmanager
def command(action='save'):
    token=_COMMAND.set(action)
    try:yield
    finally:_COMMAND.reset(token)


def writer(function):
    @wraps(function)
    def guarded(pid,body,*args,**kwargs):
        with command(body.get('action','save')):return function(pid,body,*args,**kwargs)
    return guarded


def validate(data):
    if data.get('memory_kind') not in KINDS:raise HTTPException(422,'项目记忆类型无效')
    if data.get('memory_state') not in ('active','superseded','candidate'):raise HTTPException(422,'项目记忆状态无效')
    for field,maximum in (('subject',200),('text',6000)):
        if not isinstance(data.get(field),str) or not 1<=len(data[field].strip())<=maximum:
            raise HTTPException(422,'项目记忆字段无效：'+field)
    if data.get('priority','normal') not in ('required','preferred','normal'):raise HTTPException(422,'记忆优先级无效')
    versions=data.get('section_versions',{})
    if not isinstance(versions,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in versions.items()):
        raise HTTPException(422,'记忆章节版本无效')
    if not isinstance(data.get('source_refs',[]),list) or not isinstance(data.get('binding_source_refs',[]),list):
        raise HTTPException(422,'记忆来源范围无效')
    from .memory_learning import classification
    expected=classification(data['memory_kind'])
    if data.get('classification')!=expected or data.get('evidence') is not False or data.get('use_for_writing',False) is not False:
        raise HTTPException(422,'记忆属性不能升级为研究证据')
    scope=data.get('scope',{'kind':'project'})
    if not isinstance(scope,dict) or set(scope)-{'kind','id','message_id'} or scope.get('kind') not in ('project','section','conversation','task'):
        raise HTTPException(422,'记忆作用域无效')
    if scope['kind']!='project' and (not isinstance(scope.get('id'),str) or not scope['id']):raise HTTPException(422,'记忆作用域标识缺失')
    if scope['kind']=='project' and scope.get('id') is not None:raise HTTPException(422,'项目作用域使用当前项目，无需另填标识')
    if scope.get('message_id') is not None and (scope['kind']!='conversation' or not isinstance(scope['message_id'],str)):raise HTTPException(422,'临时记忆的消息范围无效')
    return data


def valid(data):
    try:validate(data);return True
    except (HTTPException,TypeError,KeyError):return False


def protect(kind,data,old=None,*,importing=False):
    """All record writers, including sync/restore, pass this before SQL."""
    if kind!='note':return data
    previous=(old or {}).get('data',{})
    if isinstance(previous,str):previous=db.loads(previous,{})
    was=bool(previous.get('memory_kind'));is_memory=bool(data.get('memory_kind'))
    if not was and not is_memory:return data
    if not _COMMAND.get() and not importing:
        if not was:raise HTTPException(422,'项目记忆须通过专用入口创建')
        # A normal note edit may change prose and may add inferred lineage
        # (extending provenance through the relation graph), never identity,
        # state or an already registered lineage value.
        if any(key in data and data[key]!=previous.get(key) and (previous.get(key) or key not in LINEAGE_FIELDS) for key in FIELDS):
            raise HTTPException(409,'请通过项目记忆入口修改类型、来源、状态或作用域')
        data={**deepcopy(previous),**{k:v for k,v in data.items() if k not in FIELDS or k in LINEAGE_FIELDS and not previous.get(k)}}
    if was:
        episode_update=_COMMAND.get()=='learning' and previous.get('memory_kind')==data.get('memory_kind')=='episode'
        for field in LINEAGE_FIELDS:
            if previous.get(field):
                if episode_update and field=='file_ids' and set(previous[field])<=set(data.get(field,[])):continue
                if field in data and data[field]!=previous[field]:raise HTTPException(409,'不能通过普通编辑解除已登记的派生来源：'+field)
                data={**data,field:deepcopy(previous[field])}
        old_bindings=previous.get('binding_source_refs',[])
        original=[ref for ref in previous.get('source_refs',[]) if ref not in old_bindings]
        if any((not any(r.get('type')==ref.get('type') and r.get('id')==ref.get('id') for r in data.get('source_refs',[]))) if episode_update else ref not in data.get('source_refs',[]) for ref in original):
            raise HTTPException(409,{'code':'MEMORY_PROVENANCE_REQUIRED','message':'不能通过删除来源引用解除保留内容的来源约束'})
        if previous.get('memory_state')=='superseded' and data.get('memory_state')=='active' and _COMMAND.get()!='restore':
            raise HTTPException(409,'被替代记忆须明确恢复，普通编辑不能重新激活')
    return validate(data)


def watermark(pid):
    row=db.one('SELECT COALESCE(MAX(sequence),0) AS value FROM memory_events WHERE project_id=?',(pid,))
    return row['value']


def changed(row,event_kind='saved',*,key=None,actor='local_author'):
    data=row['data'] if isinstance(row['data'],dict) else db.loads(row['data'],{})
    if row.get('kind')!='note' or not data.get('memory_kind'):return None
    db.execute('DELETE FROM memory_search_fts WHERE record_id=?',(row['id'],))
    if valid(data) and not row.get('deleted_at'):
        from .project_retrieval import tokens
        terms=' '.join(tokens(data['subject']+' '+data['text']))
        db.execute('INSERT INTO memory_search_fts(record_id,project_id,revision,terms) VALUES(?,?,?,?)',
                   (row['id'],row['project_id'],row['revision'],terms))
    key=key or f"record:{row['id']}:{row['revision']}:{event_kind}"
    packet={'memory_kind':data.get('memory_kind'),'priority':data.get('priority','normal'),
            'memory_state':data.get('memory_state'),'content_hash':digest(data),
            'deleted':bool(row.get('deleted_at')),'source_refs':data.get('source_refs',[])}
    db.execute('INSERT INTO memory_events(sequence,id,project_id,record_id,record_revision,event_kind,actor,idempotency_key,payload_json,created_at) '
               'VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,idempotency_key) DO NOTHING',
               (watermark(row['project_id'])+1,db.uid(),row['project_id'],row['id'],row['revision'],event_kind,actor,key,db.dumps(packet),db.now()))
    if valid(data) and not row.get('deleted_at'):
        db.execute("UPDATE memory_derivations SET state='superseded',lease_epoch=lease_epoch+1 WHERE record_id=? AND record_revision!=? AND state IN ('queued','running')",(row['id'],row['revision']))
        db.execute('INSERT INTO memory_derivations(id,project_id,record_id,record_revision,generator_version,input_hash,state,updated_at) '
                   "VALUES(?,?,?,?,?,?,'queued',?) ON CONFLICT(record_id,record_revision,generator_version) DO UPDATE SET "
                   "input_hash=excluded.input_hash,state='queued',lease_epoch=memory_derivations.lease_epoch+1,artifact_blob=NULL,updated_at=excluded.updated_at WHERE memory_derivations.input_hash!=excluded.input_hash",
                   (db.uid(),row['project_id'],row['id'],row['revision'],GENERATOR,digest(data),db.now()))
        for ref in data.get('source_refs',[]):
            db.execute('INSERT OR IGNORE INTO memory_dependencies VALUES(?,?,?,?,?,?,?)',
                       (row['project_id'],row['id'],row['revision'],'binding' if ref in data.get('binding_source_refs',[]) else 'provenance',ref['type'],ref['id'],ref['version']))
    elif row.get('deleted_at'):
        from .memory_learning import suppress
        suppress(row['project_id'],{**row,'data':data})
        db.execute("UPDATE memory_derivations SET state='superseded',lease_epoch=lease_epoch+1 WHERE record_id=?",(row['id'],))
    from .memory_learning import dirty
    dirty(row['project_id'])
    return watermark(row['project_id'])


def derive(pid,limit=32):
    """Deterministic, restartable extraction; no additional model requests."""
    completed=[]
    for _ in range(max(0,min(limit,100))):
        with db.transaction():
            job=db.one("SELECT * FROM memory_derivations WHERE project_id=? AND generator_version='memory.extractive.v1' AND (state='queued' OR state='running' AND lease_until<?) ORDER BY updated_at,id LIMIT 1",(pid,time.time()))
            if not job:break
            epoch=job['lease_epoch']+1
            db.execute("UPDATE memory_derivations SET state='running',lease_epoch=?,lease_until=? WHERE id=?",(epoch,time.time()+60,job['id']))
            row=db.one('SELECT * FROM studio_records WHERE id=? AND project_id=?',(job['record_id'],pid))
        data=db.loads(row['data'],{}) if row else {}
        artifact={'schema':GENERATOR,'source_record_id':job['record_id'],'source_revision':job['record_revision'],
                  'input_hash':job['input_hash'],'text':data.get('text',''),'source_refs':data.get('source_refs',[]),
                  'representation':'exact_atomic_memory','coverage':'complete','omissions':[],
                  'protected_numbers':re.findall(r'\d+(?:\.\d+)?(?:%|％)?',data.get('text','')),
                  'semantic_support':'not_granted','verification':'exact_text'}
        try:blob=security.put_blob(db.dumps(artifact).encode())
        except (OSError,ValueError) as error:
            with db.transaction():
                db.execute("UPDATE memory_derivations SET state='failed',error=?,lease_until=NULL,updated_at=? WHERE id=? AND lease_epoch=? AND state='running'",(security.redact(str(error)),db.now(),job['id'],epoch))
            continue
        with db.transaction() as connection:
            current=db.one('SELECT revision,data,deleted_at FROM studio_records WHERE id=?',(job['record_id'],))
            status='completed' if current and not current['deleted_at'] and current['revision']==job['record_revision'] and digest(db.loads(current['data'],{}))==job['input_hash'] else 'superseded'
            if status=='completed':
                from .resource_refs import validate as validate_refs
                try:
                    if not validate_refs(pid,data.get('source_refs',[]),allow_stale=True):status='superseded'
                    from .resource_refs import version_of
                    version_of(pid,'note',job['record_id'])
                except HTTPException:status='superseded'
            committed=connection.execute('UPDATE memory_derivations SET state=?,artifact_blob=?,lease_until=NULL,updated_at=? WHERE id=? AND lease_epoch=? AND state=\'running\'',(status,blob,db.now(),job['id'],epoch))
            if status=='completed' and committed.rowcount==1:completed.append(job['id'])
    return {'completed':completed,'model_calls':0,'watermark':watermark(pid)}


def invalidate(pid,kind,identity):
    if not db.one("SELECT name FROM sqlite_master WHERE name='memory_dependencies'"):return
    db.execute("UPDATE memory_derivations SET state='superseded',lease_epoch=lease_epoch+1 WHERE project_id=? AND (record_id,record_revision) IN (SELECT record_id,record_revision FROM memory_dependencies WHERE project_id=? AND target_type=? AND target_id=?)",(pid,pid,kind,identity))
    db.execute("UPDATE context_artifacts SET state='stale' WHERE project_id=? AND EXISTS(SELECT 1 FROM json_each(context_artifacts.source_refs_json) r WHERE json_extract(r.value,'$.type')=? AND json_extract(r.value,'$.id')=?)",(pid,kind,identity))


def applicable(data,section_id=None,task=None,conversation_id=None):
    scope=data.get('scope',{'kind':'project'})
    value={'section':section_id,'task':(task or {}).get('id'),'conversation':conversation_id}
    matched=scope.get('kind')=='project' or scope.get('id')==value.get(scope.get('kind'))
    if matched and scope.get('message_id'):
        body=(task or {}).get('payload',{}) or {}
        if isinstance(body,str):body=db.loads(body,{})
        return body.get('message_id')==scope['message_id']
    return matched


def backfill(pid,rows):
    indexed={r['record_id']:int(r['revision']) for r in db.rows('SELECT record_id,revision FROM memory_search_fts WHERE project_id=?',(pid,))}
    for row in rows:
        if valid(row['data']) and indexed.get(row['id'])!=row['revision']:changed(row,'indexed',actor='migration')


def matches(pid,query):
    from .project_retrieval import tokens,expression
    words=tokens(query,query=True)
    if not words:return None
    found=set()
    for at in range(0,len(words),32):
        expr=expression(words[at:at+32])
        found.update(r['record_id'] for r in db.rows('SELECT record_id FROM memory_search_fts WHERE memory_search_fts MATCH ? AND project_id=?',('terms:('+expr+')',pid)))
    return found


@db.atomic
def capture_message(pid,message,*,section_id=None,actor='local_author',source_kind='message'):
    """Only explicit, unquoted user commands become active author decisions."""
    data=message['data']
    if data.get('role')!='user':return []
    from . import project_memory
    from .resource_refs import make
    result=[];fenced=False
    for line in data.get('text','').splitlines():
        text=line.strip()
        if text.startswith('```'):fenced=not fenced;continue
        if fenced or text.startswith(('>','“','"','「','不要记住','请不要记住','不用记住')):continue
        forget=re.match(r'^(?:请)?(?:忘记|忘掉|删除记忆)(?:[：:]|\s)?(.+)$',text)
        if forget and actor=='local_author':
            target=forget.group(1).strip().strip('“”"「」')
            targets=[{**raw,'data':db.loads(raw['data'],{})} for raw in db.rows("SELECT * FROM studio_records WHERE project_id=? AND kind='note' AND deleted_at IS NULL AND json_extract(data,'$.memory_kind') IS NOT NULL AND (json_extract(data,'$.subject')=? OR json_extract(data,'$.text')=?)",(pid,target,target))]
            for row in targets:
                if row['data'].get('text')==target or row['data'].get('subject')==target:
                    scope=row['data'].get('scope',{'kind':'project'})
                    if scope.get('kind')=='project' or scope.get('kind')=='conversation' and scope.get('id')==message['owner_id']:
                        project_memory.remove(pid,row['id'],row['revision'])
            continue
        explicit=re.match(r'^(?:请)?(?:记住|以后均使用|今后一律使用)(?:[：:,，]|\s)?(.+)$',text)
        if not explicit:explicit=re.match(r'^(?:请)?更正(?:[：:]|\s)(.+)$',text)
        correction=re.match(r'^(?:请)?将[“"「]?(.+?)[”"」]?更正为[“"「]?(.+?)[”"」]?[。！!]?$',text)
        if not explicit and not correction:continue
        content=explicit.group(1).strip() if explicit else correction.group(2).strip()
        if not 1<=len(content)<=6000:continue
        scope={'kind':'project'}
        if any(word in text for word in ('本次','本段','仅此','暂时')):
            if source_kind!='message':continue  # Already carried in that writing task's exact instruction.
            scope={'kind':'conversation','id':message['owner_id'],'message_id':message['id']}
        if '本章' in text and section_id:scope={'kind':'section','id':section_id}
        supersedes=[]
        if correction:
            previous=correction.group(1).strip('“”"「」')
            supersedes=[r['id'] for r in project_memory._entries(pid,include_episodes=False) if r['data'].get('text')==previous and r['data'].get('memory_state')=='active' and r['data'].get('scope',{'kind':'project'})==scope]
        subject='作者纠正：'+correction.group(1).strip('“”"「」')[:80] if correction else '作者要求'
        if supersedes:subject=next(r['data']['subject'] for r in project_memory._entries(pid,include_episodes=False) if r['id']==supersedes[0])
        else:subject+='：'+content[:80]
        key='message:'+message['id']+':'+digest(text)
        existing=next((row for row in project_memory._entries(pid,include_episodes=False) if actor=='local_author' and row['data'].get('memory_kind')=='author_decision' and row['data'].get('memory_state')=='active' and row['data'].get('text')==content and row['data'].get('scope',{'kind':'project'})==scope),None)
        if existing and not supersedes:
            db.execute('INSERT INTO memory_events VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,idempotency_key) DO NOTHING',
                       (watermark(pid)+1,db.uid(),pid,existing['id'],existing['revision'],'reinforced',actor,'reinforce:'+key,
                        db.dumps({'source_ref':make(pid,source_kind,message['id'])}),db.now()))
            result.append(existing['id']);continue
        row=project_memory.save_memory(pid,{'kind':'author_decision','subject':subject,'text':content,
            'source_refs':[make(pid,source_kind,message['id'])],'scope':scope,'priority':'required',
            'candidate':actor!='local_author' or '本章' in text and not section_id,'supersedes':supersedes if actor=='local_author' else [],'idempotency_key':key})
        result.append(row['id'])
    return result


@db.atomic
def capture_instruction(pid,text,section_id=None):
    if not isinstance(text,str) or not re.search(r'(?m)^(?:请)?(?:记住|以后均使用|今后一律使用|更正[：:\s]|将.+?更正为|忘记|忘掉|删除记忆)',text):return []
    from . import research_records as records
    stamp=digest(text)
    old=db.one("SELECT id FROM studio_records WHERE project_id=? AND kind='note' AND json_extract(data,'$.author_instruction_hash')=? AND deleted_at IS NULL",(pid,stamp))
    raw=records.get(pid,old['id']) if old else records.save(pid,'note',{'title':'原始作者写作指令','text':text,'role':'user','use_for_writing':False,'author_instruction_hash':stamp})
    return capture_message(pid,raw,section_id=section_id,source_kind='note')


@db.atomic
def enqueue_author_task(pid,kind,payload,key=None):
    from . import tasks,project_memory
    text='\n'.join(str(payload.get(field,'')) for field in ('instruction','revision_instruction'))
    captured=capture_instruction(pid,text,payload.get('section_id'))
    if captured:project_memory.context(pid,project_memory.snapshot(pid),text,payload.get('section_id'),v2=True)
    return tasks.enqueue(pid,kind,payload,key)
