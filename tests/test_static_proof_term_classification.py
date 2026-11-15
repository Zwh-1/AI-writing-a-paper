"""Verification routing descriptions are distinct from measured execution claims."""
import pytest
from app.writing_evidence_quality import _asserts_measurement


@pytest.mark.parametrize('text',[
    '链层则由条件验证路由合约承担证明选择与验证。',
    '验证器由证明生成模块提供对应参数。',
    '验证过程调用零知识证明系统。',
    '计划验证证明生成过程，未执行测试。',
    '不给出未登记实测数值支撑的通过率或性能结论。',
    '因此不能区分某条用例是运行通过、失败还是被跳过。',
    '本章不能报告测试通过率。',
    '令牌身份的生成侧要求验证标识为32位十六进制字符串。',
    '接口定义验证参数为2个输入。',
    '测试日志缺失但不能报告通过率。',
    '方案把验证过的证明结果存入链上，验证方按需取得结论。',
    '合约接收验证通过的零知识证明，随后读取公开输入。',
    '验证后的密码学证明按协议保存在材料中。',
])
def test_static_proof_descriptions_do_not_assert_a_measurement(text):
    assert not _asserts_measurement(text)


@pytest.mark.parametrize('text',[
    '测试证明系统吞吐量提高。',
    '验证结果证明系统性能符合要求。',
    '验证记录证明生成的结果全部通过。',
    '验证路由合约承担证明选择，实测延迟为20毫秒。',
    '验证证明生成模块的延迟为20ms。',
    '验证证明生成模块已部署。',
    '测试通过率为99%。',
    '已部署至测试网络。',
    '性能测试结果证明协议达到目标。',
    '不能报告完整执行日志，但测试通过率为99%。',
    '不给出数据因为测试已经通过。',
    '验证标识规格要求为32位，实测时延为20ms。',
    '测试验证标识为32位。',
    '验证结果表明长度为32字节。',
    '实测验证标识为32位，耗时为2ms。',
    '测试已经通过但尚未执行性能测试。',
    '测试没有日志但通过了全部用例。',
    '测试已经通过但不能报告精确时延。',
    '不能报告测试通过率但已经通过预先设定的全部用例。',
    '测试验证过的证明结果全部通过。',
    '验证过的证明存入链上，实测延迟为20ms。',
    '验证过的证明均通过了本次测试。',
])
def test_execution_results_still_require_execution_evidence(text):
    assert _asserts_measurement(text)
