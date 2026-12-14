"""Check effective paragraph/run properties, not only Normal's declaration."""
import hashlib,re
from docx import Document
from docx.oxml.ns import qn
from .docx_references import paragraph_runs

def check(path,fmt,section_index=None):
    doc=Document(path);components=fmt.get('component_styles') or {};checks=[]
    body={k:fmt[k] for k in ('font','latin_font','font_size','first_line_chars','line_spacing','line_spacing_points','font_color') if k in fmt}
    body.update(components.get('body',{}));section=0;part='body'
    def add(key,actual,expected,location):
        if isinstance(expected,(int,float)) and not isinstance(expected,bool) and isinstance(actual,(int,float)):equal=abs(actual-expected)<.02
        else:equal=actual==expected
        checks.append({'key':key,'actual':actual,'expected':expected,'result':'unknown' if actual is None else 'pass' if equal else 'fail','method':'effective_ooxml_property','location':location})
    def chain(para,run=None):
        result=[]
        if run is not None:result.append(run)
        style=run.style if run is not None else para.style
        seen=set()
        while style is not None and style.style_id not in seen:
            seen.add(style.style_id);result.append(style);style=style.base_style
        if run is not None:
            style=para.style
            while style is not None and 'p:'+style.style_id not in seen:
                seen.add('p:'+style.style_id);result.append(style);style=style.base_style
        result.append(doc.styles['Normal']);return result
    def font_value(para,run,name):
        for obj in chain(para,run):
            if name=='font':
                rpr=obj._element.find(qn('w:rPr'));fonts=rpr.find(qn('w:rFonts')) if rpr is not None else None
                value=fonts.get(qn('w:eastAsia')) if fonts is not None else None
            elif name=='latin_font':value=obj.font.name
            elif name=='font_size':value=obj.font.size.pt if obj.font.size is not None else None
            elif name=='font_color':
                color=obj.font.color;value=str(color.rgb) if color.type is not None and color.rgb is not None else None
            else:value=getattr(obj.font,name,None)
            if value is not None:return value
        return '000000' if name=='font_color' else False if name in ('bold','italic') else None
    def para_value(para,name):
        for obj in [para,*chain(para)]:
            element=obj._element
            if name in ('first_line_chars','left_indent_chars'):
                ppr=element.find(qn('w:pPr'));ind=ppr.find(qn('w:ind')) if ppr is not None else None
                attr='firstLineChars' if name=='first_line_chars' else 'leftChars'
                value=ind.get(qn('w:'+attr)) if ind is not None else None
                if value is not None:return float(value)/100
                physical=obj.paragraph_format.first_line_indent if name=='first_line_chars' else obj.paragraph_format.left_indent
                if physical is not None:
                    runs=list(paragraph_runs(para));size=font_value(para,runs[0],'font_size') if runs else body.get('font_size')
                    if size:return physical.pt/size
                continue
            pf=obj.paragraph_format
            if name=='line_spacing_points':
                value=pf.line_spacing
                if value is not None:return value.pt if hasattr(value,'pt') else float(value)*-1
            elif name=='line_spacing':
                value=pf.line_spacing
                if value is not None:return float(value) if not hasattr(value,'pt') else None
            elif name=='alignment':
                value=pf.alignment
                if value is not None:return {0:'left',1:'center',2:'right',3:'justify'}.get(int(value),str(value))
        return 0 if name in ('first_line_chars','left_indent_chars') else None
    def inspect(para,expected,location):
        if not para.text.strip():return
        for key in ('first_line_chars','left_indent_chars','alignment'):
            if key in expected:add(key,para_value(para,key),expected[key],location)
        key='line_spacing_points' if expected.get('line_spacing_points') else 'line_spacing'
        if expected.get(key) is not None:add(key,para_value(para,key),expected[key],location)
        for index,run in enumerate(paragraph_runs(para)):
            if not run.text.strip():continue
            if expected.get('label_only') and not re.match(r'\s*【?(?:关键词|Keywords|Key words)',run.text,re.I):continue
            keys=['font_size','font_color','bold']
            if re.search(r'[A-Za-z0-9]',run.text):keys.append('latin_font')
            if any(0x3400<=ord(c)<=0x9fff for c in run.text):keys.append('font')
            for key in dict.fromkeys(keys):
                if expected.get(key) is not None:add(key,font_value(para,run,key),expected[key],{**location,'run':index})
    for index,para in enumerate(doc.paragraphs):
        title=para.text.strip();name=para.style.name
        if title in ('摘要','中文摘要'):part='abstract_body'
        elif title.casefold()=='abstract':part='abstract_en_body'
        elif title=='参考文献':part='references_body'
        elif name in ('Heading 1','Paper Chapter Heading') and title not in ('摘要','Abstract','参考文献'):part='body'
        selected=None
        if title in ('摘要','中文摘要'):selected='abstract_heading'
        elif title.casefold()=='abstract':selected='abstract_en_heading'
        elif title=='参考文献':selected='reference_heading'
        elif re.search(r'^Heading [123]$',name):selected='heading_'+name[-1]
        elif name=='Paper Chapter Heading':selected='heading_1'
        elif name=='Title':selected='title'
        elif title.startswith(('【关键词】','关键词：','关键词:')):selected='abstract_keywords'
        elif re.match(r'^(?:【Keywords】|Keywords[:：])',title,re.I):selected='abstract_en_keywords'
        elif re.match(r'^表\s*\d',title):selected='table_caption' if components.get('table_caption') else 'caption'
        elif re.match(r'^图\s*\d',title):selected='figure_caption' if components.get('figure_caption') else 'caption'
        elif name.casefold()=='toc heading' or title=='目录':selected='toc_title'
        elif name.lower().startswith('toc'):selected='toc_'+('1' if '1' in name else '2' if '2' in name else '3')
        elif name=='Paper Table Note':selected='table_note'
        elif any(re.search(r'\bTOC\b',node.text or '') for node in para._p.iter(qn('w:instrText'))):
            checks.append({'key':'toc_field_layout','result':'unknown','method':'effective_ooxml_property','location':{'paragraph':index,'component':'toc'},'reason':'动态目录尚需Word更新并按实际结果段落核对'})
        elif name in ('Normal','Body Text','Paper Body','正文'):selected=part
        if (section_index is None or section>=section_index) and selected:
            expected=components.get(selected,body if selected=='body' else {})
            inspect(para,expected,{'paragraph':index,'component':selected})
            if selected=='abstract_keywords' and components.get('abstract_keyword_terms'):
                terms=components['abstract_keyword_terms']
                for ri,run in enumerate(paragraph_runs(para)):
                    if ri==0 or not run.text.strip():continue
                    for key in ('font','font_size','latin_font'):
                        if key in terms:add('keyword_terms.'+key,font_value(para,run,key),terms[key],{'paragraph':index,'run':ri,'component':'abstract_keyword_terms'})
        if para._p.find(qn('w:pPr')+'/'+qn('w:sectPr')) is not None:section+=1
    table_style=components.get('table_body',{})
    for index,table in enumerate(doc.tables):
        previous=table._tbl.getprevious();near=False
        for _ in range(2):
            if previous is None:break
            text=''.join(t.text or '' for t in previous.iter(qn('w:t')))
            if re.match(r'^表\s*\d',text.strip()):near=True
            previous=previous.getprevious()
        if not near:continue
        if components.get('table_continuation',{}).get('repeat_header'):
            header=table.rows[0]._tr.find(qn('w:trPr')+'/'+qn('w:tblHeader')) if table.rows else None
            add('table.repeat_header',header is not None,True,{'table':index,'component':'table_continuation'})
        borders=table._tbl.tblPr.find(qn('w:tblBorders'))
        for edge in ('top','bottom'):
            if 'outer_rule_points' not in table_style:continue
            item=borders.find(qn('w:'+edge)) if borders is not None else None
            actual=float(item.get(qn('w:sz')))/8 if item is not None and item.get(qn('w:sz')) else None
            add('table.'+edge+'.points',actual,table_style['outer_rule_points'],{'table':index,'component':'table_body'})
        raw_rows=list(table._tbl.tr_lst);header_count=0
        for raw_row in raw_rows:
            marker=raw_row.find(qn('w:trPr')+'/'+qn('w:tblHeader'))
            if marker is None or marker.get(qn('w:val'),'true') in ('0','false','off'):break
            header_count+=1
        for ri,row in enumerate(table.rows):
            for ci,cell in enumerate(row.cells):
                for pi,para in enumerate(cell.paragraphs):inspect(para,{k:v for k,v in table_style.items() if k not in {'bold','alignment','first_line_chars'}},{'table':index,'row':ri,'cell':ci,'paragraph':pi,'component':'table_body'})
        if 'header_rule_points' in table_style:
            if not header_count:add('table.header.points',0,table_style['header_rule_points'],{'table':index,'reason':'missing_contiguous_header'})
            else:
                for ci,cell in enumerate(raw_rows[header_count-1].tc_lst):
                    edge=cell.find(qn('w:tcPr')+'/'+qn('w:tcBorders')+'/'+qn('w:bottom'))
                    try:actual=float(edge.get(qn('w:sz')))/8 if edge is not None and edge.get(qn('w:sz')) and edge.get(qn('w:val'))=='single' else 0
                    except (TypeError,ValueError):actual=0
                    add('table.header.points',actual,table_style['header_rule_points'],{'table':index,'row':header_count-1,'cell':ci})
    if components.get('table_continuation'):
        checks.append({'key':'table.continuation_pagination','result':'unknown','method':'requires_rendered_page_boundary','reason':'跨页续表位置和编号需核对最终分页，不以OOXML重复表头替代分页验证'})
    return {'checks':checks,'pass':sum(c['result']=='pass' for c in checks),'fail':sum(c['result']=='fail' for c in checks),'unknown':sum(c['result']=='unknown' for c in checks),'artifact_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
