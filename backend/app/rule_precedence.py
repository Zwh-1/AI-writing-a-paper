"""Explicit source precedence; scope, conditions and human decisions stay intact."""
from copy import deepcopy
from fastapi import HTTPException
from . import db, security

VERSION = 'rules.source-precedence.v1'


def decoded(value, default=None):
    return db.loads(value, default) if isinstance(value, str) else value if value is not None else default


def condition(rule):
    return decoded(rule.get('conditions', rule.get('condition_expression')), {})


def incompatible(a, b):
    if not a.get('rule_key') or (a['rule_key'], a['scope']) != (b.get('rule_key'), b['scope']): return False
    if decoded(a.get('value')) == decoded(b.get('value')): return False
    if not set(decoded(a.get('operations'), [])) & set(decoded(b.get('operations'), [])): return False
    ca, cb = condition(a), condition(b)
    if ca.get('op') == cb.get('op') == 'eq' and ca.get('field') == cb.get('field') and ca.get('value') != cb.get('value'): return False
    if a['checker'] in ('word_min', 'word_max', 'word_range') and b['checker'] in ('word_min', 'word_max', 'word_range'):
        def interval(r):
            v = decoded(r['value'])
            return (v['min'], v['max']) if r['checker'] == 'word_range' else (v, float('inf')) if r['checker'] == 'word_min' else (0, v)
        lo, hi = interval(a); other_lo, other_hi = interval(b)
        if max(lo, other_lo) <= min(hi, other_hi): return False
    return True


def policy(pid):
    return db.setting('rule_source_precedence:' + pid, {'schema': VERSION, 'revision': 0, 'priorities': []})


def resolve(pid, items):
    """Override only equally scoped, confirmed constraints from ranked files.

    No title/date heuristics; ties, manual rules and different applicability
    remain unresolved. An unreviewed candidate cannot override a confirmed rule.
    """
    selected = policy(pid)
    if not selected['priorities']: return deepcopy(items), []
    from .resource_refs import digest
    priorities = {r['file_id']: r for r in selected['priorities']}
    sources = {r['id']: r['file_id'] for r in db.rows("SELECT s.id,s.file_id FROM sources s JOIN files f ON f.id=s.file_id WHERE f.project_id=? AND f.active=1 AND f.role='rules'", (pid,))}
    def rank(rule):
        item = priorities.get(sources.get(rule.get('source_id')))
        return item['priority'] if item else None
    def eligible(rule):
        return rule.get('state') in ('confirmed', 'machine_verified') and rule.get('modality') in ('mandatory', 'recommended')
    ordered = sorted(items, key=lambda r: (-(rank(r) or 0), r['id']))
    decisions = []; removed = set()
    for a in ordered:
        if a['id'] in removed or not eligible(a) or rank(a) is None: continue
        for b in ordered:
            if a['id'] == b['id'] or b['id'] in removed or not eligible(b) or rank(b) is None or rank(a) <= rank(b): continue
            # Different scopes/conditions/operations or obligation strengths are
            # not substituted: that would remove requirements outside overlap.
            if (a['modality'] != b['modality'] or condition(a) != condition(b) or
                    set(decoded(a.get('operations'), [])) != set(decoded(b.get('operations'), [])) or not incompatible(a, b)): continue
            removed.add(b['id'])
            decisions.append({'rule_id': b['id'], 'preferred_rule_id': a['id'],
                'source_file_id': sources[b['source_id']], 'preferred_source_file_id': sources[a['source_id']],
                'reason': priorities[sources[a['source_id']]]['reason'], 'policy_revision': selected['revision']})
    result = []
    for item in items:
        if item['id'] in removed: continue
        row = deepcopy(item)
        row['source_precedence'] = {'policy_hash': digest(selected), 'overrides': [d for d in decisions if d['preferred_rule_id'] == row['id']]}
        result.append(row)
    return result, decisions


@db.atomic
def save(pid, body):
    security.require_project(pid)
    if not isinstance(body, dict) or set(body) != {'revision', 'priorities'} or type(body['revision']) is not int:
        raise HTTPException(422, '须提供当前版本与规则来源优先级列表')
    current = policy(pid)
    if body['revision'] != current['revision']: raise HTTPException(409, '来源优先级已更新，请重新加载后保存')
    rows = body['priorities']
    if not isinstance(rows, list) or len(rows) > 200: raise HTTPException(422, '规则来源最多200项')
    seen = set(); clean = []
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'file_id', 'priority', 'reason'} or not isinstance(row['file_id'], str) or row['file_id'] in seen or
                type(row['priority']) is not int or not 1 <= row['priority'] <= 100 or not isinstance(row['reason'], str) or not 4 <= len(row['reason'].strip()) <= 500):
            raise HTTPException(422, '每项需唯一文件、1至100的优先级及4至500字适用依据')
        original = db.one("SELECT id FROM files WHERE id=? AND project_id=? AND active=1 AND role='rules'", (row['file_id'], pid))
        if not original: raise HTTPException(422, '优先级来源必须是本项目当前规则材料')
        seen.add(row['file_id']); clean.append({**row, 'reason': row['reason'].strip()})
    result = {'schema': VERSION, 'revision': current['revision'] + 1, 'priorities': sorted(clean, key=lambda r: r['file_id'])}
    db.set_setting('rule_source_precedence:' + pid, result)
    db.audit(pid, 'rule_source_precedence_changed', result)
    return status(pid)


@db.read_session()
def status(pid):
    security.require_project(pid)
    items = db.rows('SELECT r.*,rc.expression AS condition_expression FROM rules r LEFT JOIN rule_conditions rc ON rc.rule_id=r.id WHERE r.project_id=?', (pid,))
    from .rule_generations import visible
    effective, resolutions = resolve(pid, [r for r in visible(pid, items) if r['state'] in ('confirmed','machine_verified') and r['modality'] in ('mandatory','recommended')])
    return {**policy(pid), 'files': db.rows("SELECT id,name FROM files WHERE project_id=? AND role='rules' AND active=1 ORDER BY name,id", (pid,)),
            'resolutions': resolutions, 'effective_rule_count': len(effective),
            'publication_required': True, 'external_requests': False}
