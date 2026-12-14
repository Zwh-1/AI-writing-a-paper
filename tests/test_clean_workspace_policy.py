import pytest
from fastapi import HTTPException
from app import db, citation_writing
from test_workbench import client, project, section


def test_strict_clean_workspace_blocks_generation_until_chapter_plan_is_confirmed(client):
    pid=project(client)
    sid=section(client,pid)
    old=db.one("SELECT value FROM settings WHERE key='writing_evidence_policy'")
    db.set_setting('writing_evidence_policy',{
        'mode':'strict','require_confirmed_citation_plan':True,
    })
    try:
        with pytest.raises(HTTPException) as caught:
            citation_writing.packet(pid,sid)
        assert caught.value.status_code==409
        assert '先确认本章节' in caught.value.detail
        # Editing existing prose is not a new evidence-bearing claim-generation task.
        assert citation_writing.packet(pid,sid,operation='polish') is None
    finally:
        if old:
            db.execute("UPDATE settings SET value=? WHERE key='writing_evidence_policy'",(old['value'],))
        else:
            db.execute("DELETE FROM settings WHERE key='writing_evidence_policy'")


def test_legacy_workspace_without_strict_policy_keeps_compatibility(client):
    pid=project(client)
    sid=section(client,pid)
    db.execute("DELETE FROM settings WHERE key='writing_evidence_policy'")
    assert citation_writing.packet(pid,sid) is None
