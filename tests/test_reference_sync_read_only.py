from concurrent.futures import ThreadPoolExecutor
import sqlite3
from test_workbench import client,project,file
from app import db,reference_knowledge as knowledge


def test_unchanged_project_search_sync_needs_no_writer(client):
    pid=project(client)
    original=file(client,pid,'用于验证文献同步的原文。')
    first=knowledge.sync_document(original['id'])
    connection=db.connect()
    try:
        connection.execute('BEGIN IMMEDIATE')
        second=knowledge.sync_document(original['id'])
        project_rows=knowledge.sync_project(pid)
    finally:
        connection.rollback();connection.close()
    assert second==first and project_rows==[first]


def test_each_document_transaction_ends_before_next_scan(client,monkeypatch):
    pid=project(client);file(client,pid,'第一个原文。');file(client,pid,'第二个原文。')
    original=knowledge.sync_document;states=[]
    def sync(fid):
        states.append(db.transaction_active())
        return original(fid)
    monkeypatch.setattr(knowledge,'sync_document',sync)
    knowledge.sync_project(pid)
    assert states==[False,False]


def test_changed_text_and_missing_fts_are_rebuilt(client):
    pid=project(client);original=file(client,pid,'最初文献内容。')
    first=knowledge.sync_document(original['id'])
    sid=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))['id']
    db.execute('UPDATE sources SET text=? WHERE id=?',('更改后的实际原文。',sid))
    revised=knowledge.sync_document(original['id'])
    assert revised['content_hash']!=first['content_hash']
    db.execute('DELETE FROM source_fts WHERE source_id=?',(sid,))
    assert knowledge.sync_document(original['id'])['content_hash']==revised['content_hash']
    assert db.one('SELECT source_id FROM source_fts WHERE source_id=?',(sid,))


def test_original_disabled_during_project_sync_is_marked_inactive(client):
    pid=project(client);original=file(client,pid,'待停用文献。')
    doc=knowledge.sync_document(original['id'])
    db.execute('UPDATE files SET active=0 WHERE id=?',(original['id'],))
    assert knowledge.sync_project(pid)==[]
    assert db.one('SELECT state FROM knowledge_documents WHERE id=?',(doc['id'],))['state']=='inactive'


def test_concurrent_first_sync_keeps_one_document_and_chunk_set(client):
    pid=project(client);original=file(client,pid,'并发同步文献。')
    with ThreadPoolExecutor(2) as pool:rows=list(pool.map(knowledge.sync_document,[original['id']]*2))
    assert rows[0]['id']==rows[1]['id']
    assert db.one('SELECT COUNT(*) n FROM knowledge_documents WHERE file_id=?',(original['id'],))['n']==1
