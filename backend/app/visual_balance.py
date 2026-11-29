# -*- coding: utf-8 -*-
"""Deterministic figure/table balance and table-style checks for thesis docx.

Two entry points:

``check_docx(path)``      - inspect a produced docx (no database access).
``enforce_three_line_tables(doc)`` - normalise every body table in a
                            python-docx Document to the three-line book style.

The old pipeline let writers express architecture / flow / composition
content as tables, defaulted every table to a full grid, and never checked
the figure-to-table ratio. These checks turn that into a visible, testable
delivery gate instead of a silent defect.
"""
import re
import zipfile
from collections import Counter

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def w(tag):
    return '{%s}%s' % (W, tag)


# A caption that reads like an audit note rather than a noun phrase.
_CAPTION_AUDIT = re.compile(
    r'已声明|未提供|待补|待核实|设计与执行状态|执行状态与设计|'
    r'本范围|已读|未解析|证据ID|文件路径|TODO|TBD', re.I)
_MIN_FIGURES_PER_CHAPTER = 1
# Host visual policy quantities apply to these chapters only.
_CHAPTER_MINIMUM = {3:2,4:3,5:3,6:2}
_MAX_TABLE_PER_FIGURE = None


def _text(node):
    return ''.join(t.text or '' for t in node.iter(w('t')))


def _style(node):
    pr = node.find(w('pPr'))
    if pr is None:
        return ''
    s = pr.find(w('pStyle'))
    return s.get(w('val')) if s is not None else ''


def _caption_kind(text):
    text = text.strip()
    # A long paragraph that merely starts with a figure/table number is prose,
    # not a caption; captions are short noun phrases.
    if len(text) > 40:
        return None, None, text
    m = re.match(r'^图\s*(\d+)\s*[-－—.]\s*(\d+)', text)
    if m:
        return 'figure', int(m.group(1)), text
    m = re.match(r'^表\s*(\d+)\s*[-－—.]\s*(\d+)', text)
    if m:
        return 'table', int(m.group(1)), text
    # Continuous numbering without a chapter prefix.
    if re.match(r'^图\s*\d+', text):
        return 'figure', None, text
    if re.match(r'^表\s*\d+', text):
        return 'table', None, text
    return None, None, text


def _three_line(tbl, style_borders):
    """Return 'pass' / 'fail' / 'unknown' for a table's border layout."""
    pr = tbl.find(w('tblPr'))
    borders = None
    if pr is not None:
        borders = pr.find(w('tblBorders'))
    if borders is None and style_borders is not None:
        borders = style_borders
    if borders is None:
        return 'unknown'
    edges = {}
    for child in borders:
        name = child.tag.split('}')[-1]
        edges[name] = child.get(w('val')) or child.get('val')
    solid = [k for k in ('left', 'right', 'insideH', 'insideV')
             if edges.get(k) not in (None, 'nil', 'none', '0')]
    top = edges.get('top') not in (None, 'nil', 'none', '0')
    bottom = edges.get('bottom') not in (None, 'nil', 'none', '0')
    # Cell-level borders override the table-level style in Word.
    for tcpr in tbl.iter(w('tcPr')):
        cb = tcpr.find(w('tcBorders'))
        if cb is None:
            continue
        for child in cb:
            name = child.tag.split('}')[-1]
            val = child.get(w('val'))
            if name in ('left', 'right', 'insideH', 'insideV') and val not in (None, 'nil', 'none', '0'):
                solid.append(name + '@cell')
    if solid:
        return 'fail'
    return 'pass' if top and bottom else 'unknown'


def _table_rows_signature(tbl):
    rows = []
    for tr in tbl.findall(w('tr')):
        rows.append(tuple(_text(tc).strip() for tc in tr.findall(w('tc'))))
    return tuple(rows)


def check_docx(path, fmt=None):
    """Return a check report about figures, tables and table presentation."""
    from lxml import etree as E
    with zipfile.ZipFile(str(path)) as z:
        root = E.fromstring(z.read('word/document.xml'))
        style_borders = {}
        chapter_style_ids={'Heading1','PaperChapterHeading'}
        if 'word/styles.xml' in z.namelist():
            styles = E.fromstring(z.read('word/styles.xml'))
            for style in styles.iter(w('style')):
                name=style.find(w('name'))
                if (style.get(w('type'))=='paragraph' and name is not None
                        and name.get(w('val'),'').lower().replace(' ','') in ('heading1','paperchapterheading')):
                    chapter_style_ids.add(style.get(w('styleId')))
                if style.get(w('type')) != 'table':
                    continue
                pr = style.find(w('tblPr'))
                bd = pr.find(w('tblBorders')) if pr is not None else None
                if bd is not None:
                    style_borders[style.get(w('styleId'))] = bd
        media = [n for n in z.namelist() if n.startswith('word/media/')]
    body = root.find(w('body'))
    kids = list(body)
    checks = []

    def add(key, state, detail):
        checks.append({'key': key, 'result': state, 'detail': detail})

    # Locate body chapter headings (skip TOC lines, which end in a page number).
    chapters = []
    for i, node in enumerate(kids):
        if node.tag != w('p'):
            continue
        t = _text(node).strip()
        if re.match(r'^第[一二三四五六七八九十]+章\s', t) and not re.search(r'\d\s*$', t):
            chapters.append((i, t))
        elif re.match(r'^\d+\s+\S', t) and len(t)<30 and not re.search(r'\d+\s*$',t):
            chapters.append((i,t))
        elif (_style(node) in chapter_style_ids or _style(node).lower().replace(' ','') in ('heading1','paperchapterheading')) and t not in ('参考文献','附录','致谢','摘要','Abstract'):
            chapters.append((i,t))
    body_start = chapters[0][0] if chapters else 0

    # Figures are drawings followed by a figure caption; cover/signature
    # images have no caption and are deliberately excluded.
    figures = []
    captions = []
    for i, node in enumerate(kids):
        if node.tag != w('p'):
            continue
        k, ch, text = _caption_kind(_text(node))
        if k:
            captions.append((i, k, ch, text))
        if i >= body_start and list(node.iter(w('drawing'))):
            following = [_text(kids[j]).strip() for j in range(i + 1, min(i + 3, len(kids)))]
            if any(_caption_kind(t)[0] == 'figure' for t in following):
                figures.append(i)
    # Tables are those preceded by a table caption.
    tables = []
    for ti, node in enumerate(kids):
        if node.tag != w('tbl'):
            continue
        previous = [_text(kids[j]).strip() for j in range(max(0, ti - 2), ti)]
        if any(_caption_kind(t)[0] == 'table' for t in previous):
            tables.append(ti)

    stats = {
        'body_chapters': len(chapters),
        'body_figures': len(figures),
        'body_tables': len(tables),
        'captions': len(captions),
        'media_parts': len(media),
        'svg_parts': [n for n in media if n.lower().endswith('.svg')],
        'chapter_range': ([c[1][:16] for c in chapters][:12]),
    }

    ratio = len(tables) / len(figures) if figures else float('inf')
    stats['table_per_figure'] = round(ratio, 2) if figures else None

    def chapter_number(at, title):
        match=re.match(r'^(?:第([一二三四五六七八九十]+)章|(\d+)\s)',title)
        if match:
            if match[2]:return int(match[2])
            return {'一':1,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9,'十':10}.get(match[1],at+1)
        return at+1
    per_chapter={chapter_number(at,title):sum(pos<=f<(chapters[at+1][0] if at+1<len(chapters) else len(kids)) for f in figures)
                 for at,(pos,title) in enumerate(chapters)}
    required=sum(_CHAPTER_MINIMUM.get(ch,0) for ch in per_chapter)
    stats['chapter_figures']=per_chapter
    add('figure_count', 'pass' if len(figures)>=max(1,required) else 'fail',
        '正文图%d张；宿主策略第三、六章各至少2张，第四、五章各至少3张，不扩大到其他章' % len(figures))
    add('figure_table_ratio','pass','正文表%d张 / 图%d张；按论证需要配置，不设张数或比例上限' % (len(tables),len(figures)))
    missing=[ch for ch,count in per_chapter.items() if count<_CHAPTER_MINIMUM.get(ch,0)]
    add('figure_per_chapter','pass' if not missing else 'fail',
        '未满足宿主配图数量的章节：'+('、'.join('第%d章'%ch for ch in missing) if missing else '无'))

    # Three-line table check.
    bad_tables = []
    for ti in tables:
        tbl = kids[ti]
        pr = tbl.find(w('tblPr'))
        sid = ''
        if pr is not None:
            st = pr.find(w('tblStyle'))
            sid = st.get(w('val')) if st is not None else ''
        state = _three_line(tbl, style_borders.get(sid))
        if state != 'pass':
            bad_tables.append((ti, state, sid))
    add('three_line_tables', 'pass' if not bad_tables else 'fail',
        '非三线表 %d / %d，样式：%s' % (len(bad_tables), len(tables),
        '、'.join(sorted({x[2] for x in bad_tables if x[2]})) or '无'))

    # Caption phrasing.
    bad_captions = [(i, text) for i, k, ch, text in captions
                    if _CAPTION_AUDIT.search(text) or len(text.strip()) > 34]
    add('caption_phrase', 'pass' if not bad_captions else 'fail',
        '过程式/审计式或过长题注 %d 条：%s' % (len(bad_captions),
        '；'.join(t[:26] for _, t in bad_captions[:4]) or '无'))

    # Captions must read as Chinese noun phrases. Identifiers such as
    # 「sbt_records表关键字段设计」 expose the code schema and belong in the text,
    # not in the caption.
    identifier_captions = [(i, text) for i, k, ch, text in captions
                           if re.search(r'[A-Za-z][A-Za-z0-9_]{3,}', text)]
    add('caption_identifier', 'pass' if not identifier_captions else 'fail',
        '题注含英文表名/标识符 %d 条：%s' % (len(identifier_captions),
        '；'.join(t[:26] for _, t in identifier_captions[:4]) or '无'))

    # Cross-chapter duplicate tables.
    signatures = {}
    duplicates = []
    for ti in tables:
        sig = _table_rows_signature(kids[ti])
        if not sig or len(sig) < 2:
            continue
        if sig in signatures:
            duplicates.append((signatures[sig], ti))
        else:
            signatures[sig] = ti
    add('duplicate_tables', 'pass' if not duplicates else 'fail',
        '内容完全相同的数据表 %d 对（body 索引 %s）' % (len(duplicates),
        '、'.join('%d/%d' % pair for pair in duplicates[:4]) or '无'))

    # SVG-only figures are not portable across Word/WPS/LibreOffice.
    add('raster_figure_available', 'pass' if media and len(media) > len(stats['svg_parts']) else 'fail',
        '媒体部件 %d 个，其中 SVG %d 个；正文图必须有 PNG/JPEG 位图' % (len(media), len(stats['svg_parts'])))

    return {
        'checks': checks,
        'pass': sum(c['result'] == 'pass' for c in checks),
        'fail': sum(c['result'] != 'pass' for c in checks),
        'stats': stats,
    }


def node_balance_findings(rows, snapshots):
    """Checks over the figure/table inventory of a *written* manuscript.

    These run before export: a manuscript with no diagrams cannot be repaired
    by the exporter, so the gate belongs at review / strict-export time.
    Returns finding dicts compatible with figure_standards.evaluate().
    """
    from collections import Counter
    from . import documents
    findings = []

    def add(code, message, severity='warning'):
        # reviews.run() consumes every figure_standards item and indexes
        # section_id / node_id directly, so balance findings must carry the
        # same shape as the per-node findings.
        findings.append({'code': code, 'message': message, 'result': 'fail',
                         'severity': severity, 'method': 'deterministic',
                         'section_id': '', 'node_id': '', 'label': ''})

    figures = [r for r in rows if r['kind'] == 'figure']
    tables = [r for r in rows if r['kind'] == 'table']
    ratio = len(tables) / len(figures) if figures else float('inf')
    if not figures:
        add('VISUAL_BALANCE_RATIO', '全文没有插图，全部内容以表格或文字表达；第三至第六章每章至少两张图', 'blocker')


    fig_by_ch = Counter(r['chapter'] for r in figures if r['chapter'])
    tab_by_ch = Counter(r['chapter'] for r in tables if r['chapter'])
    # A thesis that draws every chapter with one fixed diagram kind is the
    # exact defect the demand-driven planner was built to remove.
    diagram_kinds = {r.get('diagram_type') for r in figures
                     if r.get('diagram_type') not in (None, '', 'unknown')}
    if len(figures) >= 3 and len(diagram_kinds) < 3:
        add('FIGURE_KIND_DIVERSITY',
            '全文 %d 张图只用了 %d 种图种（%s）；应按各节论证目的从用例、流程、时序、数据流、架构、模块、类、合约交互、电路、ER 与结构图中选用，不按章节号固定分配'
            % (len(figures), len(diagram_kinds), '、'.join(sorted(diagram_kinds)) or '未标注'))
    body_kinds = {'introduction', 'literature', 'requirements', 'system_design',
                  'implementation', 'results', 'conclusion'}
    n_body = sum(1 for item in snapshots if item.get('section', {}).get('kind') in body_kinds)
    covered = set(fig_by_ch) | set(tab_by_ch)
    if n_body and len(covered) < n_body:
        add('FIGURE_PER_CHAPTER',
            '%d 个正文章节中仅 %d 章出现图表，其余章节完全没有插图' % (n_body, len(covered)))
    for item in snapshots:
        section=item.get('section',{});kind=section.get('kind')
        minimum={'requirements':2,'system_design':3,'implementation':3,'results':2}.get(kind,0)
        count=sum(n.get('type')=='figure' for n in item.get('document',{}).get('content',[]))
        if minimum and count<minimum:
            add('HOST_VISUAL_QUANTITY', '%s有%d张图，宿主图表策略要求至少%d张；缺少真实依据时保留缺口，禁止凑图' % (section.get('title',kind),count,minimum))
    for ch in sorted(set(tab_by_ch) - set(fig_by_ch)):
        add('FIGURE_PER_CHAPTER', '第%d章只有表格、没有插图' % ch)

    for r in rows:
        cap = (r.get('caption') or '').strip()
        if _CAPTION_AUDIT.search(cap) or len(cap) > 34:
            add('CAPTION_PHRASE', '%s 题注含过程式/审计式表述或过长：%s'
                % (r.get('label', ''), cap[:30]))

    signatures = {}
    for item in snapshots:
        for node in documents.nodes(item.get('document', {})):
            if node.get('type') != 'table':
                continue
            attrs = node.get('attrs', {})
            if attrs.get('tableStyle') == 'grid':
                add('TABLE_THREE_LINE', '表格「%s」使用全网格线，须改为三线表'
                    % (attrs.get('caption') or '无题注')[:28])
            signature = documents.plain(node).strip()
            if len(signature) < 20:
                continue
            label = (attrs.get('caption') or '无题注')[:28]
            previous = signatures.get(signature)
            if previous and previous != label:
                add('DUPLICATE_TABLE', '跨章节重复表：「%s」与「%s」内容完全相同' % (previous, label))
            else:
                signatures[signature] = label
    return findings


_CAPTION_REWRITES = [
    (re.compile(r'已声明'), ''),
    (re.compile(r'未提供'), ''),
    (re.compile(r'设计与执行状态'), '测试用例与判定'),
    (re.compile(r'待补[^，。；\s]*'), ''),
]


def renumber_captions(root):
    """Renumber figure/table captions per chapter, as the school template does.

    Exports defaulted to continuous numbering, so a thesis whose template wants
    「图4.1」「表4.1」 shipped with 「图 1」「表 3」. Chapter numbers are read from
    the already-literal headings, and each chapter restarts its own counters.
    """
    chapter = 0
    counters = {'figure': 0, 'table': 0}
    changed = 0
    for para in root.iter(w('p')):
        text = _text(para)
        # A literal chapter heading is the only short paragraph that starts with
        # a bare chapter number; subsection headings carry a dot after the digit.
        heading = re.match(r'^\s*(\d+)\s+\S', text)
        if heading and len(text) <= 40:
            chapter = int(heading.group(1))
            counters = {'figure': 0, 'table': 0}
            continue
        kind, _chapter, _ = _caption_kind(text)
        if not kind or not chapter:
            continue
        match = re.match(r'^\s*(图|表)\s*\d+(?:\s*[-－—.]\s*\d+)?\s*(.*)$', text)
        if not match:
            continue
        counters[kind] += 1
        title = match.group(2).strip()
        new = '%s%d.%d%s' % (match.group(1), chapter, counters[kind], (' ' + title) if title else '')
        if new == text.strip():
            continue
        nodes = [t for t in para.iter(w('t'))]
        if not nodes:
            continue
        nodes[0].text = new
        for extra in nodes[1:]:
            extra.text = ''
        changed += 1
    return changed


def normalize_captions(root):
    """Remove process/audit wording from short figure and table captions.

    Only short caption paragraphs are touched; prose that happens to start
    with a number is left alone. Returns the number of captions changed.
    """
    changed = 0
    for para in root.iter(w('p')):
        kind, chapter, original = _caption_kind(_text(para))
        if not kind:
            continue
        text = original
        for pattern, replacement in _CAPTION_REWRITES:
            text = pattern.sub(replacement, text)
        text = re.sub(r'\s{2,}', ' ', text).strip()
        if text == original:
            continue
        nodes = [t for t in para.iter(w('t'))]
        if not nodes:
            continue
        # Captions are short and normally live in a single text node; when
        # split across runs, put the clean text in the first and clear the rest.
        nodes[0].text = text
        for extra in nodes[1:]:
            extra.text = ''
        changed += 1
    return changed


def enforce_three_line_tables(doc, outer_rule_points=None, header_rule_points=None):
    """Normalise every body table (except the cover info table) to three lines.

    Returns the number of tables changed. Works directly on OOXML so it also
    repairs documents produced by WPS / other layout tools, not just exports
    from this application.
    """
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    body = doc.element.body
    kids = list(body)
    changed = 0

    def caption_near(index, kind):
        for j in range(max(0, index - 2), index):
            if kids[j].tag == qn('w:p'):
                text = ''.join(t.text or '' for t in kids[j].iter(qn('w:t'))).strip()
                if _caption_kind(text)[0] == kind:
                    return True
        return False

    for index, tbl in enumerate(kids):
        if tbl.tag != qn('w:tbl'):
            continue
        if not caption_near(index, 'table'):
            continue  # cover / declaration form, leave as designed
        pr = tbl.find(qn('w:tblPr'))
        if pr is None:
            pr = OxmlElement('w:tblPr')
            tbl.insert(0, pr)
        previous=pr.find(qn('w:tblBorders'))
        previous_top=previous.find(qn('w:top')) if previous is not None else None
        outer_size=round(float(outer_rule_points)*8) if outer_rule_points is not None else int(previous_top.get(qn('w:sz'),'12')) if previous_top is not None else 12
        first_cell=tbl.find(qn('w:tr')+'/'+qn('w:tc')+'/'+qn('w:tcPr')+'/'+qn('w:tcBorders')+'/'+qn('w:bottom'))
        header_size=round(float(header_rule_points)*8) if header_rule_points is not None else int(first_cell.get(qn('w:sz'),'6')) if first_cell is not None else 6
        for old in list(pr.findall(qn('w:tblBorders'))):
            pr.remove(old)
        borders = OxmlElement('w:tblBorders')

        def edge(name, val, size):
            e = OxmlElement('w:' + name)
            e.set(qn('w:val'), val)
            e.set(qn('w:sz'), str(size))
            e.set(qn('w:color'), 'auto')
            borders.append(e)

        for name in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
            edge(name, 'single' if name in ('top', 'bottom') else 'nil',
                 outer_size if name in ('top', 'bottom') else 0)
        pr.append(borders)
        # A grid style would reintroduce all borders from styles.xml.
        for old in list(pr.findall(qn('w:tblStyle'))):
            pr.remove(old)

        rows = tbl.findall(qn('w:tr'))
        for ri, tr in enumerate(rows):
            trpr = tr.find(qn('w:trPr'))
            if trpr is None:
                trpr = OxmlElement('w:trPr')
                tr.insert(0, trpr)
            if ri == 0 and not trpr.findall(qn('w:tblHeader')):
                h = OxmlElement('w:tblHeader')
                h.set(qn('w:val'), 'true')
                trpr.append(h)
            for tc in tr.findall(qn('w:tc')):
                tcpr = tc.find(qn('w:tcPr'))
                if tcpr is None:
                    tcpr = OxmlElement('w:tcPr')
                    tc.insert(0, tcpr)
                for old in list(tcpr.findall(qn('w:tcBorders'))):
                    tcpr.remove(old)
                cb = OxmlElement('w:tcBorders')

                def cedge(name, val, size):
                    e = OxmlElement('w:' + name)
                    e.set(qn('w:val'), val)
                    e.set(qn('w:sz'), str(size))
                    e.set(qn('w:color'), 'auto')
                    cb.append(e)

                for name in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
                    cedge(name, 'single' if ri == 0 and name == 'bottom' else 'nil',
                          header_size if ri == 0 and name == 'bottom' else 0)
                if ri == 0:
                    cb.find(qn('w:top')).set(qn('w:val'), 'single')
                    cb.find(qn('w:top')).set(qn('w:sz'), str(outer_size))
                if ri == len(rows) - 1:
                    cb.find(qn('w:bottom')).set(qn('w:val'), 'single')
                    cb.find(qn('w:bottom')).set(qn('w:sz'), str(outer_size))
                tcpr.append(cb)
        changed += 1
    return changed
