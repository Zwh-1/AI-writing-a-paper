"""ChatGPT-first defaults and five-failure safety; all transports are synthetic."""
import copy
import httpx
import pytest
from app import db, image_generation, image_policy, provider, tasks, visual_actions, visual_generation
from app.paper_visuals import TEMPLATES
from test_workbench import client, project, section, save
from test_image_generation import configured, enqueue, response_image


def sequence(monkeypatch, answers):
    calls=[]
    def handler(request):
        calls.append(request)
        answer=answers.pop(0)
        if isinstance(answer,Exception):raise answer
        return answer if isinstance(answer,httpx.Response) else httpx.Response(200,json=answer)
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handler)))
    return calls


def rejection(code=401):return httpx.Response(code,json={'error':'fixture rejection'})


def test_unset_defaults_and_validated_settings(client):
    cfg=client.get('/api/v1/image-generation/settings').json()['provider']
    assert cfg['default_method']=='chatgpt' and cfg['fallback_method']=='structured'
    assert cfg['chatgpt_failure_limit']==5
    for invalid in ({'chatgpt_failure_limit':4},{'chatgpt_failure_limit':True},{'default_method':'x'},{'fallback_method':'other'}):
        assert client.put('/api/v1/image-generation/settings',json={'provider':invalid}).status_code==422
    assert client.put('/api/v1/image-generation/settings',json={'provider':{'default_method':'structured','fallback_method':'none'}}).status_code==200


def test_auto_obeys_settings_and_explicit_selection(client,configured):
    pid=project(client);sid=section(client,pid);rev=save(client,sid,'用户提交申请后校验配额。').json()
    node=db.loads(rev['document'])['content'][0]['attrs']['nodeId']
    body={'section_id':sid,'node_id':node,'kind':'flowchart','instruction':'绘制本段流程'}
    assert visual_actions.prepare(pid,body)['method']=='image'
    assert visual_actions.prepare(pid,{**body,'method':'structured'})['method']=='structured'
    assert visual_actions.prepare(pid,{**body,'method':'image'})['payload']['image_policy']['fallback_method']=='none'
    client.put('/api/v1/image-generation/settings',json={'provider':{'default_method':'structured'}})
    assert visual_actions.prepare(pid,body)['method']=='structured'
    assert visual_actions.prepare(pid,{**body,'kind':'three_line_table'})['method']=='structured'


@pytest.mark.parametrize('failures',[0,1,4])
def test_success_before_fifth_failure_never_calls_other_generator(client,configured,monkeypatch,failures):
    calls=sequence(monkeypatch,[rejection() for _ in range(failures)]+[response_image(size=(2048,1152))])
    monkeypatch.setattr(visual_generation,'plan',lambda *_:pytest.fail('fallback before five failures'))
    task=enqueue(client,project(client))
    result=image_generation._generate(task)
    assert len(calls)==failures+1
    assert result['asset']['metadata']['image_routing']['known_failures']==failures
    assert not result['asset']['metadata']['image_routing']['fallback_used']
    again=image_generation._generate(task)
    assert again['asset']['id']==result['asset']['id'] and len(calls)==failures+1
    runs=db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert len(runs)==failures+1 and sum(r['status']=='completed' for r in runs)==1


def test_exactly_five_failures_unlock_fallback_and_resume_reuses_candidate(client,configured,monkeypatch):
    calls=sequence(monkeypatch,[rejection() for _ in range(5)])
    spec=copy.deepcopy(TEMPLATES['flowchart']);pid=project(client)
    text_calls=[]
    def model(task,system,user,manifest):
        assert len(calls)==5
        text_calls.append(user)
        return {'text':db.dumps({'spec':spec,'missing_materials':[]})}
    monkeypatch.setattr(tasks,'model_call',model)
    task=enqueue(client,pid,current_spec=spec)
    result=image_generation._generate(task)
    assert len(calls)==5 and len(text_calls)==1 and result['image_fallback']
    assert result['asset']['representation']=='structured'
    assert result['asset']['metadata']['image_routing']['known_failures']==5
    again=image_generation._generate(task)
    assert again['asset']['id']==result['asset']['id'] and len(text_calls)==1
    assert all(r['status']=='rejected' for r in db.rows('SELECT * FROM generation_runs'))
    assert db.one("SELECT COALESCE(SUM(budget_charge),0) n FROM generation_budget_usage WHERE status NOT IN ('rejected','failed_before_send')")["n"]==0


@pytest.mark.parametrize('answer',[httpx.ReadTimeout('timeout'),rejection(500),{'data':[{'b64_json':'invalid'}]}])
def test_unknown_or_paid_invalid_never_retries_or_falls_back(client,configured,monkeypatch,answer):
    calls=sequence(monkeypatch,[answer]);task=enqueue(client,project(client))
    monkeypatch.setattr(visual_generation,'plan',lambda *_:pytest.fail('unsafe fallback'))
    with pytest.raises(Exception):image_generation._generate(task)
    with pytest.raises(provider.ProviderError):image_generation._generate(task)
    assert len(calls)==1
    assert db.one('SELECT SUM(budget_charge) n FROM generation_budget_usage')['n']==2


def test_budget_cancel_and_missing_key_are_not_api_failures(client,configured,monkeypatch):
    from app import security
    calls=sequence(monkeypatch,[]);pid=project(client)
    task=enqueue(client,pid)
    db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):image_generation._generate(task)
    assert not calls and not db.rows('SELECT * FROM generation_runs')
    db.execute('UPDATE tasks SET cancel_requested=0 WHERE id=?',(task['id'],))
    db.execute('UPDATE projects SET budget=0 WHERE id=?',(pid,))
    from app.summary_billing import BudgetExceeded
    with pytest.raises(BudgetExceeded):image_generation._generate(task)
    security.save_key('',image_generation.PROFILE)
    with pytest.raises(Exception):image_generation._generate(task)
    assert not calls and not db.rows('SELECT * FROM generation_runs')


def test_connect_failure_is_counted_and_each_attempt_has_ledger_row(client,configured,monkeypatch):
    calls=sequence(monkeypatch,[httpx.ConnectError('offline')]*4+[response_image()])
    result=image_generation._generate(enqueue(client,project(client)))
    assert len(calls)==5 and result['asset']['metadata']['image_routing']['known_failures']==4
    assert len({r['id'] for r in db.rows('SELECT * FROM generation_runs')})==5


def test_writing_policy_snapshot_is_server_owned(client):
    payload=image_policy.freeze('write',{'image_generation_policy':{'default_method':'fake'}})
    assert payload['image_generation_policy']['default_method']=='chatgpt'
    assert payload['image_generation_policy']['config_hash']==visual_generation.digest(image_generation.config())


def test_legacy_ai_entry_uses_default_chatgpt(client,configured):
    pid=project(client)
    body={'kind':'flowchart','instruction':'绘制实际申请流程'}
    result=client.post(f'/api/v1/projects/{pid}/paper-visuals/ai-tasks',json=body)
    assert result.status_code==200,result.text
    assert result.json()['kind']=='paper_image'
    result=client.post(f'/api/v1/projects/{pid}/paper-visuals/ai-tasks',json={**body,'method':'structured'})
    assert result.json()['kind']=='paper_visual'


def test_whole_paper_compilation_uses_chatgpt_and_keeps_table_native(client,configured,monkeypatch):
    from app import writing_visuals,documents
    calls=sequence(monkeypatch,[response_image(size=(2048,1152))])
    pid=project(client);sid=section(client,pid)
    task=enqueue(client,pid)
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(task['id'],))
    task={**task,'status':'running','payload':db.dumps(image_policy.freeze('write',db.loads(task['payload'])))}
    spec=copy.deepcopy(TEMPLATES['flowchart'])
    table={'kind':'three_line_table','title':'角色分工','headers':['角色','职责'],'rows':[['用户','提交申请'],['管理员','核对记录']]}
    proposals=[{'after_paragraph':0,'evidence_ids':['real-evidence'],'explanation':'用户提交申请后校验配额，随后创建申请记录。','spec':spec},
               {'after_paragraph':0,'evidence_ids':['real-evidence'],'explanation':'用户提交申请，管理员核对记录。','spec':table}]
    content=documents.normalize(documents.text_document('用户提交申请后校验配额，随后创建记录。'))['content']
    updated,created=writing_visuals.compile_proposals(task,{'id':sid},proposals,content,[{'id':'real-evidence'}])
    assert len(created)==2 and len(calls)==1
    first=visual_generation.describe(pid,created[0]);second=visual_generation.describe(pid,created[1])
    assert first['representation']=='raster' and first['metadata']['render_engine']=='gpt-image-2'
    assert first['metadata']['evidence_ids']==['real-evidence']
    assert first['metadata']['visual_checks']['after']['state']!='failed'
    assert second['representation']=='native_table'
    assert any(n['type']=='figure' for n in updated) and any(n['type']=='table' for n in updated)

def test_interrupted_retry_resumes_remaining_attempts_instead_of_resetting(client,configured,monkeypatch):
    from app import retry_policy
    calls=sequence(monkeypatch,[rejection() for _ in range(5)])
    task=enqueue(client,project(client),current_spec=TEMPLATES['flowchart'])
    waits=[]
    def interrupt(error,*args,**kwargs):
        waits.append(error)
        if len(waits)==2:raise InterruptedError('fixture process interruption')
    monkeypatch.setattr(retry_policy,'wait_before_retry',interrupt)
    with pytest.raises(InterruptedError):image_generation._generate(task)
    assert len(calls)==2
    monkeypatch.setattr(retry_policy,'wait_before_retry',lambda *args,**kwargs:None)
    monkeypatch.setattr(tasks,'model_call',lambda *args,**kwargs:{'text':db.dumps({'spec':TEMPLATES['flowchart'],'missing_materials':[]})})
    result=image_generation._generate(task)
    assert len(calls)==5 and result['image_fallback']


def test_legacy_unknown_request_without_route_key_still_blocks_duplicate(client,configured,monkeypatch):
    calls=sequence(monkeypatch,[httpx.ReadTimeout('fixture unknown')])
    task=enqueue(client,project(client))
    with pytest.raises(provider.ProviderError):image_generation._generate(task)
    run=db.one('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    manifest=db.loads(run['manifest']);manifest.pop('image_route_key')
    db.execute('UPDATE generation_runs SET manifest=? WHERE id=?',(db.dumps(manifest),run['id']))
    with pytest.raises(provider.ProviderError) as blocked:image_generation._generate(task)
    assert blocked.value.unknown and len(calls)==1


def test_each_new_picture_starts_with_chatgpt_after_prior_fallback(client,configured,monkeypatch):
    calls=sequence(monkeypatch,[rejection() for _ in range(5)]+[response_image()])
    monkeypatch.setattr(tasks,'model_call',lambda *args,**kwargs:{'text':db.dumps({'spec':TEMPLATES['flowchart'],'missing_materials':[]})})
    pid=project(client)
    assert image_generation._generate(enqueue(client,pid,current_spec=TEMPLATES['flowchart']))['image_fallback']
    result=image_generation._generate(enqueue(client,pid))
    assert len(calls)==6 and result['asset']['metadata']['image_routing']['known_failures']==0
    assert not result['asset']['metadata']['image_routing']['fallback_used']

def test_worker_fallback_uses_real_metered_text_path_after_five_images(client,configured,monkeypatch):
    text={'id':'fixture-fallback-text','choices':[{'message':{'content':db.dumps({'spec':TEMPLATES['flowchart'],'missing_materials':[]})}}],
          'usage':{'prompt_tokens':100,'completion_tokens':80,'total_tokens':180}}
    calls=sequence(monkeypatch,[rejection() for _ in range(5)]+[text])
    task=enqueue(client,project(client),current_spec=TEMPLATES['flowchart'])
    assert tasks.run_one()
    live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert live['status']=='succeeded',live.get('error')
    result=db.loads(live['result'])
    assert result['image_fallback'] and result['asset']['representation']=='structured'
    assert len(calls)==6
    runs=db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert sum(row['protocol']=='images' and row['status']=='rejected' for row in runs)==5
    assert sum(row['protocol']!='images' and row['status']=='completed' for row in runs)==1
