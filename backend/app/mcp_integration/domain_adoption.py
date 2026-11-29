"""Typed candidate adoption into owning domains; no generic-note substitution."""
from .. import db, security, resource_refs
from .contracts import fail, digest, canonical

TARGETS = {'M04': ['parse_candidate'], 'M06': ['rule_candidates'], 'M15': ['terminology'],
           'M17': ['graph_candidates'], 'M18': ['wiki_candidate'], 'M23': ['manuscript_candidate'],
           'M25': ['annotations'], 'M26': ['external_memory'], 'M27': ['skill'],
           'M38': ['statistics_recipe'], 'M39': ['mentor_tasks'], 'M48': ['mentor_tasks']}
KINDS = {k for targets in TARGETS.values() for k in targets}


def payload(call, kind):
    result = call['result']; data = result.get('domain_data', result.get('structured_data'))
    if result.get('demo') or isinstance(data, dict) and data.get('demo'): fail('DEMO_ADOPTION_DENIED', 'Demo不能作为真实领域产物采用', 403)
    if not isinstance(data, dict): fail('DOMAIN_RESULT_INVALID', '专属采用需要结构化领域结果')
    if kind not in result.get('adoption_targets', []): fail('DOMAIN_IMPORT_DENIED', '当前结果未声明该领域采用目标')
    args = call['request']['arguments']
    if kind == 'rule_candidates': value = data.get('rule_candidates')
    elif kind == 'statistics_recipe': value = data.get('recipe')
    elif kind == 'manuscript_candidate': value = data.get('proposal')
    elif kind == 'skill': value = {'guidance': data.get('guidance'), 'resources': data.get('resources', []), 'content_hash': data.get('content_hash')}
    elif kind == 'external_memory': value = data.get('episodes', []) + data.get('decisions', [])
    elif kind == 'mentor_tasks': value = data.get('comments', data.get('tasks'))
    elif kind == 'terminology': value = data.get('entries')
    elif kind == 'graph_candidates': value = data.get('entities')
    elif kind == 'wiki_candidate': value = data.get('pages')
    elif kind == 'annotations': value = data.get('annotations')
    elif kind == 'parse_candidate':
        from ..parsing_service import normalize_blocks
        value = {'file_ref': args.get('file_ref'), 'blocks': normalize_blocks({'pages': data.get('pages', [])})}
    else: fail('UNSUPPORTED_IMPORT', '未知专属采用类型')
    if value is None or value == []: fail('NO_DOMAIN_CANDIDATES', '本次实际结果没有此类候选', 409)
    if kind == 'skill':
        if not isinstance(value['guidance'], str) or not value['guidance'].strip() or len(value['guidance'].encode()) > 32000: fail('SKILL_INVALID', '技能说明为空或过长')
        if value['content_hash'] != security.put_blob(value['guidance'].encode()): fail('CONTENT_HASH_MISMATCH', '技能说明哈希不匹配')
        from pathlib import PurePosixPath
        seen = set(); total = 0
        if not isinstance(value['resources'], list) or len(value['resources']) > 30: fail('SKILL_INVALID', '技能资源最多30项')
        for resource in value['resources']:
            path = resource.get('path', ''); text = resource.get('text')
            if not isinstance(path, str) or not path or PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts or '\\' in path or ':' in path or path in seen:
                fail('SKILL_RESOURCE_INVALID', '技能资源需要唯一的工程内相对路径')
            if not isinstance(text, str): fail('SKILL_RESOURCE_INVALID', '技能资源必须携带实际文本，只有名称或远端地址不能采用')
            raw = text.encode(); total += len(raw)
            if len(raw) > 64000 or total > 256000: fail('SKILL_RESOURCE_LIMIT', '技能单资源64KiB、总计256KiB')
            if resource.get('hash') != security.put_blob(raw): fail('CONTENT_HASH_MISMATCH', '技能资源哈希不匹配')
            seen.add(path)
    if kind == 'statistics_recipe':
        if not isinstance(value, dict) or not isinstance(value.get('file_ref'), dict): fail('DATA_REFERENCE_REQUIRED', '统计配方必须绑定真实数据文件版本')
        resource_refs.validate(call['project_id'], [value['file_ref']], remote=True)
    if kind == 'manuscript_candidate':
        from ..assistant_context import section, proposed_document
        _, _, document, _, permission = section(call['project_id'], value.get('section_id'), value.get('base_revision_id'))
        proposed_document(document, value.get('operations'))
        if value.get('permission_stamp') and value['permission_stamp'] != permission: fail('REVISION_CONFLICT', '候选来源许可已变化', 409)
    if len(canonical(value).encode()) > 2000000: fail('CANDIDATE_TOO_LARGE', '领域候选过大')
    return value


def adopt(pid, call, kind):
    value = payload(call, kind); now = db.now()
    prior = db.one('SELECT * FROM mcp_domain_candidates WHERE call_id=? AND kind=?', (call['id'], kind))
    if prior and prior['state'] == 'adopted': return db.loads(prior['receipt_json'])['objects']
    identity = prior['id'] if prior else db.uid()
    if not prior: db.execute('INSERT INTO mcp_domain_candidates VALUES(?,?,?,?,?,?,?,?,?)', (identity, pid, call['id'], kind, security.put_blob(canonical(value).encode()), 'pending', '{}', now, now))
    refs = call['result'].get('source_refs', []); objects = []
    from .. import research_records as records
    provenance = {'mcp_call_id': call['id'], 'candidate_id': identity, 'classification': 'external_unverified', 'human_verified': False}
    if kind == 'rule_candidates':
        # Materialize the reviewed statements as a rules source as well as keep
        # the immutable provider response, so rule adjudication has a real locator.
        from ..parsers import register_file, parse_file
        statements = '\n\n'.join(item.get('statement', item.get('text', '')) for item in value[:200])
        original, _ = register_file(pid, 'MCP规则候选-' + identity + '.txt', statements.encode(), 'rules')
        parse_file(original['id'])
        sources = db.rows('SELECT id,text FROM sources WHERE file_id=?', (original['id'],))
        for item in value[:200]:
            text = item.get('statement', item.get('text', ''))
            if not isinstance(text, str) or not 1 <= len(text) <= 12000: fail('RULE_CANDIDATE_INVALID', '规则候选须有明确陈述')
            source_id = item.get('source_id') or next((source['id'] for source in sources if text in source['text']), None)
            if source_id: resource_refs.validate(pid, [resource_refs.make(pid, 'source', source_id)], remote=True)
            from ..rule_engine import infer,DEFAULT_OPERATIONS
            inferred = infer(text, item.get('scope', 'global')); rid = db.uid()
            db.execute('INSERT INTO rules(id,project_id,source_id,category,scope,statement,modality,state,checker,rule_key,value,decision_note,created_at,operations) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (rid, pid, source_id, 'content', inferred['scope'], text, 'pending', 'candidate', inferred['checker'], inferred['rule_key'], db.dumps(inferred['value']), 'MCP候选，仍需原出处复核及规则裁决', now,db.dumps(DEFAULT_OPERATIONS)))
            objects.append({'type': 'rule_candidate', 'id': rid, 'project_id': pid, 'version': digest([rid, text]), 'published': False})
    elif kind == 'statistics_recipe':
        from .free_compute import execute
        recipe = value
        result = execute(pid, 'M38', {'data_snapshot_ref': recipe['file_ref'], 'method': recipe['operation'], 'columns': recipe['columns'], 'missing_strategy': recipe['missing_strategy']}, {})
        row = records.save(pid, 'search', {'title': '可复算统计配方', 'items': [], 'recipe': recipe, 'recomputed_result': result['result'], 'verification': result['verification'], 'source_refs': [recipe['file_ref']], **provenance})
        objects.append(resource_refs.make(pid, 'search', row['id']))
    elif kind == 'manuscript_candidate':
        from ..assistant_context import section, proposed_document
        _, current, document, _, permission = section(pid, value['section_id'], value.get('base_revision_id'))
        proposed_document(document, value['operations'])
        row = records.save(pid, 'proposal', {'operations': value['operations'], 'base_revision_id': current['id'], 'permission_stamp': permission, 'source_refs': refs, **provenance}, owner=value['section_id'])
        objects.append(resource_refs.make(pid, 'proposal', row['id']))
    elif kind == 'external_memory':
        from ..project_memory import save_memory
        for item in value[:50]:
            data = item.get('data', item); text = data.get('text')
            if not isinstance(text, str) or not text.strip(): fail('MEMORY_CANDIDATE_INVALID', '记忆候选需要明确文本')
            row = save_memory(pid, {'kind': 'working_hypothesis', 'subject': data.get('subject', data.get('title', '外部记忆'))[:200], 'text': text[:6000], 'source_refs': refs})
            stored = {**row['data'], 'mcp_provenance': provenance}
            db.execute('UPDATE studio_records SET data=? WHERE id=?', (db.dumps(stored), row['id']))
            objects.append(resource_refs.make(pid, 'note', row['id']))
    elif kind == 'skill':
        # The adopted skill is loaded by skill_runtime; it grants no new tools.
        objects.append({'type': 'mcp_skill', 'id': 'mcp-' + identity, 'project_id': pid, 'version': value['content_hash'], 'grants_tools': False})
    elif kind == 'mentor_tasks':
        for item in value[:100]:
            text = item.get('comment', item.get('text', '')); sid = item.get('section_id')
            if not isinstance(text, str) or not text.strip() or len(text) > 20000: fail('COMMENT_INVALID', '意见需要明确内容')
            if sid and security.require_section(sid)['project_id'] != pid: fail('SOURCE_PROJECT_MISMATCH', '意见章节不属于项目', 403)
            rid = db.uid(); db.execute('INSERT INTO mentor_tasks VALUES(?,?,?,?,?,?,?)', (rid, pid, sid, text, 'open', '', now))
            objects.append({'type': 'mentor_task', 'id': rid, 'project_id': pid, 'version': digest([rid, text]), 'anchor_status': 'bound' if sid else 'unbound'})
    elif kind == 'terminology':
        for item in value[:100]:
            zh, en = item.get('zh'), item.get('en')
            if not isinstance(zh, str) or not zh.strip() or not isinstance(en, str): fail('TERM_INVALID', '术语须有zh/en明确字段')
            old = db.one('SELECT * FROM terms WHERE project_id=? AND zh=?', (pid, zh))
            if old and old['en'] != en: fail('TERM_CONFLICT', '作者术语已存在不同译法，请在术语页裁决', 409)
            if not old: db.execute('INSERT INTO terms VALUES(?,?,?,?)', (db.uid(), pid, zh, en))
            objects.append({'type': 'term', 'id': zh, 'project_id': pid, 'version': digest([zh, en])})
    elif kind == 'parse_candidate':
        from ..parsing_service import save_result, adopt as adopt_parse
        from .free_sources import original
        row, _ = original(pid, value['file_ref'])
        parse = save_result({'project_id': pid, 'id': call['task_id']}, row, 'mcp:' + call['id'], {'blocks': value['blocks']}, None)
        receipt = adopt_parse(pid, parse['id'], parse['revision'])
        objects.append({'type': 'parse_result', 'id': parse['id'], 'project_id': pid, 'version': str(parse['revision']), 'parse_id': receipt['parse_id']})
    elif kind == 'annotations':
        from ..reading_service import annotate
        for item in value[:100]:
            data = item.get('data', item)
            # The owning service validates parse, unit, hash and exact range.
            fid = item.get('owner_id') or data.get('file_id')
            if not fid: fail('FILE_REFERENCE_REQUIRED', '批注候选必须标明所属文件')
            resource_refs.validate(pid, [resource_refs.make(pid, 'file', fid)], remote=True)
            row = annotate(pid, fid, data)
            objects.append(resource_refs.make(pid, 'annotation', row['id']))
    elif kind == 'graph_candidates':
        from ..knowledge_graph import entity
        for item in value[:100]:
            row = entity(pid, {'name': item.get('name'), 'kind': item.get('kind', 'concept'), 'description': item.get('description', ''), 'sources': refs, 'method': 'candidate'})
            objects.append(resource_refs.make(pid, 'entity', row['id']))
    elif kind == 'wiki_candidate':
        from .. import knowledge_wiki as wiki
        for index, item in enumerate(value[:20]):
            title = item.get('title', 'MCP知识页面'); text = item.get('text') or db.dumps(item.get('blocks', item))
            page = wiki.create_page(pid, {'title': title, 'slug': 'mcp-' + identity + '-' + str(index), 'kind': 'topic'})
            result = wiki.revise(pid, page['id'], {'base_version_id': None, 'blocks': [{'kind': 'note', 'text': text[:30000], 'sources': refs}]}, author='import')
            objects.append(resource_refs.make(pid, 'wiki_version', result['version']['id']))
    db.execute("UPDATE mcp_domain_candidates SET state='adopted',receipt_json=?,updated_at=? WHERE id=?", (canonical({'objects': objects}), db.now(), identity))
    return objects


def skills(pid):
    entries = []
    for row in db.rows("SELECT * FROM mcp_domain_candidates WHERE project_id=? AND kind='skill' AND state='adopted'", (pid,)):
        from .executor import authorized_result
        authorized_result(pid, row['call_id'])
        value = db.loads(security.safe_object(row['payload_blob']).read_text(encoding='utf-8'))
        blob = security.put_blob(value['guidance'].encode())
        resources = [{'path': r['path'], 'hash': r['hash'], 'blob': security.put_blob(r['text'].encode())} for r in value.get('resources', [])]
        entries.append({'id': 'mcp-' + row['id'], 'description': '显式采用的MCP工作流指导', 'version': digest([value['content_hash'], resources]), 'instructions_hash': blob,
            'instructions_blob': blob, 'resources': resources, 'allowed_tools': [], 'operations': [], 'contracts': [], 'validators': {}, 'standards': [], 'resource_operations': {}, 'automatic': False})
    return entries
