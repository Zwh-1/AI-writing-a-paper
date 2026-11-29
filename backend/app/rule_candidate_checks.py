"""Run deterministic, in-scope rules on unadopted candidate objects."""
from . import db,documents
from .rule_engine import evaluate

def check(pid,section,document,applications,*,visuals_complete=True):
    checks=[];findings=[]
    allowed={'word_min','word_max','word_range','required_terms','forbidden_terms','keyword_min','keyword_max','heading_min'}
    if visuals_complete:allowed.update({'figure_min','table_min'})
    revision={'id':'candidate','document':db.dumps(document),'text':documents.plain(document)}
    for application in applications:
        if application.get('checker') not in allowed or application.get('target')=='document':continue
        row={**application,'scope':section['id'],'operations':db.dumps([application.get('operation','generate')])}
        # The caller already selected the concrete operation, scope and conditions.
        row['conditions']={}
        for result in evaluate(row,pid,[{**section,'current_revision_id':None}],[],revisions={section['id']:revision}):
            checks.append(result)
            if result['result'] in {'fail','unknown'}:
                findings.append({'kind':'rule_application','rule_id':row['id'],'severity':'blocker' if row.get('modality')=='mandatory' else 'warning',
                    'message':result['message'],'repair_query':row.get('statement',result['message']),'method':'deterministic_candidate_rule',
                    'paragraph_index':0,'excerpt':next((p.get('text','') for p in documents.nodes(document) if p.get('type')=='text'),'')})
    return {'checks':checks,'findings':findings,'complete':all(r['result']!='unknown' for r in checks),'passed':not any(f['severity']=='blocker' for f in findings)}
