"""Pure extraction of protected summary anchors, independent of SDK internals."""
import hashlib,json,re

FIELDS={'conditions','limitations','not_established','support','status','coverage','evidence_ids',
        'passage_ids','question_id','question_ids','gap_ids','units','unit','tool_call_id','role',
        'kind','origin_type','classification','semantic_support','verification','state','scope','complete',
        'evidence','use_for_writing','actual_execution','executed_at','run_id'}
PATTERN=re.compile(r'\d|不|未|无|非|仅|尚|禁止|待|条件|如果|否则|除非|定义|计划|候选|采用|执行|假设|范围|局限|\b(?:not|never|only|pending|unknown|partial|planned|candidate|unverified|if|unless|except|condition)\b',re.I)


def anchors(messages):
    result=[];seen=set()
    def add(index,path,text):
        key=(index,path,text)
        if key in seen:return
        seen.add(key)
        result.append({'message_index':index,'path':path,'text':text,
                       'sha256':hashlib.sha256(text.encode()).hexdigest()})
    def walk(value,index,path=''):
        if isinstance(value,dict):
            for key,child in value.items():
                if key in FIELDS:add(index,path+'/'+key,json.dumps(child,ensure_ascii=False,separators=(',',':')))
                else:walk(child,index,path+'/'+key)
        elif isinstance(value,list):
            for at,child in enumerate(value):walk(child,index,path+'/'+str(at))
        elif isinstance(value,str):
            if value[:1] in ('{','['):
                try:walk(json.loads(value),index,path+'/json');return
                except (ValueError,TypeError):pass
            for at,span in enumerate(re.split(r'\n|(?<=[。！？!?])',value)):
                if PATTERN.search(span):add(index,path+'/span:'+str(at),span)
        elif isinstance(value,(int,float)) and not isinstance(value,bool):add(index,path,json.dumps(value))
    for index,message in enumerate(messages):walk(message,index)
    return result
