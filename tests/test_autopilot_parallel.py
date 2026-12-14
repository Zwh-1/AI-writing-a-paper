import threading
import time
import pytest
from test_workbench import client,project,file
from test_ai_autopilot import seed,fake_model
from app import db,tasks,material_summary,provider,security,rule_pipeline,ai_autopilot as auto


def setup(c,monkeypatch):
    pid,f,ids=seed(c,monkeypatch)
    files=[f,file(c,pid,'第二份资料说明文献整理和论文写作。'),file(c,pid,'第三份资料说明原文证据核对。')]
    db.execute('DELETE FROM material_summaries WHERE file_id=?',(f['id'],))
    task=tasks.enqueue(pid,auto.KIND,{'budget_limit':5,'auto_publish':False})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return pid,files,db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def test_different_files_overlap_and_reuse_saved_summaries(client,monkeypatch):
    pid,files,task=setup(client,monkeypatch);barrier=threading.Barrier(3);lock=threading.Lock();counter=[0,0];seen=[]
    def summarize(task,payload):
        fid=payload['file_id'];f,pages,fingerprint=material_summary.source(fid)
        with lock:counter[0]+=1;counter[1]=max(counter[1],counter[0]);seen.append(fid)
        try:
            barrier.wait(timeout=10);payload['_progress']('synthetic independent file',50)
            value={'overview':'原文归纳','key_points':[{'text':pages[0]['text'],'pages':[1]}],'topics':[],'covered_pages':[1]}
            db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(fid,fingerprint,'test',db.dumps(value),'synthetic',task['id'],db.now()))
            return {'file_id':fid}
        finally:
            with lock:counter[0]-=1
    monkeypatch.setattr(material_summary,'generate',summarize)
    monkeypatch.setattr(tasks,'model_call',fake_model([]))
    auto.process(task,db.loads(task['payload']))
    assert counter==[0,3] and set(seen)=={f['id'] for f in files}
    assert len(db.rows('SELECT * FROM material_summaries'))==3
    row=db.one("SELECT payload FROM task_events WHERE task_id=? AND json_type(payload,'$.detail.material_workers')='object' ORDER BY id DESC LIMIT 1",(task['id'],))
    state=db.loads(row['payload'])['detail']['material_workers']
    assert state['limit']==3 and state['checked']==3 and state['active']==[]
    monkeypatch.setattr(material_summary,'generate',lambda *a,**k:pytest.fail('Existing summary was billed again'))
    auto.process(task,db.loads(task['payload']))


def test_legacy_frozen_policy_keeps_single_file_lane(client,monkeypatch):
    pid,files,task=setup(client,monkeypatch)
    from app.ai_runtime import policy
    protocol=policy.frozen(task);protocol.pop('cooperation',None)
    db.execute('UPDATE ai_task_protocols SET protocol=? WHERE task_id=?',(db.dumps(protocol),task['id']))
    lock=threading.Lock();counter=[0,0]
    def no_remote(task,payload):
        with lock:counter[0]+=1;counter[1]=max(counter[1],counter[0])
        try:time.sleep(.02);raise ValueError('synthetic local exception')
        finally:
            with lock:counter[0]-=1
    monkeypatch.setattr(material_summary,'generate',no_remote)
    monkeypatch.setattr(tasks,'model_call',fake_model([]))
    auto.process(task,db.loads(task['payload']))
    assert counter==[0,1]


def test_files_and_nested_summary_chunks_share_three_leaf_slots(client,monkeypatch):
    from test_material_summary import configured,value
    pid,files,task=setup(client,monkeypatch);configured(monkeypatch)
    monkeypatch.setattr(material_summary,'bounded_page_chunks',lambda *a,**k:[[{'page':1,'text':'原文第一段'}],[{'page':1,'text':'原文第二段','char_start':5}]])
    barrier=threading.Barrier(3);lock=threading.Lock();counts={'active':0,'peak':0,'chunks':0};decide=fake_model([])
    def model(task,system,user,manifest,**kwargs):
        content=db.loads(user)
        if manifest.get('purpose')!='material_summary':return decide(task,system,user,manifest,**kwargs)
        with lock:
            counts['active']+=1;counts['peak']=max(counts['peak'],counts['active'])
            if 'material_pages' in content:counts['chunks']+=1;ordinal=counts['chunks']
            else:ordinal=0
        try:
            if ordinal and ordinal<=3:barrier.wait(timeout=15)
            time.sleep(.03)
            return {'text':db.dumps(value()),'provider_snapshot':{'model':'synthetic'}}
        finally:
            with lock:counts['active']-=1
    monkeypatch.setattr(tasks,'model_call',model)
    auto.process(task,db.loads(task['payload']))
    assert counts['peak']==3 and counts['chunks']==6 and counts['active']==0
    assert len(db.rows('SELECT * FROM material_summaries'))==3
