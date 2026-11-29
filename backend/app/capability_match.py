"""Match a writing requirement to capabilities, then load only those paths.

Retrieval here is deliberately narrow. The caller states what it needs ("说明
凭证撤销后如何更新档案状态"); the matcher ranks the capability catalogue and
returns, for the best few, the exact files and symbol ranges that implement
them. Nothing else is read, so an unrelated module cannot leak into the model
context merely because it shares a word with the requirement.

The result separates three things that are easy to confuse:

* ``capabilities`` - what matched, with the evidence for the ranking;
* ``context`` - the concrete byte ranges to load, in reading order;
* ``gaps`` - what the requirement asked for that no capability covers.

``context`` is bounded. When the budget cannot hold every selected range the
answer says which ranges were dropped rather than silently truncating them.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict

from . import capability_index as index
from . import capability_vocabulary as vocabulary
from . import db
from .writing_agent.common import fail

VERSION = 'capability.match.v1'
MAX_REQUIREMENTS = 24
MAX_SELECTED = 6
DEFAULT_TOKEN_BUDGET = 12000
MIN_TOKEN_BUDGET = 600
MAX_TOKEN_BUDGET = 60000
# Rough characters-per-token used only to keep the pack inside a budget; the
# number is intentionally conservative for mixed Chinese/code text.
CHARS_PER_TOKEN = 2.2
# A capability whose score is far below the best match is noise, not a weak
# answer: the requirement usually asks for one thing in one place.
RELATIVE_FLOOR = 0.45

STOP = {
    'the', 'and', 'for', 'with', 'from', 'this', 'that', 'how', 'what', 'when',
    'where', 'which', 'into', 'than', 'then', 'they', 'them', 'its', 'are',
    'was', 'were', 'been', 'being', 'have', 'has', 'had', 'does', 'did',
    'can', 'could', 'should', 'would', 'will', 'shall', 'may', 'might',
    '说明', '描述', '介绍', '分析', '阐述', '论述', '实现', '功能', '模块',
    '相关', '本章', '本节', '论文', '内容', '进行', '如何', '怎样', '需要',
    '能够', '可以', '以及', '并且', '或者', '其中', '这个', '那个', '一个',
    '系统', '项目', '代码', '部分', '方面', '情况', '问题', '过程', '方式',
}

# Requirement wording to capability wording. These are generic engineering
# synonyms, not project-specific claims; a project extends them through the
# vocabulary overrides when its own terms differ.
BRIDGE = {
    '撤销': ('revoke', 'revocation', 'cancel'),
    '撤回': ('revoke', 'withdraw'),
    '吊销': ('revoke', 'revocation'),
    '颁发': ('issue', 'issuance', 'mint'),
    '发行': ('issue', 'issuance', 'mint'),
    '铸造': ('mint', 'minting'),
    '升级': ('upgrade', 'evolve'),
    '进化': ('evolve', 'evolution'),
    '校验': ('verify', 'validate', 'verification'),
    '验证': ('verify', 'validate', 'verification'),
    '核验': ('verify', 'verification'),
    '授权': ('authorize', 'authorization', 'permission', 'grant'),
    '鉴权': ('auth', 'authorization'),
    '登录': ('login', 'auth', 'authentication'),
    '认证': ('auth', 'authentication'),
    '权限': ('permission', 'authorization', 'access', 'role'),
    '角色': ('role', 'roles'),
    '身份': ('identity', 'account'),
    '账户': ('account', 'accounts'),
    '档案': ('archive', 'record', 'credential'),
    '成绩': ('grade', 'score', 'transcript'),
    '学业': ('academic', 'grade', 'progress'),
    '成长': ('growth', 'progress', 'evolution'),
    '信誉': ('reputation', 'score', 'trust'),
    '评分': ('score', 'scoring', 'reputation'),
    '熔断': ('circuit', 'breaker', 'guard', 'pause'),
    '暂停': ('pause', 'paused', 'suspend'),
    '冻结': ('freeze', 'frozen', 'suspend'),
    '治理': ('governance', 'council', 'vote'),
    '投票': ('vote', 'voting', 'election'),
    '选举': ('election', 'vote'),
    '提案': ('proposal', 'proposals'),
    '审批': ('approval', 'approve', 'review'),
    '审核': ('review', 'audit', 'approve'),
    '审计': ('audit', 'auditing'),
    '争议': ('dispute', 'arbitration'),
    '申诉': ('appeal', 'appeals'),
    '弹劾': ('impeachment', 'dispute'),
    '结算': ('settlement', 'payment'),
    '支付': ('payment', 'billing', 'settlement'),
    '存储': ('storage', 'store', 'ipfs'),
    '上传': ('upload', 'storage'),
    '导出': ('export', 'download'),
    '导入': ('import', 'upload'),
    '检索': ('search', 'query', 'retrieval'),
    '查询': ('query', 'search', 'list'),
    '列表': ('list', 'index', 'table'),
    '分页': ('pagination', 'page', 'cursor'),
    '通知': ('notification', 'message', 'push'),
    '消息': ('message', 'messages', 'notification'),
    '缓存': ('cache', 'caching'),
    '队列': ('queue', 'job', 'task'),
    '任务': ('task', 'job', 'worker'),
    '调度': ('scheduler', 'schedule', 'task'),
    '同步': ('sync', 'synchronization'),
    '备份': ('backup', 'restore'),
    '恢复': ('recover', 'recovery', 'restore'),
    '迁移': ('migration', 'migrate'),
    '零知识': ('zero-knowledge', 'zk', 'proof', 'circuit'),
    '证明': ('proof', 'proofs', 'verification'),
    '选择性披露': ('selective', 'disclosure', 'privacy'),
    '隐私': ('privacy', 'privacy-preserving'),
    '加密': ('encrypt', 'encryption', 'crypto'),
    '签名': ('signature', 'sign'),
    '哈希': ('hash', 'digest'),
    '合约': ('contract', 'contracts', 'solidity'),
    '链上': ('chain', 'onchain', 'blockchain'),
    '钱包': ('wallet', 'keystore'),
    '学生': ('student', 'students'),
    '教师': ('teacher', 'counselor'),
    '辅导员': ('counselor', 'teacher'),
    '学校': ('school', 'university', 'college'),
    '课程': ('course', 'courses'),
    '材料': ('material', 'materials', 'evidence'),
    '图表': ('chart', 'visual', 'figure'),
    '报表': ('report', 'reports', 'statistics'),
    '统计': ('statistics', 'stats', 'metrics'),
    '监控': ('monitor', 'metrics', 'health'),
    '日志': ('log', 'logs', 'audit'),
}

TAG_RULES = (
    ('contract', ('智能合约',)),
    ('interface', ('页面', '交互', '前端')),
    ('security', ('权限', '安全', '越权', '拒绝')),
    ('data', ('数据表', '字段', '实体')),
)


def tokenize(text):
    """Split mixed Chinese/English requirement text into searchable words.

    A whole Chinese clause is not a term: "发行方撤销凭证" must reach the
    capability named "凭证" through its bigrams, not through a 7-character run
    that no capability name will ever contain. Runs longer than
    ``MAX_CJK_RUN`` are therefore kept only as bigrams.
    """
    value = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', str(text))
    value = re.sub(r'[_\-.]+', ' ', value)
    words = []
    for run in re.findall(r'[A-Za-z][A-Za-z0-9]*|[\u3400-\u9fff]+', value):
        if re.fullmatch(r'[\u3400-\u9fff]+', run):
            if len(run) <= 4:
                words.append(run)
            words.extend(run[i:i + 2] for i in range(len(run) - 1))
        else:
            words.append(run.casefold())
    return [word for word in dict.fromkeys(words) if word and word not in STOP]


def expand(words, pid=None):
    """Add the engineering synonyms a requirement implies."""
    extra = {}
    glossary = vocabulary.glossary(pid) if pid else {}
    for word in words:
        for target in BRIDGE.get(word, ()):
            extra.setdefault(target, set()).add(word)
        translated = glossary.get(word)
        if translated:
            for part in re.findall(r'[\u3400-\u9fff]+|[a-z]+', translated):
                extra.setdefault(part, set()).add(word)
    return extra


def _fts_expression(words):
    return ' OR '.join('"' + word.replace('"', '""') + '"' for word in words)


def _candidates(pid, snapshot_id, words, extra, kinds=None):
    """Rank capabilities with IDF-weighted term coverage plus name and path hits.

    Plain reciprocal-rank fusion treated a two-word match in a 200-file page
    module the same as a two-word match in a small contract, so the page always
    won. Weighting each matched term by how rare it is in the catalogue gives a
    specific subject ("撤销", "reputation") more influence than a word that
    appears in half the project, and matching two distinct requirement terms is
    worth clearly more than matching one twice.

    ``kinds`` filters before ranking, not after: a caller who asks for the
    on-chain constraint wants the best contract, not whichever contract survived
    a shortlist already filled by pages.
    """
    if not words:
        return {}
    sql = ('SELECT c.id,c.name,c.slug,c.summary,c.keywords_json,c.kind,c.tags_json '
           'FROM capabilities c JOIN capability_bindings b '
           'ON b.capability_id=c.id AND b.snapshot_id=? WHERE c.project_id=?')
    args = [snapshot_id, pid]
    wanted = [kind for kind in (kinds or ()) if kind]
    if wanted:
        sql += ' AND c.kind IN (' + ','.join('?' for _ in wanted) + ')'
        args.extend(wanted)
    rows = db.rows(sql, args)
    if not rows:
        return {}
    terms = list(dict.fromkeys([*words, *extra]))
    haystacks = {}
    for row in rows:
        keywords = ' '.join(str(item) for item in db.loads(row['keywords_json'], []))
        haystacks[row['id']] = {
            'name': f"{row['name']} {row['slug']}".casefold(),
            'keywords': keywords.casefold(),
            'summary': (row['summary'] or '').casefold(),
            'kind': row['kind'],
        }
    # Document frequency over the catalogue; a term in every capability cannot
    # distinguish anything, a term in three of them points at the right module.
    df = Counter()
    for term in terms:
        lowered = term.casefold()
        df[term] = sum(1 for value in haystacks.values()
                       if lowered in value['name'] or lowered in value['keywords'])
    total = len(haystacks)
    weight = {term: (1.0 + math.log((total + 1) / (df[term] + 1))) for term in terms}
    scored = {}
    for capability_id, value in haystacks.items():
        matched, name_hits, keyword_hits, path_hits = [], [], [], []
        for term in terms:
            lowered = term.casefold()
            in_name = lowered in value['name'] or lowered in value['summary']
            in_keywords = lowered in value['keywords']
            if in_name or in_keywords:
                matched.append(term)
                if in_name:
                    name_hits.append(term)
                if in_keywords:
                    keyword_hits.append(term)
        if not matched and not extra:
            continue
        if not matched:
            continue
        coverage = sum(weight[term] for term in matched)
        distinct = len(set(matched))
        score = coverage * (1.0 + 0.15 * (distinct - 1))
        # Exact name match is what a reader means by "the X module"; it should
        # dominate a long capability whose body happens to use the same words.
        score += 3.0 * sum(weight[term] for term in name_hits)
        score += 0.6 * sum(weight[term] for term in keyword_hits)
        scored[capability_id] = {'score': score, 'channels': {
            'terms': distinct, 'name': len(name_hits),
            'keyword': len(keyword_hits), 'kind': value['kind'],
            'matched_terms': sorted(set(matched))[:12]}}
    # Body-only hits still matter for a requirement phrased as prose, so add a
    # capped second pass rather than letting full-text results outrank names.
    try:
        expression = _fts_expression([*words, *extra])
        body = db.rows('SELECT capability_id,bm25(capability_fts) AS score FROM capability_fts '
                       'WHERE snapshot_id=? AND capability_fts MATCH ? ORDER BY score LIMIT 120',
                       (snapshot_id, expression))
    except Exception as error:
        if 'fts5' not in str(error).lower() and 'syntax' not in str(error).lower():
            raise
        body = []
    peak = max((abs(row['score']) for row in body), default=1) or 1
    for position, row in enumerate(body, 1):
        # Stay inside the allowed kinds; the body channel must not smuggle back
        # a capability the caller explicitly ruled out.
        if row['capability_id'] not in haystacks:
            continue
        entry = scored.setdefault(row['capability_id'], {'score': 0.0,
                                                         'channels': {'terms': 0, 'name': 0,
                                                                      'keyword': 0, 'kind': '',
                                                                      'matched_terms': []}})
        entry['score'] += 0.9 * (abs(row['score']) / peak) / (1 + position / 40)
        entry['channels']['body'] = position
    return scored


def _pinned(pid, snapshot_id, kinds=None):
    """Capabilities the author pinned; they always join the shortlist."""
    sql = ('SELECT a.capability_id FROM capability_annotations a '
           'JOIN capability_bindings b ON b.capability_id=a.capability_id AND b.snapshot_id=? '
           'JOIN capabilities c ON c.id=a.capability_id '
           'WHERE a.project_id=? AND a.pinned=1')
    args = [snapshot_id, pid]
    wanted = [kind for kind in (kinds or ()) if kind]
    if wanted:
        sql += ' AND c.kind IN (' + ','.join('?' for _ in wanted) + ')'
        args.extend(wanted)
    return [row['capability_id'] for row in db.rows(sql, args)]


def _effective(capability, annotation):
    """Merge the derived record with the author's correction, if any."""
    if not annotation:
        return capability
    result = dict(capability)
    for field, key in (('name', 'name'), ('summary', 'summary')):
        if annotation.get(field):
            result[key] = annotation[field]
    result['scenarios'] = db.loads(annotation['scenarios_json'], []) or capability['scenarios']
    result['keywords'] = list(dict.fromkeys([*db.loads(annotation['keywords_json'], []),
                                             *capability['keywords']]))
    result['tags'] = list(dict.fromkeys([*db.loads(annotation['tags_json'], []), *capability['tags']]))
    result['annotated'] = True
    if annotation.get('note'):
        result['note'] = annotation['note']
    return result


def _load(pid, snapshot_id, capability_ids):
    """Fetch capability records, bindings, paths and annotations in three queries."""
    if not capability_ids:
        return {}
    marks = ','.join('?' for _ in capability_ids)
    rows = db.rows(f'SELECT * FROM capabilities WHERE id IN ({marks})', tuple(capability_ids))
    bindings = {row['capability_id']: row for row in db.rows(
        f'SELECT * FROM capability_bindings WHERE snapshot_id=? AND capability_id IN ({marks})',
        (snapshot_id, *capability_ids))}
    paths = defaultdict(list)
    for row in db.rows(f'SELECT * FROM capability_code_paths WHERE snapshot_id=? '
                       f'AND capability_id IN ({marks}) ORDER BY role,relative_path',
                       (snapshot_id, *capability_ids)):
        paths[row['capability_id']].append(row)
    annotations = {row['capability_id']: row for row in db.rows(
        f'SELECT * FROM capability_annotations WHERE project_id=? AND capability_id IN ({marks})',
        (pid, *capability_ids))}
    result = {}
    for row in rows:
        binding = bindings.get(row['id'], {})
        record = {**row,
                  'scenarios': db.loads(row['scenarios_json'], []),
                  'keywords': db.loads(row['keywords_json'], []),
                  'tags': db.loads(row['tags_json'], []),
                  'entry_path': binding.get('entry_path', ''),
                  'entry_symbol': binding.get('entry_symbol', ''),
                  'dependencies': db.loads(binding.get('dependencies_json'), []),
                  'symbols': db.loads(binding.get('symbols_json'), []),
                  'confidence': binding.get('confidence', 0.5),
                  'paths': paths.get(row['id'], [])}
        result[row['id']] = _effective(record, annotations.get(row['id']))
    return result


def _explain(record, matched_words, extra):
    """Say why this capability matched, without claiming semantic support."""
    reasons = []
    name = (record.get('name') or '').casefold()
    if any(word in name for word in matched_words):
        reasons.append('名称直接命中需求词')
    keyword_hits = [word for word in matched_words
                    if any(word in str(keyword).casefold() for keyword in record.get('keywords', []))]
    if keyword_hits:
        reasons.append('关键词命中：' + '、'.join(keyword_hits[:4]))
    if record.get('paths'):
        path_hits = [word for word in matched_words
                     if any(word in path['relative_path'].casefold() for path in record['paths'])]
        if path_hits:
            reasons.append('路径包含：' + '、'.join(path_hits[:4]))
    if not reasons:
        reasons.append('正文索引词项命中')
    if extra:
        reasons.append('经同义词扩展命中')
    return reasons


def _context(record, budget, seen_paths):
    """Turn one capability's paths into ordered, non-duplicated read ranges."""
    items = []
    ordering = {'entry': 0, 'core': 1, 'module': 1, 'data': 2}
    for row in sorted(record.get('paths', []), key=lambda item: (ordering.get(item['role'], 3),
                                                                len(item['relative_path']))):
        path = row['relative_path']
        if path in seen_paths:
            continue
        seen_paths.add(path)
        start, end = max(1, row['line_start']), max(1, row['line_end'])
        estimate = max(1, int((end - start + 1) * 60 / CHARS_PER_TOKEN))
        items.append({'relative_path': path, 'role': row['role'],
                      'line_start': start, 'line_end': end,
                      'symbols': row['symbols'].split()[:12],
                      'estimated_tokens': estimate,
                      'capability_id': record['id']})
    return items


def _budget(items, limit):
    """Keep the most useful ranges that fit; report exactly what was dropped."""
    kept, dropped = [], []
    used = 0
    for item in items:
        if used + item['estimated_tokens'] > limit:
            dropped.append({'relative_path': item['relative_path'], 'role': item['role'],
                            'line_start': item['line_start'], 'line_end': item['line_end'],
                            'estimated_tokens': item['estimated_tokens'],
                            'reason': '超出本次上下文预算，未加载；可按范围单独读取'})
            continue
        used += item['estimated_tokens']
        kept.append(item)
    return kept, dropped, used


def match(pid, snapshot_id, requirement, *, limit=MAX_SELECTED, token_budget=DEFAULT_TOKEN_BUDGET,
          kinds=None, include_dependencies=True):
    """Rank capabilities for one requirement.

    ``kinds`` filters by capability kind (contract/interface/security/data/...)
    so a chapter that needs an on-chain constraint does not get a page.
    """
    from .writing_agent.common import owned
    if not isinstance(requirement, str) or not requirement.strip():
        fail('INVALID_REQUIREMENT', '请说明需要哪项功能')
    if len(requirement) > 2000:
        fail('INVALID_REQUIREMENT', '功能需求描述不超过2000字')
    limit = max(1, min(int(limit), MAX_REQUIREMENTS))
    owned('snapshot', snapshot_id, pid)
    state = db.one('SELECT * FROM capability_indexes WHERE snapshot_id=?', (snapshot_id,))
    if not state or state['status'] != 'ready':
        index.build(pid, snapshot_id)
        state = db.one('SELECT * FROM capability_indexes WHERE snapshot_id=?', (snapshot_id,))
    words = tokenize(requirement)
    extra = expand(words, pid)
    scored = _candidates(pid, snapshot_id, words, extra, kinds)
    pinned = _pinned(pid, snapshot_id, kinds)
    for position, capability_id in enumerate(pinned, 1):
        entry = scored.setdefault(capability_id, {'score': 0.0, 'channels': {}})
        entry['channels']['pinned'] = position
    if not scored:
        return {'schema': VERSION, 'snapshot_id': snapshot_id, 'requirement': requirement,
                'capabilities': [], 'context': [], 'gaps': ['能力索引中没有与需求词项对应的模块'],
                'index_version': state['index_version'] if state else ''}
    ordered = sorted(scored.items(), key=lambda item: (-item[1]['score'], item[0]))
    best = ordered[0][1]['score'] or 1
    selected = [(capability_id, value) for capability_id, value in ordered
                if value['score'] >= best * RELATIVE_FLOOR or 'pinned' in value['channels']][:limit]
    records = _load(pid, snapshot_id, [capability_id for capability_id, _ in selected])
    results, context, seen_paths = [], [], set()
    for capability_id, value in selected:
        record = records.get(capability_id)
        if not record:
            continue
        if kinds and record['kind'] not in kinds:
            continue
        results.append({
            'capability_id': capability_id, 'slug': record['slug'], 'name': record['name'],
            'summary': record['summary'], 'kind': record['kind'],
            'scenarios': record['scenarios'], 'keywords': record['keywords'][:16],
            'tags': record['tags'], 'entry_path': record['entry_path'],
            'entry_symbol': record['entry_symbol'], 'confidence': record['confidence'],
            'annotated': bool(record.get('annotated')),
            'score': round(value['score'], 6), 'channels': value['channels'],
            'matched_because': _explain(record, words, bool(extra)),
            'symbols': record['symbols'][:12],
            'dependencies': record['dependencies'][:8],
            'code_paths': [{'relative_path': row['relative_path'], 'role': row['role'],
                            'line_start': row['line_start'], 'line_end': row['line_end']}
                           for row in record['paths'][:20]],
        })
        context.extend(_context(record, token_budget, seen_paths))
        if include_dependencies:
            for dependency in record['dependencies'][:3]:
                peer = _load(pid, snapshot_id, [
                    row['id'] for row in db.rows('SELECT id FROM capabilities WHERE project_id=? AND slug=?',
                                                 (pid, dependency.get('slug', '')))])
                for peer_record in peer.values():
                    for item in _context(peer_record, token_budget, seen_paths):
                        item['via_dependency'] = record['slug']
                        context.append(item)
    if kinds:
        results = [row for row in results if row['kind'] in kinds]
    kept, dropped, used = _budget(context, token_budget)
    gaps = []
    if not results:
        gaps.append('未找到符合该需求的能力，请补充更具体的功能名或改用全文检索')
    if dropped:
        gaps.append(f'{len(dropped)}段代码因上下文预算未加载，需要时可单独读取')
    return {'schema': VERSION, 'snapshot_id': snapshot_id, 'requirement': requirement,
            'index_version': state['index_version'] if state else index.VERSION,
            'capabilities': results,
            'context': kept,
            'context_stats': {'ranges': len(kept), 'dropped': len(dropped),
                              'estimated_tokens': used, 'token_budget': token_budget,
                              'estimate_basis': f'{CHARS_PER_TOKEN}字符/词元，仅用于限额，不是计费值'},
            'dropped_ranges': dropped,
            'gaps': gaps,
            'policy': ('能力是检索入口，不是事实证据；引用前须读取实际行范围并登记为证据。'
                       '静态导入关系只是导航，不是运行时调用图。')}


def match_many(pid, snapshot_id, requirements, *, limit=3, token_budget=DEFAULT_TOKEN_BUDGET):
    """Match several requirements at once, sharing one context budget."""
    if not isinstance(requirements, list) or not requirements or len(requirements) > MAX_REQUIREMENTS:
        fail('INVALID_REQUIREMENT', '一次需要1至%d项功能需求' % MAX_REQUIREMENTS)
    share = max(MIN_TOKEN_BUDGET, token_budget // len(requirements))
    results, seen = [], set()
    for requirement in requirements:
        single = match(pid, snapshot_id, requirement, limit=limit, token_budget=share)
        single['context'] = [item for item in single['context']
                             if item['relative_path'] not in seen or seen.add(item['relative_path'])]
        seen.update(item['relative_path'] for item in single['context'])
        results.append(single)
    return {'schema': VERSION + '.many', 'snapshot_id': snapshot_id,
            'requirements': results, 'shared_token_budget': token_budget,
            'per_requirement_budget': share}


def pack(pid, snapshot_id, requirement, *, token_budget=DEFAULT_TOKEN_BUDGET, limit=MAX_SELECTED,
         max_bytes=6000):
    """Return the actual code text for a requirement, in reading order.

    This is the step that replaces a whole-project scan: only the ranges the
    matcher selected are read, each one still as an exact snapshot byte range so
    it can be registered as evidence without a second lookup.
    """
    from .writing_agent import repository
    result = match(pid, snapshot_id, requirement, limit=limit, token_budget=token_budget)
    # The matcher already knows what the budget pushed out; carry it forward so
    # `unloaded` is the single list of everything the caller did not receive.
    skipped = [{**item, 'reason': item.get('reason') or '超出本次上下文预算，未加载；可按范围单独读取'}
               for item in result.get('dropped_ranges', ())]
    loaded = []
    for item in result['context']:
        try:
            data = repository.read(pid, snapshot_id, item['relative_path'],
                                   item['line_start'], item['line_end'], remote=False)
        except Exception as error:
            skipped.append({**item, 'reason': f'读取失败：{type(error).__name__}'})
            continue
        text = data['text']
        if len(text.encode('utf-8')) > max_bytes:
            skipped.append({**item, 'reason': '单段超过读取上限，未加载；可按字符范围续读',
                            'requested_line_range': [data['line_start'], data['line_end']]})
            continue
        loaded.append({**item, 'text': text, 'char_start': data['char_start'],
                       'char_end': data['char_end'], 'file_sha256': data['file_sha256'],
                       'total_lines': data['total_lines'],
                       'file_complete_in_result': data['file_complete_in_result']})
    result['context'] = loaded
    result['unloaded'] = skipped
    result['read_scope'] = 'exact_snapshot_ranges_not_evidence'
    return result


def reload(pid, snapshot_id, *, force=False):
    """Rebuild the index after the catalogue vocabulary or annotations changed."""
    from .writing_agent.common import owned
    owned('snapshot', snapshot_id, pid)
    state = db.one('SELECT * FROM capability_indexes WHERE snapshot_id=?', (snapshot_id,))
    if state and state['status'] == 'ready' and not force:
        return {'snapshot_id': snapshot_id, 'status': 'ready', 'reused': True,
                'capability_count': state['capability_count'],
                'next_action': '如需按新词表重建，请显式传入force'}
    with db.transaction() as connection:
        connection.execute("UPDATE capability_indexes SET status='building',updated_at=? "
                           'WHERE snapshot_id=?', (db.now(), snapshot_id))
    return index.build(pid, snapshot_id)


def status(pid, snapshot_id=None):
    """Report index readiness for one snapshot or the most recent per snapshot."""
    from . import security
    security.require_project(pid)
    if snapshot_id:
        row = db.one('SELECT * FROM capability_indexes WHERE snapshot_id=? AND project_id=?',
                     (snapshot_id, pid))
        return {'snapshot_id': snapshot_id, 'index': row or {'status': 'not_built'},
                'capability_count': (row or {}).get('capability_count', 0)}
    rows = db.rows('SELECT * FROM capability_indexes WHERE project_id=? ORDER BY updated_at DESC LIMIT 20',
                   (pid,))
    return {'project_id': pid, 'indexes': rows,
            'ready': sum(1 for row in rows if row['status'] == 'ready')}

def load_paths(pid, snapshot_id, code_paths, *, token_budget=6000, max_bytes=6000):
    """Read an explicit list of capability paths, bounded like :func:`pack`.

    Kept separate from :func:`pack` so a caller that already has a capability
    (for example a repeated read of the same module) does not pay for a second
    match, and so the returned ranges still carry exact byte offsets.

    Reading order matters more than strict fairness: the entry file and the
    first core file explain the flow, while later core files are supporting
    detail. When the budget cannot cover everything, the answer names what it
    skipped instead of truncating a file mid-line.
    """
    from .writing_agent import repository
    ordering = {'entry': 0, 'core': 1, 'module': 1, 'data': 2}
    ordered = sorted(code_paths, key=lambda row: (ordering.get(row.get('role'), 3),
                                                  len(row['relative_path'])))
    items, seen = [], set()
    for row in ordered:
        path = row['relative_path']
        if path in seen:
            continue
        seen.add(path)
        start, end = max(1, row.get('line_start', 1)), max(1, row.get('line_end', 1))
        items.append({'relative_path': path, 'role': row.get('role', 'core'),
                      'line_start': start, 'line_end': end,
                      'symbols': row.get('symbols') or [],
                      'estimated_tokens': max(1, int((end - start + 1) * 60 / CHARS_PER_TOKEN))})
    kept, dropped, _ = _budget(items, token_budget)
    loaded, unloaded = [], list(dropped)
    for item in kept:
        try:
            data = repository.read(pid, snapshot_id, item['relative_path'],
                                   item['line_start'], item['line_end'], remote=True)
        except Exception as error:
            unloaded.append({**item, 'reason': f'读取失败：{type(error).__name__}'})
            continue
        if len(data['text'].encode('utf-8')) > max_bytes:
            unloaded.append({**item, 'reason': '单段超过读取上限，未加载；可按字符范围续读'})
            continue
        loaded.append({**item, 'text': data['text'], 'char_start': data['char_start'],
                       'char_end': data['char_end'], 'file_sha256': data['file_sha256'],
                       'total_lines': data['total_lines'],
                       'file_complete_in_result': data['file_complete_in_result']})
    return loaded, unloaded
