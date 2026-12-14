"""Six connected author workflows; reads never launch tasks or write records."""
import sqlite3
from fastapi import APIRouter, HTTPException, Query
from pydantic import Field
from .resource_contracts import WriteContract
from . import work_assistant_inbox as inbox, work_assistant_activity as activity
from . import work_assistant_gaps as gaps, work_assistant_mentor as mentor
from .work_assistant_evidence import graph

router=APIRouter()
PREFIX='/projects/{pid}/work-assistant'

class Batch(WriteContract):
    decisions: list[inbox.Decision] = Field(min_length=1,max_length=50)

class PlanCandidate(WriteContract):
    expected_stamp: str

@router.get(PREFIX+'/inbox')
def list_inbox(pid, offset:int=Query(0,ge=0), limit:int=Query(30,ge=1,le=100)):
    return inbox.inbox(pid,offset,limit)

@router.post(PREFIX+'/inbox/classify')
def classify(pid,body:inbox.Classify):return inbox.classify(pid,body)

@router.post(PREFIX+'/inbox/confirm')
def confirm(pid,body:Batch):
    if len({d.file_id for d in body.decisions})!=len(body.decisions):raise HTTPException(422,'同一批次不能重复确认同一文件')
    try:return inbox.confirm(pid,body.decisions)
    except sqlite3.IntegrityError as error:raise HTTPException(409,'相同内容已存在该用途的原件，请核对重复资料') from error

@router.get(PREFIX+'/resume')
def resume(pid,task_offset:int=Query(0,ge=0),task_limit:int=Query(12,ge=1,le=50)):
    return activity.resume(pid,task_offset,task_limit)

@router.post(PREFIX+'/checkpoint')
def checkpoint(pid,body:activity.Checkpoint):return activity.save_checkpoint(pid,body)

@router.get(PREFIX+'/gaps')
def list_gaps(pid):return gaps.listing(pid)

@router.post(PREFIX+'/gaps')
def create_gap(pid,body:gaps.GapCreate):return gaps.create(pid,body)

@router.patch(PREFIX+'/gaps/{identity}')
def update_gap(pid,identity,body:gaps.GapUpdate):return gaps.update(pid,identity,body)

@router.post(PREFIX+'/gaps/{identity}/plan-candidate')
def plan_candidate(pid,identity,body:PlanCandidate):return gaps.plan_candidate(pid,identity,body.expected_stamp)

@router.get(PREFIX+'/catalogue')
def catalogue(pid):return gaps.catalogue(pid)

@router.get(PREFIX+'/impacts')
def impacts(pid):return activity.impacts(pid)

@router.post(PREFIX+'/impacts/{sid}/review')
def review_impact(pid,sid,body:activity.ImpactReview):return activity.review_impact(pid,sid,body)

@router.get(PREFIX+'/evidence')
def evidence(pid, section_id:str|None=None, file_id:str|None=None, query:str=Query('',max_length=500)):
    return graph(pid,section_id,file_id,query)

@router.get(PREFIX+'/mentor')
def mentor_items(pid):return mentor.listing(pid)

@router.post(PREFIX+'/mentor/import')
def import_mentor(pid,body:mentor.Import):return mentor.ingest(pid,body)

@router.post(PREFIX+'/mentor/{identity}/transition')
def mentor_transition(pid,identity,body:mentor.Transition):return mentor.transition(pid,identity,body)
