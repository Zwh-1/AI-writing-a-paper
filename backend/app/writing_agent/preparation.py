"""Durable initial materials and incremental stage inputs; no model requests."""
from contextlib import contextmanager
from copy import deepcopy
from time import perf_counter

from fastapi import HTTPException
from .. import db, security, knowledge_units
from .common import blob, unblob, digest, fail

VERSION = 'writing.material.preparation.v1'


@db.read_session()
@knowledge_units.cache_reads()
def prepare_catalogue(pid):
    """Warm local document structures once, checkpointing each original."""
    from .. import material_policy
    security.require_project(pid)
    files = db.rows('SELECT * FROM files WHERE project_id=? AND active=1 ORDER BY id', (pid,))
    entries = []
    for original in files:
        intents = [intent for intent in ('research', 'guidance')
                   if material_policy.source_context(original, intent)['allowed_for_intent']]
        if not intents:
            continue
        item = {'file_id': original['id'], 'name': original['name'], 'intents': intents,
                'file_hash': original['sha256'], 'status': 'needs_structure'}
        try:
            if original['status'] != 'ready':
                item['status'] = 'pending_source'
            elif not security.file_allows_remote(original['id'], pid):
                item['status'] = 'access_blocked'
            else:
                head = db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id '
                              'WHERE h.file_id=?', (original['id'],))
                if (not head or not knowledge_units.parse_current(head, original)
                        or original['extension']=='.pptx' and head['engine']!=knowledge_units.structure.ENGINE):
                    knowledge_units.build(pid, original['id'], allow_material=True)
                    head = db.one('SELECT p.* FROM knowledge_parses p JOIN knowledge_heads h ON h.parse_id=p.id '
                                  'WHERE h.file_id=?', (original['id'],))
                item.update(status='ready', parse_id=head['id'], input_hash=head['input_hash'])
        except (HTTPException, OSError, ValueError) as error:
            # A missing source remains an explicit gap; unrelated ready material survives.
            item['error'] = security.redact(error)
        key = 'writing_material_file:' + pid + ':' + original['id']
        if db.setting(key) != item:
            db.set_setting(key, item)
        entries.append(item)
    result = {'version': VERSION, 'project_id': pid, 'files': entries,
              'ready': sum(item['status'] == 'ready' for item in entries),
              'gaps': [item['file_id'] for item in entries if item['status'] != 'ready'],
              'semantic_support': 'not_assessed'}
    key = 'writing_material_catalogue:' + pid
    if db.setting(key) != result:
        db.set_setting(key, result)
    return result


def _key(session_id):
    return 'writing_prepared_context:' + session_id


def save(session, data, manifest, assert_active=None):
    """Publish only after the immutable full input has been saved successfully."""
    record = {'version': VERSION, 'project_id': session['project_id'],
              'session_id': session['id'], 'context_blob': blob({'data': data, 'manifest': manifest})}
    with db.transaction():
        if assert_active:
            assert_active()
        db.set_setting(_key(session['id']), record)


@db.read_session()
def load(session, profile, extra, assert_active):
    from . import context
    from .impact import check_manifest
    record = db.setting(_key(session['id']))
    if (not record or record.get('version') != VERSION
            or record.get('project_id') != session['project_id']
            or record.get('session_id') != session['id']):
        fail('PREPARATION_MISSING', '初始材料检查点缺失，未从头重建或发送模型请求', 409)
    saved = unblob(record['context_blob'])
    data, manifest = deepcopy(saved['data']), deepcopy(saved['manifest'])
    if check_manifest(session['project_id'], manifest):
        fail('INPUT_VERSION_CHANGED', '已准备材料的来源、任务或权限已变化，请核对后继续', 409)
    missing = [identity for identity in dict.fromkeys(extra)
               if identity not in manifest.get('evidence_versions', {})]
    pinned = sorted(set(manifest.get('pinned_evidence_ids', [])) | set(extra))
    if missing or pinned != manifest.get('pinned_evidence_ids', []):
        context.extend_evidence(session['project_id'], data, manifest, extra)
        save(session, data, manifest, assert_active)
    manifest['profile_fingerprint'] = profile['route_fingerprint']
    return data, manifest


@contextmanager
def measure(task, step, name):
    """Record genuine completed local work; an idle timer is never progress."""
    from ..query_observer import observe
    from .coordinator import assert_lease
    started = perf_counter()
    with observe() as queries:
        def record(status):
            result = {'stage': step['stage'], 'operation': name, 'status': status,
                      'duration_ms': round((perf_counter() - started) * 1000, 3),
                      'queries': deepcopy(queries)}
            with db.transaction():
                assert_lease(step['id'], task['attempt'])
                db.execute('INSERT INTO task_events(task_id,event_type,payload,created_at) VALUES(?,?,?,?)',
                           (task['id'], 'local_preparation', db.dumps(result), db.now()))
                if status == 'completed':
                    from ..task_scheduling import semantic
                    semantic(task)
        try:
            yield
        except BaseException:
            # Lost leases must not hide the actual preparation failure.
            try:record('failed')
            except Exception:pass
            raise
        else:
            record('completed')


def annotation(task, step, profile, data, manifest, system, cfg, analysis_id):
    """Checkpoint each validated batch before proceeding to the next request."""
    from .. import provider
    from . import context, provider_adapter, verification
    from .coordinator import assert_lease
    batch_size = 2 if int(cfg['max_output_tokens']) <= 4096 else 6
    batches = [data['sentences'][i:i + batch_size] for i in range(0, len(data['sentences']), batch_size)]
    if not batches:
        fail('EMPTY_DOCUMENT', '候选没有可分析的句子')
    stable_manifest = {key: value for key, value in manifest.items() if key not in ('lease_epoch', 'writing_step_id')}
    identity = digest([VERSION, analysis_id, profile['route_fingerprint'], system, data, stable_manifest, batch_size])
    original = unblob(step['output_blob']) if step.get('output_blob') else {}
    checkpoint = original.get('annotation_checkpoint') or {'input_hash': identity, 'parts': {}}
    if checkpoint['input_hash'] != identity:
        fail('INPUT_VERSION_CHANGED', '标注检查点的原文、候选、规则或配置已变化', 409)
    merged = {'sentences': [], 'findings': [], 'coverage_complete': True, 'summary': ''}
    summaries, corrections = [], []
    from ..writing_concurrency import enabled as writing_parallel,limit as writing_limit,VERSION as PARALLEL_VERSION
    def review_batch(index,batch):
        assert_lease(step['id'],task['attempt'])
        scoped = {**data, 'sentences': batch, 'batch_scope': {'index': index, 'total': len(batches),
                  'scope_note': '只标注本批全部句子，不补写未给句子；整份覆盖由程序合并'}}
        scoped_manifest = {**manifest, 'annotation_batch': index,
                           'annotation_sentence_ids': [item['id'] for item in batch]}
        if writing_parallel(task):scoped_manifest['writing_parallel_version']=PARALLEL_VERSION
        context.save_context(step['id'], scoped, scoped_manifest, system, cfg)
        response = provider_adapter.call(task, profile, system, scoped, scoped_manifest)
        normalized, notes = verification.normalize_empty_sentence_metadata(provider.parse_json(response['text']))
        normalized, books = verification.normalize_annotation_sources(normalized, scoped_manifest, scoped.get('references', []))
        part = verification.Annotation.model_validate(normalized).model_dump()
        mapped = [item['sentence_id'] for item in part['sentences']]
        if set(mapped) - {item['id'] for item in batch} or len(mapped)!=len(set(mapped)):
            fail('INVALID_MAPPING', '标注超出本批句子范围或重复')
        allowed = set(scoped_manifest.get('provided_evidence_ids', scoped_manifest.get('evidence_versions', {})))
        if any(set(claim['evidence_ids'])-allowed for item in part['sentences'] for claim in item['claims']):
            fail('INVALID_EVIDENCE', '标注引用了本次未提供的证据')
        saved = {'part': part, 'corrections': [*notes, *books]}
        return saved
    def publish(index,saved):
        checkpoint['parts'][str(index)]=saved
        with db.transaction():
            assert_lease(step['id'],task['attempt'])
            db.execute('UPDATE writing_steps SET output_blob=? WHERE id=? AND lease_epoch=?',
                (blob({'analysis_id':analysis_id,'annotation_checkpoint':checkpoint}),step['id'],task['attempt']))
            from ..task_scheduling import semantic
            semantic(task)
    if writing_parallel(task):
        from ..ai_runtime.parallel import run as parallel
        operations={str(index):(lambda index=index,batch=batch:review_batch(index,batch))
            for index,batch in enumerate(batches) if str(index) not in checkpoint['parts']}
        parallel(task,operations,maximum=writing_limit(task),on_result=publish)
    else:
        for index,batch in enumerate(batches):
            assert_lease(step['id'],task['attempt'])
            if str(index) not in checkpoint['parts']:publish(index,review_batch(index,batch))
    for index,batch in enumerate(batches):
        assert_lease(step['id'],task['attempt'])
        saved=checkpoint['parts'][str(index)]
        part = saved['part']
        merged['sentences'].extend(part['sentences'])
        merged['findings'].extend(part['findings'])
        merged['coverage_complete'] = merged['coverage_complete'] and part['coverage_complete']
        summaries.append(part['summary'])
        corrections.extend(saved['corrections'])
    merged['summary'] = '；'.join(summaries)[:4000]
    return merged, corrections
