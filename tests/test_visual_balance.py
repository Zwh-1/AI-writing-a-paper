# -*- coding: utf-8 -*-
"""Regression tests for figure/table balance and three-line table delivery."""
import copy
import io

import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

from app import visual_balance as vb
from app import chapter_visual_plans as plans


def _make_doc(tables=1, figures=0, grid=True, caption='表1-1 关键字段设计'):
    doc = Document()
    doc.add_paragraph('第一章 绪论')
    for i in range(tables):
        doc.add_paragraph(caption)
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = '字段'
        table.cell(0, 1).text = '类型'
        table.cell(1, 0).text = 'id'
        table.cell(1, 1).text = 'VARCHAR(36)'
        if grid:
            pr = table._tbl.tblPr
            borders = OxmlElement('w:tblBorders')
            for name in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
                e = OxmlElement('w:' + name)
                e.set(qn('w:val'), 'single')
                e.set(qn('w:sz'), '4')
                borders.append(e)
            pr.append(borders)
    for i in range(figures):
        # A drawing followed by a figure caption counts as a body figure.
        p = doc.add_paragraph()
        r = p.add_run('')
        drawing = OxmlElement('w:drawing')
        r._r.append(drawing)
        doc.add_paragraph('图%d-1 系统分层架构' % (i + 2))
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _report(data, tmp_path):
    path = tmp_path / 'sample.docx'
    path.write_bytes(data)
    return vb.check_docx(path)


def _key(report, key):
    return next(c for c in report['checks'] if c['key'] == key)


def test_full_grid_tables_are_reported_and_can_be_normalised(tmp_path):
    data = _make_doc(tables=2, figures=0, grid=True, caption='表1-1 已声明服务端路由与请求方式')
    report = _report(data, tmp_path)
    assert _key(report, 'three_line_tables')['result'] == 'fail'
    assert _key(report, 'caption_phrase')['result'] == 'fail'
    assert _key(report, 'figure_count')['result'] == 'fail'

    doc = Document(io.BytesIO(data))
    changed = vb.enforce_three_line_tables(doc)
    assert changed == 2
    assert vb.normalize_captions(doc.element) == 2
    buf = io.BytesIO()
    doc.save(buf)
    after = _report(buf.getvalue(), tmp_path)
    assert _key(after, 'three_line_tables')['result'] == 'pass'
    assert _key(after, 'caption_phrase')['result'] == 'pass'


def test_table_to_figure_ratio_has_no_upper_quota(tmp_path):
    sparse = _report(_make_doc(tables=6, figures=1), tmp_path)
    assert _key(sparse, 'figure_table_ratio')['result'] == 'pass'
    balanced = _report(_make_doc(tables=2, figures=2), tmp_path)
    assert _key(balanced, 'figure_table_ratio')['result'] == 'pass'


def test_duplicate_tables_are_detected(tmp_path):
    doc = Document()
    doc.add_paragraph('第三章 需求分析')
    for caption in ('表3-1 服务端路由与请求方式', '表5-1 核心接口与请求方式'):
        doc.add_paragraph(caption)
        t = doc.add_table(rows=2, cols=2)
        for i, row in enumerate((('请求方式', '路由片段'), ('POST', '/apply'))):
            for j, value in enumerate(row):
                t.cell(i, j).text = value
    buf = io.BytesIO(); doc.save(buf)
    report = _report(buf.getvalue(), tmp_path)
    assert _key(report, 'duplicate_tables')['result'] == 'fail'


def test_node_balance_findings_flag_a_table_only_manuscript():
    rows = [
        {'kind': 'table', 'chapter': 3, 'label': '表3-1', 'caption': '已声明服务端路由与请求方式'},
        {'kind': 'table', 'chapter': 4, 'label': '表4-1', 'caption': '字段设计'},
        {'kind': 'figure', 'chapter': 4, 'label': '图4-1', 'caption': '外键关系'},
    ]
    snapshots = [{'section': {'kind': k}, 'document': {'content': []}}
                 for k in ('introduction', 'literature', 'requirements',
                           'system_design', 'implementation', 'results', 'conclusion')]
    findings = vb.node_balance_findings(rows, snapshots)
    codes = {f['code'] for f in findings}
    assert 'VISUAL_BALANCE_RATIO' in codes or 'FIGURE_PER_CHAPTER' in codes
    assert 'CAPTION_PHRASE' in codes
    assert all(f['result'] == 'fail' for f in findings)
    assert all('section_id' in f and 'node_id' in f for f in findings)


def _materials():
    return {
        'snapshot_id': 'snap',
        'database_tables': [{'id': 'm1', 'name': 'sbt_records', 'evidence_ids': ['e1'],
                             'complete_definition': True, 'conflicting_definitions': False,
                             'primary_key': ['id'], 'unique_keys': [], 'foreign_keys': [],
                             'fields': [{'name': 'id', 'data_type': 'VARCHAR(36)',
                                         'constraints': ['PK'], 'default': None, 'comment': ''}]}],
        'frontend_pages': [{'id': 'm2', 'route': '/apply', 'labels': ['凭证申请'],
                            'components': [{'name': 'ApplyForm'}],
                            'api_calls': [{'symbol': 'apply'}, {'symbol': 'prepare'}],
                            'controls': [{'tag': 'input'}], 'evidence_ids': ['e2']},
                           {'id': 'm3', 'route': '/query', 'labels': ['凭证查询'],
                            'components': [{'name': 'QueryForm'}],
                            'api_calls': [{'symbol': 'query'}, {'symbol': 'list'}],
                            'controls': [{'tag': 'input'}], 'evidence_ids': ['e3']}],
        'api_routes': [{'id': 'm4', 'method': 'POST', 'route': '/apply', 'evidence_ids': ['e4']}],
        'test_cases': [{'id': 'm5', 'name': 'reject missing', 'assertions': ['toBe'],
                       'declared_mode': 'normal', 'evidence_ids': ['e5']}],
        'execution_records': [],
    }


def test_every_body_chapter_that_has_materials_gets_a_diagram_plan():
    from app.paper_visuals import validate_spec
    goal = '按已确认规则组织本节内容，材料不足时列出缺口。'
    titles = {'requirements': '第三章 需求分析', 'system_design': '第四章 系统设计',
              'implementation': '第五章 系统实现', 'results': '第六章 系统测试与结果分析'}
    for kind, title in titles.items():
        built = plans.build({'kind': kind, 'title': title, 'goal': goal}, _materials())
        assert built, kind
        assert any(p['spec']['kind'] != 'three_line_table' for p in built), \
            '%s produced tables only' % kind
        for plan in built:
            validate_spec(copy.deepcopy(plan['spec']))


def test_routing_table_is_not_duplicated_across_chapters():
    goal = '按已确认规则组织本节内容，材料不足时列出缺口。'
    titles = {'requirements': '第三章 需求分析', 'implementation': '第五章 系统实现'}
    produced = {}
    for kind, title in titles.items():
        built = plans.build({'kind': kind, 'title': title, 'goal': goal}, _materials())
        produced[kind] = [tuple(tuple(r) for r in p['spec'].get('rows', []))
                         for p in built if p['spec']['kind'] == 'three_line_table']
    overlap = set(produced['requirements']) & set(produced['implementation'])
    assert not overlap, 'routing table duplicated across chapters'


def test_test_result_column_has_no_audit_language():
    goal = '按已确认规则组织本节内容，材料不足时列出缺口。'
    built = plans.build({'kind': 'results', 'title': '第六章 系统测试与结果分析',
                         'goal': goal}, _materials())
    table = next(p for p in built if p['spec']['kind'] == 'three_line_table')
    assert all('未提供执行记录' not in cell for row in table['spec']['rows'] for cell in row)
    assert all(row[2] == '未执行' for row in table['spec']['rows'])


@pytest.mark.parametrize('custom',[False,True,'word_renumbered'])
@pytest.mark.parametrize('missing',[False,True])
def test_native_headings_count_figures_by_actual_chapter_range(tmp_path,custom,missing):
    doc=Document()
    if custom:
        from docx.enum.style import WD_STYLE_TYPE
        style=doc.styles.add_style('Paper Chapter Heading',WD_STYLE_TYPE.PARAGRAPH)
        style.base_style=doc.styles['Heading 1']
        if custom=='word_renumbered':style.element.set(qn('w:styleId'),'167')
    for index,title in enumerate(('绪论','技术','需求','设计','实现','测试','总结'),1):
        doc.add_paragraph(title,'Paper Chapter Heading') if custom else doc.add_heading(title,level=1)
        total={3:2,4:3,5:3,6:2}.get(index,0)
        if missing and index==5:total-=1
        for number in range(total):
            p=doc.add_paragraph();p.add_run()._r.append(OxmlElement('w:drawing'))
            doc.add_paragraph('图%d-%d 关系示意'%(index,number+1))
    buf=io.BytesIO();doc.save(buf);report=_report(buf.getvalue(),tmp_path)
    assert report['stats']['body_chapters']==7
    assert report['stats']['chapter_figures'][5]==(2 if missing else 3)
    assert _key(report,'figure_count')['result']==('fail' if missing else 'pass')
    assert _key(report,'figure_per_chapter')['result']==('fail' if missing else 'pass')
