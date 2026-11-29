import math
from app.paper_visual_layout import _flow_nodes
from app.visual_generation import render_bundle
from app.visual_delivery import quality,RASTER_SPEC


def tree():
    return {'kind':'module','title':'条件检查结构','nodes':[{'id':'root','label':'检查对象'}]+[{'id':'n'+str(i),'label':'边界条件'+str(i)} for i in range(5)],'edges':[{'source':'root','target':'n'+str(i),'label':''} for i in range(5)]}


def test_wide_fanout_preserves_nodes_and_edges_with_readable_page_width():
    spec=tree();width,height,placed=_flow_nodes(spec)
    assert width<=850 and {n['id'] for n in placed}=={n['id'] for n in spec['nodes']}
    boxes=[n['box'] for n in placed]
    for i,a in enumerate(boxes):
        assert 0<=a[0]<a[2]<=width and 0<=a[1]<a[3]<=height
        for b in boxes[i+1:]:assert a[2]<=b[0] or b[2]<=a[0] or a[3]<=b[1] or b[3]<=a[1]
    positions={n['id']:n for n in placed}
    assert all(positions[e['source']]['box'][3]<positions[e['target']]['box'][1] for e in spec['edges'])


def test_native_bundle_meets_physical_resolution_and_minimum_text():
    spec={'width_mm':150,'target_dpi':300,'minimum_text_pt':7};bundle=render_bundle(tree(),spec)
    meta={**bundle['vector_metadata'],'width':bundle['size'][0],'delivery_spec':spec}
    actual=quality(meta,150)
    assert actual['resolution_status']==actual['text_status']=='pass'
    assert bundle['size'][0]>=math.ceil(150*300/25.4)
    assert bundle['svg'].count(b'<text')>=6


def test_custom_raster_spec_does_not_leak_to_later_render():
    spec=tree();spec['nodes']=spec['nodes'][:2];spec['edges']=spec['edges'][:1]
    large=render_bundle(spec,{'width_mm':200,'target_dpi':450})
    regular=render_bundle(spec,{'width_mm':150,'target_dpi':300})
    assert large['size'][0]>=math.ceil(200*450/25.4)>regular['size'][0]
    assert RASTER_SPEC.get() is None
