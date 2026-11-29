"""Author review and registered execution receipts never come from model claims."""
from copy import deepcopy
from datetime import datetime,timedelta,timezone
from fastapi import HTTPException
from . import db,security,resource_refs,research_records as records,memory_store
from . import memory_learning as learning


def _owned(pid,identity,revision=None):
    row=records.get(pid,identity,'note')
    if not row['data'].get('memory_kind'):raise HTTPException(422,'记录不是记忆')
    if revision is not None and (type(revision) is not int or row['revision']!=revision):raise HTTPException(409,'记忆版本已变化，请重新读取')
    return row


def view(pid,identity):
    row=_owned(pid,identity)
    resource_refs.version_of(pid,'note',identity)
    checks=db.rows('SELECT * FROM memory_validations WHERE project_id=? AND record_id=? ORDER BY rowid DESC LIMIT 100',(pid,identity))
    return {'record_id':identity,'revision':row['revision'],'applicability':learning.applicability(pid,row),
        'checks':[{**check,'receipt':db.loads(security.read_blob(check['receipt_blob']).decode())} for check in checks],
        'evidence':False,'verification_is_fact_support':False}


def _conditions(value):
    if not isinstance(value,dict) or set(value)-{'operations','protocol_versions','conditions','snapshot_id'}:
        raise HTTPException(422,'适用条件结构无效')
    for key in ('operations','conditions'):
        if key in value and (not isinstance(value[key],list) or len(value[key])>30 or
                any(not isinstance(x,str) or not x.strip() or len(x)>1000 for x in value[key])):
            raise HTTPException(422,'适用条件列表无效')
    versions=value.get('protocol_versions',{})
    if not isinstance(versions,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in versions.items()):
        raise HTTPException(422,'适用协议版本无效')
    if value.get('snapshot_id') is not None and not isinstance(value['snapshot_id'],str):raise HTTPException(422,'快照标识无效')
    return deepcopy(value)


@db.atomic
def configure(pid,identity,body):
    if set(body)-{'expected_revision','applicability','topic','review_after'}:raise HTTPException(422,'经验配置字段无效')
    row=_owned(pid,identity,body.get('expected_revision'))
    if row['data'].get('memory_kind') not in learning.NEW_KINDS:raise HTTPException(422,'该记忆不是经历或操作经验')
    if set(body)<= {'expected_revision','topic'}:
        previous_topic=learning.topic(pid,row)
        value=body.get('topic',previous_topic)
        if not isinstance(value,str) or not 1<=len(value)<=100:raise HTTPException(422,'主题无效')
        db.execute('INSERT INTO memory_metadata VALUES(?,?,?,1,?) ON CONFLICT(record_id) DO UPDATE SET topic=excluded.topic,revision=memory_metadata.revision+1,updated_at=excluded.updated_at',(pid,identity,value,db.now()))
        db.execute('INSERT INTO memory_events VALUES(?,?,?,?,?,?,?,?,?,?)',(memory_store.watermark(pid)+1,db.uid(),pid,identity,row['revision'],'topic_updated','local_author',db.uid(),db.dumps({'topic':value}),db.now()))
        db.execute("UPDATE memory_derivations SET state='queued',detail_json=?,error=NULL WHERE project_id=? AND record_id=? AND record_revision=? AND generator_version='memory.local.v2'",(db.dumps({'previous_topic':previous_topic}),pid,identity,row['revision']))
        learning.dirty(pid)
        return {**row,'data':{**row['data'],'topic':value}}
    conditions=_conditions(body.get('applicability',row['data'].get('applicability',{})))
    if conditions.get('snapshot_id') and not db.one('SELECT id FROM repository_snapshots WHERE project_id=? AND id=?',(pid,conditions['snapshot_id'])):
        raise HTTPException(404,'快照不属于项目')
    topic=body.get('topic',row['data'].get('topic','workflow'))
    if not isinstance(topic,str) or not 1<=len(topic)<=100:raise HTTPException(422,'主题无效')
    at=body.get('review_after',row['data'].get('review_after'))
    if at is not None:
        try:
            when=datetime.fromisoformat(at)
            if when.tzinfo is None:raise ValueError()
        except (ValueError,TypeError):raise HTTPException(422,'复查时间须含时区')
    if conditions==row['data'].get('applicability',{}) and at==row['data'].get('review_after'):
        return configure(pid,identity,{'expected_revision':row['revision'],'topic':topic})
    with learning.internal(),memory_store.command('learning'):
        result=records.save(pid,'note',{**row['data'],'applicability':conditions,'topic':topic,
            'review_after':at,'memory_state':'candidate','lifecycle':'candidate'},identity=identity,expected_revision=row['revision'])
    db.execute('INSERT INTO memory_metadata VALUES(?,?,?,1,?) ON CONFLICT(record_id) DO UPDATE SET topic=excluded.topic,revision=memory_metadata.revision+1,updated_at=excluded.updated_at',(pid,identity,topic,db.now()))
    return result


def _execution(pid,artifact_id):
    row=db.one("SELECT * FROM artifacts WHERE id=? AND project_id=? AND kind='writing_check'",(artifact_id,pid))
    if not row:raise HTTPException(422,'复现必须绑定已登记检查的执行产物')
    meta=db.loads(row['metadata'],{})
    check=db.setting('writing_checks:'+pid,{}).get(meta.get('check_id'))
    if (not check or meta.get('image')!=check.get('image') or meta.get('actual_execution') is not True or
            meta.get('exit_code')!=0 or meta.get('timed_out_or_output_limited') or
            meta.get('execution_outcome')!='command_completed' or meta.get('started_from')!='frozen_snapshot'):
        raise HTTPException(409,'执行回执没有证明登记检查在明确快照下完成')
    raw=db.loads(security.read_blob(row['sha256']).decode())
    if raw!=meta:raise HTTPException(409,'执行产物与记录不一致')
    resource_refs.version_of(pid,'asset',artifact_id)
    return {'artifact_id':artifact_id,'check_id':meta['check_id'],'snapshot_id':meta['snapshot_id'],
            'image':meta['image'],'timestamp':meta['timestamp'],'exit_code':0}


@db.atomic
def validate(pid,identity,body):
    fields={'expected_revision','method','note','confirm','artifact_id','idempotency_key'}
    if set(body)-fields:raise HTTPException(422,'验证字段无效')
    key=body.get('idempotency_key')
    if not isinstance(key,str) or not 1<=len(key)<=160:raise HTTPException(422,'验证需要幂等标识')
    stamp=memory_store.command_hash(body)
    old=db.one('SELECT * FROM memory_validations WHERE project_id=? AND idempotency_key=?',(pid,key))
    if old:
        receipt=db.loads(security.read_blob(old['receipt_blob']).decode())
        if receipt.get('command_hash')!=stamp or old['record_id']!=identity:raise HTTPException(409,'验证标识已用于不同内容')
        return view(pid,identity)
    row=_owned(pid,identity,body.get('expected_revision'));data=row['data'];method=body.get('method')
    if learning.suppressed(pid,data) or data.get('lifecycle') in ('retracted','archived'):raise HTTPException(409,'已停止使用的条目不能由验证恢复')
    if method not in ('source_check','human_review','registered_check'):raise HTTPException(422,'验证方法无效')
    refs=data.get('source_refs',[])
    if not refs:raise HTTPException(422,'验证需要可回查的原始来源')
    resource_refs.validate(pid,refs)
    resource_refs.version_of(pid,'note',identity)
    note=body.get('note','')
    if not isinstance(note,str) or not note.strip() or len(note)>2000:raise HTTPException(422,'验证必须说明检查范围和局限')
    if method!='source_check' and body.get('confirm') is not True:raise HTTPException(422,'请明确确认验证范围')
    status='source_checked';execution=None
    if method=='human_review':status='human_reviewed'
    if method=='registered_check':
        execution=_execution(pid,body.get('artifact_id'))
        expected=(data.get('applicability') or {}).get('snapshot_id')
        if not expected or expected!=execution['snapshot_id']:raise HTTPException(409,'检查快照与经验适用快照不一致')
        status='reproduced'
    if data.get('memory_kind')=='author_decision' and method!='source_check':raise HTTPException(422,'作者决定请通过明确确认入口操作')
    promote=data.get('memory_kind')=='procedural_experience' and status in ('human_reviewed','reproduced')
    if promote and not (data.get('applicability') or {}).get('conditions'):raise HTTPException(422,'发布操作经验必须写明适用条件')
    if execution:
        refs=[*refs,resource_refs.make(pid,'asset',execution['artifact_id'])]
    source_revision=row['revision']
    if promote:
        with learning.internal(),memory_store.command('learning'):
            row=records.save(pid,'note',{**data,'source_refs':refs,'memory_state':'active','lifecycle':'active',
                'confirmation':'verified_scope_only','review_after':(datetime.now(timezone.utc)+timedelta(days=learning.policy(pid)['review_days'])).isoformat()},
                identity=identity,expected_revision=source_revision)
    receipt={'schema':'memory.validation.v1','record_id':identity,'source_revision':source_revision,
        'record_revision':row['revision'],'method':method,'status':status,'actor':'local_author' if method=='human_review' else 'server',
        'source_refs':refs,'execution':execution,'note':learning.redact(note),'command_hash':stamp,
        'checked_at':db.now(),'fact_support_granted':False,'model_self_report':False}
    sha=security.put_blob(db.dumps(receipt).encode())
    db.execute('INSERT INTO memory_validations VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (db.uid(),pid,identity,row['revision'],method,status,receipt['actor'],memory_store.digest(receipt),sha,key,db.now()))
    learning.dirty(pid)
    return view(pid,identity)


@db.atomic
def retract(pid,identity,body):
    if set(body)-{'expected_revision','note','counterexample_refs','superseded_by'}:raise HTTPException(422,'撤回字段无效')
    row=_owned(pid,identity,body.get('expected_revision'));note=body.get('note','')
    if not isinstance(note,str) or not note.strip() or len(note)>2000:raise HTTPException(422,'请说明撤回理由')
    refs=body.get('counterexample_refs',[])
    if not isinstance(refs,list) or len(refs)>30:raise HTTPException(422,'反证范围无效')
    resource_refs.validate(pid,refs)
    if any(ref.get('type')=='note' and ref.get('id')==identity for ref in refs):raise HTTPException(422,'条目不能用自身作反证')
    replacement=body.get('superseded_by')
    if replacement:
        target=_owned(pid,replacement)
        if replacement==identity:raise HTTPException(422,'不能用自身替代')
    with learning.internal(),memory_store.command('learning'):
        result=records.save(pid,'note',{**row['data'],'memory_state':'superseded','lifecycle':'retracted',
            'superseded_by':replacement,'validation':{'status':'contradicted' if refs else 'inconclusive','reason':learning.redact(note)}},
            identity=identity,expected_revision=row['revision'])
    learning.suppress(pid,result,'retracted')
    for ref in refs:
        db.execute('INSERT OR IGNORE INTO memory_dependencies VALUES(?,?,?,?,?,?,?)',
            (pid,identity,result['revision'],'counterexample',ref['type'],ref['id'],ref['version']))
    receipt={'record_id':identity,'record_revision':result['revision'],'method':'author_retraction',
        'status':'contradicted' if refs else 'inconclusive','counterexample_refs':refs,'note':learning.redact(note),
        'source_revision':row['revision'],'checked_at':db.now(),'fact_support_granted':False}
    sha=security.put_blob(db.dumps(receipt).encode());key='retract:'+identity+':'+str(result['revision'])
    db.execute('INSERT INTO memory_validations VALUES(?,?,?,?,?,?,?,?,?,?,?)',
        (db.uid(),pid,identity,result['revision'],'author_retraction',receipt['status'],'local_author',memory_store.digest(receipt),sha,key,db.now()))
    return {'record':result,'affected_tasks':list({r['task_id'] for r in db.rows('SELECT task_id FROM memory_usage_events WHERE project_id=? AND record_id=?',(pid,identity))}),
            'original_outputs_retained':True}
