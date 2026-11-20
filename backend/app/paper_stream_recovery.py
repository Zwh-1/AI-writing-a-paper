"""Recover an actually completed native English stream after local persistence failure."""
import hashlib,json,math
from datetime import datetime
from fastapi import HTTPException
from . import db,security,provider,provider_identity,documents,adapter
from .writing_agent.common import blob,digest


def _object(identity,expected=None):
    raw=security.safe_object(identity).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=identity or expected is not None and expected!=identity:
        raise HTTPException(409,'原始请求或完成事件的不可变哈希不匹配')
    return json.loads(raw)


@db.atomic
def recover(pid,tid,body):
    from .paper_writing import require_task,paper_hash,validate_request,checkpoint
    task=require_task(pid,tid);out=db.loads(task.get('result'),{}) or {}
    rid=body.get('run_id');run=db.one('SELECT * FROM generation_runs WHERE id=? AND task_id=? AND project_id=?',(rid,tid,pid))
    if not run:raise HTTPException(404,'响应不属于当前整篇任务')
    meta=db.loads(run['manifest'],{})
    if meta.get('completed_stream_recovery'):
        return {'run_id':rid,'recovered':True,'idempotent':True,'model_requests_sent':0}
    if (task['status'] not in ('failed','incomplete','outcome_unknown','budget_blocked','cancelled')
            or out.get('adoption') or out.get('superseded_by_task_id')
            or body.get('checkpoint_hash')!=paper_hash(out) or run['status']!='outcome_unknown' or run['cost'] is not None):
        raise HTTPException(409,'仅当前未采用检查点的未保存完整响应可恢复')
    if (db.one("SELECT id FROM tasks WHERE project_id=? AND status IN ('queued','running') LIMIT 1",(pid,))
            or db.one("SELECT id FROM generation_runs WHERE project_id=? AND status IN ('pending','sent') LIMIT 1",(pid,))):
        raise HTTPException(409,'仍有在途任务或请求，未恢复')
    section=security.require_section(meta.get('section_id'))
    binding=meta.get('paper_translation') or {}
    source=next((s for s in out.get('paper_sections',[]) if s['section_id']==binding.get('source_section_id')),None)
    if (section['project_id']!=pid or section['kind']!='abstract_en' or not source
            or any(s['section_id']==section['id'] for s in out.get('paper_sections',[]))
            or binding.get('task_id')!=tid or binding.get('source_text_hash')!=digest(source['text'])
            or documents.plain(source['document'])!=source['text']
            or section.get('current_revision_id')!=meta.get('base_revision_id')):
        raise HTTPException(409,'完整译文与当前中文摘要或基础版本不对应')
    validate_request(task)
    rows=db.rows('SELECT a.*,d.prepared_blob,d.prepared_hash,d.terminal_blob,d.terminal_hash,d.last_transport_activity_at '
        'FROM provider_attempts a JOIN provider_attempt_details d ON d.attempt_id=a.id '
        'JOIN request_intent_runs i ON i.intent_id=a.intent_id WHERE i.generation_run_id=? ORDER BY a.ordinal',(rid,))
    if len(rows)!=1:raise HTTPException(409,'请求尝试范围不唯一，不能推断响应归属')
    attempt=rows[0]
    if not all(attempt.get(k) for k in ('terminal_blob','terminal_hash','prepared_blob','prepared_hash')):
        raise HTTPException(409,'没有实际完成事件，不能将片段当作完整响应')
    headers=db.rows("SELECT detail FROM request_execution_events WHERE attempt_id=? AND event_type='response_received'",(attempt['id'],))
    if len(headers)!=1 or db.loads(headers[0]['detail'],{}).get('http_status')!=200:
        raise HTTPException(409,'缺少实际成功响应头事件')
    terminal=_object(attempt['terminal_blob'],attempt['terminal_hash'])
    prepared=_object(attempt['prepared_blob'],attempt['prepared_hash']);cfg=provider_identity.config_for(run)
    identity=provider_identity.effective(run);attempt_identity=db.loads(attempt.get('identity'),{})
    wire=prepared.get('body',{});event=terminal.get('event',{})
    if (not identity['actual_known']
            or any(identity['effective'].get(k)!=attempt_identity.get(k) for k in provider_identity.FIELDS)
            or cfg.get('protocol')!='openai' or wire.get('model')!=cfg.get('model')
            or wire.get('stream') is not True or meta.get('agent_transport')
            or prepared.get('wire_hash')!=digest({'path':prepared['path'],'body':wire})
            or terminal.get('terminal_status')!='stop' or not terminal.get('remote_id')
            or event.get('id')!=terminal['remote_id'] or event.get('error')
            or not any(c.get('finish_reason')=='stop' for c in event.get('choices',[]))):
        raise HTTPException(409,'请求身份或远端完成证据不完整')
    chunks=db.rows('SELECT seq,text,kind AS source,created_at FROM stream_chunks WHERE run_id=? ORDER BY seq',(rid,))
    if (not chunks or [r['seq'] for r in chunks]!=list(range(1,len(chunks)+1))
            or any(r['source']!='upstream_delta' for r in chunks)
            or datetime.fromisoformat(chunks[-1]['created_at']).timestamp()>attempt['last_transport_activity_at']):
        raise HTTPException(409,'原始正文片段不连续或晚于完成事件')
    text=''.join(r['text'] for r in chunks)
    try:value=json.loads(text)
    except ValueError as error:raise HTTPException(409,'片段不是完整JSON正文') from error
    if not isinstance(value,dict) or not value.get('paragraphs'):
        raise HTTPException(409,'译文没有完整JSON正文，不能恢复为可复用响应')
    usage=adapter.normalize_usage(terminal.get('raw_usage') or {},'openai');cost=provider.usage_cost(cfg,usage)
    if (not all(type(usage.get(k)) is int and usage[k]>0 for k in ('input_tokens','output_tokens'))
            or cost is None or not math.isfinite(cost) or cost>run['reserved']+1e-9):
        raise HTTPException(409,'缺少可复算用量，或金额超过原预留；未改写账目')
    prior=blob(run);output_blob=security.put_blob(text.encode('utf-8'))
    recovered={'prior_run_blob':prior,'attempt_id':attempt['id'],'prepared_hash':attempt['prepared_hash'],
        'terminal_hash':attempt['terminal_hash'],'chunk_count':len(chunks),'output_blob':output_blob,
        'method':'original_contiguous_deltas_and_actual_stop_usage','fee_settlement':False,
        'billing_basis':'original_provider_usage_rate_estimate_not_invoice','human_review':'pending','semantic_review':'pending'}
    evidence={'response_id':terminal['remote_id'],'http_status':200,
              'provider_request_id':db.loads(headers[0]['detail'],{}).get('provider_request_id'),
              'usage_sha256':hashlib.sha256(db.dumps(usage).encode()).hexdigest(),
              'recovered_from_actual_terminal':True,'prepared_hash':attempt['prepared_hash'],'terminal_hash':attempt['terminal_hash']}
    meta.update(output_blob=output_blob,wire_request_hash=prepared['wire_hash'],response_evidence=evidence,
                completed_stream_recovery=recovered,provider_snapshot={k:cfg[k] for k in ('base_url','protocol','model')})
    db.execute("UPDATE generation_runs SET status='completed',error=NULL,usage=?,cost=?,remote_id=?,manifest=? WHERE id=?",
               (db.dumps(usage),cost,terminal['remote_id'],db.dumps(meta),rid))
    db.execute("UPDATE provider_attempts SET state='persisted',usage=?,cost=?,remote_id=?,updated_at=? WHERE id=?",
               (db.dumps(usage),cost,terminal['remote_id'],db.now(),attempt['id']))
    db.execute("UPDATE request_intents SET state='persisted',updated_at=? WHERE id=?",(db.now(),attempt['intent_id']))
    db.execute('INSERT INTO request_execution_events(intent_id,attempt_id,event_type,detail,created_at) VALUES(?,?,?,?,?)',
               (attempt['intent_id'],attempt['id'],'completed_stream_recovered',db.dumps(recovered),db.now()))
    out.setdefault('recovered_translation_run_ids',{})[section['id']]=rid;checkpoint(tid,out)
    db.execute("UPDATE tasks SET status='incomplete',error=?,lease_until=NULL,updated_at=? WHERE id=?",
               ('实际完成的译文响应已恢复；请从同一检查点复用并完成全文审查',db.now(),tid))
    db.audit(pid,'paper_completed_stream_response_recovered',{'task_id':tid,'run_id':rid,**recovered})
    return {'run_id':rid,'recovered':True,'model_requests_sent':0,'usage':usage,'usage_based_cost_estimate':cost,
            'original_reserved':run['reserved'],'fee_settlement':False,'requires_native_resume':True}


def result(task,section,source):
    live=db.one('SELECT result FROM tasks WHERE id=? AND project_id=?',(task['id'],task['project_id']))
    rid=db.loads((live or {}).get('result'),{}).get('recovered_translation_run_ids',{}).get(section['id'])
    if not rid:return None
    run=db.one("SELECT * FROM generation_runs WHERE id=? AND task_id=? AND project_id=? AND status='completed'",(rid,task['id'],task['project_id']))
    meta=db.loads((run or {}).get('manifest'),{});binding=meta.get('paper_translation',{})
    if (not run or not meta.get('completed_stream_recovery') or meta.get('section_id')!=section['id']
            or binding.get('source_section_id')!=source['section_id'] or binding.get('source_text_hash')!=digest(source['text'])):
        raise HTTPException(409,'已恢复译文检查点与当前中文版本不对应，未重复发送')
    from .tasks import _validate_model_presend
    _validate_model_presend(task,meta)
    path=security.safe_object(meta['output_blob']);raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=meta['output_blob']:raise HTTPException(409,'已恢复译文原文哈希不匹配')
    return {'text':raw.decode('utf-8'),'run_id':rid,'recovery':meta['completed_stream_recovery']}
