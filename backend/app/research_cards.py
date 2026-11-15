"""Literal, versioned research cards shared by summaries, reviews and writers.

Cards are navigation and extraction candidates. Only an independently resolved
original can support a claim; a model's labels never establish semantic support.
"""
from copy import deepcopy
import hashlib
from . import db, security

VERSION = 'research.cards.v1'
LOCATOR_VERSION = 'unique-whitespace-range-v1'
KINDS = ('question', 'method', 'dataset', 'result', 'limitation')
LABELS = dict(zip(KINDS, ('研究问题', '方法', '数据与样本', '结果', '局限与条件')))
DIMENSIONS = ('method', 'dataset', 'metric', 'value', 'unit', 'comparator')
PROMPT = '''
原文分组阶段另外返回 research_cards 数组（最多12项，可为空）：
{"kind":"question|method|dataset|result|limitation","page":1,"quote":"当前提供原页中的连续逐字引句，最多400字符","conditions":["同一原页中的逐字条件或例外"],"dimensions":{"method":"原文方法名","dataset":"原文样本或数据集名","metric":"原文指标名","value":"原文数值","unit":"原文单位","comparator":"原文比较对象"}}。
dimensions只填引句或conditions中逐字出现的内容，未提供的字段留空；不换算、不猜测。条件与否定必须保留，其他论文成果不能写成本项目成果。目录、参考文献清单和中间摘要不产生新卡片。卡片仅为待核对的原文定位。
'''


def literal_ranges(text, quote):
    """Resolve PDF line wrapping, retaining exact original text and offsets.

    Only whitespace may differ. Two matches remain ambiguous even when one
    spelling happens to use exactly the whitespace returned by the model.
    """
    positions = [i for i, char in enumerate(text) if not char.isspace()]
    folded = ''.join(text[i] for i in positions)
    requested = ''.join(char for char in quote if not char.isspace())
    if not requested:
        return []
    found = []; start = 0
    while len(found) < 2:
        at = folded.find(requested, start)
        if at < 0:
            break
        left, right = positions[at], positions[at + len(requested) - 1] + 1
        found.append((text[left:right], left))
        start = at + 1
    return found


def extract(value, segments):
    """Validate against exactly the text supplied to this particular request."""
    cards, gaps = [], []
    rows = value.get('research_cards', [])
    if not isinstance(rows, list) or len(rows) > 24:
        return [], [{'reason': '研究卡片格式或数量无效，未作为依据使用'}]
    for row in rows:
        if not isinstance(row, dict):
            gaps.append({'reason': '研究卡片不是有效对象'}); continue
        quote, page = row.get('quote'), row.get('page')
        if row.get('kind') not in KINDS or type(page) is not int or not isinstance(quote, str) or not 4 <= len(quote) <= 400:
            gaps.append({'reason': '研究卡片类型、页码或引句无效'}); continue
        matches = [(part, literal, at) for part in segments if part['page'] == page
                   for literal, at in literal_ranges(part['text'], quote)]
        if len(matches) != 1:
            gaps.append({'page': page, 'reason': '研究卡片引句不能在本次原文范围唯一定位'}); continue
        part, quote, at = matches[0]
        conditions = row.get('conditions', [])
        if (not isinstance(conditions, list) or len(conditions) > 6 or
                any(not isinstance(q, str) or not q or len(q) > 400 for q in conditions)):
            gaps.append({'page': page, 'reason': '研究卡片的条件未在本次同页原文唯一定位'}); continue
        condition_matches = [literal_ranges(part['text'], q) for q in conditions]
        if any(len(matches) != 1 for matches in condition_matches):
            gaps.append({'page': page, 'reason': '研究卡片的条件未在本次同页原文唯一定位'}); continue
        conditions = [matches[0][0] for matches in condition_matches]
        dimensions = row.get('dimensions', {})
        if not isinstance(dimensions, dict):
            gaps.append({'page': page, 'reason': '研究卡片的对照维度无效'}); continue
        literals = [quote, *conditions]
        if any(not isinstance(v, str) or len(v) > 200 or v and not any(literal_ranges(text, v) for text in literals) for k, v in dimensions.items() if k in DIMENSIONS):
            gaps.append({'page': page, 'reason': '研究卡片的对照维度不是所引原文内容'}); continue
        start = part.get('char_start', 0) + at
        card = {'kind': row['kind'], 'page': page, 'quote': quote,
                'start_cp': start, 'end_cp': start + len(quote),
                'conditions': conditions, 'condition_ranges': [
                    {'start_cp': part.get('char_start', 0) + matches[0][1], 'text': matches[0][0]} for matches in condition_matches],
                'dimensions': {k: next(literal for text in literals for literal, _ in literal_ranges(text, dimensions[k])) for k in DIMENSIONS if dimensions.get(k)},
                'semantic_support': 'not_checked', 'human_review': 'pending',
                'read_scope': 'extraction_candidate_requires_original_reading'}
        card['id'] = hashlib.sha256(db.dumps(card).encode()).hexdigest()
        cards.append(card)
    return list({c['id']: c for c in cards}.values()), gaps


def envelope(cards, source_hash, *, gaps=(), parse_id=None, file_id=None):
    cards=[{**c,'id':hashlib.sha256(db.dumps([file_id,source_hash,c['id']]).encode()).hexdigest()} for c in cards]
    return {'schema': VERSION, 'source_hash': source_hash, 'parse_id': parse_id,
            'locator_version': LOCATOR_VERSION,
            'items': list({c['id']: c for c in cards}.values()), 'gaps': list(gaps),
            'semantic_support': 'not_checked'}


def current(pid, fid, *, remote=False):
    """Recheck source/parse versions and permissions on every consumption."""
    original = db.one('SELECT * FROM files WHERE id=? AND project_id=? AND active=1', (fid, pid))
    if not original or remote and not security.file_allows_remote(fid, pid):
        return None
    row = db.one('SELECT * FROM material_summaries WHERE file_id=?', (fid,))
    if not row:
        return None
    from .material_summary import source
    fingerprint = source(fid)[2]
    data = db.loads(row['data'], {}).get('research_cards', {})
    if not isinstance(data, dict) or data.get('schema') != VERSION or data.get('source_hash') != fingerprint or row['input_hash'] != fingerprint:
        return None
    if data.get('parse_id'):
        from . import knowledge_units as units
        head = db.one('SELECT p.* FROM knowledge_heads h JOIN knowledge_parses p ON p.id=h.parse_id WHERE h.file_id=?', (fid,))
        if not head or head['id'] != data['parse_id'] or not units.parse_current(head, original):
            return None
    result=deepcopy(data)
    excluded={r['page_number'] for r in db.rows("SELECT page_number FROM pages WHERE file_id=? AND review_state='not_applicable'",(fid,))}
    result['items']=[c for c in result['items'] if c['page'] not in excluded]
    return result


@db.read_session()
def matrix(pid, *, remote=False):
    security.require_project(pid)
    from .material_policy import research_sql
    from .knowledge_units import cache_inputs
    items, missing = [], []
    files = db.rows('SELECT f.* FROM files f WHERE f.project_id=? AND f.active=1 AND ' + research_sql() + ' ORDER BY f.name,f.id', (pid,))
    with cache_inputs():
        for original in files:
            if remote and not security.file_allows_remote(original['id'], pid):
                continue
            data = current(pid, original['id'], remote=remote)
            cards = data['items'] if data else []
            cells = {kind: [c for c in cards if c['kind'] == kind] for kind in KINDS}
            gaps = [LABELS[k] for k, values in cells.items() if not values]
            row = {'file_id': original['id'], 'title': original['name'], 'cells': cells,
                   'missing_dimensions': gaps, 'card_count': len(cards),
                   'status': 'extracted_requires_review' if cards else 'needs_extraction',
                   'source_hash': data['source_hash'] if data else None}
            items.append(row)
            if gaps: missing.append({'file_id': original['id'], 'dimensions': gaps})
    # A shared metric alone does not establish comparability. Expose missing
    # context explicitly; a human must check study design and attribution.
    comparisons = []
    for i, left in enumerate(items):
        if len(comparisons)>=60:break
        for right in items[i + 1:]:
            if len(comparisons) >= 60: break
            a = left['cells']['result']; b = right['cells']['result']
            if not a or not b: continue
            for ac in a:
                if len(comparisons)>=60:break
                for bc in b:
                    if len(comparisons)>=60:break
                    required = ('method', 'dataset', 'metric', 'unit', 'comparator')
                    missing_keys = [k for k in required if not ac['dimensions'].get(k) or not bc['dimensions'].get(k)]
                    different = [k for k in required if ac['dimensions'].get(k) != bc['dimensions'].get(k)]
                    if ac['conditions'] != bc['conditions']: different.append('conditions')
                    comparisons.append({'file_ids': [left['file_id'], right['file_id']],
                        'card_ids': [ac['id'], bc['id']], 'missing_dimensions': missing_keys,
                        'different_dimensions': different,
                        'status': 'not_directly_comparable' if missing_keys or different else 'requires_original_comparability_review',
                        'automatic_ranking_allowed': False})
    return {'schema': 'research.matrix.v1', 'items': items, 'gaps': missing,
            'comparisons': comparisons, 'comparison_limit_reached':len(comparisons)>=60,'external_requests': False,
            'policy': '空白表示当前材料尚未提取到该信息，不表示文献没有该内容；卡片须回到原文核对。'}


def for_bundle(bundle):
    """Bind navigation cards to originals actually present in this frozen bundle."""
    pid = bundle['project_id']; cards = []; seen = set(); loaded={}
    for entry in bundle['primary_evidence']:
        fid = entry.get('file_id')
        if not fid: continue
        if fid not in loaded:loaded[fid]=current(pid,fid,remote=bundle.get('remote',True))
        data = loaded[fid]
        if not data: continue
        for card in data['items']:
            # An identical phrase in another file or an omitted page is not a
            # reading. Conditions must survive alongside the cited sentence.
            if card['id'] in seen or card['quote'] not in entry['text'] or any(q not in entry['text'] for q in card['conditions']): continue
            page = entry.get('locator', {}).get('page')
            if page is not None and page != card['page']: continue
            seen.add(card['id'])
            cards.append({**card, 'file_id': fid, 'source_ref': deepcopy(entry['source_ref'])})
    kinds = {c['kind'] for c in cards}
    section = security.require_section(bundle['section_id'])
    questions = [{**q,'status': 'original_located_requires_review' if q['kind'] in kinds else 'needs_original_reading'} for q in chapter_questions(section)]
    return {'schema': 'research.brief.v1', 'cards': cards[:40], 'questions': questions,
            'omitted_card_count': max(0, len(cards) - 40),
            'policy': '仅使用本次已提供原文；卡片分类与对照维度仍需核验，文献结果不证明本项目成果。'}


def chapter_questions(section):
    wanted = {'literature_review': KINDS, 'methodology': ('method', 'dataset', 'limitation'),
              'testing': ('method', 'dataset', 'result', 'limitation'),
              'conclusion': ('result', 'limitation')}.get(section.get('kind'), ('question', 'method', 'limitation'))
    title=section.get('title','当前章节')
    return [{'id':'research:'+k,'kind':k,'question':f'围绕“{title}”，{LABELS[k]}有哪些原文依据？条件、归属和相反证据是什么？'} for k in wanted]
