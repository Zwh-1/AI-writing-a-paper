"""Literal candidate inventory and completeness proof; not a semantic verdict."""
import re,hashlib
VERSION='rule.obligation.inventory.v1'
def inventory(text):
    result=[]
    for match in re.finditer(r'[^\n。！？；;]+[。！？；;]?',text):
        literal=match.group().strip()
        if not re.search(r'必须|不得|不少于|不超过|要求|应当|建议|需要|均需|(?:应|需)(?:说明|提供|记录|包含|对应|有|使用|采用|保持|标注|控制|满足|填写|列出)|至少|至多|首行|行距|字体|(?:^|\s)应(?:采用|使用|包含)',literal):continue
        start=match.start()+len(match.group())-len(match.group().lstrip())
        result.append({'id':hashlib.sha256((str(start)+':'+literal).encode()).hexdigest()[:20],
            'start':start,'end':start+len(literal),'quote':literal,'status':'potential_obligation_not_adjudicated'})
    return result

def coverage(text,items):
    spans=[]
    for item in items:
        quote=item.get('quote','')
        if not quote:continue
        # Every occurrence is a possible match, not a fabricated merged quotation.
        at=0
        while True:
            pos=text.find(quote,at)
            if pos<0:break
            spans.append((pos,pos+len(quote)));at=pos+max(1,len(quote))
    missing=[];covered=[]
    for obligation in inventory(text):
        if any(a<=obligation['start'] and b>=obligation['end'] for a,b in spans):covered.append(obligation['id'])
        else:missing.append(obligation)
    return {'schema':VERSION,'candidate_count':len(covered)+len(missing),'covered_ids':covered,'missing':missing,
            'complete':not missing,'semantic_satisfaction':False}

def split_unit(unit,max_chars=4200):
    text=unit['text']
    if len(text)<=max_chars:return [unit]
    # Cuts occur on paragraph or sentence boundaries and retain replayable offsets.
    boundaries=[m.end() for m in re.finditer(r'\n\s*\n|[。！？；;]',text)]+[len(text)]
    result=[];start=0
    while start<len(text):
        ends=[n for n in boundaries if start<n<=start+max_chars]
        if not ends:raise ValueError('原件单个不可分对象超过预算，需定位原图或完整对象后处理')
        end=max(ends);child={**unit,'id':unit['id']+'@'+str(start)+'-'+str(end),'text':text[start:end],
            'parent_unit_id':unit['id'],'parent_hash':unit.get('hash'),
            'locator':{**unit.get('locator',{}),'parent_unit_id':unit['id'],'parent_char_start':start,'parent_char_end':end}}
        child['hash']=hashlib.sha256(child['text'].encode()).hexdigest();result.append(child);start=end
    return result
