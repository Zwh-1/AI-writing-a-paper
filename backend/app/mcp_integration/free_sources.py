"""Free local files, WebDAV reads and public scholarly/website adapters."""
from services.pdfium_runtime import PDFIUM_LOCK
import base64
import hashlib
import json
import mimetypes
from pathlib import Path
from urllib.parse import quote, urlsplit
from .. import db, security, resource_refs
from .contracts import fail

MAX_FILE = 5 * 1024 * 1024


def attachment(name, raw, **metadata):
    if len(raw) > MAX_FILE: fail('FILE_TOO_LARGE', '请缩小到5MiB以内的单个文件，或使用项目已有文件引用')
    return {'name': Path(name).name, 'content_base64': base64.b64encode(raw).decode(), 'sha256': hashlib.sha256(raw).hexdigest(),
            'mime_type': mimetypes.guess_type(name)[0] or 'application/octet-stream', **metadata}


def original(pid, ref):
    resource_refs.validate(pid, [ref], remote=True)
    if ref['type'] == 'file':
        row = db.one('SELECT * FROM files WHERE project_id=? AND id=? AND active=1', (pid, ref['id']))
    elif ref['type'] == 'asset': row = db.one('SELECT * FROM artifacts WHERE project_id=? AND id=?', (pid, ref['id']))
    else: fail('FILE_REFERENCE_REQUIRED', '必须选择本项目不可变文件或资产引用')
    if not row: fail('NOT_FOUND', '文件对象不存在', 404)
    path = security.safe_object(row['sha256'])
    if path.stat().st_size > MAX_FILE: fail('FILE_TOO_LARGE', '本次接口最多读取5MiB')
    return row, path.read_bytes()


def fetch(url, config, method='GET', content=None, headers=None, secret_key=None):
    import httpx
    from .policy import check_url
    from .. import credential_service
    settings = {'allowed_origins': config.get('allowed_origins', []), 'allow_private': config.get('allow_private', False)}
    class Pinned(httpx.BaseTransport):
        def __init__(self): self.inner = httpx.HTTPTransport(retries=0)
        def handle_request(self, request):
            addresses = check_url(str(request.url), settings)
            address = sorted(addresses, key=lambda a: (a.version, str(a)))[0]; url = request.url
            return self.inner.handle_request(httpx.Request(request.method, url.copy_with(host=str(address)),
                headers={**dict(request.headers), 'host': url.netloc.decode()}, stream=request.stream,
                extensions={**request.extensions, 'sni_hostname': url.host}))
        def close(self): self.inner.close()
    auth = None; headers = dict(headers or {})
    if secret_key:
        secret = credential_service.read_secret(secret_key)
        if secret:
            try:
                values = json.loads(secret)
                if values.get('scheme') in ('bearer', 'zotero', 'openalex'):
                    token = values['token']
                    if not isinstance(token, str) or not token or len(token) > 8000 or any(c.isspace() for c in token): raise ValueError()
                    if values['scheme'] == 'openalex': url += ('&' if '?' in url else '?') + 'api_key=' + quote(token, safe='')
                    else: headers['Zotero-API-Key' if values['scheme'] == 'zotero' else 'Authorization'] = token if values['scheme'] == 'zotero' else 'Bearer ' + token
                else: auth = (values['username'], values['password'])
            except (ValueError, KeyError, TypeError, AttributeError): fail('INVALID_CREDENTIAL', '提供方凭据使用username/password或scheme/token的JSON对象')
    with httpx.Client(transport=Pinned(), trust_env=False, follow_redirects=False, timeout=25, auth=auth) as client:
        with client.stream(method, url, content=content, headers=headers or {}) as response:
            if response.status_code == 412: fail('REMOTE_VERSION_CONFLICT', '远端版本已变化，拒绝覆盖', 409)
            if response.status_code not in (200, 201, 204, 207): fail('PROVIDER_HTTP_ERROR', '免费服务返回HTTP ' + str(response.status_code), 409)
            raw = bytearray()
            for chunk in response.iter_bytes(65536):
                if len(raw) + len(chunk) > MAX_FILE: fail('RESULT_TOO_LARGE', '免费接口响应超过5MiB', 409)
                raw.extend(chunk)
            return bytes(raw), dict(response.headers)


def local_files(pid, args, config):
    root = config.get('approved_roots', {}).get(args['approved_root_id'])
    if not root or not Path(root).is_absolute(): fail('ROOT_NOT_APPROVED', '先在提供方配置中批准根目录及其ID', 403)
    root = Path(root).resolve()
    if not root.is_dir(): fail('ROOT_NOT_FOUND', '批准目录不存在', 409)
    pattern = args.get('glob', '*')
    if '\\' in pattern or '..' in Path(pattern).parts or Path(pattern).is_absolute(): fail('PATH_DENIED', '只接受根目录内的相对glob', 403)
    limit = args.get('limit', 10); result = []; scanned = 0
    for candidate in root.glob(pattern):
        scanned += 1
        if scanned > 1000: break
        path = candidate.resolve()
        if not path.is_relative_to(root) or candidate.is_symlink() or candidate.is_junction(): continue
        if not path.is_file() or path.stat().st_size > MAX_FILE: continue
        if args.get('query', '').casefold() not in path.name.casefold(): continue
        result.append(attachment(path.name, path.read_bytes(), remote_id=path.relative_to(root).as_posix(), version=str(path.stat().st_mtime_ns)))
        if len(result) >= limit: break
    return {'files': result, 'missing': [], 'coverage': {'scanned': scanned, 'bounded': True}}


def crossref(args, config, identity):
    base = config.get('url', 'https://api.crossref.org')
    config = {**config, 'allowed_origins': config.get('allowed_origins', ['https://api.crossref.org'])}
    if identity == 'M11' and args.get('doi'): url = base.rstrip('/') + '/works/' + quote(args['doi'], safe='')
    else:
        query = ' '.join(args.get('queries', [])) or args.get('research_question', args.get('title', ''))
        if args.get('discipline'): query += ' ' + args['discipline']
        if not query: fail('QUERY_REQUIRED', 'Crossref查询需要明确问题、标题或DOI')
        url = base.rstrip('/') + '/works?query.bibliographic=' + quote(query) + '&rows=' + str(min(args.get('limit', 10), 40))
        years = args.get('year_range', {})
        if set(years) - {'from', 'to'}: fail('INVALID_YEAR_RANGE', '年份范围使用from/to')
        for key, filter_key in (('from', 'from-pub-date'), ('to', 'until-pub-date')):
            if key in years:
                if type(years[key]) is not int or not 1000 <= years[key] <= 9999: fail('INVALID_YEAR_RANGE', '年份须为四位整数')
                url += '&filter=' + filter_key + ':' + str(years[key]) if len(years) == 1 or key == 'from' else ',' + filter_key + ':' + str(years[key])
        if years.get('from', 1000) > years.get('to', 9999): fail('INVALID_YEAR_RANGE', '起始年份不能晚于结束年份')
    raw, _ = fetch(url, config); payload = json.loads(raw)['message']
    values = payload.get('items', []) if isinstance(payload, dict) and 'items' in payload else [payload]
    items = [{'id': x.get('DOI', ''), 'doi': x.get('DOI', ''), 'title': (x.get('title') or [''])[0],
        'authors': [' '.join(filter(None, (a.get('given'), a.get('family')))) for a in x.get('author', [])],
        'year': ((x.get('published') or {}).get('date-parts') or [[None]])[0][0], 'url': x.get('URL', '')} for x in values if x.get('title')]
    if identity == 'M09': return {'items': items, 'source': 'Crossref public REST', 'retrieved_at': db.now()}
    expected = {key: args[key] for key in ('title',) if args.get(key)}
    differences = [{'field': key, 'expected': value, 'actual': items[0].get(key) if items else None}
                   for key, value in expected.items() if not items or items[0].get(key) != value]
    return {'items': items, 'differences': differences, 'metadata_source': 'Crossref public REST', 'checked_at': db.now(), 'adoption': 'preview_required'}


def execute(pid, identity, args, config):
    if identity == 'M01': return local_files(pid, args, config)
    if identity == 'M03' and args.get('capture_mode') == 'rendered':
        from .free_browser import capture
        return capture(pid, identity, args, config)
    if identity in ('M04', 'M05'):
        row, raw = original(pid, args['file_ref'])
        name = row.get('name', 'source')
        if identity == 'M04':
            import pypdfium2 as pdfium
            if not raw.startswith(b'%PDF'): fail('PDF_REQUIRED', '版面提取需要PDF原件；Office请使用M05')
            pages = []; issues = []
            with PDFIUM_LOCK, pdfium.PdfDocument(raw) as document:
                if len(document) > 300: fail('PAGE_LIMIT', '请拆分到300页以内')
                ocr_done = False
                for index, page in enumerate(document):
                    textpage = page.get_textpage()
                    try:
                        text = textpage.get_text_range()
                        blocks = [{'text': text, 'bbox': [0, 0, page.get_width(), page.get_height()], 'type': 'paragraph', 'order': 0}] if text.strip() else []
                    finally: textpage.close()
                    if not blocks and args.get('parse_options', {}).get('ocr', True):
                        import asyncio
                        from ..config import DATA
                        from ..local_ocr import recognize_path
                        image = DATA / 'tmp' / ('mcp-ocr-' + db.uid() + '.png')
                        try:
                            bitmap = page.render(scale=2)
                            try: bitmap.to_pil().save(image)
                            finally: bitmap.close()
                            result = asyncio.run(recognize_path(image, args.get('parse_options', {}).get('language', 'zh-Hans-CN')))
                            blocks = [{'text': line.get('text', ''), 'bbox': [line.get('x', 0), line.get('y', 0), 0, 0], 'type': 'ocr', 'order': n}
                                      for n, line in enumerate(result.get('lines', [])) if line.get('text', '').strip()]
                            ocr_done = ocr_done or bool(blocks)
                        except Exception as error:
                            issues.append({'page': index + 1, 'kind': 'ocr_required', 'runtime': 'local', 'error': str(error)[:240]})
                        finally:
                            image.unlink(missing_ok=True)
                    if not blocks and not any(item.get('page') == index + 1 for item in issues):
                        issues.append({'page': index + 1, 'kind': 'ocr_required', 'runtime': 'local'})
                    pages.append({'page': index + 1, 'page_size': [page.get_width(), page.get_height()], 'blocks': blocks})
                    page.close()
            return {'pages': pages, 'coverage': {'pages': len(pages), 'text_pages': sum(bool(p['blocks']) for p in pages), 'ocr_performed': ocr_done, 'external_requests': False}, 'issues': issues}
        import io, zipfile
        from lxml import etree
        objects = []; source_map = []; texts = []; files = []; continuation = []
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(i.file_size for i in archive.infolist()) > 50 * 1024 * 1024: fail('ARCHIVE_LIMIT', 'Office展开内容过大')
            for member in archive.namelist():
                if member.endswith('.xml') and (member == 'word/document.xml' or member.startswith('ppt/slides/slide') and '/_rels/' not in member):
                    xml = etree.fromstring(archive.read(member), parser=etree.XMLParser(resolve_entities=False, no_network=True))
                    parts = xml.xpath('//*[local-name()="t"]/text()')
                    texts.extend(parts); source_map.append({'part': member, 'text_runs': len(parts)})
                    if member == 'word/document.xml':
                        tables = xml.xpath('//*[local-name()="tbl"]')
                        continuation.extend({'part': member, 'table_index': n, 'rows': len(table.xpath('.//*[local-name()="tr"]')),
                                              'columns': max([len(row.xpath('.//*[local-name()="tc"]')) for row in table.xpath('.//*[local-name()="tr"]')] or [0]),
                                              'kind': 'continuation_candidate'} for n, table in enumerate(tables) if table.xpath('.//*[local-name()="tr"]'))
                if '/embeddings/' in member and len(objects) < 12:
                    if args.get('object_selection') and member not in args['object_selection']: continue
                    value = archive.read(member); objects.append({'part': member, 'sha256': hashlib.sha256(value).hexdigest()})
                    if args.get('conversion_kind') == 'extract_objects': files.append(attachment(Path(member).name, value))
        files.insert(0, attachment(Path(name).stem + '.txt', '\n'.join(texts).encode('utf-8')))
        return {'files': files, 'objects': objects, 'source_map': source_map, 'continuation_candidates': continuation,
                'scope': 'OOXML_text_and_embedded_objects_with_table_candidates; visual_equivalence_requires_review'}
    if identity == 'M08':
        from .free_research import execute as research
        return research(pid, identity, args, config)
    if identity == 'M02':
        if args['connection_ref'] != config.get('connection_id'): fail('SCOPE_DENIED', '云盘连接ID未获批准', 403)
        url = config.get('url', ''); folder = config.get('folder_scope')
        if not url or folder != args['folder_scope']: fail('PROVIDER_CONFIG_REQUIRED', '配置免费WebDAV文件地址与精确目录范围', 409)
        raw, headers = fetch(url, config, secret_key=f'mcp-provider:{pid}:{identity}')
        if args.get('file_version') and headers.get('etag') != args['file_version']: fail('REVISION_CONFLICT', '云文件版本已变化', 409)
        return {'files': [attachment(config.get('filename', Path(urlsplit(url).path).name or 'cloud-file'), raw, url=url, version=headers.get('etag', hashlib.sha256(raw).hexdigest()))], 'provider_id': 'webdav:' + args['connection_ref']}
    if identity in ('M03', 'M06', 'M07', 'M12', 'M44'):
        if identity == 'M44' and not config.get('url'):
            from ..reference_service import get
            from ..bibliography_format import render, VERSIONS
            refs = args.get('reference_refs', []); resource_refs.validate(pid, refs, remote=True)
            items = [get(pid, ref['id']) for ref in refs]
            version = args.get('style_version') or args['style_id']
            if version not in VERSIONS: fail('STYLE_UNSUPPORTED', '本地预览支持legacy、gbt7714_2015、gbt7714_2025；其他CSL样式须配置原件地址', 409)
            previews = [{'reference_id': r['id'], **render(r['metadata'], version)} for r in items]
            return {'style': {'id': args['style_id'], 'version': version, 'source': 'local-versioned-bibliography-formatter'},
                    'previews': previews, 'missing_fields': [{'reference_id': p['reference_id'], **issue} for p in previews for issue in p['issues']],
                    'consistency': {'reference_count': len(items), 'source_authenticity': 'not_assessed', 'external_csl_rendered': False}}
        if identity == 'M12':
            if args['allowed_access_profile'] not in config.get('allowed_access_profiles', ['project_authorized', 'public_open_access']): fail('ACCESS_PROFILE_DENIED', '全文访问方式未获批准', 403)
            from ..reference_service import get
            r = get(pid, args['reference_ref']['id']); resource_refs.validate(pid, [args['reference_ref']], remote=True)
            if r.get('file_id'):
                row, raw = original(pid, resource_refs.make(pid, 'file', r['file_id']))
                return {'files': [attachment(row['name'], raw)], 'missing': [], 'access_source': 'project-authorized-original'}
        url = args.get('url') or config.get('url')
        if not url: fail('PROVIDER_CONFIG_REQUIRED', '请配置获准的公开文件地址；不会绕过订阅或访问限制', 409)
        if args.get('approved_origin') and args['approved_origin'] not in config.get('allowed_origins', []): fail('SCOPE_DENIED', '发布源未获批准', 403)
        raw, headers = fetch(url, config); name = config.get('filename', Path(urlsplit(url).path).name or 'snapshot.html')
        files = [attachment(name, raw, url=url, version=headers.get('etag', hashlib.sha256(raw).hexdigest()))]
        if identity == 'M03': return {'files': files, 'url': url, 'captured_at': db.now(), 'locator': {'kind': 'http_snapshot', 'dynamic_dom': False}}
        if identity == 'M06':
            text = document_text(raw)
            import re
            candidates = []
            for line in re.split(r'[\r\n。；;]', text):
                line = re.sub(r'<[^>]+>', ' ', line).strip()
                if re.search(r'(必须|不得|至少|不少于|应当|shall|must|required)', line, re.I) and 5 <= len(line) <= 1000:
                    candidates.append({'statement': line, 'scope': args.get('degree') or 'global', 'source_id': None})
            unique = {item['statement']: item for item in candidates}
            return {'files': files, 'version': headers.get('etag', hashlib.sha256(raw).hexdigest()), 'rule_candidates': list(unique.values())[:200], 'changes': [], 'adoption': 'review_then_rule_package'}
        if identity == 'M07':
            import re
            text = document_text(raw)
            return {'files': files, 'applicability': {'institution': args['institution'], 'template_kind': args['template_kind'], 'matched': config.get('institution') == args['institution'], 'requires_author_review': True},
                    'preview': {'adopted': False, 'content_excerpt': re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', text))[:4000]}}
        if identity == 'M12': return {'files': files, 'missing': [], 'access_source': url}
        from lxml import etree
        try:
            style = etree.fromstring(raw, parser=etree.XMLParser(resolve_entities=False, no_network=True))
            if etree.QName(style).localname != 'style' or etree.QName(style).namespace != 'http://purl.org/net/xbiblio/csl': raise ValueError()
        except (ValueError, etree.XMLSyntaxError): fail('CSL_STYLE_INVALID', '下载内容不是有效CSL样式XML', 409)
        return {'style': {'id': args['style_id'], 'version': hashlib.sha256(raw).hexdigest(), 'source': url}, 'files': files, 'previews': [], 'missing_fields': [],
                'consistency': {'requires_style_adoption': True, 'external_csl_rendered': False, 'field_validation_performed': False}}
    if identity in ('M09', 'M11'):
        if identity == 'M11' and args.get('reference_ref'):
            from ..reference_service import get
            ref = args['reference_ref']; resource_refs.validate(pid, [ref], remote=True)
            row = get(pid, ref['id']); metadata = row['metadata']
            if args.get('expected_revision') and row.get('revision', 1) != args['expected_revision']: fail('REVISION_CONFLICT', '书目基础版本已变化', 409)
            result = crossref({**metadata, **args}, config, identity)
            fields = args.get('fields') or ['title', 'doi', 'year', 'authors']
            result['differences'] = [{'field': key, 'before': metadata.get(key), 'after': result['items'][0].get(key)}
                for key in fields if result['items'] and metadata.get(key) != result['items'][0].get(key)]
            return result
        return crossref(args, config, identity)
    if identity == 'M10':
        from ..reference_service import get
        ref = args['seed_reference_ref']; resource_refs.validate(pid, [ref], remote=True)
        doi = get(pid, ref['id'])['metadata'].get('doi')
        if not doi: fail('DOI_REQUIRED', '引用图查询需要实际DOI')
        base = config.get('url', 'https://api.openalex.org'); config = {**config, 'allowed_origins': config.get('allowed_origins', ['https://api.openalex.org'])}
        def read_alex(url): return fetch(url, config, secret_key=f'mcp-provider:{pid}:M10')
        raw, _ = read_alex(base.rstrip('/') + '/works/https://doi.org/' + quote(doi, safe=''))
        root = json.loads(raw); depth = args.get('depth', 1); limit = min(args.get('limit', 20), 40)
        queue = [(root, 0)]; seen = {root.get('id')}; values = []; relations = []; paths = []; unresolved = []
        while queue and len(values) < limit:
            current, level = queue.pop(0)
            if args['direction'] == 'cited_by':
                raw, _ = read_alex(base.rstrip('/') + '/works?filter=cites:' + quote(current['id'].rsplit('/', 1)[-1]) + '&per-page=' + str(limit))
                children = json.loads(raw).get('results', [])
            elif args['direction'] == 'related':
                children = [{'id': i} for i in current.get('related_works', [])[:limit]]
            else:
                children = [{'id': i} for i in current.get('referenced_works', [])[:limit]]
            for child in children:
                child_id = child.get('id')
                if not child_id or child_id in seen: continue
                seen.add(child_id); values.append(child); relations.append({'from': current.get('id'), 'to': child_id, 'direction': args['direction'], 'depth': level + 1}); paths.append({'nodes': [current.get('id'), child_id], 'depth': level + 1})
                if level + 1 < depth and len(seen) < limit * depth:
                    try:
                        detail, _ = read_alex(base.rstrip('/') + '/works/' + quote(child_id.rsplit('/', 1)[-1], safe='')); queue.append((json.loads(detail), level + 1))
                    except Exception as error:
                        detail = getattr(error, 'detail', {})
                        unresolved.append({'id': child_id, 'depth': level + 1, 'code': detail.get('code', 'DETAIL_UNAVAILABLE') if isinstance(detail, dict) else 'DETAIL_UNAVAILABLE'})
                if len(values) >= limit: break
        return {'items': [{'id': x['id'], 'title': x.get('title') or 'OpenAlex待读取条目 ' + x['id'], 'doi': x.get('doi', '')} for x in values],
                'relations': relations, 'paths': paths, 'read_scope': 'bounded_bfs', 'requested_depth': depth,
                'unresolved': unresolved, 'coverage': {'complete': not unresolved and not queue and len(values) < limit, 'returned': len(values), 'limit': limit}}
    if identity == 'M13':
        url = config.get('url')
        if not url or args['library_scope'] != config.get('library_scope'): fail('PROVIDER_CONFIG_REQUIRED', '先配置免费的Zotero本地API或获准资料库', 409)
        raw, headers = fetch(url, config, secret_key=f'mcp-provider:{pid}:M13'); values = json.loads(raw)
        if not isinstance(values, list): fail('PROVIDER_RESULT_INVALID', 'Zotero条目列表无效')
        items = []
        for row in values[:100]:
            data = row.get('data', row)
            if data.get('itemType') in ('attachment', 'annotation'): continue
            if args.get('query', '').casefold() not in str(data).casefold(): continue
            items.append({'id': row.get('key', data.get('key', '')), 'title': data.get('title') or 'Untitled', 'doi': data.get('DOI', ''), 'authors': data.get('creators', [])})
        collections = sorted({collection for r in values for collection in r.get('data', r).get('collections', [])})
        if args.get('collection_id'):
            allowed_keys = {r.get('key', r.get('data', r).get('key')) for r in values if args['collection_id'] in r.get('data', r).get('collections', [])}
            items = [r for r in items if r['id'] in allowed_keys]
        return {'items': items, 'collections': [{'id': value} for value in collections], 'annotations': [r for r in values if r.get('data', r).get('itemType') == 'annotation'] if args.get('include_annotations') else [], 'remote_version': headers.get('last-modified-version', hashlib.sha256(raw).hexdigest())}
    if identity == 'M41':
        from ..reference_service import get
        statuses = []; notices = []
        for ref in args['reference_refs'][:40]:
            resource_refs.validate(pid, [ref], remote=True); reference = get(pid, ref['id'])
            doi = reference['metadata'].get('doi')
            if not doi: statuses.append({'reference_id': ref['id'], 'state': 'unknown', 'reason': 'no_doi'}); continue
            base = config.get('url', 'https://api.crossref.org'); cfg = {**config, 'allowed_origins': config.get('allowed_origins', ['https://api.crossref.org'])}
            raw, _ = fetch(base.rstrip('/') + '/works/' + quote(doi, safe=''), cfg)
            message = json.loads(raw)['message']; updates = message.get('update-to', [])
            statuses.append({'reference_id': ref['id'], 'state': 'notice_found' if updates else 'no_notice_in_selected_source', 'source': base, 'checked_at': db.now()})
            notices.extend({'reference_id': ref['id'], **v} for v in updates)
        return {'statuses': statuses, 'notices': notices, 'checked_at': db.now()}
    fail('PROVIDER_UNSUPPORTED', '免费资料适配未注册')


def document_text(raw):
    if raw.startswith(b'%PDF'):
        import pypdfium2 as pdfium
        texts = []
        with PDFIUM_LOCK, pdfium.PdfDocument(raw) as doc:
            for i in range(min(len(doc), 100)):
                page = doc[i]
                text = page.get_textpage()
                try: texts.append(text.get_text_range())
                finally: text.close()
                page.close()
        return '\n'.join(texts)
    if raw.startswith(b'PK'):
        import io, zipfile
        from lxml import etree
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 50*1024*1024: fail('ARCHIVE_LIMIT', '规范文件展开过大')
            if 'word/document.xml' in archive.namelist():
                root = etree.fromstring(archive.read('word/document.xml'), etree.XMLParser(resolve_entities=False, no_network=True))
                return '\n'.join(''.join(p.xpath('.//*[local-name()="t"]/text()')) for p in root.xpath('//*[local-name()="p"]'))
    return raw.decode('utf-8', errors='replace')
