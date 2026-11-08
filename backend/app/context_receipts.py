"""Small immutable indexes over existing content-addressed objects."""
import hashlib
from fastapi import HTTPException
from . import db, security
from .ai_contracts import canonical, digest


def save(task, stage, kind, value, *, scope_key='', inputs=None, schema_version='receipt.v1'):
    raw=canonical(value).encode(); blob=security.put_blob(raw); result_hash=hashlib.sha256(raw).hexdigest()
    input_hash=digest(inputs if inputs is not None else value)
    key=(task['project_id'],task['id'],stage,kind,schema_version,scope_key,input_hash)
    with db.transaction():
        live=db.one('SELECT project_id,attempt,cancel_requested,status FROM tasks WHERE id=?',(task['id'],))
        if not live or live['project_id']!=task['project_id'] or live['attempt']!=task.get('attempt',live['attempt']) or live['cancel_requested']:
            raise InterruptedError('任务执行代次已失效，不能提交上下文收据')
        if live['status']=='running':
            from .task_transitions import assert_current
            assert_current(task)
        elif not (stage=='freeze' and live['status']=='queued' and live['attempt']==0):
            raise InterruptedError('任务已停止或让出，旧执行者不能提交上下文收据')
        old=db.one('SELECT * FROM ai_context_receipts WHERE project_id=? AND task_id=? AND stage=? AND kind=? AND schema_version=? AND scope_key=? AND input_hash=?',key)
        if old:
            if old['result_hash']!=result_hash:raise HTTPException(409,{'code':'RECEIPT_CONFLICT','message':'同一输入不能覆盖不同结果'})
            return old['id']
        identity=db.uid()
        db.execute('INSERT INTO ai_context_receipts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                   (identity,*key[:4],schema_version,scope_key,input_hash,blob,result_hash,task.get('attempt',0),db.now()))
        from .ai_runtime.trace import link
        link(task,'context_receipt',identity,stage)
        return identity


def load(pid, identity):
    row=db.one('SELECT * FROM ai_context_receipts WHERE id=? AND project_id=?',(identity,pid))
    if not row:raise HTTPException(404,'上下文收据不存在')
    raw=security.safe_object(row['result_blob']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=row['result_hash']:raise HTTPException(409,'上下文收据完整性错误')
    value=db.loads(raw.decode(),{})
    return row,value
