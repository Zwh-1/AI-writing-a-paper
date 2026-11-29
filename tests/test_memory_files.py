"""Memory as md/json files: sharding, handle-based expansion and import."""
import hashlib
import json

import pytest
from fastapi import HTTPException

from test_workbench import client, project
from app import db, memory_files, memory_store
from app import project_memory as memory
from app.config import DATA


def remember(pid, **fields):
    body = {'kind': 'author_decision', 'subject': '写作范围', 'text': '仅描述已确认的实现。', **fields}
    return memory.save_memory(pid, body)


def files_root(pid):
    directory = DATA / 'memory-files' / pid
    return directory


def test_long_memory_is_split_into_ordered_readable_shards(client):
    pid = project(client)
    # Build past two shards while staying inside the 6000-character memory
    # limit, without depending on hand-counted widths.
    sentence = '这一段说明分片的边界应当落在段落之间。'
    paragraph = sentence
    while len(paragraph) < 500:
        paragraph += sentence
    text = '\n'.join('第%d节：' % i + paragraph for i in range(1, 9))
    assert memory_files.SHARD_CHARS * 2 < len(text) <= 6000
    row = remember(pid, text=text)
    manifest = memory_files.export_memory(pid, {
        'id': row['id'], 'revision': row['revision'], 'kind': 'author_decision',
        'subject': '写作范围', 'text': text, 'priority': 'normal',
        'scope': {'kind': 'project'}, 'section_versions': {}, 'source_refs': []})

    assert manifest['complete'] and len(manifest['shards']) > 1
    # Every shard is a real file whose hash matches what the manifest claims.
    for shard in manifest['shards']:
        path = files_root(pid) / 'entries' / memory_files._safe_name(row['id']) / shard['name']
        assert path.is_file()
        assert hashlib.sha256(path.read_bytes()).hexdigest() == shard['sha256']
    # Reassembling the shards must reproduce the original text exactly.
    pieces = []
    for shard in sorted(manifest['shards'], key=lambda row: row['index']):
        body = (files_root(pid) / 'entries' / memory_files._safe_name(row['id']) / shard['name']).read_text(encoding='utf-8')
        pieces.append(body)
    joined = ''.join(pieces)
    for line in text.splitlines():
        assert line in joined


def test_split_never_cuts_a_code_fence_mid_line():
    fenced = '```python\n' + 'x = 1\n' * 900 + '```\n'
    shards = memory_files.split(fenced, limit=500)
    assert len(shards) > 1
    assert all(shard['text'] for shard in shards)
    assert ''.join(shard['text'] for shard in shards) == fenced


def test_markdown_round_trip_preserves_subject_and_body(client):
    pid = project(client)
    row = remember(pid, subject='术语约定', text='统一称"成长档案"。')
    manifest = memory_files.export_memory(pid, {
        'id': row['id'], 'revision': row['revision'], 'kind': 'author_decision',
        'subject': '术语约定', 'text': '统一称"成长档案"。', 'priority': 'normal',
        'scope': {'kind': 'project'}, 'section_versions': {}, 'source_refs': []}, representation='md')
    path = files_root(pid) / 'entries' / memory_files._safe_name(row['id']) / 'part-000.md'
    parsed = memory_files.parse_markdown(path.read_text(encoding='utf-8'))
    assert parsed['subject'] == '术语约定'
    assert '统一称"成长档案"。' in parsed['text']
    assert manifest['representation'] == 'md'


def test_import_creates_memory_through_normal_invariants(client):
    pid = project(client)
    folder = files_root(pid) / 'entries' / 'handwritten'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'part-000.md').write_text(
        '---\nkind: author_decision\nevidence: false\n---\n\n# 引用规范\n\n正文引用使用 GB/T 7714-2015。\n',
        encoding='utf-8')
    relative = 'memory-files/' + pid + '/entries/handwritten/part-000.md'
    result = memory_files.import_file(pid, relative)
    assert result['imported']
    saved = memory_records(pid, result['imported'])
    assert saved['data']['subject'] == '引用规范'
    assert saved['data']['memory_kind'] == 'author_decision'
    assert saved['data']['evidence'] is False
    # Import is idempotent for the same bytes; a second call reuses the record.
    again = memory_files.import_file(pid, relative)
    assert again['imported'] == result['imported']


def test_project_export_publishes_a_small_index_and_separate_entries(client):
    pid = project(client)
    remember(pid, subject='必需要求', text='不得把计划写成完成。', priority='required')
    remember(pid, subject='普通要求', text='统一使用第三人称。')
    summary = memory_files.export_project(pid)
    assert summary['entry_count'] == 2
    assert summary['total_chars'] > 0
    index_path = files_root(pid) / 'index.md'
    assert index_path.is_file()
    index_text = index_path.read_text(encoding='utf-8')
    # The index stays small enough to load as a catalogue, and names each entry.
    assert len(index_text) < sum(row['chars'] for row in summary['entries']) + 2000
    assert '必需要求' in index_text and '普通要求' in index_text
    for row in summary['entries']:
        assert (files_root(pid) / row['path'].split('memory-files/' + pid + '/')[-1]).is_dir()
        assert (DATA / row['manifest']).is_file()


def test_project_export_skips_superseded_memory(client):
    pid = project(client)
    first = remember(pid, subject='旧要求', text='旧写法。')
    remember(pid, subject='新要求', text='新写法。', supersedes=[first['id']])
    summary = memory_files.export_project(pid)
    assert summary['entry_count'] == 1
    assert summary['entries'][0]['subject'] == '新要求'


def memory_records(pid, identity):
    row = db.one('SELECT * FROM studio_records WHERE id=? AND project_id=?', (identity, pid))
    return {**row, 'data': db.loads(row['data'], {})}


def test_import_rejects_text_over_the_single_memory_limit(client):
    pid = project(client)
    folder = files_root(pid) / 'entries' / 'oversized'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'part-000.md').write_text('# 太长的要求\n\n' + '要求' * 3500, encoding='utf-8')
    relative = 'memory-files/' + pid + '/entries/oversized/part-000.md'
    with pytest.raises(HTTPException) as caught:
        memory_files.import_file(pid, relative)
    assert caught.value.status_code == 422
    assert caught.value.detail['code'] == 'MEMORY_TEXT_TOO_LONG' or 'MEMORY_TEXT_TOO_LONG' in str(caught.value.detail)


def test_import_cannot_escape_the_project_memory_directory(client):
    pid = project(client)
    with pytest.raises(HTTPException) as caught:
        memory_files.import_file(pid, 'memory-files/' + pid + '/../../config.py')
    assert caught.value.status_code in (403, 404)


def test_read_file_honours_line_range_and_reports_truncation(client):
    pid = project(client)
    folder = files_root(pid) / 'entries' / 'ranged'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'part-000.md').write_text('\n'.join(f'第{i}行' for i in range(1, 51)), encoding='utf-8')
    relative = 'memory-files/' + pid + '/entries/ranged/part-000.md'
    head = memory_files.read_file(pid, relative, start=1, end=10)
    assert head['total_lines'] == 50 and head['truncated'] is True
    assert head['text'].splitlines()[0] == '第1行' and len(head['text'].splitlines()) == 10
    tail = memory_files.read_file(pid, relative, start=41)
    assert tail['truncated'] is False and '第50行' in tail['text']


def test_memory_over_budget_becomes_expandable_handle_not_a_silent_drop(client):
    pid = project(client)
    db.set_setting('memory_policy:' + pid, {'enabled': True, 'max_input_bytes': 1000,
                                            'recent_messages': 16, 'history_input_bytes': 16000})
    remember(pid, subject='第一条', text='甲' * 400)
    remember(pid, subject='第二条', text='乙' * 400)
    remember(pid, subject='第三条', text='丙' * 400)
    snap = memory.snapshot(pid)
    value = memory.context(pid, snap, '范围 说明 确认', None, v2=True)
    assert value['bytes'] <= 1000
    # Anything that did not fit is still named, with a handle to expand it.
    assert value['expandable'], '超预算记忆必须留下可展开句柄'
    for row in value['expandable']:
        assert row['expand'] == 'memory:' + row['id']
        assert isinstance(row['subject'], str) and row['subject']


def test_context_runtime_names_expandable_memory_in_the_system_prompt(client):
    from app import tasks, context_runtime
    pid = project(client)
    task = tasks.enqueue(pid, 'support_check', {})
    manifest = {'resource_refs': [], 'evidence_versions': {}, 'permission_stamps': {},
                'project_memory': {'items': [], 'evidence': False, 'watermark': 3,
                                   'expandable': [{'id': 'memory-1', 'subject': '范围要求',
                                                   'kind': 'author_decision', 'chars': 5200,
                                                   'reason': 'memory_budget', 'expand': 'memory:memory-1'}]}}
    system, out = context_runtime.enrich(task, '基础系统提示', '{}', manifest)
    assert '未完整进入本次上下文预算' in system
    assert 'memory-1' in system and '范围要求' in system
    assert 'read_memory' in system
    assert out['project_memory']['expandable'][0]['id'] == 'memory-1'


def test_memory_file_endpoints_serve_a_catalogue_and_single_shard_reads(client):
    pid = project(client)
    remember(pid, subject='范围决定', text='仅写已确认的实现，不写未验证的推测。')
    remember(pid, subject='预算决定', text='分片体积控制在可单独读入的范围。')

    exported = client.post('/api/v1/projects/%s/memory-files/export' % pid, json={'representation': 'md'})
    assert exported.status_code == 200, exported.text
    summary = exported.json()
    assert summary['entry_count'] == 2 and summary['total_chars'] > 0
    assert summary['index'].endswith('.md')
    assert all(row['path'] and row['manifest'] for row in summary['entries'])

    listed = client.get('/api/v1/projects/%s/memory-files' % pid)
    assert listed.status_code == 200 and len(listed.json()['items']) == 2

    # Reading one shard is the operation that actually keeps a prompt small.
    first = summary['entries'][0]
    read = client.get('/api/v1/projects/%s/memory-files/read' % pid,
                      params={'path': first['path'] + '/part-000.md'})
    assert read.status_code == 200, read.text
    assert read.json()['text']


def test_export_endpoint_rejects_a_memory_whose_sources_went_stale(client):
    pid = project(client)
    row = remember(pid, subject='待失效', text='这条会被标记为过期。')
    # Superseding is the ordinary way an entry stops being current; the
    # endpoint must not hand out a file for a record the reader must not use.
    remember(pid, subject='新决定', text='这条替代上一条。', supersedes=[row['id']])
    res = client.post('/api/v1/projects/%s/memory/%s/export' % (pid, row['id']), json={'representation': 'json'})
    assert res.status_code == 409


def test_import_endpoint_runs_the_same_invariants_as_direct_writes(client):
    pid = project(client)
    directory = DATA / 'memory-files' / pid / 'incoming'
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'decision.md').write_text('# 写作范围\n\n只写已确认的实现。\n', encoding='utf-8')
    relative = 'memory-files/' + pid + '/incoming/decision.md'

    dry = client.post('/api/v1/projects/%s/memory-files/import' % pid,
                      json={'path': relative, 'kind': 'author_decision', 'dry_run': True})
    assert dry.status_code == 200, dry.text
    assert dry.json()['dry_run'] is True

    done = client.post('/api/v1/projects/%s/memory-files/import' % pid,
                       json={'path': relative, 'kind': 'author_decision'})
    assert done.status_code == 200, done.text
    created = done.json()
    assert created['imported']
    entry = [row for row in memory._entries(pid) if row['id'] == created['imported']][0]
    # Imported text is a normal memory entry, so the evidence ban still applies.
    assert entry['data']['classification'] == 'author_intent'
    assert entry['data']['evidence'] is False
    assert entry['data']['text'].strip() == '只写已确认的实现。'


def test_deferred_memory_is_written_to_files_without_manual_export(client):
    pid = project(client)
    db.set_setting('memory_policy:' + pid, {'enabled': True, 'max_input_bytes': 1200,
                                            'recent_messages': 16, 'history_input_bytes': 16000})
    row = remember(pid, subject='长决定', text='说明' * 700)
    value = memory.context(pid, memory.snapshot(pid), '说明 长决定', None, v2=True)
    deferred = [item for item in value['deferred'] if item['id'] == row['id']]
    assert deferred and deferred[0]['reason'] == 'memory_budget'
    # The file is on disk because context assembly wrote it, not because a
    # person pressed export.
    folder = files_root(pid) / 'entries' / memory_files._safe_name(row['id'])
    assert folder.is_dir() and (folder / 'index.md').is_file()
    assert deferred[0]['files']['dir'].endswith('/entries/' + memory_files._safe_name(row['id']))


def test_auto_excerpt_is_labelled_and_charged_against_the_same_budget(client):
    pid = project(client)
    db.set_setting('memory_policy:' + pid, {'enabled': True, 'max_input_bytes': 3000,
                                            'recent_messages': 16, 'history_input_bytes': 16000})
    text = '\n'.join('第%d段：' % i + '这一段说明自动补读的边界。' * 12 for i in range(1, 30))
    assert len(text) > 3000 // 3, '文本必须大于预算，才会触发自动补读'
    remember(pid, subject='长范围要求', text=text)
    value = memory.context(pid, memory.snapshot(pid), '范围 要求', None, v2=True)
    assert value['bytes'] <= 3000
    assert value['auto_shards'], '超出预算的相关记忆应自动补读开头节选'
    shard = value['auto_shards'][0]
    assert shard['excerpt'] is True and shard['shard'].startswith('1/')
    assert 0 < shard['chars'] < shard['total_chars']
    assert text.startswith(shard['text'][:40])
    assert value['auto_exported'] >= 1


def test_turning_off_automation_leaves_only_handles(client):
    pid = project(client)
    db.set_setting('memory_policy:' + pid, {'enabled': True, 'max_input_bytes': 1200,
                                            'recent_messages': 16, 'history_input_bytes': 16000,
                                            'auto_export': False, 'auto_expand': False})
    row = remember(pid, subject='长决定', text='说明' * 700)
    value = memory.context(pid, memory.snapshot(pid), '说明 长决定', None, v2=True)
    assert value['auto_shards'] == [] and value['auto_exported'] == 0
    assert any(item['id'] == row['id'] and item.get('expand') for item in value['deferred'])
    assert not (files_root(pid) / 'entries' / memory_files._safe_name(row['id'])).exists()


def test_context_runtime_labels_an_auto_excerpt_as_partial(client):
    from app import tasks, context_runtime
    pid = project(client)
    task = tasks.enqueue(pid, 'support_check', {})
    manifest = {'resource_refs': [], 'evidence_versions': {}, 'permission_stamps': {},
                'project_memory': {'items': [], 'deferred': [], 'auto_exported': 1, 'watermark': 4,
                                   'auto_shards': [{'id': 'memory-9', 'revision': 2, 'kind': 'author_decision',
                                                    'subject': '长范围要求', 'shard': '1/4', 'chars': 420,
                                                    'total_chars': 5200, 'text': '开头节选正文',
                                                    'excerpt': True, 'evidence': False}]}}
    system, out = context_runtime.enrich(task, '基础系统提示', '{}', manifest)
    assert '只载入了开头节选' in system and '开头节选正文' in system
    assert '不得把节选当作完整要求' in system
    assert out['project_memory']['auto_shards'][0]['id'] == 'memory-9'
