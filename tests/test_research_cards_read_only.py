from test_workbench import client,project,file
from app import db,research_cards,material_summary,knowledge_units


def test_cards_read_never_rebuilds_stale_native_parse(client,monkeypatch):
    pid=project(client);original=file(client,pid,'已有原文不应在读取卡片时自动重建。')
    parsed=knowledge_units.build(pid,original['id'])
    db.execute('UPDATE sources SET text=text||? WHERE file_id=?',('原文范围已改变',original['id']))
    before=db.rows('SELECT * FROM knowledge_heads')
    def forbidden(*args,**kwargs):raise AssertionError('card inspection must not build or activate a parse')
    monkeypatch.setattr(knowledge_units,'build',forbidden)
    assert research_cards.current(pid,original['id']) is None
    assert db.rows('SELECT * FROM knowledge_heads')==before


def test_current_cards_can_be_read_with_another_writer(client,monkeypatch):
    pid=project(client);original=file(client,pid,'只读检查不应持有写锁。')
    knowledge_units.build(pid,original['id'])
    connection=db.connect()
    try:
        connection.execute('BEGIN IMMEDIATE')
        assert research_cards.current(pid,original['id']) is None
    finally:
        connection.rollback();connection.close()


def test_current_card_source_explicitly_disables_refresh(client,monkeypatch):
    pid=project(client);original=file(client,pid,'读取卡片边界检查。')
    calls=[];source=material_summary.source
    def read(fid,*,refresh=True):calls.append(refresh);return source(fid,refresh=refresh)
    monkeypatch.setattr(material_summary,'source',read)
    assert research_cards.current(pid,original['id']) is None
    assert calls==[False]


def test_task_skill_snapshot_does_not_rebuild_document_parse(client,monkeypatch):
    from app import project_skill_bundles as bundles,skill_runtime
    from test_project_skill_bundles import reading
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    knowledge_units.build(pid,original['id'])
    reading(pid,original)
    bundles.enable(pid)
    db.execute('UPDATE sources SET text=text||? WHERE file_id=?',('原文范围已改变',original['id']))
    before=db.rows('SELECT * FROM knowledge_heads')
    def forbidden(*args,**kwargs):raise AssertionError('freezing skills must not reenter parser activation')
    monkeypatch.setattr(knowledge_units,'build',forbidden)
    assert skill_runtime.snapshot(pid)['catalogue']
    assert db.rows('SELECT * FROM knowledge_heads')==before


def test_summary_version_validation_rejects_stale_parse_without_rebuilding(client,monkeypatch):
    import pytest
    from fastapi import HTTPException
    from app import product_sources
    from test_project_skill_bundles import reading
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    knowledge_units.build(pid,original['id']);reading(pid,original)
    assert product_sources.version(pid,'summary',original['id'])
    db.execute('UPDATE sources SET text=text||? WHERE file_id=?',('实际原文变化',original['id']))
    before=db.rows('SELECT * FROM knowledge_heads')
    def forbidden(*args,**kwargs):raise AssertionError('version validation must never rebuild parser')
    monkeypatch.setattr(knowledge_units,'build',forbidden)
    with pytest.raises(HTTPException) as error:product_sources.version(pid,'summary',original['id'])
    assert error.value.status_code==409
    assert db.rows('SELECT * FROM knowledge_heads')==before


def test_current_summary_version_validation_does_not_need_writer(client):
    from app import product_sources
    from test_project_skill_bundles import reading
    pid=project(client);original=file(client,pid,'采用案例分析方法。仅适用于单用户。')
    knowledge_units.build(pid,original['id']);reading(pid,original)
    connection=db.connect()
    try:
        connection.execute('BEGIN IMMEDIATE')
        assert product_sources.version(pid,'summary',original['id'])
    finally:connection.rollback();connection.close()
