"""Project-owned cover/declaration originals and their export policy."""
import hashlib
import io
import posixpath
import zipfile
from pathlib import PurePosixPath
from typing import Literal

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from lxml import etree
from pydantic import BaseModel, ConfigDict, Field

from . import db, security
from .ooxml_preserve import NS, W, parse

router = APIRouter(prefix='/projects/{pid}/frontmatter', tags=['frontmatter'])
Kind = Literal['cover', 'declaration']
LABELS = {'cover': '封面', 'declaration': '声明'}
DEFAULTS = {'cover_enabled': True, 'declaration_enabled': False, 'cover': None, 'declaration': None}
MAX_BYTES = 20 * 1024 * 1024
MAX_EXPANDED = 100 * 1024 * 1024


class PolicyPatch(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    cover_enabled: bool | None = None
    declaration_enabled: bool | None = None


class Original(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    name: str = Field(min_length=1, max_length=240)
    sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    size: int = Field(gt=0, le=MAX_BYTES)
    uploaded_at: str
    sections: int = Field(ge=1, le=2000)


class Policy(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    cover_enabled: bool = True
    declaration_enabled: bool = False
    cover: Original | None = None
    declaration: Original | None = None


def resolve(value=None):
    return Policy.model_validate(value if value is not None else {}).model_dump()


def read(pid):
    row = db.one('SELECT value FROM settings WHERE key=?', ('frontmatter:' + pid,))
    return resolve(db.loads(row['value'], {}) if row else None)


def validate_docx(data):
    """Bound expansion and reject active/remote document dependencies before storage."""
    if not data or len(data) > MAX_BYTES:
        raise ValueError('请选择不超过 20 MB 的 DOCX 文件')
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = {item.filename for item in entries}
            if len(entries) > 2000 or len(names) != len(entries) or sum(i.file_size for i in entries) > MAX_EXPANDED:
                raise ValueError('DOCX 解包规模超出限制或包含重复部件')
            required = {'[Content_Types].xml', '_rels/.rels', 'word/document.xml', 'word/styles.xml', 'word/_rels/document.xml.rels'}
            if not required <= names:
                raise ValueError('文件不是完整的 DOCX 文档')
            for item in entries:
                name = item.filename
                if name.startswith(('/', '\\')) or '\\' in name or '..' in PurePosixPath(name).parts or item.flag_bits & 1:
                    raise ValueError('DOCX 包含无效或加密部件')
                if 'vbaproject' in name.lower() or '/embeddings/' in name.lower():
                    raise ValueError('请使用不含宏和嵌入程序的 DOCX 文件')
                if not name.endswith(('.xml', '.rels')):
                    continue
                raw = archive.read(name)
                if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
                    raise ValueError('DOCX 包含不支持的 XML 实体')
                root = parse(raw)
                if name == '[Content_Types].xml':
                    main_type = next((x.get('ContentType') for x in root if x.get('PartName') == '/word/document.xml'), '')
                    if main_type != 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml':
                        raise ValueError('请选择标准 DOCX 文档')
                if root.find('.//w:altChunk', NS) is not None:
                    raise ValueError('请先在 Word 中将外部插入内容保存为普通正文')
                if name.endswith('.rels'):
                    base = posixpath.dirname(posixpath.dirname(name))
                    for rel in root:
                        if rel.get('TargetMode') == 'External':
                            if not rel.get('Type', '').endswith('/hyperlink'):
                                raise ValueError('请将外部图片或模板嵌入 DOCX 后上传')
                        else:
                            target = rel.get('Target', '').split('#', 1)[0]
                            target = target.lstrip('/') if target.startswith('/') else posixpath.normpath(posixpath.join(base, target))
                            from urllib.parse import unquote
                            if unquote(target) not in names:
                                raise ValueError('DOCX 中的图片或文档部件缺失')
            root = parse(archive.read('word/document.xml'))
            body = root.find('w:body', NS)
            if root.tag != '{' + W + '}document' or body is None or body.find('w:sectPr', NS) is None:
                raise ValueError('DOCX 正文或分节信息缺失')
            return {'sections': len(root.findall('.//w:sectPr', NS))}
    except (zipfile.BadZipFile, etree.XMLSyntaxError, KeyError, RuntimeError, NotImplementedError) as exc:
        raise ValueError('DOCX 文件已损坏或不受支持') from exc


def selected(policy):
    """Read only content addressed originals selected by the frozen policy."""
    result = []
    for kind in LABELS:
        if not policy[kind + '_enabled']:
            continue
        item = policy.get(kind)
        if not item:
            if kind == 'declaration':
                raise ValueError('已启用声明，请在首页上传声明 DOCX，或在设置中关闭声明')
            continue
        path = security.safe_object(item['sha256'])
        if not path.is_file():
            raise ValueError(LABELS[kind] + '原件缺失，请在首页重新上传')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != item['sha256']:
            raise ValueError(LABELS[kind] + '原件校验失败，请在首页重新上传')
        validate_docx(data)
        result.append((kind, data))
    return result


@router.get('')
def get_policy(pid: str):
    security.require_project(pid)
    return read(pid)


@router.patch('')
def update_policy(pid: str, body: PolicyPatch):
    security.require_project(pid)
    if any(value is None for value in body.model_dump(exclude_unset=True).values()):
        raise HTTPException(422, '封面与声明开关必须为布尔值')
    with db.transaction():
        policy = {**read(pid), **body.model_dump(exclude_unset=True)}
        db.set_setting('frontmatter:' + pid, policy)
        db.audit(pid, 'frontmatter_policy', body.model_dump(exclude_unset=True))
    return policy


@router.post('/{kind}')
def upload(pid: str, kind: Kind, file: UploadFile = File(...)):
    security.require_project(pid)
    name = (file.filename or '').replace('\\', '/').rsplit('/', 1)[-1]
    if not name.lower().endswith('.docx') or len(name) > 240:
        raise HTTPException(422, '请上传 DOCX 文件')
    data = file.file.read(MAX_BYTES + 1)
    try:
        info = validate_docx(data)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    item = {'name': name, 'sha256': security.put_blob(data), 'size': len(data), 'uploaded_at': db.now(), **info}
    with db.transaction():
        policy = read(pid)
        policy.update({kind: item, kind + '_enabled': True})
        db.set_setting('frontmatter:' + pid, policy)
        db.audit(pid, 'frontmatter_upload', {'kind': kind, **item})
    return policy


@router.delete('/{kind}')
def remove(pid: str, kind: Kind):
    security.require_project(pid)
    with db.transaction():
        policy = read(pid)
        policy[kind] = None
        if kind == 'declaration':
            policy['declaration_enabled'] = False
        db.set_setting('frontmatter:' + pid, policy)
        db.audit(pid, 'frontmatter_remove', {'kind': kind})
    return policy


@router.get('/{kind}/download')
def download(pid: str, kind: Kind):
    security.require_project(pid)
    item = read(pid).get(kind)
    if not item or not security.safe_object(item['sha256']).is_file():
        raise HTTPException(404, '尚未上传' + LABELS[kind] + '，或原件缺失')
    return FileResponse(security.safe_object(item['sha256']), filename=item['name'], media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document')


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    expected_sha256: str | None


@router.get('/{kind}/versions')
def versions(pid: str, kind: Kind):
    security.require_project(pid)
    current = read(pid)[kind]
    items = {current['sha256']: current} if current else {}
    for row in db.rows("SELECT detail FROM audit WHERE project_id=? AND action='frontmatter_upload' ORDER BY rowid DESC", (pid,)):
        detail = db.loads(row['detail'], {})
        if detail.pop('kind', None) != kind:
            continue
        try:
            original = Original.model_validate(detail).model_dump()
        except ValueError:
            continue
        items.setdefault(original['sha256'], original)
    return list(items.values())


def verified_original(pid, kind, sha):
    item = next((v for v in versions(pid, kind) if v['sha256'] == sha), None)
    if not item:
        raise HTTPException(404, '未找到本项目的指定版本')
    try:
        data = security.safe_object(sha).read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError('哈希不符')
        validate_docx(data)
    except (OSError, ValueError) as exc:
        raise HTTPException(409, '原件缺失或校验失败，请重新上传') from exc
    return item, data


@router.get('/{kind}/versions/{sha}/download')
def version_download(pid: str, kind: Kind, sha: str):
    item, _ = verified_original(pid, kind, sha)
    return FileResponse(security.safe_object(sha), filename=item['name'])


@router.get('/{kind}/versions/{sha}/preview')
def preview(pid: str, kind: Kind, sha: str):
    from tempfile import TemporaryDirectory
    from pathlib import Path
    from fastapi.responses import Response
    from .office_renderer import render_path
    import pdfplumber
    _, data = verified_original(pid, kind, sha)
    try:
        with TemporaryDirectory() as tmp:
            source, target = Path(tmp) / 'original.docx', Path(tmp) / 'preview.pdf'
            source.write_bytes(data)
            render_path(source, target, 'docx')
            with pdfplumber.open(target) as pdf:
                output = io.BytesIO()
                pdf.pages[0].to_image(resolution=85).original.save(output, format='PNG')
                return Response(output.getvalue(), media_type='image/png', headers={'Cache-Control':'private, no-store'})
    except Exception as exc:
        raise HTTPException(422, '无法渲染首页，请下载原件核对') from exc


@router.post('/{kind}/versions/{sha}/select')
def select_version(pid: str, kind: Kind, sha: str, body: Selection):
    with db.transaction():
        item, _ = verified_original(pid, kind, sha)
        policy = read(pid)
        if (policy[kind] or {}).get('sha256') != body.expected_sha256:
            raise HTTPException(409, '原件已更新，请重新加载并核对')
        policy[kind] = item
        db.set_setting('frontmatter:' + pid, policy)
        db.audit(pid, 'frontmatter_select', {'kind': kind, 'sha256': sha, 'previous': body.expected_sha256})
    return policy
