"""Literal unit accounting for rule extraction; classification is not semantic approval."""
import re

VERSION = 'rule-extraction-unit-accounting-v3-originals-and-classification'
KINDS = {'knowledge', 'heading', 'noise', 'example', 'counterexample', 'uncertain'}


def folded(text):
    # Terminal punctuation may be omitted in legacy literal candidates.
    return re.sub(r'[\s\u200b\ufeff。！？!?；;]', '', text)


def classification_issue(text, kind, context=''):
    """Exclusion requires context; a bare label must not erase a clear obligation."""
    from .rule_governance import DIRECTIVE,DOMAIN,EXAMPLE,GRADE
    compact=re.sub(r'\s+','',text)
    strong=re.search(r'必须|不得|禁止|应当|应该|不少于|不超过|至少|至多|均需|(?:应|需)(?:说明|提供|记录|包含|对应|使用|采用|保持|标注|控制|满足|填写|列出)|建议(?:采用|使用|包含|保留|说明|保持|区分|避免|遵循|对照)|需要(?:说明|包含|记录|明确|比较)',compact)
    explicit=bool(strong and (DOMAIN.search(compact) or re.search(r'(?:应|需)说明',compact)))
    if not explicit:return None
    positions=[i for i,c in enumerate(text) if not c.isspace()]
    prefix=text[:positions[strong.start()]]
    position=context.find(text)
    if position>=0:
        paragraph=context.rfind('\n\n',0,position)
        prefix=context[max(paragraph+2,position-300):position]+prefix
    teaching=bool(EXAMPLE.search(re.sub(r'\s+','',prefix)) or GRADE.search(prefix) or GRADE.search(text))
    if kind in ('heading','noise','knowledge') and not teaching:
        return '原文含明确规范性表达，不能仅按标题、噪声或知识排除；需保留独立条款或标为待判断'
    if kind in ('example','counterexample') and not teaching:
        return '原文含明确规范性表达，缺少与本条对应的正反例或评分上下文，不能直接排除为示例'
    return None


def assess(parsed, sources, rules):
    from .rule_pipeline import extraction_units
    receipts = {}
    issues = {}
    by_source = {s['id']: s for s in sources}
    units_by_source = {sid: extraction_units(source) for sid, source in by_source.items()}
    dispositions = parsed.get('dispositions', [])
    if not isinstance(dispositions, list) or len(dispositions) > 2000:
        dispositions = []
        issues.update((sid, '原文单元分类列表无效，不能标记整理完成') for sid in by_source)
    classified = {sid: {} for sid in by_source}
    for item in dispositions:
        sid = item.get('source_id') if isinstance(item, dict) else None
        targets = [sid] if isinstance(sid, str) and sid in by_source else by_source
        if not isinstance(item, dict) or not isinstance(sid, str) or sid not in by_source:
            issues.update((target, '原文单元分类包含当前范围之外的来源') for target in targets)
            continue
        units = {u['unit_id']: u for u in units_by_source[sid]}
        identity = item.get('unit_id')
        kind = item.get('kind')
        reason = item.get('reason')
        if (not isinstance(identity, str) or identity not in units or
                not isinstance(kind, str) or kind not in KINDS or
                not isinstance(reason, str) or not reason.strip() or len(reason) > 2000):
            issues[sid] = '原文单元分类缺少有效单元、类别或具体理由'
            continue
        value = {'unit_id': identity, 'kind': kind, 'reason': reason.strip(), 'text': units[identity]['text']}
        if identity in classified[sid] and classified[sid][identity] != value:
            issues[sid] = '同一原文单元存在相互矛盾的分类'
        classified[sid][identity] = value
        if kind == 'uncertain':
            issues[sid] = '原文单元' + identity + '分类尚待判断：' + reason.strip()
        issue=classification_issue(units[identity]['text'],kind,by_source[sid]['text'])
        if issue:issues[sid]=issue
    for sid, source in by_source.items():
        text = folded(source['text'])
        spans = []
        for _, rule_sid, _, statement in rules:
            if rule_sid != sid:
                continue
            literal = folded(statement)
            if not literal:
                continue
            # A broad evidence quote cannot cover statements the model omitted.
            at = 0
            while (pos := text.find(literal, at)) >= 0:
                spans.append((pos, pos + len(literal)))
                at = pos + len(literal)
        spans.sort()
        from .rule_source_corrections import current as current_corrections
        corrections=current_corrections(source)
        corrected={e['unit_id'] for e in corrections}
        covered = []
        missing = []
        offset = 0
        for unit in units_by_source[sid]:
            literal = folded(unit['text'])
            start = text.find(literal, offset)
            end = start + len(literal)
            offset = end
            cursor = start
            for left, right in spans:
                if left > cursor:
                    break
                if right > cursor:
                    cursor = right
                if cursor >= end:
                    break
            disposition = classified[sid].get(unit['unit_id'])
            if unit['unit_id'] in corrected:
                covered.append(unit['unit_id'])
            elif start >= 0 and cursor >= end:
                covered.append(unit['unit_id'])
            elif disposition and disposition['kind'] != 'uncertain':
                covered.append(unit['unit_id'])
            else:
                missing.append(unit)
        receipts[sid] = {'schema': VERSION, 'unit_count': len(covered) + len(missing),
                         'covered_unit_ids': covered, 'missing_units': missing,
                         'dispositions': list(classified[sid].values()), 'original_corrections':corrections,
                         'complete': not missing and sid not in issues, 'semantic_satisfaction': False}
        if missing:
            preview = '；'.join(u['unit_id'] + '：' + u['text'][:100] for u in missing[:3])
            issues.setdefault(sid, '原文单元尚未完整整理，不能标记完成：' + preview)
    return receipts, issues


def current_receipt(row):
    """A legacy terminal flag is not a current literal-accounting proof."""
    from . import db
    result = db.loads(row.get('result'), {}) if isinstance(row.get('result'), str) else row.get('result') or {}
    proof = result.get('coverage', {}) if isinstance(result, dict) else {}
    from .rule_source_corrections import saved_valid
    return isinstance(proof, dict) and proof.get('schema') == VERSION and proof.get('complete') is True and saved_valid(proof)
