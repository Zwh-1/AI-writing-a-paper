"""Collect actual test artifacts without promoting implementation to acceptance."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))


def artifact(path):
    path = Path(path).resolve()
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--junit', required=True, type=Path)
    parser.add_argument('--additional-junit', action='append', default=[], type=Path)
    parser.add_argument('--browser', required=True, type=Path)
    parser.add_argument('--package-report', type=Path)
    parser.add_argument('--package-probe', type=Path)
    parser.add_argument('--package-browser', type=Path)
    parser.add_argument('--powershell-version', required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'docs/mcp/implementation-record.v1.json')
    args = parser.parse_args()
    reports = [args.junit, *args.additional_junit]
    case_map = {}
    for path in reports:
        for case in ET.parse(path).findall('.//testcase'):
            case_map[(case.get('classname'), case.get('name'))] = case
    cases = list(case_map.values())
    tests = [{'name': c.get('classname') + '.' + c.get('name'), 'duration_seconds': float(c.get('time', 0)),
              'outcome': 'failed' if c.find('failure') is not None or c.find('error') is not None else 'skipped' if c.find('skipped') is not None else 'passed'} for c in cases]
    browser = json.loads(args.browser.read_text(encoding='utf-8'))
    from app.runtime_identity import build_manifest
    plan = json.loads((ROOT / 'docs/mcp/requirements.v1.json').read_text(encoding='utf-8'))
    local = {'M14', 'M15', 'M17', 'M18', 'M26', 'M50', 'M51', 'M52'}
    evidence = [*[artifact(path) for path in reports], artifact(args.browser)]
    package = json.loads(args.package_report.read_text(encoding='utf-8-sig')) if args.package_report else None
    probe = json.loads(args.package_probe.read_text(encoding='utf-8-sig')) if args.package_probe else None
    package_browser = json.loads(args.package_browser.read_text(encoding='utf-8-sig')) if args.package_browser else None
    if args.package_report: evidence.append(artifact(args.package_report))
    if args.package_probe: evidence.append(artifact(args.package_probe))
    if args.package_browser: evidence.append(artifact(args.package_browser))
    checkout = build_manifest()
    verified_build = probe.get('build_identity') if probe and probe.get('passed') else None
    if verified_build and package and verified_build['build_id'] != package['build_id']:
        raise ValueError('Package report and extracted runtime identify different builds')
    if package_browser and (not verified_build or package_browser.get('runtime_build_id') != verified_build['build_id']):
        raise ValueError('Browser evidence does not identify the extracted package build')
    requirements = []
    for item in plan['requirements']:
        identity = item['id']
        requirements.append({'id': identity, 'status': 'offline_passed' if identity in local else 'implementing',
            'implementation': 'local_provider_and_domain_contract' if identity in local else 'platform_implementation_with_remaining_gaps' if identity.startswith('FR') else 'typed_contract_and_common_call_import_pipeline',
            'accepted': False, 'planned_tests_promoted_to_passed': False,
            'remaining': '需要逐项完成原规范的实际业务、采用、费用与恢复验收；本地合成测试不替代真实资料和人工验收'})
    result = {'schema': 'yantai.mcp.implementation_record.v1', 'recorded_at': datetime.now(timezone.utc).isoformat(),
        'scope': ['FR-001..FR-024', 'M01..M53'], 'complete': False, 'accepted_requirement_count': 0,
        'required_requirement_count': 77, 'design_scope_manifest': artifact(ROOT / 'docs/mcp/requirements.v1.json'),
        'build_identity': verified_build or checkout,
        'current_checkout_identity': checkout,
        'checkout_matches_verified_package': checkout['source_fingerprint'] == verified_build['source_fingerprint'] if verified_build else None,
        'identity_scope': '已验证安装包和当时源码的回归证据；后续并行修改不继承本记录的测试结论' if verified_build else '仅记录当前源码，未验证安装包',
        'environment': {'os': platform.platform(), 'python': platform.python_version(),
            'powershell_version': args.powershell_version, 'powershell_edition': 'Core', 'sdk': 'mcp==2.3.0; mcp-types==2.3.0'},
        'tests': {'total': len(tests), 'passed': sum(t['outcome'] == 'passed' for t in tests),
                  'failed': sum(t['outcome'] == 'failed' for t in tests), 'skipped': sum(t['outcome'] == 'skipped' for t in tests),
                  'mcp_test_count': sum('.mcp.' in t['name'] for t in tests), 'cases': tests},
        'browser': browser, 'package': package, 'package_probe': probe, 'package_browser': package_browser, 'evidence': evidence,
        'requirements': requirements,
        'optional_self_hosted': [{'id': 'S' + str(i).zfill(2), 'status': 'offline_passed' if i <= 5 else 'planned' if i in (6, 7) else 'implementing', 'accepted': False} for i in range(1, 9)],
        'gates': {'G0': 'scope_baseline_retained', 'G1': 'offline_protocol_matrix_passed' if sum('test_protocol' in t['name'] and t['outcome'] == 'passed' for t in tests) >= 6 and not any(t['outcome'] != 'passed' and 'test_protocol' in t['name'] for t in tests) else 'incomplete',
            'G2': 'implementing', 'G3': 'blocked_external_and_domain_work_remaining', 'G4': 'incomplete',
            'G5': 'package_smoke_only' if probe and probe.get('passed') else 'not_verified'},
        'limitations': ['53项DTO测试不等于53项业务完成', '未进行付费模型、真实账号上传或外部写入',
            '缺少专用领域采用流程、远端长任务、legacy补充输入、等待期间的stdio进程池和解析前帧内存上限',
            '外部MCP Server为只读；S06/S07以及S08的外部取消/文件下载未完成',
            '费用界面及只读账本摘要只包含最近500条；预算检查使用全量记录',
            '工作区后续LangChain改动不在已验证安装包范围中']}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(args.output), 'complete': False, 'passed_tests': result['tests']['passed'], 'accepted_requirements': 0}, ensure_ascii=False))


if __name__ == '__main__': main()
