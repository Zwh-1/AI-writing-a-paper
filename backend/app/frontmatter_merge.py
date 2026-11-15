"""Prepend complete DOCX stories with isolated styles, lists and relationships."""
import copy
import hashlib
import io
import posixpath
import re
import zipfile
from urllib.parse import unquote

from lxml import etree as E
from .ooxml_preserve import NS, W, parse

R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'
A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
STYLE_REFS = {'pStyle', 'rStyle', 'tblStyle', 'basedOn', 'next', 'link', 'styleLink', 'numStyleLink'}


def xml(root):
    return E.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True)


def rel_target(part, target):
    target = unquote(target)
    return target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join(posixpath.dirname(part), target))


def rel_part(part):
    return posixpath.join(posixpath.dirname(part), '_rels', posixpath.basename(part) + '.rels')


def prepend(generated, originals):
    if not originals:
        return generated, {'documents': [], 'section_count': 0}
    with zipfile.ZipFile(io.BytesIO(generated)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    root = parse(parts['word/document.xml'])
    body = root.find('w:body', NS)
    styles = parse(parts['word/styles.xml'])
    rels = parse(parts['word/_rels/document.xml.rels'])
    content_types = parse(parts['[Content_Types].xml'])
    numbers = parse(parts['word/numbering.xml']) if 'word/numbering.xml' in parts else E.Element('{' + W + '}numbering', nsmap={'w': W})
    reports = []
    prefix_blocks = []
    prefix_sections = 0
    drawing_id = max([int(x.get('id')) for x in root.iter() if isinstance(x.tag, str) and E.QName(x).localname == 'docPr' and x.get('id', '').isdigit()] + [0]) + 1

    def add_type(part, content_type):
        if not any(x.get('PartName') == '/' + part for x in content_types):
            E.SubElement(content_types, '{' + CT + '}Override', PartName='/' + part, ContentType=content_type)

    def add_relation(kind, target):
        existing = next((x for x in rels if x.get('Type') == R + '/' + kind and x.get('Target') == target), None)
        if existing is not None:
            return existing.get('Id')
        identifier = 'rIdFrontmatter' + str(len(rels) + 1)
        while any(x.get('Id') == identifier for x in rels):
            identifier += 'x'
        E.SubElement(rels, '{' + REL + '}Relationship', Id=identifier, Type=R + '/' + kind, Target=target)
        return identifier

    def isolate_first_section(document):
        sections = document.findall('.//w:sectPr', NS)
        if not sections:
            raise ValueError('封面或声明缺少分节信息')
        section = sections[0]
        # A missing reference means inheritance in a combined document. Make
        # the original first section's empty stories explicit at each boundary.
        references = []
        for story in ('header', 'footer'):
            existing = list(section.findall('w:' + story + 'Reference', NS))
            part = 'word/frontmatter-empty-' + story + '.xml'
            parts[part] = xml(E.Element('{' + W + '}' + ('hdr' if story == 'header' else 'ftr'), nsmap={'w': W}))
            add_type(part, 'application/vnd.openxmlformats-officedocument.wordprocessingml.' + story + '+xml')
            identifier = add_relation(story, posixpath.basename(part))
            for variant in ('default', 'even', 'first'):
                if not any(x.get('{' + W + '}type') == variant for x in existing):
                    item = E.Element('{' + W + '}' + story + 'Reference', {'{' + W + '}type': variant, '{' + R + '}id': identifier})
                    existing.append(item)
            references.extend(existing)
        for item in references:
            if item.getparent() is section:section.remove(item)
        for index, item in enumerate(references):section.insert(index, item)
        kind = section.find('w:type', NS)
        if kind is None:
            kind = E.Element('{' + W + '}type')
            index = len(references) + len(section.findall('w:footnotePr', NS)) + len(section.findall('w:endnotePr', NS))
            section.insert(index, kind)
        kind.set('{' + W + '}val', 'nextPage')
        page_number = section.find('w:pgNumType', NS)
        if page_number is None:
            page_number = E.Element('{' + W + '}pgNumType')
            after = {'headerReference', 'footerReference', 'footnotePr', 'endnotePr', 'type', 'pgSz', 'pgMar', 'paperSrc', 'pgBorders', 'lnNumType'}
            index = next((i for i, x in enumerate(section) if E.QName(x).localname not in after), len(section))
            section.insert(index, page_number)
        if page_number.get('{' + W + '}start') is None:page_number.set('{' + W + '}start', '1')

    isolate_first_section(root)
    for label, data in originals:
        stamp = hashlib.sha256(data).hexdigest()[:12]
        namespace = 'frontmatter-' + label + '-' + stamp + '/'
        token = 'fm_' + label + '_' + stamp + '_'
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            source = {name: archive.read(name) for name in archive.namelist()}
        document = parse(source['word/document.xml'])
        incoming_body = document.find('w:body', NS)
        incoming_styles = parse(source['word/styles.xml'])
        incoming_rels = parse(source['word/_rels/document.xml.rels'])
        style_map = {s.get('{' + W + '}styleId'): token + s.get('{' + W + '}styleId') for s in incoming_styles.findall('w:style', NS)}
        default_style = next((s.get('{' + W + '}styleId') for s in incoming_styles.findall('w:style', NS)
                              if s.get('{' + W + '}type') == 'paragraph' and s.get('{' + W + '}default') in ('1', 'true')), 'Normal')
        num_map, abstract_map = {}, {}
        if 'word/numbering.xml' in source:
            incoming_numbers = parse(source['word/numbering.xml'])
            next_num = max([int(x.get('{' + W + '}numId')) for x in numbers.findall('w:num', NS)] + [0]) + 1
            next_abs = max([int(x.get('{' + W + '}abstractNumId')) for x in numbers.findall('w:abstractNum', NS)] + [-1]) + 1
            num_map = {x.get('{' + W + '}numId'): str(next_num + i) for i, x in enumerate(incoming_numbers.findall('w:num', NS))}
            abstract_map = {x.get('{' + W + '}abstractNumId'): str(next_abs + i) for i, x in enumerate(incoming_numbers.findall('w:abstractNum', NS))}
        note_maps = {}
        for story in ('footnotes', 'endnotes', 'comments'):
            part = 'word/' + story + '.xml'
            if part not in source:
                continue
            dest = parse(parts[part]) if part in parts else E.Element('{' + W + '}' + story, nsmap={'w': W})
            next_id = max([int(x.get('{' + W + '}id')) for x in dest] + [0]) + 1
            note_maps[story] = {x.get('{' + W + '}id'): str(next_id + i) for i, x in enumerate(parse(source[part])) if int(x.get('{' + W + '}id')) > 0 or story == 'comments'}
        bookmarks = {x.get('{' + W + '}name'): token + x.get('{' + W + '}name') for x in document.findall('.//w:bookmarkStart', NS) if x.get('{' + W + '}name')}
        bookmark_offset = max([int(x.get('{' + W + '}id')) for tree in [root, *prefix_blocks] for x in tree.findall('.//w:bookmarkStart', NS)] + [0]) + 1
        theme = parse(source['word/theme/theme1.xml']) if 'word/theme/theme1.xml' in source else None
        colors, fonts = {}, {}
        if theme is not None:
            for item in theme.findall('.//{' + A + '}clrScheme/*'):
                if len(item):colors[E.QName(item).localname] = item[0].get('lastClr') or item[0].get('val')
            for family in ('major', 'minor'):
                for script in ('latin', 'ea', 'cs'):
                    node = theme.find('.//{' + A + '}' + family + 'Font/{' + A + '}' + script)
                    if node is not None:fonts[family + ':' + script] = node.get('typeface')

        def remap(tree):
            nonlocal drawing_id
            for node in list(tree.iter()):
                if not isinstance(node.tag, str):
                    continue
                name = E.QName(node).localname
                if node.tag.startswith('{' + W + '}'):
                    if name == 'rFonts':
                        for attribute, target, script in [('asciiTheme', 'ascii', 'latin'), ('hAnsiTheme', 'hAnsi', 'latin'), ('eastAsiaTheme', 'eastAsia', 'ea'), ('cstheme', 'cs', 'cs')]:
                            value = node.attrib.pop('{' + W + '}' + attribute, None)
                            if value:
                                font = fonts.get(('major' if value.startswith('major') else 'minor') + ':' + script)
                                if font:node.set('{' + W + '}' + target, font)
                    if name == 'color':
                        value = node.attrib.pop('{' + W + '}themeColor', None)
                        value = {'text1': 'dk1', 'text2': 'dk2', 'background1': 'lt1', 'background2': 'lt2'}.get(value, value)
                        if value in colors:node.set('{' + W + '}val', colors[value])
                    value = node.get('{' + W + '}val')
                    if name in STYLE_REFS and value in style_map:
                        node.set('{' + W + '}val', style_map[value])
                    elif name == 'numId' and value != '0' and value in num_map:
                        node.set('{' + W + '}val', num_map[value])
                    elif name == 'abstractNumId' and value in abstract_map:
                        node.set('{' + W + '}val', abstract_map[value])
                    elif name in ('footnoteReference', 'endnoteReference', 'commentReference', 'commentRangeStart', 'commentRangeEnd'):
                        story = 'footnotes' if name.startswith('footnote') else 'endnotes' if name.startswith('endnote') else 'comments'
                        value = node.get('{' + W + '}id')
                        node.set('{' + W + '}id', note_maps.get(story, {}).get(value, value))
                    elif name in ('bookmarkStart', 'bookmarkEnd'):
                        node.set('{' + W + '}id', str(bookmark_offset + int(node.get('{' + W + '}id'))))
                        if name == 'bookmarkStart':
                            value = node.get('{' + W + '}name')
                            if value in bookmarks:node.set('{' + W + '}name', bookmarks[value])
                    elif name == 'hyperlink' and node.get('{' + W + '}anchor') in bookmarks:
                        node.set('{' + W + '}anchor', bookmarks[node.get('{' + W + '}anchor')])
                    elif name == 'instrText' and node.text:
                        for old, new in bookmarks.items():
                            node.text = re.sub(r'(?<![\w])' + re.escape(old) + r'(?![\w])', new, node.text)
                    elif name == 'p' and node.find('w:pPr/w:pStyle', NS) is None:
                        props = node.find('w:pPr', NS)
                        if props is None:props = E.Element('{' + W + '}pPr');node.insert(0, props)
                        E.SubElement(props, '{' + W + '}pStyle', {'{' + W + '}val': style_map.get(default_style, default_style)})
                if name == 'docPr' and node.get('id'):
                    node.set('id', str(drawing_id));drawing_id += 1

        def relationships(part, raw, promoted=False):
            tree = parse(raw)
            mapping = {}
            for item in tree:
                old = item.get('Id')
                if promoted:
                    item.set('Id', token + old);mapping[old] = token + old
                if item.get('TargetMode') != 'External':
                    item.set('Target', '/' + namespace + rel_target(part, item.get('Target', '')))
            return tree, mapping

        remap(document)
        # Freeze source docDefaults into its default paragraph style rather
        # than letting the generated body's Normal style alter uploaded pages.
        for style in incoming_styles.findall('w:style', NS):
            identifier = style.get('{' + W + '}styleId')
            if identifier == default_style:
                for kind in ('pPr', 'rPr'):
                    defaults = incoming_styles.find('w:docDefaults/w:' + kind + 'Default/w:' + kind, NS)
                    if defaults is not None:
                        props = style.find('w:' + kind, NS)
                        if props is None:props = E.SubElement(style, '{' + W + '}' + kind)
                        for child in defaults:
                            if props.find(child.tag) is None:props.append(copy.deepcopy(child))
                # An absent source spacing attribute means Word's zero/normal
                # default, not the destination's docDefaults (often 10pt after).
                props = style.find('w:pPr', NS)
                if props is None:props = E.SubElement(style, '{' + W + '}pPr')
                spacing = props.find('w:spacing', NS)
                if spacing is None:spacing = E.SubElement(props, '{' + W + '}spacing')
                for key, value in [('before', '0'), ('after', '0'), ('line', '240'), ('lineRule', 'auto')]:
                    if spacing.get('{' + W + '}' + key) is None:spacing.set('{' + W + '}' + key, value)
            style.set('{' + W + '}styleId', style_map[identifier])
            style.attrib.pop('{' + W + '}default', None)
            name = style.find('w:name', NS)
            if name is not None:name.set('{' + W + '}val', token + name.get('{' + W + '}val', identifier))
            remap(style);styles.append(style)
        if num_map:
            for item in incoming_numbers:
                if item.tag == '{' + W + '}num':item.set('{' + W + '}numId', num_map[item.get('{' + W + '}numId')])
                elif item.tag == '{' + W + '}abstractNum':item.set('{' + W + '}abstractNumId', abstract_map[item.get('{' + W + '}abstractNumId')])
                else:continue
                remap(item);numbers.append(item)
        special = {'word/document.xml', 'word/styles.xml', 'word/numbering.xml', 'word/footnotes.xml', 'word/endnotes.xml', 'word/comments.xml'}
        excluded = special | {rel_part(x) for x in special} | {'[Content_Types].xml', '_rels/.rels'}
        for part, raw in source.items():
            if part in excluded or part.startswith('docProps/'):
                continue
            if part.endswith('.rels'):
                owner = posixpath.join(posixpath.dirname(posixpath.dirname(part)), posixpath.basename(part)[:-5])
                raw = xml(relationships(owner, raw)[0])
            elif part.endswith('.xml'):
                tree = parse(raw);remap(tree);raw = xml(tree)
            parts[namespace + part] = raw
        for story, mapping in note_maps.items():
            part = 'word/' + story + '.xml'
            dest = parse(parts[part]) if part in parts else E.Element('{' + W + '}' + story, nsmap={'w': W})
            ids = {x.get('{' + W + '}id') for x in dest}
            relationship_map = {}
            if rel_part(part) in source:
                newrels, relationship_map = relationships(part, source[rel_part(part)], True)
                target_rels = parse(parts[rel_part(part)]) if rel_part(part) in parts else E.Element('{' + REL + '}Relationships')
                target_rels.extend(newrels);parts[rel_part(part)] = xml(target_rels)
            for item in parse(source[part]):
                old = item.get('{' + W + '}id')
                if old not in mapping and old in ids:continue
                item.set('{' + W + '}id', mapping.get(old, old));remap(item)
                for n in item.iter():
                    for key, value in list(n.attrib.items()):
                        if key.startswith('{' + R + '}') and value in relationship_map:n.set(key, relationship_map[value])
                dest.append(item)
            parts[part] = xml(dest)
            add_relation(story, posixpath.basename(part))
            add_type(part, 'application/vnd.openxmlformats-officedocument.wordprocessingml.' + story + '+xml')
        skipped_kinds = {'styles', 'numbering', 'footnotes', 'endnotes', 'comments', 'settings', 'webSettings', 'fontTable', 'theme'}
        rid_map = {}
        for item in incoming_rels:
            if item.get('Type', '').rsplit('/', 1)[-1] in skipped_kinds:continue
            old = item.get('Id');item.set('Id', token + old);rid_map[old] = token + old
            if item.get('TargetMode') != 'External':item.set('Target', '/' + namespace + rel_target('word/document.xml', item.get('Target', '')))
            rels.append(item)
        for node in document.iter():
            for key, value in list(node.attrib.items()):
                if key.startswith('{' + R + '}') and value in rid_map:node.set(key, rid_map[value])
        isolate_first_section(document)
        sections = len(document.findall('.//w:sectPr', NS))
        prefix_sections += sections
        final_section = incoming_body.find('w:sectPr', NS)
        incoming_body.remove(final_section)
        blocks = list(incoming_body)
        if blocks and blocks[-1].tag == '{' + W + '}p' and blocks[-1].find('w:pPr/w:sectPr', NS) is None:
            boundary = blocks[-1]
            props = boundary.find('w:pPr', NS)
            if props is None:props = E.Element('{' + W + '}pPr');boundary.insert(0, props)
        else:
            boundary = E.Element('{' + W + '}p');blocks.append(boundary)
            props = E.SubElement(boundary, '{' + W + '}pPr')
            # A table must have a following paragraph to carry its section end.
            E.SubElement(props, '{' + W + '}spacing', {'{' + W + '}before': '0', '{' + W + '}after': '0', '{' + W + '}line': '20', '{' + W + '}lineRule': 'exact'})
            run_props = E.SubElement(props, '{' + W + '}rPr')
            E.SubElement(run_props, '{' + W + '}sz', {'{' + W + '}val': '2'})
        props.append(final_section)
        prefix_blocks.extend(blocks)
        for item in parse(source['[Content_Types].xml']):
            if E.QName(item).localname == 'Override':
                part = item.get('PartName', '').lstrip('/')
                if namespace + part in parts:add_type(namespace + part, item.get('ContentType'))
            elif not any(x.get('Extension') == item.get('Extension') for x in content_types):content_types.append(item)
        reports.append({'kind': label, 'sha256': hashlib.sha256(data).hexdigest(), 'sections': sections})
    for index, block in enumerate(prefix_blocks):body.insert(index, block)
    parts['word/document.xml'] = xml(root)
    parts['word/styles.xml'] = xml(styles)
    if len(numbers):
        parts['word/numbering.xml'] = xml(numbers)
        add_relation('numbering', 'numbering.xml')
        add_type('word/numbering.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml')
    parts['word/_rels/document.xml.rels'] = xml(rels)
    parts['[Content_Types].xml'] = xml(content_types)
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():archive.writestr(name, data)
    return output.getvalue(), {'documents': reports, 'section_count': prefix_sections, 'visual_acceptance': 'pending'}
