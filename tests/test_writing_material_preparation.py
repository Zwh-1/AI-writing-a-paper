"""Durable originals, incremental retrieval and honest recovery progress."""
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter

import pytest
from fastapi import HTTPException

from test_writing_agent import env, start, finish, fake_model
from app import db, tasks, provider, parsers, documents, security, knowledge_units as units, document_reading as reader
from app.query_observer import observe
from app.writing_agent import preparation, context, evidence, coordinator, profiles, sentences
from app.writing_agent.common import blob, unblob, digest


def material(e, name='original.txt', paragraphs=4, egress='selected_content'):
    text='\n\n'.join(f'第{i}项研究仅适用于当前样本；结果与局限需要逐项核对。' for i in range(paragraphs))
    original,_=parsers.register_file(e['pid'], name, text.encode('utf-8'), egress=egress)
    parsers.parse_file(original['id'], native_only=True)
    return original


def load(e, session, extra=()):
    return preparation.load(session, profiles.get(e['pid'],e['profile']['id']), list(extra), lambda: None)


def test_initial_context_survives_worker_restart_and_is_not_mutated_by_stages(env, monkeypatch):
    calls=fake_model(monkeypatch)
    session=start(env)
    assert not calls
    initial=load(env,session)
    # A fresh interpreter has none of this process's caches or monkeypatches.
    script=('from app import db; from app.writing_agent import preparation; '
            'from app.writing_agent.common import digest; import sys; '
            'session=db.one("SELECT * FROM writing_sessions WHERE id=?",(sys.argv[1],)); '
            'print(digest(preparation.load(session,{"route_fingerprint":sys.argv[2]},[],lambda:None)))')
    root=Path(__file__).resolve().parents[1]
    child=subprocess.run([sys.executable,'-c',script,session['id'],initial[1]['profile_fingerprint']],
        cwd=root,env={**os.environ,'PAPER_DATA_DIR':str(env['path']),'PYTHONPATH':str(root/'backend'),'PYTHONUTF8':'1'},
        capture_output=True,text=True,encoding='utf-8',timeout=45)
    assert child.returncode==0,child.stderr
    assert child.stdout.strip()==digest(initial)
    def unexpected(*args, **kwargs):
        pytest.fail('a later stage rebuilt the initial materials')
    monkeypatch.setattr(context,'assemble',unexpected)
    import app.project_grounding as grounding
    monkeypatch.setattr(grounding,'collect',unexpected)
    # Loading is based on persisted content, with independent mutable copies.
    data,manifest=load(env,session)
    data['evidence'].clear();manifest['evidence_versions'].clear()
    assert load(env,session)==initial
    result=finish(env,session)
    assert result['status']=='needs_review',result
    assert load(env,session)==initial
    events=db.rows("SELECT payload FROM task_events WHERE event_type='local_preparation'")
    operations={db.loads(row['payload'])['operation'] for row in events}
    assert operations=={'validate_inputs','load_materials','merge_investigation','restore_memory','attach_task_spec','fit_and_save_context'}
    assert all(db.loads(row['payload'])['duration_ms']>=0 for row in events)


def test_catalogue_checkpoints_each_file_and_only_builds_missing_structures(env, monkeypatch):
    originals=[material(env,'a.txt',3),material(env,'b.txt',5)]
    actual=units.build;builds=[];failed={'once':False}
    def build(pid,fid,**kwargs):
        builds.append(fid)
        if fid==originals[1]['id'] and not failed['once']:
            failed['once']=True
            raise OSError('isolated local interruption')
        return actual(pid,fid,**kwargs)
    monkeypatch.setattr(units,'build',build)
    first=preparation.prepare_catalogue(env['pid'])
    assert first['ready']==1 and first['gaps']==[originals[1]['id']]
    assert db.setting('writing_material_file:'+env['pid']+':'+originals[0]['id'])['status']=='ready'
    second=preparation.prepare_catalogue(env['pid'])
    assert second['ready']==2 and not second['gaps']
    assert builds.count(originals[0]['id'])==1 and builds.count(originals[1]['id'])==2
    preparation.prepare_catalogue(env['pid'])
    assert len(builds)==3
    assert second['semantic_support']=='not_assessed'


def test_catalogue_keeps_pending_and_blocked_sources_as_explicit_gaps(env):
    blocked=material(env,'blocked.txt',egress='local_only')
    pending,_=parsers.register_file(env['pid'],'pending.txt',b'not parsed yet')
    result=preparation.prepare_catalogue(env['pid'])
    statuses={item['file_id']:item['status'] for item in result['files']}
    assert statuses[blocked['id']]=='access_blocked'
    assert statuses[pending['id']]=='pending_source'
    assert not db.rows('SELECT * FROM knowledge_parses')


def test_incremental_originals_keep_citation_locators_and_version_guards(env, monkeypatch):
    original=material(env)
    response=env['client'].post(f'/api/v1/projects/{env["pid"]}/references',json={
        'file_id':original['id'],'metadata':{'title':'Isolated source'}})
    assert response.status_code==200,response.text
    reference=response.json()['id']
    session=start(env)
    parse=db.one('SELECT parse_id FROM knowledge_heads WHERE file_id=?',(original['id'],))['parse_id']
    uid=db.one('SELECT id FROM knowledge_units WHERE parse_id=? ORDER BY ordinal LIMIT 1',(parse,))['id']
    source=db.one('SELECT id FROM sources WHERE file_id=? LIMIT 1',(original['id'],))['id']
    reading=reader.create(env['pid'],{'file_id':original['id'],'section_id':env['sid'],'question':'本次材料有哪些适用条件？'})
    reader.read_range(env['pid'],reading['id'],{'ordinal_start':1,'ordinal_end':2})
    extra=[evidence.create(env['pid'],{'kind':'literature','origin_type':typ,'origin_id':identity})['id']
           for typ,identity in [('source',source),('knowledge_unit',uid),('document_reading',reading['id'])]]
    actual=context.extend_evidence;extensions=[]
    def extend(*args):
        extensions.append(args[-1]);return actual(*args)
    monkeypatch.setattr(context,'extend_evidence',extend)
    def unexpected(*args,**kwargs):pytest.fail('incremental read rescanned project')
    monkeypatch.setattr(context,'assemble',unexpected)
    data,manifest=load(env,session,extra)
    assert set(extra)<=set(manifest['pinned_evidence_ids'])
    assert set(extra)<=set(manifest['source_evidence'])
    assert original['id'] in manifest['file_ids']
    assert manifest['knowledge_read_scopes'][uid]['parse_id']==parse
    assert reading['id'] in manifest['document_reading_versions']
    book=next(row for row in data['references'] if row['id']==reference)
    assert source in book['source_ids'] and uid in book['knowledge_unit_ids']
    assert reading['id'] in book['document_reading_ids']
    assert reference in manifest['reference_versions'] and reference in manifest['reference_metadata_hashes']
    assert load(env,session,extra)==(data,manifest)
    assert len(extensions)==1
    # The extra is absent from the session's initial manifest, but its saved
    # version must still be checked on every subsequent load.
    evidence.set_validity(env['pid'],extra[0],'revoked')
    with pytest.raises(HTTPException,match='409'):
        load(env,session,extra)


def test_existing_investigation_evidence_is_pinned_without_recollecting(env):
    session=start(env)
    _,manifest=load(env,session,[env['eid']])
    assert env['eid'] in manifest['pinned_evidence_ids']
    assert load(env,session)[1]['pinned_evidence_ids']==manifest['pinned_evidence_ids']


@pytest.mark.parametrize('change',['permission','source','rules'])
def test_prepared_context_rechecks_current_sources_before_any_request(env,monkeypatch,change):
    calls=fake_model(monkeypatch);session=start(env)
    if change=='permission':
        db.execute("UPDATE repository_bindings SET egress_policy='local_only' WHERE id=?",(env['binding']['id'],))
    elif change=='source':
        evidence.set_validity(env['pid'],env['eid'],'revoked')
    else:
        db.execute('UPDATE projects SET rule_package_id=NULL WHERE id=?',(env['pid'],))
    result=finish(env,session)
    assert result['status']=='stale',result
    assert not calls


def test_missing_preparation_is_explicit_and_never_silently_rebuilt(env,monkeypatch):
    session=start(env)
    db.execute('DELETE FROM settings WHERE key=?',('writing_prepared_context:'+session['id'],))
    def unexpected(*args,**kwargs):pytest.fail('silently rebuilt missing prepared input')
    monkeypatch.setattr(context,'assemble',unexpected)
    with pytest.raises(HTTPException) as exc:load(env,session)
    assert exc.value.detail['code']=='PREPARATION_MISSING'


def test_legacy_session_keeps_original_input_protocol(env,monkeypatch):
    fake_model(monkeypatch);session=start(env)
    policy=db.loads(session['policy_json']);policy.pop('material_preparation_version')
    db.execute('UPDATE writing_sessions SET policy_json=? WHERE id=?',(db.dumps(policy),session['id']))
    db.execute('DELETE FROM settings WHERE key=?',('writing_prepared_context:'+session['id'],))
    actual=context.assemble;assemblies=[]
    def assemble(*args,**kwargs):
        assemblies.append(args[1]);return actual(*args,**kwargs)
    monkeypatch.setattr(context,'assemble',assemble)
    result=finish(env,session)
    assert result['status']=='needs_review',result
    assert len(assemblies)==len(result['steps'])==7


def test_incremental_execution_record_refreshes_results_gaps_and_locators(env):
    db.execute("UPDATE sections SET kind='results' WHERE id=?",(env['sid'],))
    session=start(env)
    assert any(gap['code']=='EXECUTION_RECORD_MISSING' for gap in load(env,session)[0]['section_evidence_assessment']['gaps'])
    metadata={'actual_execution':True,'run_id':'isolated-run','snapshot_id':env['snapshot']['id'],
              'command':['fixture','--check'],'exit_code':0,'fixture':True,'egress':'selected_content'}
    aid=db.uid();sha=security.put_blob(b'isolated execution record')
    db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,env['pid'],'fixture execution','test_run',sha,db.dumps(metadata),db.now()))
    item=evidence.sync_artifact(env['pid'],aid)
    data,_=load(env,session,[item['id']])
    assessment=data['section_evidence_assessment']
    assert assessment['status']=='ready' and not assessment['gaps']
    assert item['id'] in assessment['available_source_types']['execution_record']
    assert data['chapter_materials']['execution_records'][0]['evidence_ids']==[item['id']]
    assert assessment['semantic_support']=='not_granted'


def test_reading_validation_scans_each_original_once_per_operation(env,monkeypatch):
    original=material(env,paragraphs=48)
    units.build(env['pid'],original['id'])
    reading=reader.create(env['pid'],{'file_id':original['id'],'question':'核对逐段适用范围'})
    reader.read_range(env['pid'],reading['id'],{'ordinal_start':1,'ordinal_end':48,'max_chars':80000})
    actual=db.rows;scans=[]
    def rows(sql,params=()):
        if 'FROM sources WHERE file_id=' in sql:scans.append(sql)
        return actual(sql,params)
    monkeypatch.setattr(db,'rows',rows)
    results=[]
    # unwrap reproduces the old record path without its new read/cache scopes.
    for operation in (inspect.unwrap(reader.record),reader.record):
        scans.clear();started=perf_counter()
        with db.read_session(),observe() as queries:result=operation(env['pid'],reading['id'],remote=True)
        results.append({'duration_ms':round((perf_counter()-started)*1000,3),
                        'original_scans':len(scans),'queries':dict(queries['counts'])})
        assert result[3] and len(result[4])==48
    assert results[0]['original_scans']==49 and results[1]['original_scans']==1
    assert results[1]['queries']['reads']<results[0]['queries']['reads']
    print('READING_PREPARATION_BENCHMARK='+json.dumps(results))
    # Neither source edits nor permission changes can reuse the previous scope.
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    with pytest.raises(HTTPException):reader.record(env['pid'],reading['id'],remote=True)


def annotation_transport(monkeypatch, *, unknown=False, invalid=False):
    import threading
    calls=fake_model(monkeypatch);actual=provider.generate;batches=[];failed={'once':False}
    first_round=set();lock=threading.Lock();entered=threading.Barrier(3)
    def generate(system,user,images=None):
        frame=json.loads(user);data=json.loads(frame['messages'][0]['content'])
        if '返回 {"paragraphs"' in system:
            answer={'paragraphs':[{'local_id':'p1','text':'。'.join('只有发行方且启用时允许操作'+str(i) for i in range(6))+'。'}],'missing_materials':[]}
            envelope={'agent_transport':True,'text':json.dumps(answer,ensure_ascii=False),'tool_calls':[],
                      'message':None,'items':[],'finish':'stop','reported_model':'fixture'}
            return {'text':json.dumps(envelope,ensure_ascii=False),'usage':{'input_tokens':50,'output_tokens':100},
                    'cost':0,'remote_id':'fixture-long','request_hash':digest(user)}
        if '独立阅读冻结候选' in system:
            index=data['batch_scope']['index'];batches.append(index)
            with lock:
                first=index not in first_round;first_round.add(index)
            # Every independent first-round send starts before one sibling fails.
            if first:entered.wait(timeout=12)
            if index==1 and not failed['once']:
                failed['once']=True
                if invalid:
                    response=actual(system,user,images)
                    envelope=json.loads(response['text']);answer=json.loads(envelope['text'])
                    answer['sentences'][0]['claims'][0]['evidence_ids']=['not-provided']
                    envelope['text']=json.dumps(answer);response['text']=json.dumps(envelope)
                    return response
                raise provider.ProviderError('isolated annotation interruption',unknown=unknown)
        return actual(system,user,images)
    monkeypatch.setattr(provider,'generate',generate)
    return calls,batches


@pytest.mark.parametrize('unknown',[False,True])
def test_annotation_resumes_only_missing_batches_and_preserves_unknown_requests(env,monkeypatch,unknown):
    _,batches=annotation_transport(monkeypatch,unknown=unknown)
    session=finish(env,start(env))
    assert session['status']==('outcome_unknown' if unknown else 'failed'),session
    step=session['steps'][-1];checkpoint=unblob(step['output_blob'])
    assert set(checkpoint['annotation_checkpoint']['parts'])=={'0','2'}
    unknown_ids=[row['id'] for row in db.rows("SELECT id FROM generation_runs WHERE status='outcome_unknown'")]
    if unknown:
        assert unknown_ids
        with pytest.raises(HTTPException):coordinator.resume(env['pid'],session['id'])
    coordinator.resume(env['pid'],session['id'],acknowledge_unknown=unknown)
    result=finish(env,session)
    assert result['status']=='needs_review',result
    assert sorted(batches)==[0,1,1,2]
    for identity in unknown_ids:
        assert db.one('SELECT status FROM generation_runs WHERE id=?',(identity,))['status']=='outcome_unknown'
    analysis=db.one('SELECT id FROM document_analyses WHERE candidate_id=?',(result['candidates'][-1]['id'],))
    final=sentences.get(env['pid'],analysis['id'])
    assert final['coverage']['total']==6 and final['coverage']['unclassified']==0


def test_invalid_annotation_part_is_not_checkpointed_as_completed(env,monkeypatch):
    _,batches=annotation_transport(monkeypatch,invalid=True)
    session=finish(env,start(env))
    assert session['status']=='failed',session
    checkpoint=unblob(session['steps'][-1]['output_blob'])['annotation_checkpoint']
    assert set(checkpoint['parts'])=={'0','2'}
    assert sorted(batches)==[0,1,2]


@pytest.mark.parametrize('change',['candidate','profile'])
def test_annotation_checkpoint_rejects_changed_candidate_or_model(env,monkeypatch,change):
    _,batches=annotation_transport(monkeypatch)
    session=finish(env,start(env))
    assert session['status']=='failed',session
    if change=='candidate':
        candidate=session['candidates'][-1]
        document=documents.text_document('这是另一份候选，不能套用已完成的标注。')
        db.execute('UPDATE writing_candidates SET document_blob=?,text_hash=? WHERE id=?',
                   (blob(document),digest(document),candidate['id']))
    else:
        profile=profiles.create(env['pid'],{'role':'verify','configuration':{'route':'primary','max_output_tokens':1024}})
        coordinator.reconfigure(env['pid'],session['id'],{'stage_profiles':{'annotation':profile['id']},
                                                         'note':'隔离测试切换标注配置，旧批次不能混用'})
    coordinator.resume(env['pid'],session['id'])
    result=finish(env,session)
    assert result['status']=='stale',result
    assert sorted(batches)==[0,1,2]


@pytest.mark.parametrize('completed',[False,True])
def test_watchdog_uses_completed_local_work_but_still_restarts_real_stalls(monkeypatch,completed):
    class WorkerExit(BaseException):pass
    class Stop:
        checks=0
        def wait(self,_):self.checks+=1
        def is_set(self):return self.checks>=3
    stop=Stop();audits=[]
    def one(sql,params=()):
        if 'FROM tasks' in sql:
            return {'id':'t','project_id':'p','kind':'agent_step','phase':'prepare','progress':5,'attempt':1}
        if "event_type='local_preparation'" in sql:
            assert "'$.status')='completed'" in sql
            return {'at':stop.checks if completed else None}
        return {'at':None}
    from app import task_scheduling
    monkeypatch.setattr(task_scheduling,'activity_marker',lambda task:(None,None))
    monkeypatch.setattr(tasks,'STOP',stop)
    monkeypatch.setattr(tasks,'_STALL',{'task':None,'marker':None,'since':0.})
    monkeypatch.setattr(tasks.time,'time',lambda:100. if stop.checks<=1 else 120.)
    monkeypatch.setattr(db,'setting',lambda *args:10)
    monkeypatch.setattr(db,'one',one)
    monkeypatch.setattr(db,'rows',lambda sql,params=():[one(sql,params)])
    monkeypatch.setattr(db,'execute',lambda *args:None)
    monkeypatch.setattr(db,'audit',lambda *args:audits.append(args))
    def exit_worker(code):raise WorkerExit()
    monkeypatch.setattr(tasks,'exit_immediately',exit_worker)
    if completed:tasks.watchdog(interval=0)
    else:
        with pytest.raises(WorkerExit):tasks.watchdog(interval=0)
    assert bool(audits) is not completed
