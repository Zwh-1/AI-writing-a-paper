"""Project research workflows using actual records and extractive free fallbacks."""
from .. import db, security, resource_refs
from .contracts import fail, digest


def project_scope(pid, value):
    if value not in ('project', pid): fail('SCOPE_DENIED', '此提供方只读当前项目', 403)


def execute(pid, identity, args, config):
    from .. import knowledge_service, research_records as records
    if identity == 'M08':
        from ..rules import conflicts
        resource_refs.validate(pid, args['source_refs'], remote=True)
        available = conflicts(pid)
        comparisons = [c for c in available if c['key'] in args['conflict_ids'] or c['key'] + ':' + c['scope'] in args['conflict_ids']]
        resolved = {key for c in comparisons for key in (c['key'], c['key'] + ':' + c['scope'])}
        if set(args['conflict_ids']) - resolved: fail('CONFLICT_NOT_FOUND', '部分冲突已消失或不属于本项目，请刷新规则冲突列表', 409)
        source_refs = [r for r in args['source_refs'] if r['type'] == 'source']
        passages = [knowledge_service.read_source(pid, r['id'], remote=True) for r in source_refs]
        import difflib
        diffs = []
        for index in range(1, len(passages)):
            left, right = passages[index - 1], passages[index]
            diffs.append({'before_source_ref': source_refs[index - 1], 'after_source_ref': source_refs[index],
                          'diff': '\n'.join(difflib.unified_diff(str(left.get('text', '')).splitlines(), str(right.get('text', '')).splitlines(), lineterm='')),
                          'semantic_equivalence_assessed': False})
        return {'comparisons': comparisons, 'version_diffs': diffs, 'explanations': [{'kind': 'source_comparison', 'passages': passages, 'decision': 'author_review_required'}]}
    if identity == 'M16':
        from ..knowledge_router import query
        scopes = args['namespace_scope']
        if args.get('filters'): fail('FILTER_UNSUPPORTED', '免费联查使用明确命名空间与问题；不忽略未实现的提供方过滤参数', 409)
        if not scopes or len(scopes) > 8: fail('INVALID_RANGE', '联查需要1至8个命名空间')
        hits = []
        for namespace in scopes:
            hits.append({'namespace': namespace, 'result': query(pid, {'query': args['question'], 'namespace': namespace, 'variant': args.get('variant', 'D'), 'limit': args.get('top_k', 6)}, remote=True)})
        return {'hits': hits, 'read_scope': 'returned_previews_only'}
    if identity == 'M19':
        from ..knowledge_service import search
        found = search(pid, args['research_question'], 8, remote=True)
        return {'recommendations': [{'kind': 'extractive_material_plan', 'question': args['research_question'], 'action': 'read_returned_sources_then_refine_question', 'model_generated': False}],
                'material_availability': found if isinstance(found, list) else [found], 'risks': ['检索未命中的材料不能作为已存在依据；本结果不替代学术选题评审']}
    if identity == 'M20':
        questions = args['questions']
        return {'sections': [{'title': q, 'kind': 'body', 'position': i + 1, 'status': 'candidate'} for i, q in enumerate(questions)],
                'task_method_map': [{'question': q, 'steps': ['find_materials', 'read_originals', 'record_evidence', 'author_draft']} for q in questions],
                'source_refs': args.get('method_refs', []), 'classification': 'deterministic_outline_candidate'}
    if identity == 'M21':
        material = []; unresolved = []
        for gap in args['gap_list'][:20]:
            found = knowledge_service.search(pid, gap, 4, remote=True)
            if found: material.append({'gap': gap, 'hits': found})
            else: unresolved.append(gap)
        return {'materials': material, 'evidence_refs': [], 'unresolved': unresolved, 'read_scope': 'search_previews_not_evidence'}
    if identity == 'M22':
        if args['paper_task_ref'].get('id') and not db.one('SELECT id FROM tasks WHERE id=? AND project_id=?', (args['paper_task_ref']['id'], pid)):
            fail('NOT_FOUND', '论文任务不属于本项目', 404)
        rows = db.rows('SELECT id,title,current_revision_id FROM sections WHERE project_id=? ORDER BY position', (pid,))
        for row in rows:
            if row['current_revision_id']: resource_refs.validate(pid, [resource_refs.make(pid, 'revision', row['current_revision_id'])], remote=True)
        findings = [{'section_id': r['id'], 'kind': 'missing_manuscript'} for r in rows if not r['current_revision_id']]
        return {'sections': rows, 'consistency_findings': findings, 'candidates': [], 'scope': 'actual_revision_inventory_only', 'model_generated': False}
    if identity == 'M23':
        from ..assistant_context import section, proposed_document
        selection = args['selection_ref']; sid = selection.get('section_id')
        row, current, document, _, permission = section(pid, sid, selection.get('base_revision_id'))
        if args['operation'] != 'replace_exact' or not isinstance(selection.get('replacement'), str):
            fail('EXPLICIT_EDIT_REQUIRED', '免费模式接受replace_exact及明确replacement；生成式润写请接本地免费模型', 409)
        operation = {'node_id': selection.get('node_id'), 'before': selection.get('quote'), 'after': selection['replacement']}
        candidate = proposed_document(document, [operation])
        return {'proposal': {'section_id': sid, 'base_revision_id': current['id'] if current else None, 'operations': [operation], 'permission_stamp': permission},
                'diff': [operation], 'validation': {'document_valid': True, 'adopted': False}, 'classification': 'author_supplied_edit_candidate'}
    if identity == 'M24':
        conversation = args['conversation_ref']
        if conversation.get('id'): records.get(pid, conversation['id'], 'conversation')
        rows = knowledge_service.search(pid, args['question'], 5, remote=True)
        return {'answer': '免费取材结果：\n' + db.dumps(rows), 'calls': [{'tool': 'project_material_search', 'query': args['question']}],
                'citations': [], 'messages': [], 'mode': 'extractive', 'model_calls': 0, 'read_scope': 'returned_previews_only'}
    if identity == 'M25':
        project_scope(pid, args['notebook_scope'])
        refs = args.get('annotation_refs', []); resource_refs.validate(pid, refs, remote=True)
        annotations = [records.get(pid, ref['id'], 'annotation') for ref in refs] if refs else records.list_records(pid, 'annotation', limit=100)
        notes = records.list_records(pid, 'note', limit=100)
        visible_notes = []
        for row in notes:
            resource_refs.validate(pid, [resource_refs.make(pid, 'note', row['id'])], remote=True); visible_notes.append(row)
        for row in annotations: resource_refs.validate(pid, [resource_refs.make(pid, 'annotation', row['id'])], remote=True)
        return {'notes': visible_notes, 'annotations': annotations, 'conflicts': [], 'classification': 'unverified_personal_note'}
    if identity == 'M27':
        from .. import skill_runtime
        snap = skill_runtime.snapshot(pid)
        value = skill_runtime.load(snap, args['template_id'])
        resources = [{**item, 'text': skill_runtime.load(snap, args['template_id'], item['path'])['text']} for item in value['resources']]
        return {'guidance': value['text'], 'resources': resources, 'content_hash': value['content_hash'],
                'permissions': {'grants_tools': False, 'requested_tools': value['allowed_tools']}, 'stage': args['stage'], 'classification': 'workflow_guidance'}
    fail('PROVIDER_UNSUPPORTED', '研究业务未注册')
