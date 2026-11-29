"""Source-bound research records and conservative claim checks (no paid model calls)."""
import re,hashlib,unicodedata
from collections import defaultdict
from . import db

VERSION='literature-evidence-v3'
from pathlib import Path
try:IMPLEMENTATION=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
except OSError:IMPLEMENTATION=VERSION
NUMBER=re.compile(r'(?<![A-Za-z])\d+(?:,\d{3})*(?:\.\d+)?')
TOPICS={'question':r'研究问题|针对|旨在|aim|objective|problem|purpose',
        'method':r'采用|提出|设计|实现|算法|方法|架构|propos|approach|integrat|design|method|architecture|framework|protocol',
        'dataset':r'数据集|样本|参与者|实验环境|dataset|participants?|samples?|training|hardware|experimental setup|Goerli|Ganache|testnet|CPU|RAM',
        'result':r'结果|准确率|耗时|开销|吞吐|性能|accuracy|latency|throughput|results?|performance|achieved',
        'limitation':r'局限|不足|仅|尚|未来|假设|limitations?|only|future|assumptions?|not (?:support|evaluate|implement)|cannot'}


def folded(text):return re.sub(r'\s+','',unicodedata.normalize('NFKC',text)).casefold()


def spans(text,ceiling=1100):
    # Exact ranges, with overlapping sentence context rather than synthetic quotations.
    start=0
    for match in re.finditer(r'[。！？]|(?<=[.!?])\s+(?=[A-Z])|\n\s*\n',text):
        end=match.end()
        if end-start>ceiling:
            for a in range(start,end,ceiling):yield a,min(end,a+ceiling)
        elif text[start:end].strip():yield start,end
        start=end
    if text[start:].strip():
        for a in range(start,len(text),ceiling):yield a,min(len(text),a+ceiling)


def table_observations(unit):
    loc=unit['locator'];table=loc.get('table_structure') or {};cells=table.get('cells') or loc.get('cells',[])
    if not cells:return []
    rows=defaultdict(dict)
    for cell in cells:rows[cell['row']][cell['column']]=cell
    headers={};operation='unspecified';result=[]
    for row,items in sorted(rows.items()):
        words=' '.join(c['text'] for c in items.values())
        if re.search(r'genHolderProof|generation',words,re.I):operation='generation'
        elif re.search(r'verPresentProof|verification',words,re.I):operation='verification'
        numeric=[c for col,c in items.items() if col>0 and re.fullmatch(r'[-+]?\d+(?:[.,]\d+)?\s*%?',c['text'].strip())]
        if not numeric:
            headers.update({col:c['text'] for col,c in items.items() if col>0 and c['text'].strip()});continue
        method=items.get(0,{}).get('text','')
        for c in numeric:
            text=c['text'].strip();unit_name='%' if '%' in text else 'ms' if any(re.search(r'\bms\b|millisecond',h,re.I) for h in headers.values()) else ''
            result.append({'method_raw':method,'metric_raw':headers.get(c['column'],''),'operation':operation,'value_raw':text,'value':float(text.rstrip('%').replace(',','')),'unit':unit_name,
                'provenance':{'unit_id':unit['id'],'unit_hash':unit['content_hash'],'page':loc.get('page'),'table_row':row,'table_column':c['column'],'bbox':c.get('bbox'),'quote':c['text'],'cell_start_cp':c.get('start_cp'),'cell_end_cp':c.get('end_cp')},
                'conditions':{'header':dict(headers),'caption':table.get('caption',''),'row_context':{headers.get(col,str(col)):cell['text'] for col,cell in items.items() if col!=c['column']}},'semantic_support':'not_checked'})
            sample_cell=next((cell for col,cell in items.items() if re.search(r'test data|samples?|测试|样本',headers.get(col,''),re.I)),None)
            if sample_cell:
                sample_match=re.search(r'(\d[\d,]*)\s*(?:images?|documents?|samples?|张|份)',sample_cell['text'],re.I)
                result[-1]['sample']={'count':int(sample_match[1].replace(',','')) if sample_match else None,'description':sample_cell['text'],'scope':'row_specific_test_data','provenance':{'unit_id':unit['id'],'unit_hash':unit['content_hash'],'page':loc.get('page'),'table_row':row,'table_column':sample_cell['column'],'bbox':sample_cell.get('bbox'),'quote':sample_cell['text'],'cell_start_cp':sample_cell.get('start_cp'),'cell_end_cp':sample_cell.get('end_cp')}}
    return result


def assess(claim,quote,context='',*,external=True,section_role=None):
    if not isinstance(claim,str) or not claim.strip():return {'support':'unknown','issues':['missing_claim'],'method':VERSION,'human_approval':False}
    from decimal import Decimal
    canonical=lambda s:{str(Decimal(n.replace(',','')).normalize()) for n in NUMBER.findall(unicodedata.normalize('NFKC',s))}
    claim_numbers=canonical(claim);source_numbers=canonical(quote+' '+context)
    issues=[];support='unknown'
    if claim_numbers-source_numbers:issues.append('numbers_not_in_evidence');support='unsupported'
    if external and folded(claim)!=folded(quote) and not re.search(r'文献|作者|该研究|该文|the authors|the paper',claim,re.I) and re.search(r'本(?:项目|系统|平台|实验)|our (?:system|experiment|platform)',claim,re.I):issues.append('external_result_is_not_project_result');support='unsupported'
    if section_role in ('references','toc','annotation','header','footer'):issues.append('navigation_or_annotation_not_author_result');support='unsupported'
    negative=r'不支持|不能|尚未|未实现|cannot|does not|not (?:support|implemented|evaluated)'
    if re.search(negative,quote,re.I) and not re.search(negative,claim,re.I):issues.append('negative_or_unimplemented_scope_requires_review');support='partial' if support=='unknown' else support
    if re.search(r'未来|计划|拟|future|will |plan(?:ned)? to',quote,re.I) and not re.search(r'未来|计划|拟|future|will |plan',claim,re.I):issues.append('future_work_not_established');support='partial' if support=='unknown' else support
    if re.search(r'仅|只在|only|under (?:the|a)|assuming',quote+' '+context,re.I) and not re.search(r'仅|只在|条件|only|under|assuming',claim,re.I):issues.append('conditions_not_carried_into_claim');support='partial' if support=='unknown' else support
    if folded(claim)==folded(quote) and not issues:support='partial';issues.append('literal_quotation_located_attribution_requires_check')
    return {'support':support,'issues':issues,'method':VERSION,'human_approval':False,'semantic_review_required':True,'automatic_acceptance_allowed':False}


def compile_document(pid,fid):
    from . import content_view
    original,parse_id,units=content_view.file_units(pid,fid)
    reference_versions=db.rows('SELECT id,revision FROM bibliography WHERE project_id=? AND file_id=? ORDER BY id',(pid,fid))
    from .material_quality import key as quality_key
    quality_states=db.setting(quality_key(fid),{}).get('page_states',{})
    quality_inputs=[(page_id,state.get('ocr_state'),state.get('native_issues',[])) for page_id,state in sorted(quality_states.items())]
    signature=hashlib.sha256(db.dumps([VERSION,IMPLEMENTATION,parse_id,[(u['id'],u['content_hash']) for u in units],reference_versions,quality_inputs]).encode()).hexdigest()
    cached=db.setting('literature_evidence:'+fid,{})
    if cached.get('signature')==signature:
        cached['bibliography_checks']=[db.setting('bibliography_check:'+r['id'],next((c for c in cached.get('bibliography_checks',[]) if c['reference_id']==r['id']),{})) for r in reference_versions]
        return cached
    primary={'pdf_geometry_order','pdfium_text_order','native_extraction','ooxml_structure','pptx_slide','manual_correction','manual_boundary_selection'}
    chosen=[u for u in units if u['origin'] in primary or str(u['origin']).startswith(('surya','mineru'))]
    if not chosen:chosen=units
    # Preserve malformed native text; derive candidates from successful OCR
    # with the same current unit/source identity, never from synthetic repairs.
    head=db.one('SELECT engine FROM knowledge_parses WHERE id=?',(parse_id,))
    if head and str(head['engine']).startswith('native-'):
        states=quality_states
        page_ids={r['page_number']:r['id'] for r in db.rows('SELECT id,page_number FROM pages WHERE file_id=?',(fid,))}
        role_weights=defaultdict(lambda:defaultdict(int))
        for unit in chosen:role_weights[unit['locator'].get('page')][unit['locator'].get('section_role')]+=len(unit['text'])
        roles={page:max(weights,key=weights.get) for page,weights in role_weights.items()}
        recovered=[]
        for unit in units:
            page=unit['locator'].get('page');state=states.get(page_ids.get(page),{})
            if unit['origin']=='windows_ocr' and state.get('native_issues') and state.get('ocr_state')=='complete':
                recovered.append({**unit,'locator':{**unit['locator'],'section_role':roles.get(page),'recovery_reason':'unreliable_native_character_mapping'}})
        recovered_pages={unit['locator'].get('page') for unit in recovered}
        from services.pdf_layout import text_issues
        chosen=[unit for unit in chosen if unit['locator'].get('page') not in recovered_pages or unit['kind'] in ('table','formula','figure') or not text_issues(unit['text'])]+recovered
    cards=[];observations=[];statements=[];types=[];counts=defaultdict(list);standards=[]
    for u in chosen:
        loc=u['locator'];role=loc.get('section_role');text=u['text']
        if role in ('references','toc','header','footer','annotation'):continue
        results=table_observations(u)
        nearby=[v for v in chosen if v['locator'].get('page')==loc.get('page') and abs(v['ordinal']-u['ordinal'])<=4]
        context='\n'.join(v['text'] for v in nearby)
        for item in results:
            item['conditions']['context_evidence']=[{'unit_id':v['id'],'unit_hash':v['content_hash'],'page':v['locator'].get('page'),'char_start':0,'char_end':len(v['text'])} for v in nearby]
            if not item['unit'] and re.search(r'\bms\b|millisecond',context,re.I):item['unit']='ms';item['metric']='execution_time'
            if re.search(r'5800X|pi\s*4B|pi\s*3B',item['metric_raw'],re.I):item['hardware']=item['metric_raw']
        observations.extend(results)
        for a,b in spans(text):
            quote=text[a:b]
            for kind,pattern in TOPICS.items():
                if re.search(pattern,quote,re.I):
                    page=loc.get('page',1);offset=loc.get('char_start',0)
                    card={'id':hashlib.sha256(db.dumps([fid,parse_id,u['id'],a,b,kind]).encode()).hexdigest(),'kind':kind,'page':page,'quote':quote,
                        'start_cp':offset+a,'end_cp':offset+b,'unit_id':u['id'],'unit_hash':u['content_hash'],'parse_id':parse_id,'origin':u['origin'],
                        'conditions':[],'condition_ranges':[],'dimensions':{},'field_states':{k:'not_extracted' for k in ('method','dataset','metric','value','unit','comparator')},
                        'semantic_support':'not_checked','human_review':'pending','status':'native_navigation','read_scope':'extraction_candidate_requires_original_reading'}
                    cards.append(card)
            for match in re.finditer(r'(?P<number>\d+(?:,\d{3})*)\s*(?P<entity>ID\s*cards?|passports?|(?:genuine\s+)?(?:ID\s+)?documents?|images?|receipts?|张(?:图像|图片|身份证)|份(?:证件|样本))',quote,re.I):
                entity=re.sub(r'\s+',' ',match['entity'].casefold());key='id_cards' if 'card' in entity or '身份证' in entity else 'passports' if 'passport' in entity else 'documents' if 'document' in entity or '证件' in entity else 'images' if 'image' in entity or '图' in entity else 'receipts'
                item={'field':key,'value':int(match['number'].replace(',','')),'quote':quote,'page':loc.get('page'),'unit_id':u['id'],'unit_hash':u['content_hash'],'range':[a,b]}
                counts[key].append(item)
            if re.search(r'private|produced ourselves|extra|自建|私有',quote,re.I) and NUMBER.search(quote):
                for match in NUMBER.finditer(quote):
                    if 100<int(float(match.group().replace(',','')))<1000000:counts['private_dataset_statement'].append({'field':'private_dataset_statement','value':int(float(match.group().replace(',',''))),'quote':quote,'page':loc.get('page'),'unit_id':u['id'],'unit_hash':u['content_hash'],'range':[a,b]})
            if re.search(r'implement|smart contract|extends|currently|实现|智能合约',quote,re.I):
                for match in re.finditer(r'(?:ERC|EIP)[-\s]?\d{3,5}',quote,re.I):standards.append({'value':match.group(),'quote':quote,'page':loc.get('page'),'unit_id':u['id'],'unit_hash':u['content_hash']})
            if re.search(r'survey|综述|Delphi|叙述性|prototype|原型|conceptual|概念|formal|安全证明',quote,re.I):
                for label,pat in [('survey',r'survey|综述|叙述性'),('expert_consensus',r'Delphi|德尔菲'),('prototype',r'prototype|原型'),('conceptual',r'conceptual|概念'),('formal_security_analysis',r'安全证明|formal security')]:
                    if re.search(pat,quote,re.I):types.append({'type':label,'evidence':{'quote':quote,'page':loc.get('page'),'unit_id':u['id']},'status':'candidate_requires_scope_review'})
    table_cards=numeric_cards(chosen,observations,fid,parse_id)
    cards.extend(table_cards)
    context_by_cell={(c['table_provenance']['unit_id'],c['table_provenance']['table_row'],c['table_provenance']['table_column']):c for c in table_cards}
    for item in observations:
        proof=item['provenance'];card=context_by_cell.get((proof['unit_id'],proof['table_row'],proof['table_column']))
        if card:item['experiment']=card['experiment'];item['conditions']['quoted_context']=card['conditions'];item['conditions']['context_ranges']=card['condition_ranges']
    # Composition is explicit; a document count and an image count are never compared directly.
    for a in counts['id_cards']:
        b=next((v for v in counts['passports'] if v['page']==a['page'] and v['unit_id']==a['unit_id']),None)
        if b:counts['documents'].append({'field':'documents','value':a['value']+b['value'],'quote':a['quote']+'\n'+b['quote'],'page':a['page'],'unit_id':a['unit_id'],'unit_hash':a['unit_hash'],'derivation':'sum_of_id_cards_and_passports','components':[a['value'],b['value']]})
    chart_observations=[]
    def source_ids(locator):
        values=locator.get('source_ids',[]);values=values if isinstance(values,list) else []
        return {value for value in [locator.get('source_id'),*values] if isinstance(value,str) and value}
    allowed_chart_sources=set().union(*(source_ids(unit['locator']) for unit in units if unit['origin']=='windows_ocr'))
    excluded_chart_sources=set()
    for excluded in db.rows("SELECT locator FROM knowledge_units WHERE parse_id=? AND origin='windows_ocr' AND review_state='excluded'",(parse_id,)):
        excluded_chart_sources.update(source_ids(db.loads(excluded['locator'],{})))
    from .document_observations import current_source_sql
    for source in db.rows("SELECT s.id,s.text,s.locator,p.page_number FROM sources s JOIN pages p ON p.id=s.page_id WHERE s.file_id=? AND s.method='windows_ocr' AND p.review_state!='not_applicable' AND "+current_source_sql(),(fid,)):
        if source['id'] not in allowed_chart_sources or source['id'] in excluded_chart_sources:continue
        locator=db.loads(source['locator'],{})
        for recognition in locator.get('recognition',[]):
            for item in recognition.get('chart_observations',[]):
                chart_observations.append({**item,'page':source['page_number'],'source_id':source['id'],'source_hash':hashlib.sha256(source['text'].encode()).hexdigest(),'origin':recognition.get('origin'),'unit':item.get('unit','not_extracted'),'semantic_support':'not_checked'})
    conflicts=[]
    for field,values in counts.items():
        distinct={v['value'] for v in values}
        if len(distinct)>1:conflicts.append({'field':field,'state':'possible_scope_difference_requires_review','evidence':values,'automatic_resolution_allowed':False})
    if len({v['value'].upper().replace('EIP','ERC').replace('-','').replace(' ','') for v in standards})>1:
        conflicts.append({'field':'implementation_standard','state':'different_original_descriptions_require_review','evidence':standards,'automatic_resolution_allowed':False})
    result={'schema':VERSION,'implementation':IMPLEMENTATION,'file_id':fid,'file_hash':original['sha256'],'parse_id':parse_id,'signature':signature,'cards':cards,'table_observations':observations,'chart_observations':chart_observations,
        'study_type_candidates':types,'sample_statements':dict(counts),'conflicts':conflicts,'field_policy':'not_extracted_is_not_not_reported','semantic_support':'claim_specific_check_required','human_approval':False,'source_hash':__import__('app.material_summary',fromlist=['source']).source(fid)[2]}
    from .bibliography_checks import check as check_bibliography
    result['bibliography_checks']=check_bibliography(pid,fid)
    db.set_setting('literature_evidence:'+fid,result)
    return result

def numeric_cards(units,observations,fid,parse_id):
    by_id={u['id']:u for u in units};cards=[]
    for observation in observations:
        proof=observation['provenance'];unit=by_id.get(proof['unit_id'])
        if not unit:continue
        loc=unit['locator'];table=loc.get('table_structure') or {};cells=table.get('cells') or loc.get('cells',[])
        row=[c for c in cells if c['row']==proof['table_row']]
        if not row:continue
        left=min(c.get('start_cp',0) for c in row);right=max(c.get('end_cp',0) for c in row);quote=unit['text'][left:right]
        if not quote:continue
        conditions=[];ranges=[]
        previous_headers=[r for r in table.get('header_rows',[]) if r<proof['table_row']]
        if previous_headers:
            header=[c for c in cells if c['row']==max(previous_headers)]
            a=min(c['start_cp'] for c in header);b=max(c['end_cp'] for c in header)
            conditions.append(unit['text'][a:b]);ranges.append({'page':loc.get('page'),'unit_id':unit['id'],'start_cp':loc.get('char_start',0)+a,'text':unit['text'][a:b]})
        for candidate in units:
            if candidate['id']==unit['id'] or candidate['locator'].get('page')!=loc.get('page'):continue
            if re.search(r'\bms\b|\d+\s*(?:-?bits?|total attributes)|CASIA|SROIE|dataset|samples?|median|mean|average|percentile|not significantly different|only.{0,30}report|样本|数据集|中位|均值|平均|表注|n\s*_?\s*[A-Z]\s*(?:=|≤|<=|>=)\s*\d+',unicodedata.normalize('NFKC',candidate['text']),re.I):
                for a,b in spans(candidate['text']):
                    sentence=candidate['text'][a:b]
                    if re.search(r'\bms\b|\d+\s*(?:-?bits?|total attributes)|CASIA|SROIE|dataset|samples?|median|mean|average|percentile|not significantly different|only.{0,30}report|样本|数据集|中位|均值|平均|表注|n\s*_?\s*[A-Z]\s*(?:=|≤|<=|>=)\s*\d+',unicodedata.normalize('NFKC',sentence),re.I):
                        conditions.append(sentence);ranges.append({'page':loc.get('page'),'unit_id':candidate['id'],'start_cp':candidate['locator'].get('char_start',0)+a,'text':sentence})
        literals='\n'.join([quote,*conditions]);dimensions={'method':observation['method_raw'],'value':observation['value_raw']}
        unit_name=observation['unit']
        if unit_name=='%' and '%' in quote:dimensions['unit']='%'
        elif unit_name and unit_name in literals:dimensions['unit']=unit_name
        metric=next((m.group() for m in re.finditer(r'accuracy|precision|recall|times?|latency|throughput|准确率|精确率|召回率|耗时|延时|吞吐',literals,re.I)),None)
        if metric:dimensions['metric']=metric
        dataset=re.search(r'CASIA(?:\s*v?\d+(?:\.\d+)?)?|SROIE|IMPULSE',literals,re.I)
        if dataset:dimensions['dataset']=dataset.group()
        parameters={};security=re.search(r'(\d+)\s*(?:-?bit[s]?)',literals,re.I);attrs=re.search(r'(\d+)\s+total attributes',literals,re.I)
        if security:parameters['security_bits']=int(security[1])
        if attrs:parameters['total_attributes']=int(attrs[1])
        normalized=unicodedata.normalize('NFKC',literals)
        attr_bound=re.search(r'n\s*_?\s*A\s*=\s*(\d+)',normalized,re.I)
        if attr_bound:parameters['n_A']=int(attr_bound[1])
        if re.search(r'n\s*_?\s*D\s*(?:<=|≤)\s*n\s*_?\s*A',normalized,re.I):parameters['n_D_upper_bound_parameter']='n_A'
        local_context=' '.join(v['text'] for v in units if v['locator'].get('page')==loc.get('page') and abs(v['ordinal']-unit['ordinal'])<=4 and (v['id']==unit['id'] or v['kind']!='table'))
        statistic='median' if re.search(r'\bmedian\b|中位',local_context,re.I) and not re.search(r'\bmean\b|\baverage\b|平均',local_context,re.I) else None
        task='presentation_proof' if observation['operation'] in ('generation','verification') else 'ocr_mrz_validation' if re.search(r'MRZ',observation['method_raw'],re.I) else 'document_forgery_detection' if re.search(r'copy.move|morphology',observation['method_raw'],re.I) else 'unknown'
        card={'id':hashlib.sha256(db.dumps([VERSION,parse_id,unit['id'],proof['table_row'],proof['table_column']]).encode()).hexdigest(),'kind':'result','page':loc.get('page'),'quote':quote,'start_cp':loc.get('char_start',0)+left,'end_cp':loc.get('char_start',0)+right,
            'unit_id':unit['id'],'unit_hash':unit['content_hash'],'parse_id':parse_id,'origin':unit['origin'],'table_provenance':proof,'conditions':conditions,'condition_ranges':ranges,
            'dimensions':{k:v for k,v in dimensions.items() if v and v in literals},'field_states':{k:'extracted' if dimensions.get(k) else 'not_extracted' for k in ('method','dataset','metric','value','unit','comparator')},
            'experiment':{'task':task,'operation':observation['operation'],'hardware':observation.get('hardware'),'parameters':parameters,'statistic':statistic,'metric':observation.get('metric'),'dataset':dimensions.get('dataset'),'unit':unit_name,'sample':observation.get('sample')},
            'semantic_support':'not_checked','human_review':'pending','status':'extracted_requires_review','read_scope':'table_cell_and_context_requires_original_review'}
        cards.append(card)
    return cards
