"""Shared field contracts for project and outline write entry points."""
import math
import re
from fastapi import HTTPException

PAPER_TYPES={'software_system','experimental','survey','review'}
SECTION_KINDS={'body','abstract','abstract_en','introduction','literature','requirements',
    'system_design','implementation','methods','methodology','results','discussion',
    'conclusion','references','acknowledgements','appendix'}
BRIEF_FIELDS={'question','objective','method','scope','author','school','major','supervisor'}


def fail(field,message):
    raise HTTPException(422,{'code':'INVALID_FIELD','path':field,'message':message})


def text(value,field,limit,nonempty=False):
    if not isinstance(value,str) or len(value)>limit or nonempty and not value.strip():
        fail(field,'须为'+('非空' if nonempty else '')+f'字符串，最多{limit}字')
    return value.strip() if nonempty else value


def integer(value,field,lower,upper):
    if type(value) is not int or not lower<=value<=upper:
        fail(field,f'须为{lower}至{upper}之间的整数')
    return value


def project_fields(body,create=False):
    values=({'title':'','paper_type':'software_system','brief':{},'target_words':15000,'budget':20} if create else {})
    values.update({k:v for k,v in body.items() if k in ('title','paper_type','brief','target_words','budget','stage','archived')})
    for key,value in list(values.items()):
        if key=='title':values[key]=text(value,key,300,True)
        elif key=='paper_type':
            if not isinstance(value,str) or value not in PAPER_TYPES:fail(key,'论文类型无效')
        elif key=='brief':
            if not isinstance(value,dict) or set(value)-BRIEF_FIELDS:fail(key,'简报字段无效')
            for name,item in value.items():text(item,'brief.'+name,5000)
        elif key=='target_words':integer(value,key,500,300000)
        elif key=='budget':
            if type(value) not in (int,float) or not math.isfinite(value) or value<0:fail(key,'预算须为非负有限数值')
        elif key=='archived':
            if type(value) not in (int,bool) or value not in (0,1):fail(key,'归档值须为布尔值或0/1')
            values[key]=int(value)
        elif key=='stage':
            text(value,key,80,True)
            if not re.fullmatch(r'[a-z][a-z0-9_]*',value):fail(key,'项目阶段标识无效')
    return values


def section_fields(body):
    values={k:v for k,v in body.items() if k in ('title','kind','position','target_words','goal','dependencies','state','parent_id')}
    for key,value in list(values.items()):
        if key=='title':values[key]=text(value,key,300,True)
        elif key=='kind':
            if not isinstance(value,str) or value not in SECTION_KINDS:fail(key,'章节类型无效')
        elif key=='target_words':integer(value,key,0,300000)
        elif key=='position':integer(value,key,0,1000000)
        elif key=='goal':text(value,key,10000)
        elif key=='parent_id':
            if value is not None:text(value,key,100,True)
        elif key=='dependencies':
            if not isinstance(value,list) or len(value)>1000 or any(not isinstance(x,str) or not x or len(x)>100 for x in value):fail(key,'依赖须为章节标识数组')
            if len(set(value))!=len(value):fail(key,'依赖章节重复')
        elif key=='state':
            if not isinstance(value,str) or value not in ('empty','draft','user_reviewed'):fail(key,'归档请使用专用接口')
    return values
