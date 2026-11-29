"""Read current manuscripts with their original provenance for revision checks."""
from . import db,documents
from .writing_agent import evidence
from .writing_agent.provenance import revision_permissions


def prepare(task,section,revision):
    pid=task['project_id'];revision_permissions(pid,revision['id'])
    from .writing_live import prepare as prepare_live
    context,manifest,observed=prepare_live(pid,section,section['goal']+' '+section['title'],task['id'])
    doc=db.loads(revision['document'],{})
    source_ids=set();unit_ids=set();reading_ids=set();eids=set()
    for node in documents.nodes(doc):
        attrs=node.get('attrs',{})
        source_ids.update(attrs.get('sourceIds',[]));unit_ids.update(attrs.get('knowledgeUnitIds',[]))
        reading_ids.update(attrs.get('documentReadingIds',[]));eids.update(attrs.get('evidenceIds',[]))
    for row in db.rows('SELECT source_ids FROM citations WHERE revision_id=?',(revision['id'],)):
        source_ids.update(db.loads(row['source_ids'],[]))
    for sid in sorted(source_ids):observed.append(evidence.sync_source(pid,sid,'literature'))
    for uid in sorted(unit_ids):observed.append(evidence.sync_unit(pid,uid))
    for rid in sorted(reading_ids):observed.append(evidence.sync_reading(pid,rid))
    observed.extend(evidence.get(pid,eid,remote=True) for eid in sorted(eids))
    actual={row['id']:row for row in observed}
    for eid in actual:evidence.get(pid,eid,remote=True)
    context['project_evidence']=list(actual.values())
    manifest.update(manuscript_review_revisions={section['id']:revision['id']},
        evidence_versions={eid:row['origin_version'] for eid,row in actual.items()},
        permission_stamps={eid:evidence.permission_stamp(pid,eid) for eid in actual})
    return context,manifest
