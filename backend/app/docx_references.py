"""Internal bibliography links with cached, readable citation text."""
import hashlib,re
from collections import Counter
from zipfile import ZipFile
from lxml import etree
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import RGBColor
from docx.text.run import Run

PREFIX='WBRef'


def reference_anchor(reference_id):
    # Word bookmark names must be short identifiers, not arbitrary database IDs.
    return PREFIX+hashlib.sha256(str(reference_id).encode()).hexdigest()[:24]


def paragraph_runs(paragraph):
    """Include runs nested in hyperlinks when applying typography."""
    return [Run(node,paragraph) for node in paragraph._p.iter(qn('w:r'))]


def citation_link(paragraph,reference_id,label,superscript=False):
    run=paragraph.add_run(label)
    run.font.superscript=superscript
    run.font.color.rgb=RGBColor(0,0,0)
    run.font.underline=False
    link=OxmlElement('w:hyperlink')
    link.set(qn('w:anchor'),reference_anchor(reference_id))
    link.set(qn('w:history'),'1')
    link.set(qn('w:tooltip'),'跳转到对应参考文献')
    paragraph._p.replace(run._r,link);link.append(run._r)
    if _NUMBER_ONLY.fullmatch(label):normalize_citation_punctuation(paragraph._p)
    return run


def bookmark_reference(paragraph,reference_id):
    document=paragraph._p.getroottree().getroot()
    existing=list(document.iter(qn('w:bookmarkStart')))
    name=reference_anchor(reference_id)
    if any(node.get(qn('w:name'))==name for node in existing):
        raise ValueError('参考文献书签重复')
    used={int(node.get(qn('w:id'))) for node in existing if str(node.get(qn('w:id'))).isdigit()}
    identity=0
    while identity in used:identity+=1
    start=OxmlElement('w:bookmarkStart');start.set(qn('w:id'),str(identity));start.set(qn('w:name'),name)
    paragraph._p.insert(1 if paragraph._p.pPr is not None else 0,start)
    end=OxmlElement('w:bookmarkEnd');end.set(qn('w:id'),str(identity));paragraph._p.append(end)


def navigation_report(path,expected_citations=None,expected_references=None):
    with ZipFile(path) as archive:root=etree.fromstring(archive.read('word/document.xml'))
    starts=[node.get(qn('w:name')) for node in root.iter(qn('w:bookmarkStart'))]
    links=[node.get(qn('w:anchor')) for node in root.iter(qn('w:hyperlink'))
           if (node.get(qn('w:anchor')) or '').startswith(PREFIX)]
    element_links=len(links)
    # WPS/Word may materialize an anchor hyperlink as a HYPERLINK \l field
    # when saving updated fields. Recognize the actual cached field too.
    instructions=[];stack=[]
    for node in root.iter():
        if node.tag==qn('w:fldSimple'):instructions.append(node.get(qn('w:instr'),''))
        elif node.tag==qn('w:fldChar'):
            kind=node.get(qn('w:fldCharType'))
            if kind=='begin':stack.append({'code':[],'result':False})
            elif kind=='separate' and stack:stack[-1]['result']=True
            elif kind=='end' and stack:instructions.append(''.join(stack.pop()['code']))
        elif node.tag==qn('w:instrText') and stack and not stack[-1]['result']:
            stack[-1]['code'].append(node.text or '')
    for code in instructions:
        if not re.match(r'\s*HYPERLINK\b',code,re.I):continue
        match=re.search(r'\\l\s+"?([A-Za-z_][A-Za-z0-9_]*)',code)
        if match and match[1].startswith(PREFIX):links.append(match[1])
    duplicate=[name for name,count in Counter(starts).items() if count>1]
    dangling=sorted(set(links)-set(starts))
    if duplicate or dangling:raise ValueError('参考文献跳转存在重复或失效书签')
    references=sum(name.startswith(PREFIX) for name in starts)
    if expected_citations is not None and len(links)!=expected_citations:raise ValueError('导出后的正文引用链接数量与稿件不一致')
    if expected_references is not None and references!=expected_references:raise ValueError('导出后的参考文献书签数量与稿件不一致')
    body_text=''.join(node.text or '' for node in root.iter(qn('w:t')))
    mixed=len(re.findall(r'[\u4e00-\u9fff]{2,4}（\d{4}）',body_text))
    numeric_labels=len(re.findall(r'\[\d+\]',body_text))
    return {'citation_links':len(links),'element_links':element_links,'field_links':len(links)-element_links,
            'bibliography_bookmarks':references,
            'dangling_targets':dangling,'duplicate_bookmarks':duplicate,
            'author_year_style_occurrences':mixed,'numeric_labels':numeric_labels,
            'citations_after_punctuation':citation_punctuation_report(root),
            'mechanism':'OOXML internal hyperlinks and bibliography bookmarks; visible citation text retained'}


_NUMBER_ONLY = re.compile(r'\s*\[(\d+)\]\s*\Z')


def _paragraph_text(paragraph):
    return ''.join(t.text or '' for t in paragraph.iter(qn('w:t')))


def _anchor_by_number(root):
    """Map ``[n]`` to the WBRef bookmark on the n-th bibliography entry."""
    result = {}
    fallback = 1
    for paragraph in root.iter(qn('w:p')):
        names = [n.get(qn('w:name')) for n in paragraph.iter(qn('w:bookmarkStart'))
                 if (n.get(qn('w:name')) or '').startswith(PREFIX)]
        if not names:
            continue
        match = re.match(r'\s*\[(\d+)\]', _paragraph_text(paragraph))
        number = int(match.group(1)) if match else fallback
        while number in result:
            number += 1
        fallback = number + 1
        result[number] = names[0]
    return result


def _unwrap_internal_fields(root):
    """Turn HYPERLINK \\l WBRef... fields into plain visible text.

    WPS/Word rewrites element hyperlinks as fields. Fields need a manual
    "update fields" pass, may render as literal field code, and are lost by
    text sanitisation. Element hyperlinks are portable, so we normalise back
    to plain runs and then re-wrap them below.
    """
    converted = 0
    for paragraph in list(root.iter(qn('w:p'))):
        for node in list(paragraph):
            if node.tag != qn('w:fldSimple'):
                continue
            instr = node.get(qn('w:instr')) or ''
            if not (re.search(r'HYPERLINK\b', instr, re.I) and PREFIX in instr):
                continue
            label = ''.join(t.text or '' for t in node.iter(qn('w:t')))
            run = OxmlElement('w:r')
            text = OxmlElement('w:t')
            text.text = label
            run.append(text)
            paragraph.replace(node, run)
            converted += 1
        children = list(paragraph)
        i = 0
        while i < len(children):
            node = children[i]
            fld = node.find(qn('w:fldChar')) if node.tag == qn('w:r') else None
            if fld is None or fld.get(qn('w:fldCharType')) != 'begin':
                i += 1
                continue
            end = None
            for j in range(i + 1, len(children)):
                nxt = children[j]
                f2 = nxt.find(qn('w:fldChar')) if nxt.tag == qn('w:r') else None
                if f2 is not None and f2.get(qn('w:fldCharType')) == 'end':
                    end = j
                    break
            if end is None:
                i += 1
                continue
            segment = children[i:end + 1]
            instr = ''.join(t.text or '' for s in segment for t in s.iter(qn('w:instrText')))
            if not (re.search(r'HYPERLINK\b', instr, re.I) and PREFIX in instr):
                i = end + 1
                continue
            sep = None
            for k, s in enumerate(segment):
                f2 = s.find(qn('w:fldChar')) if s.tag == qn('w:r') else None
                if f2 is not None and f2.get(qn('w:fldCharType')) == 'separate':
                    sep = k
                    break
            visible = ''.join(t.text or '' for s in segment[(sep or 0) + 1:]
                             for t in s.iter(qn('w:t')))
            run = OxmlElement('w:r')
            text = OxmlElement('w:t')
            text.text = visible
            if visible[:1].isspace() or visible[-1:].isspace():
                text.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
            run.append(text)
            parent = segment[0].getparent()
            index = parent.index(segment[0])
            for s in segment:
                parent.remove(s)
            parent.insert(index, run)
            converted += 1
            children = list(paragraph)
            i = index + 1
    return converted


def _make_text_run(text, rpr=None):
    import copy
    run = OxmlElement('w:r')
    if rpr is not None:
        run.append(copy.deepcopy(rpr))
    node = OxmlElement('w:t')
    node.text = text
    if text[:1].isspace() or text[-1:].isspace():
        node.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
    run.append(node)
    return run


def _make_link(anchor, run):
    link = OxmlElement('w:hyperlink')
    link.set(qn('w:anchor'), anchor)
    link.set(qn('w:history'), '1')
    link.set(qn('w:tooltip'), '跳转到对应参考文献')
    link.append(run)
    return link


def _wrap_numeric_citations(root, anchors):
    """Wrap every ``[n]`` in the body with an element hyperlink.

    Exporters and third-party editors variously emit the label as a standalone
    run or inline inside a long paragraph run, so both forms are handled. Inline
    labels are split out into their own run while preserving the original run
    properties (font, size, superscript).
    """
    wrapped = 0
    for paragraph in root.iter(qn('w:p')):
        if any((n.get(qn('w:name')) or '').startswith(PREFIX)
               for n in paragraph.iter(qn('w:bookmarkStart'))):
            continue  # bibliography entry, not a citation
        for run in list(paragraph.findall(qn('w:r'))):
            if run.getparent() is not paragraph:
                continue
            tnodes = run.findall(qn('w:t'))
            value = ''.join(t.text or '' for t in tnodes)
            rpr = run.find(qn('w:rPr'))
            if len(tnodes) == 1:
                matches = [m for m in re.finditer(r'\[(\d+)\]', value)
                           if int(m.group(1)) in anchors]
                if not matches:
                    continue
                pieces = []
                cursor = 0
                for m in matches:
                    if m.start() > cursor:
                        pieces.append(_make_text_run(value[cursor:m.start()], rpr))
                    pieces.append(_make_link(anchors[int(m.group(1))],
                                             _make_text_run(m.group(0), rpr)))
                    cursor = m.end()
                if cursor < len(value):
                    pieces.append(_make_text_run(value[cursor:], rpr))
                index = paragraph.index(run)
                paragraph.remove(run)
                for offset, piece in enumerate(pieces):
                    paragraph.insert(index + offset, piece)
                wrapped += len(matches)
            else:
                match = _NUMBER_ONLY.match(value)
                anchor = anchors.get(int(match.group(1))) if match else None
                if not anchor:
                    continue
                index = paragraph.index(run)
                paragraph.remove(run)
                paragraph.insert(index, _make_link(anchor, run))
                wrapped += 1
    return wrapped


def ensure_citation_links(source, save=True):
    """Normalise bibliography navigation to portable element hyperlinks.

    ``source`` is a path or an open ``docx.Document``. Field links are
    unwrapped first, then every bare ``[n]`` run in the body is re-wrapped as
    ``w:hyperlink`` pointing at the matching WBRef bookmark. This also repairs
    documents whose links were deleted while stripping literal field codes.
    """
    from docx import Document
    if hasattr(source, 'element'):
        root = source.element
        document = None
        path = None
    else:
        path = str(source)
        document = Document(path)
        root = document.element
    anchors = _anchor_by_number(root)
    unwrapped = _unwrap_internal_fields(root)
    wrapped = _wrap_numeric_citations(root, anchors)
    punctuation_moves = normalize_citation_punctuation(root)
    report = {'bibliography_anchors': len(anchors),
              'unwrapped_field_links': unwrapped,
              'wrapped_element_links': wrapped,
              'punctuation_moves': punctuation_moves}
    if document is not None and path and save:
        document.save(path)
    return report


def _numeric_reference_link(node):
    return (node.tag == qn('w:hyperlink')
            and (node.get(qn('w:anchor')) or '').startswith(PREFIX)
            and bool(_NUMBER_ONLY.fullmatch(_paragraph_text(node))))


def _preceding_punctuation(link):
    """Locate plain-run punctuation without crossing fields, bookmarks or other objects."""
    from .citation_placement import PUNCTUATION
    fragments = []
    previous = link.getprevious()
    while previous is not None and previous.tag == qn('w:r'):
        if any(c.tag not in {qn('w:rPr'), qn('w:t')} for c in previous):
            break
        texts = list(previous.iter(qn('w:t')))
        if len(texts) > 1:
            break
        if not texts:
            previous = previous.getprevious()
            continue
        text = texts[0].text or ''
        match = re.search(r'[。.!?！？；;，,\s]+$', text)
        if not match:
            break
        fragments.insert(0, (previous, texts[0], text[:match.start()], match[0]))
        if match.start():
            break
        previous = previous.getprevious()
    return fragments if any(c in PUNCTUATION for row in fragments for c in row[3]) else []


def normalize_citation_punctuation(root):
    """Move only adjacent punctuation, preserving citation targets and run formatting."""
    from copy import deepcopy
    moved = 0
    for paragraph in root.iter(qn('w:p')):
        for link in list(paragraph):
            if not _numeric_reference_link(link):
                continue
            fragments = _preceding_punctuation(link)
            if not fragments:
                continue
            last = link
            while last.getnext() is not None and _numeric_reference_link(last.getnext()):
                last = last.getnext()
            for run, text_node, prefix, suffix in fragments:
                tail = deepcopy(run)
                next(tail.iter(qn('w:t'))).text = suffix
                if prefix:
                    text_node.text = prefix
                else:
                    paragraph.remove(run)
                last.addnext(tail)
                last = tail
            moved += 1
    return moved


def citation_punctuation_report(root):
    count = 0
    for paragraph in root.iter(qn('w:p')):
        for link in paragraph:
            if not _numeric_reference_link(link) or not _preceding_punctuation(link):
                continue
            count += 1
            last = link
            while last.getnext() is not None and _numeric_reference_link(last.getnext()):
                count += 1
                last = last.getnext()
    return count
