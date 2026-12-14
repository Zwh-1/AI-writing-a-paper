import json
import pytest
from test_workbench import client,project
from test_expense_evidence import configured,tariff
from app import db,expense_evidence as e,summary_billing as billing


def test_image_input_upper_bound_is_imported_scoped_and_reserved(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid);key='expense-fixture-secret'
    doc={**tariff(cfg),'image_input_price_upper_bound':.1,'image_input_price_unit':'per_image'}
    response=client.post(f'/api/v1/projects/{pid}/expenses/tariffs/primary',files={'file':('quote.json',json.dumps(doc).encode(),'application/json')})
    assert response.status_code==200,response.text
    resolved=e.resolve_config(pid,cfg,key)
    assert resolved['image_input_price_upper_bound']==.1
    assert e.source_for(resolved,billing.key_hash(key))
    assert e.preflight(pid,resolved,key,images=True)
    ordinary,_=billing.request_reservation(resolved,'system','user')
    image,proof=billing.request_reservation(resolved,'system','user',images=[{},{}])
    assert image==pytest.approx(ordinary+.2) and proof['image_input_count']==2
    assert proof['image_input_upper_reservation']==.2
    with pytest.raises(billing.BudgetExceeded):e.preflight(pid,{**resolved,'image_input_price_upper_bound':0},key,images=True)
    assert 'image_input_price_upper_bound' not in e.resolve_config(pid,{**cfg,'model':'another'},key)


def test_image_input_quote_requires_explicit_unit(client,monkeypatch):
    pid=project(client);cfg=configured(monkeypatch,pid)
    doc={**tariff(cfg),'image_input_price_upper_bound':.1}
    response=client.post(f'/api/v1/projects/{pid}/expenses/tariffs/primary',files={'file':('quote.json',json.dumps(doc).encode(),'application/json')})
    assert response.status_code==422


def test_image_input_reservation_obeys_single_request_ceiling():
    cfg={'input_price':1,'output_price':4,'max_output_tokens':1024,'max_request_cost':.05,'image_input_price_upper_bound':.1}
    with pytest.raises(billing.BudgetExceeded,match='费用上限'):billing.request_reservation(cfg,'a','b',images=[{}])


def test_read_proof_cache_never_shares_a_changed_image_upper_bound():
    from app.expense_ledger_read import proof_scope,source
    seen=[]
    def resolve(cfg,key):
        seen.append(cfg['image_input_price_upper_bound']);return cfg['image_input_price_upper_bound']
    with proof_scope():
        assert source({'image_input_price_upper_bound':.1},'same-key',resolve)==.1
        assert source({'image_input_price_upper_bound':.2},'same-key',resolve)==.2
    assert seen==[.1,.2]
