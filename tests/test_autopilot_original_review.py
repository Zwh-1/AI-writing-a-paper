import io
import pytest
from PIL import Image
from test_ai_autopilot import client,seed
from app import db,security,provider,tasks,ai_autopilot as a,autopilot_original_review as v,rule_governance


def setup(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch,['摘要必须说明研究方法。'])
    image=io.BytesIO();Image.new('RGB',(80,40),'white').save(image,format='PNG');sha=security.put_blob(image.getvalue())
    db.execute("UPDATE sources SET method='windows_ocr' WHERE file_id=?",(f['id'],))
    db.execute("UPDATE rules SET state='candidate' WHERE id=?",(ids[0],))
    db.execute('UPDATE pages SET images=? WHERE file_id=?',(db.dumps([{'sha256':sha}]),f['id']))
    frozen=v.plan(pid);page=frozen['pages'][0]
    task=tasks.enqueue(pid,'autopilot_exception_repair',{'budget_limit':5,'allow_gpt':True,'gpt_budget':5,'original_review_plan':frozen})
    value={'transcript':'摘要必须说明研究方法。','complete_image_text':True,'issues':[],'decisions':[{'id':ids[0],'action':'keep','quote':'摘要必须说明研究方法。','purpose':'recommendation','reason':'原图完整写明摘要应说明研究方法，未改变对象和要求','confidence':.99}]}
    return pid,f,ids,task,page,value


def saved(pid,task,page,value):
    rid=db.uid();blob=security.put_blob(db.dumps(value).encode())
    meta={'purpose':'autopilot_original_review','original_review_key':v.digest([v.VERSION,page]),'image_sha256s':page['image_sha256s'],'output_blob':blob}
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,cost,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(rid,task['id'],pid,'completed','test-vision','openai',db.dumps(meta),0,db.now()))
    return rid


def test_real_original_bytes_are_read_with_permission_and_hash(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    assert v.images(pid,page)[0]['mime']=='image/png'
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(f['id'],))
    with pytest.raises(ValueError,match='权限'):v.images(pid,page)


def test_saved_original_response_repairs_candidate_and_keeps_machine_validity(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    before=db.one('SELECT * FROM rules WHERE id=?',(ids[0],))
    result=v.apply(task,page,value,rid,'test-vision')
    assert result['fixed_ids']==ids and not result['remaining']
    rule=db.one('SELECT * FROM rules WHERE id=?',(ids[0],))
    assert rule['state']=='machine_verified' and rule_governance.machine_valid(rule)
    assert a.receipt(pid,'rule',ids[0])['completed']
    assert db.one('SELECT * FROM sources WHERE id=?',(before['source_id'],))['method']=='windows_ocr'
    assert db.loads(db.one('SELECT locator FROM sources WHERE id=?',(rule['source_id'],))['locator'])['human_approval'] is False


@pytest.mark.parametrize('change',['missing','duplicate','cropped','foreign_quote','low_confidence'])
def test_incomplete_or_forged_visual_result_never_counts_as_complete(client,monkeypatch,change):
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    if change=='missing':value['decisions']=[]
    elif change=='duplicate':value['decisions']*=2
    elif change=='cropped':value['issues']=['原图下沿裁断']
    elif change=='foreign_quote':value['decisions'][0]['quote']='原图没有的要求'
    else:value['decisions'][0]['confidence']=.5
    with pytest.raises(ValueError):v.validate(page,value)
    assert not a.receipt(pid,'rule',ids[0]).get('completed')


def test_changed_candidate_fences_saved_visual_result(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    db.execute("UPDATE rules SET statement='用户修改后新要求' WHERE id=?",(ids[0],))
    with pytest.raises(ValueError,match='已修改'):v.apply(task,page,value,rid,'test-vision')
    assert db.one('SELECT statement FROM rules WHERE id=?',(ids[0],))['statement']=='用户修改后新要求'


def test_semantic_failure_rolls_back_all_candidate_changes(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    before=db.one('SELECT * FROM rules WHERE id=?',(ids[0],))
    def fail(pid,rule,*args,**kwargs):
        db.execute("UPDATE rules SET modality='mandatory',scope='abstract' WHERE id=?",(rule['id'],))
        a.save_receipt(pid,'rule',rule['id'],{'completed':True})
        raise ValueError('synthetic semantic validation failed')
    monkeypatch.setattr(a,'apply_rule',fail)
    result=v.apply(task,page,value,rid,'test-vision')
    assert not result['fixed_ids'] and result['remaining']
    assert db.one('SELECT * FROM rules WHERE id=?',(ids[0],))==before
    assert not a.receipt(pid,'rule',ids[0]).get('completed')


def test_human_edit_is_preserved(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    db.audit(pid,'edit_rule',{'rule_id':ids[0],'changes':{'statement':'kept'}})
    result=v.apply(task,page,value,rid,'test-vision')
    assert not result['fixed_ids'] and '人工修改' in result['remaining'][0]['reason']


def test_forged_response_body_is_not_adopted(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    value['decisions'][0]['reason']='调用方篡改了模型给出的依据内容'
    with pytest.raises(ValueError,match='响应不一致'):v.apply(task,page,value,rid,'test-vision')


def test_zero_frozen_gpt_budget_blocks_before_any_http(client,monkeypatch):
    from app import rule_pipeline
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    payload={'budget_limit':5,'allow_gpt':False,'gpt_budget':0};rule_pipeline.ensure_job(task,payload)
    monkeypatch.setattr(__import__('app.model_routing',fromlist=['snapshot']),'snapshot',lambda:pytest.fail('No HTTP/config snapshot needed for forbidden allowance'))
    with pytest.raises(Exception,match='额度为 0'):v.configuration(task,payload)


def test_rejecting_candidate_requires_positive_visual_evidence(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    value['decisions'][0].update(action='unsupported',quote='',reason='候选在原图不存在且只是推测出的一项错误要求')
    with pytest.raises(ValueError,match='拒绝候选'):v.validate(page,value)


def test_nonmatching_saved_run_cannot_be_used_for_another_image(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    meta=db.loads(db.one('SELECT manifest FROM generation_runs WHERE id=?',(rid,))['manifest']);meta['image_sha256s']=['0'*64]
    db.execute('UPDATE generation_runs SET manifest=? WHERE id=?',(db.dumps(meta),rid))
    with pytest.raises(ValueError,match='候选范围'):v.apply(task,page,value,rid,'test-vision')


def test_endpoint_403_is_read_only_and_creates_no_paid_task(client,monkeypatch):
    from app import model_routing
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(task['id'],))
    class Response:
        status_code=403
    class Connection:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def get(self,*args,**kwargs):
            assert not db.transaction_active()
            return Response()
    monkeypatch.setattr(model_routing,'snapshot',lambda:({'base_url':'https://vision.example','model':'gpt-test','protocol':'openai','timeout_seconds':15},'synthetic-key'))
    monkeypatch.setattr(provider,'client',lambda *a,**k:Connection())
    monkeypatch.setattr(provider,'headers',lambda *_:{})
    before=db.one('SELECT COUNT(*) n FROM tasks')['n']
    with pytest.raises(ValueError,match='HTTP 403'):v.start(pid,{'original_review_budget':5})
    assert db.one('SELECT COUNT(*) n FROM tasks')['n']==before
    assert not db.rows('SELECT id FROM generation_runs')
    assert v.probe()['new_generation_requests']==0


@pytest.mark.parametrize('limit',[0,-1,float('nan'),True,1000000])
def test_invalid_budget_is_rejected_before_model_probe(client,monkeypatch,limit):
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    monkeypatch.setattr(v,'probe',lambda:pytest.fail('No network for invalid budget'))
    with pytest.raises(ValueError):v.start(pid,{'original_review_budget':limit})


def test_completed_visual_response_is_replayed_without_regeneration(client,monkeypatch):
    from app import rule_pipeline
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    payload=db.loads(task['payload']);rule_pipeline.ensure_job(task,payload)
    monkeypatch.setattr(v,'configuration',lambda *a:({},'test-key'))
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('Saved response billed again'))
    monkeypatch.setattr(a,'process',lambda *a:{'complete':True})
    result=v.process(task,payload)
    assert result['complete'] and result['original_review']['fixed_ids']==ids
    result=v.process(task,payload)
    assert result['complete'] and result['original_review']['fixed_ids']==ids
    assert db.one('SELECT COUNT(*) n FROM generation_runs')['n']==1


def test_unknown_original_response_never_replays_automatically(client,monkeypatch):
    from app import rule_pipeline
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    db.execute("UPDATE generation_runs SET status='outcome_unknown',cost=NULL WHERE id=?",(rid,))
    payload=db.loads(task['payload']);rule_pipeline.ensure_job(task,payload)
    monkeypatch.setattr(v,'configuration',lambda *a:({},'test-key'))
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('Unknown response must never resend'))
    result=v.process(task,payload)
    assert not result['complete'] and '未知' in result['original_review']['remaining'][0]['reason']


def test_saved_checkpoint_cannot_overwrite_subsequent_user_edit(client,monkeypatch):
    from app import rule_pipeline
    pid,f,ids,task,page,value=setup(client,monkeypatch);saved(pid,task,page,value)
    payload=db.loads(task['payload']);rule_pipeline.ensure_job(task,payload)
    monkeypatch.setattr(v,'configuration',lambda *a:({},'test-key'))
    monkeypatch.setattr(a,'process',lambda *a:{'complete':True})
    v.process(task,payload)
    db.execute("UPDATE rules SET statement='之后的新要求' WHERE id=?",(ids[0],))
    with pytest.raises(ValueError,match='保存后变化'):v.process(task,payload)
    assert db.one('SELECT statement FROM rules WHERE id=?',(ids[0],))['statement']=='之后的新要求'


def test_direct_replay_is_idempotent_after_atomic_commit(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);rid=saved(pid,task,page,value)
    first=v.apply(task,page,value,rid,'test-vision')
    count=db.one('SELECT COUNT(*) n FROM rule_decisions')['n']
    assert v.apply(task,page,value,rid,'test-vision')==first
    assert db.one('SELECT COUNT(*) n FROM rule_decisions')['n']==count


def test_unsupported_candidate_keeps_original_history_and_requires_evidence(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    value['transcript']='原图只是研究方法目录，没有关于摘要的写作要求。'
    value['decisions'][0].update(action='unsupported',quote=value['transcript'],reason='实际原图只是研究方法目录，没有原候选中的摘要写作要求，旧OCR衍生候选不受支持')
    rid=saved(pid,task,page,value);original=page['rules'][0]['source_id']
    result=v.apply(task,page,value,rid,'test-vision')
    assert result['fixed_ids']==ids
    assert db.one('SELECT state FROM rules WHERE id=?',(ids[0],))['state']=='rejected'
    assert db.one('SELECT text FROM sources WHERE id=?',(original,))['text']=='摘要必须说明研究方法。'
    assert a.receipt(pid,'rule',ids[0])['purpose']=='rejected'


def test_interrupted_original_workflow_recovers_checkpoint_without_generic_single_response_stop(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch);saved(pid,task,page,value)
    checkpoint={'original_review':{'fixed_ids':ids,'pages_checked':1}}
    db.execute("UPDATE tasks SET status='running',attempt=1,result=? WHERE id=?",(db.dumps(checkpoint),task['id']))
    tasks._recover_owned_task(db.one('SELECT * FROM tasks WHERE id=?',(task['id'],)))
    current=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert current['status']=='queued' and db.loads(current['result'])==checkpoint
    assert db.loads(current['payload'])['original_review_plan']


def test_original_followup_preserves_frozen_plan_for_later_resume(client,monkeypatch):
    from app import rule_pipeline
    pid,f,ids,task,page,value=setup(client,monkeypatch);saved(pid,task,page,value)
    payload=db.loads(task['payload']);rule_pipeline.ensure_job(task,payload)
    monkeypatch.setattr(v,'configuration',lambda *a:({},'test-key'))
    seen=[]
    def followup(task,payload):
        seen.append(payload['original_review_plan']);rule_pipeline.ensure_job(task,payload)
        return {'complete':True}
    monkeypatch.setattr(a,'process',followup)
    result=v.process(task,payload)
    assert seen==[payload['original_review_plan']] and result['complete']
    assert db.loads(db.one('SELECT payload FROM tasks WHERE id=?',(task['id'],))['payload'])['original_review_plan']==payload['original_review_plan']


def test_send_boundary_rechecks_original_permissions_and_candidate(client,monkeypatch):
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    manifest={'original_review_snapshot':page}
    db.execute("UPDATE rules SET statement='准备后修改的条款' WHERE id=?",(ids[0],))
    with pytest.raises(ValueError,match='已修改'):tasks._validate_model_source_inputs(pid,manifest)
    with pytest.raises(ValueError,match='已修改'):tasks._validate_model_presend(task,manifest)


def test_new_image_request_saves_adopts_and_continues_remaining_pipeline(client,monkeypatch):
    from app import rule_pipeline
    pid,f,ids,task,page,value=setup(client,monkeypatch)
    payload=db.loads(task['payload']);payload['automatic']=True;rule_pipeline.ensure_job(task,payload)
    monkeypatch.setattr(v,'configuration',lambda *a:({},'synthetic-key'))
    requests=[];continued=[]
    def respond(routed,system,user,manifest,images=None):
        assert db.loads(routed['payload'])['provider_profile']=='gpt'
        assert images and images[0]['mime']=='image/png'
        assert manifest['original_review_snapshot']==page
        assert manifest['rule_job_id']==payload['rule_job_id']
        assert manifest['original_review_key']==v.digest([v.VERSION,page])
        requests.append(manifest)
        rid=saved(pid,task,page,value)
        return {'text':db.dumps(value),'run_id':rid,'provider_snapshot':{'model':'test-vision'}}
    monkeypatch.setattr(tasks,'model_call',respond)
    def followup(task,payload):
        continued.append(a.receipt(pid,'rule',ids[0])['completed'])
        return {'complete':True}
    monkeypatch.setattr(a,'process',followup)
    result=v.process(task,payload)
    assert len(requests)==1 and continued==[True]
    assert result['complete'] and result['original_review']['fixed_ids']==ids
    assert db.one('SELECT status FROM generation_runs')['status']=='completed'
