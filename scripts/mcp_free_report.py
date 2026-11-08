"""Generate a factual free-provider matrix; planned cases never become evidence."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import runpy
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
runpy.run_path(str(ROOT/'runner.py'), run_name='mcp_report_runtime')
from app.mcp_integration import adapters, provider_manifest, business_catalog

GROUPS = {
 'test_local_file_approval_and_escape_rejection': ['M01'],
 'test_webdav_snapshots_standard_candidates_and_real_metadata_differences': ['M02', 'M10', 'M11', 'M13'],
 'test_real_chromium_dynamic_snapshot_registered_interaction_and_local_webpage': ['M03', 'M37', 'M53'],
 'test_pdf_text_and_ooxml_table_candidates_use_bundled_free_engines': ['M04', 'M05'],
 'test_rule_candidate_adoption_has_source_and_remains_unpublished': ['M06'],
 'test_public_template_search_fulltext_and_status_have_actual_sources': ['M07', 'M09', 'M12', 'M41'],
 'test_rule_source_comparison_namespace_query_git_and_mentor_candidates': ['M08', 'M16', 'M35', 'M39'],
 'test_local_business_providers_use_real_terms_memory_passages_ledger_and_products': ['M14', 'M17', 'M18', 'M51', 'M52'],
 'test_typed_term_adoption_is_real_and_replay_safe': ['M15'],
 'test_research_candidates_remain_extractive_and_exact_edit_uses_revision_gates': ['M19', 'M20', 'M21', 'M22', 'M23', 'M24'],
 'test_annotations_adopt_into_reader_and_stats_query_real_csv': ['M25', 'M32'],
 'test_external_memory_and_skill_have_dedicated_adoption': ['M26', 'M27'],
 'test_symbolic_calculation_never_executes_code': ['M28'],
 'test_canvas_compute_run_ci_export_and_automation_are_real_records': ['M29', 'M31', 'M33', 'M34', 'M36', 'M42', 'M49'],
 'test_paid_contract_is_demo_only_and_cannot_be_adopted_or_networked': ['M30', 'M40'],
 'test_statistical_recipe_adopts_a_recomputed_domain_object': ['M38'],
 'test_versioned_bibliography_previews_report_real_missing_fields': ['M44'],
 'test_approved_export_upload_and_sync_preserve_remote_conflicts': ['M45', 'M46'],
 'test_encrypted_webdav_round_trip_precise_approval_conflict_and_fork_restore': ['M47'],
 'test_board_task_stores_due_date_separately_and_write_replay_is_safe': ['M48'],
 'test_cost_summary_is_full_history_with_paginated_entries': ['M50'],
}
DENIAL = ['test_cross_project_and_unapproved_tool_never_create_call', 'test_source_permissions_and_cached_results_rechecked', 'test_free_provider_rejects_secrets_and_nonzero_pricing']
RECOVERY = ['test_crash_after_durable_response_recovers_without_another_send', 'test_transfer_and_gc_preserve_mcp_blobs_restore_disables_calls_and_keeps_raw_bytes']
OPTIONAL = {
 'M04': '文本PDF已验证；扫描页OCR取决于本机OCR引擎和语言包，未以真实扫描资料验收。',
 'M05': '验证OOXML文字、嵌入对象和表格候选；不承诺通用Office视觉等价转换或自动续表判定。',
 'M10': '合成OpenAlex网关已验证；官方免费API的账号/额度政策需按部署时规则配置。',
 'M19': '默认提取式方案已验证；Ollama仅验证本机协议适配，未安装真实生成模型。',
 'M20': '默认确定性提纲已验证；生成式模式需本机Ollama及模型。',
 'M22': '默认章节版本/缺正文检查已验证；生成式统稿需本机模型。',
 'M23': '作者精确编辑及版本/段落锁已验证；模型润写需本机模型。',
 'M24': '提取式回答已验证；生成式回答需本机模型。',
 'M34': '固定配方已验证；任意Python/R的Docker引擎、固定镜像和容器产物未在本机运行验收。',
 'M42': '原PDF及PDFium页面渲染已验证；LibreOffice未安装，转换驱动未实机验收。',
 'M43': '免费TeX驱动与资源限制已实现；Tectonic缓存/TeX容器未安装，编译正向结果未验收。',
 'M44': '本地标准版本预览与缺失字段已验证；CSL是版本化下载接口，不宣称使用该外部样式完成渲染。',
}


def evidence(path):
    path = Path(path).resolve()
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('--junit', action='append', default=[], type=Path)
    cli.add_argument('--browser', type=Path)
    cli.add_argument('--package-report', type=Path)
    cli.add_argument('--package-probe', type=Path)
    cli.add_argument('--public-probe', type=Path)
    args = cli.parse_args()
    cases = {}
    for path in args.junit:
        for case in ET.parse(path).findall('.//testcase'):
            name = case.get('classname') + '.' + case.get('name')
            cases[name] = {'name': name, 'passed': not any(case.find(tag) is not None for tag in ('failure', 'error', 'skipped')), 'seconds': float(case.get('time', '0'))}
    def matched(names): return [case for name, case in cases.items() if any(name.rsplit('.', 1)[-1].split('[')[0] == candidate for candidate in names)]
    rows = []
    for identity, contract in adapters.CONTRACTS.items():
        names = [name for name, identities in GROUPS.items() if identity in identities]
        positive = matched(names)
        # M30 and M40 share a parametrized test; select the correct actual case.
        if identity in ('M30', 'M40'): positive = [case for case in positive if identity in case['name']]
        rows.append({'id': identity, 'title': business_catalog.BUSINESS[identity]['title'], **provider_manifest.manifest(identity),
            'input_schema': contract['input_schema'], 'output_schema': contract['output_schema'],
            'positive_evidence': positive, 'shared_denial_evidence': matched(DENIAL), 'shared_recovery_evidence': matched(RECOVERY),
            'status': 'demo_verified' if identity in ('M30', 'M40') and positive and all(c['passed'] for c in positive) else 'local_or_synthetic_positive_verified' if positive and all(c['passed'] for c in positive) else 'implementation_requires_positive_evidence',
            'boundary': OPTIONAL.get(identity, '本地合成资料/本机服务验证；第三方真实账号与部署环境需另行验收。'),
            'end_to_end_all_environments_accepted': False})
    matrix = {'schema': 'yantai.mcp.free_provider_matrix.v1', 'scope': 'M01..M53', 'provider_count': len(rows), 'paid_live_enabled': False,
              'interpretation': '测试用例来自实际JUnit。共享拒绝/恢复证据验证统一平台，不替代每个提供方的独立领域验收。', 'providers': rows}
    folder = ROOT/'docs/mcp'; folder.mkdir(exist_ok=True)
    (folder/'free-provider-matrix.v1.json').write_text(json.dumps(matrix, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    paths = [*args.junit, *[p for p in (args.browser, args.package_report, args.package_probe, args.public_probe) if p]]
    record = {'schema': 'yantai.mcp.free_implementation.v1', 'recorded_at': datetime.now(timezone.utc).isoformat(),
        'scope': '免费实现与合成环境验收；付费服务为零调用Demo', 'all_original_gates_complete': False,
        'tests': {'total': len(cases), 'passed': sum(c['passed'] for c in cases.values()), 'nonpassed': sum(not c['passed'] for c in cases.values()), 'cases': list(cases.values())},
        'business_positive_evidence_count': sum(bool(r['positive_evidence']) and all(c['passed'] for c in r['positive_evidence']) for r in rows),
        'evidence': [evidence(p) for p in paths], 'matrix': evidence(folder/'free-provider-matrix.v1.json'),
        'paid_calls': 0, 'third_party_real_account_acceptance': False, 'public_domain_deployed': False,
        'optional_runtimes': {'docker_engine': 'not_running', 'ollama_model': 'not_installed', 'libreoffice': 'not_installed', 'tectonic_or_tex_image': 'not_installed'},
        'remaining_environment_acceptance': OPTIONAL}
    for key, path in [('browser', args.browser), ('package', args.package_report), ('package_probe', args.package_probe), ('public_probe', args.public_probe)]:
        if path: record[key] = json.loads(path.read_text(encoding='utf-8-sig'))
    (folder/'free-implementation-record.v1.json').write_text(json.dumps(record, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps({'passed': record['tests']['passed'], 'providers': len(rows), 'positive_evidence_count': record['business_positive_evidence_count'], 'all_original_gates_complete': False}))


if __name__ == '__main__': main()
