# -*- coding: utf-8 -*-
"""Regression tests for demand-driven diagram selection.

The defect being guarded against: chapter numbers used to decide the diagram
type (ch.3 module / ch.4 architecture / ch.5 call structure / ch.6 assertion
organisation), leaving the thesis with only four kinds of figure.
"""
import copy

import pytest

from test_writing_agent import env  # noqa: F401

from app import chapter_materials
from app import chapter_visual_plans as plans
from app import db
from app import project_structures as structures
from app import visual_balance as vb
from app import visual_demand as demand
from app import writing_visual_policy as policy
from app.paper_visuals import KINDS, validate_spec
from app.writing_agent import repository
from app.writing_agent.common import state, update_state
from tests.test_visual_balance import _materials


_SOL = '''contract IssuerRegistry {
  function setIssuer(address who, bool ok) external {
    require(active[msg.sender], "issuer not active");
    active[who] = ok;
  }
}
contract EvolutionSBT {
  function mint(address to, uint256 id) external {
    issuerRegistry.setIssuer(to, true);
    _mint(to, id);
  }
}
'''
_CIRCOM = '''template GradeThreshold() {
  signal input grade;
  signal input threshold;
  signal output passed;
  component lt = LessThan(8);
  passed <== lt.out;
}
'''
_TS = '''export class CredentialService {
  private repository: Repo;
  async issue(id: string) {
    if (!id) { throw new Error("missing id"); }
    const record = await prisma.credentials.create({ data: { id } });
    return record;
  }
}
const ROLE_LABEL = "管理员";
'''


def _domain_facts():
    rows = []
    for text, path in ((_SOL, 'contracts/contracts/core/credential/EvolutionSBT.sol'),
                       (_CIRCOM, 'circuits/src/grade_threshold.circom'),
                       (_TS, 'backend/src/services/CredentialService.ts')):
        for row in structures.domain_facts(text, path):
            rows.append({**row, 'id': 'df%d' % len(rows),
                         'evidence_ids': ['e%d' % len(rows)]})
    return rows


def _rich(hint=''):
    materials = _materials()
    materials['domain_facts'] = _domain_facts()
    materials['demand_hint'] = hint
    return materials


def _section(kind='system_design', goal='按已确认规则组织本节内容，材料不足时列出缺口。'):
    return {'kind': kind, 'title': '', 'goal': goal}


def _diagram_kinds(built):
    return {row['spec']['kind'] for row in built
            if row['spec']['kind'] != 'three_line_table'}


def test_catalog_covers_every_supported_diagram_kind():
    assert set(demand.DIAGRAM_KINDS) == set(KINDS) - {'three_line_table'}
    assert len(demand.DIAGRAM_KINDS) == 11
    # The catalogue must not secretly reintroduce a chapter -> kind mapping.
    for row in demand.CATALOG:
        assert 'chapter' not in row and 'section_kind' not in row


def test_explicit_aliases_recognise_all_diagram_kinds():
    for kind, row in demand.BY_KIND.items():
        for alias in row['aliases']:
            assert kind in demand.explicit_kinds('本节需要一张' + alias), (kind, alias)


def test_chapter_number_never_decides_diagram_kinds():
    materials = _rich()
    selections = [demand.select(_section(kind), materials)['kinds']
                  for kind in ('requirements', 'system_design', 'implementation', 'results')]
    assert all(value == selections[0] for value in selections)
    built_kinds = [_diagram_kinds(plans.build(_section(kind), copy.deepcopy(materials)))
                   for kind in ('requirements', 'system_design', 'implementation', 'results')]
    assert all(value == built_kinds[0] for value in built_kinds)


def test_different_demands_produce_different_diagram_sets():
    materials = _rich()
    hints = ('解释合约调用与零知识证明电路', '说明角色用例与判断流程',
             '描述类结构、分层架构与模块划分', '分析数据流与调用时序')
    results = [set(demand.select(_section(), {**materials, 'demand_hint': hint})['kinds'])
               for hint in hints]
    assert len({frozenset(value) for value in results}) >= 3
    assert any('contract_interaction' in value and 'circuit' in value for value in results)
    assert any('use_case' in value and 'flowchart' in value for value in results)


def test_every_diagram_kind_can_be_built_from_real_materials():
    cases = {
        'use_case': '请画用例图说明角色与权限',
        'flowchart': '请画流程图说明校验分支',
        'sequence': '请画时序图说明调用顺序',
        'data_flow': '请画数据流图说明数据流向',
        'architecture': '请画分层架构图说明系统结构',
        'module': '请画功能模块图说明模块划分',
        'class_diagram': '请画类图说明类结构',
        'contract_interaction': '请画合约交互图说明链上链下调用',
        'circuit': '请画电路设计图说明零知识约束',
    }
    seen = set()
    for expected, hint in cases.items():
        built = plans.build(_section(), _rich(hint))
        kinds = _diagram_kinds(built)
        assert expected in kinds, (expected, kinds)
        seen |= kinds
        for row in built:
            validate_spec(copy.deepcopy(row['spec']))
            if row['spec']['kind'] != 'three_line_table':
                assert row.get('demand_driven')
    # The generic composition diagram is the fallback when no richer kind fits.
    bare = _materials()
    bare['domain_facts'] = []
    bare['frontend_pages'] = []
    bare['api_routes'] = []
    bare['database_tables'] = []
    bare['demand_hint'] = ''
    fallback = plans.build(_section('results'), bare)
    assert 'structure' in _diagram_kinds(fallback)
    seen |= {'structure'}
    # er is produced by the existing foreign-key builder, not the catalogue.
    assert set(demand.DIAGRAM_KINDS) - seen == {'er'}


def test_missing_facts_are_gaps_not_fabricated_figures():
    materials = _materials()
    materials['domain_facts'] = []
    hint = '请画合约交互图说明链上链下调用'
    report = demand.select(_section(), {**materials, 'demand_hint': hint})
    assert any(gap['diagram_kind'] == 'contract_interaction' for gap in report['gaps'])
    built = plans.build(_section(), {**materials, 'demand_hint': hint})
    assert 'contract_interaction' not in _diagram_kinds(built)
    assert all('虚构' not in row['spec']['title'] for row in built)


def test_findings_recognise_every_explicit_diagram_kind():
    for kind, row in demand.BY_KIND.items():
        if kind == 'er':
            continue
        alias = row['aliases'][0]
        materials = {'visual_plans': [
            {'id': 'p1', 'group': 'api', 'spec': {'kind': kind, 'title': '示例'},
             'terms': ['示例'], 'evidence_ids': [], 'paragraph_task': '解释'}]}
        candidate = {'paragraphs': [{'text': '本段解释示例节点与关系。',
                                     'visual_plan_ids': ['p1'], 'evidence_ids': [],
                                     'project_material_ids': []}], 'visuals': []}
        context = {'operation': 'generate', 'chapter_materials': materials,
                   'instruction': '请画' + alias}
        found = plans.findings(_section(), candidate, context)
        assert not any(item.get('method') == 'explicit_visual_requirement'
                       for item in found), alias


def test_domain_facts_are_source_bound_and_ignore_comments():
    text = ('// contract FakeContract { function fake() external {} }\n'
            'contract RealContract { function mint(address to) external {} }')
    rows = structures.domain_facts(text, 'contracts/contracts/RealContract.sol')
    assert any(row['name'] == 'RealContract.mint' for row in rows)
    assert not any('FakeContract' in row['name'] for row in rows)
    assert all(row['source_start'] < row['source_end'] <= len(text) for row in rows)


def test_guidance_for_a_diagram_kind_is_not_chapter_filtered():
    whole = policy.guidance('circuit')
    assert '每章至少两张图' in whole
    assert '不按章节号' in whole
    assert '第五章' in whole  # chapter-specific prose is kept for every kind
    chapter_only = policy.guidance('implementation')
    assert '第五章' in chapter_only and '第三章' not in chapter_only


def test_collect_on_real_solidity_and_circom_sources_yields_multiple_kinds(env):
    """End-to-end: real source files -> registered facts -> demanded diagrams."""
    ddl = ('CREATE TABLE students (id INT NOT NULL PRIMARY KEY, name VARCHAR(80));\n'
           'CREATE TABLE credentials (id INT NOT NULL PRIMARY KEY, student_id INT, '
           'FOREIGN KEY (student_id) REFERENCES students(id));\n')
    files = {
        'backend/schema.sql': ddl,
        'backend/src/routes/credentials.ts': "router.post('/credentials', createCredential);\n",
        'frontend/src/app/student/credentials/page.tsx':
            'import CredentialView from "@/features/CredentialView";\nexport default CredentialView;\n',
        'frontend/src/features/CredentialView.tsx':
            'export default function CredentialView() { '
            'return <form><h1>凭证申请</h1><button>提交申请</button></form>; }',
        'contracts/contracts/core/credential/EvolutionSBT.sol': _SOL,
        'circuits/src/grade_threshold.circom': _CIRCOM,
        'backend/src/services/CredentialService.ts': _TS,
    }
    for name, text in files.items():
        path = env['root'] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    snapshot = repository.capture(env['pid'], env['binding']['id'])
    update_state(env['pid'], state(env['pid'])['revision'], target_snapshot_id=snapshot['id'])
    paths = [row['relative_path'] for row in db.rows(
        'SELECT relative_path FROM repository_snapshot_files WHERE snapshot_id=?', (snapshot['id'],))]
    materials, items = chapter_materials.collect(
        env['pid'], snapshot['id'],
        {'kind': 'system_design', 'title': '第四章 系统设计',
         'goal': '按已确认规则组织本节内容，材料不足时列出缺口。'},
        paths, query='合约调用与零知识电路', max_bytes=40000, max_ranges=30)
    categories = {fact['category'] for fact in materials['domain_facts']}
    assert {'contract', 'circuit'} <= categories
    provided = {row['id'] for row in items}
    assert all(set(plan['evidence_ids']) <= provided for plan in materials['visual_plans'])
    kinds = {plan['spec']['kind'] for plan in materials['visual_plans']
             if plan['spec']['kind'] != 'three_line_table'}
    assert len(kinds) >= 3
    assert 'contract_interaction' in kinds and 'circuit' in kinds
    for plan in materials['visual_plans']:
        validate_spec(copy.deepcopy(plan['spec']))


def test_visual_balance_flags_a_single_kind_manuscript():
    rows = [{'kind': 'figure', 'chapter': i, 'label': '图%d-1' % i,
             'caption': '系统分层架构', 'diagram_type': 'architecture'}
            for i in range(3, 6)]
    snapshots = [{'section': {'kind': kind}, 'document': {'content': []}}
                 for kind in ('requirements', 'system_design', 'implementation')]
    findings = vb.node_balance_findings(rows, snapshots)
    assert any(item['code'] == 'FIGURE_KIND_DIVERSITY' for item in findings)
    varied = [dict(row, diagram_type=kind) for row, kind in
              zip(rows, ('architecture', 'sequence', 'contract_interaction'))]
    assert not any(item['code'] == 'FIGURE_KIND_DIVERSITY'
                   for item in vb.node_balance_findings(varied, snapshots))
