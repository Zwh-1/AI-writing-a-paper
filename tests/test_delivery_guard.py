"""Regression tests for the submission-state delivery guard."""
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app import delivery_guard, documents, paper_review_checks


def test_sanitize_removes_draft_markers_and_literal_field_codes():
    text = '系统采用分层方案，运行效果【待补证据】；编号见表3- SEQ Table \\* ARABIC 1。'
    clean, removed = delivery_guard.sanitize_text(text)
    assert '【待补证据】' not in clean
    assert 'SEQ' not in clean and 'ARABIC' not in clean
    assert '表3-1' in clean
    assert removed


def test_sanitize_preserves_substantive_evidence_limits_and_neighbours():
    text = '本章给出凭证状态变化的静态依据。本章没有可报告的测量值。上述路径仍需日志核对。'
    clean, removed = delivery_guard.sanitize_text(text)
    assert '本章给出凭证状态变化的静态依据' in clean
    assert '仍需日志核对' in clean
    assert '没有可报告的测量值' in clean
    assert not removed


def test_check_text_detects_all_delivery_artifacts():
    text = '未提供执行记录；不能声称通过；PAGEREF _Toc1 \\h；页码待更新'
    hits = delivery_guard.check_text(text)
    assert not any('未提供执行记录' in h for h in hits)
    assert not any('不能声称' in h for h in hits)
    assert any('PAGEREF' in h for h in hits)
    assert any('页码待更新' in h for h in hits)


def test_scan_document_flags_heading_without_body():
    doc = documents.text_document('本章有完整正文，说明设计取舍。')
    doc['content'] += [
        {'type': 'heading', 'attrs': {'level': 2},
         'content': [{'type': 'text', 'text': '2.4 系统开发技术与研究切入点'}]},
    ]
    findings = delivery_guard.scan_document(doc)
    codes = {f['code'] for f in findings}
    assert 'heading_only_section' in codes
    assert all(f['severity'] == 'error' for f in findings)


def test_review_blocks_placeholders_and_heading_only_sections():
    doc = documents.text_document('正文说明具体机制，实测结果【待补证据】。')
    doc['content'].append({'type': 'heading', 'attrs': {'level': 2},
                           'content': [{'type': 'text', 'text': '5.5 AI辅助核验与实现边界'}]})
    items = [{'section_id': 's1', 'kind': 'body', 'title': '第五章 系统实现',
              'document': doc, 'text': documents.plain(doc), 'manifest': {}}]
    result = paper_review_checks.review({'paper_sections': items},
                                       [{'id': 's1', 'target_words': 200}], [])
    by_code = {f['code']: f for f in result['findings']}
    assert by_code['placeholder']['severity'] == 'error'
    assert by_code['heading_only_section']['severity'] == 'error'
    assert by_code['delivery_artifact']['severity'] == 'error'


def _build_defective_docx(path):
    doc = Document()
    doc.add_heading('目录', 1)
    doc.add_paragraph('绪论　页码待更新')
    doc.add_heading('第一章 绪论', 1)
    doc.add_paragraph('系统采用分层方案，运行效果【待补证据】，见表3- SEQ Table \\* ARABIC 1。')
    doc.add_heading('研究背景与问题', 2)
    doc.add_paragraph('研究背景的具体说明。')
    # A native auto-numbered heading: WPS/LibreOffice may not render numPr.
    heading = doc.add_heading('相关研究与不足', 2)
    ppr = heading._p.get_or_add_pPr()
    numpr = OxmlElement('w:numPr')
    for tag, value in (('ilvl', '1'), ('numId', '7')):
        child = OxmlElement('w:' + tag)
        child.set(qn('w:val'), value)
        numpr.append(child)
    ppr.append(numpr)
    doc.add_paragraph('相关研究的具体说明。')
    # A visible header on the first (cover) section.
    doc.sections[0].header.paragraphs[0].text = '江西软件职业技术大学毕业设计'
    doc.save(str(path))
    return doc


def test_check_docx_reports_defects(tmp_path):
    path = tmp_path / 'defective.docx'
    _build_defective_docx(path)
    report = delivery_guard.check_docx(path)
    keys = {c['key'] for c in report['checks']}
    assert 'no_draft_markers' in keys and 'no_literal_field_codes' in keys
    assert report['fail'] >= 2


def test_finalize_produces_clean_submission_copy(tmp_path):
    src = tmp_path / 'draft.docx'
    dst = tmp_path / 'submission.docx'
    _build_defective_docx(src)
    report = delivery_guard.finalize_docx(src, dst, harden=True, resolve_pages=False)
    assert report['generated'] if 'generated' in report else True
    assert dst.exists()
    # The canonical re-save must be loadable by any reader.
    Document(str(dst))
    with zipfile.ZipFile(dst) as archive:
        xml = archive.read('word/document.xml').decode('utf-8')
    assert '【待补证据】' not in xml
    assert 'SEQ Table' not in xml
    assert '页码待更新' not in xml
    after = delivery_guard.check_docx(dst)
    failed = {c['key'] for c in after['checks'] if c['result'] != 'pass'}
    assert 'no_draft_markers' not in failed
    assert 'no_literal_field_codes' not in failed
    assert 'no_unresolved_toc_pages' not in failed
    assert 'no_native_autonumbering_dependency' not in failed
    # Literal numbering and empty front-matter header.
    out = Document(str(dst))
    assert out.sections[0].header.paragraphs[0].text.strip() == ''
    assert any(p.text.startswith('第') and '章' in p.text
               for p in out.paragraphs if p.text.strip())


def test_numbering_uses_the_document_numbering_definition(tmp_path):
    """Style ids are numeric in real files, so level must come from numPr/ilvl
    and the literal number from the document's own lvlText."""
    from docx.oxml.ns import qn
    doc = Document()
    numbers = doc.part.numbering_part.element
    num = next(numbers.iter(qn('w:num')))
    num_id = num.get(qn('w:numId'))
    aid = num.find(qn('w:abstractNumId')).get(qn('w:val'))
    abstract = next(node for node in numbers.iter(qn('w:abstractNum'))
                    if node.get(qn('w:abstractNumId')) == aid)
    for lvl in abstract.iter(qn('w:lvl')):
        text = lvl.find(qn('w:lvlText'))
        if text is not None:
            text.set(qn('w:val'), '%1')
        start = lvl.find(qn('w:start'))
        if start is not None:
            start.set(qn('w:val'), '1')
    for title, ilvl in (('绪论', '0'), ('研究背景与意义', '1')):
        para = doc.add_paragraph(title, style='Heading 2' if ilvl == '1' else 'Heading 1')
        ppr = para._p.get_or_add_pPr()
        numpr = ppr.makeelement(qn('w:numPr'), {})
        ilvl_node = numpr.makeelement(qn('w:ilvl'), {qn('w:val'): ilvl})
        num_node = numpr.makeelement(qn('w:numId'), {qn('w:val'): num_id})
        numpr.append(ilvl_node)
        numpr.append(num_node)
        ppr.append(numpr)
        # Force a numeric style id, as Word/WPS writes it.
        pstyle = ppr.find(qn('w:pStyle'))
        pstyle.set(qn('w:val'), '4' if ilvl == '1' else '167')
    doc.save(tmp_path / 'numeric.docx')

    report = delivery_guard.finalize_docx(tmp_path / 'numeric.docx', tmp_path / 'out.docx',
                                          harden=True, resolve_pages=False)
    assert any('固化标题编号' in change for change in report['changes'])
    out = Document(str(tmp_path / 'out.docx'))
    texts = [p.text.strip() for p in out.paragraphs if p.text.strip()]
    assert '1 绪论' in texts
    assert '1.1 研究背景与意义' in texts


def test_captions_are_numbered_per_chapter(tmp_path):
    from app import visual_balance
    doc = Document()
    doc.add_paragraph('1 绪论', style='Heading 1')
    doc.add_paragraph('表 1 第一张表')
    doc.add_paragraph('2 系统设计', style='Heading 1')
    doc.add_paragraph('表 2 第二张表')
    doc.add_paragraph('图 1 一张配图')
    doc.save(tmp_path / 'captions.docx')
    changed = visual_balance.renumber_captions(Document(str(tmp_path / 'captions.docx')).element)
    assert changed == 3
    out = Document(str(tmp_path / 'captions.docx'))
    visual_balance.renumber_captions(out.element)
    texts = [p.text.strip() for p in out.paragraphs]
    assert '表1.1 第一张表' in texts
    assert '表2.1 第二张表' in texts
    assert '图2.1 一张配图' in texts
