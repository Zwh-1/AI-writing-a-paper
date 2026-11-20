"""Recovery avoids discarded copies and repeated passage scans, retaining gates."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from test_workbench import client, project, section, file  # noqa: F401
from app import db, document_reading as reader, documents, knowledge_units as units
from app import paper_writing as paper, security


class CountedPassages(list):
    def __init__(self, values):
        super().__init__(values)
        self.visits = 0

    def __iter__(self):
        for value in super().__iter__():
            self.visits += 1
            yield value


def synthetic_reading(monkeypatch, corpus, intervals):
    passages = CountedPassages([
        {'id': str(index), 'unit_id': identity, 'unit_hash': 'frozen',
         'ordinal': index, 'char_start': start, 'char_end': end,
         'text': 'x' * (end - start), 'locator': '{}', 'source_use': 'research'}
        for index, (identity, start, end) in enumerate(intervals)
    ])
    row = {'id': 'reading', 'parse_id': 'parse', 'question': '完整阅读了哪些范围？',
           'intent': 'research', 'required_topics': '{}', 'task_scope_hash': 'scope',
           'state': 'reading', 'reviewer': '', 'review_note': ''}
    monkeypatch.setattr(reader, 'record', lambda *args, **kwargs: (
        row, {'id': 'file', 'sha256': 'original', 'name': '原文'},
        {'source_purpose': 'research'}, True, passages))

    def rows(sql, args=()):
        if sql.startswith('SELECT * FROM document_reading_findings'):
            return []
        if sql.startswith('SELECT id,length(text) AS characters'):
            return corpus
        raise AssertionError(sql)

    monkeypatch.setattr(db, 'rows', rows)
    return passages


@pytest.mark.parametrize('intervals,complete,count', [
    ([('a', 0, 4), ('a', 2, 10)], True, 1),
    ([('a', 0, 4), ('a', 5, 10)], False, 0),
    ([('a', 5, 10), ('a', 0, 5)], True, 1),
    ([('a', 0, 5), ('a', 0, 5)], False, 0),
    ([], False, 0),
])
def test_coverage_preserves_overlap_gap_order_and_duplicate_semantics(
        monkeypatch, intervals, complete, count):
    corpus = [{'id': 'a', 'characters': 10, 'review_state': 'pending'},
              {'id': 'excluded', 'characters': 20, 'review_state': 'excluded'}]
    synthetic_reading(monkeypatch, corpus, intervals)
    result = reader.context('project', 'reading', remote=True)
    assert result['parsed_text_coverage_complete'] is complete
    assert result['read_unit_count'] == count
    assert result['document_unit_count'] == 1
    assert [(p['unit_id'], p['char_start'], p['char_end'])
            for p in result['passages']] == intervals
    assert result['claim_support'] == 'not_checked'
    assert result['semantic_context_complete'] is None


def test_coverage_scans_passages_a_constant_number_of_times(monkeypatch):
    corpus = [{'id': str(index), 'characters': 10, 'review_state': 'pending'}
              for index in range(500)]
    intervals = [(row['id'], 0, 10) for row in corpus]
    passages = synthetic_reading(monkeypatch, corpus, intervals)
    result = reader.context('project', 'reading')
    assert result['parsed_text_coverage_complete']
    assert result['read_unit_count'] == len(corpus)
    # The previous per-unit search visited 250,000 unrelated passage records.
    assert passages.visits <= 3 * len(passages)


@pytest.mark.parametrize('change', ['permission', 'task_scope', 'original'])
def test_coverage_optimization_still_rejects_stale_or_revoked_readings(client, change):
    pid = project(client)
    sid = section(client, pid)
    original = file(client, pid, '只描述单用户验证范围。\n\n未执行多用户试验。')
    parsed = units.build(pid, original['id'])
    opened = reader.create(pid, {'file_id': original['id'], 'section_id': sid,
                                 'question': '哪些原文范围已经阅读？'})
    reader.read_range(pid, opened['id'], {'ordinal_start': 1,
                                         'ordinal_end': len(parsed['units'])})
    assert reader.context(pid, opened['id'], remote=True)['parsed_text_coverage_complete']
    if change == 'permission':
        db.execute("UPDATE files SET egress='local_only' WHERE id=?", (original['id'],))
    elif change == 'task_scope':
        db.execute('UPDATE sections SET goal=? WHERE id=?', ('研究问题已改变', sid))
    else:
        db.execute('UPDATE sources SET text=? WHERE file_id=?', ('原文已修改', original['id']))
    with pytest.raises(HTTPException):
        reader.context(pid, opened['id'], remote=True)


def recovery_fixture(monkeypatch, tmp_path, source, saved):
    # Even mocked validation scopes open only this isolated, empty database.
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'validation.sqlite3')
    task = {'id': 'task', 'project_id': 'project', 'kind': 'write_paper',
            'payload': db.dumps({'revision_source_task_id': 'source-task',
                                 'snapshot': {'live_sources': {'files': ['new-version']}}})}
    calls = []
    monkeypatch.setattr(paper, 'validate_snapshot', lambda current: calls.append('snapshot'))

    def revision_source(current):
        calls.append('source')
        return source

    monkeypatch.setattr(paper, 'revision_source', revision_source)

    def one(sql, args=()):
        assert sql == 'SELECT result FROM tasks WHERE id=?'
        assert args == (task['id'],)
        calls.append('checkpoint')
        return {'result': db.dumps({'paper_sections': saved})}

    monkeypatch.setattr(db, 'one', one)
    return task, calls


def retained_section(identity):
    return {'section_id': identity, 'manifest': {
        'live_input_versions': {'files': ['old-version']},
        'writing_state': {'live_input_versions': {'files': ['old-version']}}}}


def test_recovery_copies_only_unreplaced_source_chapters_and_preserves_order(
        monkeypatch, tmp_path):
    source = {'paper_sections': [retained_section('a'), retained_section('b')]}
    saved = [{'section_id': 'a', 'saved': True}, {'section_id': 'c', 'saved': True}]
    source_before = deepcopy(source)
    saved_before = deepcopy(saved)
    task, calls = recovery_fixture(monkeypatch, tmp_path, source, saved)
    original_rebase = paper.rebase_item
    copied = []
    validated = []

    def rebase(item, current):
        copied.append(item['section_id'])
        return original_rebase(item, current)

    def validate(pid, item):
        assert pid == task['project_id']
        validated.append(item['section_id'])
        if item['section_id'] == 'b':
            assert item['manifest']['live_input_versions'] == {'files': ['new-version']}
            assert item['manifest']['writing_state']['live_input_versions'] == {'files': ['new-version']}
            item['manifest']['live_input_versions']['files'].append('local-mutation')
        else:
            assert item['saved'] is True

    monkeypatch.setattr(paper, 'rebase_item', rebase)
    monkeypatch.setattr(paper, 'validate_item', validate)
    paper.validate_request(task)
    assert calls == ['snapshot', 'source', 'checkpoint']
    assert copied == ['b']
    assert validated == ['a', 'b', 'c']
    assert source == source_before and saved == saved_before
    assert db.loads(task['payload'])['snapshot']['live_sources'] == {'files': ['new-version']}
    assert db._READ_SESSION.get() is None


def test_recovery_checks_original_source_version_even_when_all_chapters_are_replaced(
        monkeypatch, tmp_path):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'validation.sqlite3')
    monkeypatch.setattr(paper, 'validate_snapshot', lambda current: None)
    task = {'id': 'task', 'project_id': 'project', 'kind': 'write_paper',
            'payload': db.dumps({'revision_source_task_id': 'source-task',
                                 'source_paper_hash': 'expected-version'})}
    monkeypatch.setattr(paper, 'require_task', lambda *args: {
        'status': 'succeeded', 'result': db.dumps({
            'complete': True, 'paper_hash': 'changed-version',
            'paper_sections': [retained_section('a')]})})

    def unexpected(*args, **kwargs):
        raise AssertionError('A changed source must fail before checkpoint reuse')

    monkeypatch.setattr(db, 'one', unexpected)
    monkeypatch.setattr(paper, 'rebase_item', unexpected)
    with pytest.raises(HTTPException, match='修订所依据的完整候选已变化'):
        paper.validate_request(task)


def test_recovery_still_validates_permissions_of_a_replacement_chapter(monkeypatch, tmp_path):
    document = documents.text_document('需要核对来源权限。')
    saved = [{'section_id': 'a', 'document': document,
              'text': documents.plain(document), 'manifest': {'file_ids': ['blocked-file']}}]
    task, calls = recovery_fixture(monkeypatch, tmp_path,
                                   {'paper_sections': [retained_section('a')]}, saved)
    checked = []

    def blocked(identity, pid):
        checked.append((identity, pid))
        return False

    monkeypatch.setattr(security, 'file_allows_remote', blocked)
    with pytest.raises(HTTPException, match='整篇候选所用资料权限已变化'):
        paper.validate_request(task)
    assert calls == ['snapshot', 'source', 'checkpoint']
    assert checked == [('blocked-file', task['project_id'])]
