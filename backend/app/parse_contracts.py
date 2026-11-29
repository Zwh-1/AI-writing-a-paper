"""Immutable rendition coverage and geometry contracts for document parsing."""
from services.pdfium_runtime import serialized as serialized_pdfium
import io, math, hashlib,re
from . import security

VERSION = 'literature-parse-contract-v3'


def rendition(original):
    raw = security.safe_object(original['sha256']).read_bytes()
    physical = original['extension'].lower() == '.pdf'
    if not physical:
        converted = security.DATA / 'previews' / (original['sha256'] + '-office.pdf')
        if converted.is_file():
            raw = converted.read_bytes(); physical = True
        else:
            return {'id': original['sha256'] + ':structure', 'pages': max(1, original.get('pages') or 1),
                    'physical': False, 'page_sizes': {}, 'blank_pages': []}
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    if reader.is_encrypted and not reader.decrypt(''):
        raise ValueError('无法核对加密原件的真实页数')
    sizes = {}; blanks = []; annotated = []
    for number, page in enumerate(reader.pages, 1):
        width, height = float(page.mediabox.width), float(page.mediabox.height)
        if int(page.get('/Rotate', 0)) % 180: width, height = height, width
        sizes[number] = [width, height]
        # An absent content stream is a provable blank, not an empty OCR response.
        stream = page.get_contents()
        if page.get('/Annots'):annotated.append(number)
        elif stream is None or not stream.get_data().strip():blanks.append(number)
    return {'id': hashlib.sha256(raw).hexdigest(), 'pages': len(reader.pages), 'physical': True,
            'page_sizes': sizes, 'blank_pages': blanks,'annotated_pages':annotated}


def geometry(block):
    box = block.get('bbox'); size = block.get('page_size'); confidence = block.get('confidence')
    if confidence is not None and (isinstance(confidence, bool) or not isinstance(confidence, (int,float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1):
        raise ValueError('解析置信度应为0到1或未知')
    if size is not None and (not isinstance(size, (list,tuple)) or len(size)!=2 or any(isinstance(n,bool) or not isinstance(n,(float,int)) or not math.isfinite(n) or n<=0 for n in size)):
        raise ValueError('解析页尺寸无效')
    if box is not None:
        if not isinstance(box, (list,tuple)) or len(box)!=4 or any(isinstance(n,bool) or not isinstance(n,(float,int)) or not math.isfinite(n) for n in box):
            raise ValueError('解析区域坐标无效')
        if box[0]<0 or box[1]<0 or box[2]<=box[0] or box[3]<=box[1]: raise ValueError('解析区域矩形方向或范围无效')
        if size and (box[2]>size[0]+.5 or box[3]>size[1]+.5): raise ValueError('解析区域超出原页尺寸')
    return block


def coverage(original, blocks):
    source = rendition(original); expected = set(range(1,source['pages']+1))
    present = {block['page'] for block in blocks}
    if not present <= expected: raise ValueError('解析页码超出真实原件范围：'+','.join(map(str,sorted(present-expected))))
    body = {block['page'] for block in blocks if not block.get('excluded_from_body') and block['text'].strip()}
    from . import db
    known={row['page_number']:row['characters'] for row in db.rows('SELECT page_number,length(trim(text)) AS characters FROM pages WHERE file_id=?',(original['id'],))}
    placeholder_pages=set()
    for number in body:
        content=[b for b in blocks if b['page']==number and not b.get('excluded_from_body')]
        if known.get(number,0)>80 and all(re.match(r'^\[(?:图片|图表|公式|矢量)',b['text']) for b in content):placeholder_pages.add(number)
    blank=set(source['blank_pages'])|set(rendered_blank_pages(original,sorted(expected-body-set(source['blank_pages'])-set(source.get('annotated_pages',[])))))
    if not body and expected-blank:raise ValueError('解析结果没有有效正文，保留现有原文版本')
    source['blank_pages']=sorted(blank)
    missing=sorted((expected-body-blank)|placeholder_pages)
    return {'contract':VERSION, 'rendition_id':source['id'], 'expected_pages':source['pages'],
            'body_pages':sorted(body-placeholder_pages),'placeholder_replacements':sorted(placeholder_pages), 'verified_blank_pages':source['blank_pages'], 'missing_pages':missing,
            'complete':not missing, 'page_states':[{'page':n,'state':'placeholder_replaces_known_text' if n in placeholder_pages else 'parsed' if n in body else 'blank' if n in source['blank_pages'] else 'missing'} for n in sorted(expected)],
            'physical':source['physical'], 'page_sizes':source['page_sizes']}

def canonical_geometry(block,ledger):
    box=block.get('bbox');size=block.get('page_size');target=ledger['page_sizes'].get(block['page']) or ledger['page_sizes'].get(str(block['page']))
    system=block.get('coordinate_system');result={'status':'unmapped','provider_bbox':box,'provider_page_size':size,'provider_coordinate_system':system}
    if box and target and system=='pdf_points_top_left':
        geometry({'bbox':box,'page_size':target});result.update(status='mapped',bbox=box,page_size=target,scale=[1,1])
    elif box and size and target and system in ('image_pixels_top_left','normalized_page_top_left'):
        scale=[target[0]/size[0],target[1]/size[1]];result.update(status='mapped',bbox=[box[0]*scale[0],box[1]*scale[1],box[2]*scale[0],box[3]*scale[1]],page_size=target,scale=scale)
    elif not box:result['status']='page_only'
    return result

@serialized_pdfium
def rendered_blank_pages(original,numbers):
    if not numbers:return []
    import pypdfium2 as pdfium
    path=security.safe_object(original['sha256']) if original['extension']=='.pdf' else security.DATA/'previews'/(original['sha256']+'-office.pdf')
    if not path.is_file():return []
    result=[];doc=pdfium.PdfDocument(str(path))
    try:
        for number in numbers:
            page=doc[number-1];bitmap=None;textpage=None;image=None
            try:
                textpage=page.get_textpage()
                if textpage.get_text_bounded().strip():continue
                bitmap=page.render(scale=1);image=bitmap.to_pil().convert('L')
                # Every edge matters. White central body does not prove a
                # title, marginal note or annotation is absent from the page.
                if image.getextrema()==(255,255):result.append(number)
            finally:
                if image is not None:image.close()
                if bitmap is not None:bitmap.close()
                if textpage is not None:textpage.close()
                page.close()
    finally:doc.close()
    return result
