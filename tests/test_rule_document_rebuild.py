import json
import pytest
from test_workbench import client,project,file
from test_document_reading import synthetic_slides
from app import db,parsers,provider,tasks,rules,rule_workspace,rule_rebuild as rebuild,knowledge_units as units,model_install

def completed_dispositions(data):
    return {'covered_unit_ids':data['target_unit_ids'],'needs_context':[],'items':[
        {'unit_id':unit['id'],'quote_unit_id':unit['id'],'purpose':'recommendation' if '必须' in unit['text'] else 'knowledge',
         'scope':'abstract' if '摘要' in unit['text'] else 'global','conditions':[],'reason':'本测试按完整原文逐项记录处理范围与用途。','confidence':.99}
        for unit in data['units'] if unit['id'] in data['target_unit_ids']]}



@pytest.fixture(autouse=True)
def local_models(monkeypatch):
    original=model_install.status
    monkeypatch.setattr(model_install,'status',lambda name:{**original(name),'ready':False})


def fake_model(monkeypatch,unknown=False,whole_unit=False):
    calls=[]
    def call(task,system,user,manifest,**kwargs):
        data=json.loads(user[user.find('{'):]);calls.append(data)
        if unknown:raise provider.ProviderError('request unknown',unknown=True)
        items=[]
        for unit in data['units']:
            text=unit['text']
            quote=text.strip() if whole_unit else '摘要必须说明研究方法。' if '摘要必须说明研究方法。' in text else text.strip()
            items.append({'unit_id':unit['id'],'quote':quote,'purpose':'recommendation','scope':'abstract','conditions':[],'reason':'依据完整原文中的明确表述。','confidence':.99})
            # A complete model response also classifies surrounding non-rule text.
            at=text.find(quote)
            for remainder in (text[:at],text[at+len(quote):]):
                if remainder.strip():items.append({'unit_id':unit['id'],'quote':remainder.strip(),'purpose':'knowledge','scope':'global','conditions':[],'reason':'保留周边课程讲解，不作为独立要求。','confidence':.99})
        return {'text':db.dumps({'covered_unit_ids':data['target_unit_ids'],'needs_context':[],'items':items}),'run_id':None}
    monkeypatch.setattr(tasks,'model_call',call)
    return calls


def run(pid,**extra):
    task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3,'auto_publish':True,**extra})
    return rebuild.process(task,db.loads(task['payload']))


def test_full_rebuild_retires_old_catalog_but_keeps_immutable_package(client,monkeypatch):
    pid=project(client);original=file(client,pid,'摘要必须说明研究方法。',role='rules');oldid=db.uid()
    source=db.one('SELECT * FROM sources WHERE file_id=?',(original['id'],))
    db.execute('INSERT INTO rules(id,project_id,source_id,statement,modality,state,created_at) VALUES(?,?,?,?,?,?,?)',(oldid,pid,source['id'],'旧版截断条款','recommended','reference_only',db.now()))
    calls=fake_model(monkeypatch);result=run(pid)
    assert result['complete'] and result['archived_rule_count']==1 and result['rule_package']['version']==1
    visible=rule_workspace.workspace(pid)['rules'];assert len(visible)==1 and visible[0]['id']!=oldid
    assert db.one('SELECT statement FROM rules WHERE id=?',(oldid,))['statement']=='旧版截断条款'
    assert calls and all('directory' in c and c['target_unit_ids'] for c in calls)
    head=db.one('SELECT p.* FROM knowledge_heads h JOIN knowledge_parses p ON p.id=h.parse_id WHERE h.file_id=?',(original['id'],))
    assert units.parse_current(head), 'Derived rule context must not invalidate original text'
    assert rule_workspace.diagnostics(pid)['can_publish']


def test_failed_batch_keeps_previous_rules_and_does_not_claim_success(client,monkeypatch):
    pid=project(client);file(client,pid,'摘要必须说明研究方法。',role='rules')
    rid=client.post(f'/api/v1/projects/{pid}/rules',json={'statement':'旧的人工要求','modality':'mandatory','state':'confirmed'}).json()['id']
    calls=fake_model(monkeypatch,unknown=True);result=run(pid)
    assert not result['complete'] and result['unresolved_batches']
    assert db.one('SELECT id FROM rules WHERE id=?',(rid,))
    assert not db.setting('retired_rule_ids:'+pid,[])
    assert not db.rows('SELECT * FROM rule_packages')
    assert len(calls)==1


def test_teaching_examples_stay_with_full_slide_and_cannot_become_norms(client,monkeypatch):
    pid=project(client);original,_=parsers.register_file(pid,'摘要课件.pptx',synthetic_slides(),role='rules');parsers.parse_file(original['id'])
    calls=fake_model(monkeypatch);result=run(pid)
    assert result['complete']
    assert '正确示例' in calls[0]['units'][0]['text'] and '错误示例' in calls[0]['units'][0]['text']
    assert all(row['state']!='machine_verified' for row in rule_workspace.entries(pid))


def test_explicit_context_and_full_unit_coverage_are_required():
    batch={'target_unit_ids':['U1'],'units':[{'id':'U1','text':'摘要必须说明研究方法。'}]}
    with pytest.raises(ValueError):rebuild.validate({'covered_unit_ids':[],'items':[]},batch)
    result,_=rebuild.validate({'covered_unit_ids':['U1'],'items':[{'unit_id':'U1','quote':'杜撰的话','purpose':'requirement','reason':'明确规范依据','conditions':[],'confidence':.99}]},batch)
    assert result[0]['purpose']=='uncertain' and result[0]['quote']==batch['units'][0]['text'] and result[0]['confidence']==0
    assert rebuild.validate({'needs_context':['U99'],'items':[]},batch)==([],['U99'])


@pytest.mark.parametrize('request_protocol',[None,'openai'])
def test_rebuild_routes_complete_json_with_streaming_endpoint_defaults(client,monkeypatch,request_protocol):
    from app import model_routing
    pid=project(client);original=file(client,pid,'摘要必须说明研究方法。',role='rules')
    global_before=provider.config()
    cfg={**global_before,'protocol':'responses','streaming':True,'thinking_enabled':True,'max_output_tokens':2048}
    plans,documents=rebuild.plan(pid,cfg)
    task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3,'provider_profile':'primary','request_protocol':request_protocol})
    observed=[]
    def executor(task,system,user,manifest,images=None):
        observed.append((provider.config(),provider._REQUEST.get()['request_options']))
        body=json.loads(user[user.find('{'):])
        return {'text':db.dumps(completed_dispositions(body))}
    monkeypatch.setattr(tasks,'model_call',lambda *args,**kwargs:model_routing.call(executor,*args,**kwargs))
    result=rebuild.request_batch(task,task['id'],plans[0],documents[original['id']],cfg,task['id'])
    assert result['complete'] and len(observed)==1
    effective,options=observed[0]
    assert effective['streaming'] is False and effective['thinking_enabled'] is False
    assert options['streaming'] is False, 'An endpoint pool must not restore streaming defaults'
    assert effective['max_output_tokens']==2048
    assert effective['protocol']==(request_protocol or 'responses')
    assert provider.config()==global_before, 'The task override must not change global settings'


@pytest.mark.parametrize('mixed',[False,True])
def test_unverified_observations_keep_full_text_without_paid_classification(client,monkeypatch,mixed):
    pid=project(client);task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3})
    raw={'id':'raw','text':'OCR未核对：参考文献不少于999篇。\n完整观察仍需原图核对。','origin':'windows_ocr'}
    transcript={'id':'transcript','text':'未经核对的图像转录。','origin':'unverified_image_transcript'}
    native={'id':'native','text':'摘要必须说明研究方法。','origin':'pptx_slide'}
    document=[{**u,'parse_id':'parse','hash':rebuild.digest(u['text'])} for u in [raw,transcript,*([native] if mixed else [])]]
    batch={'file_id':'F','target_unit_ids':[u['id'] for u in document],'units':document}
    calls=[]
    def fake(task,system,user,manifest,**kwargs):
        body=json.loads(user[user.find('{'):]);calls.append(body)
        assert mixed and body['target_unit_ids']==['native']
        assert [u['id'] for u in body['units']]==['native']
        return {'text':db.dumps({'covered_unit_ids':['native'],'needs_context':[],'items':[
            {'unit_id':'native','quote':native['text'],'purpose':'recommendation','scope':'abstract','conditions':[],'reason':'原生完整条款可定位','confidence':.99}]}),'run_id':'native-run'}
    monkeypatch.setattr(tasks,'model_call',fake)
    result=rebuild.request_batch(task,task['id'],batch,document,provider.config(),task['id'])
    assert result['complete'] and result['semantic_unresolved']
    assert result['run_id'] is None and result['locally_deferred_unit_ids']==['raw','transcript']
    assert len(calls)==int(mixed)
    deferred=[i for i in result['items'] if i['unit_id']!='native']
    assert [i['quote'] for i in deferred]==[raw['text'],transcript['text']]
    assert all(i['purpose']=='uncertain' and i['_run_id'] is None for i in deferred)
    if mixed:assert next(i for i in result['items'] if i['unit_id']=='native')['_run_id']=='native-run'
    assert rebuild.request_batch(task,task['id'],batch,document,provider.config(),task['id'])==result
    assert len(calls)==int(mixed)


def test_missing_context_in_unverified_image_defers_native_target(client,monkeypatch):
    pid=project(client);task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3})
    native={'id':'native','text':'按图中条件设置摘要。','origin':'pptx_slide','parse_id':'parse','hash':'native-hash'}
    raw={'id':'raw','text':'OCR疑似数字要求。','origin':'windows_ocr','parse_id':'parse','hash':'raw-hash'}
    batch={'file_id':'F','target_unit_ids':['native'],'units':[native]};calls=[]
    def fake(task,system,user,manifest,**kwargs):
        calls.append(json.loads(user[user.find('{'):]))
        return {'text':db.dumps({'needs_context':['raw'],'items':[]}), 'run_id':'native-run'}
    monkeypatch.setattr(tasks,'model_call',fake)
    result=rebuild.request_batch(task,task['id'],batch,[native,raw],provider.config(),task['id'])
    assert len(calls)==1 and result['semantic_unresolved']
    assert result['items'][0]['purpose']=='uncertain'
    assert result['items'][0]['quote']==native['text']
    assert '尚未核对的原图' in result['items'][0]['reason']


def test_model_condition_interpretation_does_not_become_verified_constraint():
    batch={'target_unit_ids':['U1'],'units':[{'id':'U1','text':'摘要必须\n说明研究方法。'}]}
    result,_=rebuild.validate({'covered_unit_ids':['U1'],'items':[{'unit_id':'U1','quote':'摘要必须说明研究方法。','purpose':'requirement','reason':'完整原文中的规范','conditions':['所有类型论文都必须如此'],'confidence':.99}]},batch)
    assert result[0]['quote']=='摘要必须\n说明研究方法。'
    assert result[0]['conditions']==[] and result[0]['condition_notes']==['所有类型论文都必须如此']
    assert result[0]['purpose']=='conditional'


@pytest.mark.parametrize('bad_text',['{"covered_unit_ids":[','{"covered_unit_ids":[],"items":[invalid]}'])
def test_invalid_model_output_retries_complete_pages_without_rebilling_completed_response(client,monkeypatch,bad_text):
    from app import ai_autopilot,security
    pid=project(client);original=file(client,pid,'摘要必须说明研究方法。\n\n参考文献至少20篇。',role='rules')
    cfg={**provider.config(),'max_output_tokens':2048}
    plans,documents=rebuild.plan(pid,cfg);batch=plans[0];task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3})
    calls=[]
    def fake(task,system,user,manifest,**kwargs):
        body=json.loads(user[user.find('{'):]);calls.append(body['target_unit_ids'])
        if len(body['target_unit_ids'])>1:
            return {'text':bad_text}
        return {'text':db.dumps(completed_dispositions(body))}
    monkeypatch.setattr(tasks,'model_call',fake)
    result=rebuild.request_batch(task,task['id'],batch,documents[original['id']],cfg,task['id'])
    assert result['complete'] and result['split_complete_original_units']
    assert len(calls)==3 and all(len(c)==1 for c in calls[1:])
    assert rebuild.request_batch(task,task['id'],batch,documents[original['id']],cfg,task['id'])==result
    assert len(calls)==3


def test_restart_does_not_reuse_old_sentence_extraction_checkpoints(client,monkeypatch):
    pid=project(client);original=file(client,pid,'摘要必须说明研究方法。',role='rules')
    db.set_setting('retired_rule_ids:'+pid,[])
    calls=fake_model(monkeypatch);task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3})
    result=rebuild.process(task,db.loads(task['payload']));assert result['complete']
    before=len(calls)
    assert rebuild.process(task,db.loads(task['payload']))['complete']
    assert len(calls)==before


def test_new_catalog_does_not_hide_manual_rules(client,monkeypatch):
    pid=project(client);file(client,pid,'摘要必须说明研究方法。',role='rules')
    rid=client.post(f'/api/v1/projects/{pid}/rules',json={'statement':'作者新增说明','modality':'recommended'}).json()['id']
    fake_model(monkeypatch);run(pid)
    assert rid in {r['id'] for r in rule_workspace.entries(pid)}


def test_adoption_keeps_same_text_with_distinct_source_authority(client,monkeypatch):
    pid=project(client);statement='摘要必须说明研究方法。'
    file(client,pid,statement,role='rules')
    manual_id=db.uid()
    db.execute('INSERT INTO rules(id,project_id,statement,scope,modality,state,created_at) VALUES(?,?,?,?,?,?,?)',
        (manual_id,pid,statement,'abstract','recommended','confirmed',db.now()))
    fake_model(monkeypatch);result=run(pid)
    assert result['complete'] and result['rule_package']
    entries=rule_workspace.entries(pid)
    assert len(entries)==2 and {r['state'] for r in entries}=={'confirmed','machine_verified'}
    assert db.one('SELECT state FROM rules WHERE id=?',(manual_id,))['state']=='confirmed'
    assert not db.rows("SELECT id FROM audit WHERE project_id=? AND action='merge_duplicate_rules'",(pid,))


def test_adoption_merges_compatible_repeated_norms_with_source_history(client,monkeypatch):
    pid=project(client);statement='摘要必须说明研究方法。'
    file(client,pid,statement+'\n课程甲的完整原文。',role='rules')
    file(client,pid,statement+'\n课程乙的完整原文。',role='rules')
    fake_model(monkeypatch);result=run(pid)
    assert result['complete'] and result['rule_package']
    entries=rule_workspace.entries(pid)
    assert sum(r['state']=='machine_verified' for r in entries)==1
    assert sum(r['state']=='rejected' for r in entries)==1
    event=db.one("SELECT detail FROM audit WHERE project_id=? AND action='merge_duplicate_rules'",(pid,))
    assert event and db.loads(event['detail'])['human_approval'] is False


def test_grading_document_does_not_become_unconditional_requirement(client,monkeypatch):
    from app import material_policy
    pid=project(client);original=file(client,pid,'A级标准：摘要必须说明研究方法。',role='rules')
    material_policy.set_usages(pid,original['id'],{'usages':['writing_guidance','grading'],'source_kind':'grading_criteria','note':'合成测试评分条件'})
    fake_model(monkeypatch,whole_unit=True);result=run(pid)
    assert result['complete']
    assert all(row['state']!='machine_verified' for row in rule_workspace.entries(pid))


def test_registered_native_grading_rows_keep_conditions_without_model_call(client,monkeypatch):
    pid=project(client);task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3})
    row={'id':'grade','text':'逻辑构建\nA级（86-100分）\n结构完整。\nB级（70-85分）\n层次基本清楚。','origin':'tagged_table'}
    batch={'file_id':'F','source_kind':'grading_criteria','target_unit_ids':['grade'],'units':[row]}
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('A known scoring reference needs no model classification'))
    result=rebuild.request_batch(task,task['id'],batch,[row],provider.config(),task['id'])
    assert result['complete'] and result['locally_retained_grading_units']==['grade']
    item=result['items'][0]
    assert item['quote']==row['text'] and item['purpose']=='conditional' and item['_run_id'] is None
    assert item['confidence']==0 and result['run_id'] is None
    assert rebuild.request_batch(task,task['id'],batch,[row],provider.config(),task['id'])==result


def test_registered_grading_reference_respects_cancel_and_unverified_origins(client,monkeypatch):
    pid=project(client);task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3})
    row={'id':'grade','text':'等级疑似A或B，需原图核对。','origin':'windows_ocr'}
    batch={'file_id':'F','source_kind':'grading_criteria','target_unit_ids':['grade'],'units':[row]}
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('Unverified scoring OCR cannot be promoted'))
    result=rebuild.request_batch(task,task['id'],batch,[row],provider.config(),task['id'])
    assert result['items'][0]['purpose']=='uncertain' and not result.get('locally_retained_grading_units')
    db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
    native={**row,'id':'native','origin':'tagged_table'}
    with pytest.raises(InterruptedError):
        rebuild.request_batch(task,task['id'],{**batch,'target_unit_ids':['native'],'units':[native]},[native],provider.config(),task['id'])


def test_native_grading_adoption_is_reference_with_no_model_coverage(client,monkeypatch):
    from app import material_policy,ai_autopilot
    content=b'BT /F1 12 Tf 72 720 Td (A grade 86-100: complete structure, clear argument and consistent terminology.) Tj ET'
    objects=[b'<< /Type /Catalog /Pages 2 0 R >>',b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>',
        b'<< /Length '+str(len(content)).encode()+b' >>\nstream\n'+content+b'\nendstream',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    data=bytearray(b'%PDF-1.4\n');offsets=[0]
    for number,obj in enumerate(objects,1):
        offsets.append(len(data));data.extend(str(number).encode()+b' 0 obj\n'+obj+b'\nendobj\n')
    xref=len(data);data.extend(b'xref\n0 6\n0000000000 65535 f \n')
    for offset in offsets[1:]:data.extend(f'{offset:010d} 00000 n \n'.encode())
    data.extend(b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n'+str(xref).encode()+b'\n%%EOF')
    pid=project(client);original,_=parsers.register_file(pid,'grades.pdf',bytes(data),role='rules');parsers.parse_file(original['id'])
    material_policy.set_usages(pid,original['id'],{'usages':['writing_guidance','grading'],'source_kind':'grading_criteria','note':'合成PDF评分来源'})
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('Native scoring references should be adopted locally'))
    result=run(pid)
    assert result['complete'] and result['locally_retained_grading_units']>0
    entries=rule_workspace.entries(pid);assert entries
    for row in entries:
        receipt=ai_autopilot.receipt(pid,'rule',row['id'])
        assert row['state']=='reference_only' and row['modality']=='pending'
        assert receipt['completed'] and receipt['ai_covered'] is False
        assert receipt['run_id'] is None and receipt['human_approval'] is False
    assert not db.rows('SELECT * FROM rule_packages'), 'Scoring references alone cannot form a publishable rule package'


def test_unresolved_meaning_keeps_whole_original_as_unverified_candidate(client,monkeypatch):
    pid=project(client);original=file(client,pid,'摘要必须说明研究方法。',role='rules')
    def fake(task,system,user,manifest,**kwargs):
        body=json.loads(user[user.find('{'):])
        return {'text':db.dumps({'items':[],'needs_context':body['target_unit_ids']})}
    monkeypatch.setattr(tasks,'model_call',fake)
    result=run(pid)
    assert not result['complete'] and result['processing_complete'] and not result['semantic_complete']
    assert result['publication_blockers'][0]['code']=='RULE_SEMANTIC_REVIEW_INCOMPLETE'
    current=rule_workspace.entries(pid)
    assert len(current)==1 and current[0]['state']=='candidate' and current[0]['modality']=='pending'
    assert current[0]['statement']=='摘要必须说明研究方法。'
    assert '保留完整原页待核对' in current[0]['decision_note']


def test_context_limit_does_not_mark_an_unsent_range_as_read(client,monkeypatch):
    pid=project(client);original=file(client,pid,'问题原文。\n\n第一处条件。\n\n第二处条件。\n\n第三处条件。',role='rules')
    cfg={**provider.config(),'max_output_tokens':2048};plans,docs=rebuild.plan(pid,cfg);values=docs[original['id']]
    batch={**plans[0],'target_unit_ids':[values[0]['id']],'units':[values[0]]};calls=[]
    def fake(task,system,user,manifest,**kwargs):
        sent=json.loads(user[user.find('{'):]);calls.append(sent)
        return {'text':db.dumps({'items':[],'needs_context':[values[len(calls)]['id']]})}
    monkeypatch.setattr(tasks,'model_call',fake)
    task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3})
    observed=rebuild.request_batch(task,task['id'],batch,values,cfg,task['id'])
    assert observed['semantic_unresolved'] and len(calls)==3
    assert {u['id'] for u in observed['units']}=={u['id'] for u in calls[-1]['units']}
    assert values[-1]['id'] not in {u['id'] for u in observed['units']}


def test_request_unit_limit_splits_whole_sources_and_reuses_completed_checkpoints(client,monkeypatch):
    pid=project(client);original=file(client,pid,'第一段完整原文。\n\n第二段完整原文。\n\n第三段完整原文。\n\n第四段完整原文。',role='rules')
    cfg={**provider.config(),'max_output_tokens':2048};plans,docs=rebuild.plan(pid,cfg);batch=plans[0]
    assert len(batch['target_unit_ids'])==4
    task=tasks.enqueue(pid,'rule_document_rebuild',{'budget_limit':3,'request_unit_limit':2});calls=[]
    def fake(task,system,user,manifest,**kwargs):
        body=json.loads(user[user.find('{'):]);calls.append(body)
        assert len(body['target_unit_ids'])<=2
        return {'text':db.dumps(completed_dispositions(body))}
    monkeypatch.setattr(tasks,'model_call',fake)
    result=rebuild.request_batch(task,task['id'],batch,docs[original['id']],cfg,task['id'])
    assert result['complete'] and len(calls)==2
    assert {u['id']:u['text'] for u in result['units']}=={u['id']:u['text'] for u in batch['units']}
    assert rebuild.request_batch(task,task['id'],batch,docs[original['id']],cfg,task['id'])==result
    assert len(calls)==2


def test_request_unit_limit_is_validated_and_inherited_by_resume(client,monkeypatch):
    from app import security
    monkeypatch.setattr(security,'key_status',lambda:{'configured':True})
    pid=project(client)
    for value in (0,9,True,2.5):
        assert client.post(f'/api/v1/projects/{pid}/rules/rebuild',json={'budget_limit':3,'request_unit_limit':value}).status_code==422
    response=client.post(f'/api/v1/projects/{pid}/rules/rebuild',json={'budget_limit':3,'request_unit_limit':2})
    assert response.status_code==200,response.text
    first=response.json()
    assert db.loads(first['payload'])['request_unit_limit']==2
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(first['id'],))
    second=client.post(f'/api/v1/projects/{pid}/rules/rebuild',json={'budget_limit':3,'resume_task_id':first['id']}).json()
    assert db.loads(second['payload'])['request_unit_limit']==2
