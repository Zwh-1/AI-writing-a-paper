"""Admission is account scoped and counts actual completed attempts."""
from datetime import datetime,timezone
from app import db,provider_health


def row(identity,output=7000,thinking=False):
    return {'id':identity,'status':'completed','updated_at':datetime.fromtimestamp(100000,timezone.utc).isoformat(),
        'usage':db.dumps({'input_tokens':10000,'output_tokens':output,
                         'raw':{'completion_tokens_details':{'reasoning_tokens':1000 if thinking else 0}}}),
        'output_limit':6144,'requested_thinking':0}


CONFIG={'base_url':'https://fixture.invalid','model':'fixture','protocol':'openai'}


def test_two_distinct_recent_parameter_violations_reject_new_sends(monkeypatch):
    monkeypatch.setattr(db,'rows',lambda *args,**kwargs:[row('a'),row('b')])
    value=provider_health.delivery_admission(CONFIG,'synthetic',100001)
    assert not value['can_send'] and value['state']=='parameter_violation'
    assert value['probe_sent'] is False


def test_one_attempt_joined_twice_is_not_two_failures(monkeypatch):
    monkeypatch.setattr(db,'rows',lambda *args,**kwargs:[row('a'),row('a')])
    assert provider_health.delivery_admission(CONFIG,'synthetic',100001)['can_send']


def test_completed_similar_load_and_old_violations_are_distinguished(monkeypatch):
    monkeypatch.setattr(db,'rows',lambda *args,**kwargs:[row('a',output=2000),row('b',output=2000)])
    value=provider_health.delivery_admission(CONFIG,'synthetic',100001)
    assert value['state']=='observed_load' and value['observed_large_requests']==2
    assert not value['availability_guaranteed']
    assert provider_health.delivery_admission(CONFIG,'synthetic',200000)['state']=='unverified_load'
