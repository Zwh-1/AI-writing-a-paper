"""Geometry and delivery checks for module and structure trees."""
import copy
import io
import pytest
from PIL import Image
from app.paper_visual_tree import layout_tree
from app.paper_visuals import TEMPLATES,validate_spec
from app.paper_visual_render import render_diagram,_intersects
from app.paper_visual_layout import _hits_segment
from app.visual_delivery import render_vector,vector_metadata,quality


def star(kind='module'):
    return validate_spec({'kind':kind,'title':'平台四层职责',
        'nodes':[{'id':'root','label':'平台设计'}, *[
            {'id':str(i),'label':label} for i,label in enumerate([
                '交互层\n角色入口','服务层\n模板材料与业务记录',
                '链上执行层\n凭证状态约束','密码学约束层\n条件证明'])]],
        'edges':[{'source':'root','target':str(i)} for i in range(4)]})


@pytest.mark.parametrize('kind',['module','structure'])
def test_siblings_keep_depth_and_routes_stay_outside_nodes(kind):
    spec=star(kind);width,height,nodes,routes=layout_tree(spec)
    by_id={n['id']:n for n in nodes}
    assert {by_id[str(i)]['rank'] for i in range(4)}=={1}
    assert len({by_id[str(i)]['box'][0] for i in range(4)})==1
    assert height<800 and width<1000
    for i,node in enumerate(nodes):
        assert all(not _intersects(node['box'],other['box']) for other in nodes[i+1:])
    for edge,points in routes:
        for a,b in zip(points,points[1:]):
            assert a[0]==b[0] or a[1]==b[1]
            assert not any(_hits_segment(n['box'],a,b) for n in nodes)


def test_nested_tree_keeps_every_edge_and_does_not_depend_on_node_order():
    spec=copy.deepcopy(TEMPLATES['module']);first=layout_tree(spec)
    spec['nodes'].reverse();second=layout_tree(spec)
    assert {n['id']:n['box'] for n in first[2]}=={n['id']:n['box'] for n in second[2]}
    assert [edge for edge,_ in first[3]]==spec['edges']


@pytest.mark.parametrize('edges',[
    [{'source':'a','target':'b'},{'source':'b','target':'a'}],
    [{'source':'a','target':'c'},{'source':'b','target':'c'}],
    [{'source':'b','target':'c'},{'source':'c','target':'b'}],
])
def test_non_tree_graphs_are_never_silently_pruned(edges):
    spec={'nodes':[{'id':k,'label':k} for k in 'abc'],'edges':edges}
    assert layout_tree(spec) is None


@pytest.mark.parametrize('kind',['module','structure'])
def test_png_and_svg_keep_text_readable_at_thesis_placement_width(kind):
    spec=star(kind);png,size=render_diagram(spec)
    with Image.open(io.BytesIO(png)) as image:
        assert image.size==size and min(size)>=1080
    svg=render_vector(spec)
    assert '密码学约束层'.encode() in svg
    metadata=vector_metadata(svg)
    assert quality(metadata)['text_status']=='pass'


def test_non_rectangular_semantics_keep_the_general_renderer():
    spec=star('structure');spec['nodes'][0]['shape']='decision'
    assert layout_tree(spec) is None
    png,size=render_diagram(spec)
    assert png and min(size)>=1080


def test_location_annotations_are_measured_as_part_of_the_label():
    spec=star();spec['nodes'][0].update(label='第一行\n第二行\n第三行',location='on_chain')
    _,_,nodes,_=layout_tree(spec)
    root=next(node for node in nodes if node['id']=='root')
    assert root['box'][3]-root['box'][1]==pytest.approx(19*1.45*4+28)
