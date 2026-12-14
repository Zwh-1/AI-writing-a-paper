import unicodedata
"""Geometry-first PDF reading with explicit table cells, figures and glyph provenance."""
import io,re
from statistics import median
from collections import Counter
from services.pdf_layout import marginalia,reading_order,text_issues
from services.document_tables import infer_table

PARSER_CONTRACT='pdf-regions-v2'


def _render_page_image(data,number,scale=2.0):
    """Render a vector/text-only PDF page to PNG so the page keeps a real original-image evidence."""
    from .security import put_blob
    import pypdfium2
    document=pypdfium2.PdfDocument(io.BytesIO(data))
    try:
        picture=document[number-1].render(scale=scale).to_pil()
        buffer=io.BytesIO();picture.save(buffer,'PNG')
    finally:
        document.close()
    return {'sha256':put_blob(buffer.getvalue()),'extension':'.png','name':'页面原图-%d.png'%number,'page':number,'rendered':True}


def _lines(page):
    words=page.extract_words(x_tolerance=2,y_tolerance=3,keep_blank_chars=False,use_text_flow=False,extra_attrs=['fontname','size'],return_chars=True)
    for word in words:
        baselines=[page.height-c['matrix'][5] for c in word.get('chars',[]) if c.get('upright') and c.get('matrix')]
        word['baseline']=median(baselines) if baselines else word['bottom']
    typical=median(w['size'] for w in words) if words else 10
    rows=[];small=[]
    for word in sorted(words,key=lambda w:(w['baseline'],w['x0'])):
        if word['size']<typical*.80:small.append(word);continue
        row=next((r for r in reversed(rows[-8:]) if abs(median(w['baseline'] for w in r)-word['baseline'])<=max(2.5,word['size']*.28)),None)
        if row is None:rows.append([word])
        else:row.append(word)
    for word in small:
        target=min(rows,key=lambda r:abs(median(w['baseline'] for w in r)-word['baseline'])) if rows else None
        if target is not None and abs(median(w['baseline'] for w in target)-word['baseline'])<=typical*.8:target.append(word)
        else:rows.append([word])
    lines=[]
    for row in rows:
        groups=[[]]
        for word in sorted(row,key=lambda w:w['x0']):
            if groups[-1]:
                old=groups[-1][-1];gap=word['x0']-old['x1']
                # Ordinary spaces are smaller than a narrow newspaper gutter.
                if gap>max(1.15*min(word['bottom']-word['top'],old['bottom']-old['top']),page.width*.012):groups.append([])
            groups[-1].append(word)
        for group in groups:
            text=' '.join(w['text'] for w in group)
            text=re.sub(r'(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff，。；：、（）])','',text)
            lines.append({'text':text,'bbox':[min(w['x0'] for w in group),min(w['top'] for w in group),max(w['x1'] for w in group),max(w['bottom'] for w in group)],
                          'font_size':median(w['size'] for w in group),'font_name':Counter(w['fontname'] for w in group).most_common(1)[0][0]})
    return lines


def _inside(box,region):
    return region[0]<=(box[0]+box[2])/2<=region[2] and region[1]<=(box[1]+box[3])/2<=region[3]


def _overlap(a,b):
    area=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
    return area/max(1,min((a[2]-a[0])*(a[3]-a[1]),(b[2]-b[0])*(b[3]-b[1])))


def _regions(page,lines):
    candidates=[];warnings=[]
    try:
        for table in page.find_tables():
            grid=table.extract()
            if grid:candidates.append((list(table.bbox),grid,table))
        # Three-line tables have horizontal rules but no vertical separators.
        groups=[]
        for edge in page.horizontal_edges:
            if edge['x1']-edge['x0']<page.width*.13:continue
            group=next((g for g in groups if abs(g[0]['x0']-edge['x0'])<5 and abs(g[0]['x1']-edge['x1'])<5),None)
            if group is None:groups.append([edge])
            else:group.append(edge)
        for group in groups:
            ys=sorted({round(e['top'],1) for e in group});runs=[[]]
            for y in ys:
                if runs[-1] and y-runs[-1][-1]>max(90,page.height*.11):runs.append([])
                runs[-1].append(y)
            for run in runs:
                if len(run)>=3:candidates.append(([min(e['x0'] for e in group),run[0],max(e['x1'] for e in group),run[-1]],None,None))
    except Exception as error:warnings.append('表格检测失败，保留原生文字与原页：'+str(error)[:160])
    accepted=[]
    for box,grid,table in sorted(candidates,key=lambda c:-(c[0][2]-c[0][0])*(c[0][3]-c[0][1])):
        # PDF producers can emit off-page vector rules (e.g. negative slide
        # coordinates). They are not a valid table crop and must not abort the
        # document or swallow the native text as a page-sized false table.
        import math
        bounds=page.bbox
        if (len(box)!=4 or any(not math.isfinite(float(v)) for v in box)
                or box[2]<=box[0] or box[3]<=box[1]
                or box[0]<bounds[0]-1e-6 or box[1]<bounds[1]-1e-6
                or box[2]>bounds[2]+1e-6 or box[3]>bounds[3]+1e-6):
            warnings.append('表格候选区域超出原页或坐标无效，未采用该区域；保留原生文字与原页供核对：'+str(box))
            continue
        box=[max(box[0],bounds[0]),max(box[1],bounds[1]),
             min(box[2],bounds[2]),min(box[3],bounds[3])]
        if any(_overlap(box,r['bbox'])>.75 for r in accepted):continue
        captions=[l for l in lines if re.match(r'^\s*(?:图\s*\d|Fig\.?\s*\d|Figure\s*\d|表\s*\d|Table\s*\d)',l['text'],re.I) and l['bbox'][0]<box[2] and l['bbox'][2]>box[0] and min(abs(l['bbox'][1]-box[3]),abs(l['bbox'][3]-box[1]))<80]
        caption=min(captions,key=lambda l:min(abs(l['bbox'][1]-box[3]),abs(l['bbox'][3]-box[1])))['text'] if captions else ''
        density=sum(bool(c and c.strip()) for row in grid for c in row)/max(1,sum(len(row) for row in grid)) if grid else 1
        plot=bool(re.match(r'^\s*(?:图\s*\d|Fig\.?\s*\d|Figure\s*\d)',caption,re.I)) or bool(grid and density<.30 and len(page.rects)+len(page.curves)>4)
        crop=page.crop(tuple(box));words=crop.extract_words(x_tolerance=2,y_tolerance=3,use_text_flow=False)
        if plot:
            parents=[r for r in page.rects if r.get('fill') and r['x0']<=box[0]+1 and r['x1']>=box[2]-1 and r['top']<=box[1]+1 and r['bottom']>=box[3]-1 and (r['x1']-r['x0'])*(r['bottom']-r['top'])<2.5*(box[2]-box[0])*(box[3]-box[1])]
            if parents:
                parent=max(parents,key=lambda r:(r['x1']-r['x0'])*(r['bottom']-r['top']));box=[parent['x0'],parent['top'],parent['x1'],parent['bottom']]
            from services.chart_geometry import describe_bars
            chart=describe_bars(page,box,lines)
            accepted.append({'kind':'figure','bbox':box,'text':'[图表区域，需对照原页核对]\n'+caption,'figure_structure':{'kind':'chart','caption':caption,'raw_labels':crop.extract_text() or '', 'data_status':'requires_visual_extraction','geometry':chart},'issues':['chart_data_requires_original_review']})
            continue
        structure=infer_table(words,box,caption)
        if structure:
            accepted.append({'kind':'table','bbox':box,'text':structure['text'],'table_structure':structure,'cells':structure['cells'],'issues':['table_header_and_notes_need_review']})
        elif grid and len(grid)>1 and max(map(len,grid))>1 and density>.45:
            text='';cells=[]
            for r,row in enumerate(grid):
                if r:text+='\n'
                for c,value in enumerate(row):
                    if c:text+=' | '
                    start=len(text);text+=value or ''
                    cb=table.rows[r].cells[c] if table and c<len(table.rows[r].cells) else None
                    cells.append({'row':r,'column':c,'text':value or '', 'rowspan':1,'colspan':1,'bbox':list(cb) if cb else None,'start_cp':start,'end_cp':len(text)})
            structure={'schema':'document.table.v1','cells':cells,'rows':len(grid),'columns':max(map(len,grid)),'header_rows':[0],'caption':caption,'verification':'geometry_candidate_requires_original_review'}
            accepted.append({'kind':'table','bbox':box,'text':text,'cells':cells,'table_structure':structure,'issues':['table_header_and_notes_need_review']})
    # Account for vector diagrams without mistaking thin page furniture for figures.
    vector_boxes=[]
    for item in [*page.rects,*page.curves]:
        box=[item['x0'],item['top'],item['x1'],item['bottom']]
        if box[2]-box[0]<12 or box[3]-box[1]<12 or (box[2]-box[0])*(box[3]-box[1])>page.width*page.height*.75:continue
        if any(_overlap(box,r['bbox'])>.6 for r in accepted):continue
        vector_boxes.append(box)
    merged=[]
    for box in vector_boxes:
        near=next((v for v in merged if _overlap(box,v)>.1 or abs(box[3]-v[3])<4),None)
        if near is None:merged.append(list(box))
        else:near[:]=[min(near[0],box[0]),min(near[1],box[1]),max(near[2],box[2]),max(near[3],box[3])]
    for box in merged:
        if any(_overlap(box,r['bbox'])>.6 for r in accepted):continue
        from services.chart_geometry import describe_bars
        chart=describe_bars(page,box,lines)
        accepted.append({'kind':'figure','bbox':box,'text':'[矢量图形区域，需对照原页核对]','preserve_native_text':True,'figure_structure':{'kind':chart.get('kind','vector_diagram'),'geometry':chart,'data_status':'requires_visual_extraction'},'issues':['figure_requires_original_view']})
    return accepted,warnings


def _heading_text(text):
    # Normalize only the navigation key; evidence text and glyphs stay verbatim.
    return ''.join(c for c in unicodedata.normalize('NFKC',text) if unicodedata.category(c) not in ('Co','Cc','Cs')).strip()


def _toc_page(lines,width):
    keys=[re.sub(r'\s+','',_heading_text(line['text'])) for line in lines]
    named=any(k.casefold() in ('contents','tableofcontents','目录') for k in keys)
    split_title='目录' in ''.join(keys[:8])
    right_numbers=sum(bool(re.fullmatch(r'\d{1,4}',key)) and line['bbox'][0]>width*.65 for line,key in zip(lines,keys))
    leaders=sum(bool(re.search(r'(?:\.\s*){3}|…',line['text'])) for line in lines)
    return named or split_title or right_numbers>=4 or leaders>=4


def _classify(line,typical):
    text=_heading_text(line['text']);size=line.get('font_size',typical);bold='bold' in line.get('font_name','').lower()
    if re.match(r'^(?:Table\s*\d|Fig\.?\s*\d|Figure\s*\d|[图表]\s*\d)',text,re.I):return 'caption'
    heading=re.match(r'^(?:\d+(?:\.\d+){0,5}[.、]?\s+\S.{1,100}|[IVX]+\.\s+\S.{1,100}|第.{1,10}[章节].{0,90}|(?:abstract|introduction|methods?|methodology|results?(?:\s+and\s+conclusions?)?|discussion|limitations?|conclusions?(?:\s+and\s+future\s+work)?|references|摘要|绪论|引言|结论|研究方法|实验结果|参考文献))$',text,re.I)
    if len(text)<140 and (heading or size>typical*1.25 or bold and size>=typical and len(text)<80):return 'heading'
    if re.search(r'[∑∫√∏∂]|\w\s*[=^]\s*\S',text):return 'formula'
    return 'paragraph'


def _glyphs(page,line):
    box=line['bbox'];result=[]
    for ch in page.chars:
        if _inside([ch['x0'],ch['top'],ch['x1'],ch['bottom']],box):
            result.append({'text':ch['text'],'bbox':[ch['x0'],ch['top'],ch['x1'],ch['bottom']],'font':ch.get('fontname'),'size':ch.get('size')})
    if result:
        typical=max(g.get('size') or 1 for g in result)
        baselines=[g['bbox'][3] for g in result if (g.get('size') or typical)>=typical*.85]
        base=median(baselines) if baselines else median(g['bbox'][3] for g in result)
        for glyph in result:
            small=(glyph.get('size') or typical)<typical*.85
            glyph['script']='superscript' if small and glyph['bbox'][3]<base-typical*.15 else 'subscript' if small and glyph['bbox'][3]>base+typical*.15 else 'baseline'
    return result


def extract_pdf(data,store_images=False):
    import pdfplumber
    from pypdf import PdfReader
    reader=PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(''):raise ValueError('PDF需要打开密码，请解锁后导入；权限限制不等同于需要密码')
    password='' if reader.is_encrypted else None;pages=[]
    with pdfplumber.open(io.BytesIO(data),password=password) as document:
        for number,page in enumerate(document.pages,1):
            errors=[]
            try:lines=_lines(page)
            except Exception as error:
                errors.append('几何文字提取失败：'+str(error)[:160]);fallback=reader.pages[number-1].extract_text() or ''
                lines=[{'text':fallback,'bbox':[0,0,page.width,page.height],'kind':'paragraph'}] if fallback else []
            regions,warnings=_regions(page,lines)
            lines=[l for l in lines if not any(not r.get('preserve_native_text') and _inside(l['bbox'],r['bbox']) for r in regions)]
            bitmap_boxes=[[im['x0'],im['top'],im['x1'],im['bottom']] for im in page.images]
            for box in bitmap_boxes:
                if not any(_overlap(box,r['bbox'])>.65 for r in regions):regions.append({'kind':'figure','bbox':box,'text':'[图片区域，需对照原页查看]','issues':['figure_requires_original_view']})
            for region in regions:
                box=region['bbox']
                if region['kind']=='figure' and box[3]-box[1]<page.height*.08:
                    if box[3]<page.height*.08:region['section_role']='header'
                    elif box[1]>page.height*.92:region['section_role']='footer'
            typical=median([l['font_size'] for l in lines if l.get('font_size')]) if any(l.get('font_size') for l in lines) else 10
            from .document_context import list_item
            for line in lines:
                if list_item(line['text']):line['block_role']='list_item'
                line.setdefault('kind',_classify(line,typical))
                if line['kind']=='formula':line['glyphs']=_glyphs(page,line)
                containing=[r for r in regions if r['kind']=='figure' and _inside(line['bbox'],r['bbox'])]
                if containing:
                    region=min(containing,key=lambda r:(r['bbox'][2]-r['bbox'][0])*(r['bbox'][3]-r['bbox'][1]))
                    line['block_role']='figure_label';line['containing_figure_bbox']=region['bbox']
                    line.setdefault('issues',[]).append('figure_label_requires_visual_context')
            assets=[]
            if store_images:
                from .security import put_blob
                try:
                    for image in reader.pages[number-1].images:assets.append({'sha256':put_blob(image.data),'extension':'.'+image.name.rsplit('.',1)[-1].lower(),'name':image.name,'page':number})
                except Exception as error:errors.append('图片提取失败，保留原页供核对：'+str(error)[:160])
                if not assets and (regions or page.rects or page.curves):
                    try:assets.append(_render_page_image(data,number,2.0))
                    except Exception as error:errors.append('页面原图渲染失败，保留原页供核对：'+str(error)[:160])
            pages.append({'number':number,'lines':lines,'regions':regions,'width':page.width,'height':page.height,'images':assets,'bitmap_boxes':bitmap_boxes,'has_vectors':bool(page.curves or page.rects),'errors':errors,'warnings':warnings})
            page.close()
    margins=marginalia(pages);headings=[];section_role='front_matter'
    for page,removed in zip(pages,margins):
        body=[line for i,line in enumerate(page['lines']) if i not in removed];is_toc=_toc_page([line for line in body if line.get('block_role')!='figure_label'],page['width'])
        previous_section_role=section_role
        if is_toc:section_role='toc'
        ordered=reading_order([*body,*page['regions']],page['width']);text='';blocks=[]
        for line in ordered:
            value=line['text'];kind=line['kind'];box=line['bbox']
            key=_heading_text(value)
            if line.get('block_role')=='figure_label' and kind=='heading':kind='paragraph'
            if is_toc and kind in ('heading','paragraph','formula'):kind='navigation'
            if section_role=='references' and kind=='heading' and not re.match(r'^(?:\d+(?:\.\d+)*[.、]?\s+|第.{1,10}[章节]|appendix|附录|致谢|biograph|abstract|摘要|introduction|绪论|references|bibliography|参考文献)',key,re.I):kind='reference_entry'
            if kind=='heading':
                match=re.match(r'^(\d+(?:\.\d+)*)[.、]?\s',key);level=min(5,len(match[1].split('.'))) if match else 1
                headings=headings[:level-1]+[value[:240]]
                section_role='references' if re.fullmatch(r'(?:\d+[.、]?\s*)?(?:references|bibliography|参考\s*文献)\s*',key,re.I) else 'toc' if re.fullmatch(r'(?:contents|table of contents|目\s*录)',key,re.I) else 'abstract' if re.match(r'^(?:abstract|摘要)',key,re.I) else 'body'
            previous=blocks[-1] if blocks else None
            height=max(1,box[3]-box[1])
            delta=box[0]-previous['bbox'][0] if previous else 0
            continuation=bool(previous and kind==previous['kind']=='paragraph' and abs(delta)<=max(18,3*height) and delta<=.7*height
                and 0<box[1]-previous['last_top']<=1.8*height and previous.get('section_role')==section_role
                and line.get('block_role') not in ('list_item','figure_label') and previous.get('block_role') not in ('list_item','figure_label'))
            if continuation:
                text+=value+'\n';previous.update(end=len(text),bbox=[min(previous['bbox'][0],box[0]),previous['bbox'][1],max(previous['bbox'][2],box[2]),box[3]],last_top=box[1])
            else:
                if text:text+='\n'
                start=len(text);text+=value+'\n'
                blocks.append({**{k:v for k,v in line.items() if k not in ('text','font_name','font_size')},'kind':kind,'start':start,'end':len(text),'bbox':box,'last_top':box[1],'heading_path':list(headings),'section_role':line.get('section_role') or ('figure_label' if line.get('block_role')=='figure_label' else section_role)})
        for block in blocks:block.pop('last_top',None)
        issues=text_issues(text);visual_regions=[{'kind':b['kind'],'bbox':b['bbox'],'issues':b.get('issues',[]),'start':b['start'],'end':b['end'],**({'figure_structure':b['figure_structure']} if b.get('figure_structure') else {})} for b in blocks if b['kind'] in ('figure','table','formula')]
        warnings=[*page['warnings'],*page['errors']]
        if issues:warnings.append('PDF字符映射异常，需按区域补识别并核对原页')
        if visual_regions:warnings.append('图表和公式按区域保留；文字识别完成不等于结构及含义已核对')
        visual=bool(visual_regions or len(text.strip())<40 or issues or page['errors'])
        if is_toc:section_role=previous_section_role
        yield {'number':page['number'],'title':f'第 {page["number"]} 页','text':text,'images':page['images'],'notes':'','visual':visual,'native_error':'; '.join(page['errors']) or None,
            'blocks':blocks,'origin':'pdf_geometry_order','page_size':[page['width'],page['height']],'coordinate_system':'pdf_points_top_left','physical_page':True,'issues':issues,'warnings':warnings,
            'ocr_required':bool(any(r['kind'] in ('figure','formula') for r in visual_regions) or issues or page['errors'] or len(text.strip())<40),'visual_regions':visual_regions,'parser_contract':PARSER_CONTRACT,'excluded_marginalia':[page['lines'][i] for i in sorted(removed)]}
