"""Check generated table values against supplied content without inventing missing data."""
import re
import unicodedata
from decimal import Decimal,InvalidOperation
from collections import Counter

GUIDANCE=('表格先确定列含义、单位和每行对象，再从实际提供的材料逐项填充。'
          '数字、比例、日期、测试结论与默认值不得猜测；没有提供的值标为“未提供”，不得填0、100%或“通过”充当缺失数据。'
          '空值、零、未声明默认值和不适用必须区分；联合主键、联合唯一和外键目标写入约束单元格，不依靠表注补充。'
          '不得为填满表格复制行、补齐不存在的观测或将一行数值搬到其他对象；生成后对照来源逐格核对。'
          '生成要求和核对指令不得写入数据单元格；不要逐行复制同一段说明充当差异信息；数值列须有明确指标与适用单位。')
NUMBER=re.compile(r'(?<![A-Za-z_\d.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+-]?\d+)?%?(?![\d.])')
MISSING={'','—','-','未提供','待补','待核对','未知','未声明','n/a','na'}


def numbers(text):
    result=set()
    for match in NUMBER.finditer(unicodedata.normalize('NFKC',str(text)).replace('−','-')):
        value=match.group().replace(',','');percent=value.endswith('%')
        try:result.add((Decimal(value.rstrip('%')),percent))
        except InvalidOperation:pass
    return result


def evidence_texts(values):
    result=[]
    for row in values:
        if isinstance(row,str):result.append(row)
        elif isinstance(row,dict):
            for key in ('text','excerpt','content','quote','grounding_text'):
                if isinstance(row.get(key),str):result.append(row[key])
    return result


def assess(spec,texts=(),*,current=None,instruction=''):
    from .visual_generation import digest
    basis=[*texts,instruction]
    if current and current.get('kind')=='three_line_table':
        basis.extend(str(value) for row in current.get('rows',[]) for value in row)
    supported=set().union(*(numbers(text) for text in basis)) if basis else set()
    quoted='\n'.join(str(text) for text in basis)
    findings=[];missing=0;empty_rows=[]
    for r,row in enumerate(spec.get('rows',[]),1):
        if all(str(value).strip().lower() in MISSING for value in row):empty_rows.append(r)
        for c,value in enumerate(row,1):
            if str(value).strip().lower() in MISSING:missing+=1
            unknown=numbers(value)-supported
            header=spec.get('headers',[])[c-1]
            if re.search(r'实际|结果|结论|状态|通过',header) and re.fullmatch(r'通过|成功|正常|符合|无异常|已完成|pass(?:ed)?|success|ok|合格',str(value).strip(),re.I) and str(value) not in quoted:
                findings.append({'row':r,'column':c,'value':str(value),'unsupported_outcome':True})
            if unknown:findings.append({'row':r,'column':c,'value':str(value),'unsupported_numbers':sorted(str(n)+('%' if p else '') for n,p in unknown)})
    quality=content_quality(spec)
    return {'content_quality':quality,'schema':'table.data.v1','spec_hash':digest(spec),
            'state':'failed' if findings or empty_rows or quality['state']=='failed' else 'needs_review',
            'unsupported_cell_count':len(findings),'unsupported_cells':findings[:50],
            'missing_cells':missing,'empty_rows':empty_rows,
            'numeric_check':'failed' if any(row.get('unsupported_numbers') for row in findings) else 'passed',
            'semantic_check':'not_assessed','source_mapping':'token_match_only',
            'automatic_acceptance':False}


def require_supported(report):
    if report['state']!='failed':return
    where='；'.join('第'+str(row['row'])+'行第'+str(row['column'])+'列：'+row['value'] for row in report['unsupported_cells'][:5])
    if report['empty_rows']:where+='；存在整行占位数据：'+','.join(map(str,report['empty_rows'][:10]))
    for item in report.get('content_quality',{}).get('findings',[])[:5]:
        if item['state']=='fail':where+='；'+item['message']
    raise ValueError('表格数据检查未通过，禁止采用缺少来源的数值、测试结论、占位整行或混入单元格的生成指令：'+where+'。原始模型响应保留，请补充实际数据后再生成。')

def content_quality(spec):
    """Publication-content heuristics, separate from geometry and numeric matching."""
    headers=spec.get('headers') or [];rows=spec.get('rows') or [];findings=[]
    normalize=lambda value:re.sub(r'\s+','',unicodedata.normalize('NFKC',str(value))).strip()
    instruction=re.compile(r'不将其他行.{0,12}(?:搬入|填入)|不得截断、遗漏或复制|这是必须完整保留的描述|(?:生成表格|单元格填充)(?:要求|指令)|(?:请|须|应)对照(?:来源|原始材料)(?:逐格|逐项)?核对')
    counts=[Counter(normalize(row[c]) for row in rows if c<len(row)) for c in range(len(headers))]
    explicit_placeholder=re.compile(r'这是必须完整保留的描述|(?:生成表格|单元格填充)(?:要求|指令)')
    for r,row in enumerate(rows,1):
        for c,value in enumerate(row,1):
            normalized=normalize(value)
            repeated=c<=len(headers) and len(rows)>=4 and counts[c-1][normalized]/len(rows)>=.8
            explanatory=c<=len(headers) and re.search(r'说明|描述|备注|解释|分析|description|explanation',headers[c-1],re.I)
            if explicit_placeholder.search(normalized) or (repeated and explanatory and instruction.search(normalized)):
                findings.append({'code':'table_instruction_in_cell','state':'fail','row':r,'column':c,
                    'message':'单元格混入生成或核对指令，不能作为论文中的业务事实或观测说明','value':str(value)[:250]})
    for c,header in enumerate(headers):
        values=[normalize(row[c]) for row in rows if c<len(row)]
        if not values:continue
        common,count=Counter(values).most_common(1)[0]
        if (len(rows)>=4 and re.search(r'说明|描述|备注|解释|分析|description|explanation',header,re.I)
                and len(common)>=18 and count/len(rows)>=.8):
            findings.append({'code':'table_repeated_description','state':'warning','column':c+1,
                'message':'说明列高度重复，缺少记录之间的差异信息；共同说明应集中写入正文并核对是否需要该列',
                'repeated_rows':count,'total_rows':len(rows),'value':common[:250]})
        numeric=[v for v in values if re.fullmatch(r'[-+]?\d+(?:\.\d+)?%?',v)]
        if len(numeric)>=4 and len(numeric)/len(values)>=.8 and normalize(header).lower() in {'数值','值','数据','实际数据','结果','实际结果','value','data','result'}:
            findings.append({'code':'table_ambiguous_measurement','state':'warning','column':c+1,
                'message':'数值列没有明确指标含义；请在表头或表题写明指标、口径及适用单位，不能只写“数值/数据/结果”'})
    # A row-level diagnosis must remain bounded for large tables.
    failures=sum(item['state']=='fail' for item in findings)
    grouped={}
    for item in findings:
        key=(item['code'],item.get('column'),item['state'])
        if key not in grouped:grouped[key]={**item,'occurrences':0,'sample_rows':[]}
        grouped[key]['occurrences']+=1
        if item.get('row') and len(grouped[key]['sample_rows'])<5:grouped[key]['sample_rows'].append(item['row'])
    return {'schema':'table.content.v1','state':'failed' if failures else 'needs_review' if findings else 'no_heuristic_findings',
            'method':'literal_content_heuristics','findings':list(grouped.values())[:50],'failure_count':failures,
            'finding_count':len(findings),'semantic_verification':'not_assessed','automatic_acceptance':False}


def check_docx_content(path):
    from docx import Document
    from docx.oxml.ns import qn
    from .visual_generation import digest
    doc=Document(path);items=[]
    for index,table in enumerate(doc.tables,1):
        headers=0
        for row in table.rows:
            flag=row._tr.find(qn('w:trPr')+'/'+qn('w:tblHeader'))
            if flag is None or flag.get(qn('w:val'),'true') in ('0','false','off'):break
            headers+=1
        if not headers:continue  # forms and cover metadata are not evidence tables
        spec={'kind':'three_line_table','headers':[c.text for c in table.rows[headers-1].cells],
              'rows':[[c.text for c in row.cells] for row in table.rows[headers:]]}
        result=content_quality(spec)
        items.append({'table_index':index,'content_hash':digest(spec),**result})
    return {'items':items,'failed_tables':sum(item['state']=='failed' for item in items),
            'review_tables':sum(item['state']=='needs_review' for item in items),
            'semantic_verification':'not_assessed','automatic_acceptance':False}
