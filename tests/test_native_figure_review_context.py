from copy import deepcopy
import json
from app import documents
from app.writing_agent.paper_pipeline import review_blocks


def context(text):
    return json.loads(text.split('[原生图与说明结构上下文]',1)[1])


def native_document(explanation_id='after', reverse_id='figure', explanation_first=False):
    figure={'type':'figure','attrs':{'nodeId':'figure','artifactId':'asset','assetVersionId':'pinned',
        'caption':'平台架构','figurePurpose':'design_schematic','explanationNodeId':explanation_id}}
    paragraph={'type':'paragraph','attrs':{'nodeId':'after','describesFigureId':reverse_id},
        'content':[{'type':'text','text':'各层的实际职责说明。'}]}
    return documents.normalize({'type':'doc','content':[paragraph,figure] if explanation_first else [figure,paragraph]})


def test_real_figure_and_standalone_explanation_survive_in_same_body_unit():
    doc=native_document();before=deepcopy(doc);blocks=review_blocks(doc)
    assert len(blocks)==1 and blocks[0][0]['attrs']['nodeId']=='after'
    meta=context(blocks[0][1])[0]
    assert meta['native_figure']['caption']=='平台架构'
    assert meta['native_figure']['assetVersionId']=='pinned'
    assert meta['explanation_binding']=={'declared_node_id':'after','node_exists':True,
        'node_type':'paragraph','describes_figure_id':'figure','occurs_after_figure':True,
        'reverse_bound_node_ids':['after']}
    assert blocks[0][1].startswith('各层的实际职责说明。') and doc==before
    assert '未在此执行图像视觉核验' in meta['scope']


def test_missing_declared_explanation_is_reported_without_inventing_binding():
    blocks=review_blocks(native_document(explanation_id='absent'))
    binding=context(blocks[0][1])[0]['explanation_binding']
    assert binding['declared_node_id']=='absent' and binding['node_exists'] is False
    assert binding['occurs_after_figure'] is None and binding['reverse_bound_node_ids']==['after']


def test_reverse_binding_to_missing_figure_remains_detectable():
    doc=documents.normalize({'type':'doc','content':[{'type':'paragraph',
        'attrs':{'nodeId':'p','describesFigureId':'missing'},'content':[{'type':'text','text':'说明'}]}]})
    assert context(review_blocks(doc)[0][1])==[{'native_explanation':{
        'node_id':'p','declared_describesFigureId':'missing','target_type':None,'target_present':False}}]


def test_preceding_explanation_and_wrong_reverse_target_are_not_marked_valid():
    blocks=review_blocks(native_document(reverse_id='wrong',explanation_first=True))
    binding=context(blocks[0][1])[0]['explanation_binding']
    assert binding['occurs_after_figure'] is False and binding['describes_figure_id']=='wrong'
    assert binding['reverse_bound_node_ids']==[]


def test_figure_only_document_has_an_explicit_nonempty_review_unit():
    doc=native_document();doc['content']=doc['content'][:1]
    blocks=review_blocks(doc)
    assert len(blocks)==1 and blocks[0][2]=='figure'
    assert context(blocks[0][1])[0]['explanation_binding']['node_exists'] is False


def test_unrelated_body_blocks_keep_exact_text_for_paid_review_reuse():
    doc=native_document();plain=documents.text_document('独立正文')['content'][0]
    doc['content'].insert(0,plain);blocks=review_blocks(doc)
    assert blocks[0]==(plain,'独立正文','paragraph')
    assert len(blocks)==2


def test_each_figure_is_preserved_even_with_a_shared_explanation():
    doc=native_document();second=deepcopy(doc['content'][0]);second['attrs'].update(nodeId='second',caption='另一图')
    doc['content'].insert(1,second);blocks=review_blocks(doc)
    figures=[x['native_figure']['nodeId'] for x in context(blocks[0][1]) if 'native_figure' in x]
    assert figures==['figure','second']


def test_table_explanation_binding_and_table_note_are_real_context_not_a_missing_figure():
    doc=documents.normalize({'type':'doc','content':[
        {'type':'table','attrs':{'nodeId':'table','caption':'关键字段','note':'联合唯一（链标识，合约地址，代币标识）','explanationNodeId':'explanation'},
         'content':[{'type':'tableRow','content':[{'type':'tableCell','content':documents.text_document('chainId')['content']}]}]},
        {'type':'paragraph','attrs':{'nodeId':'explanation','describesFigureId':'table'},'content':[{'type':'text','text':'表后说明。'}]}]})
    blocks=review_blocks(doc);assert len(blocks)==2
    assert '联合唯一（链标识，合约地址，代币标识）' in blocks[0][1]
    metadata=context(blocks[1][1]);assert metadata[0]['native_table']['caption']=='关键字段'
    assert metadata[0]['native_table']['note']=='联合唯一（链标识，合约地址，代币标识）'
    assert metadata[1]['native_explanation']=={'node_id':'explanation','declared_describesFigureId':'table','target_type':'table','target_present':True}
    assert 'figure_present' not in blocks[1][1]
