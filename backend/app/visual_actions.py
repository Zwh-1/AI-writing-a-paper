"""Contextual visual commands shared by the editor, assets and writing tools."""
from copy import deepcopy
import re
from fastapi import APIRouter, HTTPException
from . import db, documents, security, tasks
from . import visual_generation as generation

router = APIRouter()
PREFIX = '/projects/{pid}/visual-actions'


def _table_spec(node):
    rows = node.get('content', [])
    if len(rows) < 2:
        raise HTTPException(422, '请先补充表头和至少一行数据')
    for row in rows:
        for cell in row.get('content', []):
            if cell.get('attrs', {}).get('colspan', 1) != 1 or cell.get('attrs', {}).get('rowspan', 1) != 1:
                raise HTTPException(422, '合并单元格请直接在正文中编辑，不能转换为普通三线表覆盖')
    return {'kind': 'three_line_table', 'title': node.get('attrs', {}).get('caption') or '正文表格',
            'headers': [documents.plain(c) for c in rows[0].get('content', [])],
            'rows': [[documents.plain(c) for c in r.get('content', [])] for r in rows[1:]],
            'note': node.get('attrs', {}).get('note', '')}


def _position(pid, body):
    sid = body.get('section_id')
    if not sid:
        return None, None, None
    sec = security.require_section(sid)
    if sec['project_id'] != pid or sec['state'] == 'archived':
        raise HTTPException(404, '图表目标不属于当前项目')
    rev = documents.current(sec)
    if not rev:
        raise HTTPException(422, '请先保存正文再生成或修改图表')
    document = db.loads(rev['document'], {})
    selected = next((n for n in document.get('content', []) if n.get('attrs', {}).get('nodeId') == body.get('node_id')), None)
    if body.get('node_id') and selected is None:
        raise HTTPException(409, '目标段落或图表已变化，请重新选择')
    if selected is None:
        raise HTTPException(422, '请在正文中选择段落、图片或表格')
    return rev, document, selected


def context(pid, body):
    security.require_project(pid)
    from .paper_visuals import source_context
    rev, document, node = _position(pid, body)
    aid = body.get('source_artifact_id')
    version_id = body.get('source_asset_version_id')
    if node and node['type'] in ('figure', 'table'):
        actual = node.get('attrs', {}).get('artifactId')
        if aid and actual != aid:
            raise HTTPException(409, '所选图表与来源资产不一致')
        aid = actual
        pinned = node.get('attrs', {}).get('assetVersionId')
        if version_id and version_id != pinned:
            raise HTTPException(409, '请求版本与正文显示的图表版本不一致')
        version_id = pinned
    asset = generation.describe(pid, aid, version_id) if aid else None
    spec = _table_spec(node) if node and node['type'] == 'table' else deepcopy((asset or {}).get('metadata', {}).get('spec'))
    explanation = (asset or {}).get('metadata', {}).get('explanation', '')
    linked = None
    if node and node['type'] in ('figure', 'table'):
        if spec and node['type'] == 'figure':spec['title'] = node.get('attrs', {}).get('caption', spec['title'])
        linked = next((n for n in document['content'] if n.get('attrs', {}).get('nodeId') == node.get('attrs', {}).get('explanationNodeId')), None)
        explanation = documents.plain(linked) if linked else ''
    anchor = body.get('anchor_node_id')
    if node and node['type'] not in ('figure', 'table'):
        anchor = node['attrs']['nodeId']
    elif node and not anchor:
        before = document['content'][:document['content'].index(node)]
        anchor = next((n['attrs']['nodeId'] for n in reversed(before) if n['type'] == 'paragraph' and not n.get('attrs', {}).get('describesFigureId')), None)
    passages = []
    if node:
        text = documents.plain(node)
        if len(text) > 12000:
            raise HTTPException(422, '目标内容过长，请选择更具体的范围')
        passages.append({'role': 'target', 'text': text, 'node_id': node['attrs']['nodeId'], 'hash': generation.digest(node)})
        index = document['content'].index(node)
        for role, rows in [('before', list(reversed(document['content'][:index]))), ('after', document['content'][index+1:])]:
            neighbor = next((n for n in rows if n['type'] == 'paragraph' and not n.get('attrs', {}).get('describesFigureId')), None)
            if neighbor:
                passages.append({'role': role, 'text': documents.plain(neighbor)[:1500],
                                 'node_id': neighbor['attrs']['nodeId'], 'hash': generation.digest(neighbor)})
        if linked:
            passages.append({'role': 'explanation', 'text': explanation[:6000],
                             'node_id': linked['attrs']['nodeId'], 'hash': generation.digest(linked)})
    return {'asset': asset, 'spec': spec, 'node_type': node['type'] if node else None,
            'explanation': explanation,
            'source_context': source_context(pid, {'revision_ids': [rev['id']] if rev else []}),
            'scope': {'section_id': body.get('section_id'), 'node_id': node.get('attrs', {}).get('nodeId') if node else None,
                      'node_type': node['type'] if node else None,
                      'revision_id': rev['id'] if rev else None, 'node_hash': generation.digest(node) if node else None,
                      'anchor_node_id': anchor, 'passages': passages,
                      'source_artifact_id': aid, 'source_asset_version_id': (asset or {}).get('asset_version_id')}}


def assert_scope(pid, scope):
    if scope.get('section_id'):
        now = context(pid, {'section_id': scope['section_id'], 'node_id': scope.get('node_id')})['scope']
        if now['node_hash'] != scope.get('node_hash') or now['passages'] != scope.get('passages') or now['anchor_node_id'] != scope.get('anchor_node_id'):
            raise HTTPException(409, '目标段落、图表或作为依据的邻段已变化，请重新预览')
    if scope.get('source_artifact_id'):
        generation.describe(pid, scope['source_artifact_id'], scope['source_asset_version_id'])


def same_scope(first, second):
    return isinstance(first, dict) and isinstance(second, dict) and {k:v for k,v in first.items() if k != 'revision_id'} == {k:v for k,v in second.items() if k != 'revision_id'}


def _candidate(pid, body, scope):
    aid = body.get('candidate_artifact_id')
    if not aid:
        return None
    if not body.get('candidate_asset_version_id'):
        raise HTTPException(422, '缺少连续修改的固定候选版本')
    asset = generation.describe(pid, aid, body['candidate_asset_version_id'])
    if not same_scope(asset['metadata'].get('visual_scope'), scope):
        raise HTTPException(409, '连续修改的候选与当前内容位置不一致，请重新选择')
    return asset


def assert_inputs(pid, payload):
    assert_scope(pid, payload['visual_scope'])
    from .visual_quality import assert_target
    assert_target(pid,payload)
    if payload.get('source_artifact_id'):
        generation.describe(pid, payload['source_artifact_id'], payload.get('reference_asset_version_id'))
        from .paper_visuals import check_context
        check_context(pid, payload['source_context'])


def prepare(pid, body):
    from .paper_visuals import KINDS, validate_spec, _text
    value = context(pid, body)
    scope, source_spec = value['scope'], value['spec']
    candidate = _candidate(pid, body, scope)
    reference = candidate or value['asset']
    if candidate:
        source_spec = candidate['metadata'].get('spec')
    method = body.get('method', 'auto')
    if method not in ('auto', 'structured', 'image'):
        raise HTTPException(422, '图表生成方式无效')
    kind = 'three_line_table' if value['node_type'] == 'table' else body.get('kind') or (source_spec or {}).get('kind') or 'flowchart'
    if kind not in KINDS:
        raise HTTPException(422, '图表类型无效')
    if kind == 'three_line_table':
        method = 'structured'
    elif method == 'auto':
        from .image_generation import config
        method = 'image' if reference and reference['representation'] == 'raster' or config()['default_method']=='chatgpt' else 'structured'
    if reference and reference['representation'] == 'raster' and method != 'image':
        raise HTTPException(422, '当前图片没有可编辑结构，请选择图片生成或修改')
    if source_spec and kind != source_spec['kind']:
        raise HTTPException(422, '连续修改须保留原图表类型')
    spec = body.get('current_spec', source_spec)
    if spec and method != 'image':
        spec = validate_spec(spec)
    title = _text(body.get('title') or (source_spec or {}).get('title') or KINDS[kind], '图表标题', 100)
    payload = {'kind': kind, 'title': title, 'instruction': _text(body.get('instruction', ''), '绘图要求', 4000),
               'section_id': body.get('section_id'), 'source_context': value['source_context'],
               'current_spec': spec, 'source_artifact_id': (reference or {}).get('id'),
               'reference_asset_version_id': (reference or {}).get('asset_version_id'),
               'anchor_node_id': scope.get('anchor_node_id'), 'visual_scope': scope,
               'figure_purpose': (reference or {}).get('metadata', {}).get('figure_purpose', 'design_schematic'),
               'related_section_ids': [body['section_id']] if body.get('section_id') else [],
               'explanation': _text(body.get('explanation', value['explanation']), '图后说明', 6000, True),
               'allow_data_changes': body.get('allow_data_changes') is True,
               'original_table_spec': source_spec if kind == 'three_line_table' else None,
               'method': method}
    if method == 'image':
        from .image_generation import _prepare, config
        image_payload = _prepare(pid, {**payload, 'current_spec': None if reference and generation.is_raster(reference['metadata']) else spec})
        payload.update(image_payload)
        payload['image_config_hash'] = generation.digest(config())
        if body.get('method')=='image':payload['image_policy']['fallback_method']='none'
    else:
        from .paper_visuals import check_context, source_context
        payload['source_context'] = source_context(pid, {**value['source_context'], 'source_artifact_id': (reference or {}).get('id'),
                                                      'source_asset_version_id': (reference or {}).get('asset_version_id')})
        check_context(pid, payload['source_context'])
        from .figure_standards import PROTECTED
        if payload['figure_purpose'] in PROTECTED:
            raise HTTPException(422, '真实结果与截图请使用原始数据或实际产物，不用设计示意图替代')
    from .visual_quality import prompt_check,require_prompt,review_available,target_context
    payload['target_context']=target_context(pid,payload)
    before=prompt_check(payload,payload.get('prepared_prompt') or generation.db.dumps(payload),
        [p.get('text','') for p in scope.get('passages',[])])
    require_prompt(before)
    payload['prompt_checks']=before
    payload['quality_review_enabled']=review_available(method=='image' or kind!='three_line_table')
    payload['request_hash'] = generation.digest({k: v for k, v in body.items() if k not in ('request_id', 'brief_hash')})
    return {'brief_hash': generation.digest(payload), 'payload': payload,
            'method': method, 'kind': kind, 'title': title, 'scope': scope,
            'calls': 1+int(payload['quality_review_enabled']), 'max_image_attempts':5 if method=='image' else 0, 'paid_request': False, 'prompt_checks':before,
            'summary': 'ChatGPT 优先生图：成功即停止；最多5次明确失败后才启用已设置的结构绘图回退，每次按预算检查；结果未知时暂停' if method == 'image' else '文字模型生成结构：1次文字请求；本机渲染不增加模型调用',
            'review_summary':'生成后独立审查：1次模型请求，计入原任务预算' if payload['quality_review_enabled'] else '生成后执行本地检查；视觉或来源语义仍需核对',
            'source_asset': value['asset'], 'spec': source_spec}


def _check_numbers(old, new):
    if not old:
        return
    number = re.compile(r'[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?%?')
    def cells(spec):
        return {(r, c): number.findall(str(cell)) for r, row in enumerate([spec['headers'], *spec['rows'], [spec.get('note', '')]]) for c, cell in enumerate(row) if number.search(str(cell))}
    if cells(old) != cells(new):
        raise HTTPException(422, 'AI 修改改变了原表数值或其位置。请保留原始数据，或明确启用允许调整数据后重新提交')


def execute(task):
    payload = db.loads(task['payload'], {})
    pid = task['project_id']
    assert_inputs(pid, payload)
    if payload['method'] == 'image':
        from .image_generation import config
        if generation.digest(config()) != payload['image_config_hash']:
            raise HTTPException(409, '生图服务配置已变化，请重新预览')
        result = generation.image(task)
    else:
        result = generation.plan(task)
        if payload['kind'] == 'three_line_table' and not payload.get('allow_data_changes'):
            original=payload.get('original_table_spec')
            if original and result.get('table_note_policy'):
                from .table_note_policy import normalize
                original,_=normalize(original,result['table_note_policy'])
            _check_numbers(original, result['spec'])
        # Keep the model result even when a concurrent source edit makes it stale.
        stale = False
        try:
            assert_inputs(pid, payload)
        except HTTPException:
            stale = True
        result['asset'] = generation.create(pid, {'spec': result['spec'], 'source_context': payload['source_context'],
            'parent_artifact_id': payload.get('source_artifact_id'), 'explanation': payload.get('explanation', ''),
            'parent_asset_version_id': payload.get('reference_asset_version_id'),
            'figure_purpose': payload['figure_purpose'], 'related_section_ids': payload['related_section_ids'],
            'request_id': 'visual_'+task['id'], 'visual_scope': payload['visual_scope'],
            'prompt_checks':result['prompt_checks'],'target_context':payload.get('target_context'),
            'generation_quality': {'grounding': result['grounding'], 'table_data_checks':result.get('table_data_checks'), 'missing_materials': result['missing_materials'], 'source_changed': stale, 'table_note_policy':result.get('table_note_policy')}})
    if payload['method']!='image':
        from .visual_quality import review_candidate
        result['asset']=review_candidate(task,result['asset'],payload)
    result['visual_checks']=result['asset']['metadata'].get('visual_checks')
    result.update(schema_version='visual.result.v1', visual_scope=payload['visual_scope'])
    return result


@router.post(PREFIX + '/context')
def read_context(pid: str, body: dict):
    value = context(pid, body)
    if body.get('resume_scope') is not None and not same_scope(body['resume_scope'], value['scope']):
        raise HTTPException(409, '草稿对应的原段落或图表已变化，请重新选择当前内容')
    candidate = _candidate(pid, body, value['scope'])
    if candidate:
        value['candidate'] = {'asset': candidate, 'visual_scope': candidate['metadata']['visual_scope'],
                              'missing_materials': candidate['metadata'].get('generation_quality', {}).get('missing_materials', [])}
    return value


@router.post(PREFIX + '/prepare')
def preview(pid: str, body: dict):
    return prepare(pid, body)


@router.post(PREFIX + '/tasks')
def submit(pid: str, body: dict):
    security.require_project(pid)
    key = body.get('request_id')
    if key is not None and (not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', key)):
        raise HTTPException(422, '生成请求标识无效')
    prior = db.one('SELECT * FROM tasks WHERE project_id=? AND idempotency_key=?', (pid, key)) if key else None
    if prior:
        frozen = db.loads(prior['payload'], {})
        request_hash = generation.digest({k:v for k,v in body.items() if k not in ('request_id', 'brief_hash')})
        if prior['kind'] != 'visual' or frozen.get('request_hash') != request_hash or frozen.get('submission_brief_hash', body.get('brief_hash')) != body.get('brief_hash'):
            raise HTTPException(409, '同一生成请求不能改变内容，请先查看原任务')
        return prior
    prepared = prepare(pid, body)
    if prepared['brief_hash'] != body.get('brief_hash'):
        raise HTTPException(409, '绘图要求或来源已变化，请重新预览')
    if prepared['method'] == 'image':
        from .image_generation import snapshot
        snapshot()
    prepared['payload']['submission_brief_hash'] = prepared['brief_hash']
    return tasks.enqueue(pid, 'visual', prepared['payload'], key)


@router.post(PREFIX + '/render')
def save_local(pid: str, body: dict):
    value = context(pid, body)
    assert_scope(pid, value['scope'])
    candidate = _candidate(pid, body, value['scope'])
    parent = candidate or value['asset']
    body = {**body, 'explanation': body.get('explanation', candidate['metadata'].get('explanation', '') if candidate else value['explanation'])}
    if parent and parent['representation'] == 'raster':
        if 'title' not in body and value['spec'] and not candidate:
            body['title'] = value['spec']['title']
        asset = generation.annotate_image(pid, parent, body, value['scope'])
        return {'asset': asset, 'visual_scope': value['scope'], 'paid_request': False}
    from .paper_visuals import source_context, validate_spec
    spec = validate_spec(body.get('current_spec'))
    if value['spec'] and spec['kind'] != value['spec']['kind']:
        raise HTTPException(422, '修改须保留原图表类型')
    asset = generation.create(pid, {'spec': body.get('current_spec'),
        'source_context': source_context(pid, {**value['source_context'], 'source_artifact_id': (parent or {}).get('id'),
                                              'source_asset_version_id': (parent or {}).get('asset_version_id')}),
        'parent_artifact_id': (parent or {}).get('id'), 'parent_asset_version_id': (parent or {}).get('asset_version_id'), 'visual_scope': value['scope'],
        'figure_purpose': (parent or {}).get('metadata', {}).get('figure_purpose', 'design_schematic'),
        'explanation': body.get('explanation', ''), 'related_section_ids': [body['section_id']] if body.get('section_id') else [],
        'request_id': body.get('request_id')})
    return {'asset': asset, 'visual_scope': value['scope'], 'paid_request': False}


def _update_table(old, new):
    """Reuse unchanged rich cells, preserving citations, marks and node IDs."""
    result = deepcopy(new)
    result['attrs'] = {**old.get('attrs', {}), **new['attrs'], 'nodeId': old['attrs']['nodeId']}
    for ri, row in enumerate(old.get('content', [])):
        for ci, cell in enumerate(row.get('content', [])):
            if ri >= len(result['content']) or ci >= len(result['content'][ri].get('content', [])):
                if any(n['type'] in ('citation', 'formula', 'inlineFormula', 'footnote', 'crossReference') for n in documents.nodes(cell)):
                    raise HTTPException(422, '删除行列会丢失引用或公式，请在正文中直接编辑')
    for ri, row in enumerate(result['content']):
        previous = old.get('content', [])
        for ci, cell in enumerate(row.get('content', [])):
            if ri < len(previous) and ci < len(previous[ri].get('content', [])):
                prior = previous[ri]['content'][ci]
                if documents.plain(prior) == documents.plain(cell):
                    row['content'][ci] = deepcopy(prior)
                elif any(n['type'] in ('citation', 'formula', 'inlineFormula', 'footnote', 'crossReference') for n in documents.nodes(prior)):
                    raise HTTPException(422, '修改涉及带引用或公式的单元格，请在正文中直接编辑以保留结构')
    return result


@router.post(PREFIX + '/apply')
@db.atomic
def apply(pid: str, body: dict):
    security.require_project(pid)
    key = body.get('request_id')
    if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', key):
        raise HTTPException(422, '请提供本次采用的请求标识')
    receipt_id = 'visual_apply_'+generation.digest([pid, key])
    prior = db.one('SELECT * FROM project_revisions WHERE id=? AND project_id=?', (receipt_id, pid))
    fingerprint = generation.digest(body)
    if prior:
        receipt = db.loads(prior['content'], {})
        if receipt['input_hash'] != fingerprint:
            raise HTTPException(409, '同一采用请求不能改变内容')
        return receipt['result']
    scope = body.get('visual_scope')
    if not isinstance(scope, dict):
        raise HTTPException(422, '缺少原位置快照')
    assert_scope(pid, scope)
    sec = security.require_section(scope.get('section_id'))
    if sec['project_id'] != pid:
        raise HTTPException(404, '目标章节不属于当前项目')
    current = documents.current(sec)
    if not current or current['id'] != body.get('base_revision_id'):
        raise HTTPException(409, '正文已变化，请先保存并重新核对')
    asset = generation.describe(pid, body.get('artifact_id'))
    if asset['metadata'].get('visual_scope') != scope:
        raise HTTPException(409, '图表候选与原位置快照不一致，请重新预览')
    if asset['asset_version_id'] != body.get('asset_version_id'):
        raise HTTPException(409, '图表版本已变化，请重新核对')
    if body.get('confirmed') is not True:
        raise HTTPException(422, '请核对当前图表及其目标位置后采用')
    from .visual_quality import assert_adoptable
    assert_adoptable(asset['metadata'],asset['sha256'])
    from .visual_quality import assert_target
    if asset['metadata'].get('visual_target'):
        assert_target(pid,{'visual_scope':scope,'target_context':asset['metadata']['visual_target']})
    quality = asset['metadata'].get('generation_quality', {})
    if quality.get('source_changed') or asset['metadata'].get('alignment_status') == 'source_changed':
        raise HTTPException(409, '生成期间依据发生变化，请根据当前内容重新生成')
    document = db.loads(current['document'], {})
    index = next((i for i, n in enumerate(document['content']) if n.get('attrs', {}).get('nodeId') == scope['node_id']), None)
    if index is None:
        raise HTTPException(409, '目标对象已删除')
    old = document['content'][index]
    if asset['representation'] == 'raster':
        from .image_briefs import review
        review(pid, asset['id'], {'confirmed': True, 'note': body.get('review_note', ''),
            'section_id': sec['id'], 'anchor_node_id': scope.get('anchor_node_id'), 'revision_id': current['id']})
    if not asset.get('node'):
        raise HTTPException(422, '该产物不能作为论文图表插入')
    new = deepcopy(asset['node'])
    if old['type'] in ('figure', 'table'):
        if old['type'] != new['type']:
            raise HTTPException(422, '不能将原生表格替换为图片，或将图片替换为表格')
        new['attrs'] = {**old.get('attrs', {}), **new['attrs'], 'nodeId': old['attrs']['nodeId']}
        new['attrs'].pop('svgSha256', None)
        if new['type'] == 'figure' and asset['metadata'].get('svg_sha256'):
            new['attrs']['svgSha256'] = asset['metadata']['svg_sha256']
        if old['type'] == 'table':
            new = _update_table(old, new)
        document['content'][index] = new
        explanation_id = old.get('attrs', {}).get('explanationNodeId')
        explanation = asset['metadata'].get('explanation', '')
        paragraph = next((n for n in document['content'] if explanation_id and n.get('attrs', {}).get('nodeId') == explanation_id), None)
        new['attrs'].pop('explanationNodeId', None)
        if paragraph and explanation:
            new['attrs']['explanationNodeId'] = explanation_id
            if documents.plain(paragraph) != explanation:
                paragraph['content'] = [{'type': 'text', 'text': explanation}]
            paragraph['attrs']['describesFigureId'] = new['attrs']['nodeId']
        elif paragraph:
            document['content'].remove(paragraph)
        elif explanation and new['type'] == 'figure':
            paragraph = {'type': 'paragraph', 'attrs': {'nodeId': db.uid(), 'describesFigureId': new['attrs']['nodeId']},
                         'content': [{'type': 'text', 'text': explanation}]}
            new['attrs']['explanationNodeId'] = paragraph['attrs']['nodeId']
            document['content'].insert(index+1, paragraph)
    else:
        if asset['representation'] == 'raster' and scope.get('anchor_node_id') != old['attrs']['nodeId']:
            raise HTTPException(409, '图片必须紧随绑定段落')
        document['content'][index+1:index+1] = deepcopy(asset.get('insert_nodes', [new]))
    revision = documents.save(sec, document, current['id'])
    if scope.get('source_artifact_id'):
        db.execute("UPDATE workspace_intents SET state='consumed',consumed_revision_id=?,updated_at=? WHERE project_id=? AND section_id=? AND artifact_id=? AND asset_version_id=? AND state='pending'",
            (revision['id'], db.now(), pid, sec['id'], scope['source_artifact_id'], scope['source_asset_version_id']))
    result = {'revision': revision, 'artifact_id': asset['id'], 'asset_version_id': asset['asset_version_id'],
              'node_id': new['attrs']['nodeId'], 'replaced': old['type'] in ('figure', 'table')}
    db.execute('INSERT INTO project_revisions VALUES(?,?,?,?,?)', (receipt_id, pid, 'embedded_visual_apply',
        db.dumps({'input_hash': fingerprint, 'result': result}), db.now()))
    return result
