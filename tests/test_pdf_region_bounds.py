from types import SimpleNamespace
import pytest
from app import pdf_extraction as extraction


@pytest.mark.parametrize('box',[[28.5,-510.56,814.5,567.56],[-2,0,30,50],[0,0,900,100],[10,30,5,40]])
def test_offpage_table_candidate_keeps_native_text_without_crop(box):
    table=SimpleNamespace(bbox=box,extract=lambda:[['header','value'],['a','b']])
    def crop(*args,**kwargs):raise AssertionError('invalid region must never be cropped')
    page=SimpleNamespace(bbox=(0,0,841.92,594.96),width=841.92,height=594.96,
        horizontal_edges=[],rects=[],curves=[],find_tables=lambda:[table],crop=crop)
    lines=[{'text':'原生文字仍应保留','bbox':[40,30,200,50]}]
    regions,warnings=extraction._regions(page,lines)
    assert regions==[] and any('保留原生文字' in w for w in warnings)
    assert lines[0]['text']=='原生文字仍应保留'


def test_tiny_floating_point_overshoot_clamps_to_page_without_changing_valid_table(monkeypatch):
    box=[-1e-8,20,100,80];crops=[]
    table=SimpleNamespace(bbox=box,extract=lambda:[['header','value'],['a','b']])
    def crop(value):crops.append(value);return SimpleNamespace(extract_words=lambda **kw:[])
    page=SimpleNamespace(bbox=(0,0,200,100),width=200,height=100,
        horizontal_edges=[],rects=[],curves=[],find_tables=lambda:[table],crop=crop)
    monkeypatch.setattr(extraction,'infer_table',lambda words,box,caption:{'text':'header | value','cells':[]})
    regions,warnings=extraction._regions(page,[])
    assert crops==[(0,20,100,80)] and regions[0]['kind']=='table' and not warnings
