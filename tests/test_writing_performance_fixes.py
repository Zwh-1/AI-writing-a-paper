"""Production writing paths with isolated storage and synthetic transports."""
from copy import deepcopy
import threading
import time

import pytest

from test_workbench import client, project  # noqa: F401
from test_writing_flow_integration import writing_project, response, write  # noqa: F401
from test_writing_flow_safety import _running
from test_expense_evidence import configured, import_tariff, seed
from app import db, provider, tasks, writing_flow, expense_evidence, project_understanding
from app.ai_runtime import parallel, policy, receipts
from app.summary_billing import BudgetExceeded


def test_project_understanding_accepts_valid_read_only_request():
    grounding={'snapshot_id':'snapshot','questions':[{'id':'business'},{'id':'overview'}]}
    value={'read_requests':[{'question_id':'business','path':'service.py','line_start':1,'line_end':20}]}
    result=project_understanding.parse(db.dumps(value),grounding,[])
    assert result['read_requests']==value['read_requests']
    assert {row['question_id'] for row in result['observations']}=={'business','overview'}
    assert all(row['status']=='unknown' and not row['evidence_ids'] for row in result['observations'])
    value['read_requests'][0]['line_end']=200
    with pytest.raises(ValueError,match='行范围'):project_understanding.parse(db.dumps(value),grounding,[])


def test_project_read_requests_split_into_exact_complete_line_evidence(monkeypatch):
    from app.writing_agent import repository
    lines=['outside requested range\n']*9+['中'*900+'\r\n']*3+['尾行无换行']
    body=''.join(lines);calls=[]
    def read(pid,sid,path,line_start,line_end,remote=False,char_start=None,char_end=None):
        calls.append((pid,sid,path,line_start,line_end,remote))
        start=len(''.join(lines[:line_start-1]));text=''.join(lines[line_start-1:line_end])
        return {'text':text,'line_start':line_start,'line_end':min(line_end,len(lines)),
                'char_start':start,'char_end':start+len(text)}
    monkeypatch.setattr(repository,'read',read)
    request={'question_id':'business','path':'README.md','line_start':10,'line_end':20}
    ranges=project_understanding._read_request_ranges('p','s',[request])
    assert calls==[('p','s','README.md',10,20,True)]
    assert [(row['line_start'],row['line_end']) for row in ranges]==[(10,11),(12,13)]
    fragments=[body[row['char_start']:row['char_end']] for row in ranges]
    assert ''.join(fragments)==''.join(lines[9:])
    assert all(len(text.encode('utf-8'))<=6000 for text in fragments)
    assert request['line_end']==20


@pytest.mark.parametrize('line,requests,limit',[
    ('x'*6001+'\n',1,None),
    ('x'*5999+'\n',6,None),
    ('x'*5999+'\n',7,'36000'),
],ids=['long-line-exact-ranges','six-complete-ranges','total-byte-cap'])
def test_project_read_request_byte_limits_preserve_whole_source(monkeypatch,line,requests,limit):
    from app.writing_agent import repository
    from fastapi import HTTPException
    monkeypatch.setattr(repository,'read',lambda *a,**k:{'text':line,'line_start':1,'line_end':1,
        'char_start':0,'char_end':len(line)})
    request={'question_id':'business','path':'service.py','line_start':1,'line_end':1}
    if limit:
        with pytest.raises(HTTPException,match=limit):
            project_understanding._read_request_ranges('p','s',[request]*requests)
    else:
        ranges=project_understanding._read_request_ranges('p','s',[request]*requests)
        assert all(row['byte_count']<=6000 for row in ranges)
        assert ''.join(line[row['char_start']:row['char_end']] for row in ranges)==line*requests
        assert request=={'question_id':'business','path':'service.py','line_start':1,'line_end':1}


def test_known_unit_in_source_field_is_typed_before_review():
    from app.writing_evidence_quality import normalize_candidate_links
    candidate={'paragraphs':[{'text':'保留原句。','source_ids':['unit','source'],
        'claim_spans':[{'local_id':'c','text':'保留原句。','source_ids':['unit']}]}]}
    context={'sources':[{'id':'source'}],'knowledge_units':[{'unit_id':'unit'}]}
    normalized,changes=normalize_candidate_links(candidate,context)
    paragraph=normalized['paragraphs'][0]
    assert paragraph['source_ids']==['source'] and paragraph['knowledge_unit_ids']==['unit']
    assert paragraph['claim_spans'][0]['knowledge_unit_ids']==['unit'] and len(changes)==2
    assert candidate['paragraphs'][0]['source_ids']==['unit','source']
    value,_,error=tasks.candidate_for_context(db.dumps({'paragraphs':[{'text':'正文','source_ids':['unread']}]}),context)
    assert value is None and '未提供' in error


def test_cache_identity_retains_permission_and_read_range_boundaries():
    original={'section_id':'s','permission_stamps':{'e':'allowed'},
              'source_read_scopes':{'source':{'text_hash':'original'}},'asset_versions':{'a':'v1'}}
    for key in ('permission_stamps','source_read_scopes','asset_versions'):
        changed=deepcopy(original);changed[key]={}
        assert writing_flow._cached_input_manifest(original)!=writing_flow._cached_input_manifest(changed)
    from app.ai_graphs.chapter import node_input
    assert node_input({'manifest':original})==node_input({'manifest':{**original,'project_snapshot_used':True}})
    assert writing_flow._cached_input_manifest(original)==writing_flow._cached_input_manifest({**original,'project_snapshot_used':True})
    assert node_input({'manifest':original})!=node_input({'manifest':{**original,'project_snapshot_used':False}})


def _strict_task(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);import_tariff(client,pid,cfg)
    task=tasks.enqueue(pid,'expense_test',{})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],)),cfg


def test_real_calls_overlap_under_strict_billing_and_share_nested_limit(client,monkeypatch):
    task,cfg=_strict_task(client,monkeypatch)
    marker=threading.Lock();barrier=threading.Barrier(3);active=peak=0
    def transport(system,user,images=None):
        nonlocal active,peak
        with marker:active+=1;peak=max(peak,active)
        if user.startswith('first'):barrier.wait(timeout=15)
        time.sleep(.02)
        with marker:active-=1
        return {'text':'{}','usage':{'input_tokens':10,'output_tokens':5},
                'cost':.00003,'remote_id':user,'request_hash':'synthetic-'+user}
    monkeypatch.setattr(provider,'generate',transport)
    def call(name):return tasks.model_call(task,'system',name,{})
    result=parallel.run(task,{
        'semantic':lambda:parallel.run(task,{str(i):(lambda i=i:call('first-s'+str(i))) for i in range(3)}),
        'discourse':lambda:parallel.run(task,{str(i):(lambda i=i:call('first-d'+str(i))) for i in range(3)})},coordinators=True)
    assert result and peak==3
    assert len(db.rows("SELECT * FROM generation_runs WHERE status='completed'"))==6
    assert not parallel.active_run_ids(task)
    # Every known amount still has the scoped tariff and exact usage basis.
    assert expense_evidence.unsupported_cost_runs(task['project_id'])==[]


def test_parallel_reservations_cannot_overdraw_task_budget(client,monkeypatch):
    from app.paper_writing import frozen_state
    task,cfg=_strict_task(client,monkeypatch)
    task['kind']='write_paper';task['payload']=db.dumps({'budget_limit':.045,'snapshot':frozen_state(task['project_id'])})
    db.execute('UPDATE tasks SET kind=?,payload=? WHERE id=?',(task['kind'],task['payload'],task['id']))
    entered=threading.Event();release=threading.Event();calls=[]
    def transport(system,user,images=None):
        calls.append(user);entered.set();release.wait(timeout=15)
        return {'text':'{}','usage':{'input_tokens':10,'output_tokens':5},'cost':.00003,'remote_id':user,'request_hash':'synthetic-'+user}
    monkeypatch.setattr(provider,'generate',transport)
    def first():return tasks.model_call(task,'system','first',{})
    def second():
        assert entered.wait(timeout=15)
        try:return tasks.model_call(task,'system','second',{})
        finally:release.set()
    with pytest.raises(BudgetExceeded):parallel.run(task,{'first':first,'second':second})
    assert calls==['first']


def test_unknown_result_is_not_exempted_by_parallel_scope(client,monkeypatch):
    task,cfg=_strict_task(client,monkeypatch)
    def operation():
        rid=db.uid()
        db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
            (rid,task['id'],task['project_id'],'outcome_unknown',cfg['model'],cfg['protocol'],db.dumps({'task_attempt':1}),.1,db.now()))
        parallel.register_run(task,rid)
        assert rid not in parallel.active_run_ids(task)
        with pytest.raises(provider.ProviderError):receipts.unresolved(task)
        with pytest.raises(BudgetExceeded,match='未核实'):
            tasks.model_call(task,'system','must not send',{})
        return True
    monkeypatch.setattr(provider,'generate',lambda *a,**k:pytest.fail('unknown request replayed'))
    assert parallel.run(task,{'check':operation,'other':lambda:True})['check']


def test_graph_quality_lanes_overlap_in_actual_writer(writing_project,monkeypatch):
    e=writing_project;policy.save({'max_parallel_checks':2})
    barrier=threading.Barrier(2);seen=set()
    def transport(system,user,images=None):
        body=db.loads(user)
        if body.get('operation') in ('verify_claim_batch','review_candidate_discourse'):
            seen.add(body['operation']);barrier.wait(timeout=20)
            if body['operation']=='review_candidate_discourse':time.sleep(.1)
        return e['transport'](system,user,images)
    monkeypatch.setattr(provider,'generate',transport)
    _,result=write(e)
    assert seen=={'verify_claim_batch','review_candidate_discourse'}
    assert result['writing_quality']['semantic']['coverage_complete']
    assert result['writing_quality']['discourse']['coverage_complete']


def test_ledger_exposes_reported_reasoning_and_output_overrun(client,monkeypatch):
    task,cfg=_strict_task(client,monkeypatch)
    cfg={**cfg,'max_output_tokens':128,'thinking_enabled':False}
    rid=seed(task['project_id'],cfg,cost=.00082)
    usage={'input_tokens':100,'output_tokens':180,
           'raw':{'completion_tokens_details':{'reasoning_tokens':150}}}
    db.execute('UPDATE generation_runs SET usage=? WHERE id=?',(db.dumps(usage),rid))
    row=next(row for row in expense_evidence.ledger(task['project_id'])['runs'] if row['id']==rid)
    assert row['kind']=='supported_estimate' and row['amount']==.00082
    assert any('关闭思考' in gap for gap in row['gaps'])
    assert any('超过请求上限128' in gap for gap in row['gaps'])


def test_resumed_attempt_keeps_failure_history_and_measures_current_queue(client,monkeypatch):
    pid=project(client);task=tasks.enqueue(pid,'fixture',{})
    db.execute('UPDATE tasks SET created_at=? WHERE id=?',('2026-01-01T00:00:00+00:00',task['id']))
    def fail(task):raise ValueError('合成的阶段容量错误')
    monkeypatch.setattr(tasks,'dispatch',fail)
    assert tasks.run_one(task['id'])
    db.execute("UPDATE tasks SET status='queued',error=NULL,updated_at=? WHERE id=?",(db.now(),task['id']))
    monkeypatch.setattr(tasks,'dispatch',lambda task:{'complete':True})
    assert tasks.run_one(task['id'])
    events=[db.loads(row['payload']) for row in db.rows(
        "SELECT payload FROM task_events WHERE task_id=? AND event_type='attempt_finished' ORDER BY id",(task['id'],))]
    assert [row['status'] for row in events]==['failed','succeeded']
    assert events[0]['error']=='合成的阶段容量错误' and events[1]['error'] is None
    assert all(row['queue_ms']<60_000 for row in events)
