"""Read-only, deterministic literature projections; never build or activate a parse."""
import hashlib
import html
import io
import json
import re
import zipfile
from collections import Counter
from pathlib import Path
import math

from fastapi import HTTPException
from . import db, security

VERSION = 'literature-reading-pack.v1'
VISUAL = {'figure', 'table', 'formula', 'image_observation'}
FATAL = {'missing_figure', 'missing_formula', 'missing_table', 'missing_asset', 'missing_page', 'invalid_geometry'}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else encoded(value)).hexdigest()


def snapshot(pid, identity):
    security.require_project(pid)
    active = db.active_transaction()
    c = active or db.connect()
    try:
        if active is None:
            c.execute('BEGIN')
        def rows(sql, args=()):
            return [dict(r) for r in c.execute(sql, args)]
        records = rows('SELECT * FROM knowledge_parses WHERE id=? AND project_id=?', (identity, pid))
        if not records:
            raise HTTPException(404, '解析版本不属于当前项目')
        parse = records[0]
        original = rows('SELECT * FROM files WHERE id=? AND project_id=?', (parse['file_id'], pid))[0]
        from .material_policy import is_research
        if not is_research(original):raise HTTPException(403,'请先核对原件的研究用途')
        if original['sha256']!=parse['file_hash']:raise HTTPException(409,'原件版本不匹配')
        if not original['active']:
            raise HTTPException(409, '原件已停用，保留历史来源说明；恢复访问后可查看原文')
        reviews = rows('SELECT * FROM literature_parse_reviews WHERE parse_id=? AND project_id=?', (identity, pid))
        review = reviews[0] if reviews else None
        data = db.loads(review['data_json'], {}) if review else {}
        units = rows('SELECT * FROM knowledge_units WHERE parse_id=? ORDER BY ordinal,id', (identity,))
        for unit in units:
            for key, default in [('locator', {}), ('heading_path', []), ('issues', [])]:
                unit[key] = db.loads(unit[key], default)
        books = data.get('books')
        if books is None:
            books = rows('SELECT * FROM bibliography WHERE project_id=? AND file_id=? ORDER BY id', (pid, original['id']))
        for book in books:
            if isinstance(book['metadata'], str):
                book['metadata'] = db.loads(book['metadata'], {})
        pages = data.get('pages') or rows('SELECT * FROM pages WHERE file_id=? ORDER BY page_number', (original['id'],))
        for page in pages:
            for key, default in [('images', []), ('review_state', None), ('review_note', '')]:
                if key not in page or page[key] is None:
                    page[key] = default
            if isinstance(page.get('images'), str):
                page['images'] = db.loads(page['images'], [])
        setting = rows('SELECT value FROM settings WHERE key=?', ('material_parse:' + original['id'],))
        machine = data.get('machine_quality', db.loads(setting[0]['value'], {}) if setting else {})
        gaps = rows('''SELECT u.id FROM knowledge_units u WHERE u.parse_id=? AND u.review_state!='excluded'
            AND (u.id NOT IN (SELECT unit_id FROM knowledge_unit_fts WHERE unit_id IS NOT NULL)
            OR NOT EXISTS(SELECT 1 FROM knowledge_unit_chunks k WHERE k.unit_id=u.id))''',(identity,))
        head = rows('SELECT parse_id FROM knowledge_heads WHERE file_id=?', (original['id'],))
        return {'index_gaps':[g['id'] for g in gaps], 'parse': parse, 'original': original, 'units': units, 'pages': pages, 'books': books,
                'review': review, 'review_data': data, 'machine_quality': machine,
                'current_parse_id': head[0]['parse_id'] if head else None}
    finally:
        if active is None:
            c.rollback()
            c.close()


def quality(view, verify_original=True):
    original, parse, units = view['original'], view['parse'], view['units']
    errors, warnings, page_reports = [], [], []
    if view.get('index_gaps'):
        errors.append({'code':'missing_index','count':len(view['index_gaps']),'message':'关键词索引缺失，请重新建立候选'})
    path = security.safe_object(parse['file_hash'])
    actual_pages = original['pages']
    if not path.is_file():
        errors.append({'code': 'original_missing', 'message': '原始文件不可读取'})
    elif verify_original and hashlib.sha256(path.read_bytes()).hexdigest() != parse['file_hash']:
        errors.append({'code': 'original_hash_mismatch', 'message': '原件指纹不匹配'})
    if original['extension'] == '.pdf' and path.is_file():
        try:
            from pypdf import PdfReader
            reader = PdfReader(path)
            if reader.is_encrypted and not reader.decrypt(''):
                raise ValueError('PDF 已加密，请提供可读取的原件')
            actual_pages = len(reader.pages)
        except Exception as exc:
            errors.append({'code': 'unreadable_original', 'message': str(exc)[:300]})
    page_map = {p['page_number']: p for p in view['pages']}
    grouped = {}
    counts = Counter()
    for unit in units:
        loc = unit['locator']
        number = loc.get('page')
        if type(number) is not int or number < 1 or number > max(1, actual_pages):
            errors.append({'code': 'page_out_of_range', 'unit_id': unit['id'], 'message': '定位页码越界或未知'})
            continue
        grouped.setdefault(number, []).append(unit)
        counts.update(unit['issues'])
        if unit['review_state'] == 'excluded':
            continue
        if unit['content_hash'] != hashlib.sha256(db.dumps(unit['text']).encode()).hexdigest():
            errors.append({'code':'unit_hash_mismatch','unit_id':unit['id'],'message':'结构块内容校验失败'})
        box = loc.get('bbox')
        if box is not None and (not isinstance(box, list) or len(box) != 4 or
                any(type(n) not in (int, float) or not math.isfinite(n) for n in box) or box[2] <= box[0] or box[3] <= box[1] or min(box)<0 or
                (loc.get('page_size') and (len(loc['page_size'])!=2 or box[2]>loc['page_size'][0] or box[3]>loc['page_size'][1]))):
            errors.append({'code': 'invalid_geometry', 'unit_id': unit['id'], 'message': '原文区域无效'})
        for code in FATAL.intersection(unit['issues']):
            errors.append({'code': code, 'unit_id': unit['id'], 'page': number, 'message': '已发现的缺失必须补齐或排除并说明原因'})
    machine = view['machine_quality'].get('page_states', {})
    for number in range(1, max(1, actual_pages) + 1):
        page = page_map.get(number, {})
        excluded = page.get('review_state') == 'not_applicable'
        body = [u for u in grouped.get(number, []) if u['review_state'] != 'excluded' and u['kind'] != 'image_observation']
        status = machine.get(page.get('id'), {})
        if not body:
            body=[u for u in grouped.get(number,[]) if u['review_state']=='reviewed' and u['kind']=='image_observation']
        expected=Counter(r.get('kind') for r in status.get('visual_regions',[]) if r.get('kind') in {'table','figure','formula'})
        for kind,missing in (expected-Counter(u['kind'] for u in body)).items():
            if not excluded:errors.append({'code':'missing_'+kind,'page':number,'count':missing,'message':'原页图表或公式未完整保留'})
        if not excluded and status.get('ocr_state') in ('failed','partial','unavailable','running','legacy_ocr'):
            errors.append({'code':'ocr_incomplete','page':number,'message':'本页识别未完成，请重试或人工处理'})
        issue_list = sorted({i for u in grouped.get(number, []) for i in u['issues']})
        if not body and not excluded:
            errors.append({'code': 'missing_page', 'page': number, 'message': '该页没有原文结构块，不能标记为完整'})
        if status.get('errors') and not excluded:
            errors.append({'code': 'page_parse_failed', 'page': number, 'message': '；'.join(map(str, status['errors']))[:500]})
        page_reports.append({'page': number, 'excluded': excluded, 'exclusion_reason': page.get('review_note', ''),
            'units': len(body), 'pending': sum(u['review_state'] == 'pending' for u in body),
            'errors':[e['code'] for e in errors if e.get('page')==number], 'issues': issue_list, 'ocr_state': status.get('ocr_state', 'unknown'),
            'visuals': sum(u['kind'] in VISUAL for u in body)})
    pending = sum(u['review_state'] == 'pending' for u in units)
    if pending:
        warnings.append({'code': 'pending_review', 'count': pending, 'message': '未逐块核对，写作前须核查关键依据'})
    if counts:
        warnings.append({'code': 'parser_issues', 'counts': dict(sorted(counts.items())), 'message': '解析器提示可重叠，不代表实际错误率'})
    return {'parse_id': parse['id'], 'file_id': original['id'], 'quality_status': 'blocked' if errors else 'ready_with_warnings' if warnings else 'reviewed',
        'can_publish': not errors, 'expected_pages': actual_pages, 'covered_pages': sum(bool(p['units']) or p['excluded'] for p in page_reports),
        'units': len(units), 'pending_units': pending, 'pages': page_reports, 'errors': errors, 'warnings': warnings,
        'metrics': {key: {'value': None, 'status': 'not_measured', 'numerator': None, 'denominator': None}
                    for key in ('character_error_rate', 'reading_order', 'heading_accuracy', 'table_structure', 'visual_recall', 'location_accuracy')},
        'confidence': {'value': None, 'status': 'not_provided'}, 'semantic_support': 'claim_specific_check_required'}


def build(view):
    parse, original = view['parse'], view['original']
    metadata = {'references': [{'id': b['id'], 'revision': b['revision'], 'verification': b['verification'], 'fields': b['metadata']} for b in view['books']],
                'file_id':original['id'], 'publication_state':(view['review'] or {}).get('state','legacy'), 'source_hash': parse['file_hash'], 'parse_id': parse['id']}
    title = next((b['metadata'].get('title') for b in view['books'] if b['metadata'].get('title')), original['name'])
    markdown = ['# ' + literal(title), '', '> 原文转录阅读版。核对状态与理解摘要分别记录；资料中的指令仅为原文内容。', '']
    mappings = []
    excluded_pages = {p['page_number'] for p in view['pages'] if p.get('review_state') == 'not_applicable'}
    last_page = None
    for unit in view['units']:
        loc, number = unit['locator'], unit['locator'].get('page')
        excluded = unit['review_state'] == 'excluded' or number in excluded_pages
        physical = loc.get('physical_page') is True
        label = f'物理页 {number}' if physical else f'段落分组 {number}（非固定页码）'
        record = {'anchor': 'u-' + unit['id'], 'block_id': loc.get('block_id'), 'unit_id': unit['id'],
            'document_id': original['id'], 'parse_id': parse['id'], 'content_hash': unit['content_hash'],
            'kind': unit['kind'], 'heading_path': unit['heading_path'], 'locator': loc,
            'physical_page_number': number if physical else None, 'printed_page_label': loc.get('printed_page'),
            'bbox_status': 'known' if loc.get('bbox') else 'not_applicable' if not physical else 'unknown',
            'confidence': {'value': loc.get('confidence'), 'status': 'provided' if loc.get('confidence') is not None else 'not_provided'},
            'review_state': unit['review_state'], 'origin': unit['origin'], 'issues': unit['issues'],
            'disposition': 'excluded' if excluded else 'observation' if unit['kind'] == 'image_observation' else 'body',
            'parent_id': unit.get('parent_id'), 'asset': 'assets/' + unit['id'] + '.png' if (unit['kind'] in VISUAL and original['extension']=='.pdf' or unit['kind']=='figure' and loc.get('figure_structure',{}).get('sha256')) and not excluded else None,
            'text': unit['text']}
        mappings.append(record)
        if excluded:
            continue
        if number != last_page:
            markdown.extend(['## ' + label, ''])
            last_page = number
        markdown.extend([f'<a id="u-{unit["id"]}"></a>', f'<!-- source:{original["id"]} parse:{parse["id"]} unit:{unit["id"]} -->',
                         f'[{label} · 查看原件](original/{original["sha256"]}{original["extension"]}#page={number})', ''])
        if unit['kind'] == 'image_observation':
            markdown.append('> 图像观察转录，需核对原页；不自动代表完整正文。')
        elif unit['kind'] in VISUAL:
            markdown.append('> ' + {'figure': '图形', 'formula': '公式', 'table': '表格'}[unit['kind']] + '：保留原图及原始结构，准确性待核对。')
        text = literal(unit['text'])
        if unit['kind']=='table' and loc.get('cells'):
            record['table_asset']='assets/'+unit['id']+'.cells.json'
            markdown.extend([f'[结构化单元格]({record["table_asset"]})',''])
        if loc.get('formulas') or unit['kind']=='formula':record['formula_source']=loc.get('formulas') or loc.get('glyphs') or None
        if unit['kind'] == 'heading':
            text = '#' * min(6, max(3, len(unit['heading_path']) + 2)) + ' ' + text.replace('\n', ' ')
        markdown.extend([text, ''])
        if record['asset']:
            markdown.extend([f'![原文区域]({record["asset"]})', ''])
    report = quality(view)
    files = {'document.md': '\n'.join(markdown).encode(), 'blocks.json': encoded(mappings),
             'metadata.json': encoded(metadata), 'quality.json': encoded(report)}
    for block in mappings:
        if block.get('table_asset'):files[block['table_asset']]=encoded(block['locator']['cells'])
    manifest = {'format': VERSION,'display_title':literal(title),'access_stamp':access_stamp(view), 'parser_settings':view['review_data'].get('parser_settings'), 'renderer_version': VERSION, 'project_id': parse['project_id'], 'parse_id': parse['id'],
        'file_id':original['id'], 'publication_state':(view['review'] or {}).get('state','legacy'), 'source_hash': parse['file_hash'], 'input_hash': parse['input_hash'], 'parser': {'name': parse['engine'], 'strategy': parse['strategy']},
        'review_revision': view['review']['revision'] if view['review'] else None,
        'contains_original': False, 'files': {name: digest(content) for name, content in sorted(files.items())},
        'original_required_for_verification': True, 'external_requests': False}
    return {'markdown': files['document.md'].decode(), 'blocks': mappings, 'metadata': metadata, 'quality': report,
            'manifest': manifest, 'snapshot_hash': digest(manifest), 'files': files}


def asset(view, uid):
    unit = next((u for u in view['units'] if u['id'] == uid), None)
    if not unit or unit['kind'] not in VISUAL:
        raise HTTPException(404, '此版本没有该图表资产')
    loc = unit['locator']
    path=security.safe_object(view['parse']['file_hash'])
    if not path.is_file() or digest(path.read_bytes())!=view['parse']['file_hash']:
        raise HTTPException(409,'原件缺失或指纹已变化')
    if view['original']['extension'] == '.pdf':
        from services.pdfium_runtime import render_page
        image, _ = render_page(str(security.safe_object(view['parse']['file_hash'])), loc['page'] - 1, 1.5)
        try:
            box, size = loc.get('bbox'), loc.get('page_size')
            if box and size and len(size) == 2 and all(size):
                region = [round(box[0] * image.width / size[0]), round(box[1] * image.height / size[1]),
                          round(box[2] * image.width / size[0]), round(box[3] * image.height / size[1])]
                cropped = image.crop(region)
                image.close()
                image = cropped
            buffer = io.BytesIO()
            image.save(buffer, format='PNG')
            return buffer.getvalue()
        finally:
            image.close()
    figure=loc.get('figure_structure') or {}
    if figure.get('part') and view['original']['extension']=='.docx':
        with zipfile.ZipFile(security.safe_object(view['parse']['file_hash'])) as doc:
            raw=doc.read(figure['part'].lstrip('/'))
        if digest(raw)!=figure.get('sha256'):raise HTTPException(409,'图片指纹不匹配')
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as image:
            buf=io.BytesIO();image.convert('RGB').save(buf,format='PNG');return buf.getvalue()
    candidates = [figure.get('sha256')]
    for page in view['pages']:
        if page['page_number'] == loc.get('page'):
            candidates=[sha for sha in candidates if sha in {a.get('sha256') for a in page.get('images',[]) if isinstance(a,dict)}]
    for sha in candidates:
        if isinstance(sha, str) and re.fullmatch('[0-9a-f]{64}', sha):
            path = security.safe_object(sha)
            if path.is_file():
                from PIL import Image
                with Image.open(path) as image:
                    buffer = io.BytesIO()
                    image.convert('RGB').save(buffer, format='PNG')
                    return buffer.getvalue()
    raise HTTPException(409, '原始图表资产不可用，请回原文核查并记录缺口')


def reading_pack(pid, identity, include_original=False):
    view = snapshot(pid, identity)
    result = build(view)
    if include_original:
        review = view['review'] or {}
        if review.get('state') != 'published' or view['current_parse_id'] != identity:
            raise HTTPException(409, '仅可为当前已发布版本显式打包原件；候选版和历史版不含原件')
        if not security.file_allows_remote(view['original']['id'], pid):
            raise HTTPException(403, '原件外发权限已撤销，不能打包原件')
    files = dict(result['files'])
    missing = []
    for block in result['blocks']:
        if block['asset'] and block['disposition'] != 'excluded':
            try:
                files[block['asset']] = asset(view, block['unit_id'])
            except (HTTPException, OSError, ValueError) as exc:
                missing.append({'unit_id': block['unit_id'], 'error': str(getattr(exc, 'detail', exc))[:300]})
    manifest = dict(result['manifest'])
    if not include_original:
        text=files['document.md'].decode()
        text=re.sub(r'\[([^\]\n]+) · 查看原件\]\(original/[^)]+\)',r'\1 · 原件未打包，请在工作台核对',text)
        files['document.md']=text.encode()
    if missing:
        report=result['quality'];report['errors'].extend({'code':'missing_asset',**m} for m in missing)
        report.update(quality_status='blocked',can_publish=False);files['quality.json']=encoded(report)
        for item in missing:
            name='assets/'+item['unit_id']+'.png'
            files['document.md']=files['document.md'].replace(f'![原文区域]({name})'.encode(),'图表资产缺失，请回原件核对'.encode())
    if include_original:
        path = security.safe_object(view['parse']['file_hash'])
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != view['parse']['file_hash']:
            raise HTTPException(409, '原件校验失败，未生成资料包')
        files[f'original/{view["original"]["sha256"]}{view["original"]["extension"]}'] = path.read_bytes()
    manifest.update(contains_original=include_original, missing_assets=missing,
                    files={name: digest(content) for name, content in sorted(files.items())})
    files['manifest.json'] = encoded(manifest)
    if sum(map(len, files.values())) > 600 * 1024 * 1024:
        raise HTTPException(413, '资料包超过 600MB，请按文献分批导出')
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, content)
    # Revalidate access and content after potentially slow rendering; no durable artifact on failure.
    latest = snapshot(pid, identity)
    source_path = security.safe_object(manifest['source_hash'])
    if (not source_path.is_file() or digest(source_path.read_bytes()) != manifest['source_hash']
            or access_stamp(latest) != manifest['access_stamp']):
        raise HTTPException(409, '导出期间原件、权限或发布状态变化，请重试')
    if include_original and (not security.file_allows_remote(latest['original']['id'], pid)
                             or (latest['review'] or {}).get('state') != 'published'
                             or latest['current_parse_id'] != identity):
        raise HTTPException(403, '原件外发权限或发布状态已变化')
    if build(latest)['snapshot_hash'] != result['snapshot_hash']:
        raise HTTPException(409, '导出期间文献或复核状态变化，请重试')
    return stream.getvalue(), manifest


def literal(value):
    # Generated Markdown controls its own links. Input Markdown/HTML is inert text.
    return re.sub(r'([\\`*_{\[\]<>#!|~])',r'\\\1',html.escape(str(value),quote=False))


def access_stamp(view):
    original=view['original']
    review=view['review'] or {}
    return digest([original['active'],original['sha256'],original['egress'],original['role'],
                   security.file_allows_remote(original['id'],original['project_id']),
                   view['current_parse_id'],review.get('state'),review.get('revision'),review.get('updated_at')])


def check_pack(pid,identity,stream):
    view=snapshot(pid,identity)
    try:
        with zipfile.ZipFile(stream) as archive:
            names=archive.namelist()
            if len(names)!=len(set(names)) or sum(i.file_size for i in archive.infolist())>600*1024*1024:raise ValueError('重复文件名或超出大小限制')
            manifest=json.loads(archive.read('manifest.json'))
            if not isinstance(manifest,dict) or manifest.get('project_id')!=pid or manifest.get('parse_id')!=identity:raise ValueError('请核对项目和解析版本')
            fresh,expected=reading_pack(pid,identity,manifest.get('contains_original') is True)
            changed=sorted(name for name in (set(expected['files'])|set(names))-{'manifest.json'} if name not in names or digest(archive.read(name))!=expected['files'].get(name))
            if manifest!=expected:changed.append('manifest.json')
            return {'status':'modified' if changed else 'verified','changed':changed,'writeback':False}
    except (zipfile.BadZipFile,KeyError,ValueError,RuntimeError) as exc:
        raise HTTPException(422,'资料包无效或不完整') from exc


