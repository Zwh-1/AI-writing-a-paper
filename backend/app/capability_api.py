"""Capability catalogue and on-demand capability retrieval endpoints.

The path is ``capability-catalogue`` rather than ``capabilities`` on purpose:
``GET /projects/{pid}/capabilities`` already answers the runtime feature
switches that the desktop shell reads at boot, and two different answers behind
one URL is a contract bug waiting to happen.
"""
from fastapi import APIRouter

from . import capability_index as index
from . import capability_match as matching

router = APIRouter()
BASE = '/projects/{pid}/capability-catalogue'


@router.get(BASE)
def catalogue(pid: str, snapshot_id: str = '', query: str = '', kind: str = '',
              limit: int = 60, cursor: str = ''):
    """List or search the structured capability catalogue."""
    return index.catalogue(pid, snapshot_id or None, query=query, kind=kind,
                           limit=limit, cursor=cursor)


@router.get(BASE + '/status')
def status(pid: str, snapshot_id: str = ''):
    return matching.status(pid, snapshot_id or None)


@router.post(BASE + '/index')
def build(pid: str, body: dict):
    """Publish the capability index for one snapshot; vocabulary goes through PUT."""
    return index.build(pid, body.get('snapshot_id'), force=bool(body.get('force')))


@router.post(BASE + '/match')
def match(pid: str, body: dict):
    """Match one or more requirement descriptions to capabilities."""
    snapshot_id = body.get('snapshot_id', '')
    if body.get('requirements') is not None:
        return matching.match_many(pid, snapshot_id, body['requirements'],
                                   limit=body.get('limit', 3),
                                   token_budget=body.get('token_budget', 12000))
    return matching.match(pid, snapshot_id, body.get('requirement', ''),
                          limit=body.get('limit', 6),
                          token_budget=body.get('token_budget', 12000),
                          kinds=body.get('kinds'),
                          include_dependencies=body.get('include_dependencies', True))


@router.post(BASE + '/context')
def context(pid: str, body: dict):
    """Load only the code ranges the matcher selected for a requirement."""
    return matching.pack(pid, body.get('snapshot_id', ''), body.get('requirement', ''),
                         token_budget=body.get('token_budget', 12000),
                         limit=body.get('limit', 6),
                         max_bytes=body.get('max_bytes', 6000))


@router.put(BASE + '/vocabulary')
def vocabulary(pid: str, body: dict):
    """Extend the naming glossary and ignore lists, then rebuild on request."""
    return index.set_vocabulary(pid, body)


@router.get(BASE + '/{capability_id}')
def capability(pid: str, capability_id: str, snapshot_id: str = ''):
    return index.get(pid, capability_id, snapshot_id or None)


@router.patch(BASE + '/{capability_id}')
def annotate(pid: str, capability_id: str, body: dict):
    """Correct or extend one derived capability; the derivation is not rewritten."""
    return index.annotate(pid, capability_id, body)


@router.delete(BASE + '/{capability_id}/annotation')
def unannotate(pid: str, capability_id: str):
    return index.annotate(pid, capability_id, {}, clear=True)
