import io,re,hashlib,zipfile,shutil,subprocess,sqlite3
from pathlib import Path
from datetime import datetime,timezone
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.shared import Pt,Mm,Inches
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from . import db,documents,reviews
from .config import DATA,DB_PATH
from .security import safe_object,require_project
from .docx_references import citation_link,bookmark_reference,paragraph_runs,navigation_report,ensure_citation_links
DEFAULT_FORMAT={'font':'宋体','latin_font':'Times New Roman','font_size':12,'line_spacing':1.5,'line_spacing_points':None,'alignment':'justify','first_line_chars':2,'margin_top':25,'margin_bottom':25,'margin_left':30,'margin_right':25,'heading_font':'黑体','reference_superscript':True}

def cover_title_text(title,lines=None):
    if lines is None:return title
    if (not isinstance(lines,list) or not 1<=len(lines)<=3
            or any(not isinstance(x,str) or not x or re.search(r'[\x00-\x1f\x7f]',x) for x in lines)
            or ''.join(lines)!=title):
        raise ValueError('封面分行须逐字保留完整题名，最多三行')
    return '\n'.join(lines)

def keyword_soft_wrap(text,terms_per_line):
    if type(terms_per_line) is not int or not 1<=terms_per_line<=8:raise ValueError('关键词每行项数应为1至8')
    parts=re.split(r'([；;])',text)
    for count,index in enumerate(range(1,len(parts),2),1):
        if count%terms_per_line==0 and ''.join(parts[index+1:]).strip() and not parts[index+1].startswith('\n'):
            parts[index]+='\n'
    return ''.join(parts)
def format_config(pid):
    from .paper_format import resolve
    return resolve(pid)['config']
def bibliography_text(meta):
    if meta.get('citation_raw'):return re.sub(r'\s+',' ',str(meta['citation_raw'])).strip()
    authors=meta.get('authors','')
    if isinstance(authors,list): authors='，'.join(authors)
    return f"{authors or '【作者待补】'}. {meta.get('title') or '【题名待补】'}{(' ['+meta['type']+']') if meta.get('type') else ''}. {meta.get('journal') or meta.get('publisher') or ''}, {meta.get('year') or '【年份待补】'}{(', '+str(meta['volume'])) if meta.get('volume') else ''}{(':'+str(meta['pages'])) if meta.get('pages') else ''}.{(' DOI:'+meta['doi']) if meta.get('doi') else ''}"
def field(paragraph,code,result=None):
    begin=OxmlElement('w:fldChar');begin.set(qn('w:fldCharType'),'begin');paragraph.add_run()._r.append(begin)
    instruction=OxmlElement('w:instrText');instruction.set(qn('xml:space'),'preserve');instruction.text=code;paragraph.add_run()._r.append(instruction)
    sep=OxmlElement('w:fldChar');sep.set(qn('w:fldCharType'),'separate');paragraph.add_run()._r.append(sep)
    if result is not None:paragraph.add_run(str(result))
    end=OxmlElement('w:fldChar');end.set(qn('w:fldCharType'),'end');paragraph.add_run()._r.append(end)
def set_font(style,east,latin,size):
    style.font.name=latin;style.font.size=Pt(size)
    fonts=style.element.get_or_add_rPr().get_or_add_rFonts()
    for name,value in (('eastAsia',east),('ascii',latin),('hAnsi',latin),('cs',latin)):fonts.set(qn('w:'+name),value)
    for name in ('asciiTheme','hAnsiTheme','eastAsiaTheme','cstheme'):fonts.attrib.pop(qn('w:'+name),None)
def renderer():
    candidates=[shutil.which('soffice'),r'C:\Program Files\LibreOffice\program\soffice.exe',r'C:\Program Files (x86)\LibreOffice\program\soffice.exe']
    found=next((str(p) for p in candidates if p and Path(p).is_file()),None)
    if found:return found
    from .office_renderer import capabilities
    return 'office-com' if capabilities()['registered_com'] and capabilities()['powershell'] else None
def export_project(pid,options,tid=None,prepared=None):
    from . import delivery_guard
    # Draft exports keep evidence-gap markers for review; strict/final exports
    # produce a submission-ready thesis with no draft meta-discourse.
    submission_ready=bool(options.get('submission_ready',options.get('mode') in ('strict','final')))
    def clean(text):
        return delivery_guard.sanitize_text(text)[0] if submission_ready else text
    cover_supervisor=options.get('cover_supervisor')
    if cover_supervisor is not None and (not isinstance(cover_supervisor,str) or
            not 1<=len(cover_supervisor)<=120 or re.search(r'[\x00-\x1f\x7f]',cover_supervisor)):
        raise ValueError('封面指导教师须为不超过120字的单行纯文本')
    from .export_service import prepare
    prepared=prepared or prepare(pid,options)
    from .export_checks import freeze,check_docx,markdown_document
    writing_report=prepared['writing_report']
    frozen=prepared['snapshot']
    if not prepared.get('attempt_id') and (submission_ready or options.get('mode') in ('strict','final')):
        from .citation_audit import validate_frozen
        validate_frozen(pid,frozen)
    figure_delivery_results=[]
    from .bibliography_format import render as render_reference
    bibliography_version=frozen['settings']['academic_standards:'+pid]['bibliography_version']
    format_bibliography=lambda meta:render_reference(meta,bibliography_version)['text']
    p=frozen['project'];fmt={**DEFAULT_FORMAT,**(frozen['settings'].get('format:'+pid) or {})};sections=frozen['sections'];valid_revisions={x['id'] for x in frozen['revisions'].values()};report_findings=[x for x in frozen['findings'] if not x['revision_id'] or x['revision_id'] in valid_revisions];findings={'findings':report_findings,'summary':{state:sum(x['result']==state for x in report_findings) for state in ('pass','fail','unknown')}}
    from .paper_format import resolve as resolve_format
    format_resolution=resolve_format(pid,package=frozen['package'],settings=frozen['settings'].get('format:'+pid) or {},project=p)
    fmt=format_resolution['config']
    if options.get('mode')=='strict' and format_resolution['conflicts']:raise ValueError('已发布排版规则存在冲突，请先处理后正式导出')
    from .rule_registry import bind_ancestors
    section_formats={s['id']:resolve_format(pid,package=frozen['package'],settings=frozen['settings'].get('format:'+pid) or {},section=bind_ancestors(s,sections=sections),project=p)['config'] for s in sections}
    component_styles={name:dict(values) for name,values in format_resolution.get('components',{}).items()}
    # Custom component settings have already been resolved against rule strength.
    # Reapplying them here would silently override mandatory typography.
    bibliography_hyphenation=component_styles.get('references_body',{}).get('auto_hyphenation') is True
    snapshots=[];refs={};artifacts=frozen['artifacts'];numbering={};md=['# '+p['title'],''];package=frozen['package']
    table_note_changes=[]
    visual_check_reports=[]
    reuse_reports=[]
    for s in sections:
        rev=frozen['revisions'].get(s['id'])
        if rev:
            from .citation_placement import normalize_document_citations
            doc=normalize_document_citations(db.loads(rev['document'],{}))
            from .export_visuals import normalize_notes
            doc,note_changes=normalize_notes(doc,bind_ancestors(s,sections=sections),package,p,artifacts)
            table_note_changes.extend(note_changes)
            snapshots.append({'section':s,'revision':rev,'document':doc})
            for n in documents.nodes(doc):
                if n['type'] in ('figure','table'):
                    attr=n.get('attrs',{});art=artifacts.get(attr.get('assetVersionId') or attr.get('artifactId'))
                    if art:
                        meta=db.loads(art.get('metadata'),{}) if isinstance(art.get('metadata'),str) else art.get('metadata',{}) or {}
                        from .visual_reuse import inspect as inspect_reuse
                        reuse_check=frozen['visual_reuse'][s['id']+':'+attr['nodeId']] if 'visual_reuse' in frozen else inspect_reuse(pid,art['id'],attr.get('assetVersionId'),s['id'])
                        reuse_reports.append({'node_id':attr.get('nodeId'),**reuse_check})
                        if options.get('mode')=='strict' and reuse_check['state']=='failed':
                            raise ValueError('历史图表复用检查未通过：'+art['name'])
                        checks=meta.get('visual_checks')
                        visual_check_reports.append({'section_id':s['id'],'node_id':attr.get('nodeId'),'asset_id':art['id'],
                            'asset_version_id':attr.get('assetVersionId'),'checks':checks,'state':(checks or {}).get('after',{}).get('state','not_run')})
                        if options.get('mode')=='strict':
                            from .visual_quality import assert_adoptable
                            assert_adoptable(meta,art.get('sha256'))
                if n['type']=='citation':
                    rid=n.get('attrs',{}).get('citationId')
                    if rid not in refs:
                        bib=dict(frozen['references'][rid]) if rid in frozen['references'] else None
                        if not bib: raise ValueError('导出存在悬空引用')
                        snapshot=next((c for c in frozen['citations'] if c['revision_id']==rev['id'] and c['node_id']==n.get('attrs',{}).get('nodeId')),None)
                        if snapshot and options.get('reference_metadata','current')=='adopted': bib['metadata']=snapshot['reference_snapshot']
                        refs[rid]=bib;numbering[rid]=len(numbering)+1
    from .figure_standards import DEFAULT as FIGURE_DEFAULT,inventory,resolve_reference,evaluate as evaluate_figures
    figure_policy={**FIGURE_DEFAULT,**(frozen['settings'].get('figure_policy:'+pid) or {}),**component_styles.get('figure_policy',{})}
    figure_policy['_format_hash']=hashlib.sha256(db.dumps({'format':frozen['settings'].get('format:'+pid) or {},'template':frozen['settings'].get('template:'+pid)}).encode()).hexdigest()
    figure_rows=inventory(pid,figure_policy,snapshots,artifacts,section_plan=sections)
    figure_lookup={(r['section_id'],r['node_id']):r for r in figure_rows}
    figure_report=frozen['figure_report'] if 'figure_report' in frozen else evaluate_figures(pid,snapshots,artifacts,figure_policy)
    if options.get('mode')=='strict' and any(x['result'] in ('fail','unknown') for x in figure_report['items']):
        raise ValueError('正式导出前需完成图文说明、配图政策、真实来源和交叉引用核对；请查看论文图表规范检查')
    from .delivery_release import export_paths
    export_id,folder=export_paths(prepared)
    if options.get('section_ids'):
        snapshots=[item for item in snapshots if item['section']['id'] in options['section_ids']]
    # A bibliography that is registered but never cited used to pass silently:
    # refs only contains books actually referenced by the text, so the exported
    # reference list shrank to a handful of entries. Make that measurable and
    # block strict delivery when coverage is too low.
    from .literature_allocation import coverage_report
    bibliography_rows=[{'id':rid} for rid in frozen['references']]
    coverage=coverage_report(bibliography_rows,list(refs.keys()))
    (folder/'文献覆盖报告.json').write_text(db.dumps(coverage),encoding='utf-8')
    min_coverage=float(options.get('min_bibliography_coverage',0.8))
    if frozen.get('citation_audit'):
        (folder/'引用审查报告.json').write_text(db.dumps(frozen['citation_audit']),encoding='utf-8')
    if (submission_ready and not frozen.get('citation_audit') and coverage['coverage_ratio']<min_coverage
            and not options.get('allow_partial_bibliography')):
        raise ValueError('正式导出前需覆盖项目书目：正文仅引用 %d/%d 篇，未引用 %d 篇。'
                         '请重新生成相关章节，或显式设置 allow_partial_bibliography；'
                         '未引用清单见 文献覆盖报告.json。'
                         % (coverage['cited_unique'],coverage['bibliography_total'],coverage['uncovered_count']))
    if frozen.get('graph_wiki',{}).get('objects'):
        (folder/'图谱与Wiki知识使用追溯.json').write_text(db.dumps(frozen['graph_wiki']),encoding='utf-8')
    linked={row['unit_id'] for row in frozen.get('knowledge_links',[])}
    for revision in frozen['revisions'].values():
        for node in documents.nodes(db.loads(revision['document'],{})):linked.update(node.get('attrs',{}).get('knowledgeUnitIds',[]))
    if linked:
        (folder/'原文单元与引用核对记录.json').write_text(db.dumps({'units':{uid:frozen['knowledge_units'][uid] for uid in linked if uid in frozen['knowledge_units']},'citation_links':frozen['knowledge_links'],'claim_checks':[x for x in frozen['knowledge_claim_checks'] if x['unit_id'] in linked],'note':'原文、读取范围及人工记录的冻结快照，不自动证明论断支持性'}),encoding='utf-8')
    reading_ids={row['reading_id'] for row in frozen['citation_reading_links']}
    for revision in frozen['revisions'].values():
        for node in documents.nodes(db.loads(revision['document'],{})):reading_ids.update(node.get('attrs',{}).get('documentReadingIds',[]))
    if reading_ids:
        (folder/'文献阅读范围与用途记录.json').write_text(db.dumps({'readings':{identity:frozen['document_readings'][identity] for identity in reading_ids if identity in frozen['document_readings']},'citation_links':frozen['citation_reading_links'],'human_citation_reviews':frozen['reading_citation_reviews'],'material_usages':frozen['material_usages'],'material_profiles':frozen['material_profiles'],'note':'引用链接保存采用时的原文阅读快照及版本；当前阅读记录单列。阅读覆盖不等于论断支持，资料中的指令仅为原文内容。'}),encoding='utf-8')
    if writing_report:
        (folder/'句子—论断—证据映射.json').write_text(db.dumps(writing_report['sentence_mapping']),encoding='utf-8')
        (folder/'论证覆盖与未决项.json').write_text(db.dumps(writing_report),encoding='utf-8')
        state_row=next(iter(frozen['research_trace'].get('writing_project_state',[])),None)
        source_list=frozen['research_trace'].get('evidence_items',[])
        (folder/'源码与资料版本清单.json').write_text(db.dumps({'selected_state':state_row,'evidence':source_list,'statement':'冻结基线，不代表活动工作目录同一瞬间的状态'}),encoding='utf-8')
    template=frozen['settings'].get('template:'+pid)
    from .paper_frontmatter import resolve as resolve_frontmatter, selected as selected_frontmatter
    frontmatter_policy=resolve_frontmatter(frozen['settings'].get('frontmatter:'+pid))
    frontmatter_originals=selected_frontmatter(frontmatter_policy)
    generated_cover=frontmatter_policy['cover_enabled'] and not frontmatter_policy.get('cover')
    separate_generated_cover=generated_cover and bool(frontmatter_originals)
    preserve=bool(options.get('preserve_template'))
    if cover_supervisor is not None and (preserve or not generated_cover):
        raise ValueError('指导教师字段覆写仅适用于主程序生成的封面')
    if preserve and (not frontmatter_policy['cover_enabled'] or frontmatter_originals):
        raise ValueError('完整模板模式保留模板自带的封面与声明；使用独立文件或关闭封面时，请取消“保留模板”后导出')
    if preserve and not template:raise ValueError('请先上传带正文占位符的学校DOCX模板')
    doc=Document(str(safe_object(template))) if template and not preserve and safe_object(template).exists() else Document()
    # A new paper inherits visual styles, not the template author's identity
    # or python-docx's fixture dates. The frozen project owns its metadata.
    if not preserve:
        doc.core_properties.title=str(p.get('title') or '')[:255]
        doc.core_properties.author=str(db.loads(p.get('brief'),{}).get('author') or '')[:255]
        doc.core_properties.last_modified_by='砚台论文工作台'
        doc.core_properties.created=doc.core_properties.modified=datetime.now(timezone.utc)
    if template and not preserve:
        # Keep template styles, section setup and headers, remove example body text.
        body=doc.element.body
        for child in list(body):
            if child.tag != qn('w:sectPr'): body.remove(child)
    section=doc.sections[0];section.page_height=Mm(297);section.page_width=Mm(210)
    for side in ('top','bottom','left','right'): setattr(section,side+'_margin',Mm(float(fmt['margin_'+side])))
    normal=doc.styles['Normal'];set_font(normal,fmt['font'],fmt['latin_font'],float(fmt['font_size']));normal.paragraph_format.line_spacing=float(fmt['line_spacing']);normal.paragraph_format.space_after=Pt(0)
    if bibliography_hyphenation:
        # Enable Word's own language-aware line breaking only for bibliography
        # prose. Suppression on Normal keeps the opt-in from changing the body.
        for tag,value in (('autoHyphenation','true'),('hyphenationZone','0')):
            setting=doc.settings.element.find(qn('w:'+tag))
            if setting is None:setting=OxmlElement('w:'+tag);doc.settings.element.append(setting)
            setting.set(qn('w:val'),value)
        suppress=normal.element.get_or_add_pPr().find(qn('w:suppressAutoHyphens'))
        if suppress is None:suppress=OxmlElement('w:suppressAutoHyphens');normal.element.get_or_add_pPr().append(suppress)
        suppress.set(qn('w:val'),'1')
    if fmt.get('line_spacing_points'):normal.paragraph_format.line_spacing=Pt(fmt['line_spacing_points'])
    ind=normal.element.get_or_add_pPr().find(qn('w:ind'))
    if ind is None: ind=OxmlElement('w:ind');normal.element.get_or_add_pPr().append(ind)
    ind.set(qn('w:firstLineChars'),str(int(float(fmt['first_line_chars'])*100)))
    for level,size in ((1,16),(2,14),(3,12)):
        set_font(doc.styles[f'Heading {level}'],fmt['heading_font'],fmt['latin_font'],size)
        from docx.shared import RGBColor
        doc.styles[f'Heading {level}'].font.color.rgb=RGBColor(0,0,0)
    doc.styles['Title'].font.color.rgb=RGBColor(0,0,0)
    if not template:
        title_style=doc.styles['Title'];set_font(title_style,fmt['heading_font'],fmt['latin_font'],18)
        title_style.font.bold=True;title_style.font.underline=False
        title_style.paragraph_format.alignment=1;title_style.paragraph_format.first_line_indent=Pt(0)
        title_style.paragraph_format.space_before=Pt(30);title_style.paragraph_format.space_after=Pt(20)
        title_props=title_style.element.get_or_add_pPr()
        for old in list(title_props.findall(qn('w:pBdr'))):title_props.remove(old)
        title_ind=title_props.find(qn('w:ind'))
        if title_ind is None:title_ind=OxmlElement('w:ind');title_props.append(title_ind)
        title_ind.set(qn('w:firstLineChars'),'0')
    def apply_component(paragraph,component,style=False,runs=None):
        values=dict(component_styles.get(component,{}))
        if not values:return
        if component.startswith(('heading_','toc_')) or component.endswith('_heading'):values.setdefault('first_line_chars',0)
        paragraph_format=paragraph.paragraph_format
        if 'alignment' in values:paragraph_format.alignment={'left':0,'center':1,'right':2,'justify':3}[values['alignment']]
        if values.get('line_spacing_points'):paragraph_format.line_spacing=Pt(values['line_spacing_points'])
        if values.get('page_break_before'):paragraph_format.page_break_before=True
        size=values.get('font_size',fmt['font_size'])
        if 'left_indent_chars' in values:paragraph_format.left_indent=Pt(size*values['left_indent_chars'])
        if 'first_line_chars' in values:
            props=paragraph._element.get_or_add_pPr() if not style else paragraph.element.get_or_add_pPr()
            ind=props.find(qn('w:ind'))
            if ind is None:ind=OxmlElement('w:ind');props.append(ind)
            ind.set(qn('w:firstLineChars'),str(int(values['first_line_chars']*100)))
        if 'hanging_chars' in values:
            props=paragraph._element.get_or_add_pPr() if not style else paragraph.element.get_or_add_pPr()
            ind=props.find(qn('w:ind'))
            if ind is None:ind=OxmlElement('w:ind');props.append(ind)
            if values['hanging_chars']:
                for name in ('firstLine','firstLineChars'):ind.attrib.pop(qn('w:'+name),None)
                ind.set(qn('w:hangingChars'),str(round(values['hanging_chars']*100)))
                ind.set(qn('w:hanging'),str(round(size*values['hanging_chars']*20)))
            else:
                for name in ('hanging','hangingChars'):ind.attrib.pop(qn('w:'+name),None)
        line=values.get('line_spacing_points',size*float(fmt['line_spacing']))
        for key in ('space_before','space_after'):
            if key+'_lines' in values:setattr(paragraph_format,key,Pt(line*values[key+'_lines']))
        selected_runs=[] if style else paragraph_runs(paragraph) if runs is None else runs
        fonts=[paragraph.font] if style else [run.font for run in selected_runs]
        for font in fonts:
            if 'font_size' in values:font.size=Pt(values['font_size'])
            if 'bold' in values:font.bold=values['bold']
            if 'latin_font' in values:font.name=values['latin_font']
            if 'font_color' in values:
                from docx.shared import RGBColor
                font.color.rgb=RGBColor.from_string(values['font_color'])
        if 'font' in values:
            elements=[paragraph.element] if style else [run._r for run in selected_runs]
            for element in elements:element.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),values['font'])
    for level in (1,2,3):apply_component(doc.styles[f'Heading {level}'],'heading_'+str(level),style=True)
    for level in (1,2,3):
        # Word's TOC field binds the built-in internal style name "toc 1".
        # A separate custom "TOC 1" style does not govern generated rows.
        from .format_sections import canonical_toc_style
        toc_style=canonical_toc_style(doc,level)
        apply_component(toc_style,'toc_'+str(level),style=True)
    from .format_sections import toc_styles
    toc_styles(doc,210-float(fmt['margin_left'])-float(fmt['margin_right']),fmt,component_styles)
    apply_component(doc.styles['TOC Heading'],'toc_title',style=True)
    if not template:apply_component(doc.styles['Title'],'title',style=True)
    if not preserve and generated_cover:
        from .format_sections import balanced_cover_title
        cover_text=cover_title_text(p['title'],options.get('cover_title_lines'))
        if options.get('cover_title_lines') is None:
            cover_text=balanced_cover_title(cover_text,210-float(fmt['margin_left'])-float(fmt['margin_right']),
                float(component_styles.get('title',{}).get('font_size',18)))
        title_paragraph=doc.add_heading(cover_text,0)
        for old in list(title_paragraph._p.get_or_add_pPr().findall(qn('w:pBdr'))):title_paragraph._p.get_or_add_pPr().remove(old)
        brief=db.loads(p['brief'],{})
        if cover_supervisor is not None:brief['supervisor']=cover_supervisor
        for label,key in [('作者','author'),('学校','school'),('专业','major'),('指导教师','supervisor')]:
            if brief.get(key):apply_component(doc.add_paragraph(label+'：'+str(brief[key])),'cover_fields')
        cover_note=options.get('cover_note')
        if cover_note is not None and (not isinstance(cover_note,str) or len(cover_note)>200 or re.search(r'[\x00-\x1f\x7f]',cover_note)):raise ValueError('封面说明须为不超过200字的单行纯文本')
        doc.add_paragraph(cover_note if cover_note is not None else '稿件用途：'+options.get('mode','draft')+'；未决事项请查看随附报告。')
        if separate_generated_cover:
            cover_bytes=io.BytesIO();doc.save(cover_bytes)
            frontmatter_originals.insert(0,('generated_cover',cover_bytes.getvalue()))
            for child in list(doc.element.body):
                if child.tag!=qn('w:sectPr'):doc.element.body.remove(child)
    # An explicit revision profile can refine published rules without rewriting
    # their historical snapshots or claiming a temporary choice is a school rule.
    document_policy={**component_styles.get('document',{}),**(fmt.get('document_policy') or {})}
    native_numbering=document_policy.get('heading_numbering')=='native_multilevel'
    heading_number_id=None
    if native_numbering:
        from .format_sections import native_heading_numbering
        heading_number_id=native_heading_numbering(doc)
    chapter_style='Heading 1'
    if document_policy.get('chapter_headers') and not preserve:
        chapter_style='Paper Chapter Heading'
        if chapter_style not in doc.styles:
            style=doc.styles.add_style(chapter_style,WD_STYLE_TYPE.PARAGRAPH);style.base_style=doc.styles['Heading 1']
            outline=OxmlElement('w:outlineLvl');outline.set(qn('w:val'),'0');style.element.get_or_add_pPr().append(outline)
    separate_frontmatter=not preserve and bool(document_policy.get('frontmatter_numbering'))
    if separate_frontmatter:
        from docx.enum.section import WD_SECTION
        from .format_sections import numbering as set_numbering,new_numbered_section
    if not preserve and generated_cover and not separate_generated_cover:
        if separate_frontmatter:
            # A hidden cover page numbered zero avoids an inserted parity blank
            # when the next section restarts at Roman I with odd/even headers.
            set_numbering(doc.sections[-1],'decimal',0)
            front_section=new_numbered_section(doc)
            set_numbering(front_section,document_policy['frontmatter_numbering'])
        else:doc.add_page_break()
    def display_title(section):
        title=section['title']
        if native_numbering and section['kind'] not in ('abstract','abstract_en'):
            from .format_sections import heading_text
            return heading_text(title)
        if document_policy.get('heading_numbering')=='arabic_space' and section['kind'] not in ('abstract','abstract_en'):
            from .figure_standards import _chinese_number
            match=re.match(r'^\s*第([一二两三四五六七八九十零\d]+)章\s*[、.．]?\s*(.*)$',title)
            if match:return str(_chinese_number(match[1]))+' '+match[2]
        return title
    def directories():
        has_directory=False
        if options.get('include_toc',True):
            doc.add_paragraph('目录',style='TOC Heading')
            entries=[display_title(x['section'])+'　页码待更新' for x in snapshots if not(component_styles.get('toc',{}).get('exclude_abstract') and x['section']['kind'] in ('abstract','abstract_en'))]
            field(doc.add_paragraph(),' TOC \\o "1-3" \\h \\z \\u ','\n'.join(entries));has_directory=True
        if figure_policy['include_directory']:
            for node_kind,title_text,sequence_name in (('figure','插图目录','Figure'),('table','表格目录','Table')):
                entries=[r for r in figure_rows if r['kind']==node_kind]
                if not entries:continue
                if has_directory:doc.add_page_break()
                doc.add_paragraph(title_text,style='TOC Heading')
                field(doc.add_paragraph(),' TOC \\h \\z \\c "'+sequence_name+'" ','\n'.join(r['label']+' '+(r['caption'] or '【题名待补】')+'　页码待更新' for r in entries));has_directory=True
        return has_directory
    from .ooxml_preserve import author_year_labels,add_footnotes,omml
    citation_style=options.get("citation_style","numeric")
    if citation_style not in ("numeric","author_year"):raise ValueError("引用样式无效")
    year_labels=author_year_labels(refs);footnotes={}
    fig_count=0;table_count=0;active_sid=None;sequences=set();bookmark_count=500000000
    def figure_caption(node,default=''):
        nonlocal bookmark_count
        from .paper_tables import add_caption
        from .documents import normalize_workflow_terms
        attrs=node.get('attrs',{});row=figure_lookup.get((active_sid,attrs.get('nodeId')))
        if not row:
            paragraph=add_caption(doc,clean(normalize_workflow_terms(attrs.get('caption') or default)))
            apply_component(paragraph,'caption');apply_component(paragraph,'table_caption' if node['type']=='table' else 'figure_caption')
            return paragraph
        paragraph=add_caption(doc,'');name='Figure' if node['type']=='figure' else 'Table'
        bookmark_count+=1;start=OxmlElement('w:bookmarkStart');start.set(qn('w:id'),str(bookmark_count));start.set(qn('w:name'),row['bookmark']);paragraph._p.append(start)
        prefix=('图' if node['type']=='figure' else '表')+(' ' if figure_policy['caption_space'] else '')
        if figure_policy['numbering']=='chapter' and row['chapter'] and not native_numbering:prefix+=str(row['chapter'])+'-'
        paragraph.add_run(prefix)
        if figure_policy['numbering']=='chapter' and row['chapter'] and native_numbering:
            field(paragraph,' STYLEREF 1 \\n ',row['chapter'])
            paragraph.add_run('-')
        key=(name,row['chapter'] if figure_policy['numbering']=='chapter' else None)
        reset=' \\r 1' if key not in sequences and figure_policy['numbering']=='chapter' else ''
        field(paragraph,' SEQ '+name+reset+' \\* ARABIC ',row['index']);sequences.add(key)
        end=OxmlElement('w:bookmarkEnd');end.set(qn('w:id'),str(bookmark_count));paragraph._p.append(end)
        paragraph.add_run(' '+clean(normalize_workflow_terms(attrs.get('caption') or default or '')))
        apply_component(paragraph,'caption')
        apply_component(paragraph,'table_caption' if node['type']=='table' else 'figure_caption')
        return paragraph
    def inline(par,n):
        typ=n.get('type');attrs=n.get('attrs',{})
        if typ=='text':
            from .documents import normalize_workflow_terms
            run=par.add_run(clean(normalize_workflow_terms(n.get('text',''))));marks={m['type'] for m in n.get('marks',[])};run.bold='bold' in marks;run.italic='italic' in marks;run.font.strike='strike' in marks
            run.underline='underline' in marks
            if 'superscript' in marks:run.font.superscript=True
            if 'subscript' in marks:run.font.subscript=True
            if 'code' in marks:run.font.name='Consolas'
        elif typ=='inlineFormula':
            from .math_office import convert
            par._p.append(omml(attrs.get('omml') or convert(attrs.get('latex') or attrs.get('expression',''))))
        elif typ=='citation':
            rid=attrs.get('citationId')
            label=('（'+year_labels[rid]+'）') if citation_style=='author_year' else ('['+str(numbering[rid])+']')
            citation_link(par,rid,label,citation_style=='numeric' and bool(fmt['reference_superscript']))
        elif typ=='footnote':
            identifier=100000+len(footnotes);footnotes[identifier]=attrs.get('noteText','');run=par.add_run();run.font.superscript=True;reference=OxmlElement('w:footnoteReference');reference.set(qn('w:id'),str(identifier));run._r.append(reference)
        elif typ=='hardBreak': par.add_run().add_break()
        elif typ=='crossReference':
            target=resolve_reference(figure_rows,attrs,active_sid)
            if target:field(par,' REF '+target['bookmark']+' \\h ',target['label'])
            else:par.add_run('【图表引用失效】')
        else:
            for ch in n.get('content',[]): inline(par,ch)
    def format_paragraph(paragraph,heading=False,cell=False):
        current=section_formats.get(active_sid,fmt)
        if not heading:paragraph.paragraph_format.line_spacing=Pt(current['line_spacing_points']) if current.get('line_spacing_points') else float(current['line_spacing'])
        if not heading and current.get('alignment'):paragraph.paragraph_format.alignment={'left':0,'center':1,'right':2,'justify':3}[current['alignment']]
        if not heading:
            ind=paragraph._p.get_or_add_pPr().find(qn('w:ind'))
            if ind is None:ind=OxmlElement('w:ind');paragraph._p.get_or_add_pPr().append(ind)
            ind.set(qn('w:firstLineChars'),str(0 if cell else int(float(current['first_line_chars'])*100)))
            for run in paragraph_runs(paragraph):
                run.font.size=Pt(float(current['font_size']))
                if run.font.name!='Consolas':run.font.name=current['latin_font']
                run._r.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'),current['font'])
            section_kind=next((s['kind'] for s in sections if s['id']==active_sid),None)
            key='abstract_keywords' if section_kind=='abstract' else 'abstract_en_keywords' if section_kind=='abstract_en' else None
            if key and component_styles.get(key) and paragraph.runs:
                first=paragraph.runs[0];match=re.match(r'\s*【?(?:关键词|Keywords|Key words)】?[:：]?',first.text,re.I)
                if match:
                    if match.end()<len(first.text):
                        from copy import deepcopy
                        from docx.text.run import Run
                        remainder=Run(deepcopy(first._r),paragraph);remainder.text=first.text[match.end():];first._r.addnext(remainder._r)
                    label='【Keywords】' if section_kind=='abstract_en' else '【关键词】'
                    first.text=label if component_styles[key].get('label_brackets') else match[0]
                    apply_component(paragraph,key,runs=[first])
                    if section_kind=='abstract' and component_styles.get('abstract_keyword_terms'):
                        apply_component(paragraph,'abstract_keyword_terms',runs=list(paragraph_runs(paragraph))[1:])
                    if section_kind=='abstract' and options.get('chinese_keyword_terms_per_line') is not None and len(paragraph.runs)==2:
                        remainder=paragraph.runs[1]
                        remainder.text=keyword_soft_wrap(remainder.text,options['chinese_keyword_terms_per_line'])
                        if 'alignment' not in component_styles[key]:paragraph.paragraph_format.alignment=0
    def block(node,list_style=None,keep_next=False):
        nonlocal fig_count,table_count
        typ=node['type'];attrs=node.get('attrs',{})
        if typ in ('bulletList','orderedList'):
            children=node.get('content',[])
            for index,child in enumerate(children):block(child,'List Number' if typ=='orderedList' else 'List Bullet',index<len(children)-1)
        elif typ=='listItem':
            for child in node.get('content',[]):block(child,list_style,keep_next)
        elif typ=='codeBlock':
            para=doc.add_paragraph()
            para.paragraph_format.first_line_indent=Pt(0)
            run=para.add_run(documents.plain(node))
            run.font.name='Consolas';run.font.size=Pt(10)
        elif typ=='blockquote':
            for child in node.get('content',[]):
                if child['type']=='paragraph':
                    para=doc.add_paragraph(style='Quote');inline(para,child);format_paragraph(para)
                else:block(child,list_style,keep_next)
        elif typ in ('paragraph','heading'):
            heading_level=min(max(int(attrs.get('level',2)),1),3)
            para=doc.add_paragraph(style=f"Heading {heading_level}" if typ=='heading' else list_style)
            if typ=='heading' and native_numbering:
                from .format_sections import heading_text,number_heading
                para.add_run(heading_text(documents.plain(node),heading_level))
                number_heading(para,heading_number_id,heading_level)
                apply_component(para,'heading_'+str(heading_level))
            else:inline(para,node)
            format_paragraph(para,typ=='heading')
            if typ=='heading':apply_component(para,'heading_'+str(heading_level))
            if list_style:para.paragraph_format.keep_with_next=keep_next
        elif typ=='table':
            from .paper_tables import style_three_line,add_caption,unindent,header_row_count
            from .paper_tables import table_column_widths
            table_count+=1
            figure_caption(node,'【表题待补】')
            rows=node.get('content',[]);cols=max((sum(max(1,int(c.get('attrs',{}).get('colspan',1))) for c in r.get('content',[])) for r in rows),default=1);table=doc.add_table(rows=len(rows),cols=cols);table.style='Normal Table'
            from docx.enum.table import WD_TABLE_ALIGNMENT,WD_CELL_VERTICAL_ALIGNMENT
            table.alignment=WD_TABLE_ALIGNMENT.CENTER;table.autofit=False
            available_width_mm=210-float(fmt['margin_left'])-float(fmt['margin_right'])
            widths_mm=table_column_widths(rows,cols,available_width_mm,attrs.get('columnWidths'),
                float(attrs.get('fontSize') or component_styles.get('table_body',{}).get('font_size') or fmt['font_size']))
            for col,col_width in zip(table.columns,widths_mm):col.width=Mm(col_width)
            for table_row in table.rows:
                for cell,col_width in zip(table_row.cells,widths_mm):cell.width=Mm(col_width)
            if table.rows and component_styles.get('table_continuation',{}).get('repeat_header'):
                header=OxmlElement('w:tblHeader');header.set(qn('w:val'),'true');table.rows[0]._tr.get_or_add_trPr().append(header)
            occupied=set()
            for i,row in enumerate(rows):
                j=0
                for source_cell in row.get('content',[]):
                    while (i,j) in occupied:j+=1
                    cell_attrs=source_cell.get('attrs',{});cs=max(1,int(cell_attrs.get('colspan',1)));rs=max(1,int(cell_attrs.get('rowspan',1)))
                    if j+cs>cols or i+rs>len(rows):raise ValueError('表格合并范围超出实际行列')
                    target=table.cell(i,j)
                    if cs>1 or rs>1:target=target.merge(table.cell(i+rs-1,j+cs-1))
                    occupied.update((r,c) for r in range(i,i+rs) for c in range(j,j+cs))
                    target.text='';target.vertical_alignment=WD_CELL_VERTICAL_ALIGNMENT.CENTER
                    blocks=source_cell.get('content',[])
                    for k,part in enumerate(blocks):
                        paragraph=target.paragraphs[0] if k==0 else target.add_paragraph()
                        inline(paragraph,part);format_paragraph(paragraph,cell=True)
                        if source_cell['type']=='tableHeader':
                            for run in paragraph_runs(paragraph):run.bold=True
                    j+=cs
                if any(c['type']=='tableHeader' for c in row.get('content',[])):
                    header=OxmlElement('w:tblHeader');header.set(qn('w:val'),'true');table.rows[i]._tr.get_or_add_trPr().append(header)
            table_format=component_styles.get('table_body',{})
            # Thesis tables use the three-line book style by default; a full
            # grid is only kept when a node explicitly asks for it. The old
            # default produced fully gridded tables in the delivered docx.
            if attrs.get('tableStyle')!='grid':
                style_three_line(table,table_format.get('outer_rule_points',1.5),table_format.get('header_rule_points',.75),
                    header_rows=header_row_count(rows),
                    font_size=float(attrs.get('fontSize') or table_format.get('font_size') or 10.5),
                    page_height_mm=297-float(fmt['margin_top'])-float(fmt['margin_bottom']))
            for row_index,table_row in enumerate(table.rows):
                for column_index,table_cell in enumerate(table_row.cells):
                    for paragraph in table_cell.paragraphs:
                        apply_component(paragraph,'table_body')
                        from .paper_tables import wrap_technical_cell
                        wrap_technical_cell(paragraph,float(table_cell.width)/36000,
                            float(attrs.get('fontSize') or table_format.get('font_size') or fmt['font_size']))
                        if attrs.get('fontSize'):
                            for run in paragraph_runs(paragraph):run.font.size=Pt(float(attrs['fontSize']))
                        if attrs.get('bodyAlignment') and row_index>0:paragraph.alignment={'left':0,'center':1,'right':2,'justify':3}[attrs['bodyAlignment']]
            from .table_continuation import continuation_breaks,split_word
            breaks=continuation_breaks(rows,widths_mm,attrs.get('pageBreakRows'),
                page_height_mm=297,top_margin_mm=float(fmt['margin_top']),bottom_margin_mm=float(fmt['margin_bottom']),
                font_size=float(attrs.get('fontSize') or table_format.get('font_size') or fmt['font_size']),line_spacing=float(fmt['line_spacing']),
                three_line=attrs.get('tableStyle')!='grid')
            if breaks:
                entry=figure_lookup.get((active_sid,attrs.get('nodeId')))
                table=split_word(doc,table,rows,breaks,
                    ((entry['label']+' ') if entry else '')+(attrs.get('caption') or '【表题待补】'))
            if attrs.get('note'):
                from .paper_tables import keep_note_with_table
                keep_note_with_table(table)
                from .documents import normalize_workflow_terms
                if 'Paper Table Note' not in doc.styles:
                    note_style=doc.styles.add_style('Paper Table Note',WD_STYLE_TYPE.PARAGRAPH)
                    note_style.base_style=doc.styles['Normal']
                note=doc.add_paragraph('注：'+clean(normalize_workflow_terms(attrs['note'])),style='Paper Table Note');unindent(note)
        elif typ=='figure':
            aid=attrs.get('artifactId');artifact=artifacts.get(attrs.get('assetVersionId') or aid)
            if not artifact or not artifact['sha256']: raise ValueError('图片资源缺失')
            try:
                from PIL import Image
                from .export_visuals import representation,placed_width
                generated=representation(artifact,attrs)
                metadata=db.loads(artifact.get('metadata'),{}) if isinstance(artifact.get('metadata'),str) else artifact.get('metadata',{}) or {}
                if generated:
                    metadata=generated['metadata'];image_input=io.BytesIO(generated['png'])
                    (folder/('图-'+str(attrs.get('assetVersionId') or aid)+'.png')).write_bytes(generated['png'])
                else:image_input=safe_object(artifact['sha256'])
                with Image.open(image_input) as image:iw,ih=image.size
                if generated:
                    image_input.seek(0)
                    from .visual_quality import output_check
                    export_check=output_check(metadata,generated['png'])
                    visual_check_reports.append({'section_id':active_sid,'asset_id':artifact['id'],
                        'scope':'export_representation','state':export_check['state'],'checks':{'after':export_check}})
                    if options.get('mode')=='strict' and export_check['state']=='failed':
                        raise ValueError('导出图片的生成后检查未通过')
                image_height=297-float(fmt['margin_top'])-float(fmt['margin_bottom'])-20
                width=placed_width(metadata,(iw,ih),210-float(fmt['margin_left'])-float(fmt['margin_right']),image_height)
                from .visual_delivery import quality as measure_figure
                figure_delivery_results.append({'artifact_id':artifact['id'],'section_id':active_sid,
                    **measure_figure({**metadata,'width':iw},width),
                    **({'representation':generated['provenance']} if generated else {})})
                shape=doc.add_picture(image_input if generated else str(image_input),width=Mm(width))
                svg_hash=attrs.get('svgSha256') or metadata.get('svg_sha256')
                if generated or svg_hash:
                    from .docx_vector import attach_svg
                    attach_svg(doc,shape,generated['svg'] if generated else safe_object(svg_hash).read_bytes())
                from .paper_tables import unindent
                picture=doc.paragraphs[-1];picture.alignment=1;unindent(picture);picture.paragraph_format.keep_with_next=True
                from docx.enum.text import WD_LINE_SPACING
                # An inherited exact body line clips tall inline drawings in
                # LibreOffice even after a Word save. Reserve the actual height.
                picture.paragraph_format.line_spacing=Pt(float(shape.height)/12700+3)
                picture.paragraph_format.line_spacing_rule=WD_LINE_SPACING.AT_LEAST
            except Exception as e: raise ValueError('图片格式不能导出，请使用PNG/JPEG') from e
            fig_count+=1
            from .paper_tables import add_caption
            caption=figure_caption(node,artifact['name']);caption.paragraph_format.keep_with_next=False
        elif typ=='formula':
            para=doc.add_paragraph()
            if attrs.get('omml'):para._p.append(omml(attrs['omml']))
            elif attrs.get('latex') or attrs.get('expression'):
                from .math_office import convert
                para._p.append(omml(convert(attrs.get('latex') or attrs.get('expression'))))
            else:
                math=OxmlElement('m:oMath');run=OxmlElement('m:r');t=OxmlElement('m:t');t.text=attrs.get('expression','');run.append(t);math.append(run);para._p.append(math)
        else:
            for ch in node.get('content',[]): block(ch)
    def render_section(item):
        nonlocal active_sid
        active_sid=item['section']['id']
        s=item['section'];parents={x['id']:x.get('parent_id') for x in sections};level=1;parent=parents.get(s['id']);seen=set()
        while parent and parent not in seen:seen.add(parent);level+=1;parent=parents.get(parent)
        heading_name='abstract_heading' if s['kind']=='abstract' else 'abstract_en_heading' if s['kind']=='abstract_en' else 'heading_'+str(min(level,3))
        if s['kind'] in ('abstract','abstract_en') and component_styles.get('toc',{}).get('exclude_abstract'):
            if 'Abstract Heading' not in doc.styles:
                style=doc.styles.add_style('Abstract Heading',WD_STYLE_TYPE.PARAGRAPH);style.base_style=doc.styles['Heading 1'];style.paragraph_format.page_break_before=False
                outline=OxmlElement('w:outlineLvl');outline.set(qn('w:val'),'9');style.element.get_or_add_pPr().append(outline)
            heading=doc.add_paragraph(display_title(s),style='Abstract Heading')
        else:heading=doc.add_heading(display_title(s),min(level,3))
        if s['kind'] not in ('abstract','abstract_en') and level==1:heading.style=doc.styles[chapter_style]
        if native_numbering and s['kind'] not in ('abstract','abstract_en'):
            from .format_sections import number_heading
            number_heading(heading,heading_number_id,min(level,3))
        apply_component(heading,heading_name)
        if body_items and s['id']==body_items[0]['section']['id'] and (not preserve or separate_frontmatter or has_directory):heading.paragraph_format.page_break_before=False
        md.extend(['#'*min(level+1,6)+' '+display_title(s),'',markdown_document(item['document'],figure_rows,s['id']),''])
        for node in item['document'].get('content',[]): block(node)
    front=[item for item in snapshots if item['section']['kind'] in ('abstract','abstract_en')]
    body_items=[item for item in snapshots if item['section']['kind'] not in ('abstract','abstract_en')]
    for item in front:render_section(item)
    if front:doc.add_page_break()
    has_directory=directories()
    if separate_frontmatter:
        body_section=new_numbered_section(doc);set_numbering(body_section,document_policy.get('body_numbering','decimal'))
        from .format_sections import body_headers
        body_headers(doc,body_section,{**document_policy,'chapter_style':chapter_style},p['title'],field,display_title(body_items[0]['section']) if body_items else '')
    elif has_directory:doc.add_page_break()
    for item in body_items:render_section(item)
    bibliography_heading=doc.add_heading('参考文献',1);bibliography_heading.style=doc.styles[chapter_style];md.extend(['## 参考文献',''])
    apply_component(bibliography_heading,'reference_heading')
    if native_numbering:
        props=OxmlElement('w:numPr');disabled=OxmlElement('w:numId');disabled.set(qn('w:val'),'0');props.append(disabled);bibliography_heading._p.get_or_add_pPr().append(props)
    for rid,bib in sorted(refs.items(),key=lambda item:year_labels[item[0]]) if citation_style=='author_year' else refs.items():
        line=('' if citation_style=='author_year' else f'[{numbering[rid]}] ')+format_bibliography(db.loads(bib['metadata'],{}));paragraph=doc.add_paragraph(line)
        bookmark_reference(paragraph,rid)
        from .paper_tables import unindent
        unindent(paragraph);apply_component(paragraph,'references_body')
        # Bibliographic prose must wrap naturally; distributed justification of
        # a short final line creates the conspicuous gaps seen in older exports.
        reference_style=component_styles.get('references_body',{})
        if 'alignment' not in reference_style:paragraph.alignment=0
        if not any(key in reference_style for key in ('first_line_chars','hanging_chars')):
            paragraph.paragraph_format.left_indent=Pt(float(fmt['font_size'])*2)
            paragraph.paragraph_format.first_line_indent=Pt(-float(fmt['font_size'])*2)
        wrapping=OxmlElement('w:wordWrap');wrapping.set(qn('w:val'),'true');paragraph._p.get_or_add_pPr().append(wrapping)
        if bibliography_hyphenation:
            suppress=OxmlElement('w:suppressAutoHyphens');suppress.set(qn('w:val'),'0');paragraph._p.get_or_add_pPr().append(suppress)
        for run in paragraph.runs:
            props=run._r.get_or_add_rPr();fonts=props.get_or_add_rFonts();fonts.set(qn('w:eastAsia'),fmt['font']);fonts.set(qn('w:ascii'),fmt['latin_font']);fonts.set(qn('w:hAnsi'),fmt['latin_font'])
            spacing=props.find(qn('w:spacing'))
            if spacing is None:spacing=OxmlElement('w:spacing');props.append(spacing)
            spacing.set(qn('w:val'),'0')
            if bibliography_hyphenation:
                language=props.find(qn('w:lang'))
                if language is None:language=OxmlElement('w:lang');props.append(language)
                language.set(qn('w:val'),'en-US')
        md.append(line)
    for index,sec in enumerate(doc.sections):
        if separate_frontmatter and index==0:continue
        footers=[sec.footer]
        if document_policy.get('chapter_headers') and not preserve:
            sec.even_page_footer.is_linked_to_previous=False;footers.append(sec.even_page_footer)
        for item in footers:
            footer=item.paragraphs[0];footer.alignment=1
            from .paper_tables import unindent
            unindent(footer);footer.paragraph_format.line_spacing=1
            if not re.search(r'\bPAGE\b',' '.join(e.text or '' for e in item._element.iter(qn('w:instrText')))):field(footer,' PAGE ')
    update=OxmlElement('w:updateFields');update.set(qn('w:val'),'true');doc.settings.element.append(update)
    if fmt.get('font_color'):
        color=fmt['font_color']
        if not re.fullmatch(r'[0-9A-Fa-f]{6}',color):raise ValueError('正文字体颜色无效')
        roots=[doc.element,doc.styles.element]
        for part in doc.part.related_parts.values():
            if part.content_type.endswith(('header+xml','footer+xml')):roots.append(part._element)
        for root in roots:
            for run in root.iter(qn('w:r')):
                props=run.get_or_add_rPr()
                item=props.find(qn('w:color'))
                if item is None:item=OxmlElement('w:color');props.append(item)
                item.attrib.clear();item.set(qn('w:val'),color)
            for props in root.iter(qn('w:rPr')):
                item=props.find(qn('w:color'))
                if item is not None:item.attrib.clear();item.set(qn('w:val'),color)
                fonts=props.find(qn('w:rFonts'))
                if fonts is not None:
                    for name in ('asciiTheme','hAnsiTheme','eastAsiaTheme','cstheme'):fonts.attrib.pop(qn('w:'+name),None)
    filename='论文.docx';doc.save(folder/filename);add_footnotes(folder/filename,footnotes)
    preservation=None
    if preserve:
        from .template_merge import graft
        output,preservation=graft(safe_object(template).read_bytes(),(folder/filename).read_bytes());(folder/filename).write_bytes(output)
    from .frontmatter_merge import prepend
    output,frontmatter_report=prepend((folder/filename).read_bytes(),frontmatter_originals)
    if frontmatter_originals:(folder/filename).write_bytes(output)
    markdown='\n'.join(md)
    if submission_ready:markdown=clean(markdown)
    for rid,num in numbering.items(): markdown=markdown.replace('[cite:'+rid+']','（'+year_labels[rid]+'）' if citation_style=='author_year' else f'[{num}]')
    (folder/'论文.md').write_text(markdown,encoding='utf-8')
    report={'project_title':p['title'],'created_at':db.now(),'findings':findings,'visual_check':'not_run','template_preservation':preservation,'citation_style':citation_style,'footnotes':len(footnotes),'field_update':'请在目标Word软件更新目录、图表目录、交叉引用和页码','format_profile':fmt,'figure_checks':figure_report,'figure_numbering':figure_policy['numbering'],'bibliography_coverage':coverage}
    report['format_resolution']=format_resolution
    report['frontmatter']={'policy':frontmatter_policy,'generated_cover':generated_cover and not preserve,**frontmatter_report}
    if cover_supervisor is not None:
        report['frontmatter']['export_metadata_overrides']={'supervisor':cover_supervisor}
    report['figure_delivery']=figure_delivery_results
    report['visual_quality_checks']=visual_check_reports
    report['historical_visual_checks']=reuse_reports
    report['table_note_policy']={'suppressed':table_note_changes,'original_revisions_unchanged':True}
    report['layout_overrides']={key:options[key] for key in ('cover_title_lines','chinese_keyword_terms_per_line') if key in options}
    report['effective_component_styles']=component_styles;report['effective_document_policy']=document_policy
    pdf=False;tool=renderer()
    needs_field_update=has_directory or bool(figure_rows) or preserve or citation_style=='author_year' or footnotes or document_policy.get('frontmatter_numbering') or document_policy.get('chapter_headers') or any(n.get('attrs',{}).get('omml') for item in snapshots for n in documents.nodes(item['document']))
    if options.get('pdf') and needs_field_update and tool!='office-com':
        from .office_renderer import capabilities
        available=capabilities()
        if available.get('powershell') and {'Word.Application','KWPS.Application'}.intersection(available.get('registered_com',[])):
            tool='office-com'
    if options.get('pdf') and (frontmatter_originals or preserve or citation_style=='author_year' or footnotes or document_policy.get('frontmatter_numbering') or document_policy.get('chapter_headers') or any(n.get('attrs',{}).get('omml') for item in snapshots for n in documents.nodes(item['document']))) and not tool:
        report['pdf_status']='requires_office_renderer_for_advanced_content'
    elif options.get('pdf') and tool:
        try:
            if tool=='office-com':
                from .office_renderer import render_path
                import tempfile,os
                with tempfile.TemporaryDirectory(prefix='export-fields-',dir=DATA/'tmp') as temporary:
                    updated=Path(temporary)/'updated.docx'
                    report['office_render']=render_path(folder/filename,folder/'论文.pdf','docx',updated_docx=updated)
                    os.replace(updated,folder/filename)
                report['field_update']='目录、图表目录、交叉引用与页码已在本次Office渲染中更新，并保存到导出的Word副本'
                from .docx_toc_pages import repair as verify_toc_pages
                report['toc_page_checks']=verify_toc_pages(folder/filename,folder/'论文.pdf')
            else:
                r=subprocess.run([tool,'--headless','--convert-to','pdf','--outdir',str(folder),str(folder/filename)],capture_output=True,timeout=120)
            pdf=(folder/'论文.pdf').exists();report['pdf_status']='generated' if pdf else 'conversion_failed'
        except (ValueError,subprocess.SubprocessError) as error:
            pdf=False;report['pdf_status']='office_render_failed';report['pdf_error']=str(error)[:800]
    elif options.get('pdf'):
        try:
            from .pdf_render import render_pdf
            render_pdf(folder/'论文.pdf',p,snapshots,refs,numbering,fmt,artifacts,figure_rows,bibliography_formatter=format_bibliography)
            pdf=True;report['pdf_status']='generated_independent_layout';report['pdf_renderer']='ReportLab；PDF独立排版，不代表Word分页已验收'
        except Exception as exc: report['pdf_status']='renderer_unavailable';report['pdf_error']=str(exc)[:300]
    body_section_index=(preservation.get('body_section_index',0) if preservation else 0)+frontmatter_report['section_count']
    report['docx_property_checks']=check_docx(folder/filename,{**fmt,'document_policy':document_policy},body_section_index if preservation or frontmatter_originals else None)
    from .academic_standards import check_docx as check_academic_docx
    report['academic_standard_checks']=check_academic_docx(folder/filename,frozen['settings']['academic_standards:'+pid])
    report['snapshot_consistency']='read_transaction'
    report['content_revision_ids']=[x['revision']['id'] for x in snapshots]
    expected_citations=sum(n['type']=='citation' for item in snapshots for n in documents.nodes(item['document']))
    # WPS/Word may rewrite element hyperlinks as HYPERLINK fields, which need
    # a manual field update and sometimes surface as literal field code. Normalise
    # back to portable element hyperlinks before the final navigation check.
    try:
        pre=navigation_report(folder/filename)
        if pre['field_links'] or pre['citation_links']==0:
            report['citation_link_repair']=ensure_citation_links(folder/filename)
    except Exception as exc:
        report['citation_link_repair']={'error':str(exc)[:200]}
    report['reference_navigation']=navigation_report(folder/filename,expected_citations,len(refs))
    # Report the delivered document's figure/table balance. A manuscript that
    # was already written cannot gain diagrams at export time, so this is a
    # visible audit rather than a hard failure; the pre-export node-level gate
    # in figure_standards.evaluate() is what stops the next deficient draft.
    try:
        from .visual_balance import check_docx as visual_balance_check
        report['visual_balance']=visual_balance_check(folder/filename,fmt)
        (folder/'图表配比核查.json').write_text(db.dumps(report['visual_balance']),encoding='utf-8')
    except Exception as exc:
        report['visual_balance']={'error':str(exc)[:200]}
    # Structural normalisation runs for every mode. It used to sit behind
    # ``submission_ready``, so a draft preview shipped with auto-numbered
    # headings (no literal "1.1"), dead citations and fully gridded tables —
    # the exact defects reviewers reported. Only marker sanitisation stays
    # submission-only, because a draft must still show its evidence gaps.
    guard_target=folder/('论文_提交版.docx' if submission_ready else '论文_定稿预览.docx')
    try:
        guard_report=delivery_guard.finalize_docx(
            folder/filename,guard_target,harden=True,resolve_pages=True,
            sanitize=submission_ready,literal_numbering=not native_numbering,
            east=fmt.get('heading_font','黑体'),latin=fmt.get('latin_font','Times New Roman'),
            sizes=tuple(component_styles.get('heading_'+str(level),{}).get('font_size',size) for level,size in ((1,16),(2,14),(3,12))),
            frontmatter_pages=frontmatter_report['section_count'],formatting_plan=format_resolution)
        guard_report['generated']=True
        guard_report['applied_to_primary']=not submission_ready or bool(prepared.get('attempt_id'))
        if guard_report['applied_to_primary']:
            # The file the reviewer downloads must carry the repaired structure,
            # so the preview replaces the raw render rather than shadowing it.
            (folder/filename).write_bytes(guard_target.read_bytes())
    except Exception as exc:
        guard_report={'generated':False,'error':str(exc)[:400]}
        # Never clobber the renderer's own guidance: append instead.
        report['field_update']=(str(report.get('field_update') or '')+' 定稿规范化失败：'+str(exc)[:200]).strip()
    report['submission_ready_copy' if submission_ready else 'preview_normalization']=guard_report
    final_path=folder/filename
    report['docx_property_checks']=check_docx(final_path,{**fmt,'document_policy':document_policy,'component_styles':component_styles},body_section_index if preservation or frontmatter_originals else None)
    report['docx_property_checks']['artifact_sha256']=hashlib.sha256(final_path.read_bytes()).hexdigest()
    report['formatting_plan']={'version':format_resolution['version'],'package_id':package['id'] if package else None,'configuration_overrides':format_resolution.get('configuration_overrides',[])}
    if pdf and report.get('pdf_status')=='generated' and guard_report.get('applied_to_primary'):
        from .rule_export_validation import refresh_pdf
        pdf=refresh_pdf(final_path,folder/'论文.pdf',tool,report)
    if prepared.get('attempt_id') and submission_ready:
        report['reference_navigation']=navigation_report(final_path,expected_citations,len(refs))
        report['academic_standard_checks']=check_academic_docx(final_path,frozen['settings']['academic_standards:'+pid])
    report['artifact_hashes']={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in [final_path,guard_target,folder/'论文.pdf'] if p.is_file()}
    from .rule_compliance import output_capabilities
    report['rule_output_capabilities']=output_capabilities('docx',format_resolution,package)
    report['rule_compliance']=prepared.get('checks',{}).get('rules')
    from .rule_rendered_checks import check as check_rendered_rules
    report['rendered_rule_checks']=check_rendered_rules(folder/'论文.pdf' if pdf else None,final_path,package,sections,format_resolution)
    report['table_content_quality']=report['docx_property_checks']['table_content_quality']
    if options.get('mode')=='strict' and (report['docx_property_checks']['fail'] or report['rendered_rule_checks']['strict_blockers'] or report['table_content_quality']['failed_tables']):
        (folder/'规则交付失败.json').write_text(db.dumps(report),encoding='utf-8')
        blocked={'mode':'strict','status':'blocked','snapshot_at':frozen['created_at'],'table_content_quality':report['table_content_quality'],'docx_property_checks':report['docx_property_checks'],'formatting_plan':report['formatting_plan'],'rendered_rule_checks':report['rendered_rule_checks']}
        db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)',(export_id,pid,db.dumps(blocked),filename,'blocked',db.now()))
        db.audit(pid,'rule_delivery_blocked',{'export_id':export_id,'report':'规则交付失败.json','artifact_hashes':report['artifact_hashes']})
        raise ValueError('最终DOCX属性、表格内容质量违反要求或强制页数缺少有效分页依据，已保留检查报告，不计为合格交付')
    (folder/'交付守卫报告.json').write_text(db.dumps(guard_report),encoding='utf-8')
    if options.get('include_submission_copy',True):
        from .export_submission import write_submission
        report['submission_copy']=write_submission(folder,p,snapshots,refs,numbering,year_labels,artifacts,figure_rows,fmt,citation_style,format_bibliography)
    (folder/'检查报告.json').write_text(db.dumps(report),encoding='utf-8');(folder/'检查报告.md').write_text('# 论文检查报告\n\n视觉检查：未人工验收。\n\n'+'\n'.join(f"- [{f['result']}] {f['message']}" for f in findings['findings']),encoding='utf-8')
    manifest={'project':p,'rule_package':package,'sections':[{'id':x['section']['id'],'revision_id':x['revision']['id']} for x in snapshots],'references':refs,'format':fmt,'template_sha256':template,'created_at':db.now(),'mode':options.get('mode','draft'),'visual_check':'not_run','pdf':pdf,'research_facts':frozen['facts'],'file_versions':frozen['file_versions'],'docx_property_checks':report['docx_property_checks'],'snapshot_at':frozen['created_at']}
    source_refs=[r.get('source_context_ref') for r in db.loads(package['rules'],[]) if r.get('source_context_ref')] if package else []
    if source_refs:
        (folder/'规则来源冻结快照.json').write_bytes(safe_object(source_refs[0]['blob']).read_bytes())
    manifest['artifact_hashes']=report['artifact_hashes']
    manifest['formatting_plan']=report['formatting_plan']
    manifest['academic_standards']=frozen['settings']['academic_standards:'+pid]
    manifest['frontmatter']=report['frontmatter']
    manifest['layout_overrides']=report['layout_overrides']
    if 'word_budget' in prepared['checks']:
        report['word_budget']=prepared['checks']['word_budget']
        manifest['budget_revision_id']=report['word_budget']['budget_revision_id']
        (folder/'篇幅预算核对.json').write_text(db.dumps(report['word_budget']),encoding='utf-8')
    report['bibliography']=prepared['checks']['bibliography']
    (folder/'参考文献格式核对.json').write_text(db.dumps(report['bibliography']),encoding='utf-8')
    (folder/'版本清单.json').write_text(db.dumps(manifest),encoding='utf-8')
    evidence_mapping=[{'section_id':x['section']['id'],'revision_id':x['revision']['id'],'node_id':n.get('attrs',{}).get('nodeId'),'text':documents.plain(n),'source_ids':n.get('attrs',{}).get('sourceIds',[]),'fact_ids':n.get('attrs',{}).get('factIds',[]),'evidence_ids':n.get('attrs',{}).get('evidenceIds',[]),'knowledge_unit_ids':n.get('attrs',{}).get('knowledgeUnitIds',[]),'reading_ids':n.get('attrs',{}).get('documentReadingIds',[])} for x in snapshots for n in documents.nodes(x['document']) if any(n.get('attrs',{}).get(key) for key in ('sourceIds','factIds','evidenceIds','knowledgeUnitIds','documentReadingIds'))]
    (folder/'段落证据映射.json').write_text(db.dumps(evidence_mapping),encoding='utf-8')
    if frozen['citations']:
        (folder/'引用采用时与当前书目信息.json').write_text(db.dumps([{'reference_id':c['reference_id'],'revision_id':c['revision_id'],'node_id':c['node_id'],'adopted_metadata':db.loads(c['reference_snapshot'],{}),'current_metadata':db.loads(frozen['references'].get(c['reference_id'],{}).get('metadata'),{}),'support':c['support']} for c in frozen['citations']]),encoding='utf-8')
    if frozen.get('project_evidence'):
        from .writing_agent.common import unblob
        (folder/'项目代码与证据关联.json').write_text(db.dumps({identity:{**row,'payload':unblob(row['payload_hash'])} for identity,row in frozen['project_evidence'].items()}),encoding='utf-8')
    from PIL import Image
    for item in snapshots:
        for node in documents.nodes(item['document']):
            if node['type']=='figure':
                artifact=artifacts.get(node.get('attrs',{}).get('assetVersionId') or node.get('attrs',{}).get('artifactId'))
                if artifact and artifact['sha256']:
                    version_name='图-'+(node.get('attrs',{}).get('assetVersionId') or artifact['id'])+'.png'
                    with Image.open(safe_object(artifact['sha256'])) as image:image.convert('RGB').save(folder/version_name)
                    legacy_name=folder/('图-'+artifact['id']+'.png')
                    if not legacy_name.exists():legacy_name.write_bytes((folder/version_name).read_bytes())
    (folder/'研究过程与资产版本.json').write_text(db.dumps(frozen.get('research_trace',{})),encoding='utf-8')
    bundle=folder/'论文交付包.zip'
    with zipfile.ZipFile(bundle,'w',zipfile.ZIP_DEFLATED) as z:
        for path in folder.iterdir():
            if path.is_file() and path!=bundle and not path.name.endswith('.pending.pdf'): z.write(path,path.name)
    db.execute('INSERT INTO exports VALUES(?,?,?,?,?,?)',(export_id,pid,db.dumps(manifest),filename,'staging' if prepared.get('attempt_id') else 'ready',db.now()))
    return {'export_id':export_id,'files':[f.name for f in folder.iterdir() if f.is_file() and not f.name.endswith('.pending.pdf')],'pdf':pdf,'visual_check':'not_run','findings_summary':findings['summary']}

def backup():
    bid=db.uid();tmp=DATA/'tmp'/f'{bid}.sqlite3'
    src=db.connect();dst=sqlite3.connect(tmp)
    try: src.backup(dst)
    finally: dst.close();src.close()
    # Backups retain frozen bytes but require explicitly rebinding local roots.
    portable=sqlite3.connect(tmp)
    try:
        if portable.execute("SELECT 1 FROM sqlite_master WHERE name='repository_bindings'").fetchone():
            portable.execute("UPDATE repository_bindings SET root_path_local='',egress_policy='local_only',scope_revision=scope_revision+1")
        if portable.execute("SELECT 1 FROM sqlite_master WHERE name='mcp_servers'").fetchone():
            portable.execute("UPDATE mcp_servers SET state='disabled'")
            portable.execute('UPDATE mcp_bindings SET enabled=0,revision=revision+1')
            portable.execute('DELETE FROM mcp_auth_sessions')
            if portable.execute("SELECT 1 FROM sqlite_master WHERE name='mcp_server_grants'").fetchone():
                portable.execute('UPDATE mcp_server_grants SET revoked=1')
                portable.execute("UPDATE mcp_provider_profiles SET config_json='{}',revision=revision+1")
                portable.execute("UPDATE mcp_jobs SET state='outcome_unknown' WHERE state IN ('pending','running')")
                portable.execute("UPDATE mcp_legacy_inputs SET state='session_closed' WHERE state IN ('pending','answered')")
            portable.execute("UPDATE mcp_write_intents SET state='revoked' WHERE state IN ('pending','approved')")
            portable.execute("UPDATE mcp_calls SET state='needs_review',cancel_requested=1 WHERE state IN ('prepared','reserved','sending','response_received','awaiting_input')")
            portable.execute("UPDATE tasks SET status='incomplete',error='从备份恢复，外部操作需要重新核对' WHERE status IN ('queued','running') AND (kind LIKE 'mcp_%' OR id IN (SELECT task_id FROM mcp_calls))")
        portable.commit()
    finally:portable.close()
    entries={'workbench.sqlite3':tmp};entries.update({'objects/'+p.name:p for p in (DATA/'objects').iterdir() if p.is_file()})
    graph_snapshot=None
    graph_path=Path(db.DB_PATH).parent/'ai-graph-checkpoints.sqlite3'
    if graph_path.is_file():
        graph_snapshot=DATA/'tmp'/f'{bid}-graph.sqlite3'
        source=sqlite3.connect(graph_path.as_uri()+'?mode=ro',uri=True)
        target=sqlite3.connect(graph_snapshot)
        try:source.backup(target)
        finally:target.close();source.close()
        entries['ai-graph-checkpoints.sqlite3']=graph_snapshot
    # Back up only registered output files. Plugins and abandoned staging paths
    # must not become downloadable merely by restoring a backup.
    with sqlite3.connect(tmp) as snapshot_db:
        for eid,raw in snapshot_db.execute('SELECT id,manifest FROM exports'):
            directory=DATA/'exports'/eid
            if not re.fullmatch('[a-zA-Z0-9_-]+',eid) or directory.is_symlink():continue
            from .delivery_release import artifact_folder
            directory=artifact_folder(directory,db.loads(raw,{}))
            if directory.is_symlink():raise ValueError('无效的发布目录')
            for name,expected in db.loads(raw,{}).get('allowed_files',{}).items():
                path=directory/name
                if name!=Path(name).name or ':' in name or path.is_symlink() or not path.is_file():continue
                if hashlib.sha256(path.read_bytes()).hexdigest()!=expected:raise ValueError('备份发现导出文件校验失败 '+name)
                entries[path.relative_to(DATA).as_posix()]=path
    snapshot_db.close()
    resource_roots={}
    check=sqlite3.connect(tmp);check.row_factory=sqlite3.Row
    try:
        if check.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_artifacts'").fetchone():
            for artifact in check.execute("SELECT id,path,kind FROM knowledge_artifacts WHERE kind!='knowledge_bundle'"):
                original=Path(artifact['path']).resolve()
                if not original.exists() or not original.is_relative_to(DATA.resolve()):continue
                root='knowledge-resources/'+artifact['id'];resource_roots[artifact['id']]={'root':root,'directory':original.is_dir(),'old_path':artifact['path']}
                for resource in original.rglob('*') if original.is_dir() else [original]:
                    if resource.is_file() and not resource.is_symlink():entries[root+'/'+(resource.relative_to(original).as_posix() if original.is_dir() else resource.name)]=resource
    finally:check.close()
    manifest={'version':2,'created_at':db.now(),'files':{name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in entries.items()},'knowledge_resources':resource_roots,'credentials_included':False,
              'ai_graph_recovery':'business_receipts_authoritative_checkpoints_optional'}
    path=DATA/'backups'/f'{bid}.zip'
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
        for name,source in entries.items(): z.write(source,name)
        z.writestr('manifest.json',db.dumps(manifest))
    tmp.unlink(missing_ok=True)
    if graph_snapshot:graph_snapshot.unlink(missing_ok=True)
    db.execute('INSERT INTO backups VALUES(?,?,?,?)',(bid,path.name,db.dumps(manifest),db.now()))
    return {'id':bid,'filename':path.name,'credentials_included':False}
def restore_backup(data):
    from .backup_restore import restore
    return restore(data,DATA)
