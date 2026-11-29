"""Citation scope and punctuation regressions, from model contracts to exported files."""
from copy import deepcopy
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fastapi import HTTPException
from lxml import etree

from app import db, documents, tasks
from app.citation_placement import (candidate_location_problem, citation_offset,
                                   legacy_citation_content, normalize_document_citations)
from app.docx_references import (bookmark_reference, citation_link, ensure_citation_links,
                                 navigation_report, reference_anchor)
from app.export_checks import markdown_document
from app.writing_agent import drafting
from app import writing_evidence_quality as quality
from test_writing_evidence_quality import material, precise  # noqa: F401
from test_workbench import client, project, file, section  # noqa: F401


def _cite(ref):
    return {'type': 'citation', 'attrs': {'nodeId': 'node-' + ref, 'citationId': ref}}


def _visible(paragraph):
    return ''.join(t.text or '' for t in paragraph._p.iter(qn('w:t')))


@pytest.mark.parametrize(('claim', 'expected'), [
    ('文献支持的主张。', '文献支持的主张'),
    ('A supported claim.', 'A supported claim'),
    ('😀模块有独立职责；  ', '😀模块有独立职责'),
    ('数值为0.95。', '数值为0.95'),
])
def test_exact_claim_span_is_preserved_but_marker_precedes_punctuation(claim, expected):
    assert claim[:citation_offset(claim, 0, len(claim))] == expected


def test_old_single_sentence_remains_usable_without_paragraph_tail_citation():
    children = legacy_citation_content('已有研究提供依据。', [_cite('one')])
    assert children == [{'type': 'text', 'text': '已有研究提供依据'}, _cite('one'),
                        {'type': 'text', 'text': '。'}]
    assert candidate_location_problem({'paragraphs': [{'text': '已有研究提供依据。',
                                                      'reference_ids': ['one']}]}) is None


@pytest.mark.parametrize('paragraph', [
    {'text': '甲研究签发。乙研究核验。本文进行组合。', 'reference_ids': ['a', 'b']},
    {'text': '来源结论。本文自己的设计。', 'reference_ids': ['a']},
    {'text': '两篇文献支持同一结论。', 'reference_ids': ['a', 'b']},
    {'text': '甲研究签发。', 'reference_ids': ['a'],
     'claim_spans': [{'local_id': 'c', 'text': '甲研究签发。'}]},
])
def test_ambiguous_legacy_lists_require_explicit_claim_locations(paragraph):
    assert candidate_location_problem({'paragraphs': [paragraph]})


def test_normal_context_contract_rejects_missing_locations_and_keeps_raw_response():
    raw = db.dumps({'paragraphs': [{'text': '甲研究签发。乙研究核验。', 'reference_ids': ['a', 'b']}]})
    context = {'references': [{'id': 'a'}, {'id': 'b'}]}
    candidate, retained, error = tasks.candidate_for_context(raw, context)
    assert candidate is None and retained == raw
    assert '引用定位' in error and 'claim_spans' in error


def test_deepagent_does_not_silently_append_two_sources_to_a_whole_paragraph():
    data = {'paragraphs': [{'local_id': 'p', 'text': '甲研究签发。乙研究核验。',
                            'reference_ids': ['a', 'b']}]}
    with pytest.raises(HTTPException) as error:
        drafting.document(data, references=[{'id': 'a', 'source_ids': []},
                                             {'id': 'b', 'source_ids': []}])
    assert error.value.detail['code'] == 'CITATION_LOCATION_REQUIRED'


def test_precise_multisource_paragraph_survives_save_with_each_own_sentence(material, client):
    pid = material['pid']
    second = file(client, pid, '另一研究指出应限制授权范围，本文仅讨论接口边界。')
    source = db.one('SELECT * FROM sources WHERE file_id=?', (second['id'],))
    reference = client.post(f'/api/v1/projects/{pid}/references', json={
        'file_id': second['id'], 'metadata': {'title': '授权范围研究', 'year': '2024'}}).json()
    context = deepcopy(material['context'])
    context['sources'].append(dict(source));context['references'].append(reference)
    first_claim = '研究指出模块分层便于维护。'
    second_claim = '另一研究指出应限制授权范围。'
    text = first_claim + second_claim + '本文据此设计系统。'
    raw = {'text': text, 'claim_spans': [
        {'local_id': 'first', 'text': first_claim, 'source_ids': [material['sid']]},
        {'local_id': 'second', 'text': second_claim, 'source_ids': [source['id']]}],
        'citation_intents': [{'claim_id': 'first', 'reference_id': material['ref']},
                             {'claim_id': 'second', 'reference_id': reference['id']}]}
    result = quality.compile_paragraph(pid, raw, context)
    assert result['coverage_complete'] and not result['findings']
    children = result['node']['content']
    assert [n['type'] for n in children] == ['text', 'citation', 'text', 'citation', 'text']
    assert children[0]['text'] == first_claim[:-1]
    assert children[2]['text'] == '。' + second_claim[:-1]
    assert children[4]['text'] == '。本文据此设计系统。'
    assert [n['attrs']['citationId'] for n in children if n['type'] == 'citation'] == [material['ref'], reference['id']]
    saved = documents.save(db.one('SELECT * FROM sections WHERE id=?', (material['section'],)),
                           {'type': 'doc', 'content': [result['node']]}, None,
                           kind='accepted', citation_proposals=result['citation_proposals'])
    assert len(db.rows('SELECT * FROM citations WHERE revision_id=?', (saved['id'],))) == 2
    assert all(row['support'] == 'unknown' for row in db.rows('SELECT * FROM citations WHERE revision_id=?', (saved['id'],)))


def test_export_copy_moves_punctuation_not_sources_or_stored_evidence():
    original = {'type': 'doc', 'content': [{'type': 'paragraph', 'attrs': {'claimEvidence': [{'text': '旧主张。'}]},
        'content': [{'type': 'text', 'text': '第一句。最后一句。', 'marks': [{'type': 'italic'}]},
                    _cite('a'), _cite('b')]}]}
    before = deepcopy(original)
    rendered = normalize_document_citations(original)
    assert original == before
    content = rendered['content'][0]['content']
    assert content[0]['text'] == '第一句。最后一句'
    assert [n['attrs']['citationId'] for n in content if n['type'] == 'citation'] == ['a', 'b']
    assert content[-1] == {'type': 'text', 'text': '。', 'marks': [{'type': 'italic'}]}
    assert normalize_document_citations(rendered) == rendered


def test_markdown_uses_the_same_order_as_word():
    doc = {'type': 'doc', 'content': [{'type': 'paragraph', 'content': [
        {'type': 'text', 'text': '研究结论。'}, _cite('r')]}]}
    assert markdown_document(doc).strip() == '研究结论[cite:r]。'


def test_word_builder_places_cluster_before_period_preserving_superscript_and_targets(tmp_path):
    doc = Document();p = doc.add_paragraph();run = p.add_run('研究结论。');run.italic = True
    citation_link(p, 'a', '[1]', True);citation_link(p, 'b', '[2]', True)
    assert _visible(p) == '研究结论[1][2]。'
    assert p._p.xpath('./w:hyperlink/@w:anchor') == [reference_anchor('a'), reference_anchor('b')]
    assert len(p._p.xpath('./w:hyperlink//w:vertAlign[@w:val="superscript"]')) == 2
    assert p._p.xpath('./w:r[last()]/w:rPr/w:i')
    for ref in ['a', 'b']:bookmark_reference(doc.add_paragraph('书目'), ref)
    path = tmp_path / 'export.docx';doc.save(path)
    assert navigation_report(path, 2, 2)['citations_after_punctuation'] == 0


def test_field_normalization_also_repairs_period_order_and_is_idempotent(tmp_path):
    doc = Document();p = doc.add_paragraph('文献结论。')
    fld = OxmlElement('w:fldSimple');fld.set(qn('w:instr'), 'HYPERLINK \\l "' + reference_anchor('r') + '"')
    run = OxmlElement('w:r');t = OxmlElement('w:t');t.text = '[1]';run.append(t);fld.append(run);p._p.append(fld)
    bookmark_reference(doc.add_paragraph('[1] 来源'), 'r')
    path = tmp_path / 'field.docx';doc.save(path)
    assert ensure_citation_links(path)['punctuation_moves'] == 1
    assert _visible(Document(path).paragraphs[0]) == '文献结论[1]。'
    assert ensure_citation_links(path)['punctuation_moves'] == 0
    assert navigation_report(path, 1, 1)['citations_after_punctuation'] == 0


def test_repair_does_not_shift_across_a_hard_break():
    doc = Document();p = doc.add_paragraph('原句。');p.add_run().add_break()
    citation_link(p, 'r', '[1]', True)
    children = list(p._p)
    link = p._p.find(qn('w:hyperlink'))
    assert link.getprevious().xpath('./w:br')
