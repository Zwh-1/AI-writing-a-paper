"""Match saved review scopes to known responses without approving their findings."""
import hashlib
from . import db, documents, security
from .writing_agent.common import digest

STAGES=frozenset({'paper_chunk','paper_chunk_coverage','paper_navigation','paper_cross_passages','paper_cross_coverage'})


def archived_response(metadata):
    identity=metadata.get('output_blob')
    if not identity:return False
    try:
        raw=security.safe_object(identity).read_bytes()
        return hashlib.sha256(raw).hexdigest()==identity and isinstance(db.loads(raw.decode('utf-8')),dict)
    except (OSError,UnicodeError,ValueError):return False


def checkpointed_runs(task,output):
    """A completed response is covered by an exact persisted scope, even when
    a later cross-chapter check failed. Pending, unknown and unpriced rows stay
    subject to their existing acknowledgement and expense guards.
    """
    report=output.get('whole_paper_review') or {}
    current_hash=output.get('paper_hash')
    if not current_hash or report.get('paper_hash')!=current_hash:return set()
    from .paper_writing import paper_hash
    if paper_hash(output)!=current_hash:return set()
    candidates={row['section_id']:row for row in output.get('paper_sections',[])}
    scoped={}
    reported=set(report.get('run_ids',[]))
    versions=report.get('reviewed_sections') or {}
    for record in report.get('chunks',[]):
        sid=record.get('section_id');candidate=candidates.get(sid)
        if not candidate:continue
        version=candidate.get('revision_id') or ('candidate:'+digest(candidate['document'])[:24])
        nodes=record.get('node_ids') or []
        actual={node.get('attrs',{}).get('nodeId') for node in documents.nodes(candidate['document'])}
        if (not nodes or len(nodes)!=len(set(nodes)) or not set(nodes)<=actual
                or record.get('revision_id')!=version or versions.get(sid)!=version
                or record.get('scope_id')!=digest([version,nodes])):continue
        receipt=record.get('coverage_receipt') or {}
        initial=receipt.get('initial_run_id')
        if initial in reported:scoped[initial]=(sid,record['scope_id'],'paper_chunk',None)
        follow=receipt.get('followup') or {}
        ids=[follow.get('run_id'),*follow.get('run_ids',[]),*[row.get('run_id') for row in follow.get('batches',[])]]
        for identity in ids:
            if identity in reported:scoped[identity]=(sid,record['scope_id'],'paper_chunk_coverage',initial)
    covered=set()
    for run in db.rows('SELECT id,status,cost,manifest FROM generation_runs WHERE task_id=? AND project_id=?',
                       (task['id'],task['project_id'])):
        if run['id'] not in reported or run['status']!='completed' or run['cost'] is None:continue
        metadata=db.loads(run['manifest'],{})
        stage=metadata.get('stage')
        if stage not in STAGES or not archived_response(metadata):continue
        if metadata.get('paper_hash')==current_hash:
            covered.add(run['id']);continue
        scope=scoped.get(run['id'])
        if not scope:continue
        sid,scope_id,expected_stage,initial=scope
        if (stage==expected_stage and metadata.get('scope_id')==scope_id
                and metadata.get('section_id') in (None,sid)
                and metadata.get('writing_task_id')==task['id']
                and (initial is None or metadata.get('coverage_followup_for')==initial)):
            covered.add(run['id'])
    return covered
