"""Independent quantities retain their literal clause and distinct counting units."""
import re,hashlib

def checks(statement):
    result=[]
    for match in re.finditer(r'[^。；;\n]+',statement):
        clause=match.group()
        if re.search(r'约|左右|一般|原则上|建议|不宜',clause):continue
        if '参考文献' in clause:
            number=re.search(r'(?:不少于|至少)\s*(\d+)\s*篇',clause)
            if number:result.append({'checker':'reference_min','value':int(number[1]),'rule_key':'reference_min','quote':clause,'unit':'bibliographic_entry'})
        foreign=re.search(r'(?:不少于|至少)\s*(\d+)\s*篇\s*外文',clause)
        if foreign:result.append({'checker':'reference_foreign_min','value':int(foreign[1]),'rule_key':'reference_foreign_min','quote':clause,'unit':'foreign_language_bibliographic_entry'})
    unique={}
    for value in result:
        value['id']=hashlib.sha256((value['checker']+':'+str(value['value'])+':'+value['quote']).encode()).hexdigest()[:24]
        unique[(value['checker'],value['value'])]=value
    return list(unique.values())
