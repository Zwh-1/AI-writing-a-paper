"""One geometry-aware native PDF path for import and structured reading."""
import io
import re
from services.pdf_layout import marginalia, reading_order, text_issues


def _lines(page):
    words = page.extract_words(x_tolerance=2, y_tolerance=3, keep_blank_chars=False, use_text_flow=False)
    rows = []
    for word in sorted(words, key=lambda w: (w['top'], w['x0'])):
        row = next((row for row in reversed(rows[-8:]) if abs(row[0]['top'] - word['top']) <= 3), None)
        if row is None:
            rows.append([word])
        else:
            row.append(word)
    lines = []
    for row in rows:
        groups = [[]]
        for word in sorted(row, key=lambda w: w['x0']):
            if groups[-1]:
                previous = groups[-1][-1]
                if word['x0'] - previous['x1'] > max(3 * (word['bottom'] - word['top']), page.width * .035):
                    groups.append([])
            groups[-1].append(word)
        for group in groups:
            text=' '.join(w['text'] for w in group)
            text=re.sub(r'(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff，。；：、（）])','',text)
            lines.append({'text': text,
                          'bbox': [min(w['x0'] for w in group), min(w['top'] for w in group), max(w['x1'] for w in group), max(w['bottom'] for w in group)]})
    return lines


def extract_pdf(data, store_images=False):
    import pdfplumber
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(''):
        raise ValueError('PDF需要打开密码，请解锁后导入；权限限制不等同于需要密码')
    password = '' if reader.is_encrypted else None
    pages = []
    with pdfplumber.open(io.BytesIO(data), password=password) as document:
        for number, page in enumerate(document.pages, 1):
            errors = []
            lines = []
            try:
                lines = _lines(page)
                # Ruled tables are indivisible regions; column inference must
                # not turn their cells into independent newspaper columns.
                for table in page.find_tables():
                    box=table.bbox
                    grid=table.extract()
                    if not grid:continue
                    lines=[line for line in lines if not (box[0]<=(line['bbox'][0]+line['bbox'][2])/2<=box[2] and box[1]<=(line['bbox'][1]+line['bbox'][3])/2<=box[3])]
                    lines.append({'text':'\n'.join(' | '.join(cell or '' for cell in row) for row in grid),'bbox':list(box),'kind':'table'})
            except Exception as error:
                errors.append('版面文字提取失败：' + str(error)[:200])
            assets = []
            if store_images:
                from .security import put_blob
                try:
                    for image in reader.pages[number - 1].images:
                        assets.append({'sha256': put_blob(image.data), 'extension': '.' + image.name.rsplit('.', 1)[-1].lower(), 'name': image.name, 'page': number})
                except Exception as error:
                    errors.append('图片提取失败，保留原页供核对：' + str(error)[:160])
            pages.append({'number': number, 'lines': lines, 'width': page.width, 'height': page.height,
                          'images': assets, 'image_regions':[[image['x0'],image['top'],image['x1'],image['bottom']] for image in page.images],
                          'has_images': bool(page.images), 'has_vectors': bool(page.curves or page.rects), 'errors': errors})
            page.close()
    margins = marginalia(pages)
    for page, removed in zip(pages, margins):
        body = [line for index, line in enumerate(page['lines']) if index not in removed]
        body += [{'text':'[图片区域，需对照原页查看]','bbox':box,'kind':'figure'} for box in page['image_regions']]
        ordered = reading_order(body, page['width'])
        text = ''; blocks = []
        for line in ordered:
            kind=line.get('kind','formula' if re.search(r'[∑∫√∏∂]|\w\s*[=^]\s*\S',line['text']) else 'paragraph')
            box=line['bbox']
            previous=blocks[-1] if blocks else None
            # Wrapped lines in the same column remain one paragraph. A jump
            # to another column, a visual region or a larger gap ends it.
            continuation=bool(previous and kind==previous['kind']=='paragraph'
                and abs(box[0]-previous['bbox'][0])<max(12,box[3]-box[1])
                and 0<box[1]-previous['last_top']<=2*max(1,box[3]-box[1])
                and not text.rstrip().endswith(('。','！','？','.','!','?',':','：')))
            if continuation:
                text+=line['text']+'\n'
                previous.update(end=len(text),bbox=[min(previous['bbox'][0],box[0]),previous['bbox'][1],max(previous['bbox'][2],box[2]),box[3]],last_top=box[1])
            else:
                if text:text+='\n'
                start=len(text);text+=line['text']+'\n'
                blocks.append({'start':start,'end':len(text),'bbox':box,'kind':kind,'last_top':box[1]})
        for block in blocks:block.pop('last_top',None)
        issues = text_issues(text)
        formulas=any(block['kind']=='formula' for block in blocks)
        visual = page['has_images'] or page['has_vectors'] or formulas or len(text.strip()) < 40 or bool(issues) or bool(page['errors'])
        warnings = list(page['errors'])
        if issues:
            warnings.append('PDF 字符映射异常，需 OCR 补识别并对照原页核对')
        if page['has_vectors'] or formulas:
            warnings.append('页面含矢量图形或公式；普通 OCR 无法保证其结构正确，请对照原页或使用公式解析')
        yield {'number': page['number'], 'title': f'第 {page["number"]} 页', 'text': text, 'images': page['images'],
               'notes': '', 'visual': visual, 'native_error': '; '.join(page['errors']) or None,
               'blocks': blocks, 'origin': 'pdf_geometry_order', 'page_size': [page['width'], page['height']],
               'coordinate_system': 'pdf_points_top_left', 'physical_page': True,
               'issues': issues, 'warnings': warnings,
               'excluded_marginalia': [page['lines'][index] for index in sorted(removed)]}
