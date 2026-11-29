"""Task-frozen short receipts; locators never grant semantic support."""
from copy import deepcopy
from . import db

VERSION = 'paper.review.locators.v2'
RESERVE = {'semantic': 160, 'discourse': 112}


def guidance(task,kind):
    from .paper_delivery_policy import accelerated
    if not accelerated(task):return ''
    return ('\n本任务冻结paper.review.locators.v2协议：实际输出以服务端顶层output_contract为准。'
        '必须明确返回coverage_complete；来源和正文text_ref由服务端分配，只能用于定位已读原文。'
        '允许source_refs替代source_quotes，paragraph_refs替代重复正文quote或evidence_text，'
        '仍须独立判断并保留明确状态、条件和问题理由。'
        +('任务点在章节级检查，本批不返回point_reviews。' if kind=='semantic' else
          '本批含task_points时，每点恰好一次返回point_reviews；完整通读正文核对实际兑现。'))


def prepare(task, request, kind):
    from .paper_delivery_policy import accelerated
    if not accelerated(task):
        return request
    result = deepcopy(request)
    result['review_output_protocol'] = VERSION
    for index, row in enumerate(result.get('actual_sources', [])):
        row['text_ref'] = 's' + str(index)
    for index, row in enumerate(result.get('candidate_paragraphs', [])):
        row['text_ref'] = 'p' + str(row.get('paragraph_index', index))
    if kind == 'semantic':
        result['task_points'] = []
        result['output_contract'] = (
            '只返回核验JSON，coverage_complete必须为明确布尔值；每条claim_id恰好一次。'
            '逐字读取actual_sources后独立判断支持关系；source_refs是实际支持原文的text_ref数组，'
            '代替重复抄写source_quotes，reason说明条件与支持强度。没有支持则返回unknown或不支持。'
            '定位存在不代表支持。保留findings和summary，不输出正文。任务点在章节级另检。')
    else:
        result['output_contract'] = (
            '每条规则恰好一次返回rule_id、status、paragraph_refs和简短reason；'
            'paragraph_refs只能选择当前candidate_paragraphs的text_ref，代替重复quote。'
            '每个task_points恰好一次返回point_id、status、paragraph_refs、reason，放在point_reviews。'
            '须阅读完整必要正文再判断任务是否兑现，定位不代表通过。'
            'not_applicable还须applicability_evidence，含target、observation_scope=complete_candidate及至少8字条件依据。'
            '含多个obligations的规则须逐项obligation_reviews，含obligation_id、status和paragraph_refs；未核对子项不能satisfied。'
            'reason至少8字。每条建议也须返回状态，可明确unknown；coverage_complete只在完整通读和强制条款可核对时为true，建议不确定单列统计。保留findings和summary。')
    return result


def decode(text, request):
    if request.get('review_output_protocol') != VERSION:
        return text
    value = db.loads(text)
    if not isinstance(value, dict):
        raise ValueError('短回执必须为JSON对象')
    if type(value.get('coverage_complete')) is not bool:
        raise ValueError('短回执缺少明确的coverage_complete')
    value = deepcopy(value)
    sources = {row['text_ref']: row for row in request.get('actual_sources', [])}
    paragraphs = {row['text_ref']: (row.get('paragraph_index', index), row)
                  for index, row in enumerate(request.get('candidate_paragraphs', []))}
    for row in value.get('claim_reviews', []):
        if 'source_refs' not in row:
            continue  # Complete legacy-shaped quotes are still validated normally.
        refs = row.pop('source_refs')
        if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in sources for ref in refs):
            raise ValueError('短回执引用了未提供的来源定位')
        row['source_quotes'] = [{'source_id': sources[ref]['id'], 'quote': sources[ref]['text']}
                                for ref in dict.fromkeys(refs)]
    for field in ('rule_reviews', 'point_reviews'):
        for row in value.get(field, []):
            if 'paragraph_refs' not in row:
                continue
            refs = row.pop('paragraph_refs')
            if not isinstance(refs, list) or any(not isinstance(ref, str) or ref not in paragraphs for ref in refs):
                raise ValueError('短回执引用了未提供的正文定位')
            indices = list(dict.fromkeys(paragraphs[ref][0] for ref in refs))
            quote = paragraphs[refs[0]][1]['text'] if refs else ''
            row['paragraph_indices'] = indices
            row['quote' if field == 'rule_reviews' else 'evidence_text'] = quote
    for row in value.get('rule_reviews',[]):
        for child in row.get('obligation_reviews',[]):
            refs=child.pop('paragraph_refs',None)
            if refs is None:continue
            if not isinstance(refs,list) or any(ref not in paragraphs for ref in refs):raise ValueError('子义务引用了未提供的正文定位')
            child['quote']=paragraphs[refs[0]][1]['text'] if refs else ''
    return db.dumps(value)


def points(value, expected, paragraphs):
    """Require exact point coverage and independently supplied model verdicts."""
    rows = value.get('point_reviews', [])
    if not isinstance(rows, list):
        raise ValueError('章节任务点回执必须是数组')
    identities = {row['id'] for row in expected}
    seen = set()
    result = []
    for row in rows:
        if not isinstance(row, dict) or row.get('point_id') not in identities or row['point_id'] in seen:
            raise ValueError('章节任务点回执含未知或重复编号')
        seen.add(row['point_id'])
        status = row.get('status')
        if status not in {'complete', 'partial', 'missing', 'unknown'}:
            raise ValueError('章节任务点回执状态无效')
        indices = row.get('paragraph_indices', [])
        quote = row.get('evidence_text', '')
        valid = (isinstance(indices, list) and bool(indices) and
                 all(type(i) is int and 0 <= i < len(paragraphs) for i in indices) and
                 isinstance(quote, str) and bool(quote.strip()) and
                 any(quote in paragraphs[i].get('text', '') for i in indices))
        result.append({**row, 'status': 'unknown' if status == 'complete' and not valid else status,
                       'method': 'model_assisted_chapter_task_review'})
    if seen != identities:
        raise ValueError('章节任务点检查未覆盖全部编号')
    required = {row['id'] for row in expected if row.get('required')}
    covered = {row['point_id'] for row in result if row['status'] == 'complete'}
    return result, {'status': 'checked' if required <= covered else 'incomplete',
                    'complete': required <= covered, 'required': len(required),
                    'covered': len(required & covered)}


def merge_task_coverage(task, semantic, discourse):
    from .paper_delivery_policy import accelerated
    if accelerated(task):
        semantic['point_reviews'] = discourse.get('point_reviews', [])
        semantic['task_coverage'] = discourse.get('task_coverage', {
            'status': 'incomplete', 'complete': False})
    return semantic
