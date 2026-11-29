"""Local, opt-in tests against authorized original PDFs and visual reference observations."""
import os,json,unicodedata,re
from pathlib import Path
import pytest
from test_workbench import client,project
from app import db,parsers,knowledge_units,model_install,local_ocr
from app.literature_evidence import compile_document
INDEX=os.environ.get('PAPER_LITERATURE_CORPUS_INDEX')
REFERENCE=os.environ.get('PAPER_LITERATURE_REFERENCE')
pytestmark=pytest.mark.skipif(not INDEX or not REFERENCE,reason='Original corpus and reference require explicit local paths')

def norm(value):return re.sub(r'[^a-z0-9]','',unicodedata.normalize('NFKC',value).casefold())

@pytest.mark.parametrize('number,page',[ (4,12),(23,81),(29,6)])
def test_source_bound_numeric_observations(client,monkeypatch,number,page,tmp_path):
    monkeypatch.setattr(model_install,'status',lambda *a,**k:{'ready':False})
    index={r['number']:r for r in json.loads(Path(INDEX).read_text(encoding='utf8'))};refs=[r for r in json.loads(Path(REFERENCE).read_text(encoding='utf8'))['observations'] if r['paper']==number]
    pid=project(client);original,_=parsers.register_file(pid,Path(index[number]['path']).name,Path(index[number]['path']).read_bytes())
    db.execute('insert into bibliography(id,project_id,metadata,file_id,verification,created_at) values(?,?,?,?,?,?)',(db.uid(),pid,db.dumps({'language':'zh' if number==23 else 'en'}),original['id'],'unverified',db.now()))
    parsers.parse_file(original['id'],native_only=True)
    if number==23:
        target=db.one('select id from pages where file_id=? and page_number=?',(original['id'],page));local_ocr.page_ocr(target['id'],force=True)
    knowledge_units.build(pid,original['id']);record=compile_document(pid,original['id'])
    (tmp_path/'native-evidence.json').write_text(json.dumps(record,ensure_ascii=False),encoding='utf8')
    if number==23:
        values=[r for r in record['chart_observations'] if r['page']==page]
        assert len(values)==20,[(r['value_raw'],r.get('category_raw'),r['series']) for r in values]
        expected=[r['value'] for r in sorted(refs,key=lambda r:(r['conditions']['issuers_k'],['Li22','Ramic24','Coconut-MI','proposed'].index(r['method'])))]
        assert [r['value'] for r in values]==expected
        assert all(r['geometry_consistent'] for r in values)
        assert all(r['unit']=='byte' and r['parameters']=={'q':10,'n':30} for r in values)
        assert [int(r['category_raw']) for r in values]==[k for k in sorted({r['conditions']['issuers_k'] for r in refs}) for _ in range(4)]
        assert all(re.search(r'Li|Rami|Coconut|本文|方案',r['series'],re.I) for r in values)
    else:
        values=[r for r in record['table_observations'] if r['provenance']['page']==page]
        assert len(values)==len(refs)
        for ref in refs:
            matches=[r for r in values if r['value']==ref['value'] and (number==29 or r['operation']==ref['operation'] and norm(r['hardware'])==norm(ref['hardware']) and norm(r['method_raw'])==norm(ref['method']))]
            assert len(matches)==1,ref
            assert matches[0]['unit']==('ms' if number==4 else '%')
            if number==4:
                experiment=matches[0]['experiment']
                assert experiment['parameters']['security_bits']==128 and experiment['parameters']['n_A']==33
                assert experiment['parameters']['n_D_upper_bound_parameter']=='n_A' and experiment['statistic']=='median'
                context=' '.join(matches[0]['conditions']['quoted_context'])
                assert 'Falcon' in context and 'Dilithium' in context and 'BBS+' in context
            if number==29:
                assert matches[0]['sample']['count']==ref['test_images']
                assert matches[0]['sample']['provenance']['page']==page
    assert all(r['human_approval'] is False for r in record['chart_observations'])


def test_chinese_thesis_toc_does_not_contaminate_body(client,monkeypatch):
    monkeypatch.setattr(model_install,'status',lambda *a,**k:{'ready':False})
    index={r['number']:r for r in json.loads(Path(INDEX).read_text(encoding='utf8'))}
    from app.pdf_extraction import extract_pdf
    pages=list(extract_pdf(Path(index[8]['path']).read_bytes()))
    assert all(b['section_role']=='toc' for b in pages[8]['blocks'])
    assert any(b['section_role']=='body' and '本章' in pages[19]['text'][b['start']:b['end']] for b in pages[19]['blocks'])
    assert not any(b['section_role']=='references' for b in pages[19]['blocks'])
