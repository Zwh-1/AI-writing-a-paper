"""Cover/declaration originals, frozen export policy and complete OPC composition."""
import hashlib
import io
import posixpath
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.shared import Inches, Pt
from PIL import Image

from test_workbench import client, project, section, save, manual_package
from app import db, exports, export_service, security
from app import paper_frontmatter as fm
from app.frontmatter_merge import prepend, rel_target
from app.ooxml_preserve import NS, parse


def docx(text, *, image=False, header=None, sections=False, font_size=15):
    doc = Document()
    doc.styles['Normal'].font.size = Pt(font_size)
    doc.add_paragraph(text)
    if header:
        doc.sections[0].header.paragraphs[0].text = header
        doc.sections[0].footer.paragraphs[0].text = header + '页脚'
    if image:
        stream = io.BytesIO(); Image.new('RGB', (30, 20), 'blue').save(stream, 'PNG'); stream.seek(0)
        doc.add_picture(stream, width=Inches(1))
        table = doc.add_table(rows=1, cols=1); table.cell(0, 0).text = text + '表格'
    if sections:
        new = doc.add_section(WD_SECTION.NEW_PAGE)
        new.page_width, new.page_height = Inches(11.7), Inches(8.3)
        doc.add_paragraph(text + '第二节')
    stream = io.BytesIO(); doc.save(stream)
    return stream.getvalue()


def upload(c, pid, kind, data=None):
    return c.post(f'/api/v1/projects/{pid}/frontmatter/{kind}', files={'file': (kind + '.docx', data or docx(kind))})


def paper(c):
    pid = project(c); manual_package(c, pid)
    sid = section(c, pid); assert save(c, sid, '正文内容单独保留。').status_code == 200
    return pid


def export_path(result):
    return exports.DATA / 'exports' / result['export_id'] / '论文.docx'


def assert_package_links(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = set(archive.namelist())
        for name in names:
            if not name.endswith('.rels'):continue
            owner = posixpath.join(posixpath.dirname(posixpath.dirname(name)), posixpath.basename(name)[:-5])
            for rel in parse(archive.read(name)):
                if rel.get('TargetMode') != 'External':
                    assert rel_target(owner, rel.get('Target')) in names, (name, rel.get('Target'))


def test_policy_defaults_strict_patch_and_project_scope(client):
    pid = project(client)
    base = f'/api/v1/projects/{pid}/frontmatter'
    assert client.get(base).json() == fm.DEFAULTS
    for body in ({'cover_enabled': 'false'}, {'cover_enabled': None}, {'cover': {'sha256': 'a' * 64}}):
        assert client.patch(base, json=body).status_code == 422
    assert client.patch(base, json={'cover_enabled': False}).json()['cover_enabled'] is False
    assert client.get('/api/v1/projects/missing/frontmatter').status_code == 404
    assert upload(client, 'missing', 'cover').status_code == 404
    assert upload(client, pid, 'invalid').status_code == 422


def test_uploaded_originals_are_unchanged_and_isolated(client):
    pid, other = project(client), project(client, '另一个项目')
    raw = docx('独立封面', image=True)
    response = upload(client, pid, 'cover', raw)
    assert response.status_code == 200, response.text
    item = response.json()['cover']
    assert item['sha256'] == hashlib.sha256(raw).hexdigest()
    assert security.safe_object(item['sha256']).read_bytes() == raw
    assert client.get(f'/api/v1/projects/{pid}/frontmatter/cover/download').content == raw
    assert client.get(f'/api/v1/projects/{other}/frontmatter/cover/download').status_code == 404
    assert client.get(f'/api/v1/projects/{other}/frontmatter').json()['cover'] is None
    assert upload(client, pid, 'declaration').json()['declaration_enabled'] is True
    removed = client.delete(f'/api/v1/projects/{pid}/frontmatter/declaration').json()
    assert removed['declaration'] is None and removed['declaration_enabled'] is False
    assert client.delete(f'/api/v1/projects/{pid}/frontmatter/cover').json()['cover_enabled'] is True


def test_invalid_uploads_do_not_replace_previous_original(client, monkeypatch):
    pid = project(client)
    original = upload(client, pid, 'cover').json()['cover']
    for name, raw in [('wrong.docx', b'not a zip'), ('wrong.pdf', docx('valid')), ('empty.docx', b'')]:
        response = client.post(f'/api/v1/projects/{pid}/frontmatter/cover', files={'file': (name, raw)})
        assert response.status_code == 422
    monkeypatch.setattr(fm, 'MAX_EXPANDED', 10)
    assert upload(client, pid, 'cover').status_code == 422
    assert fm.read(pid)['cover'] == original


@pytest.mark.parametrize('part,raw', [
    ('word/vbaProject.bin', b'macro'),
    ('word/_rels/document.xml.rels', b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rIdRemote" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="https://example.invalid/image.png" TargetMode="External"/></Relationships>'),
    ('word/document.xml', b'<!DOCTYPE x [<!ENTITY x "bad">]><x/>'),
])
def test_active_or_external_content_is_rejected(client, part, raw):
    pid = project(client)
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(docx('封面'))) as archive, zipfile.ZipFile(output, 'w') as target:
        for name in archive.namelist():target.writestr(name, raw if name == part else archive.read(name))
        if part not in archive.namelist():target.writestr(part, raw)
    assert upload(client, pid, 'cover', output.getvalue()).status_code == 422


def test_merger_keeps_sections_images_headers_tables_and_styles():
    raw, report = prepend(docx('正文', header='正文页眉', font_size=12), [
        ('cover', docx('学校封面', image=True, header='学校页眉', sections=True, font_size=20)),
        ('declaration', docx('学校声明', image=True, font_size=16)),
    ])
    assert_package_links(raw)
    merged = Document(io.BytesIO(raw))
    text = '\n'.join(p.text for p in merged.paragraphs)
    assert text.index('学校封面') < text.index('学校声明') < text.index('正文')
    assert len(merged.sections) == 4 and report['section_count'] == 3
    assert merged.sections[0].header.paragraphs[0].text == '学校页眉'
    assert merged.sections[-1].header.paragraphs[0].text == '正文页眉'
    assert merged.sections[-2].header.paragraphs == []
    assert len(merged.tables) == 2 and len(merged.inline_shapes) == 2
    assert merged.styles['Normal'].font.size.pt == 12
    assert next(p for p in merged.paragraphs if p.text == '学校封面').style.font.size.pt == 20
    assert next(p for p in merged.paragraphs if p.text == '学校声明').style.font.size.pt == 16
    assert merged.sections[1].page_width > merged.sections[1].page_height
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        identifiers = [x.get('id') for x in parse(archive.read('word/document.xml')).iter() if isinstance(x.tag, str) and x.tag.endswith('}docPr')]
        assert len(set(identifiers)) == len(identifiers)


def test_destination_default_spacing_does_not_change_uploaded_pages():
    raw = docx('封面', font_size=20)
    source = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive, zipfile.ZipFile(source, 'w') as target:
        for name in archive.namelist():
            data = archive.read(name)
            if name == 'word/styles.xml':
                tree = parse(data)
                defaults = tree.find('w:docDefaults/w:pPrDefault', NS)
                for item in list(defaults):defaults.remove(item)
                from lxml import etree
                data = etree.tostring(tree)
            target.writestr(name, data)
    merged, _ = prepend(docx('正文'), [('cover', source.getvalue())])
    doc = Document(io.BytesIO(merged))
    cover = next(p for p in doc.paragraphs if p.text == '封面')
    assert cover.style.paragraph_format.space_after.pt == 0
    assert cover.style.paragraph_format.space_before.pt == 0
    assert doc.styles['Normal'].paragraph_format.space_after is None


def test_export_orders_uploads_and_freezes_original_versions(client, monkeypatch):
    monkeypatch.setattr(exports, 'renderer', lambda: None)
    pid = paper(client)
    upload(client, pid, 'cover', docx('旧封面'))
    upload(client, pid, 'declaration', docx('独立声明'))
    prepared = export_service.prepare(pid, {})
    upload(client, pid, 'cover', docx('新封面'))
    client.patch(f'/api/v1/projects/{pid}/frontmatter', json={'declaration_enabled': False})
    result = exports.export_project(pid, {}, prepared=prepared)
    path = export_path(result)
    text = '\n'.join(p.text for p in Document(path).paragraphs)
    assert text.index('旧封面') < text.index('独立声明') < text.index('正文内容')
    assert '新封面' not in text and '稿件用途' not in text
    report = db.loads((path.parent / '检查报告.json').read_text('utf-8'))
    assert report['docx_property_checks']['fail'] == 0
    assert report['frontmatter']['policy']['declaration_enabled'] is True
    assert export_service.prepare(pid, {})['snapshot_id'] != prepared['snapshot_id']


def test_generated_cover_precedes_uploaded_declaration(client, monkeypatch):
    monkeypatch.setattr(exports, 'renderer', lambda: None)
    pid = paper(client); upload(client, pid, 'declaration', docx('原创性声明'))
    result = exports.export_project(pid, {'include_toc': False})
    text = '\n'.join(p.text for p in Document(export_path(result)).paragraphs)
    assert text.index('测试论文') < text.index('原创性声明') < text.index('正文内容')
    assert text.count('稿件用途') == 1


def test_switches_remove_frontmatter_without_initial_blank_page(client, monkeypatch):
    monkeypatch.setattr(exports, 'renderer', lambda: None)
    pid = paper(client); upload(client, pid, 'cover'); upload(client, pid, 'declaration')
    client.patch(f'/api/v1/projects/{pid}/frontmatter', json={'cover_enabled': False, 'declaration_enabled': False})
    result = exports.export_project(pid, {'include_toc': False})
    doc = Document(export_path(result))
    assert doc.paragraphs[0].text == '系统设计'
    assert '稿件用途' not in '\n'.join(p.text for p in doc.paragraphs)
    assert len(doc.sections) == 1


def test_missing_declaration_and_original_fail_clearly(client):
    pid = paper(client)
    client.patch(f'/api/v1/projects/{pid}/frontmatter', json={'declaration_enabled': True})
    with pytest.raises(Exception, match='首页上传声明'):export_service.prepare(pid, {})
    upload(client, pid, 'declaration')
    security.safe_object(fm.read(pid)['declaration']['sha256']).unlink()
    with pytest.raises(Exception, match='原件缺失'):export_service.prepare(pid, {})


def test_complete_template_conflict_is_explicit(client):
    pid = paper(client); upload(client, pid, 'cover')
    with pytest.raises(Exception, match='取消.*保留模板'):export_service.prepare(pid, {'preserve_template': True})


def test_project_archives_and_sync_keep_frontmatter_originals(client):
    from app import sync_bundle, knowledge_transfer
    pid = project(client)
    upload(client, pid, 'cover'); upload(client, pid, 'declaration')
    db.set_setting('sharing:' + pid, True)
    packet = sync_bundle.make(pid)
    assert packet['settings']['frontmatter:' + pid] == fm.read(pid)
    for kind in ('cover', 'declaration'):
        assert fm.read(pid)[kind]['sha256'] in packet['blobs']
    sync_bundle.validate(packet)
    archive = knowledge_transfer.export(pid)
    manifest, _ = knowledge_transfer.validate(Path(archive['path']).read_bytes())
    assert manifest['settings']['frontmatter:' + pid] == fm.read(pid)


def test_no_incomplete_pdf_fallback_for_uploaded_pages(client, monkeypatch):
    monkeypatch.setattr(exports, 'renderer', lambda: None)
    from app import office_renderer
    monkeypatch.setattr(office_renderer, 'capabilities', lambda: {'powershell': None, 'registered_com': []})
    pid = paper(client); upload(client, pid, 'cover')
    result = exports.export_project(pid, {'pdf': True})
    path = export_path(result)
    assert not (path.parent / '论文.pdf').exists()
    report = db.loads((path.parent / '检查报告.json').read_text('utf-8'))
    assert report['pdf_status'] == 'requires_office_renderer_for_advanced_content'
