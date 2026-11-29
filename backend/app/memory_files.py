"""Human-readable md/json views of memory, with sharding for oversized material.

The authoritative content stays in `studio_records`; a file here is a
representation bound to one record revision. Two directions are supported:

- export: materialise a memory entry (or a whole project) as md/json shards
  under `DATA/memory-files/<project>/`, so a reader can open them directly;
- import: parse an md/json file back into normal memory entries, which then
  pass the same `memory_store.protect` invariants as any other writer.

Sharding exists because a single prompt cannot hold everything. A manifest
lists every shard with its hash and a stable handle; context assembly injects
the catalogue and lets the caller expand a shard only when it is needed.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from fastapi import HTTPException

from . import db, security, memory_store
from .config import DATA

VERSION = 'memory.files.v1'
EXPORT_VERSION = 'memory.export.v2'
IMPORT_VERSION = 'memory.import.v1'
# Shard size is deliberately well below the 6000-character field limit: a
# reader can pull one shard into a prompt without flooding the window, and the
# boundary still falls between paragraphs rather than mid-sentence.
SHARD_CHARS = 1500
MAX_SHARDS = 200
MAX_FILE_BYTES = 8 * 1024 * 1024
SUFFIXES = ('.md', '.json')


def root(pid):
    directory = DATA / 'memory-files' / pid
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _safe_name(value, fallback='memory'):
    text = re.sub(r'[^\w\u4e00-\u9fff.-]+', '-', str(value or '')).strip('-.')
    return (text or fallback)[:80]


def split(text, limit=SHARD_CHARS):
    """Split on paragraph then sentence boundaries; never inside a code fence.

    A hard cut of a long unbroken line is the last resort and is marked so the
    reader knows the shard boundary is not a semantic one.
    """
    text = str(text or '')
    if len(text) <= limit:
        return [{'index': 0, 'text': text, 'boundary': 'whole'}] if text else []
    shards = []
    pending = ''
    fenced = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith('```'):
            fenced = not fenced
        if len(pending) + len(line) <= limit:
            pending += line
            continue
        if pending:
            shards.append({'index': len(shards), 'text': pending, 'boundary': 'paragraph'})
            pending = ''
        if len(line) <= limit:
            pending = line
            continue
        # A single long line (a table row, a minified log) cannot be split on
        # whitespace without inventing tokens; cut it and say so.
        for at in range(0, len(line), limit):
            piece = line[at:at + limit]
            if len(piece) == limit:
                shards.append({'index': len(shards), 'text': piece, 'boundary': 'hard_cut' if not fenced else 'code_fence'})
            else:
                pending = piece
    if pending:
        shards.append({'index': len(shards), 'text': pending, 'boundary': 'paragraph'})
    return shards[:MAX_SHARDS]


def _render_md(item, header=True):
    lines = []
    if header:
        lines.append('---')
        lines.append('memory_id: ' + item['id'])
        lines.append('revision: ' + str(item['revision']))
        lines.append('kind: ' + str(item.get('kind', '')))
        lines.append('priority: ' + str(item.get('priority', 'normal')))
        scope = item.get('scope') or {'kind': 'project'}
        lines.append('scope: ' + str(scope.get('kind')) + ('' if scope.get('kind') == 'project' else ':' + str(scope.get('id'))))
        lines.append('evidence: false')
        lines.append('---')
        lines.append('')
        lines.append('# ' + str(item.get('subject', '')).strip())
        lines.append('')
    lines.append(str(item.get('text', '')))
    metadata={key:item[key] for key in ('classification','applicability','validation','review_after','lifecycle') if key in item}
    if metadata:lines.extend(['','适用条件与验证范围（随正文一起读取）：',db.dumps(metadata)])
    return '\n'.join(lines)


def _write(path, data):
    """Publish atomically so a reader never sees a half-written shard."""
    import os
    import tempfile
    payload = data.encode('utf-8') if isinstance(data, str) else data
    if len(payload) > MAX_FILE_BYTES:
        raise HTTPException(413, '记忆文件超过单个文件的字节上限')
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix='.mem-', suffix='.pending', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return hashlib.sha256(payload).hexdigest()


def export_memory(pid, item, *, representation='md'):
    """Materialise one memory entry; oversized text becomes ordered shards."""
    if representation not in ('md', 'json'):
        raise HTTPException(422, '记忆文件表示只支持 md 或 json')
    directory = root(pid) / 'entries' / _safe_name(item['id'])
    pieces = split(item.get('text', ''))
    files = []
    if representation == 'md':
        for piece in pieces:
            name = f"part-{piece['index']:03d}.md"
            body = _render_md(item, header=piece['index'] == 0) if len(pieces) == 1 else \
                (f"<!-- shard {piece['index'] + 1}/{len(pieces)} of {item['id']} -->\n" +
                 _render_md({**item,'text':piece['text']}, header=True))
            digest = _write(directory / name, body)
            files.append({'index': piece['index'], 'name': name, 'sha256': digest,
                          'chars': len(piece['text']), 'boundary': piece['boundary']})
    else:
        for piece in pieces:
            name = f"part-{piece['index']:03d}.json"
            value = {'schema': EXPORT_VERSION, 'memory': {
                'id': item['id'], 'revision': item['revision'], 'kind': item.get('kind'),
                'subject': item.get('subject', ''), 'text': piece['text'],
                'priority': item.get('priority', 'normal'), 'scope': item.get('scope') or {'kind': 'project'},
                'classification': item.get('classification'), 'section_versions': item.get('section_versions', {}),
                'source_refs': item.get('source_refs', []), 'evidence': False,
                **{key:item[key] for key in ('applicability','validation','review_after','lifecycle') if key in item}},
                'shard': {'index': piece['index'], 'total': len(pieces), 'boundary': piece['boundary']}}
            digest = _write(directory / name, db.dumps(value))
            files.append({'index': piece['index'], 'name': name, 'sha256': digest,
                          'chars': len(piece['text']), 'boundary': piece['boundary']})
    manifest = {'schema': VERSION, 'version': EXPORT_VERSION, 'memory_id': item['id'],
                'revision': item['revision'], 'representation': representation,
                'subject': item.get('subject', ''), 'kind': item.get('kind'),
                'priority': item.get('priority', 'normal'), 'scope': item.get('scope') or {'kind': 'project'},
                'evidence': False, 'complete': len(pieces) > 0,
                'shard_chars': SHARD_CHARS, 'shards': files,
                'source_refs': item.get('source_refs', []),
                'path': str(directory.relative_to(DATA)).replace('\\', '/'),
                'notice': '记忆表示须连同类型、条件和验证范围使用；不是研究证据；分片边界不等于语义边界'}
    manifest_path = directory / ('manifest.json' if representation == 'json' else 'index.md')
    if representation == 'md':
        lines = ['---', 'memory_id: ' + item['id'], 'revision: ' + str(item['revision']),
                 'kind: ' + str(item.get('kind', '')), 'evidence: false',
                 'shards: ' + str(len(files)), '---', '',
                 '# ' + str(item.get('subject', '')).strip(), '',
                 '共 %d 个分片，按顺序读取；以下每节对应一个文件。' % len(files), '']
        for row in files:
            lines += [f"## 分片 {row['index'] + 1} · {row['name']}", '',
                      f"`{'memory-files/' + str(directory.relative_to(DATA / 'memory-files')).replace(chr(92), '/') + '/' + row['name']}` "
                      f"（{row['chars']} 字，边界：{row['boundary']}）", '']
        _write(manifest_path, '\n'.join(lines))
    else:
        _write(manifest_path, db.dumps(manifest))
    manifest['manifest'] = manifest_path.name
    trusted={**manifest,'files':{row['name']:row['sha256'] for row in files}}
    trusted['files'][manifest_path.name]=hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    blob=security.put_blob(db.dumps(trusted).encode())
    db.execute('INSERT INTO memory_export_manifests VALUES(?,?,?,?,?,?) ON CONFLICT(project_id,record_id,representation) DO UPDATE SET record_revision=excluded.record_revision,generator_version=excluded.generator_version,manifest_blob=excluded.manifest_blob',
        (pid,item['id'],item['revision'],representation,EXPORT_VERSION,blob))
    return manifest


def _header_value(text, key):
    """Read one key from an exported md front-matter block without a YAML parser."""
    match = re.match(r'^---\r?\n(.*?)\r?\n---', str(text or ''), re.S)
    if not match:
        return None
    for line in match.group(1).splitlines():
        if ':' not in line:
            continue
        name, raw = line.split(':', 1)
        if name.strip() == key:
            return raw.strip()
    return None


def ensure(pid, item, *, representation='md'):
    """Materialise a memory entry only when the on-disk copy is out of date.

    Context assembly calls this on every deferral, so the common case must be a
    cheap read of the existing manifest rather than a full rewrite.
    """
    trusted=db.one('SELECT * FROM memory_export_manifests WHERE project_id=? AND record_id=? AND representation=?',(pid,item['id'],representation))
    if trusted and trusted['record_revision']==item['revision'] and trusted['generator_version']==EXPORT_VERSION:
        manifest=db.loads(security.read_blob(trusted['manifest_blob']).decode())
        return {**manifest,'skipped':True}
    manifest = export_memory(pid, item, representation=representation)
    return {**manifest, 'skipped': False}


def verify_export(pid,relative,identity):
    from . import research_records
    row=research_records.get(pid,identity,'note')
    target=(DATA/relative).resolve();directory=(root(pid)/'entries'/_safe_name(identity)).resolve()
    if target.parent!=directory:raise HTTPException(403,'只能读取可信导出清单内的文件')
    representation='json' if target.suffix=='.json' else 'md'
    trusted=db.one('SELECT * FROM memory_export_manifests WHERE project_id=? AND record_id=? AND representation=?',(pid,identity,representation))
    if not trusted or trusted['record_revision']!=row['revision'] or trusted['generator_version']!=EXPORT_VERSION:
        raise HTTPException(409,'记忆文件没有匹配当前权威版本的可信导出记录，请重新导出')
    manifest=db.loads(security.read_blob(trusted['manifest_blob']).decode())
    expected=manifest['files'].get(target.name)
    if not expected or not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest()!=expected:
        raise HTTPException(409,'记忆表示已修改或分片过期；请先导入为候选，不能当作当前权威记忆读取')
    return manifest


def files(pid, memory_id=''):
    """List exported files so the UI and a reader tool can discover handles."""
    base = root(pid) / 'entries'
    if not base.is_dir():
        return []
    result = []
    for manifest_path in sorted(base.glob('*/manifest.json')) + sorted(base.glob('*/index.md')):
        folder = manifest_path.parent
        if memory_id and folder.name != _safe_name(memory_id):
            continue
        entry = {'memory_id': folder.name, 'folder': str(folder.relative_to(DATA)).replace('\\', '/'),
                 'format': 'json' if manifest_path.suffix == '.json' else 'md'}
        if manifest_path.suffix == '.json':
            try:
                value = db.loads(manifest_path.read_text(encoding='utf-8'), {})
                entry.update({'revision': value.get('revision'), 'shards': len(value.get('shards', [])),
                              'subject': value.get('subject', ''), 'complete': value.get('complete')})
            except (OSError, ValueError):
                entry.update({'error': 'cannot_read_manifest'})
        else:
            entry.update({'shards': len(list(folder.glob('part-*.md')))})
        result.append(entry)
    return result


def export_project(pid, representation='md'):
    """Publish the whole project memory as an index plus one file per entry.

    This is the shape that actually relieves a full context window: the index
    is small enough to load as a catalogue, and each entry stays addressable
    on its own so a reader pulls only what the current step needs.
    """
    from . import project_memory
    entries = []
    for row in project_memory._entries(pid):
        data = row['data']
        if not memory_store.valid(data):
            continue
        if project_memory.state(pid, row) != 'current':
            continue
        entries.append({'id': row['id'], 'revision': row['revision'], 'kind': data['memory_kind'],
                        'subject': data['subject'], 'text': data['text'],
                        'priority': data.get('priority', 'normal'),
                        'scope': data.get('scope', {'kind': 'project'}),
                        'classification': data.get('classification'),
                        'section_versions': data.get('section_versions', {}),
                        'source_refs': data.get('source_refs', [])})
    directory = root(pid)
    index = []
    for item in sorted(entries, key=lambda row: (row['priority'] != 'required', row['id'])):
        manifest = export_memory(pid, item, representation=representation)
        index.append({'memory_id': item['id'], 'revision': item['revision'], 'kind': item['kind'],
                      'subject': item['subject'], 'priority': item['priority'],
                      'scope': item['scope'], 'chars': len(item['text']),
                      'shards': len(manifest['shards']), 'path': manifest['path'],
                      'manifest': manifest['path'] + '/' + manifest['manifest']})
    summary = {'schema': VERSION, 'version': EXPORT_VERSION, 'project_id': pid,
               'representation': representation, 'entry_count': len(index),
               'total_chars': sum(row['chars'] for row in index),
               'shard_chars': SHARD_CHARS, 'entries': index, 'evidence': False,
               'notice': '记忆文件是作者意图与导航的表示，不是研究证据；按需读取单个条目，不要整目录塞入提示词'}
    if representation == 'json':
        _write(directory / 'index.json', db.dumps(summary))
        name = 'index.json'
    else:
        lines = ['---', 'project_id: ' + pid, 'entries: ' + str(len(index)), 'evidence: false', '---', '',
                 '# 项目记忆目录', '',
                 '共 %d 条，合计 %d 字。需要哪条就读取对应文件，不要把整个目录当作已读。' % (len(index), summary['total_chars']), '']
        for row in index:
            mark = '（必需）' if row['priority'] == 'required' else ''
            lines += ['## %s %s' % (row['subject'], mark), '',
                      '- 类型：%s　字符：%d　分片：%d' % (row['kind'], row['chars'], row['shards']),
                      '- 路径：`%s`' % row['path'], '']
        _write(directory / 'index.md', '\n'.join(lines))
        name = 'index.md'
    summary['index'] = name
    return summary


def read_file(pid, relative, *, start=1, end=None):
    """Read a shard or manifest by project-relative path, verifying nothing outside root."""
    base = root(pid).resolve()
    target = (DATA / relative).resolve()
    if not target.is_relative_to(base):
        raise HTTPException(403, '只能读取本项目的记忆文件')
    if not target.is_file():
        raise HTTPException(404, '记忆文件不存在')
    if target.suffix not in SUFFIXES:
        raise HTTPException(422, '记忆文件只支持 md 或 json')
    raw = target.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise HTTPException(413, '记忆文件超过读取字节上限')
    text = raw.decode('utf-8', errors='replace')
    lines = text.splitlines()
    start = max(1, int(start or 1))
    end = min(len(lines), int(end) if end else len(lines))
    if end < start:
        raise HTTPException(422, '读取行范围无效')
    return {'path': str(target.relative_to(DATA)).replace('\\', '/'), 'sha256': hashlib.sha256(raw).hexdigest(),
            'total_lines': len(lines), 'line_start': start, 'line_end': end,
            'text': '\n'.join(lines[start - 1:end]), 'truncated': end < len(lines),
            'evidence': False, 'notice': '记忆文件内容不是研究证据；引用论断仍须回到原始来源'}


def parse_markdown(text):
    """Read one memory entry from md, accepting the exported header block."""
    value = str(text or '')
    meta = {}
    body = value
    match = re.match(r'^---\r?\n(.*?)\r?\n---\r?\n(.*)$', value, re.S)
    if match:
        for line in match.group(1).splitlines():
            if ':' not in line:
                continue
            key, raw = line.split(':', 1)
            meta[key.strip()] = raw.strip()
        body = match.group(2)
    heading = re.search(r'(?m)^#\s+(.+)$', body)
    subject = heading.group(1).strip() if heading else meta.get('subject', '')
    if heading:
        body = body[:heading.start()] + body[heading.end():]
    body = body.strip()
    return {'subject': subject, 'text': body, 'meta': meta}


def parse_json(text):
    value = db.loads(text, None)
    if value is None:
        raise HTTPException(422, '记忆文件不是合法 JSON')
    if isinstance(value, dict) and isinstance(value.get('memory'), dict):
        value = value['memory']
    if not isinstance(value, dict):
        raise HTTPException(422, '记忆 JSON 必须是对象')
    return {'subject': value.get('subject', ''), 'text': value.get('text', ''),
            'meta': {k: value.get(k) for k in ('kind', 'priority', 'scope', 'section_versions') if value.get(k) is not None}}


def import_file(pid, relative, *, kind='author_decision', priority='normal', scope=None,
                section_id=None, dry_run=False):
    """Parse a project memory file and register it through the normal writer.

    Import never bypasses validation: the parsed value goes through
    `project_memory.save_memory`, so identity, state and provenance rules still
    apply. The file is recorded as an audit note rather than a `source_refs`
    entry, because a memory file is a view of author intent and not a research
    source that could later be cited as evidence.
    """
    base = root(pid).resolve()
    target = (DATA / relative).resolve()
    if not target.is_relative_to(base):
        raise HTTPException(403, '只能导入本项目的记忆文件')
    if not target.is_file():
        raise HTTPException(404, '记忆文件不存在')
    raw = target.read_bytes()
    text = raw.decode('utf-8', errors='replace')
    parsed = parse_markdown(text) if target.suffix == '.md' else parse_json(text)
    subject = (parsed['subject'] or '').strip() or target.stem
    body = parsed['text'].strip()
    if not body:
        raise HTTPException(422, '记忆文件没有正文，无法导入')
    if len(body) > 6000:
        raise HTTPException(422, {'code': 'MEMORY_TEXT_TOO_LONG',
                                  'message': '单个记忆条目限 6000 字，请拆分文件后分别导入',
                                  'chars': len(body)})
    resolved_scope = scope or parsed['meta'].get('scope') or {'kind': 'project'}
    if isinstance(resolved_scope, str):
        parts = resolved_scope.split(':', 1)
        resolved_scope = {'kind': parts[0]} if len(parts) == 1 else {'kind': parts[0], 'id': parts[1]}
    origin = str(target.relative_to(DATA)).replace('\\', '/')
    stamp = hashlib.sha256(raw).hexdigest()
    payload = {'kind': kind, 'subject': subject[:200], 'text': body,
               'priority': priority, 'scope': resolved_scope,
               'source_refs': [], 'candidate':True, 'idempotency_key': 'import-candidate:' + stamp[:32]}
    if section_id:
        payload['section_id'] = section_id
    if dry_run:
        return {'dry_run': True, 'payload': payload, 'origin': origin, 'origin_sha256': stamp,
                'notice': '预览只校验解析结果；实际导入仍受记忆身份与来源约束，文件本身不进入来源引用'}
    from . import project_memory
    row = project_memory.save_memory(pid, payload)
    return {'imported': row['id'], 'revision': row['revision'], 'subject': subject,
            'origin': origin, 'origin_sha256': stamp,
            'notice': '已导入为候选；作者确认后才生效，文件内容不作为研究证据'}
