"""Read complete, question-selected original units when a whole book cannot fit.

Navigation chooses ranges; only validated original text becomes evidence. No model
calls, clipping, or inferred semantic coverage are involved.
"""
import re
from . import db, knowledge_units as units

VERSION = 'question.materials.v1'
TOPICS = {
    'methods': r'研究方法|方法设计|研究设计|method(?:s|ology)?|approach',
    'conditions': r'适用条件|实验环境|样本|数据集|实验设置|假设|dataset|sample|setting|assumption',
    'results': r'实验结果|研究结果|结果分析|评估|比较|results?|evaluation|comparison',
    'limitations': r'局限|不足|限制|讨论|未来工作|limitations?|discussion|future work',
}


def read(pid, directory, query, hits, max_chars, max_bytes=None, *, intent='research'):
    if max_chars < 200:
        return [], {'status': 'budget_exhausted', 'version': VERSION}
    available = [row for row in directory['units'] if row['review_state'] != 'excluded']
    if not available:
        return [], {'status': 'no_current_units', 'version': VERSION}
    from .parsers import tokens
    words = set(tokens(query).split())
    previews = {row['id']: row['preview'] for row in db.rows(
        'SELECT id,text AS preview FROM knowledge_units WHERE parse_id=?',
        (directory['parse_id'],))}
    def score(row):
        text = previews.get(row['unit_id'], '')
        return len(words & set(tokens(text).split()))
    ranked = sorted(available, key=lambda row: (-score(row), row['ordinal']))
    anchors = {hit.get('knowledge_unit_id') or hit.get('unit_id') for hit in hits
               if hit.get('file_id') == directory['file_id']}
    selected_anchors = [row for row in ranked if row['unit_id'] in anchors]
    if not selected_anchors:
        selected_anchors = ranked[:1] if ranked and score(ranked[0]) else []
    candidates = [('question', row) for row in selected_anchors[:2]]
    located = {}
    topics = TOPICS if intent == 'research' else {
        'scope': r'适用|要求|范围|scope|requirement',
        'examples': r'正例|反例|示例|错误|正确|example',
        'authority': r'评分|规范|标准|指导|rubric|standard'}
    for topic, pattern in topics.items():
        matches = [row for row in ranked if re.search(pattern,
            previews.get(row['unit_id'], '') + ' ' + ' '.join([row.get('label',''),*row.get('heading_candidates',[]),*row.get('heading_path', [])]), re.I)]
        if matches:
            def topic_priority(row):
                preview=previews.get(row['unit_id'],'')
                heading=' '.join([row.get('label',''),*row.get('heading_candidates',[]),*row.get('heading_path',[])])
                navigation=bool(re.search(r'^\s*(?:目录|目\s+录|contents|table of contents)\b',preview,re.I))
                return (navigation,not bool(re.search(pattern,heading,re.I)),-score(row),row['ordinal'])
            matches.sort(key=topic_priority)
            located[topic] = matches[0]['unit_id']
            candidates.append((topic, matches[0]))
    # Never read arbitrary introductory pages when there is no relevant anchor.
    if not candidates:
        return [], {'version': VERSION, 'status': 'no_question_range', 'semantic_support': 'not_checked'}
    chosen = {}; omitted = []; total = 0; used_bytes = 0
    positions = {row['unit_id']: index for index, row in enumerate(available)}
    for topic, anchor in candidates:
        stream=anchor.get('locator',{}).get('context_stream',anchor.get('origin'))
        scoped=[row for row in available if row.get('locator',{}).get('context_stream',row.get('origin'))==stream]
        at=next(i for i,row in enumerate(scoped) if row['unit_id']==anchor['unit_id'])
        heading = anchor.get('heading_path')
        if heading:
            group = [row for row in scoped if row.get('heading_path') == heading]
        else:
            group = scoped[max(0, at-1):at+2]
            page=anchor.get('locator',{}).get('page')
            if isinstance(page,int):group=[row for row in group if abs(row.get('locator',{}).get('page',page)-page)<=1]
        if anchor.get('kind') in ('table','figure','formula'):
            anchor_page=anchor.get('locator',{}).get('page')
            group=[row for row in scoped if row.get('locator',{}).get('page')==anchor_page]
        # Excluded neighbours break the range; do not bridge over missing context.
        if any(row.get('review_state')=='excluded' for row in group):
            omitted.append({'topic': topic, 'unit_id': anchor['unit_id'], 'reason': 'excluded_context'})
            continue
        if intent=='guidance' and directory.get('extension')=='.pptx':
            required=[];missing_native=False
            for row in group:
                if row.get('origin')=='pptx_slide':continue
                page=row.get('locator',{}).get('page')
                native=next((item for item in available if item.get('origin')=='pptx_slide'
                    and item.get('locator',{}).get('page')==page),None)
                if native is None:
                    missing_native=True;break
                required.append(native)
            if missing_native:
                omitted.append({'topic':topic,'unit_id':anchor['unit_id'],'reason':'needs_original_slide'})
                continue
            identities={row['unit_id'] for row in [*group,*required]}
            group=[row for row in available if row['unit_id'] in identities]
        new = [row for row in group if row['unit_id'] not in chosen]
        if total + sum(row['characters'] for row in new) > max_chars:
            omitted.append({'topic': topic, 'unit_id': anchor['unit_id'], 'reason': 'range_budget'})
            continue
        actual = [units.get(pid, row['unit_id'], remote=True, intent=intent) for row in new]
        size = sum(len(row['text'].encode('utf-8')) for row in actual)
        if max_bytes is not None and used_bytes+size > max_bytes:
            omitted.append({'topic': topic, 'unit_id': anchor['unit_id'], 'reason': 'range_byte_budget'})
            continue
        for row in actual:
            chosen[row['id']] = row
            total += len(row['text'])
        used_bytes += size
    ordered = [chosen[row['unit_id']] for row in available if row['unit_id'] in chosen]
    return ordered, {'version': VERSION, 'status': 'read' if ordered else 'needs_narrower_range',
        'scope': 'question_bound_complete_units', 'question': query,
        'unit_ids': [row['id'] for row in ordered],
        'topic_navigation': {topic: ('provided' if identity in chosen else 'not_provided')
                             for topic, identity in located.items()},
        'unlocated_topics': [topic for topic in topics if topic not in located],
        'omitted_ranges': omitted, 'unread_unit_count': len(available)-len(ordered),
        'document_text_complete': len(ordered) == len(available), 'semantic_support': 'not_checked'}
