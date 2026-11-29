"""Cooperative leaves backed by the existing task graph and domain checkpoints."""
from contextvars import ContextVar
from copy import deepcopy
import hashlib,time
from .. import db,security,provider
from . import cooperation_policy,admission

VERSION='cooperation.v1'
CURRENT=ContextVar('cooperative_work_unit',default=None)

class Results(dict):
    def __init__(self,*args,unit_ids=None,**kwargs):
        super().__init__(*args,**kwargs);self.unit_ids=unit_ids or {}


def digest(value):return hashlib.sha256(db.dumps(value).encode()).hexdigest()


def _prepare(task,scope,capability,operations,inputs,dependencies):
    from ..task_runtime import task_graph as graph
    live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    if not live:return {}
    if not live.get('spec_id'):
        from ..task_compiler import compile_task
        graph.ensure_spec(live,compile_task(live['project_id'],live['kind'],db.loads(live['payload'],{}),live['id']))
        live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    spec=live['spec_id'];units={}
    with db.transaction():
        for name in operations:
            stamp=digest({'version':VERSION,'scope':scope,'capability':capability,'input':inputs[name]})
            key='cooperation:'+capability+':'+scope+':'+str(name)
            contract={'scheduler':VERSION,'capability':capability,'scope':scope,'name':str(name),'waiting_reason':None,'label':str(inputs[name].get('label',''))[:160]}
            row=db.one('SELECT * FROM work_units WHERE spec_id=? AND unit_key=? AND input_hash=?',(spec,key,stamp))
            if not row:
                identity=db.uid();db.execute('INSERT INTO work_units VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(identity,spec,None,key,capability,1,'ready','ready','not_required',stamp,db.dumps(contract),'{}','{}','[]',None,0,db.now(),db.now()))
                row=db.one('SELECT * FROM work_units WHERE id=?',(identity,))
            units[name]=row
            for dependency in dependencies.get(name,[]):
                parent=db.one('SELECT id,spec_id FROM work_units WHERE id=?',(dependency,))
                if not parent or parent['spec_id']!=spec:raise ValueError('协同工作依赖不属于当前任务')
                db.execute('INSERT OR IGNORE INTO work_edges VALUES(?,?,?,?,?,?,?,?,?)',(db.uid(),spec,dependency,row['id'],'needs_result','["output"]',1,'all_required',db.now()))
    return units


@db.read_session()
@cooperation_policy.scoped
def run(task,scope,capability,operations,*,inputs=None,guard=None,on_result=None,replay=True,dependencies=None,cache_when=None,result_state=None,guard_unit=None):
    from .parallel import run as parallel
    if not operations:return Results()
    if not cooperation_policy.for_task(task)['enabled'] or CURRENT.get() is not None:
        result={}
        for name,operation in operations.items():
            if guard:guard()
            if guard_unit:guard_unit(name)
            value=operation()
            if guard_unit:guard_unit(name)
            if on_result:on_result(name,value)
            result[name]=value
        return Results(result)
    admission.check(task)
    if guard:guard()
    inputs=inputs or {name:{'name':str(name)} for name in operations}
    if set(inputs)!=set(operations):raise ValueError('工作单元输入必须覆盖全部操作')
    units=_prepare(task,scope,capability,operations,inputs,dependencies or {})
    results=Results(unit_ids={name:row['id'] for name,row in units.items()});pending={};attempts={};durations={}
    for name,operation in operations.items():
        row=units.get(name)
        if guard_unit:guard_unit(name)
        if replay and row and row['status']=='succeeded' and row['output_ref']:
            raw=security.safe_object(row['output_ref']).read_bytes()
            if hashlib.sha256(raw).hexdigest()!=row['output_ref']:raise ValueError('协同工作单元缓存哈希不一致')
            value=db.loads(raw.decode(),None)
            if guard:guard()
            results[name]=value
            if on_result:on_result(name,deepcopy(value))
            continue
        if row:
            unfinished=db.one("SELECT g.id FROM generation_runs g WHERE g.task_id=? AND json_extract(g.manifest,'$.cooperation_unit_id')=? AND g.status IN ('pending','sent','outcome_unknown') LIMIT 1",(task['id'],row['id']))
            if unfinished:raise provider.ProviderError('工作单元存在未确认的远端请求，已保留预留与产物',unknown=True)
        def invoke(name=name,operation=operation,row=row):
            admission.check(task)
            if guard:guard()
            if guard_unit:guard_unit(name)
            attempt_id=None
            if row:
                with db.transaction():
                    live=db.one('SELECT * FROM work_units WHERE id=?',(row['id'],))
                    if live['status']=='running' and live['lease_epoch']==task.get('attempt',0):
                        raise RuntimeError('同一协同工作单元仍在执行，未重复调度')
                    for dependency in db.rows('SELECT p.status FROM work_edges e JOIN work_units p ON p.id=e.producer_id WHERE e.consumer_id=? AND e.required=1',(row['id'],)):
                        if dependency['status']!='succeeded':raise RuntimeError('必要工作单元尚未完成')
                    ordinal=db.one('SELECT COALESCE(MAX(attempt_no),0)+1 AS n FROM work_attempts WHERE unit_id=?',(row['id'],))['n']
                    attempt_id=db.uid();attempts[name]=attempt_id
                    db.execute('INSERT INTO work_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',(attempt_id,row['id'],ordinal,row['input_hash'],None,'prepared',None,0,None,'{}',db.now(),db.now()))
                    db.execute("UPDATE work_units SET status='running',execution_state='running',lease_epoch=?,updated_at=? WHERE id=?",(task.get('attempt',0),db.now(),row['id']))
            token=CURRENT.set({'id':row['id'] if row else None,'scope':scope,'name':str(name),'attempt_id':attempt_id})
            started=time.perf_counter()
            try:
                with admission.task_scope(task),admission.slot(task,admission.work_resources(task,capability),unit_id=row['id'] if row else None):
                    if guard:guard()
                    if guard_unit:guard_unit(name)
                    return operation()
            except BaseException as error:
                state='outcome_unknown' if getattr(error,'unknown',False) else 'cancelled' if isinstance(error,InterruptedError) else 'failed'
                if row:
                    with db.transaction():
                        db.execute('UPDATE work_units SET status=?,execution_state=?,gap_json=?,updated_at=? WHERE id=? AND lease_epoch=?',(state,state,db.dumps([{'error':security.redact(error)[:500]}]),db.now(),row['id'],task.get('attempt',0)))
                        db.execute('UPDATE work_attempts SET execution_state=?,error_json=?,updated_at=? WHERE id=?',(state,db.dumps({'error':security.redact(error)[:500],'duration_ms':round((time.perf_counter()-started)*1000,3)}),db.now(),attempt_id))
                raise
            finally:durations[name]=round((time.perf_counter()-started)*1000,3);CURRENT.reset(token)
        pending[name]=invoke
    def publish(name,value):
        row=units.get(name);error=None
        if guard or guard_unit:
            try:
                if guard:guard()
                if guard_unit:guard_unit(name)
            except Exception as caught:error=caught
        if row:
            blob=security.put_blob(db.dumps(value).encode())
            from ..task_runtime.task_graph import record_output
            with db.transaction():
                live=db.one('SELECT attempt FROM tasks WHERE id=?',(task['id'],))
                stale=bool(error or not live or live['attempt']!=task.get('attempt',live['attempt']))
                record_output(row['id'],'output',blob,freshness='stale' if stale else 'current',attempt_id=attempts.get(name),provenance={'scheduler':VERSION,'input_hash':row['input_hash'],'scope':scope})
                if not stale:
                    state=result_state(value) if result_state else ('succeeded' if cache_when is None or cache_when(value) else 'failed')
                    if state not in ('succeeded','failed','outcome_unknown','blocked'):raise ValueError('未知的工作单元结果状态')
                    db.execute("UPDATE work_units SET status=?,execution_state='received',output_ref=?,updated_at=? WHERE id=? AND lease_epoch=?",(state,blob,db.now(),row['id'],task.get('attempt',0)))
                else:db.execute("UPDATE work_units SET status='stale',execution_state='received',output_ref=?,updated_at=? WHERE id=? AND lease_epoch=?",(blob,db.now(),row['id'],task.get('attempt',0)))
                db.execute("UPDATE work_attempts SET execution_state='received',updated_at=? WHERE id=?",(db.now(),attempts.get(name)))
                db.execute("UPDATE work_units SET contract_json=json_set(contract_json,'$.duration_ms',?),updated_at=? WHERE id=?",(durations.get(name,0),db.now(),row['id']))
        results[name]=deepcopy(value)
        if error:raise error
        if on_result:on_result(name,value)
    parallel(task,pending,on_result=publish,maximum=cooperation_policy.limit(task,capability))
    return Results({name:results[name] for name in operations if name in results},unit_ids=results.unit_ids)


def view(task):
    row=db.one('SELECT spec_id FROM tasks WHERE id=?',(task['id'],))
    items=db.rows("SELECT id,unit_key,kind,status,execution_state,input_hash,contract_json,gap_json,output_ref FROM work_units WHERE spec_id=? AND json_extract(contract_json,'$.scheduler')=? ORDER BY created_at,id",((row or {}).get('spec_id'),VERSION))
    counts={}
    for item in items:
        counts[item['status']]=counts.get(item['status'],0)+1
    total=len(items);items=items[:200]
    for item in items:
        item['contract']=db.loads(item.pop('contract_json'),{});item['gaps']=db.loads(item.pop('gap_json'),[])
    return {'version':VERSION,'enabled':cooperation_policy.for_task(task)['enabled'],'counts':counts,'units':items,'total':total,'truncated':total>len(items)}
