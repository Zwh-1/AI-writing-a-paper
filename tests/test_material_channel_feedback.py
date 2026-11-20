import pytest
from fastapi import HTTPException
from test_workbench import client,project,section
from app import writing_retrieval
from app.assistant_actions import recoverable
from app.writing_tool_runtime import channel_feedback


@pytest.mark.parametrize('channels',[['literature','code','notes','artifacts'],'code',[5]])
def test_invalid_channel_is_structured_repair_feedback_without_broadening_scope(client,channels):
    pid=project(client);sid=section(client,pid)
    with pytest.raises(HTTPException) as caught:
        writing_retrieval.search(pid,sid,'查找电路原始代码',channels=channels)
    error=caught.value
    assert error.status_code==422
    assert error.detail['code']=='INVALID_TOOL_ARGUMENTS'
    assert set(error.detail['allowed_channels'])==writing_retrieval.CHANNELS
    assert 'code' not in error.detail['allowed_channels']
    feedback=recoverable({}, {'id':'call','name':'search_writing_materials','arguments':{'channels_json':str(channels)}}, error)
    assert feedback['outcome']=='recoverable_error'


def test_valid_empty_channels_do_not_silently_expand_to_every_channel(client):
    pid=project(client);sid=section(client,pid)
    result=writing_retrieval.search(pid,sid,'查找电路原始代码',channels=[])
    assert not result['items']


def test_plain_material_runtime_preserves_allowed_channels_and_limits_repair():
    error=HTTPException(422,{'code':'INVALID_TOOL_ARGUMENTS','field':'channels_json','allowed_channels':['project']})
    checkpoint={};call={'name':'search_writing_materials'}
    result=channel_feedback(checkpoint,call,error)
    assert result['error']==error.detail and result['outcome']=='recoverable_error'
    with pytest.raises(HTTPException) as caught:
        channel_feedback(checkpoint,call,error)
    assert caught.value.status_code==409


def test_material_channel_feedback_does_not_mask_permission_denial():
    error=HTTPException(403,'来源权限已撤回')
    with pytest.raises(HTTPException) as caught:
        channel_feedback({}, {'name':'search_writing_materials'}, error)
    assert caught.value is error
