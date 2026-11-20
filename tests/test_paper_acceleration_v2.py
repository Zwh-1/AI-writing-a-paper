"""V2 packing, explicit coverage, isolation and continuous queue regressions."""
from copy import deepcopy
import time
from threading import Event
import pytest
from test_workbench import client, project
from test_writing_flow_integration import writing_project,response
from test_review_batch_packing import _configured
from test_paper_delivery_pipeline import launch,run_task
from app import db, tasks, paper_writing as paper, paper_delivery_policy as delivery
from app import review_batching, writing_flow, paper_delivery_graph as graph
from app import paper_review_compact as compact, paper_work_units as units


def accelerate(task):
    body=db.loads(task['payload'])
    started=time.time()
    body['delivery_policy']={**delivery.POLICY,'acceleration_version':delivery.ACCELERATION,
        'root_task_id':task['id'],'started_at':started,'deadline_at':started+86400}
    task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    return task


def test_compact_99_claims_do_not_repeat_25_task_points(writing_project):
    task,section,context,manifest,paragraph,local=_configured(writing_project)
    accelerate(task)
    context['writing_brief']={'points':[{'id':'point-'+str(i),'text':'解释机制','required':True} for i in range(25)]}
    local['claim_checks']=[{**deepcopy(local['claim_checks'][0]),'claim_id':'claim-'+str(i)} for i in range(99)]
    result=writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    requests=[p for _,p in writing_project['sent'] if p.get('operation')=='verify_claim_batch']
    assert sorted(len(p['claims']) for p in requests)==[3,32,32,32]
    assert all(p['task_points']==[] and p['review_output_protocol']==compact.VERSION for p in requests)
    assert result['coverage_complete'] and len(result['claims'])==99
    assert review_batching.size(task,'semantic',16,6144,25)==32


def test_chapter_points_checked_once_with_complete_rules(writing_project):
    task,section,context,manifest,paragraph,_=_configured(writing_project)
    accelerate(task)
    context['writing_brief']={'points':[{'id':'point-'+str(i),'text':'解释机制','required':True} for i in range(5)]}
    context['rule_applications']=[{'id':'r'+str(i),'statement':'保持依据边界 '+str(i),'modality':'mandatory'} for i in range(155)]
    result=writing_flow._discourse(task,section,[paragraph,deepcopy(paragraph)],context,manifest)
    requests=[p for _,p in writing_project['sent'] if p.get('operation')=='review_candidate_discourse']
    assert len(requests)==4
    assert sum(bool(p.get('task_points')) for p in requests)==1
    assert len(result['rule_reviews'])==155 and result['coverage_complete']
    assert result['task_coverage']['complete'] and len(result['point_reviews'])==5


def test_locator_decode_preserves_verdict_and_rejects_unknown_or_missing_coverage():
    request={'review_output_protocol':compact.VERSION,
        'actual_sources':[{'id':'actual','text_ref':'s0','text':'没有执行测试。'}],
        'candidate_paragraphs':[{'text_ref':'p0','text':'仅分析测试定义。'}]}
    value={'coverage_complete':False,'claim_reviews':[{'claim_id':'c','support':'unsupported','source_refs':['s0']}],
        'point_reviews':[{'point_id':'t','status':'partial','paragraph_refs':['p0'],'reason':'缺运行数据'}]}
    decoded=db.loads(compact.decode(db.dumps(value),request))
    assert decoded['coverage_complete'] is False
    assert decoded['claim_reviews'][0]['support']=='unsupported'
    assert decoded['claim_reviews'][0]['source_quotes']==[{'source_id':'actual','quote':'没有执行测试。'}]
    assert decoded['point_reviews'][0]['evidence_text']=='仅分析测试定义。'
    bad=deepcopy(value);bad['claim_reviews'][0]['source_refs']=['s404']
    with pytest.raises(ValueError):compact.decode(db.dumps(bad),request)
    value.pop('coverage_complete')
    with pytest.raises(ValueError):compact.decode(db.dumps(value),request)


def test_point_check_needs_every_identity_and_actual_prose():
    expected=[{'id':'a','required':True},{'id':'b','required':True}]
    with pytest.raises(ValueError):compact.points({'point_reviews':[]},expected,[{'text':'真实正文'}])
    reviews=[{'point_id':p['id'],'status':'complete','paragraph_indices':[0],'evidence_text':'捏造'} for p in expected]
    rows,coverage=compact.points({'point_reviews':reviews},expected,[{'text':'真实正文'}])
    assert not coverage['complete'] and all(p['status']=='unknown' for p in rows)


def test_equivalent_rule_compilation_preserves_strength_conditions_and_all_ids(writing_project):
    from app.paper_rule_obligations import compile,expand
    task,*_=_configured(writing_project);accelerate(task)
    base={'statement':'有条件说明机制','modality':'mandatory','conditions':{'scope':'static'}}
    rules=[{'id':'a',**base},{'id':'b',**deepcopy(base)},
           {'id':'c',**base,'modality':'recommended'},
           {'id':'d',**base,'conditions':{'scope':'observed'}}]
    representatives,members=compile(task,rules)
    assert len(representatives)==3 and members['a']==['a','b']
    reviews,findings=expand([{'rule_id':'a','status':'violation'}],
                           [{'rule_id':'a','kind':'rule_application'}],members)
    assert {row['rule_id'] for row in reviews}=={row['rule_id'] for row in findings}=={'a','b'}


def test_exact_check_obligation_reuses_unaffected_scope_but_provided_prose_invalidates(writing_project):
    task,section,context,manifest,paragraph,local=_configured(writing_project)
    accelerate(task)
    body=db.loads(task['payload']);body['verification_scope_version']='claim_window_v2'
    task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    context['paper_draft_sections']=[{'section_id':'unprovided','text':'旧的无关章节'}]
    first=writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    sent=len(writing_project['sent'])
    context['paper_draft_sections'][0]['text']='修改后的无关章节'
    manifest['argument_plan_hash']='changed-navigation'
    second=writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    assert second['claims']==first['claims'] and len(writing_project['sent'])==sent
    paragraph['text']+='新增实际正文条件。'
    writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    assert len(writing_project['sent'])>sent


def test_exact_check_receipt_revalidates_revoked_source(writing_project):
    from fastapi import HTTPException
    task,section,context,manifest,paragraph,local=_configured(writing_project)
    accelerate(task)
    writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    sent=len(writing_project['sent'])
    writing_project['client'].patch('/api/v1/files/'+writing_project['file']['id'],json={'egress':'local_only'})
    with pytest.raises((HTTPException,ValueError)):
        writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    assert len(writing_project['sent'])==sent


def test_v2_larger_batch_rechecks_its_changed_actual_scope(writing_project):
    task,section,context,manifest,paragraph,local=_configured(writing_project)
    accelerate(task)
    body=db.loads(task['payload']);body['verification_scope_version']='claim_window_v2'
    task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    paragraphs=[deepcopy(paragraph) for _ in range(9)]
    template=local['claim_checks'][0]
    local['claim_checks']=[{**deepcopy(template),'claim_id':'c'+str(i),
        'paragraph_index':0 if i<13 else 4 if i<26 else 8} for i in range(27)]
    first=writing_flow._semantic(task,section,paragraphs,context,manifest,local)
    assert len(writing_project['sent'])==1 and len(first['claims'])==27
    paragraphs[0]['text']+='新增实际正文条件。'
    second=writing_flow._semantic(task,section,paragraphs,context,manifest,local)
    assert len(writing_project['sent'])==2 and len(second['claims'])==27
    assert second['coverage_complete'] and all(row['quote_verified'] for row in second['claims'])
    assert second['global_coherence']['coverage_complete'] is False


def test_locator_only_transport_passes_existing_quote_and_task_checks(writing_project,monkeypatch):
    from app import provider
    task,section,context,manifest,paragraph,local=_configured(writing_project)
    accelerate(task)
    context['rule_applications']=[{'id':'rule','statement':'保留条件','modality':'mandatory'}]
    context['writing_brief']={'points':[{'id':'point','text':'解释机制','required':True}]}
    def transport(system,user,images=None):
        packet=db.loads(user)
        if packet['operation']=='verify_claim_batch':
            return response({'coverage_complete':True,'claim_reviews':[
                {'claim_id':row['claim_id'],'support':'supported','source_refs':[packet['actual_sources'][0]['text_ref']],
                 'reason':'按给定原文保留范围'} for row in packet['claims']],'findings':[]})
        return response({'coverage_complete':True,'findings':[],
            'rule_reviews':[{'rule_id':row['id'],'status':'satisfied','paragraph_refs':['p0'],'reason':'正文保留条件'}
                            for row in packet['rule_applications']],
            'point_reviews':[{'point_id':row['id'],'status':'complete','paragraph_refs':['p0'],'reason':'正文解释机制'}
                             for row in packet.get('task_points',[])]})
    monkeypatch.setattr(provider,'generate',transport)
    semantic=writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    discourse=writing_flow._discourse(task,section,[paragraph],context,manifest)
    compact.merge_task_coverage(task,semantic,discourse)
    assert semantic['coverage_complete'] and all(row['quote_verified'] for row in semantic['claims'])
    assert semantic['task_coverage']['complete'] and discourse['rule_coverage_complete']


def running(client):
    task=tasks.enqueue(project(client),'write_paper',{'delivery_mode':'one_day','budget_limit':10})
    db.execute("UPDATE tasks SET status='running',result=? WHERE id=?",(db.dumps({'root':'untouched'}),task['id']))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def test_unit_checkpoint_is_separate_and_completed_replay_does_not_execute(client):
    task=running(client);called=[]
    def operation():
        called.append(True)
        paper.checkpoint(task['id'],{'checkpoint':'only-this-unit'})
        assert units.load_output(task)=={'checkpoint':'only-this-unit'}
        return {'result':'saved'}
    first=units.execute(task,'s','draft','input',{},operation)
    second=units.execute(task,'s','draft','input',{},operation)
    assert first==second=={'result':'saved'} and called==[True]
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])=={'root':'untouched'}


def test_old_parent_epoch_cannot_commit_or_erase_successor(client):
    task=running(client)
    def operation():
        db.execute('UPDATE tasks SET attempt=attempt+1 WHERE id=?',(task['id'],))
        paper.checkpoint(task['id'],{'must':'not commit'})
    with pytest.raises(InterruptedError):units.execute(task,'s','draft','input',{},operation)
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])=={'root':'untouched'}


def test_unit_progress_does_not_publish_parent_percentage(client):
    task=running(client)
    tasks.event(task['id'],'整篇协调进度',20)
    def operation():
        tasks.event(task['id'],'单个章节完成',99)
        row=db.one('SELECT phase,progress FROM tasks WHERE id=?',(task['id'],))
        assert row=={'phase':'整篇协调进度','progress':20}
        return {}
    units.execute(task,'section','draft','input',{},operation)
    last=db.loads(db.one('SELECT payload FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 1',
                        (task['id'],))['payload'])
    assert last['detail']['work_unit']['local_progress']==99
    tasks.event(task['id'],'等待全文核验',40)
    assert db.one('SELECT progress FROM tasks WHERE id=?',(task['id'],))['progress']==40


def test_stale_unit_cannot_publish_progress_without_an_outer_owner_scope(client):
    task=running(client)
    tasks.event(task['id'],'新执行者进度',20)
    def operation():
        db.execute('UPDATE tasks SET attempt=attempt+1 WHERE id=?',(task['id'],))
        tasks.event(task['id'],'旧单元不能覆盖',99)
        return {}
    with pytest.raises(InterruptedError):units.execute(task,'s','draft','input',{},operation)
    assert db.one('SELECT phase,progress FROM tasks WHERE id=?',(task['id'],))=={'phase':'新执行者进度','progress':20}


def test_unknown_unit_without_resolved_request_evidence_never_reenters_operation(client):
    from app.provider import ProviderError
    task=running(client);calls=[]
    def uncertain():
        calls.append(True)
        raise ProviderError('synthetic unknown',unknown=True)
    for _ in range(2):
        with pytest.raises(ProviderError):units.execute(task,'s','draft','input',{},uncertain)
    assert calls==[True]


def test_pipeline_http_limit_includes_drafts_and_nested_reviews(client):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from threading import Lock
    from app.ai_runtime.parallel import session,http_slot,run
    task=running(client);active=0;peak=0;guard=Lock()
    def wire():
        nonlocal active,peak
        with http_slot(task):
            with guard:active+=1;peak=max(peak,active)
            time.sleep(.03)
            with guard:active-=1
    def review():return run(task,{str(i):wire for i in range(6)})
    with session(task),ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(copy_context().run,operation) for operation in (wire,wire,review)]
        for future in futures:future.result(timeout=15)
    assert 1<peak<=3 and active==0


def test_review_starts_while_another_independent_draft_is_waiting(writing_project,monkeypatch):
    env=writing_project
    response=env['client'].post(f'/api/v1/projects/{env["pid"]}/sections',json={'title':'独立小节','kind':'methods'})
    second=response.json()['id']
    waiting=Event();reviewing=Event();original_draft=tasks._chapter_draft;original_review=graph._review
    def draft(task,section,state):
        if section['id']==second:
            waiting.set()
            assert reviewing.wait(30),'review did not overlap draft'
        return original_draft(task,section,state)
    def review(task,item):
        if item['section_id']==env['sid']:
            assert waiting.wait(30)
            reviewing.set()
        return original_review(task,item)
    monkeypatch.setattr(tasks,'_chapter_draft',draft)
    monkeypatch.setattr(graph,'_review',review)
    monkeypatch.setattr(paper,'_run_whole_paper_review',lambda *args:{'status':'completed','coverage_complete':True})
    tid=launch(env);run_task(tid)
    task=db.one('SELECT * FROM tasks WHERE id=?',(tid,))
    assert task['status']=='succeeded',task['error']
    assert reviewing.is_set()
    output=db.loads(task['result'])
    assert len(output['delivery_pipeline']['units'])==4
    assert all(row['delivery_review']['status']=='reviewed' for row in output['paper_sections'])
