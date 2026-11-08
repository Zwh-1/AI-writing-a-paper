"""Parent-task research directory and review of frozen candidate documents."""
from .. import db,documents,resource_refs
from . import journal,runner
from .contracts import digest

def prior_questions(task,query):
    from ..parsers import tokens
    from .api import authorized
    words=set(tokens(query).split());items=[]
    for row in db.rows("SELECT * FROM deepagent_runs WHERE task_id=? AND project_id=? AND status IN ('completed','limited') AND result_blob IS NOT NULL ORDER BY created_at",(task['id'],task['project_id'])):
        authorized(task['project_id'],row)
        value=journal.read(row['result_blob'])
        for question in value['questions']:
            if words&set(tokens(question['question']).split()):
                items.append({'research_run_id':row['id'],'section_id':row['section_id'],'question':question,
                    'findings':[f for f in value['findings'] if set(f['evidence_ids'])&set(question['evidence_ids'])],
                    'classification':'derived_analysis','requires_original_read':True})
    return {'data':{'items':items[:20],'scope':'same_parent_task_and_current_sources'}}

def review(task,output,payload):
    from .adapters import ReadingAdapter
    from ..writing_agent import profiles
    from ..paper_writing import validate_request,paper_hash
    refs=[];file_ids=set();sections=[]
    for item in output['paper_sections']:
        meta=item.get('manifest',{});refs.extend(meta.get('resource_refs',[]));file_ids.update(meta.get('file_ids',[]))
        sections.append({'section_id':item['section_id'],'revision_id':digest(item['document']),'candidate_hash':digest(item['document']),'title':item['title'],
            'paragraphs':[{'node_id':n.get('attrs',{}).get('nodeId'),'text':documents.plain({'type':'doc','content':[n]})} for n in item['document'].get('content',[])],
            'document':item['document']})
    refs=list({digest(ref):ref for ref in refs}.values());catalog=[]
    for row in db.rows('SELECT u.id,p.file_id FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id JOIN knowledge_heads h ON h.parse_id=p.id WHERE p.project_id=?',(task['project_id'],)):
        if row['file_id'] in file_ids:catalog.append({'id':row['id'],'source_ref':resource_refs.make(task['project_id'],'unit',row['id'])})
    class PaperAdapter(ReadingAdapter):
        def validate(self):validate_request(task);return super().validate()
    adapter=PaperAdapter(task,{'question':'跨章核对术语、事实、数值、条件和论证依赖。每项发现标出给定section_id、revision_id、node_id，提出待采用修订建议，不自动修改正文。','sections':sections},
        {'resource_refs':refs,'file_ids':sorted(file_ids),'paper_candidate_hash':paper_hash(output)},profiles.current_default(task['project_id']),catalog)
    return runner.run(task,adapter,mode='cross_chapter_review',episode_key='paper-review:'+paper_hash(output))

def directory(task):
    return [{'research_run_id':row['id'],'section_id':row['section_id'],'status':row['status'],
        'questions':journal.read(row['result_blob'])['questions'] if row['result_blob'] else []}
        for row in db.rows('SELECT * FROM deepagent_runs WHERE task_id=? ORDER BY created_at',(task['id'],))]
