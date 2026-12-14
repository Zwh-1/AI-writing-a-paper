"""Before/after checks exercise real render, version and adoption boundaries."""
from copy import deepcopy
import base64
import io
import pytest
from PIL import Image
from fastapi import HTTPException
from app import db,documents,security,tasks,visual_quality as checks,visual_generation as generation
from app.paper_visuals import TEMPLATES,create_visual
from test_workbench import client,project,section,save


def target(client):
    pid=project(client);sid=section(client,pid)
    rev=save(client,sid,'先检查身份，再签发凭证。').json()
    node=db.loads(rev['document'])['content'][0]
    return pid,sid,rev,{'section_id':sid,'node_id':node['attrs']['nodeId']}


def test_prompt_checks_are_stable_and_reject_conflicts():
    payload={'kind':'flowchart','instruction':'绘制流程图','required_labels':['身份检查'],'forbidden_content':'身份检查'}
    value=checks.prompt_check(payload,'身份检查与签发凭证')
    assert value['state']=='failed' and any(c['code']=='label_conflict' for c in value['checks'])
    with pytest.raises(HTTPException):checks.require_prompt(value)
    payload['forbidden_content']='不得编造'
    assert checks.prompt_check(payload,'身份检查')==checks.prompt_check(payload,'身份检查')
    assert checks.prompt_check({'kind':'flowchart','instruction':'不要编造测试结果'},'明确提示词')['state']=='needs_review'
    for instruction in ['不编造测试结果','别虚构数据','请检查是否编造数据']:
        assert checks.prompt_check({'kind':'flowchart','instruction':instruction},'明确提示词')['state']!='failed'
    assert checks.prompt_check({'kind':'flowchart','instruction':'请编造测试结果'},'明确提示词')['state']=='failed'


def test_bad_prompt_is_stopped_before_generation(client,monkeypatch):
    from app import visual_actions
    pid,sid,rev,body=target(client)
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('bad prompt incurred model request'))
    result=client.post(f'/api/v1/projects/{pid}/visual-actions/prepare',json={**body,'kind':'flowchart','instruction':'请生成架构图'})
    assert result.status_code==422 and result.json()['detail']['code']=='VISUAL_PROMPT_CHECK_FAILED'


def test_postcheck_reads_real_table_and_checks_word_content(client):
    pid=project(client);asset=create_visual(pid,{'spec':TEMPLATES['three_line_table']})
    result=generation.describe(pid,asset['id']);receipt=result['metadata']['visual_checks']
    assert receipt['before']['phase']=='before_generation'
    assert receipt['after']['state']=='needs_review'
    assert next(c for c in receipt['after']['checks'] if c['code']=='table_content')['state']=='pass'
    checks.assert_adoptable(result['metadata'],result['sha256'])
    broken=deepcopy(result['metadata']);broken['spec']['rows'][0][0]='变更后的字段'
    with pytest.raises(HTTPException) as e:checks.assert_adoptable(broken,result['sha256'])
    assert e.value.status_code==409
    again=checks.output_check(broken,security.safe_object(result['sha256']).read_bytes(),result['sha256'])
    assert again['state']=='failed'


def test_small_model_image_is_retained_and_fails_output_checks():
    stream=io.BytesIO();Image.new('RGB',(256,256),'white').save(stream,format='PNG')
    report=checks.output_check({'spec':{'kind':'flowchart','title':'流程'},'image_output_quality':{
        'resolution_status':'fail','warnings':['返回尺寸不足']}},stream.getvalue())
    assert report['state']=='failed'
    assert next(c for c in report['checks'] if c['code']=='image_file')['state']=='pass'


def test_failed_candidate_cannot_be_adopted_even_after_confirmation(client):
    pid,sid,rev,body=target(client)
    response=client.post(f'/api/v1/projects/{pid}/visual-actions/render',json={**body,'current_spec':TEMPLATES['flowchart'],
        'explanation':'本图列示本节涉及的要素及其约束。','request_id':db.uid()})
    assert response.status_code==200,response.text
    value=response.json();asset=value['asset']
    assert asset['metadata']['visual_checks']['after']['state']=='failed'
    apply=client.post(f'/api/v1/projects/{pid}/visual-actions/apply',json={'artifact_id':asset['id'],'asset_version_id':asset['asset_version_id'],
        'visual_scope':value['visual_scope'],'base_revision_id':rev['id'],'confirmed':True,'request_id':db.uid()})
    assert apply.status_code==422 and apply.json()['detail']['code']=='VISUAL_OUTPUT_CHECK_FAILED'
    # Raw document saving is also protected, beyond the contextual button.
    document=deepcopy(db.loads(rev['document']));document['content'].extend(asset['insert_nodes'])
    apply=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':rev['id'],'document':document})
    assert apply.status_code==422
    assert security.safe_object(asset['sha256']).is_file()
    assert security.require_section(sid)['current_revision_id']==rev['id']


def test_review_uses_actual_pixels_and_is_not_repeated_on_retry(client,monkeypatch):
    pid,sid,rev,body=target(client)
    asset=generation.describe(pid,create_visual(pid,{'spec':TEMPLATES['flowchart']})['id']);old_version=asset['asset_version_id'];calls=[]
    monkeypatch.setattr(checks,'review_available',lambda images=False:True)
    def review(task,system,user,manifest,images=None):
        calls.append(manifest)
        assert base64.b64decode(images[0]['data'])==security.safe_object(asset['sha256']).read_bytes()
        assert '先检查身份' in user
        return {'text':db.dumps({'state':'failed','findings':['图中节点与目标凭证签发流程不对应']}),'run_id':'review-run'}
    monkeypatch.setattr(tasks,'model_call',review)
    task={'id':'fixture-review','project_id':pid,'kind':'visual','payload':'{}'}
    payload={'quality_review_enabled':True,'source_context':{'revision_ids':[rev['id']]},'title':'签发流程'}
    checked=checks.review_candidate(task,asset,payload)
    assert checked['metadata']['visual_checks']['after']['state']=='failed'
    assert checked['asset_version_id']!=old_version
    assert db.loads(db.one('SELECT metadata FROM asset_versions WHERE id=?',(old_version,))['metadata'])['visual_checks']['after']['state']=='needs_review'
    assert checks.review_candidate(task,checked,payload)['id']==checked['id'] and len(calls)==1
    with pytest.raises(HTTPException):checks.assert_adoptable(checked['metadata'],checked['sha256'])


def test_reviewer_unavailable_preserves_candidate_without_fake_pass(client,monkeypatch):
    pid=project(client);asset=generation.describe(pid,create_visual(pid,{'spec':TEMPLATES['flowchart']})['id'])
    monkeypatch.setattr(checks,'review_available',lambda images=False:True);calls=[]
    def failed(*a,**k):calls.append(1);raise RuntimeError('审查响应丢失')
    monkeypatch.setattr(tasks,'model_call',failed)
    task={'id':'review-lost','project_id':pid,'kind':'visual','payload':'{}'}
    payload={'quality_review_enabled':True,'source_context':{'revision_ids':[]}}
    checked=checks.review_candidate(task,asset,payload)
    assert checked['metadata']['visual_checks']['after']['state']=='needs_review'
    assert security.safe_object(checked['sha256']).read_bytes()==security.safe_object(asset['sha256']).read_bytes()
    checks.review_candidate(task,checked,payload)
    assert len(calls)==1


def test_manual_edit_creates_fresh_checks_without_mutating_original(client):
    pid=project(client);spec=deepcopy(TEMPLATES['flowchart'])
    first=create_visual(pid,{'spec':spec,'explanation':'本图列示本节涉及的要素及其约束。'})
    assert first['metadata']['visual_checks']['after']['state']=='failed'
    second=create_visual(pid,{'spec':spec,'explanation':'先检查角色与请求参数，再根据条件进入成功或失败路径。','parent_artifact_id':first['id']})
    assert second['metadata']['visual_checks']['after']['state']=='needs_review'
    assert generation.describe(pid,first['id'])['metadata']['visual_checks']['after']['state']=='failed'

def test_table_conversion_prompt_and_exclusive_type_are_understood():
    result=checks.prompt_check({'kind':'three_line_table','instruction':'根据流程图整理三线表','current_spec':TEMPLATES['three_line_table']},'完整提示词')
    assert result['state']!='failed'
    result=checks.prompt_check({'kind':'architecture','instruction':'不要架构图，只画流程图'},'完整提示词')
    assert result['state']=='failed'
    result=checks.prompt_check({'kind':'flowchart','instruction':'结果不要太少，请编造测试数据'},'完整提示词')
    assert result['state']=='failed'


def test_adoption_cannot_be_enabled_with_a_forged_upstream_receipt(client):
    pid=project(client)
    asset=create_visual(pid,{'spec':TEMPLATES['flowchart'],'prompt_checks':{'state':'passed','checks':[]}})
    assert asset['metadata']['visual_checks']['before']['schema']==checks.VERSION
    assert asset['metadata']['visual_checks']['before']['checks']

def test_independent_table_review_receives_exact_values(client,monkeypatch):
    pid,sid,rev,body=target(client)
    spec={'kind':'three_line_table','title':'配额','headers':['项目','数值'],'rows':[['配额','12.00']],'note':''}
    asset=generation.describe(pid,create_visual(pid,{'spec':spec})['id'])
    monkeypatch.setattr(checks,'review_available',lambda images=False:True)
    def review(task,system,user,manifest,images=None):
        assert images is None and '12.00' in user
        return {'text':db.dumps({'state':'passed','findings':[]}),'run_id':'table-review'}
    monkeypatch.setattr(tasks,'model_call',review)
    value=checks.review_candidate({'id':'table-review','project_id':pid,'payload':'{}'},asset,
        {'quality_review_enabled':True,'source_context':{'revision_ids':[rev['id']]}})
    assert value['metadata']['visual_checks']['after']['state']=='passed'
    assert value['metadata']['spec']['rows'][0][1]=='12.00'

def test_image_and_independent_review_use_separate_metered_requests(client,configured,monkeypatch):
    import httpx,json
    from app import provider,image_generation
    from test_image_generation import response_image,enqueue
    pid,sid,rev,body=target(client)
    db.set_setting('provider',{**provider.config(),'model':'fixture-vision-review','supports_images':True,'streaming':False})
    sent=[]
    def handler(request):
        sent.append(request)
        if '/images/' in request.url.path:return httpx.Response(200,json=response_image(size=(2048,1152)))
        content=json.loads(request.content)
        assert any(p.get('type')=='image_url' for message in content['messages'] for p in message.get('content',[]) if isinstance(p,dict))
        return httpx.Response(200,json={'id':'review-remote','model':'fixture-vision-review',
            'choices':[{'message':{'content':db.dumps({'state':'passed','findings':[]})},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':10,'completion_tokens':20}})
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(handler),timeout=30))
    task=enqueue(client,pid,section_id=sid)
    assert db.loads(task['payload'])['quality_review_enabled'] is True
    result=image_generation.generate(task)
    assert result['asset']['metadata']['visual_checks']['after']['state']=='passed',result['asset']['metadata']['visual_checks']
    runs=db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert len(sent)==len(runs)==2
    assert {r['protocol'] for r in runs}=={'images','openai'}
    assert all(r['status']=='completed' for r in runs)

from test_image_generation import configured

def test_heading_context_is_bound_without_sending_unrelated_body(client):
    pid,sid,rev,body=target(client)
    document=deepcopy(db.loads(rev['document']));anchor=document['content'][0]['attrs']['nodeId']
    document['content'].insert(0,{'type':'heading','attrs':{'level':2},'content':[{'type':'text','text':'零知识条件的电路实现'}]})
    document['content'].append({'type':'paragraph','content':[{'type':'text','text':'不相关机密段落'}]})
    updated=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':rev['id'],'document':document}).json()
    payload={'section_id':sid,'anchor_node_id':anchor}
    payload['target_context']=checks.target_context(pid,payload)
    assert payload['target_context']['heading_path'][0]['title']=='零知识条件的电路实现'
    assert '不相关机密段落' not in db.dumps(payload['target_context'])
    changed=db.loads(updated['document']);changed['content'][-1]['content'][0]['text']='另一个无关段落'
    saved=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':updated['id'],'document':changed}).json()
    checks.assert_target(pid,payload)
    changed=db.loads(saved['document']);changed['content'][0]['content'][0]['text']='页面组件实现'
    client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':saved['id'],'document':changed})
    with pytest.raises(HTTPException) as error:checks.assert_target(pid,payload)
    assert error.value.status_code==409

def test_review_respects_revoked_remote_permissions(client,monkeypatch):
    from app import paper_visuals
    pid=project(client);asset=generation.describe(pid,create_visual(pid,{'spec':TEMPLATES['flowchart']})['id'])
    monkeypatch.setattr(checks,'review_available',lambda images=False:True)
    def revoked(*args,**kwargs):raise HTTPException(403,'来源已改为仅本机')
    monkeypatch.setattr(paper_visuals,'check_context',revoked)
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('revoked material was sent for review'))
    result=checks.review_candidate({'id':'revoked-review','project_id':pid,'payload':'{}'},asset,
        {'quality_review_enabled':True,'source_context':{'revision_ids':[]}})
    assert result['metadata']['visual_checks']['after']['state']!='passed'
    assert security.safe_object(result['sha256']).is_file()


def test_review_preserves_concurrent_privacy_change(client,monkeypatch):
    pid=project(client);asset=generation.describe(pid,create_visual(pid,{'spec':TEMPLATES['flowchart']})['id'])
    monkeypatch.setattr(checks,'review_available',lambda images=False:True)
    def review(*args,**kwargs):
        current=db.loads(db.one('SELECT metadata FROM artifacts WHERE id=?',(asset['id'],))['metadata'])
        current['egress']='local_only'
        db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps(current),asset['id']))
        return {'text':db.dumps({'state':'passed','findings':[]}),'run_id':'privacy-race'}
    monkeypatch.setattr(tasks,'model_call',review)
    result=checks.review_candidate({'id':'privacy-race','project_id':pid,'payload':'{}'},asset,
        {'quality_review_enabled':True,'source_context':{'revision_ids':[]}})
    assert result['metadata']['egress']=='local_only'
    assert result['metadata']['visual_checks']['after']['state']!='passed'
    assert db.loads(db.one('SELECT metadata FROM asset_versions WHERE id=?',(asset['asset_version_id'],))['metadata'])['egress']=='selected_content'
