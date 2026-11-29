"""Citation locations are claim data; punctuation moves never infer source support."""
from copy import deepcopy
import re

PUNCTUATION = '。.!?！？；;，,'
PLACEMENT_INSTRUCTION = (
    '引用必须逐一对应其支持的具体原句或原子主张，标注位于该论述之后、句号等句末标点之前。'
    '多位作者或不同研究结论在同一段时分别定位，不能把reference_ids列表集中追加到整段末尾，'
    '也不能把本文自己的设计、评价或推论归给前面文献。'
    '返回claim_spans:[{"local_id":"c1","text":"正文中逐字一致的具体论述","source_ids":["实际来源ID"]}]'
    '及citation_intents:[{"claim_id":"c1","reference_id":"实际书目ID","source_ids":["实际来源ID"],"kind":"paraphrase"}]。'
    '可用本次实际给定的evidence_ids、knowledge_unit_ids或document_reading_ids代替source_ids；'
    '同一主张可对应多篇文献，不同主张须分别建立映射。reference_ids只作书目清单，不能代替定位。'
    '不手写编号，不猜测原文或来源；缺少依据时列入missing_materials。'
)


def citation_offset(text, start, end):
    """Retain the exact claim span while rendering its marker before punctuation."""
    offset = end
    while offset > start and text[offset - 1].isspace():
        offset -= 1
    while offset > start and text[offset - 1] in PUNCTUATION:
        offset -= 1
    if not text[start:offset].strip():
        raise ValueError('引用主张不能只有标点或空白')
    return offset


def legacy_citation_offset(text, reference_ids):
    """Only a single source on a single sentence has an unambiguous legacy scope."""
    refs = list(dict.fromkeys(reference_ids or []))
    if len(refs) != 1:
        raise ValueError('多个文献需要分别提供主张与引用位置')
    end = citation_offset(text, 0, len(text))
    prose = text[:end]
    if re.search(r'[。！？!?；;\r\n]|(?<!\d)\.(?!\d)', prose):
        raise ValueError('多句段落需要明确引用支持哪一句，不能自动追加段尾引用')
    return end


def citation_location_problem(paragraph):
    if paragraph.get('preserve_node_id'):
        return None
    refs = set(paragraph.get('reference_ids') or [])
    intents = paragraph.get('citation_intents') or []
    spans = paragraph.get('claim_spans') or []
    if intents or spans:
        located = {row.get('reference_id') for row in intents}
        if refs - located:
            return 'reference_ids中的文献缺少对应citation_intents；须用claim_spans逐句定位，不能退回段尾引用'
        return None
    if refs:
        try:
            legacy_citation_offset(paragraph.get('text', ''), paragraph['reference_ids'])
        except ValueError as error:
            return str(error) + '；请返回claim_spans和citation_intents'
    return None


def candidate_location_problem(candidate):
    for index, paragraph in enumerate(candidate.get('paragraphs', []), 1):
        problem = citation_location_problem(paragraph)
        if problem:
            return f'第{index}段引用定位缺失：{problem}'
    return None


def legacy_citation_content(text, citations):
    if not citations:
        return [{'type': 'text', 'text': text}] if text else []
    offset = legacy_citation_offset(text, [n['attrs']['citationId'] for n in citations])
    return ([{'type': 'text', 'text': text[:offset]}] if offset else []) + citations + (
        [{'type': 'text', 'text': text[offset:]}] if offset < len(text) else [])


def normalize_document_citations(document):
    """Export a copy with adjacent citation atoms before punctuation, without guessing claims.

    This does not move a paragraph-tail citation to some earlier sentence. Existing
    evidence mappings and the saved manuscript are left intact.
    """
    root = deepcopy(document)

    def visit(node):
        children = node.get('content', [])
        for child in children:
            visit(child)
        if node.get('type') not in {'paragraph', 'heading'}:
            return
        out = []
        for child in children:
            if child.get('type') != 'citation':
                out.append(child)
                continue
            suffix = []
            moved_punctuation = False
            while out and out[-1].get('type') == 'text':
                previous = out[-1]
                text = previous.get('text', '')
                match = re.search(r'[。.!?！？；;，,\s]+$', text)
                if not match:
                    break
                tail = deepcopy(previous)
                tail['text'] = match[0]
                suffix.insert(0, tail)
                moved_punctuation |= any(c in PUNCTUATION for c in match[0])
                if match.start():
                    out[-1] = {**previous, 'text': text[:match.start()]}
                    break
                out.pop()
            if moved_punctuation:
                out.append(child)
                out.extend(suffix)
            else:
                out.extend(suffix)
                out.append(child)
        node['content'] = out

    visit(root)
    return root
