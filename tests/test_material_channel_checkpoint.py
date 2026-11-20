import pytest
from fastapi import HTTPException
from test_writing_agent import env
from test_writing_tool_runtime import pure_literature,running_task,envelope
from app import db,writing_tool_runtime as runtime
from app.writing_agent import tools,provider_adapter


def test_failed_channel_action_reuses_saved_model_response_and_returns_explicit_feedback(env,monkeypatch):
    pure_literature(env)
    section=db.one('SELECT * FROM sections WHERE id=?',(env['sid'],))
    task=running_task(env,budget_limit=3)
    calls=[]
    def model(*args,**kwargs):
        messages=args[6] if len(args)>6 else kwargs.get('messages')
        calls.append(messages)
        if len(calls)==1:
            return envelope({'action':'tool','name':'search_writing_materials','arguments':{
                'query':'补读MerkleTreeChecker原始方法','channels_json':'["code","notes"]'}})
        assert messages[-1]['role']=='user'
        feedback=db.loads(messages[-1]['content'],{})['tool_result']
        assert feedback['outcome']=='recoverable_error'
        assert 'project' in feedback['error']['allowed_channels']
        return envelope({'action':'done','summary':'未取得新原文，保留当前缺口。'})
    monkeypatch.setattr(provider_adapter,'call',model)
    original_execute=tools.execute
    def old_error(*args,**kwargs):
        raise HTTPException(422,'写作素材检索通道无效')
    monkeypatch.setattr(tools,'execute',old_error)
    with pytest.raises(HTTPException):
        runtime.collect(task,section,'补读MerkleTreeChecker原始方法',max_rounds=3)
    assert len(calls)==1
    monkeypatch.setattr(tools,'execute',original_execute)
    result=runtime.collect(task,section,'补读MerkleTreeChecker原始方法',max_rounds=3)
    assert len(calls)==2 and result['status']=='completed'
    assert len(db.rows("SELECT id FROM tool_observations WHERE status='recoverable_error'"))==1
    assert runtime.collect(task,section,'补读MerkleTreeChecker原始方法',max_rounds=3)==result
    assert len(calls)==2
