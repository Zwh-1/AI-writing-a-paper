"""交付态守卫（submission-state delivery guard）。

内部草稿刻意保留【待补证据】等缺口标记以便审阅；正式提交的论文不能带这些
标记，也不能依赖「用户手动更新域」才能显示目录页码与标题编号。本模块把两者
分开：

* 检测层：对候选文档与成品 DOCX 做确定性扫描，问题进入导出报告，strict 模式
  可直接阻断，避免缺陷悄悄进入交付件。
* 定稿层：把上一轮人工返工的做法工程化为幂等后处理——标准写包、清理明文域
  代码与占位标记、隔离前置页页眉页脚、把标题自动编号固化为文字、目录静态化
  并回填真实页码。定稿只产出独立的「提交版」副本，不改写内部审核用主文件。

不改动 exports.py 的既有生成语义，因此草稿/审核链路与既有测试保持兼容。
"""
from __future__ import annotations

import io
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from lxml import etree as E

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
PKG = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'


def w(tag):
    return '{%s}%s' % (W, tag)


# Draft / audit meta-discourse and literal field codes that must never reach a
# submitted thesis. These are string-level facts, not a truth judgement.
FORBIDDEN = re.compile(
    r'【待补[^】]*】|待补证据|[（(]见[）)]|页码待更新|题名待补|图表引用失效|引用源未找到|'
    r'\bSEQ\s+(?:Figure|Table)\b|\bREF\s+\w|\bHYPERLINK\s|\\l\b|'
    r'\bPAGEREF\b|\bTOC\s*\\o|\bSTYLEREF\b|\bTODO\b|\bTBD\b',
    re.I)

# Conservative text rewrites. We only delete explicit markers / field-code
# literals and repair stranded punctuation; we never invent academic content.
# A sentence that is *nothing but* meta-discourse is removed, not paraphrased.
_REWRITES = [
    (re.compile(r'【待补[^】]*】'), ''),
    (re.compile(r'\bSEQ\s+(?:Figure|Table)\b(?:\s*\\r\s*\d+)?\s*\\\*\s*ARABIC\s*', re.I), ''),
    (re.compile(r'\\\*\s*ARABIC\s*', re.I), ''),
    (re.compile(r'\bSTYLEREF\s+\S+\s*(?:\\n\s*)?', re.I), ''),
    (re.compile(r'\bREF\s+\S+\s*\\h\s*', re.I), ''),
    (re.compile(r'\bPAGEREF\s+\S+\s*\\h\s*', re.I), ''),
    (re.compile(r'\bHYPERLINK\s+\\l\s+"[^"]*"\s*', re.I), ''),
    (re.compile(r'\bTOC\s*\\o\s+"[^"]*"\s*', re.I), ''),
    (re.compile(r'\s*【?(?:TODO|TBD)】?\s*', re.I), ''),
    (re.compile(r'待补证据'), ''),
]

_SELF_TALK = re.compile(
    r'待补证据|页码待更新|图表引用失效|引用源未找到')


def sanitize_text(text):
    """Return ``(clean_text, removed_markers)`` for a text node.

    Removes explicit draft markers and literal field codes, then repairs
    punctuation left behind. Sentences consisting only of self-referential
    audit language are dropped; their information belongs in the accompanying
    report (missing_materials / 论证覆盖与未决项.json), not in the thesis.
    """
    if not text:
        return text, []
    original = text
    removed = []
    for pattern, replacement in _REWRITES:
        hit = pattern.search(text)
        if hit:
            removed.append(hit.group(0).strip())
        text = pattern.sub(replacement, text)
    if _SELF_TALK.search(text):
        kept = []
        for sentence in re.split(r'(?<=[。；;！？!?])', text):
            if sentence.strip() and not _SELF_TALK.search(sentence):
                kept.append(sentence)
        text = ''.join(kept)
        if _SELF_TALK.search(original):
            removed.append('自曝式元话语整句')
    text = re.sub(r'[ \t]{2,}', ' ', text)
    text = re.sub(r'-\s+', '-', text)
    text = re.sub(r'[，、；]\s*[，、；]', '，', text)
    text = re.sub(r'。\s*[，、；]', '。', text)
    text = re.sub(r'^[，、；。\s]+', '', text)
    text = re.sub(r'[，、；]\s*$', '。', text) if text and text[-1] not in '。！？.!?' else text
    return text, removed


def check_text(text):
    """Return the list of forbidden patterns present in a plain text node."""
    if not text:
        return []
    return sorted({m.group(0).strip() for m in FORBIDDEN.finditer(text)})


def scan_document(doc):
    """Deterministic scan of a candidate document tree (no truth judgement)."""
    from . import documents
    findings = []
    blocks = [b for b in doc.get('content', []) if isinstance(b, dict)]
    headings = [i for i, b in enumerate(blocks) if b.get('type') == 'heading']
    for position, index in enumerate(headings):
        end = headings[position + 1] if position + 1 < len(headings) else len(blocks)
        has_body = any(b.get('type') == 'paragraph' and documents.plain(b).strip()
                      for b in blocks[index + 1:end])
        if not has_body:
            findings.append({'code': 'heading_only_section',
                             'excerpt': documents.plain(blocks[index])[:120],
                             'severity': 'error',
                             'message': '小节只有标题、没有实质正文，导出后会表现为章节缺失'})
    for node in documents.nodes(doc):
        if node.get('type') == 'text':
            hits = check_text(node.get('text', ''))
            if hits:
                findings.append({'code': 'delivery_artifact', 'severity': 'error',
                                 'excerpt': node.get('text', '')[:160], 'markers': hits,
                                 'message': '正文含草稿占位、自曝式元话语或泄漏的域代码'})
    return findings


def _read_parts(path):
    with zipfile.ZipFile(str(path)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _all_text(parts):
    root = E.fromstring(parts['word/document.xml'])
    return '\n'.join(t.text or '' for t in root.iter(w('t')))


def check_docx(path, fmt=None):
    """Scan a finished DOCX. Returns ``{'checks': [...], 'pass', 'fail', ...}``.

    Checks: package integrity, literal field codes, draft markers, empty
    heading-only sections, front-matter header/footer leakage, TOC placeholders
    and reliance on native auto-numbering (readers that do not render numPr).
    """
    checks = []

    def add(key, ok, detail='', severity='fail'):
        checks.append({'key': key, 'result': 'pass' if ok else severity, 'detail': detail,
                       'method': 'delivery_guard'})

    try:
        parts = _read_parts(path)
    except (zipfile.BadZipFile, KeyError, OSError) as exc:
        add('docx_package_readable', False, str(exc)[:200])
        return {'checks': checks, 'pass': 0, 'fail': len(checks), 'readable': False}
    required = {'[Content_Types].xml', 'word/document.xml', '_rels/.rels'}
    add('docx_package_required_parts', required.issubset(parts),
        '缺少 ' + ','.join(sorted(required - set(parts))) if not required.issubset(parts) else '')
    try:
        doc = E.fromstring(parts['word/document.xml'])
        add('document_xml_wellformed', True)
    except E.XMLSyntaxError as exc:
        add('document_xml_wellformed', False, str(exc)[:200])
        return {'checks': checks, 'pass': sum(c['result'] == 'pass' for c in checks),
                'fail': sum(c['result'] != 'pass' for c in checks), 'readable': False}
    texts = [t.text or '' for t in doc.iter(w('t'))]
    joined = '\n'.join(texts)
    markers = sorted({m for t in texts for m in check_text(t)})
    add('no_draft_markers', not markers, '；'.join(markers[:8]))
    literal_fields = [t for t in texts if re.search(r'\bSEQ\s|\bREF\s|\bHYPERLINK|\bPAGEREF|\bTOC\s*\\o|\\\*\s*ARABIC', t, re.I)]
    add('no_literal_field_codes', not literal_fields, '；'.join(t[:60] for t in literal_fields[:4]))
    add('no_unresolved_toc_pages', '页码待更新' not in joined and not re.search(r'目录[^\n]*\t0\b', joined))
    # A heading paragraph immediately followed by another heading/table/section
    # break means a section rendered with no body text.
    paragraphs = list(doc.iter(w('p')))
    empty_headings = 0
    for i, para in enumerate(paragraphs):
        style = para.find(w('pPr') + '/' + w('pStyle'))
        name = style.get(w('val')) if style is not None else ''
        if not (name.lower().startswith('heading') or name.lower().startswith('toc')):
            continue
        nxt = paragraphs[i + 1] if i + 1 < len(paragraphs) else None
        if nxt is None:
            empty_headings += 1
            continue
        nxt_style = nxt.find(w('pPr') + '/' + w('pStyle'))
        nxt_name = nxt_style.get(w('val')) if nxt_style is not None else ''
        if nxt_name.lower().startswith('heading'):
            empty_headings += 1
    add('no_heading_without_body', empty_headings == 0, '连续标题段落 %d 处' % empty_headings)
    native = sum(1 for p in paragraphs if p.find(w('pPr') + '/' + w('numPr')) is not None
                 and (p.find(w('pPr') + '/' + w('pStyle')) is not None))
    add('no_native_autonumbering_dependency', native == 0,
        '依赖自动编号的标题 %d 处（WPS/LibreOffice 可能不渲染）' % native)
    # Citation navigation audit is exposed separately: draft exports may not
    # carry bibliography bookmarks at all, so folding it into pass/fail would
    # change long-standing acceptance contracts.
    try:
        from .docx_references import navigation_report
        nav = navigation_report(path)
    except Exception as exc:
        nav = {'error': str(exc)[:200], 'citation_links': 0,
               'dangling_targets': [], 'author_year_style_occurrences': 0,
               'bibliography_bookmarks': 0}
    citation_audit = {
        'navigation': nav,
        'links_present': nav.get('citation_links', 0) > 0,
        'dangling_targets': nav.get('dangling_targets', []),
        'bibliography_bookmarks': nav.get('bibliography_bookmarks', 0),
        'mixed_author_year_occurrences': nav.get('author_year_style_occurrences', 0),
        'after_punctuation_occurrences': nav.get('citations_after_punctuation', 0),
    }
    # Figure/table balance is reported separately for the same reason as
    # citations: an already-written draft cannot gain new diagrams, so making
    # it a hard pass/fail would misreport the state of the source manuscript.
    try:
        from .visual_balance import check_docx as visual_check
        visual_audit = visual_check(path, fmt)
    except Exception as exc:
        visual_audit = {'error': str(exc)[:200], 'checks': [], 'pass': 0, 'fail': 0, 'stats': {}}
    return {'checks': checks,
            'pass': sum(c['result'] == 'pass' for c in checks),
            'fail': sum(c['result'] != 'pass' for c in checks),
            'readable': True, 'format': fmt or {},
            'citation_audit': citation_audit,
            'visual_audit': visual_audit}


# ---------------------------------------------------------------------------
# Finalization: produce an independent, submission-ready copy.
# ---------------------------------------------------------------------------

_CHINESE = '零一二三四五六七八九十'


def _set_run_font(run_element, east, latin, size_pt):
    rpr = run_element.find(w('rPr'))
    if rpr is None:
        rpr = E.Element(w('rPr'))
        run_element.insert(0, rpr)
    fonts = rpr.find(w('rFonts'))
    if fonts is None:
        fonts = E.SubElement(rpr, w('rFonts'))
    for key, value in (('eastAsia', east), ('ascii', latin), ('hAnsi', latin), ('cs', latin)):
        fonts.set(w(key), value)
    sz = rpr.find(w('sz'))
    if sz is None:
        sz = E.SubElement(rpr, w('sz'))
    sz.set(w('val'), str(int(round(size_pt * 2))))
    szcs = rpr.find(w('szCs'))
    if szcs is None:
        szcs = E.SubElement(rpr, w('szCs'))
    szcs.set(w('val'), str(int(round(size_pt * 2))))


def _style_name_map(doc):
    """styleId -> style name. Word stores numeric ids (``4``, ``167``), so
    matching the raw ``w:pStyle/@w:val`` against "Heading 2" silently failed
    and every heading was treated as an unknown level."""
    try:
        return {str(s.style_id): (s.name or '') for s in doc.styles}
    except Exception:
        return {}


def _style_level(para, names=None):
    ppr = para.find(w('pPr'))
    if ppr is None:
        return None
    # Native numbering is the most direct statement of level: ilvl is 0-based.
    numpr = ppr.find(w('numPr'))
    if numpr is not None:
        ilvl = numpr.find(w('ilvl'))
        if ilvl is not None:
            try:
                raw = ilvl.get(w('val'))
                if raw is not None:
                    return max(1, int(raw) + 1)
            except (TypeError, ValueError):
                pass
    # Then the style name, resolved through the styles part rather than the id.
    pstyle = ppr.find(w('pStyle'))
    sid = (pstyle.get(w('val')) if pstyle is not None else '') or ''
    name = str((names or {}).get(sid, sid) or '')
    match = re.search(r'(?:Heading|标题)\s*([1-9])', name, re.I)
    if match:
        return int(match.group(1))
    if re.search(r'chapter\s*heading|章\s*标题', name, re.I):
        return 1
    # Finally the explicit outline level, which templates often carry instead.
    outline = ppr.find(w('outlineLvl'))
    if outline is not None:
        try:
            return int(outline.get(w('val'))) + 1
        except (TypeError, ValueError):
            return None
    return None


def _numbering_formats(doc):
    """(numId, ilvl) -> lvlText, e.g. ``%1`` or ``第%1章``.

    Reading the document's own numbering definition keeps the literal number
    identical to what Word would have drawn, instead of forcing one house style
    that then disagrees with the static table of contents.
    """
    formats = {}
    try:
        part = doc.part.numbering_part
        root = part.element
    except Exception:
        return formats
    abstract = {}
    for node in root.iter(w('abstractNum')):
        aid = node.get(w('abstractNumId'))
        levels = {}
        for lvl in node.iter(w('lvl')):
            ilvl = lvl.get(w('ilvl'))
            text = lvl.find(w('lvlText'))
            start = lvl.find(w('start'))
            levels[ilvl] = {'text': (text.get(w('val')) if text is not None else None),
                            'start': (start.get(w('val')) if start is not None else None)}
        abstract[aid] = levels
    for node in root.iter(w('num')):
        nid = node.get(w('numId'))
        aid_node = node.find(w('abstractNumId'))
        aid = aid_node.get(w('val')) if aid_node is not None else None
        if aid in abstract:
            formats[nid] = abstract[aid]
    return formats


def _format_level(text_pattern, counters):
    if not text_pattern:
        return None

    def repl(match):
        index = int(match.group(1))
        return str(counters.get(index, 0))

    return re.sub(r'%([1-9])', repl, text_pattern)


def _strip_existing_number(text):
    text = re.sub(r'^\s*第[一二两三四五六七八九十百零\d]+章\s*[、.．]?\s*', '', text)
    return re.sub(r'^\d+(?:\.\d+){0,2}(?:\s+|[、．.])', '', text).strip()


def _literal_numbering(doc_element, east='黑体', latin='Times New Roman', sizes=(16, 14, 12),
                       names=None, formats=None, component_styles=None):
    """Fold native multi-level numbering into heading text and pin run fonts.

    The rendered number follows the document's own numbering definition, so a
    ``第%1章`` template keeps 第1章 while an arabic template keeps ``1`` and the
    result still matches the static table of contents.
    """
    names = names or {}
    formats = formats or {}
    counters = {1: 0, 2: 0, 3: 0}
    changed = 0
    for para in doc_element.iter(w('p')):
        level = _style_level(para, names)
        numpr = para.find(w('pPr') + '/' + w('numPr'))
        if level is None or numpr is None:
            continue
        style=(component_styles or {}).get('heading_'+str(min(level,3)),{})
        run_east=style.get('font',east);run_latin=style.get('latin_font',latin);run_size=style.get('font_size',sizes[min(level,3)-1])
        counters[level] += 1
        for deeper in (2, 3):
            if deeper > level:
                counters[deeper] = 0
        num_id = numpr.find(w('numId'))
        ilvl = numpr.find(w('ilvl'))
        num_id = num_id.get(w('val')) if num_id is not None else None
        ilvl_val = (ilvl.get(w('val')) if ilvl is not None else str(level - 1)) or '0'
        pattern = (formats.get(num_id) or {}).get(ilvl_val, {}).get('text')
        number = _format_level(pattern, counters)
        if not number:
            if level == 1:
                number = str(counters[1])
            else:
                number = '.'.join(str(counters[i]) for i in range(1, level + 1))
        number = number.strip()
        texts = [t for t in para.iter(w('t'))]
        body = ''.join(t.text or '' for t in texts)
        if number and number in body:
            number = ''
        if number:
            first_run = para.find(w('r'))
            new_run = E.Element(w('r'))
            new_t = E.SubElement(new_run, w('t'))
            new_t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
            new_t.text = number + ' '
            _set_run_font(new_run, run_east, run_latin, run_size)
            if first_run is not None:
                first_run.addprevious(new_run)
            else:
                para.append(new_run)
            changed += 1
        if texts:
            texts[0].text = _strip_existing_number(texts[0].text or '')
        for run in para.iter(w('r')):
            _set_run_font(run, run_east, run_latin, run_size)
        ppr = para.find(w('pPr'))
        if ppr is not None:
            ppr.remove(numpr)
    return changed


def _clean_text_elements(root):
    """Remove literal field codes and draft markers from w:t nodes."""
    removed = []
    for node in root.iter(w('t')):
        clean, hits = sanitize_text(node.text or '')
        if hits:
            removed.extend(hits)
        node.text = clean
    return removed


# Numeric (顺序编码制) citations must not be mixed with author-year prose like
# 「武鹏伟（2023）」. The writing prompts now forbid it at generation time;
# this repair normalises documents that were produced before that rule existed.
_AUTHOR_YEAR = re.compile(r'([\u4e00-\u9fff]{2,4})（\d{4}）')


def _normalize_citation_prose(root):
    """Strip author-year parentheses, keeping the author name and the [n] label."""
    changed = 0
    for node in root.iter(w('t')):
        value = node.text or ''
        new, count = _AUTHOR_YEAR.subn(r'\1', value)
        if count:
            node.text = new
            changed += count
    return changed


def _isolate_frontmatter(doc):
    """Clear header/footer stories for every section that has no chapter heading.

    Without an explicit empty story Word inherits the previous section's
    header/footer, which is exactly how a cover page ends up with a running
    header and a page number. If front matter and body share a single section
    (the common defect), insert a section break before the first body chapter
    so they can be isolated at all.
    """
    from docx.oxml.ns import qn
    body = doc.element.body
    names = _style_name_map(doc)
    sections = list(doc.sections)
    if not sections:
        return 0
    frontmatter_titles = ('目录', '摘要', 'Abstract', '原创', '声明', '致谢', '参考文献', 'Contents')
    if len(sections) == 1:
        chapter_para = None
        for child in body:
            if child.tag != qn('w:p'):
                continue
            level = _style_level(child, names)
            text = ''.join(t.text or '' for t in child.iter(w('t'))).strip()
            if level == 1 and text and not any(key in text for key in frontmatter_titles):
                chapter_para = child
                break
        if chapter_para is not None and chapter_para.getprevious() is not None:
            # Use python-docx's registered element classes: a plain lxml
            # w:sectPr is not a CT_SectPr and breaks doc.sections afterwards.
            from docx.oxml import OxmlElement
            marker = OxmlElement('w:p')
            props = OxmlElement('w:pPr')
            section = OxmlElement('w:sectPr')
            section_type = OxmlElement('w:type')
            section_type.set(qn('w:val'), 'nextPage')
            section.append(section_type)
            spacing = OxmlElement('w:spacing')
            for key, value in (('before', '0'), ('after', '0'), ('line', '20'), ('lineRule', 'exact')):
                spacing.set(qn('w:' + key), value)
            props.append(spacing)
            rpr = OxmlElement('w:rPr')
            size = OxmlElement('w:sz')
            size.set(qn('w:val'), '2')
            rpr.append(size)
            props.append(rpr)
            props.append(section)
            marker.append(props)
            chapter_para.addprevious(marker)
            sections = list(doc.sections)
    has_chapter = [False] * len(sections)
    index = 0
    for child in body:
        if child.tag != qn('w:p'):
            continue
        level = _style_level(child, names)
        if level == 1:
            text = ''.join(t.text or '' for t in child.iter(w('t')))
            if (text.strip() and index < len(has_chapter)
                    and not any(key in text for key in frontmatter_titles)):
                has_chapter[index] = True
        if child.find(w('pPr') + '/' + w('sectPr')) is not None:
            index += 1
    cleared = 0
    for i, sec in enumerate(sections):
        if has_chapter[i]:
            continue
        for story in (sec.header, sec.even_page_header, sec.first_page_header,
                      sec.footer, sec.even_page_footer, sec.first_page_footer):
            story.is_linked_to_previous = False
            for para in story.paragraphs:
                # Runs may be nested inside hyperlinks/smart tags, so removing
                # them from the paragraph directly raises "not a child". Clearing
                # every text node (including field instructions) is safe.
                for text_node in para._p.iter():
                    if text_node.tag in (w('t'), w('instrText'), w('delText')):
                        text_node.text = ''
        cleared += 1
    return cleared


def _find_toc_paragraph(doc):
    from docx.oxml.ns import qn
    for para in doc.paragraphs:
        codes = ' '.join(t.text or '' for t in para._p.iter(qn('w:instrText')))
        if 'TOC' in codes:
            return para
    return None


def _is_toc_entry_para(para):
    name = (para.style.name or '').lower()
    if name.startswith('toc') or 'table of contents' in name:
        return True
    codes = ' '.join(t.text or '' for t in para._p.iter(w('instrText')))
    return 'TOC' in codes


def _toc_block(doc, toc):
    """Every paragraph that belongs to the table of contents, not just the first.

    Rebuilding only the first entry used to duplicate the directory: the new
    block was inserted where entry one sat and the remaining entries stayed
    below it.
    """
    paras = list(doc.paragraphs)
    index = next((i for i, p in enumerate(paras) if p._p is toc._p), None)
    if index is None:
        return [toc]
    low = index
    while low > 0 and _is_toc_entry_para(paras[low - 1]):
        low -= 1
    high = index
    while high + 1 < len(paras) and _is_toc_entry_para(paras[high + 1]):
        high += 1
    return paras[low:high + 1]


def _collect_toc_entries(doc):
    from docx.oxml.ns import qn
    names = _style_name_map(doc)
    entries = []
    for para in doc.paragraphs:
        level = _style_level(para._p, names)
        if level is None:
            continue
        text = ''.join(t.text or '' for t in para._p.iter(qn('w:t'))).strip()
        if text and '目录' not in text:
            entries.append({'level': level, 'text': text})
    return entries


def _resolve_pages(docx_path, entries, frontmatter_pages):
    """Render a temporary PDF and map each TOC entry to a printed page number."""
    try:
        import pymupdf
    except ImportError:
        return None
    from shutil import which
    tool = which('soffice')
    candidates = [tool, r'C:\Program Files\LibreOffice\program\soffice.exe',
                  r'C:\Program Files (x86)\LibreOffice\program\soffice.exe']
    tool = next((c for c in candidates if c and Path(c).is_file()), None)
    if not tool:
        return None
    with tempfile.TemporaryDirectory(prefix='delivery-guard-') as folder:
        try:
            subprocess.run([str(tool), '--headless', '--convert-to', 'pdf', '--outdir', folder,
                            str(docx_path)], capture_output=True, timeout=180)
        except (OSError, subprocess.SubprocessError):
            return None
        # LibreOffice names the output after the source file, not "render.pdf",
        # so a fixed filename check made every page lookup fail silently.
        produced = sorted(Path(folder).glob('*.pdf'))
        if not produced:
            return None
        pdf = pymupdf.open(str(produced[0]))
        pages = [p.get_text() for p in pdf]
        pdf.close()
    normalize = lambda s: re.sub(r'\s+', '', s)
    norm_pages = [normalize(text) for text in pages]
    keys = [normalize(entry['text']) for entry in entries if entry['text']]
    # The directory page lists every entry, so a naive search always "finds"
    # chapter one on the contents page and every page number collapses to 1.
    # Any page carrying several entry titles is a contents page, not body text.
    def is_contents(index):
        hits = sum(1 for key in keys if key and key in norm_pages[index])
        return hits >= 4

    first_key = keys[0] if keys else ''
    body_start = next((i for i in range(len(norm_pages))
                       if first_key and first_key in norm_pages[i] and not is_contents(i)), 0)
    result = []
    for key in keys:
        page = None
        for i in range(body_start, len(norm_pages)):
            if is_contents(i):
                continue
            if key and key in norm_pages[i]:
                page = i - body_start + 1
                break
        result.append(page if page and page > 0 else None)
    return result


def finalize_docx(src, dst, *, harden=True, resolve_pages=True, sanitize=True,
                   literal_numbering=True,
                   east='黑体', latin='Times New Roman', sizes=(16, 14, 12),
                   frontmatter_pages=0, formatting_plan=None):
    """Write an independent submission-ready copy to ``dst``.

    Returns a report dict. Never modifies ``src`` and never invents academic
    content: only explicit markers are removed, and the removed markers are
    listed in the report so the information is still auditable.

    Structural normalisation (literal heading numbers, citation links, three
    line tables, front-matter headers) is not tied to submission: a preview that
    is missing its numbering is useless for review, so ``harden`` runs for every
    mode. ``sanitize`` stays opt-in because a draft must keep its evidence-gap
    markers visible to the reviewer.
    """
    from docx import Document
    from docx.oxml.ns import qn

    src_path = Path(src)
    dst_path = Path(dst)
    report = {'source': str(src_path), 'output': str(dst_path), 'changes': [],
              'removed_markers': [], 'warnings': []}
    # 1. Standard re-save: normalizes a package that third-party patching left
    #    unloadable (LibreOffice: "source file could not be loaded").
    doc = Document(str(src_path))
    removed = _clean_text_elements(doc.element) if sanitize else []
    report['removed_markers'] = removed[:200]
    if removed:
        report['changes'].append('清理正文占位标记与明文域代码 %d 处' % len(removed))
    prose_fixed = _normalize_citation_prose(doc.element) if sanitize else 0
    if prose_fixed:
        report['changes'].append('统一顺序编码制：清理「作者（年份）」混用 %d 处' % prose_fixed)
    # Sanitisation used to delete HYPERLINK/REF field literals together with
    # the navigation they carried, leaving zero clickable citations. Rebuild
    # portable element hyperlinks from the surviving WBRef bookmarks.
    try:
        from .docx_references import ensure_citation_links
        nav = ensure_citation_links(doc, save=False)
        if nav['wrapped_element_links'] or nav['unwrapped_field_links']:
            report['changes'].append('重建文献引用跳转链接 %d 处（展开域链接 %d 处）'
                                     % (nav['wrapped_element_links'], nav['unwrapped_field_links']))
        report['citation_link_repair'] = nav
    except Exception as exc:
        report['warnings'].append('引用跳转重建失败：%s' % str(exc)[:150])
    if harden and literal_numbering:
        changed = _literal_numbering(doc.element, east, latin, sizes,
                                     names=_style_name_map(doc),
                                     formats=_numbering_formats(doc),component_styles=(formatting_plan or {}).get('components',{}))
        if changed:
            report['changes'].append('固化标题编号为文字并固定字体字号 %d 处' % changed)
    cleared = _isolate_frontmatter(doc)
    if formatting_plan:
        from docx.shared import Mm
        config=formatting_plan.get('config',{})
        document_style=formatting_plan.get('components',{}).get('document',{})
        for section in doc.sections:
            for prop,key in (('header_distance','header_distance'),('footer_distance','footer_distance')):
                if getattr(section,prop) is None and key in document_style:setattr(section,prop,Mm(document_style[key]))
            if section.page_width is None:section.page_width=Mm(210)
            if section.page_height is None:section.page_height=Mm(297)
            for side in ('top','bottom','left','right'):
                if getattr(section,side+'_margin') is None:setattr(section,side+'_margin',Mm(config.get('margin_'+side,25)))
    if cleared:
        report['changes'].append('隔离前置页页眉页脚 %d 节' % cleared)
    # Tables produced by WPS / the old default were fully gridded and carried
    # process-style captions; normalise both without touching cover forms.
    try:
        from .visual_balance import enforce_three_line_tables, normalize_captions, renumber_captions
        table_style=(formatting_plan or {}).get('components',{}).get('table_body',{})
        n_tables = enforce_three_line_tables(doc,table_style.get('outer_rule_points'),table_style.get('header_rule_points'))
        if n_tables:
            report['changes'].append('数据表统一为三线表 %d 张' % n_tables)
        n_captions = normalize_captions(doc.element)
        if n_captions:
            report['changes'].append('规范图表题注 %d 条' % n_captions)
        n_numbers = renumber_captions(doc.element)
        if n_numbers:
            report['changes'].append('图表题注改为按章编号 %d 条' % n_numbers)
        report['table_normalization'] = {'tables': n_tables, 'captions': n_captions,
                                         'renumbered': n_numbers}
    except Exception as exc:
        report['warnings'].append('表格三线化失败：%s' % str(exc)[:150])
    toc = _find_toc_paragraph(doc)
    entries = _collect_toc_entries(doc) if toc is not None else []
    # A rebuilt directory without page numbers is worse than the one already in
    # the file: it loses navigation and duplicates the original block. Only
    # rewrite it when the rendered page numbers are actually known.
    pages = None
    if toc is not None and harden and entries and resolve_pages:
        from docx.shared import Pt
        try:
            pages = _resolve_pages(src_path, entries, frontmatter_pages)
        except Exception as exc:
            report['warnings'].append('目录页码反查失败：%s' % str(exc)[:120])
            pages = None
        if pages is None or any(p is None for p in pages):
            report['warnings'].append('未能完整反查目录页码，保留原有目录，页码由 Word 更新域确定')
            pages = None
    if toc is not None and harden and entries and pages:
        from docx.shared import Pt
        block = _toc_block(doc, toc)
        anchor = block[0]._p
        parent = anchor.getparent()
        position = list(parent).index(anchor)
        block_elements = [p._p for p in block]
        for para in block:
            parent.remove(para._p)
        for i, entry in enumerate(entries):
            para = doc.add_paragraph()
            style_name = 'toc %d' % entry['level']
            try:
                para.style = doc.styles[style_name]
            except KeyError:
                para.paragraph_format.left_indent = Pt((entry['level'] - 1) * 12)
            para.paragraph_format.tab_stops.add_tab_stop(Pt(420), 2)
            label = entry['text'] + '\t' + (str(pages[i]) if i < len(pages) and pages[i] else '')
            para.add_run(label)
            parent.insert(position + i, para._p)
            for run in para._p.iter(w('r')):
                _set_run_font(run, '宋体', latin, 12)
        report['changes'].append('目录改为静态条目 %d 条' % len(entries))
    # 2. Re-save through python-docx again so the final bytes are canonical.
    buffer = io.BytesIO()
    doc.save(buffer)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_bytes(buffer.getvalue())
    after = check_docx(dst_path)
    report['checks_after'] = after
    report['residual_fail'] = after['fail']
    return report
