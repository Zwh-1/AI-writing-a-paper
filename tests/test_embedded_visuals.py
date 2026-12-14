"""Contextual generation/adoption contracts; synthetic models only."""
import copy
import base64
import pytest
from fastapi import HTTPException
from app import db, documents, security, tasks, visual_actions, visual_generation
from app.paper_visuals import TEMPLATES
from test_workbench import client, project, section, save
from test_image_generation import configured, response_image


def target(client):
    pid = project(client, '打印设备管理')
    sid = section(client, pid)
    rev = save(client, sid, '无关保密章节不要出现在提示词。\n账户用于登录。\n校验配额后创建打印订单。\n管理员查看记录。\n另一段无关数据。').json()
    doc = db.loads(rev['document'])
    return pid, sid, rev, {'section_id': sid, 'node_id': doc['content'][2]['attrs']['nodeId']}


def post(client, pid, operation, body):
    if operation in ('prepare','tasks'):body={'method':'structured',**body}
    response = client.post(f'/api/v1/projects/{pid}/visual-actions/{operation}', json=body)
    assert response.status_code == 200, response.text
    return response.json()


def render(client, pid, body, spec=None):
    return post(client, pid, 'render', {**body, 'current_spec': copy.deepcopy(spec or TEMPLATES['flowchart']), 'request_id': db.uid(),
                                      'explanation': '配额校验成功后创建打印订单。'})


def adoption(result, revision):
    return {'artifact_id': result['asset']['id'], 'asset_version_id': result['asset']['asset_version_id'],
            'visual_scope': result['visual_scope'], 'base_revision_id': revision['id'], 'confirmed': True, 'request_id': db.uid()}


def test_targeted_generation_publishes_immutable_candidate_once(client, monkeypatch):
    pid, sid, rev, body = target(client)
    requests = []
    spec = {'kind': 'flowchart', 'title': '打印申请流程', 'nodes': [
        {'id': 'quota', 'label': '校验配额'}, {'id': 'order', 'label': '创建打印订单'}],
        'edges': [{'source': 'quota', 'target': 'order'}]}
    def synthetic(task, system, user, manifest):
        requests.append((system, user))
        assert '无关保密章节' not in user and '另一段无关数据' not in user
        assert '学生' not in user and '成绩' not in user
        assert '校验配额' in user and '保留未要求修改' in system
        return {'text': db.dumps({'spec': spec, 'missing_materials': []}), 'run_id': 'synthetic'}
    monkeypatch.setattr(tasks, 'model_call', synthetic)
    request = {**body, 'kind': 'flowchart', 'title': spec['title'], 'instruction': '按本段实际流程作图'}
    prepared = post(client, pid, 'prepare', request)
    assert prepared['paid_request'] is False and not requests
    task = post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': 'single-task'})
    same = post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': 'single-task'})
    assert task['id'] == same['id']
    result = visual_actions.execute(task)
    assert len(requests) == 1
    assert result['asset']['revision'] == 1
    assert result['asset']['node']['attrs']['assetVersionId'] == result['asset']['asset_version_id']
    assert security.require_section(sid)['current_revision_id'] == rev['id']
    frozen = db.one('SELECT metadata FROM asset_versions WHERE id=?', (result['asset']['asset_version_id'],))
    assert db.loads(frozen['metadata'])['visual_scope'] == result['visual_scope']


def test_local_edit_iterations_preserve_parent_and_reject_other_candidate(client):
    pid, sid, rev, body = target(client)
    first = render(client, pid, body)
    draft = copy.deepcopy(first['asset']['metadata']['spec'])
    draft['nodes'][0]['label'] = '修改后的起点'
    second = post(client, pid, 'render', {**body, 'current_spec': draft,
        'candidate_artifact_id': first['asset']['id'], 'candidate_asset_version_id': first['asset']['asset_version_id'], 'request_id': db.uid()})
    assert second['asset']['metadata']['parent_artifact_id'] == first['asset']['id']
    assert visual_generation.describe(pid, first['asset']['id'])['metadata']['spec']['nodes'][0]['label'] != '修改后的起点'
    foreign = {**body, 'node_id': db.loads(rev['document'])['content'][0]['attrs']['nodeId'], 'current_spec': draft,
               'candidate_artifact_id': first['asset']['id'], 'candidate_asset_version_id': first['asset']['asset_version_id'], 'request_id': db.uid()}
    assert client.post(f'/api/v1/projects/{pid}/visual-actions/render', json=foreign).status_code == 409


@pytest.mark.parametrize('change_index', [1, 2, 3])
def test_target_or_neighbor_edit_blocks_stale_apply(client, change_index):
    pid, sid, rev, body = target(client)
    candidate = render(client, pid, body)
    doc = db.loads(rev['document'])
    doc['content'][change_index]['content'][0]['text'] += '设计已变更。'
    changed = client.put(f'/api/v1/sections/{sid}/content', json={'document': doc, 'base_revision_id': rev['id']}).json()
    response = client.post(f'/api/v1/projects/{pid}/visual-actions/apply', json=adoption(candidate, changed))
    assert response.status_code == 409 and '已变化' in response.text


def test_idempotent_apply_anchored_to_original_selection(client):
    pid, sid, rev, body = target(client)
    candidate = render(client, pid, body)
    request = adoption(candidate, rev)
    result = post(client, pid, 'apply', request)
    assert post(client, pid, 'apply', request) == result
    doc = db.loads(result['revision']['document'])
    assert doc['content'][2]['attrs']['nodeId'] == body['node_id']
    assert doc['content'][3]['type'] == 'figure'
    assert len([n for n in doc['content'] if n['type'] == 'figure']) == 1
    assert doc['content'][4]['attrs']['describesFigureId'] == doc['content'][3]['attrs']['nodeId']
    assert client.post(f'/api/v1/projects/{pid}/visual-actions/apply', json={**request, 'confirmed': False}).status_code == 409


@pytest.mark.parametrize('kind', ['flowchart', 'three_line_table'])
def test_replacement_preserves_node_id_and_cross_reference(client, kind):
    pid, sid, rev, body = target(client)
    original = render(client, pid, body, TEMPLATES[kind])
    inserted = post(client, pid, 'apply', adoption(original, rev))['revision']
    doc = db.loads(inserted['document'])
    old = doc['content'][3]
    stable = old['attrs']['nodeId']
    explanation_id = old['attrs'].get('explanationNodeId')
    doc['content'].append({'type': 'paragraph', 'content': [{'type': 'crossReference', 'attrs': {'targetId': stable, 'targetSectionId': sid}}]})
    current = client.put(f'/api/v1/sections/{sid}/content', json={'document': doc, 'base_revision_id': inserted['id']}).json()
    spec = copy.deepcopy(TEMPLATES[kind]); spec['title'] = '修改后的题名'
    candidate = render(client, pid, {'section_id': sid, 'node_id': stable}, spec)
    result = post(client, pid, 'apply', adoption(candidate, current))
    updated = db.loads(result['revision']['document'])
    assert result['replaced'] is True
    assert updated['content'][3]['attrs']['nodeId'] == stable
    assert updated['content'][3]['attrs']['artifactId'] != old['attrs']['artifactId']
    assert updated['content'][-1]['content'][0]['attrs']['targetId'] == stable
    if kind == 'flowchart':
        assert updated['content'][3]['attrs']['explanationNodeId'] == explanation_id
        assert updated['content'][4]['attrs']['describesFigureId'] == stable


def test_table_keeps_rich_cells_and_blocks_destroying_formula(client):
    pid, sid, rev, body = target(client)
    result = render(client, pid, body, {'kind': 'three_line_table', 'title': '参数表', 'headers': ['参数', '值'], 'rows': [['规模', '12']], 'note': ''})
    current = post(client, pid, 'apply', adoption(result, rev))['revision']
    doc = db.loads(current['document']); table = doc['content'][3]
    cell = table['content'][1]['content'][0]
    cell['content'][0]['content'] = [{'type': 'inlineFormula', 'attrs': {'latex': 'n', 'nodeId': db.uid()}}]
    current = client.put(f'/api/v1/sections/{sid}/content', json={'document': doc, 'base_revision_id': current['id']}).json()
    doc = db.loads(current['document']); old = doc['content'][3]
    body = {'section_id': sid, 'node_id': old['attrs']['nodeId']}
    value = post(client, pid, 'context', body)
    spec = value['spec']; spec['rows'][0][1] = '24'
    revised = render(client, pid, body, spec)
    accepted = post(client, pid, 'apply', adoption(revised, current))['revision']
    new = db.loads(accepted['document'])['content'][3]
    assert new['content'][1]['content'][0] == old['content'][1]['content'][0]
    spec['rows'][0][0] = '被破坏的公式'
    damaged = render(client, pid, body, spec)
    response = client.post(f'/api/v1/projects/{pid}/visual-actions/apply', json=adoption(damaged, accepted))
    assert response.status_code == 422 and '公式' in response.text


def test_ai_table_revision_protects_numbers_by_default(client, monkeypatch):
    pid, sid, rev, body = target(client)
    spec = {'kind': 'three_line_table', 'title': '配额表', 'headers': ['项', '数值'], 'rows': [['配额', '12.00']], 'note': ''}
    original = render(client, pid, body, spec)
    current = post(client, pid, 'apply', adoption(original, rev))['revision']
    table = db.loads(current['document'])['content'][3]
    body = {'section_id': sid, 'node_id': table['attrs']['nodeId'], 'instruction': '只优化文字'}
    changed = copy.deepcopy(spec); changed['rows'][0][1] = '12'
    monkeypatch.setattr(tasks, 'model_call', lambda *args: {'text': db.dumps({'spec': changed, 'missing_materials': []})})
    prepared = post(client, pid, 'prepare', body)
    task = post(client, pid, 'tasks', {**body, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()})
    with pytest.raises(HTTPException, match='数值'):
        visual_actions.execute(task)
    assert len(db.rows('SELECT id FROM artifacts')) == 1


def test_forged_scope_and_cross_project_asset_rejected(client):
    pid, sid, rev, body = target(client)
    result = render(client, pid, body)
    forged = copy.deepcopy(result)
    other = db.loads(rev['document'])['content'][0]
    forged['visual_scope'] = post(client, pid, 'context', {**body, 'node_id': other['attrs']['nodeId']})['scope']
    assert client.post(f'/api/v1/projects/{pid}/visual-actions/apply', json=adoption(forged, rev)).status_code == 409
    other_pid = project(client, '其他项目')
    assert client.post(f'/api/v1/projects/{other_pid}/visual-actions/context', json={'source_artifact_id': result['asset']['id']}).status_code == 404


def test_external_raster_cannot_bypass_review_and_local_annotation_is_free(client):
    pid, sid, rev, body = target(client)
    raw = base64.b64decode(response_image()['data'][0]['b64_json'])
    data = {'name': '外部图片', 'blob_sha256': security.put_blob(raw)}
    asset = visual_generation.external_image(pid, data, {'mcp_call_id': 'fixture-call'}, [])
    assert visual_generation.external_image(pid, data, {'mcp_call_id': 'fixture-call'}, [])['id'] == asset['id']
    document = db.loads(rev['document']); document['content'][3:3] = asset['insert_nodes']
    bypass = client.put(f'/api/v1/sections/{sid}/content', json={'document': document, 'base_revision_id': rev['id']})
    assert bypass.status_code == 422 and '核对' in bypass.text
    annotated = post(client, pid, 'render', {**body, 'source_artifact_id': asset['id'], 'title': '打印申请示意',
        'explanation': '图示与本段的打印申请过程对应。', 'request_id': db.uid()})
    assert annotated['asset']['sha256'] == asset['sha256']
    assert not db.rows('SELECT * FROM generation_runs')
    request = {**adoption(annotated, rev), 'review_note': '按本段核对打印申请的校验及处理顺序。'}
    accepted = post(client, pid, 'apply', request)
    assert db.loads(accepted['revision']['document'])['content'][3]['type'] == 'figure'


def test_image_task_uses_same_candidate_scope(client, configured):
    configured[1].append(response_image(size=(2048,1152)))  # Valid pixels for adoption; undersized outputs are tested separately.
    calls, _ = configured
    pid, sid, rev, body = target(client)
    request = {**body, 'kind': 'flowchart', 'method': 'image', 'title': '打印申请流程', 'instruction': '只画配额校验和创建订单', 'explanation': '配额校验后创建打印订单。'}
    prepared = post(client, pid, 'prepare', request)
    assert not calls
    task = post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()})
    result = visual_actions.execute(task)
    assert len(calls) == 1 and result['asset']['representation'] == 'raster'
    assert result['asset']['metadata']['visual_scope'] == result['visual_scope']
    assert result['asset']['revision'] == 1
    accepted = post(client, pid, 'apply', {**adoption(result, rev), 'review_note': '核对配额判断和订单创建的关系及对应位置。'})
    assert db.loads(accepted['revision']['document'])['content'][3]['type'] == 'figure'


@pytest.mark.parametrize('method', ['structured', 'image'])
def test_queued_edit_pins_actual_candidate_version_before_call(client, monkeypatch, configured, method):
    pid, sid, rev, body = target(client)
    first = render(client, pid, body)
    request = {**body, 'kind': 'flowchart', 'method': method, 'instruction': '只调整布局',
        'candidate_artifact_id': first['asset']['id'], 'candidate_asset_version_id': first['asset']['asset_version_id']}
    prepared = post(client, pid, 'prepare', request)
    task = post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()})
    meta = first['asset']['metadata']; meta['egress'] = 'local_only'
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?', (db.dumps(meta), first['asset']['id']))
    monkeypatch.setattr(tasks, 'model_call', lambda *args: pytest.fail('changed reference must not reach a model'))
    with pytest.raises(HTTPException, match='仅本机使用') as error:
        visual_actions.execute(task)
    assert error.value.status_code == 403
    assert not configured[0]


def test_image_iterations_reference_latest_candidate(client, configured):
    calls, _ = configured
    pid, sid, rev, body = target(client)
    request = {**body, 'kind': 'flowchart', 'method': 'image', 'instruction': '绘制配额校验和创建订单', 'explanation': '配额校验通过后创建打印订单。'}
    prepared = post(client, pid, 'prepare', request)
    first = visual_actions.execute(post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()}))
    request.update(instruction='只修改线条布局，保持全部文字', candidate_artifact_id=first['asset']['id'], candidate_asset_version_id=first['asset']['asset_version_id'])
    prepared = post(client, pid, 'prepare', request)
    assert prepared['payload']['source_artifact_id'] == first['asset']['id']
    second = visual_actions.execute(post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()}))
    assert len(calls) == 2 and second['asset']['metadata']['parent_artifact_id'] == first['asset']['id']
    assert second['visual_scope'] == first['visual_scope']


def test_locked_figure_replacement_is_transactional(client):
    pid, sid, rev, body = target(client)
    first = render(client, pid, body)
    current = post(client, pid, 'apply', adoption(first, rev))['revision']
    node = db.loads(current['document'])['content'][3]
    candidate = render(client, pid, {'section_id': sid, 'node_id': node['attrs']['nodeId']})
    assert client.put(f'/api/v1/sections/{sid}/locks', json={'node_ids': [node['attrs']['nodeId']]}).status_code == 200
    response = client.post(f'/api/v1/projects/{pid}/visual-actions/apply', json=adoption(candidate, current))
    assert response.status_code == 409 and '锁定' in response.text
    assert security.require_section(sid)['current_revision_id'] == current['id']


def test_canonical_context_route_has_same_contract(client):
    pid, sid, rev, body = target(client)
    response = client.post(f'/api/v2/projects/{pid}/visuals/actions/context', json=body)
    assert response.status_code == 200, response.text
    assert response.json()['data']['scope']['node_id'] == body['node_id']


def test_contextual_adoption_consumes_existing_reuse_intent(client):
    from app import workspace_intents
    pid, sid, rev, body = target(client)
    source = render(client, pid, body)['asset']
    intent = workspace_intents.create(pid, {'section_id': sid, 'artifact_id': source['id']})
    candidate = render(client, pid, {**body, 'source_artifact_id': source['id']})
    result = post(client, pid, 'apply', adoption(candidate, rev))
    saved = db.one('SELECT * FROM workspace_intents WHERE id=?', (intent['id'],))
    assert saved['state'] == 'consumed' and saved['consumed_revision_id'] == result['revision']['id']


def test_switching_pinned_raster_version_cannot_bypass_review(client):
    pid, sid, rev, body = target(client)
    raw = base64.b64decode(response_image()['data'][0]['b64_json'])
    source = visual_generation.external_image(pid, {'name': '外部图片', 'blob_sha256': security.put_blob(raw)}, {'mcp_call_id': 'version-switch'}, [])
    candidate = post(client, pid, 'render', {**body, 'source_artifact_id': source['id'], 'explanation': '校验配额后创建订单。', 'request_id': db.uid()})
    accepted = post(client, pid, 'apply', {**adoption(candidate, rev), 'review_note': '核对本段配额校验与创建订单的处理顺序。'})['revision']
    meta = candidate['asset']['metadata']; meta['explanation'] = '改变图意的新版本说明。'
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?', (db.dumps(meta), candidate['asset']['id']))
    new_version = visual_generation.describe(pid, candidate['asset']['id'])
    document = db.loads(accepted['document'])
    document['content'][3]['attrs']['assetVersionId'] = new_version['asset_version_id']
    response = client.put(f'/api/v1/sections/{sid}/content', json={'document': document, 'base_revision_id': accepted['id']})
    assert response.status_code == 409 and '核对' in response.text


def test_merged_table_not_flattened_and_render_cache_isolated(client):
    pid, sid, rev, body = target(client)
    spec = copy.deepcopy(TEMPLATES['flowchart'])
    first = visual_generation.render_bundle(spec)
    first['size'] = (-1, -1)
    second = visual_generation.render_bundle(spec)
    assert min(second['size']) > 0 and first['png'] == second['png']
    assert visual_generation._CACHE_BYTES <= visual_generation._CACHE_LIMIT
    node = {'type': 'table', 'content': [{'type': 'tableRow', 'content': [{'type': 'tableCell', 'attrs': {'colspan': 2}}]}] * 2}
    with pytest.raises(HTTPException, match='合并单元格'):
        visual_actions._table_spec(node)


def test_edit_reads_pinned_version_and_preserves_document_caption_and_explanation(client):
    pid, sid, rev, body = target(client)
    original = render(client, pid, body)
    current = post(client, pid, 'apply', adoption(original, rev))['revision']
    document = db.loads(current['document'])
    figure = document['content'][3]
    figure['attrs']['caption'] = '正文里调整过的图题'
    document['content'][4]['content'] = [{'type': 'text', 'text': '正文修订后的说明：配额核验后创建订单。'}]
    current = client.put(f'/api/v1/sections/{sid}/content', json={'document': document, 'base_revision_id': current['id']}).json()
    metadata = copy.deepcopy(original['asset']['metadata'])
    metadata['spec']['nodes'][0]['label'] = '资产新版中无关的内容'
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?', (db.dumps(metadata), original['asset']['id']))
    latest = visual_generation.describe(pid, original['asset']['id'])
    assert latest['asset_version_id'] != original['asset']['asset_version_id']
    request = {'section_id': sid, 'node_id': figure['attrs']['nodeId']}
    value = post(client, pid, 'context', request)
    assert value['asset']['asset_version_id'] == original['asset']['asset_version_id']
    assert value['spec']['nodes'][0]['label'] != '资产新版中无关的内容'
    assert value['spec']['title'] == '正文里调整过的图题'
    assert value['explanation'] == '正文修订后的说明：配额核验后创建订单。'
    prepared = post(client, pid, 'prepare', {**request, 'instruction': '只优化布局'})
    assert prepared['payload']['explanation'] == value['explanation']
    assert prepared['payload']['reference_asset_version_id'] == original['asset']['asset_version_id']
    assert next(row for row in value['scope']['passages'] if row['role'] == 'explanation')['text'] == value['explanation']
    edited = post(client, pid, 'render', {**request, 'current_spec': value['spec'], 'request_id': db.uid()})
    assert edited['asset']['metadata']['explanation'] == value['explanation']
    assert edited['asset']['metadata']['parent_asset_version_id'] == original['asset']['asset_version_id']
    accepted = post(client, pid, 'apply', adoption(edited, current))['revision']
    assert db.loads(accepted['document'])['content'][4]['content'][0]['text'] == value['explanation']


def test_explanation_edit_blocks_candidate_adoption_and_draft_restore(client):
    pid, sid, rev, body = target(client)
    original = render(client, pid, body)
    current = post(client, pid, 'apply', adoption(original, rev))['revision']
    document = db.loads(current['document'])
    request = {'section_id': sid, 'node_id': document['content'][3]['attrs']['nodeId']}
    candidate = render(client, pid, request)
    document['content'][4]['content'][0]['text'] += '另有新的处理约束。'
    changed = client.put(f'/api/v1/sections/{sid}/content', json={'document': document, 'base_revision_id': current['id']}).json()
    assert client.post(f'/api/v1/projects/{pid}/visual-actions/apply', json=adoption(candidate, changed)).status_code == 409
    resume = {**request, 'resume_scope': candidate['visual_scope'], 'candidate_artifact_id': candidate['asset']['id'], 'candidate_asset_version_id': candidate['asset']['asset_version_id']}
    assert client.post(f'/api/v1/projects/{pid}/visual-actions/context', json=resume).status_code == 409


def test_unrelated_save_allows_candidate_iterations_and_authoritative_restore(client):
    pid, sid, rev, body = target(client)
    first = render(client, pid, body)
    document = db.loads(rev['document'])
    document['content'][0]['content'][0]['text'] += '与当前图表无关。'
    client.put(f'/api/v1/sections/{sid}/content', json={'document': document, 'base_revision_id': rev['id']})
    resume = {**body, 'resume_scope': first['visual_scope'], 'candidate_artifact_id': first['asset']['id'], 'candidate_asset_version_id': first['asset']['asset_version_id']}
    value = post(client, pid, 'context', resume)
    assert value['candidate']['asset']['asset_version_id'] == first['asset']['asset_version_id']
    assert value['candidate']['asset']['metadata']['spec'] == first['asset']['metadata']['spec']
    second = post(client, pid, 'render', {**resume, 'current_spec': first['asset']['metadata']['spec'], 'request_id': db.uid()})
    assert second['asset']['id'] != first['asset']['id']
    invalid = {**resume, 'candidate_asset_version_id': second['asset']['asset_version_id']}
    assert client.post(f'/api/v1/projects/{pid}/visual-actions/context', json=invalid).status_code == 404


def test_task_retry_after_source_change_returns_original_task(client):
    pid, sid, rev, body = target(client)
    request = {**body, 'kind': 'flowchart', 'instruction': '绘制本段处理流程'}
    prepared = post(client, pid, 'prepare', request)
    submission = {**request, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()}
    first = post(client, pid, 'tasks', submission)
    document = db.loads(rev['document'])
    document['content'][2]['content'][0]['text'] += '新的约束。'
    client.put(f'/api/v1/sections/{sid}/content', json={'document': document, 'base_revision_id': rev['id']})
    assert post(client, pid, 'tasks', submission)['id'] == first['id']
    assert len(db.rows('SELECT id FROM tasks WHERE project_id=?', (pid,))) == 1
    assert client.post(f'/api/v1/projects/{pid}/visual-actions/tasks', json={**submission, 'brief_hash': 'changed'}).status_code == 409
    with pytest.raises(HTTPException, match='已变化'):
        visual_actions.execute(first)


def test_pinned_image_edit_sends_original_bytes_and_clears_old_vector_reference(client, configured):
    configured[1].append(response_image(size=(2048,1152)))  # Valid pixels for adoption; undersized outputs are tested separately.
    calls, _ = configured
    pid, sid, rev, body = target(client)
    original = render(client, pid, body)
    # A raster reference with legacy vector metadata must use its pinned PNG.
    # Structured sources now supply a blueprint to generations, not an edit image.
    metadata = copy.deepcopy(original['asset']['metadata'])
    metadata.update(render_engine='gpt-image-2', visual_representation='raster')
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?', (db.dumps(metadata), original['asset']['id']))
    original['asset'] = visual_generation.describe(pid, original['asset']['id'])
    current = post(client, pid, 'apply', {**adoption(original, rev), 'review_note': '依据正文逐项核对配额校验和创建打印订单关系。'})['revision']
    figure = db.loads(current['document'])['content'][3]
    original_bytes = security.safe_object(original['asset']['sha256']).read_bytes()
    changed_bytes = base64.b64decode(response_image()['data'][0]['b64_json'])
    changed_hash = security.put_blob(changed_bytes)
    db.execute('UPDATE artifacts SET sha256=? WHERE id=?', (changed_hash, original['asset']['id']))
    visual_generation.describe(pid, original['asset']['id'])
    request = {'section_id': sid, 'node_id': figure['attrs']['nodeId'], 'instruction': '只修改线条布局', 'method': 'image'}
    prepared = post(client, pid, 'prepare', request)
    candidate = visual_actions.execute(post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()}))
    assert len(calls) == 1
    assert original_bytes in calls[0].content and changed_bytes not in calls[0].content
    assert candidate['asset']['metadata']['parent_asset_version_id'] == original['asset']['asset_version_id']
    accepted = post(client, pid, 'apply', {**adoption(candidate, current), 'review_note': '依据正文逐项核对配额校验和创建打印订单关系。'})['revision']
    replacement = db.loads(accepted['document'])['content'][3]
    assert replacement['attrs']['nodeId'] == figure['attrs']['nodeId']
    assert 'svgSha256' not in replacement['attrs']


@pytest.mark.parametrize('method', ['structured', 'image'])
def test_historical_local_only_version_stays_local(client, configured, method):
    pid, sid, rev, body = target(client)
    first = render(client, pid, body)['asset']
    metadata = copy.deepcopy(first['metadata']); metadata['egress'] = 'local_only'
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?', (db.dumps(metadata), first['id']))
    historical = visual_generation.describe(pid, first['id'])
    metadata['egress'] = 'selected_content'
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?', (db.dumps(metadata), first['id']))
    response = client.post(f'/api/v1/projects/{pid}/visual-actions/prepare', json={
        'source_artifact_id': first['id'], 'source_asset_version_id': historical['asset_version_id'],
        'instruction': '只调整布局', 'method': method})
    assert response.status_code == 403 and '仅限本机' in response.text
    assert not configured[0]


def test_image_generation_tolerates_unrelated_document_save(client, configured):
    configured[1].append(response_image(size=(2048,1152)))  # Valid pixels for adoption; undersized outputs are tested separately.
    pid, sid, rev, body = target(client)
    request = {**body, 'kind': 'flowchart', 'method': 'image', 'instruction': '绘制配额校验与创建打印订单', 'explanation': '配额校验通过后创建打印订单。'}
    prepared = post(client, pid, 'prepare', request)
    task = post(client, pid, 'tasks', {**request, 'brief_hash': prepared['brief_hash'], 'request_id': db.uid()})
    document = db.loads(rev['document'])
    document['content'][0]['content'][0]['text'] += '与当前图示无关。'
    current = client.put(f'/api/v1/sections/{sid}/content', json={'document': document, 'base_revision_id': rev['id']}).json()
    candidate = visual_actions.execute(task)
    assert len(configured[0]) == 1
    assert candidate['asset']['metadata']['alignment_status'] != 'source_changed'
    post(client, pid, 'apply', {**adoption(candidate, current), 'review_note': '依照本段核对配额校验与创建打印订单的顺序。'})
