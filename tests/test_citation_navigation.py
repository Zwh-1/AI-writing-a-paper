"""Regression: bibliography citations must be clickable elements, not fields."""
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app import delivery_guard
from app.docx_references import (bookmark_reference, ensure_citation_links,
                                 navigation_report, reference_anchor)


def _doc(tmp_path, body, count=2):
    doc = Document()
    doc.add_paragraph(body)
    for i in range(1, count + 1):
        para = doc.add_paragraph('[%d] 作者%d. 题名[J]. 期刊, 2023.' % (i, i))
        bookmark_reference(para, 'rid-%d' % i)
    path = tmp_path / 'bibliography.docx'
    doc.save(path)
    return path


def test_inline_numeric_labels_are_wrapped_as_element_links(tmp_path):
    path = _doc(tmp_path, '这是正文末尾的引用[1]，后面还有第二个[2]。')
    assert navigation_report(path)['citation_links'] == 0
    report = ensure_citation_links(path)
    assert report['wrapped_element_links'] == 2
    after = navigation_report(path)
    assert after['element_links'] == 2
    assert after['field_links'] == 0
    assert after['dangling_targets'] == []


def test_wps_field_link_is_normalized_to_element(tmp_path):
    path = _doc(tmp_path, '正文没有引用标记。')
    doc = Document(path)
    para = doc.add_paragraph()
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), 'HYPERLINK \\l "%s"' % reference_anchor('rid-1'))
    run = OxmlElement('w:r')
    text = OxmlElement('w:t')
    text.text = '[1]'
    run.append(text)
    field.append(run)
    para._p.append(field)
    doc.save(path)
    assert navigation_report(path)['field_links'] >= 1
    ensure_citation_links(path)
    after = navigation_report(path)
    assert after['field_links'] == 0
    assert after['element_links'] >= 1


def test_finalize_removes_author_year_mix_and_restores_navigation(tmp_path):
    path = _doc(tmp_path, '武鹏伟（2023）针对招聘场景提出方案[1]。')
    dst = tmp_path / 'final.docx'
    delivery_guard.finalize_docx(path, dst, harden=False, resolve_pages=False)
    nav = navigation_report(dst)
    assert nav['author_year_style_occurrences'] == 0
    assert nav['element_links'] >= 1
    text = '\n'.join(p.text for p in Document(dst).paragraphs)
    assert '武鹏伟（2023）' not in text
    assert '武鹏伟' in text


def test_check_docx_exposes_citation_audit_without_changing_counts(tmp_path):
    path = _doc(tmp_path, '正文引用[1]。')
    before = delivery_guard.check_docx(path)
    assert before['citation_audit']['links_present'] is False
    ensure_citation_links(path)
    after = delivery_guard.check_docx(path)
    assert after['citation_audit']['links_present'] is True
    assert after['citation_audit']['dangling_targets'] == []
    assert after['fail'] == before['fail']
