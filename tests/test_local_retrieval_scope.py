from app.ai_graphs.chapter import local_read_scope


def test_read_only_retrieval_uses_distinct_input_namespaces_without_rewriting_old_receipts():
    stages=[('retrieve_and_read_materials',lambda value:value)]
    first={'manifest':{'live_input_versions':{'files':['old']}}}
    changed={'manifest':{'live_input_versions':{'files':['current']}}}
    one=local_read_scope('retrieval:initial',stages,first)
    two=local_read_scope('retrieval:initial',stages,changed)
    assert one and one!=two
    assert one==local_read_scope('retrieval:initial',stages,first)


def test_paid_and_unknown_graph_namespaces_keep_existing_fences():
    stage=[('retrieve_and_read_materials',lambda value:value)]
    assert local_read_scope('chapter',stage,{'changed':True})==''
    assert local_read_scope('retrieval:other',stage,{})==''
    assert local_read_scope('retrieval:initial',[('draft',lambda value:value)],{})==''
    assert local_read_scope('retrieval:initial',stage+[('draft',lambda value:value)],{})==''


def test_navigation_only_metadata_keeps_same_local_read_identity():
    stage=[('retrieve_and_read_materials',lambda value:value)]
    one={'manifest':{'evidence_bundle_hash':'first','source_ids':['a']}}
    two={'manifest':{'evidence_bundle_hash':'second','source_ids':['a']}}
    assert local_read_scope('retrieval:initial',stage,one)==local_read_scope('retrieval:initial',stage,two)
