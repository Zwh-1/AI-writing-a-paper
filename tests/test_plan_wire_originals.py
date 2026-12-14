from copy import deepcopy
import pytest
from fastapi import HTTPException
from app import db,paper_plan_runtime,paper_review_wire
from app.writing_request import compact_model_context,WIRE_FIELD
from app.writing_agent.common import digest


def original_context():
    prose='已有论文的完整正文及其限制。'*12000
    condition={'applies_to':'本次任务','clauses':['条件、否定和例外不得合并。'*35]}
    originals=[{'id':'e'+str(i),'kind':'code','conditions':deepcopy(condition),
                'payload':{'text':'独立原始代码范围'+str(i)+'。'*250,
                           'locations':[{'line':n,'column':0,'end_column':80,
                                         'source_page':1,'confidence':1.0} for n in range(24)]}}
               for i in range(3)]
    upstream='仅这一段属于实际消费的上游范围。'*50
    return {'existing_text':prose+upstream+prose,
            'project_evidence':originals,'knowledge_context':{'upstream_text':upstream}},originals,upstream


def guard_fixture(monkeypatch,originals,upstream):
    monkeypatch.setattr(paper_plan_runtime.plans,'validate_current',lambda *a,**k:{})
    monkeypatch.setattr(paper_plan_runtime,'semantic_hash',lambda *a:'hash')
    from app.writing_agent import evidence
    by_id={row['id']:row for row in originals}
    monkeypatch.setattr(evidence,'get',lambda pid,eid,remote=True:by_id[eid])
    return {'paper_plan':{'revision_id':'accepted','section_id':'s','semantic_hash':'hash',
        'required_evidence_ids':list(by_id),
        'upstream_inputs':[{'section_id':'up','text_hash':digest(upstream)}]}}


def test_both_source_guards_validate_restored_writing_wire(monkeypatch):
    context,originals,upstream=original_context();manifest=guard_fixture(monkeypatch,originals,upstream)
    wire=compact_model_context(context)
    assert wire[WIRE_FIELD]['schema']=='writing.wire.structured_text.v4'
    assert 'id' not in wire['project_evidence'][0]
    paper_plan_runtime.validate_manifest('pid',manifest,context=wire)
    paper_plan_runtime.validate_wire('pid',manifest,db.dumps(wire))
    assert context['project_evidence']==originals


def test_standalone_record_wire_keeps_source_identity_checks(monkeypatch):
    context,originals,upstream=original_context();manifest=guard_fixture(monkeypatch,originals,upstream)
    wire=paper_review_wire.compact(context)
    assert paper_review_wire.FIELD in wire
    paper_plan_runtime.validate_manifest('pid',manifest,context=wire)
    paper_plan_runtime.validate_wire('pid',manifest,db.dumps(wire))


def test_wire_restoration_does_not_accept_missing_original_or_tampering(monkeypatch):
    context,originals,upstream=original_context();manifest=guard_fixture(monkeypatch,originals,upstream)
    context['project_evidence']=originals[:-1]
    with pytest.raises(HTTPException) as error:
        paper_plan_runtime.validate_manifest('pid',manifest,context=compact_model_context(context))
    assert error.value.detail['missing_evidence_ids']==['e2']
    complete,_,_=original_context();wire=compact_model_context(complete)
    wire['existing_text']+='篡改限定条件'
    with pytest.raises(ValueError):paper_plan_runtime.validate_manifest('pid',manifest,context=wire)
