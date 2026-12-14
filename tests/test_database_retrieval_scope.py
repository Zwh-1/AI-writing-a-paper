"""Selected-file retrieval must never materialize unrelated document bodies."""
import pytest
from fastapi import HTTPException
from app import db, knowledge_service as service, knowledge_units as units
from test_workbench import client, project
from test_knowledge_unit_integration import library


def test_selected_file_scope_preserves_results_and_checks_only_selected_parse(client,monkeypatch):
    pid=project(client)
    first,_,_=library(client,pid,'第一个资料包含必须保留的限制条件。')
    other,_,_=library(client,pid,'第二个资料不能读入第一个文件的检索范围。')
    expected=[row for row in service.eligible(pid) if row['file_id']==first['id']]
    assert expected
    checked=[];original=units.parse_current
    def current(parsed,file):
        checked.append(file['id']);return original(parsed,file)
    monkeypatch.setattr(units,'parse_current',current)
    actual=service.eligible(pid,file_ids=[first['id']])
    assert actual==expected
    assert checked==[first['id']] and other['id'] not in checked
    client.patch('/api/v1/files/'+first['id'],json={'egress':'local_only'})
    assert service.eligible(pid,remote=True,file_ids=[first['id']])==[]


def test_search_rejects_foreign_file_before_loading_eligible_text(client,monkeypatch):
    pid=project(client);other=project(client,'其他项目')
    foreign,_,_=library(client,other)
    monkeypatch.setattr(service,'eligible',lambda *a,**kw:pytest.fail('file scope must be validated before scanning text'))
    with pytest.raises(HTTPException):
        service.search(pid,'条件',file_ids=[foreign['id']])
