"""A frozen formatting plan shared by preview, rendering and final checks."""
from . import db,security,rule_engine
from .writing_agent.common import digest
DEFAULT = {'font':'宋体','latin_font':'Times New Roman','font_size':12,'line_spacing':1.5,'line_spacing_points':None,'alignment':'justify',
           'first_line_chars':2,'margin_top':25,'margin_bottom':25,'margin_left':30,'margin_right':25,
           'heading_font':'黑体','reference_superscript':True}


def resolve(pid,package=None,settings=None,section=None,project=None):
    p=project or security.require_project(pid)
    if package is None and project is None:package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(p['rule_package_id'],pid))
    if section and project is None:
        from .rule_registry import bind_ancestors
        section=bind_ancestors(section,pid=pid)
    configured=db.setting('format:'+pid,{}) if settings is None else settings
    result={**DEFAULT,**(configured or {})};all_rules=[];values={};origins={};conflicts=[];overrides=[]
    from .rule_semantics import compile_rule,effective,decoded
    from .rule_registry import LABELS,canonical,parts,scope_matches
    for original in db.loads(package['rules'],[]) if package else []:
        if original.get('modality') not in ('mandatory','recommended'):continue
        sem=compile_rule(original);rule=effective(original,sem)
        if 'format' not in sem['stages'] or sem['document_kind']!='graduation_thesis':continue
        kinds=[part['kind'] for part in parts(section)] if section else [k for k in LABELS if k!='global']
        applicable=[]
        for kind in kinds:
            op='translate' if kind=='abstract_en' else 'generate'
            if op not in sem['operations']:continue
            if section and not scope_matches(rule['scope'],section,kind):continue
            if not section and not scope_matches(rule['scope'],{'id':''},kind):continue
            context={'paper_type':p['paper_type'],'section_kind':kind,'language':'en' if kind=='abstract_en' else 'zh','operation':op,'document_kind':'graduation_thesis','pipeline_stage':'format','target_component':sem['target'],'output_profile':'docx'}
            if rule_engine.condition_matches(rule.get('conditions',{}),context):applicable.append(kind)
        if not applicable:continue
        if not section and 'body' not in applicable and rule.get('scope') in ('global','body'):
            role='abstract_en_body' if set(applicable)=={'abstract_en'} else 'abstract_body' if set(applicable)=={'abstract'} else 'references_body' if set(applicable)=={'reference'} else None
            rule['_body_component_target']=role or 'section_only'
        all_rules.append(rule)
        if rule.get('checker')!='format_value' or rule['modality']!='mandatory':continue
        if not section and (rule.get('scope','global') not in ('global','body') or 'body' not in applicable):continue
        value=decoded(rule.get('value'),{});key=value.get('key')
        if key not in rule_engine.FORMAT_KEYS or 'expected' not in value:continue
        values.setdefault(key,[]).append(value['expected']);origins.setdefault(key,[]).append(rule['id'])
    for key,choices in values.items():
        if len({db.dumps(v) for v in choices})==1:
            result[key]=choices[0]
            if key in (configured or {}) and configured[key]!=choices[0]:overrides.append({'component':'body','key':key,'configured':configured[key],'effective':choices[0],'rule_ids':origins[key],'reason':'已发布强制检查值优先于普通配置'})
        else:conflicts.append({'key':key,'values':choices,'rule_ids':origins[key]})
    from .format_rule_styles import compile_styles,compile_rule as compile_style
    components,component_conflicts,component_origins=compile_styles(all_rules)
    by_id={r['id']:r for r in all_rules}
    name=('abstract_body' if canonical(section['kind'])=='abstract' else 'abstract_en_body' if canonical(section['kind'])=='abstract_en' else 'references_body' if canonical(section['kind'])=='reference' else 'body') if section else 'body'
    for component in dict.fromkeys(['body',name]):
        for key,value in components.get(component,{}).items():
            source=by_id.get(component_origins.get(component,{}).get(key),{})
            mandatory=source.get('modality')=='mandatory'
            if key in values:continue
            if mandatory or key not in (configured or {}):
                if key in (configured or {}) and configured[key]!=value:overrides.append({'component':component,'key':key,'configured':configured[key],'effective':value,'rule_id':source.get('id'),'reason':'已发布强制格式优先；例外须修改规则或登记裁决'})
                result[key]=value
    custom_components=(configured or {}).get('component_styles') or {}
    for component,fields in custom_components.items():
        if not isinstance(fields,dict):continue
        for key,value in fields.items():
            source_id=component_origins.get(component,{}).get(key);source=by_id.get(source_id,{})
            if source.get('modality')=='mandatory' and components.get(component,{}).get(key)!=value:
                overrides.append({'component':component,'key':key,'configured':value,'effective':components[component][key],'rule_id':source_id,'reason':'已发布强制组件属性优先于普通样式设置'})
            else:components.setdefault(component,{})[key]=value
    conflicts.extend(component_conflicts)
    manual=[{'rule_id':r['id'],'statement':r['statement'],'scope':r['scope'],'modality':r['modality']} for r in all_rules if r.get('category')=='format' and r.get('checker')=='manual' and not compile_style(r) and r.get('_body_component_target')!='section_only']
    plan={'schema':'rules.formatting.v1','config':result,'conflicts':conflicts,'rule_ids':origins,'components':components,'component_sources':component_origins,'manual_rules':manual,'configuration_overrides':overrides,'package_id':p.get('rule_package_id')}
    plan['version']=digest(plan)
    return plan
