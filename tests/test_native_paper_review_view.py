"""Native table/citation structure survives the text-only review view."""
from copy import deepcopy
from app import documents
from app.writing_agent.paper_pipeline import review_blocks


def test_native_table_is_one_complete_review_unit_without_losing_cells():
    doc=documents.normalize({'type':'doc','content':[
        {'type':'paragraph','content':[{'type':'text','text':'表前说明。'}]},
        {'type':'table','attrs':{'caption':'关键字段'},'content':[
            {'type':'tableRow','content':[{'type':'tableHeader','content':documents.text_document(v)['content']} for v in ('字段','约束')]},
            {'type':'tableRow','content':[{'type':'tableCell','content':documents.text_document(v)['content']} for v in ('tokenId','联合唯一')]}]},
        {'type':'paragraph','content':[{'type':'text','text':'表后说明。'}]}]})
    before=deepcopy(doc);blocks=review_blocks(doc)
    assert [kind for _,_,kind in blocks]==['paragraph','table','paragraph']
    table,text,_=blocks[1]
    assert table['attrs']['nodeId']==doc['content'][1]['attrs']['nodeId']
    assert all(value in text for value in ('关键字段','字段','约束','tokenId','联合唯一'))
    assert doc==before


def test_inline_native_objects_remain_explicit_without_object_replacement_glyphs():
    doc=documents.normalize({'type':'doc','content':[{'type':'paragraph','content':[
        {'type':'text','text':'依据'}, {'type':'citation','attrs':{'citationId':'reference'}},
        {'type':'text','text':'，见'}, {'type':'crossReference','attrs':{'targetId':'table','targetSectionId':'section'}}]}]})
    _,text,kind=review_blocks(doc)[0]
    assert kind=='paragraph' and '\ufffc' not in text
    assert '[原生文献引用:reference]' in text and '[原生图表引用:table]' in text
