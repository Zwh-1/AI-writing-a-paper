"""Exact failed review scopes recover without disturbing completed siblings."""
import pytest
from app.review_length_recovery import plan_groups
from app.writing_agent.common import digest


def scope(nodes,revision='revision'):
    return digest([revision,[row['node_id'] for row in nodes]])


def test_nested_failure_changes_only_its_own_group_and_preserves_coverage():
    nodes=[{'node_id':str(i)} for i in range(11)]
    parent={'scope_id':scope(nodes),'run_id':'parent'}
    first,gaps=plan_groups(nodes,lambda values:True,'revision',[parent])
    assert not gaps and [len(row) for row in first]==[5,5,3]
    failures=[parent,{'scope_id':scope(first[1]),'run_id':'child'}]
    second,gaps=plan_groups(nodes,lambda values:True,'revision',failures)
    assert not gaps and second[0]==first[0] and second[-1]==first[-1]
    assert scope(second[0])==scope(first[0]) and scope(second[-1])==scope(first[-1])
    assert all(len(row)==2 for row in second[1:-1])
    assert {row['node_id'] for group in second for row in group}=={row['node_id'] for row in nodes}
    assert all(set(row['node_id'] for row in group)<=set(row['node_id'] for row in first[1]) for group in second[1:-1])


@pytest.mark.parametrize('failed_scope',[None,'unrelated-scope'])
def test_unmatched_failure_never_resplits_a_successful_plan(failed_scope):
    nodes=[{'node_id':str(i)} for i in range(9)]
    groups,gaps=plan_groups(nodes,lambda values:len(values)<=4,'revision',[{'scope_id':failed_scope}])
    assert not gaps and [len(row) for row in groups]==[4,4,3]


def test_changed_revision_does_not_inherit_old_failed_scope():
    nodes=[{'node_id':str(i)} for i in range(8)]
    groups,gaps=plan_groups(nodes,lambda values:True,'new',[{'scope_id':scope(nodes)}])
    assert groups==[nodes] and not gaps


def test_single_failed_passage_is_never_replayed_as_smaller_than_itself():
    nodes=[{'node_id':'one'}]
    groups,gaps=plan_groups(nodes,lambda values:True,'revision',[{'scope_id':scope(nodes)}])
    assert groups==[nodes] and not gaps


def test_acknowledged_length_recovery_splits_changed_candidate_without_reusing_old_receipt():
    nodes=[{'node_id':str(i)} for i in range(11)]
    parent={'scope_id':scope(nodes,'old'),'run_id':'priced-acknowledged'}
    first,gaps=plan_groups(nodes,lambda values:True,'corrected',[parent],recover_changed_scope=True)
    assert not gaps and [len(group) for group in first]==[5,5,3]
    assert all(scope(group,'corrected')!=parent['scope_id'] for group in first)
    child={'scope_id':scope(first[1],'corrected'),'run_id':'later-child'}
    second,gaps=plan_groups(nodes,lambda values:True,'corrected',[parent,child],recover_changed_scope=True)
    assert not gaps and second[0]==first[0] and second[-1]==first[-1]
    assert all(len(group)==2 for group in second[1:-1])
    assert {node['node_id'] for group in second for node in group}=={node['node_id'] for node in nodes}


def test_changed_candidate_without_confirmed_failure_keeps_original_plan():
    nodes=[{'node_id':str(i)} for i in range(11)]
    groups,gaps=plan_groups(nodes,lambda values:True,'corrected',[],recover_changed_scope=True)
    assert groups==[nodes] and not gaps
