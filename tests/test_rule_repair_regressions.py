from docx import Document
from docx.oxml.ns import qn
from app.format_rule_styles import compile_rule
from app.format_sections import new_numbered_section,numbering,balanced_cover_title,native_heading_numbering
from app import delivery_guard


def test_published_arabic_heading_rule_uses_native_multilevel():
    rule={'statement':'摘要不上目录，标题统一是阿拉伯数字（空格）标题名。','scope':'global'}
    assert compile_rule(rule)['document']['heading_numbering']=='native_multilevel'


def test_numbering_restart_starts_on_its_own_page_without_manual_break():
    doc=Document();doc.add_paragraph('封面')
    section=new_numbered_section(doc);numbering(section,'upperRoman')
    doc.add_paragraph('摘要')
    body=new_numbered_section(doc);numbering(body,'decimal')
    doc.add_paragraph('正文')
    assert not doc.element.body.findall('.//'+qn('w:br'))
    assert all(s._sectPr.find(qn('w:type')).get(qn('w:val'))=='nextPage' for s in doc.sections[1:])
    assert [s._sectPr.find(qn('w:pgNumType')).get(qn('w:fmt')) for s in doc.sections[1:]]==['upperRoman','decimal']


def test_subordinate_native_headings_restart_with_parent():
    doc=Document();identifier=native_heading_numbering(doc)
    root=doc.part.numbering_part.element
    last=root.findall(qn('w:abstractNum'))[-1]
    assert [level.find(qn('w:lvlRestart')).get(qn('w:val')) for level in last.findall(qn('w:lvl'))[1:]]==['1','2']


def test_cover_balances_long_chinese_title_without_losing_characters():
    title='基于可进化灵魂绑定代币的高校学生成长档案平台设计与实现'
    result=balanced_cover_title(title,150,16)
    assert ''.join(result.splitlines())==title
    assert len(result.splitlines())==2 and min(map(len,result.splitlines()))>5


def test_export_keeps_evidence_limit_and_reports_empty_reference():
    text='未提供执行记录，不能声称测试通过。本章没有可报告的测量值。'
    assert delivery_guard.sanitize_text(text)[0]==text
    assert delivery_guard.FORBIDDEN.search('见下文（见）')
    assert not delivery_guard.FORBIDDEN.search(text)


def test_candidate_review_and_export_use_identical_artifact_guards():
    from app.paper_review_checks import DELIVERY_ARTIFACT
    assert DELIVERY_ARTIFACT is delivery_guard.FORBIDDEN
    assert not DELIVERY_ARTIFACT.search('未提供执行记录，不能声称测试通过。本章没有可报告的测量值。')
    assert DELIVERY_ARTIFACT.search('流程见（见）。')
    assert DELIVERY_ARTIFACT.search('页码待更新')


def test_writer_and_reviewer_keep_substantive_evidence_limits():
    from app.writing_agent import prompts
    assert '研究范围、证据限制与尚无运行记录是实质学术信息' in prompts.BOUNDARY
    assert '原型设计、源码分析或测试定义已完成，与测试尚未执行属于不同对象' in prompts.COHERENCE
    assert '这类自曝式表述' not in prompts.BOUNDARY


def test_visual_summary_retains_original_chapter_quantity_scope():
    from app.writing_visual_policy import summary
    text=summary()
    assert '第三至第六章每章至少两张图' in text
    assert '不把第三至第六章的数量下限扩大到这些章节' in text
    assert '与发布规则包的modality分别标注' in text
