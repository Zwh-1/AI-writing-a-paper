"""Automatic table notes require an applicable published instruction."""
from copy import deepcopy
import re
from fastapi import HTTPException
from . import db,security

VERSION='table.notes.v1'
GUIDANCE='规则未要求表注时，三线表note必须为空；不输出独立“注：”“表注：”段落。必要约束和结果限制由正文分析说明。'


def from_rules(rules):
    required=[];forbidden=[]
    for rule in rules:
        if rule.get('modality')!='mandatory':continue
        for clause in re.split(r'[。；;\n]',rule.get('statement','')):
            if not re.search(r'表注|表下注释|表下注',clause):continue
            if re.search(r'禁止|不得|不应|无需|无须|不需|不用|不必|不添加|不使用|不要求|不强制|并非|不一定',clause):
                forbidden.append(rule['id']);continue
            # Formatting a note, or a conditional example, does not require one.
            if re.search(r'如有|若有|如需|必要时|如果|仅当|仅在|需要时|视情况|可选|可以|允许',clause):continue
            if re.search(r'(?:必须|应当|需要|要求|须|应|需).{0,6}(?:提供|添加|附加|编写|给出|有).{0,5}(?:表注|表下注释|表下注)',clause):
                required.append(rule['id'])
    return {'version':VERSION,'auto_generate':bool(required) and not forbidden,
            'required_rule_ids':list(dict.fromkeys(required)),
            'forbidden_rule_ids':list(dict.fromkeys(forbidden))}


def resolve(pid,section=None,*,package_id=None,operation='generate'):
    project=security.require_project(pid)
    identity=package_id or project.get('rule_package_id')
    package=db.one('SELECT * FROM rule_packages WHERE id=? AND project_id=?',(identity,pid)) if identity else None
    if identity and not package:raise HTTPException(409,'表注策略对应的规则包不存在或不属于当前项目')
    if isinstance(section,str):section=security.require_section(section)
    if section and section.get('id'):
        stored=db.one('SELECT * FROM sections WHERE id=? AND project_id=?',(section['id'],pid))
        if not stored:raise HTTPException(404,'表注策略对应的章节不属于当前项目')
        section={**stored,**section}
    if package:
        from .rules import applicable
        scoped=section or {'id':'','kind':'','title':''}
        selected=applicable(package,scoped,operation)
    else:selected=[]
    result=from_rules(selected)
    result.update(rule_package_id=identity,rule_package_version=package['version'] if package else None)
    return result


def normalize(spec,policy):
    result=deepcopy(spec);suppressed=''
    if result.get('kind')=='three_line_table' and not policy.get('auto_generate',False):
        suppressed=result.get('note','')
        result['note']=''
    return result,suppressed


def candidate_problem(candidate,context):
    policy=context.get('table_note_policy')
    if policy is None or policy.get('auto_generate'):return ''
    plans={p['id']:p for p in (context.get('chapter_materials') or {}).get('visual_plans',[])}
    has_table=any(row.get('spec',{}).get('kind')=='three_line_table' for row in candidate.get('visuals',[]))
    has_table=has_table or any(plans.get(identity,{}).get('spec',{}).get('kind')=='three_line_table'
                             for row in candidate.get('paragraphs',[]) for identity in row.get('visual_plan_ids',[]))
    def note_paragraph(text):
        text=re.sub(r'^[\s*_`>\-（(【\[]+','',text)
        return re.match(r'^(?:表注|注释|附注|备注|注(?:\s*\d+)?)\s*[：:]',text)
    explanations=[row.get('text','') for row in candidate.get('paragraphs',[])]
    explanations.extend(row.get('explanation','') for row in candidate.get('visuals',[]) if row.get('spec',{}).get('kind')=='three_line_table')
    if has_table and any(note_paragraph(text) for text in explanations):
        return '当前适用规则未要求表注，禁止生成独立“注：”或“表注：”段落；必要限定应融入普通正文解释，表格note须为空。'
    return ''
