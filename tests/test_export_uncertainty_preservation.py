import pytest
from app.documents import normalize_workflow_terms


@pytest.mark.parametrize('text',[
    '本次未取得执行记录，运行效果属【待补证据】。',
    '相关指标标注为【待补证据：需运行日志、样本与环境】。',
    '已读文献、已读代码与已读测试文件只支持这些范围。',
    '依据README确认项目目标，用户明确的授权范围仍需保留。'])
def test_export_keeps_evidence_gaps_read_scope_and_authority(text):
    assert normalize_workflow_terms(text)==text


def test_source_snapshot_is_not_misrepresented_as_all_current_code():
    assert '快照' in normalize_workflow_terms('项目代码快照')
    assert normalize_workflow_terms('冻结源码')=='固定版本源代码'
    assert normalize_workflow_terms('frozen code snapshot')=='fixed source code snapshot'
