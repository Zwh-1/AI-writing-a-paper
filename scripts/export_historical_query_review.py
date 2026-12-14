"""Export successful historical retrieval prompts and new-corpus candidates for human labeling.

The source database is opened read-only. This emits an annotation worksheet only;
it does not assign gold labels or write evaluation rows.
"""
import argparse, json, os, sqlite3, sys, time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--source-project',default='bcc2b1c6944946508906ee6e0ecaa80a')
parser.add_argument('--target-project',required=True)
args=parser.parse_args()
if not os.environ.get('PAPER_DATA_DIR'):raise SystemExit('Set PAPER_DATA_DIR to the isolated workspace')
DATA=Path(os.environ['PAPER_DATA_DIR']).resolve();allowed=(ROOT/'.runtime'/'knowledge-rebuilds').resolve()
if allowed not in DATA.parents:raise SystemExit(f'Workspace must remain under {allowed}')
sys.path[:0]=[str(ROOT/'.runtime'/'python-deps'),str(ROOT/'.runtime'/'advanced-deps'),str(ROOT),str(ROOT/'backend')]
from app import db,knowledge_service,knowledge_units
if db.setting('clean_rebuild_source_project')!=args.source_project:raise SystemExit('Source project marker does not match this clean rebuild')
if not db.one('SELECT id FROM projects WHERE id=?',(args.target_project,)):raise SystemExit('Target project not found')
source_path=ROOT/'data'/'workbench.sqlite3'
source=sqlite3.connect(source_path.resolve().as_uri()+'?mode=ro',uri=True);source.row_factory=sqlite3.Row
rows=source.execute("SELECT id,status,payload,created_at FROM tasks WHERE project_id=? AND kind='knowledge_graphrag_query' AND status='succeeded' ORDER BY created_at,id",(args.source_project,)).fetchall();source.close()
by_query={}
for row in rows:
 payload=json.loads(row['payload'] or '{}');query=payload.get('query')
 if not isinstance(query,str) or not query.strip():continue
 item=by_query.setdefault(query,{'query':query,'source_task_records':[]})
 item['source_task_records'].append({'task_id':row['id'],'mode':payload.get('mode'),'created_at':row['created_at'],'status':row['status']})
if not by_query:raise SystemExit('No successful historical GraphRAG queries found')
cases=[]
for index,item in enumerate(by_query.values(),1):
 started=time.perf_counter();result=knowledge_service.search(args.target_project,item['query'],10,collection='all')
 hits=[]
 for hit in result.get('items',[]):
  unit_id=hit.get('knowledge_unit_id')
  context=knowledge_units.read(args.target_project,unit_id,before=1,after=1,max_chars=40000) if unit_id else {}
  hits.append({'unit_id':hit.get('knowledge_unit_id'),'unit_hash':hit.get('unit_hash'),'file_id':hit.get('file_id'),
   'file':hit.get('name'),'page':hit.get('page_number'),'origin':hit.get('origin'),
   'excerpt':hit.get('text','')[:500],'excerpt_too_short':len(hit.get('text','').strip())<80,
   'semantic_support':'not_checked','context_read_status':context.get('status'),'neighbor_context':context.get('text','')[:1600],
   'context_complete':context.get('requested_scope_complete'),'context_requirements':[{'unit_id':x.get('unit_id'),'relation':x.get('relation'),'kind':x.get('kind'),'status':x.get('status')} for x in context.get('context_requirements',[])]})
 cases.append({**item,'case_id':f'historical-{index:02d}','authorship_status':'historical_successful_task_input_not_independently_attributed_to_author',
  'gold_status':'pending_human_source_page_and_scope_label','expected_unit_ids':[],
  'retrieval_snapshot':{'elapsed_ms':round((time.perf_counter()-started)*1000,2),'mode':result.get('mode'),
   'pipeline':result.get('unit_pipeline'),'warnings':result.get('warnings',[]),'top_hits':hits}})
output={'schema':'historical_retrieval_annotation_draft.v1','source_project_id':args.source_project,'target_project_id':args.target_project,
 'generated_at':db.now(),'source_database_read_only':True,'external_requests':False,
 'instructions':'历史成功任务中的查询语句是工作负载候选；不能据此假定由作者亲自输入。请确认问题真实性/代表性，并逐条标注正确文献、原文页码、必要邻接上下文及可接受范围。当前expected_unit_ids故意为空，尚不可作为金标准或直接计算Recall。',
 'cases':cases}
path=DATA/'historical-query-annotation-draft.json';path.write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf-8')
print(json.dumps({'path':str(path),'unique_historical_queries':len(cases),'source_task_records':sum(len(c['source_task_records']) for c in cases),'gold_labeled':0,'elapsed_ms':[c['retrieval_snapshot']['elapsed_ms'] for c in cases]},ensure_ascii=False))
