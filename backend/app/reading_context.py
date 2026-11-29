"""Question-scoped original text with explicit provided and omitted ranges."""
import hashlib
from . import db,security,resource_refs
from .ai_contracts import digest
from .ai_contracts.reading import ReadingReceiptV1


def freeze(task,body):
    from . import research_records as store
    from .context_receipts import save
    capabilities=set(body.get('agent_snapshot',{}).get('capabilities',[]))
    selected=set(body.get('file_ids',[])) if 'document' in capabilities else set()
    for fid in selected:store.file_units(task['project_id'],fid,True)
    rows=db.rows('SELECT u.id,p.file_id FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id JOIN knowledge_heads h ON h.parse_id=p.id WHERE p.project_id=? ORDER BY u.id',(task['project_id'],))
    knowledge=bool(body.get('use_knowledge') and 'knowledge' in capabilities)
    catalog=[{'id':r['id'],'file_id':r['file_id'],'source_ref':resource_refs.make(task['project_id'],'unit',r['id'])} for r in rows if r['file_id'] in selected or knowledge]
    return save(task,'freeze','reading_catalog',{'items':catalog,'file_ids':sorted(selected)},scope_key='chat')


def catalog(task):
    from .context_receipts import load
    row=db.one("SELECT id FROM ai_context_receipts WHERE task_id=? AND kind='reading_catalog' ORDER BY created_at LIMIT 1",(task['id'],))
    if not row:raise __import__('fastapi').HTTPException(409,'任务缺少冻结的阅读目录')
    return load(task['project_id'],row['id'])[1]['items']


def receipt(pid,result,*,question='',requested=None,origin=None,task=None):
    passages=[]
    for part in result.get('passages',[]):
        text=part['text'];start=part.get('range_start',0);end=part.get('range_end',start+len(text))
        passages.append({'passage_id':digest([part['id'],start,end,hashlib.sha256(text.encode()).hexdigest()]),
            'unit_id':part['id'],'start_cp':start,'end_cp':end,'text_hash':hashlib.sha256(text.encode()).hexdigest(),
            'text_blob':security.put_blob(text.encode())})
    ref=resource_refs.make(pid,'unit',result['unit_id'])
    omitted=[{'unit_id':uid,'reason':'excluded'} for uid in result.get('omitted_context_ids',[])]
    omitted.extend({'unit_id':uid,'reason':'budget'} for uid in result.get('missing_unit_ids',[]))
    for passage in passages:
        row=db.one('SELECT text FROM knowledge_units WHERE id=?',(passage['unit_id'],))
        if row:
            if passage['start_cp']>0:omitted.append({'unit_id':passage['unit_id'],'start_cp':0,'end_cp':passage['start_cp'],'reason':'outside_requested_range'})
            if passage['end_cp']<len(row['text']):omitted.append({'unit_id':passage['unit_id'],'start_cp':passage['end_cp'],'end_cp':len(row['text']),'reason':'outside_requested_range'})
    identity=digest([ref,requested,passages,omitted,question])
    value=ReadingReceiptV1(receipt_id=identity,question_hash=digest(question),source_ref=ref,
        requested_scope=requested or {},provided_passages=passages,omitted=omitted,
        requested_scope_complete=result.get('status')=='read' and result.get('requested_scope_complete',False),
        document_text_complete=None,reading_origin=origin or {}).model_dump()
    if task is None:
        from .task_transitions import active_owner
        owner=active_owner()
        task=db.one('SELECT * FROM tasks WHERE id=?',(owner['id'],)) if owner and owner['project_id']==pid else None
    if task:
        from .context_receipts import save
        identity=save(task,'reading','reading',value,scope_key=identity,schema_version='reading.receipt.v1')
    return identity,value


def prepare(task,file_ids,question,*,use_knowledge=False,max_chars=48000):
    from . import research_records as store,knowledge_units as units
    from .parsers import tokens
    frozen=catalog(task);allowed={r['id']:r for r in frozen}
    words=set(tokens(question).split());all_units={};names={}
    for fid in file_ids:
        original,_,rows=store.file_units(task['project_id'],fid,True);names[fid]=original['name']
        for row in rows:
            if row['id'] in allowed:
                resource_refs.validate(task['project_id'],[allowed[row['id']]['source_ref']],remote=True)
                all_units[row['id']]={**row,'file_id':fid}
    ranked=[]
    if use_knowledge or file_ids:
        from .knowledge_service import search
        hits=search(task['project_id'],question[:5000],30,remote=True,file_ids=file_ids or None)
        for hit in hits['items']:
            uid=hit.get('knowledge_unit_id')
            if uid in allowed:
                resource_refs.validate(task['project_id'],[allowed[uid]['source_ref']],remote=True)
                row=units.get(task['project_id'],uid,True);all_units[uid]=row;names[row['file_id']]=hit.get('name','')
                ranked.append((uid,hit))
    seen={uid for uid,_ in ranked}
    remaining=sorted((u for u in all_units.values() if u['id'] not in seen),key=lambda u:(
        -len(words&set(tokens(u['text']).split())),u['id']))
    ranked.extend((u['id'],{}) for u in remaining)
    originals=[];receipts=[];omitted=[];used=0
    for uid,hit in ranked:
        row=all_units[uid];budget=min(16000,max_chars-used)
        if budget<200:omitted.append({'unit_id':uid,'start_cp':0,'end_cp':len(row['text']),'reason':'budget'});continue
        kwargs={'before':0,'after':0,'max_chars':budget}
        # Start from the retrieved location for an oversized unit, never an arbitrary prefix.
        if len(row['text'])>budget:
            locator=hit.get('ranking_locator') or next(iter(hit.get('matched_chunks',[])),{})
            at=locator.get('char_start',locator.get('start_cp'))
            if at is None:
                positions=[row['text'].casefold().find(w) for w in words if w in row['text'].casefold()]
                at=min(positions) if positions else None
            if at is not None:
                start=max(0,min(at-400,len(row['text'])-budget));kwargs.update(start=start,end=min(len(row['text']),start+budget))
        result=units.read(task['project_id'],uid,True,**kwargs)
        ref,reading=receipt(task['project_id'],result,question=question,requested=kwargs,origin={'kind':'question_search'},task=task)
        receipts.append({'ref':ref,**reading})
        if result['status']!='read':omitted.append({'unit_id':uid,'reason':'needs_narrower_range'});continue
        text=result['text'];used+=len(text)
        originals.append({'source_id':uid,'file_id':row['file_id'],'name':names.get(row['file_id'],''),'locator':row['locator'],
            'text':text,'source_ref':resource_refs.make(task['project_id'],'unit',uid),'reading_receipt_ref':ref})
    return originals,{'receipts':receipts,'omitted':omitted,'provided_characters':used,'semantic_support':'unverified'}


def validate(pid,receipts):
    for reading in receipts:
        resource_refs.validate(pid,[reading['source_ref']],remote=True)


def record_delivery(task,prepared,manifest,attempt_id,prepared_blob):
    """Distinguish local reading from passages present in an actual request."""
    import json
    receipt_ids=set();ranking_ids=set();strings=[];source_refs=[]
    def walk(value,depth=0):
        if depth>30:return
        if isinstance(value,dict):
            if isinstance(value.get('source_ref'),dict):source_refs.append(value['source_ref'])
            for key,nested in value.items():
                if key=='reading_receipt_ref' and isinstance(nested,str):receipt_ids.add(nested)
                if key=='ranking_trace_ref' and isinstance(nested,str):ranking_ids.add(nested)
                walk(nested,depth+1)
        elif isinstance(value,list):
            for nested in value:walk(nested,depth+1)
        elif isinstance(value,str):
            strings.append(value)
            if value.startswith(('{','[')):
                try:decoded=json.loads(value)
                except (ValueError,TypeError):return
                walk(decoded,depth+1)
    walk(prepared.body)
    for row in manifest.get('evidence_bundle',{}).get('retrieval_trace',[]):
        if row.get('ranking_trace_ref'):ranking_ids.add(row['ranking_trace_ref'])
        if row.get('reading_receipt_ref'):receipt_ids.add(row['reading_receipt_ref'])
    from .context_receipts import load,save
    delivered=[]
    for identity in sorted(receipt_ids):
        # Repository reads use their own immutable receipt table. They are
        # source reads, not task-scoped literature receipts.
        project_read=db.one('SELECT * FROM project_reading_receipts WHERE id=? AND project_id=?',
                            (identity,task['project_id']))
        if project_read:
            delivered.append(_project_reading_delivery(task['project_id'],project_read,strings))
            continue
        row,value=load(task['project_id'],identity)
        if row['task_id']!=task['id']:raise ValueError('阅读收据不属于本次任务')
        resource_refs.validate(task['project_id'],[value['source_ref']],remote=True)
        passages=[]
        for part in value.get('provided_passages',[]):
            text=security.safe_object(part['text_blob']).read_text(encoding='utf-8')
            passages.append({'passage_id':part['passage_id'],'provided_to_model':any(text in string for string in strings)})
        delivered.append({'reading_receipt_ref':identity,'passages':passages})
    return save(task,manifest.get('writing_stage',task['kind']),'input_delivery',{'attempt_id':attempt_id,
        'wire_hash':prepared.wire_hash,'prepared_blob':prepared_blob,'reading_deliveries':delivered,'ranking_trace_refs':sorted(ranking_ids),
        'resource_refs':list({digest(r):r for r in source_refs}.values()),'semantic_support':'unverified'},scope_key=attempt_id)


def _project_reading_delivery(pid,receipt,strings):
    """Revalidate an exact source range before recording actual wire delivery."""
    from .writing_agent import repository,evidence
    head=db.one('SELECT target_snapshot_id FROM writing_project_state WHERE project_id=?',(pid,))
    if not head or head['target_snapshot_id']!=receipt['snapshot_id']:
        raise ValueError('源码阅读收据不属于当前写作快照')
    item=evidence.get(pid,receipt['evidence_id'],remote=True)
    if (not item['version_current'] or item['validity']!='current' or
            evidence.permission_stamp(pid,receipt['evidence_id'])!=receipt['permission_stamp']):
        raise ValueError('源码阅读收据的依据或权限已变化')
    raw=repository.read(pid,receipt['snapshot_id'],receipt['relative_path'],
        receipt['line_start'],receipt['line_end'],True,
        char_start=receipt['char_start'],char_end=receipt['char_end'])
    if (raw['file_sha256']!=receipt['file_sha256'] or raw['char_start']!=receipt['char_start'] or
            raw['char_end']!=receipt['char_end'] or raw['text']!=item['payload'].get('text')):
        raise ValueError('源码阅读收据的内容或范围已变化')
    return {'reading_receipt_ref':receipt['id'],'receipt_kind':'project_code_range',
        'snapshot_id':receipt['snapshot_id'],'evidence_id':receipt['evidence_id'],
        'passages':[{'passage_id':receipt['id'],'provided_to_model':any(raw['text'] in text for text in strings)}]}
