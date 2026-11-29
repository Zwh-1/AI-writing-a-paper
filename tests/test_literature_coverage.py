"""Regression: the full bibliography must reach the writer and be covered."""
import json

from app.literature_allocation import allocate, annotate, coverage_report, CAPACITY


SECTIONS = [
    {'id': 's_intro', 'title': '第一章 绪论', 'kind': 'introduction'},
    {'id': 's_lit', 'title': '第二章 相关技术与研究现状', 'kind': 'literature'},
    {'id': 's_req', 'title': '第三章 需求分析', 'kind': 'requirements'},
    {'id': 's_design', 'title': '第四章 系统设计', 'kind': 'system_design'},
    {'id': 's_impl', 'title': '第五章 系统实现', 'kind': 'implementation'},
    {'id': 's_test', 'title': '第六章 系统测试与结果分析', 'kind': 'results'},
    {'id': 's_end', 'title': '第七章 总结与展望', 'kind': 'conclusion'},
]


def _books(n=31):
    topics = [
        'Soulbound Token Certificate Verification System',
        'A survey on decentralized identifiers and verifiable credentials',
        'Blockchain-based framework for student records',
        'Smart contract architecture for education privacy',
        'Forgery detection using deep learning',
        '基于区块链的学分银行系统设计',
    ]
    return [
        {'id': 'ref-%02d' % i, 'file_id': 'file-%02d' % i,
         'metadata': json.dumps({'title': topics[i % len(topics)] + ' %d' % i,
                                 'authors': '作者%d' % i, 'year': str(2026 - i % 5),
                                 'type': 'J', 'scope': 'full_text'}, ensure_ascii=False)}
        for i in range(n)
    ]


def test_allocation_covers_every_reference_exactly_once():
    books = _books()
    plan = allocate(SECTIONS, books)
    assigned = [rid for ids in plan.values() for rid in ids]
    assert sorted(assigned) == sorted(b['id'] for b in books)
    assert len(assigned) == len(set(assigned))
    assert set(plan) == {s['id'] for s in SECTIONS}


def test_allocation_is_deterministic_and_capacity_aware():
    books = _books()
    assert allocate(SECTIONS, books) == allocate(SECTIONS, books)
    plan = allocate(SECTIONS, list(reversed(books)))
    assigned = [rid for ids in plan.values() for rid in ids]
    assert sorted(assigned) == sorted(b['id'] for b in books)
    assert len(plan['s_lit']) >= len(plan['s_test'])


def test_annotate_keeps_full_bibliography_and_marks_evidence_level():
    books = _books(31)
    section_files = {'file-00': ['src-1'], 'file-01': ['src-2']}
    result = annotate(books, section_files, {}, {}, ['ref-00', 'ref-01'])
    assert len(result) == 31
    by_id = {r['id']: r for r in result}
    assert by_id['ref-00']['evidence_level'] == 'full_text'
    assert by_id['ref-00']['source_ids'] == ['src-1']
    assert by_id['ref-05']['evidence_level'] == 'bibliographic_only'
    assert by_id['ref-05']['in_reference_plan'] is False
    assert by_id['ref-00']['in_reference_plan'] is True


def test_coverage_report_exposes_the_regression():
    books = _books(31)
    cited = ['ref-00', 'ref-01', 'ref-02', 'ref-03', 'ref-04']
    report = coverage_report(books, cited)
    assert report['bibliography_total'] == 31
    assert report['cited_unique'] == 5
    assert report['uncovered_count'] == 26
    assert report['coverage_ratio'] < 0.2
    assert 'ref-30' in report['uncovered_reference_ids']
    full = coverage_report(books, [b['id'] for b in books])
    assert full['coverage_ratio'] == 1.0 and full['uncovered_count'] == 0


def test_coverage_report_detects_dangling_citations():
    report = coverage_report(_books(3), ['ref-00', 'ghost'])
    assert report['dangling_citation_ids'] == ['ghost']
