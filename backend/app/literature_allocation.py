"""Deterministic, auditable allocation of the project bibliography to sections.

The writing context used to expose only references whose ``file_id`` happened to
be hit by the *current section's* evidence. A 31-item bibliography therefore
collapsed to five usable IDs and the exported reference list had five entries.

This module builds a stable plan that covers every registered reference:
obvious topical matches go to their natural chapter, the remainder are spread
by chapter capacity so the union always equals the full bibliography. The plan
is pure data (no model call), so it can be inspected, diffed and tested.
"""
import json
import re
from collections import OrderedDict

# Chapter capacities are a planning hint, not a quota enforced on the prose.
# The literature review deliberately carries the largest share.
CAPACITY = {
    'introduction': 4,
    'literature': 12,
    'requirements': 3,
    'system_design': 4,
    'implementation': 4,
    'results': 2,
    'conclusion': 2,
}
DEFAULT_ORDER = [
    'introduction', 'literature', 'requirements', 'system_design',
    'implementation', 'results', 'conclusion',
]

TOPIC_HINTS = {
    'literature': [
        'survey', 'review', 'soulbound', 'sbt', 'decentralized society',
        'decentralized ident', 'verifiable cred', 'self-sovereign',
        'selective disclosure', '综述', '研究现状', '身份管理', '隐私保护',
    ],
    'introduction': [
        'education', 'academic', 'credential', '档案', '教育', '学分银行',
        '背景', 'challenges', 'opportunities',
    ],
    'requirements': [
        'requirement', 'student', 'learner', 'framework', 'platform',
        'credit bank', '学分', '学习者', '需求',
    ],
    'system_design': [
        'architecture', 'design', 'schema', 'taxonomy', 'interop',
        'cross-chain', '合约架构', '设计', '体系',
    ],
    'implementation': [
        'implement', 'smart contract', 'ipfs', 'storage', 'zero-knowledge',
        'zk', 'on-chain', '实现', '存证', '认证系统',
    ],
    'results': [
        'test', 'evaluation', 'performance', 'experiment', 'detection',
        'forgery', 'measurement', '检测', '测试', '评估',
    ],
    'conclusion': [
        'future', 'outlook', 'openid', 'digital credentials', 'anti-quantum',
        '展望', '趋势',
    ],
}


def _metadata(row):
    raw = row.get('metadata')
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}


def _searchable(meta):
    parts = [meta.get('title'), meta.get('journal'), meta.get('publisher'),
             meta.get('citation_raw'), meta.get('scope'), meta.get('type')]
    authors = meta.get('authors')
    if isinstance(authors, list):
        parts.extend(authors)
    elif authors:
        parts.append(authors)
    return ' '.join(str(p) for p in parts if p).lower()


def _sort_key(row, meta):
    """Recent first, then stable by id. Never depends on dict iteration order."""
    year = str(meta.get('year') or '')
    return (year.zfill(4)[::-1], str(row.get('id') or ''))


def allocate(sections, bibliography_rows):
    """Return ``{section_id: [reference_id, ...]}`` covering every row exactly once.

    ``sections`` is an iterable of mappings with at least ``id`` and ``kind``;
    ``bibliography_rows`` are bibliography table rows (id + metadata).
    Sections with unknown kinds are appended at the end with a small capacity.
    """
    body = [s for s in sections if str(s.get('kind')) in CAPACITY]
    # Keep the project's declared chapter order, not database row order.
    body.sort(key=lambda s: DEFAULT_ORDER.index(str(s['kind'])))
    if not body:
        return {}

    rows = list(bibliography_rows)
    scored = []
    for row in rows:
        meta = _metadata(row)
        text = _searchable(meta)
        best_kind, best_score = None, 0
        for kind, hints in TOPIC_HINTS.items():
            score = sum(1 for hint in hints if hint in text)
            if score > best_score:
                best_kind, best_score = kind, score
        scored.append({'row': row, 'meta': meta, 'preferred': best_kind,
                      'score': best_score, 'key': _sort_key(row, meta)})
    # Strong topical matches first; the rest are distributed by recency.
    scored.sort(key=lambda item: (-item['score'], item['key']))

    by_kind = {s['kind']: [] for s in body}
    capacities = {s['kind']: CAPACITY[s['kind']] for s in body}
    leftovers = []
    for item in scored:
        kind = item['preferred'] if item['score'] >= 2 else None
        if kind in by_kind and len(by_kind[kind]) < capacities[kind]:
            by_kind[kind].append(item['row']['id'])
        else:
            leftovers.append(item)

    # Fill remaining capacity round-robin, then overflow anything left into the
    # literature review so no reference is ever silently dropped.
    order = [s['kind'] for s in body]
    cursor = 0
    while leftovers and cursor < 10000:
        kind = order[cursor % len(order)]
        if len(by_kind[kind]) < capacities[kind]:
            by_kind[kind].append(leftovers.pop(0)['row']['id'])
        cursor += 1
        if all(len(by_kind[k]) >= capacities[k] for k in order):
            break
    for item in leftovers:
        by_kind['literature'].append(item['row']['id'])

    plan = OrderedDict((s['id'], by_kind[s['kind']]) for s in body)
    return plan


def coverage_report(bibliography_rows, cited_ids):
    """Compare the bibliography against the IDs actually cited in the text."""
    all_ids = [r['id'] for r in bibliography_rows]
    cited = set(cited_ids or [])
    uncovered = [rid for rid in all_ids if rid not in cited]
    return {
        'bibliography_total': len(all_ids),
        'cited_unique': len(cited & set(all_ids)),
        'coverage_ratio': round((len(all_ids) - len(uncovered)) / len(all_ids), 4) if all_ids else 1.0,
        'uncovered_reference_ids': uncovered,
        'uncovered_count': len(uncovered),
        'dangling_citation_ids': sorted(cited - set(all_ids)),
    }


def annotate(reference_rows, section_evidence_files, section_units=None,
              section_readings=None, plan_ids=None):
    """Attach an evidence level to each reference for the writing context.

    ``full_text``  : this section's evidence already contains source passages
                    for the reference, so concrete claims are allowed.
    ``bibliographic_only`` : the reference is registered with source material
                    in the library but not among this section's evidence; only
                    background/scope statements may cite it.

    Crucially, every registered reference is returned. The old code filtered
    this list down to the few IDs hit by the section's evidence, which is why
    a 31-item bibliography produced a five-entry reference list.
    """
    section_units = section_units or {}
    section_readings = section_readings or {}
    plan_ids = set(plan_ids or [])
    annotated = []
    for row in reference_rows:
        item = dict(row)
        meta = _metadata(row)
        item['metadata'] = meta
        fid = row.get('file_id')
        item['source_ids'] = list(section_evidence_files.get(fid, []))
        item['knowledge_unit_ids'] = list(dict.fromkeys(section_units.get(fid, [])))
        item['document_reading_ids'] = list(section_readings.get(fid, []))
        item['evidence_level'] = 'full_text' if fid in section_evidence_files else 'bibliographic_only'
        item['in_reference_plan'] = not plan_ids or row.get('id') in plan_ids
        annotated.append(item)
    return annotated
