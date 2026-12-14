"""Deterministic plans from actual, supplied chapter materials.

Table plans come from the material lanes that were actually read for the
section. Diagram plans are selected by :mod:`visual_demand` from the section's
own question, an explicit instruction and the registered source facts; the
chapter number never decides which kind of diagram a section gets.
"""
from copy import deepcopy
import re
from . import visual_demand
from .writing_agent.common import digest


def target_groups(section):
    kind=section.get('kind');goal=section.get('goal') or ''
    generic=not goal or goal.startswith(('按已确认规则','组织本节内容'))
    text=section.get('title','') if generic else goal
    mapping={'database':r'数据库|数据模型|表结构|字段','frontend':r'前端|页面|界面|交互',
             'api':r'接口|路由','testing':r'测试|实验|验证','execution':r'结果|执行|实测|测量','requirements':r'需求|场景|角色'}
    selected={key for key,pattern in mapping.items() if re.search(pattern,text)}
    defaults={'requirements':{'requirements','frontend','api'},'system_design':{'database','frontend','api'},
              'implementation':{'frontend','api'},'results':{'testing','execution'}}
    if kind=='requirements' and 'requirements' in selected:
        selected.update({'frontend','api'})
    explicit=visual_demand.explicit_kinds((section.get('title') or '')+' '+goal)
    requested_groups={visual_demand.BY_KIND[diagram]['group'] for diagram in explicit}
    scoped=selected & defaults.get(kind,set()) if selected or not generic else defaults.get(kind,set())
    return scoped | requested_groups


def _core_fields(table, limit=None):
    if limit is None:return list(table['fields'])
    required=set(table['primary_key'])
    for key in table['unique_keys']:required.update(key)
    for foreign in table['foreign_keys']:required.update(foreign['columns'])
    fields=table['fields']
    # Keep whole compound keys even when they exceed the usual summary size.
    chosen=[field for field in fields if field['name'] in required]
    chosen.extend(field for field in fields if field['name'] not in required and
                  re.search(r'status|state|name|title|type|kind|role',field['name'],re.I))
    chosen.extend(field for field in fields if field['name'] not in required and
                  field not in chosen and not re.search(r'(?:created|updated|deleted)_?at$|timestamp$',field['name'],re.I))
    chosen.extend(field for field in fields if field not in chosen)
    selected={field['name'] for field in chosen[:max(limit,len(required))]}
    return [field for field in fields if field['name'] in selected]


def _constraint_note(table):
    notes=[]
    if len(table['primary_key'])>1:notes.append('联合主键（'+', '.join(table['primary_key'])+'）')
    notes.extend('联合唯一（'+', '.join(key)+'）' for key in table['unique_keys'] if len(key)>1)
    notes.extend('（'+', '.join(fk['columns'])+'）引用 '+fk['target_table']+'（'+', '.join(fk['target_columns'])+'）'
                 for fk in table['foreign_keys'])
    return '；'.join(notes)


def build(section,materials):
    kind=section.get('kind');plans=[]
    def add_one(group,spec,rows,task,terms,*,extra_evidence=(),demand_driven=False):
        from .table_note_policy import normalize
        spec,suppressed=normalize(spec,materials.get('table_note_policy',{}))
        if suppressed:task+=' 在普通正文分析中说明以下相关约束或限定，不写成表注：'+suppressed
        ids=list(dict.fromkeys([*(eid for row in rows for eid in row['evidence_ids']),*extra_evidence]))
        if not rows and not ids:return
        identity=[materials['snapshot_id'],group,spec] if demand_driven else [materials['snapshot_id'],kind,group,spec]
        plan={'id':'visualplan-'+digest(identity)[:24],
              'group':group,'spec':spec,'material_ids':[row['id'] for row in rows],
              'evidence_ids':ids,'paragraph_task':task,'terms':list(dict.fromkeys(terms)),
              'policy':'完整章节生成时，逐项使用本章相关且已有依据的计划；解释具体字段、节点、路由、用例或记录及其关系和设计理由，不逐格复读。来源和阅读范围保留在记录中，不复制进图题。'}
        if demand_driven:plan['demand_driven']=True
        plans.append(plan)
    def add(group,spec,rows,task,terms,*,extra_evidence=(),demand_driven=False):
        from .visual_plan_batches import table_parts
        for part in table_parts(spec):
            add_one(group,part,rows,task,terms,extra_evidence=extra_evidence,demand_driven=demand_driven)
    tables=materials['database_tables'];pages=materials['frontend_pages'];routes=materials['api_routes'];tests=materials['test_cases']
    if kind=='system_design':
        for table in tables:
            if table['conflicting_definitions'] or not table['complete_definition']:continue
            fields=_core_fields(table)
            if len(table['name'])>70:continue
            if any(len(field['data_type'])>900 for field in fields):continue
            compound_pk=len(table['primary_key'])>1
            def constraints(field):
                basic=' / '.join({'PK':'联合主键成员' if compound_pk else '主键',
                                   'FK':'外键','UNIQUE':'唯一','NOT NULL':'非空',
                                   'AUTO_INCREMENT':'自增'}.get(c,c) for c in field['constraints'])
                groups=[]
                if compound_pk and field['name'] in table['primary_key']:groups.append('联合主键（'+', '.join(table['primary_key'])+'）')
                groups.extend('联合唯一（'+', '.join(key)+'）' for key in table['unique_keys'] if len(key)>1 and field['name'] in key)
                for fk in table['foreign_keys']:
                    if field['name'] in fk['columns']:
                        groups.append('外键（'+', '.join(fk['columns'])+'）引用 '+fk['target_table']+'（'+', '.join(fk['target_columns'])+'）')
                return '；'.join([item for item in [basic,*groups] if item]) or '未声明'
            headers=['字段','数据类型','约束','默认值']
            if any(field.get('comment') for field in fields):headers.append('说明')
            rows=[]
            for field in fields:
                row=[field['name'],field['data_type'],constraints(field),str(field['default']) if field.get('default') not in (None,'') else '未声明']
                if len(headers)==5:row.append(field.get('comment') or '未提供')
                rows.append(row)
            note=_constraint_note(table)
            if len(fields)<len(table['fields']):note=('仅列关键字段，完整定义见建表源码。'+note)
            spec={'kind':'three_line_table','title':table['name']+'表字段设计',
                  'headers':headers,'rows':rows,'note':note}
            add('database',spec,[table],
                '解释'+table['name']+'关键字段承担的业务信息、标识与约束选择；联合约束按字段组分析，不把成员当作单列唯一。',
                [table['name'],*[field['name'] for field in fields[:4]]])
    demand=visual_demand.select(section,materials)
    requested=set(demand['explicit'])|set(demand['semantic'])
    if 'er' in requested or not requested:
        known={table['name']:table for table in tables if table['complete_definition'] and not table['conflicting_definitions']}
        relations=[]
        for child in known.values():
            for foreign in child['foreign_keys']:
                parent=known.get(foreign['target_table'])
                if not parent or len(foreign['columns'])!=len(foreign['target_columns']):continue
                referenced=set(foreign['target_columns'])
                # A non-unique referenced index does not establish a single parent.
                if not any(key and set(key)<=referenced for key in [parent['primary_key'],*parent['unique_keys']]):continue
                relations.append((child,parent,foreign))
        if relations:
            from .visual_plan_batches import relation_batches
            from fastapi import HTTPException
            from .paper_visuals import validate_spec
            from .paper_visual_layout import layout_diagram
            pending=relation_batches(relations);built_er=[]
            while pending:
                relations=pending.pop(0)
                selected=list({row['name']:row for child,parent,_ in relations for row in (child,parent)}.values())
                node_ids={row['name']:'t'+str(i) for i,row in enumerate(selected)}
                relations=[r for r in relations if r[0]['name'] in node_ids and r[1]['name'] in node_ids]
                entities=[];shown={}
                for table in selected:
                    needed=set(table['primary_key'])
                    for child,parent,foreign in relations:
                        if child['name']==table['name']:needed.update(foreign['columns'])
                        if parent['name']==table['name']:needed.update(foreign['target_columns'])
                    core=[field for field in table['fields'] if field['name'] in needed]
                    core.extend(field for field in _core_fields(table,4) if field not in core)
                    shown[table['name']]={field['name'] for field in core}
                    fields=[]
                    for field in core:
                        key='PK/FK' if {'PK','FK'}<=set(field['constraints']) else 'PK' if 'PK' in field['constraints'] else 'FK' if 'FK' in field['constraints'] else ''
                        data_type=field['data_type']
                        if len(data_type)>30:data_type=re.match(r'\w+',data_type)[0]
                        fields.append({'name':field['name'],'data_type':data_type,'key':key})
                    entities.append({'id':node_ids[table['name']],'label':table['name'],'fields':fields})
                edges=[]
                for child,parent,foreign in relations:
                    columns=set(foreign['columns'])
                    if not columns<=shown[child['name']] or not set(foreign['target_columns'])<=shown[parent['name']]:continue
                    unique=any(key and set(key)<=columns for key in [child['primary_key'],*child['unique_keys']])
                    required=all(any(field['name']==column and ('NOT NULL' in field['constraints'] or 'PK' in field['constraints']) for field in child['fields']) for column in columns)
                    label=', '.join(foreign['columns'])+' → '+', '.join(foreign['target_columns'])
                    edges.append({'source':node_ids[child['name']],'target':node_ids[parent['name']],
                                  'label':label if len(label)<=60 else '外键引用',
                                  'source_cardinality':'0..1' if unique else '0..N','target_cardinality':'1' if required else '0..1'})
                if edges:
                    spec={'kind':'er','title':'核心数据表的外键关系','entities':entities,'edges':edges}
                    try:layout_diagram(validate_spec(spec))
                    except (ValueError,HTTPException) as error:
                        if len(relations)>1:
                            middle=len(relations)//2
                            pending[:0]=[relations[:middle],relations[middle:]]
                        else:materials.setdefault('gaps',[]).append({'kind':'er_layout_unavailable','reason':str(error)})
                        continue
                    built_er.append((spec,selected,[row['name'] for row in selected]+[column for _,_,foreign in relations for column in foreign['columns']]))
            for at,(spec,selected,terms) in enumerate(built_er):
                if len(built_er)>1:spec['title']=f'数据表外键关系（{at+1}/{len(built_er)}）'
                add('database',spec,selected,
                    '解释外键两端的字段对应和可空/唯一条件；父记录可以没有子记录，唯一外键也不保证每个父记录恰有一个子记录。图为物理引用关系，不能当作完整概念模型。',terms,demand_driven=True)
    if pages and kind in {'requirements','system_design'}:
        # Source-backed UI text describes an interface; a path alone is not a requirement.
        meaningful=[page for page in pages if page.get('labels')]
        if meaningful:
            group='requirements' if kind=='requirements' else 'frontend'
            if kind=='requirements':
                title='功能入口与操作要素';headers=['功能入口','界面操作要素']
                rows=[[page['labels'][0],'、'.join(page['labels'][1:5]) or page['labels'][0]] for page in meaningful]
                task='结合入口及操作文案说明使用场景；角色权限、系统响应和异常需要对应处理逻辑，不能从页面路径猜测。'
            else:
                title='核心页面的界面组成';headers=['页面','界面要素','控件类型']
                rows=[[page['labels'][0],'、'.join(page['labels'][1:5]) or '—',
                       '、'.join(dict.fromkeys(c['tag'] for c in page.get('controls',[]))) or '—'] for page in meaningful]
                task='解释页面如何组织用户输入与操作，围绕实际界面要素分析设计，不列函数调用清单。'
            add(group,{'kind':'three_line_table','title':title,'headers':headers,'rows':rows,'note':''},meaningful,task,
                [label for page in meaningful for label in page['labels'][:5]])
    # Emit the routing table once, in the requirements chapter only. The old
    # builder produced the identical two-column table again in the
    # implementation chapter, which is how 表3-1 and 表5-1 became duplicates.
    if routes and kind=='requirements':
        add('api',{'kind':'three_line_table','title':'服务端路由与请求方式','headers':['请求方式','路由片段'],
                   'rows':[[row['method'],row['route']] for row in routes],
                   'note':'路由片段以服务端声明为准，完整地址还包含挂载前缀。'},routes,
            '解释已声明路由与页面操作的对应关系；处理逻辑没有给出时不能补造角色权限、校验、事务或返回结果。',[row['route'] for row in routes])
    if tests and kind=='results':
        mode={'normal':'未执行','skip':'已跳过（skip）','todo':'待实现（todo）','only':'仅选定执行（only）；未执行'}
        add('testing',{'kind':'three_line_table','title':'测试用例与判定','headers':['用例定义','断言方式','执行状态'],
                       'rows':[[row['name'],'、'.join(row['assertions']) or '未声明断言',mode.get(row.get('declared_mode','normal'),'未提供执行记录')] for row in tests],
                       'note':'用例定义用于说明测试设计，执行结论须以对应日志为依据。'},tests,
            '解释用例关注的具体条件与边界；若仅有名称和断言方法，明确不能据此补造输入、预期或判定通过。',
            [row['name'] for row in tests])
    runs=materials.get('execution_records',[])
    if runs and kind=='results':
        add('execution',{'kind':'three_line_table','title':'测试执行记录','headers':['记录','执行命令','退出状态','适用范围'],
                       'rows':[[row['name'],row['command'],row['outcome'],str(row['scope'])] for row in runs],
                       'note':'退出码不等于逐例通过率；失败、超时和执行范围按日志保留。'},runs,
            '对照命令、退出状态和范围解释结果及失败原因，不把退出码改写为全部用例通过。',[row['name'] for row in runs])
    # Diagram kinds are chosen from this section's question and the facts that
    # were actually read. No chapter number -> diagram type mapping exists.
    visual_demand.build_specs(section,materials,add)
    allowed=target_groups(section)
    eligible=[plan for plan in plans if plan['group'] in allowed or plan.get('demand_driven')]
    # Every source-bound plan survives; resource windows are handled upstream.
    return list({plan['id']:plan for plan in eligible}.values())


def for_card(card,plans,index,total):
    selected=[plan for at,plan in enumerate(plans) if at%max(1,total)==index]
    return {**card,'visual_plan_ids':[row['id'] for row in selected],
            'project_material_ids':list(dict.fromkeys(mid for row in selected for mid in row['material_ids'])),
            'visual_argument_tasks':[row['paragraph_task'] for row in selected]}


def attach_cards(cards,plans):
    matches={'database':r'数据|实体|字段|模型','frontend':r'前端|界面|页面|模块|代码结构',
             'api':r'接口|流程|执行顺序','requirements':r'功能需求|场景|流程|需求',
             'testing':r'设置|用例|测试|实验','execution':r'执行过程|指标|结果|讨论'}
    if not cards:
        cards=[{'id':'visual-root','question':'解释本节实际图表','point_ids':[]}]
    assigned={index:[] for index in range(len(cards))}
    for at,plan in enumerate(plans):
        bound=[index for index,card in enumerate(cards) if plan['id'] in card.get('visual_plan_ids',[]) and not assigned[index]]
        targets=bound or [index for index,card in enumerate(cards) if re.search(matches[plan['group']],card.get('question',''))]
        target=min(targets,key=lambda index:(len(assigned[index]),index)) if targets else at%len(cards)
        assigned[target].append(plan)
    result=[]
    for index,card in enumerate(cards):
        selected=assigned[index]
        result.append(for_card(card,selected[:1],0,1))
        for plan in selected[1:]:
            extra={**deepcopy(card),'id':'visual-'+digest([card.get('id'),index,plan['id']])[:32],
                   'question':plan['spec']['title']+'：'+plan['paragraph_task'],
                   'role':'visual_explanation','parent_point_ids':card.get('point_ids',[]),'point_ids':[],
                   'analysis_goal':plan['paragraph_task'],'expected_information_gain':plan['spec']['title']}
            result.append(for_card(extra,[plan],0,1))
    return result


def candidate_problem(candidate,context,previous=(),*,require_figures=False):
    from .table_note_policy import candidate_problem as note_problem
    problem=note_problem(candidate,context)
    if problem:return problem
    materials=context.get('chapter_materials')
    if not materials:
        return '本次未提供项目材料或图表计划，不能关联project_material_ids或visual_plan_ids。' if any(
            row.get('project_material_ids') or row.get('visual_plan_ids') for row in candidate.get('paragraphs',[])) else ''
    known={row['id']:row for lane in ('database_tables','frontend_pages','api_routes','test_cases','execution_records','domain_facts') for row in materials.get(lane,[])}
    plans={row['id']:row for row in materials['visual_plans']}
    used={pid for row in previous for pid in row.get('visual_plan_ids',[])}
    for paragraph in candidate.get('paragraphs',[]):
        material_ids=paragraph.get('project_material_ids',[]);plan_ids=paragraph.get('visual_plan_ids',[])
        if plan_ids and paragraph.get('preserve_node_id'):return '受保护或保留段落不能重写为新图表说明，请使用新的解释段落。'
        if len(plan_ids)>1:return '每个首次关联的图表需要独立解释段落，不能把多个visual_plan_ids塞入同一段。'
        if set(material_ids)-set(known) or set(plan_ids)-set(plans):return '段落关联了本次未提供的项目材料或图表计划，不能杜撰编号。'
        evidence=set(paragraph.get('evidence_ids',[]))
        for span in paragraph.get('claim_spans',[]):evidence.update(span.get('evidence_ids',[]))
        if any(not set(known[mid]['evidence_ids'])<=evidence for mid in material_ids):
            return '段落关联的项目材料没有回填实际读取的全部evidence_ids；材料编号不能代替原始依据。'
        for pid in plan_ids:
            if pid in used:return '同一图表计划重复生成；应承接已有图表，仅在首次解释段落关联visual_plan_ids。'
            if not set(plans[pid]['evidence_ids'])<=evidence:return '图表解释段落未绑定该计划实际读取的全部依据，请按计划回填evidence_ids，不编造来源。'
            used.add(pid)
    return figure_coverage_problem(candidate,context,used) if require_figures else ''


def figure_requirements(materials):
    catalogue=materials.get('visual_plans',[])
    plans=[row for row in catalogue if isinstance(row.get('spec'),dict) and row['spec'].get('kind')]
    pictures=[plan for plan in plans if plan['spec']['kind']!='three_line_table']
    return {'figure_count':len(pictures),'figure_kinds':list(dict.fromkeys(plan['spec']['kind'] for plan in pictures)),
            'required_figure_plan_ids':[plan['id'] for plan in pictures],
            'table_count':sum(plan['spec']['kind']=='three_line_table' for plan in plans),
            'required_table_plan_ids':[plan['id'] for plan in plans if plan['spec']['kind']=='three_line_table'],
            'visual_count':len(catalogue),'unclassified_visual_plan_ids':[row['id'] for row in catalogue if row not in plans],'count_limit':None,
            'policy':'图表不设张数和比例上限，按实际论证需要逐项生成并分别解释，表格不能抵充图片。'}


def figure_guidance(materials):
    requirement=figure_requirements(materials)
    if not requirement['visual_count']:return ''
    text=(f"本次已提供有依据的图片计划{requirement['figure_count']}项、{len(requirement['figure_kinds'])}种图种，"
          f"表格计划{requirement['table_count']}项；不设总张数或比例上限。"
          '逐项采用当前全部图表计划，每项关联独立解释段及全部evidence_ids，不得省略后面的计划。')
    if requirement['figure_count']:text+='表格不能抵充图片，也不能只写图片名称而不关联计划。'
    return (text+'必需图片计划ID：'+'、'.join(requirement['required_figure_plan_ids'])+
            '；必需表格计划ID：'+'、'.join(requirement['required_table_plan_ids'])+'。')


def figure_coverage_problem(candidate,context,used=()):
    if context.get('operation') in ('revise','polish','translate') or context.get('scope')=='selected_paragraphs':return ''
    instruction=' '.join(str(value or '') for value in (context.get('instruction'),(context.get('chapter_background') or {}).get('instruction')))
    if re.search(r'纯文字|仅(?:输出|生成)文字|不(?:插入|生成|使用)图表',instruction):return ''
    plans=[row for row in (context.get('chapter_materials') or {}).get('visual_plans',[]) if isinstance(row.get('spec'),dict) and row['spec'].get('kind')]
    pictures=[plan for plan in plans if plan['spec']['kind']!='three_line_table']
    if not plans:return ''
    used=set(used)
    paragraphs=candidate.get('paragraphs',[])
    # A fully specified, source-bound direct proposal is also a real picture.
    for proposal in candidate.get('visuals',[]):
        at=proposal.get('after_paragraph')
        if type(at) is not int or not 0<=at<len(paragraphs) or not str(proposal.get('explanation','')).strip():continue
        if paragraphs[at].get('preserve_node_id'):continue
        from .table_note_policy import normalize
        actual,_=normalize(proposal.get('spec') or {},context.get('table_note_policy') or (context.get('chapter_materials') or {}).get('table_note_policy',{}))
        for plan in plans:
            if actual==plan['spec'] and set(plan['evidence_ids'])<=set(proposal.get('evidence_ids',[])):
                used.add(plan['id'])
    missing=[plan for plan in pictures if plan['id'] not in used]
    if missing:
        details='；'.join(plan['id']+'（'+plan['spec']['title']+'）' for plan in missing)
        return (f'图片覆盖不足：本次提供{len(pictures)}张有依据的图片计划，实际仅关联{len(pictures)-len(missing)}张；'
                '表格不计为图片。请为以下每项补充独立解释段，返回visual_plan_ids、project_material_ids及全部evidence_ids：'+details)
    tables=[plan for plan in plans if plan['spec']['kind']=='three_line_table']
    missing=[plan for plan in tables if plan['id'] not in used]
    if missing:return '表格覆盖不足：以下已提供的表格计划尚未生成，不能因数量较多省略；请逐项补充独立解释段及计划和证据ID：'+'；'.join(plan['id']+'（'+plan['spec']['title']+'）' for plan in missing)
    return ''


def proposals(candidate,context,paragraph_node_ids=None):
    materials=context.get('chapter_materials') or {};plans={row['id']:row for row in materials.get('visual_plans',[])}
    problem=candidate_problem(candidate,context)
    if problem:raise ValueError(problem)
    result=[]
    for index,paragraph in enumerate(candidate['paragraphs']):
        for pid in paragraph.get('visual_plan_ids',[]):
            plan=plans[pid]
            value={'after_paragraph':index,'spec':deepcopy(plan['spec']),'evidence_ids':plan['evidence_ids'],
                           'explanation':paragraph['text'],'explanation_in_paragraph':True,'place_before_explanation':True,
                           'visual_plan_id':pid,'project_material_ids':plan['material_ids'],'source_material_group':plan['group']}
            if paragraph_node_ids is not None:
                if not paragraph_node_ids[index]:raise ValueError('图表计划没有对应的可编辑解释段落')
                value['after_node_id']=paragraph_node_ids[index]
            result.append(value)
    return result


def _has_visual_anchor(text,terms):
    generic={'api','case','data','id','key','name','result','state','status','table','test','title','type','value'}
    value=text.casefold()
    for term in terms:
        if not isinstance(term,str):continue
        term=term.strip()
        if re.search(r'[\u3400-\u9fff]',term):
            if len(term)>=2 and term in text:return True
        elif len(term)>=3 and term.casefold() not in generic and term.casefold() in value:
            return True
    return False


def findings(section,candidate,context):
    materials=context.get('chapter_materials')
    if not materials or context.get('operation')!='generate' or context.get('scope')=='selected_paragraphs':return []
    plans={row['id']:row for row in materials['visual_plans']};used=set();explanations={}
    for paragraph in candidate.get('paragraphs',[]):
        for pid in paragraph.get('visual_plan_ids',[]):
            used.add(pid);explanations[pid]=paragraph.get('text','')
    # Equivalent direct proposals are accepted; the supplied source-bound
    # structure remains the comparison, not a generic illustration template.
    for proposal in candidate.get('visuals',[]):
        for pid,plan in plans.items():
            if proposal.get('spec')==plan['spec'] and set(plan['evidence_ids'])<=set(proposal.get('evidence_ids',[])):
                used.add(pid);explanations[pid]=proposal.get('explanation','')
    if re.search(r'纯文字|仅(?:输出|生成)文字|不(?:插入|生成|使用)图表',context.get('instruction','')):return []
    request_text=' '.join(str(value or '') for value in (context.get('instruction'),section.get('goal'),section.get('title')))
    # Every supported diagram kind can be named explicitly, not just the old
    # five. The catalogue is shared with the planner so both agree on aliases.
    requested=set(visual_demand.explicit_kinds(request_text))
    supplied_kinds={plans[pid]['spec']['kind'] for pid in used if pid in plans}
    supplied_kinds.update(row.get('spec',{}).get('kind') for row in candidate.get('visuals',[]) if row.get('evidence_ids'))
    missing=requested-supplied_kinds
    if missing:
        return [{'kind':'chapter_material_unused','severity':'warning','paragraph_index':0,
                 'message':'本节明确要求的图种尚未提供：'+visual_demand.DIAGRAM_KINDS.get(kind,kind)+'；需按实际依据生成，材料不足则补读并说明缺口。',
                 'repair_query':'根据本节明确图种要求补充真实元素及关系，不用其他图表替代。',
                 'method':'explicit_visual_requirement','semantic_support':'not_granted'} for kind in sorted(missing)]
    result=[]
    for pid in sorted(used & set(plans)):
        plan=plans[pid];text=explanations.get(pid,'').casefold()
        if _has_visual_anchor(text,plan.get('terms',[])):continue
        index=next((i for i,row in enumerate(candidate.get('paragraphs',[]))
                    if pid in row.get('visual_plan_ids',[])),0)
        result.append({'kind':'chapter_material_visual_explanation','severity':'warning','paragraph_index':index,
                       'message':'图表说明段没有点明图表中的具体字段、模块、路由、用例或记录。',
                       'repair_query':plan['paragraph_task']+'说明段至少点出一个图表中的具体元素，并解释它与本节问题的关系。',
                       'visual_plan_id':pid,'method':'visual_plan_explanation_grounding',
                       'semantic_support':'not_granted'})
    targets=target_groups(section)
    for plan in plans.values():
        if (plan['group'] not in targets and not plan.get('demand_driven')) or plan['id'] in used:continue
        points={point for card in context.get('argument_plan',{}).get('paragraph_cards',[])
                if plan['id'] in card.get('visual_plan_ids',[]) for point in card.get('point_ids',[])}
        at=next((index for index,row in enumerate(candidate.get('paragraphs',[]))
                 if not row.get('preserve_node_id') and points & set(row.get('brief_points',[]))),0)
        result.append({'kind':'chapter_material_unused','severity':'warning','paragraph_index':at,
                       'message':'本节缺少一项与已读取项目材料对应的图表及解释段落：'+plan['spec']['title'],
                       'repair_query':plan['paragraph_task'],'visual_plan_id':plan['id'],
                       'method':'project_material_visual_coverage','semantic_support':'not_granted',
                       'visual_group':plan['group'],'visual_kind':plan['spec'].get('kind')})
    return result
