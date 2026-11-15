"""Explicit domain import plans. Remote verification claims cannot elevate evidence."""
from .. import db, security, resource_refs
from .business_catalog import BUSINESS
from .contracts import fail, digest


def collect_refs(pid, value):
    found = {}
    def visit(item):
        if isinstance(item, dict):
            if {'type', 'id', 'version'}.issubset(item):
                if item.get('project_id', pid) != pid: fail('SOURCE_PROJECT_MISMATCH', '来源引用不属于当前项目', 403)
                ref = {**item, 'project_id': pid}
                resource_refs.validate(pid, [ref], remote=True)
                found[digest(ref)] = ref
            for child in item.values(): visit(child)
        elif isinstance(item, list):
            for child in item: visit(child)
        elif isinstance(item, str) and item[:1] in ('{', '['):
            # Builtin resources carry their JSON payload inside TextResourceContents.
            # The caller applies this extractor only to our trusted backend service.
            import json
            try: parsed = json.loads(item)
            except (ValueError, TypeError): return
            visit(parsed)
    visit(value)
    return list(found.values())


def status(pid):
    from .registry import binding
    security.require_project(pid)
    linked = {}
    for row in db.rows('SELECT id FROM mcp_bindings WHERE project_id=? AND enabled=1', (pid,)):
        value = binding(pid, row['id'])
        for identity in value['policy']['business_operations']: linked.setdefault(identity, []).append(value['id'])
    from .adapters import get
    return [{**definition, **get(identity), 'configured_binding_ids': linked.get(identity, []),
             'status': 'configured_not_accepted' if linked.get(identity) else 'requires_provider_or_adapter',
             'accepted': False} for identity, definition in BUSINESS.items()]


def preview(pid, call_id, kind, item_index=0):
    from .executor import authorized_result
    call = authorized_result(pid, call_id)
    from .jobs import domain_call
    call = domain_call(pid, call)
    if call['state'] != 'completed' or call['outcome'] not in ('succeeded', 'empty'): fail('RESULT_NOT_READY', '调用没有可导入的成功结果', 409)
    from .domain_adoption import KINDS, payload
    if kind not in ('note', 'references', 'file', 'asset') and kind not in KINDS: fail('UNSUPPORTED_IMPORT', '请选择明确的领域采用合同')
    result = call['result']
    from .adapters import import_data
    data = import_data(result, kind, item_index)
    candidate = payload(call, kind) if kind in KINDS else None
    if result.get('demo') and kind != 'note': fail('DEMO_ADOPTION_DENIED', 'Demo只可保存演示笔记', 403)
    if kind == 'references':
        if not isinstance(data, dict) or not isinstance(data.get('items'), list): fail('RESULT_INVALID', '书目导入要求结构化items数组')
        if len(data['items']) > 100: fail('RESULT_TOO_LARGE', '一次最多导入100条书目')
        for item in data['items']:
            if not isinstance(item, dict) or not isinstance(item.get('title'), str) or not item['title'].strip(): fail('RESULT_INVALID', '每条书目须有明确标题')
    elif kind in ('file', 'asset'):
        if not isinstance(data, dict) or not isinstance(data.get('blob_sha256'), str) or not isinstance(data.get('name'), str):
            fail('RESULT_INVALID', '资料或资产导入须有已归档内容哈希与名称')
        hashes = {item.get('blob_sha256') for item in result.get('content', [])}
        if data['blob_sha256'] not in hashes: fail('RESULT_INVALID', '不能导入本次返回内容之外的对象')
        if kind == 'asset':
            raw = security.safe_object(data['blob_sha256']).read_bytes()
            mime = str(data.get('mime_type') or '').split(';',1)[0].strip().lower()
            name = str(data.get('name') or '').lower()
            head = raw[:4096].lstrip(b'\xef\xbb\xbf\x00\t\r\n ')
            if mime == 'image/svg+xml' or name.endswith('.svg') or b'<svg' in head[:2048].lower():
                fail('UNSUPPORTED_ASSET_FORMAT', '当前不支持将外部SVG作为图片采用；请先转换为PNG或JPEG后重新预览', 415)
            if result.get('business_id') == 'M30':
                from ..image_generation import _decode
                import base64
                try: _decode({'data':[{'b64_json':base64.b64encode(raw).decode('ascii')}]})
                except (ValueError, OSError) as error: fail('INVALID_IMAGE_ASSET', '外部图片无法安全解码：'+str(error)[:160], 415)
    return {'preview_id': digest([call_id, call['result_id'], result.get('final_job_receipt'), kind, item_index]), 'call_id': call_id, 'result_id': call['result_id'], 'kind': kind, 'item_index': item_index,
            'classification': 'demonstration_only' if result.get('demo') else 'external_unverified', 'source_refs': result.get('source_refs', []), 'adopts_manuscript': False,
            **({'candidate': candidate} if candidate is not None else {})}


def import_result(pid, body):
    from . import registry
    from .executor import get
    plan = preview(pid, body['call_id'], body['kind'], body.get('item_index', 0))
    if body.get('preview_id') != plan['preview_id']: fail('REVISION_CONFLICT', '导入预览已变化', 409)
    from .jobs import domain_call
    call = domain_call(pid, get(pid, body['call_id'])); result = call['result']
    from .adapters import import_data
    data = import_data(result, body['kind'], body.get('item_index', 0))
    with db.transaction():
        from .executor import authorized_result
        authorized_result(pid, call['id'])
        saved = registry.owned('mcp_results', pid, call['result_id'])
        existing = db.loads(saved['domain_json'], {})
        if existing.get(plan['preview_id']): return existing[plan['preview_id']]
        objects = []
        provenance = {'mcp_call_id': call['id'], 'provider': result['provider'], 'retrieved_at': result['retrieved_at'], 'raw_response_hash': saved['content_hash']}
        if result.get('final_job_receipt'): provenance['final_job_receipt'] = result['final_job_receipt']
        from .domain_adoption import KINDS, adopt
        if body['kind'] in KINDS:
            objects = adopt(pid, call, body['kind'])
        elif body['kind'] == 'references':
            from ..reference_service import upsert_external
            for item in data['items']:
                clean = {k: v for k, v in item.items() if k not in ('verified', 'verification', 'human_confirmed', 'source_refs')}
                clean['_mcp_provenance'] = provenance
                row = upsert_external(pid, clean, provider='mcp:' + result['provider'], external=str(item.get('id') or item.get('doi') or digest(item)))
                objects.append(resource_refs.make(pid, 'reference', row['id']))
        elif body['kind'] == 'file':
            from ..parsers import register_file
            row, _ = register_file(pid, data['name'], security.safe_object(data['blob_sha256']).read_bytes(), 'research')
            objects.append(resource_refs.make(pid, 'file', row['id']))
        elif body['kind'] == 'asset' and result.get('business_id') == 'M30':
            from ..visual_generation import external_image
            asset = external_image(pid, data, provenance, result.get('source_refs', []))
            objects.append(resource_refs.make(pid, 'asset', asset['id']))
        elif body['kind'] == 'asset':
            from ..asset_service import snapshot
            identity = db.uid()
            db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)', (identity, pid, data['name'], 'imported', data['blob_sha256'],
                db.dumps({'mcp_provenance': provenance, 'classification': 'external_unverified', 'source_refs': result.get('source_refs', [])}), db.now()))
            snapshot(pid, identity); objects.append(resource_refs.make(pid, 'asset', identity))
        else:
            from ..research_records import save
            text = '\n'.join(item.get('data', {}).get('text', '') for item in result['content'] if item['kind'] == 'text')
            if not text and data is not None: text = db.dumps(data)
            row = save(pid, 'note', {'title': 'MCP待核对结果', 'text': text, 'source_refs': result.get('source_refs', []),
                'classification': 'unverified_personal_note', 'mcp_provenance': provenance, 'use_for_writing': False})
            objects.append(resource_refs.make(pid, 'note', row['id']))
        receipt = {**plan, 'objects': objects, 'committed_at': db.now()}
        db.execute('UPDATE mcp_results SET domain_json=? WHERE id=?', (db.dumps({**existing, plan['preview_id']: receipt}), call['result_id']))
        return receipt
