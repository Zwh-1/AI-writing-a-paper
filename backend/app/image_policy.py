"""Persisted ChatGPT-first image routing; each HTTP attempt keeps its own ledger row."""
from fastapi import HTTPException
from . import db, provider, tasks

FAILURE_LIMIT = 5


def validate_settings(cfg):
    if cfg['default_method'] not in ('chatgpt', 'structured'):
        raise HTTPException(422, '默认图片生成方式无效')
    if cfg['fallback_method'] not in ('structured', 'none'):
        raise HTTPException(422, '图片失败回退方式无效')
    if type(cfg['chatgpt_failure_limit']) is not int or cfg['chatgpt_failure_limit'] != FAILURE_LIMIT:
        raise HTTPException(422, 'ChatGPT 生图必须明确失败5次后才允许回退')


def policy(cfg):
    return {key: cfg[key] for key in ('default_method', 'fallback_method', 'chatgpt_failure_limit')}


def freeze(kind, payload):
    if kind not in ('write', 'write_paper', 'agent_step'):
        return payload
    from .image_generation import config
    from .visual_generation import digest
    cfg = config()
    # Server-owned snapshot. Old queued tasks retain their original behavior.
    return {**payload, 'image_generation_policy': {**policy(cfg), 'config_hash': digest(cfg)}}


def _runs(task, key, brief_hash):
    rows=db.rows("SELECT * FROM generation_runs WHERE task_id=? AND protocol='images' ORDER BY created_at,id",(task['id'],))
    return [row for row in rows if (lambda meta: meta.get('image_route_key')==key or
        not meta.get('image_route_key') and (meta.get('image_brief') or {}).get('hash')==brief_hash)(db.loads(row['manifest'],{}))]


def _receipt(asset, key, failures, fallback):
    from .visual_generation import describe
    with db.transaction():
        meta = db.loads(db.one('SELECT metadata FROM artifacts WHERE id=?', (asset['id'],))['metadata'], {})
        meta['image_routing'] = {'primary': 'chatgpt', 'model': 'gpt-image-2', 'route_key': key,
                             'failure_limit': FAILURE_LIMIT, 'known_failures': failures,
                             'fallback_used': fallback, 'fallback_method': 'structured' if fallback else None}
        db.execute('UPDATE artifacts SET metadata=? WHERE id=?', (db.dumps(meta), asset['id']))
    if asset.get('asset_version_id'):
        return describe(asset['project_id'],asset['id'])
    from .paper_visuals import _asset_result
    return _asset_result({**db.one('SELECT * FROM artifacts WHERE id=?',(asset['id'],)),'metadata':meta})


def _fallback(task, payload, key, failures):
    from . import visual_generation as generation
    from .image_generation import _input_asset
    pid = task['project_id']
    if payload.get('source_artifact_id'):
        original = _input_asset(pid, payload['source_artifact_id'], payload.get('reference_asset_version_id'))
        if generation.is_raster(original['metadata']):
            raise provider.ProviderError('ChatGPT 已明确失败5次；当前图片没有可编辑结构，无法安全回退，请核对接口后重试')
    request_id = 'image_fallback_' + key[:48]
    old = db.one("SELECT id FROM artifacts WHERE project_id=? AND json_extract(metadata,'$.visual_request_id')=?", (pid, request_id))
    if old:
        asset=generation.describe(pid, old['id'])
        return {'asset':asset,'spec':asset['metadata']['spec'],'source_context':payload['source_context'],'image_fallback':True,'reused':True}
    if 'image_source_manifest' in payload:
        tasks._validate_model_source_inputs(pid,payload['image_source_manifest'])
        tasks._validate_model_presend(task,payload['image_source_manifest'])
    tasks.event(task['id'], 'ChatGPT 生图已明确失败5次，按设置切换到结构绘图', 46)
    fallback_payload = {**payload, 'method': 'structured'}
    fallback_task = {**task, 'payload': db.dumps(fallback_payload)}
    result = generation.plan(fallback_task)
    result['asset'] = generation.create(pid, {
        'spec': result['spec'], 'source_context': payload['source_context'],
        'section_id': payload.get('section_id'), 'explanation': payload.get('explanation', ''),
        'parent_artifact_id': payload.get('source_artifact_id'),
        'parent_asset_version_id': payload.get('reference_asset_version_id'),
        'figure_purpose': payload.get('figure_purpose', 'design_schematic'),
        'related_section_ids': payload.get('related_section_ids', []),
        'request_id': request_id,
        **({'visual_scope': payload['visual_scope']} if payload.get('visual_scope') else {}),
        'target_context': payload.get('target_context'), 'prompt_checks': result['prompt_checks'],
        'generation_quality': {'grounding': result['grounding'], 'missing_materials': result['missing_materials']}})
    result['asset'] = _receipt(result['asset'], key, failures, True)
    result['image_fallback'] = True
    return result


def generate(task, once):
    from .image_generation import config, _prepare, snapshot
    from .visual_generation import digest, describe
    payload = db.loads(task['payload'], {})
    if not payload.get('image_brief'):
        payload = _prepare(task['project_id'], payload)
    cfg = config()
    if payload.get('image_config_hash') and payload['image_config_hash'] != digest(cfg):
        raise HTTPException(409, '生图设置已变化，请重新预览后生成')
    # Missing credentials/configuration are not API failures and cannot unlock fallback.
    _,initial_key=snapshot()
    from .summary_billing import key_hash
    credential_hash=key_hash(initial_key)
    frozen = payload.get('image_policy') or policy(cfg)
    key = digest({'task_id': task['id'], 'brief': payload['image_brief']['hash'],
                  'scope': payload.get('visual_scope'), 'target':payload.get('target_context'),
                  'prompt_hash':digest(payload.get('prepared_prompt','')), 'config': digest(cfg)})
    payload = {**payload, 'image_route_key': key}
    routed_task = {**task, 'payload': db.dumps(payload)}
    last = None
    while True:
        runs = _runs(task, key, payload['image_brief']['hash'])
        for run in runs:
            manifest = db.loads(run['manifest'], {})
            if run['status'] in ('pending', 'sent', 'outcome_unknown', 'completed_invalid') or (run['status'] == 'completed' and not manifest.get('artifact_id')):
                raise provider.ProviderError('已有生图请求的结果或费用待核对，暂停自动重试与回退', unknown=True)
            if run['status'] == 'completed' and manifest.get('artifact_id'):
                asset = describe(task['project_id'], manifest['artifact_id'])
                return {'asset': asset, 'spec': asset['metadata']['spec'], 'run_id': run['id'], 'source_context':payload['source_context'], 'reused': True}
        if any(db.loads(row['manifest'],{}).get('credential_hash')!=credential_hash for row in runs):
            raise HTTPException(409,'独立生图密钥已变化，请重新准备新的图片任务')
        current_cfg,current_key=snapshot()
        if digest(current_cfg)!=digest(cfg) or key_hash(current_key)!=credential_hash:
            raise HTTPException(409,'生图设置或密钥已变化，请重新预览后生成')
        if any(row['status']=='rejected' and not db.loads(row['manifest'],{}).get('image_safe_failure') for row in runs):
            raise provider.ProviderError('已有生图请求被拒绝，需要修正要求后重新提交')
        failures = sum(row['status'] in ('rejected', 'failed_before_send') and
                       db.loads(row['manifest'], {}).get('image_safe_failure') is True for row in runs)
        if failures >= FAILURE_LIMIT:
            if frozen['fallback_method'] == 'structured':
                return _fallback(task, payload, key, failures)
            if last:
                raise last
            raise provider.ProviderError('ChatGPT 生图已明确失败5次，设置已禁止其他绘图方式回退')
        tasks.event(task['id'], f'ChatGPT 优先生图：第{failures+1}/5次请求；明确失败{failures}次', 42)
        before = len(runs)
        try:
            result = once(routed_task)
            result['asset'] = _receipt(result['asset'], key, failures, False)
            return result
        except provider.ProviderError as error:
            last = error
            if not provider.safe_fallback_failure(error):
                raise
            after = _runs(task, key, payload['image_brief']['hash'])
            if len(after) <= before or not db.loads(after[-1]['manifest'], {}).get('image_api_attempted'):
                raise
            # Respect provider backoff using the cancellable bounded wait helper.
            from .retry_policy import wait_before_retry
            if failures + 1 < FAILURE_LIMIT:
                def cancellable_wait(delay):
                    state=db.one('SELECT cancel_requested FROM tasks WHERE id=?',(task['id'],))
                    if state and state['cancel_requested']:raise InterruptedError('用户已请求取消')
                    return tasks.STOP.wait(delay)
                wait_before_retry(error, failures, waiter=cancellable_wait)
