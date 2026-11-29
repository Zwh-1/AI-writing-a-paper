"""Version-aware commands for ordinary non-concurrent rule API tests."""
from app import db
from app.rule_semantics import revision

def patch(client,url,**kwargs):
    rid=url.split('/rules/',1)[1].split('/')[0]
    body={**kwargs.get('json',{})}
    row=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if row and 'edit_revision' not in body and 'expected_revision' not in body:body['edit_revision']=revision(row)
    return client.request('PATCH',url,**{**kwargs,'json':body})

def put(client,url,**kwargs):
    rid=url.split('/rules/',1)[1].split('/')[0]
    body={**kwargs.get('json',{})}
    row=db.one('SELECT * FROM rules WHERE id=?',(rid,))
    if row and 'edit_revision' not in body and 'expected_revision' not in body:body['edit_revision']=revision(row)
    return client.request('PUT',url,**{**kwargs,'json':body})
