from app import db, documents
from app.paper_review_checks import review
from app.paper_budget import ALLOCATOR_VERSION
from test_workbench import project
pytest_plugins = ["test_workbench"]

def make_section(client, pid, title, target=1000):
    response = client.post(f"/api/v1/projects/{pid}/sections", json={"title": title, "kind": "system_design", "target_words": target})
    assert response.status_code == 200, response.text
    return response.json()["id"]

def test_budget_draft_validate_and_confirm(client):
    pid = project(client)
    sid = make_section(client, pid, "系统设计", 1000)
    created = client.post(f"/api/v1/projects/{pid}/budget/revisions", json={"total_min": 800, "total_target": 1000, "total_max": 1400, "reserve": 0})
    assert created.status_code == 200, created.text
    payload = created.json()
    assert payload["budget"]["status"] == "draft"
    assert payload["counting_rule"]["school_requirement_status"] == "pending"
    assert payload["validation"]["feasible"]
    assert payload["sections"][0]["section_id"] == sid
    rid = payload["budget"]["id"]
    confirmed = client.post(f"/api/v1/projects/{pid}/budget/revisions/{rid}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["budget"]["status"] == "confirmed"
    current = client.get(f"/api/v1/projects/{pid}/budget")
    assert current.json()["budget"]["id"] == rid
    assert db.one("SELECT current_budget_revision_id FROM projects WHERE id=?", (pid,))["current_budget_revision_id"] == rid
    assert db.one("SELECT target_words FROM sections WHERE id=?", (sid,))["target_words"] == 1000

def test_budget_rejects_infeasible_ranges(client):
    pid = project(client)
    make_section(client, pid, "实现", 1000)
    response = client.post(f"/api/v1/projects/{pid}/budget/revisions", json={"total_min": 1000, "total_target": 1000, "total_max": 1000, "reserve": 100})
    assert response.status_code == 200
    rid = response.json()["budget"]["id"]
    section_id = response.json()["sections"][0]["section_id"]
    response = client.put(f"/api/v1/projects/{pid}/budget/revisions/{rid}", json={"sections": [{"section_id": section_id, "min": 1000, "target": 1000, "max": 1000, "weight": 1, "locked": False}]})
    assert response.status_code == 200
    validation = response.json()["validation"]
    assert not validation["feasible"]
    assert any(item["code"] == "minimum_exceeds_total_max" for item in validation["errors"])
    confirmed = client.post(f"/api/v1/projects/{pid}/budget/revisions/{rid}/confirm")
    assert confirmed.status_code == 409

def test_budget_suggestion_preserves_locked_chapter(client):
    pid = project(client)
    first = make_section(client, pid, "设计", 600)
    second = make_section(client, pid, "实现", 400)
    draft = client.post(f"/api/v1/projects/{pid}/budget/revisions", json={"total_min": 900, "total_target": 1000, "total_max": 1200, "reserve": 0}).json()
    rid = draft["budget"]["id"]
    update = client.put(f"/api/v1/projects/{pid}/budget/revisions/{rid}", json={"sections": [{"section_id": first, "min": 600, "target": 600, "max": 600, "weight": 1, "locked": True}, {"section_id": second, "min": 100, "target": 400, "max": 600, "weight": 3, "locked": False}]})
    assert update.status_code == 200, update.text
    suggestion = client.post(f"/api/v1/projects/{pid}/budget/revisions/{rid}/suggest", json={}).json()
    locked = next(item for item in suggestion["suggestions"] if item["section_id"] == first)
    assert locked["target"] == 600 and locked["locked"] is True
    assert suggestion["allocator_version"] == ALLOCATOR_VERSION

def test_budget_transfer_is_a_recorded_draft_change(client):
    pid = project(client)
    first = make_section(client, pid, "设计", 600)
    second = make_section(client, pid, "实现", 400)
    draft = client.post(f"/api/v1/projects/{pid}/budget/revisions", json={"total_target": 1000, "total_min": 900, "total_max": 1200}).json()
    rid = draft["budget"]["id"]
    response = client.post(f"/api/v1/projects/{pid}/budget/revisions/{rid}/transfers", json={"from_section_id": first, "to_section_id": second, "amount": 100, "reason": "实现章节需要补充流程说明"})
    assert response.status_code == 200, response.text
    assert any(event["kind"] == "transfer" for event in response.json()["events"])
    values = {item["section_id"]: item["target"] for item in response.json()["sections"]}
    assert values[first] == 500 and values[second] == 500

def test_section_budget_endpoint_reports_actual_count(client):
    pid = project(client)
    sid = make_section(client, pid, "绪论", 1000)
    draft = client.post(f"/api/v1/projects/{pid}/budget/revisions", json={"total_target": 1000, "total_min": 800, "total_max": 1200}).json()
    response = client.get(f"/api/v1/sections/{sid}/budget")
    assert response.status_code == 200
    assert response.json()["budget"]["actual_count"] == 0
    saved = client.put(f"/api/v1/sections/{sid}/content", json={"document": documents.text_document("中文正文"), "base_revision_id": None})
    assert saved.status_code == 200
    refreshed = client.get(f"/api/v1/sections/{sid}/budget")
    assert refreshed.json()["budget"]["actual_count"] == 4


def test_review_reports_budget_range_deviation():
    document = documents.text_document("中文")
    report = review({"paper_sections": [{"section_id": "s1", "title": "设计", "kind": "system_design", "document": document}]}, [{"id": "s1", "title": "设计", "kind": "system_design", "target_words": 100, "min_words": 0, "max_words": 1}])
    assert any(item["code"] == "section_above_budget_max" for item in report["findings"])
    metric = report["section_metrics"][0]
    assert metric["in_range"] is False


def test_school_rule_confirmation_requires_source_and_calibrated_sample(client):
    from app import manuscript_counts
    pid=project(client);make_section(client,pid,"系统设计",1000)
    draft=client.post(f"/api/v1/projects/{pid}/budget/revisions",json={"total_min":800,"total_target":1000,"total_max":1400,"reserve":0}).json()
    rid=draft["budget"]["id"];rule=draft["counting_rule"]
    incomplete={"counting_rule":{**rule,"school_requirement_status":"confirmed"}}
    rejected=client.put(f"/api/v1/projects/{pid}/budget/revisions/{rid}",json=incomplete)
    assert rejected.status_code==422 and "来源" in rejected.text
    evidence={"institution":"验收样例院系","title":"毕业论文写作要求","source_ref":"fixture://school-rule","source_hash":"a"*64,"locator":"第2页 字数口径"}
    calibration={"comparator":"指定版本的 Word","accepted":True,"verified_by":"测试作者","samples":[{"label":"混合中英文样例","comparator_count":30,"workbench_count":32,"note":"差异来自英文单词计数规则","source_hash":"b"*64}]}
    updated=client.put(f"/api/v1/projects/{pid}/budget/revisions/{rid}",json={"counting_rule":{**rule,"school_requirement_status":"confirmed","evidence":evidence,"calibration":calibration}})
    assert updated.status_code==200,updated.text
    assert updated.json()["counting_rule"]["calibration"]["samples"][0]["delta"]==2
    confirmed=client.post(f"/api/v1/projects/{pid}/budget/revisions/{rid}/confirm",json={"expected_hash":updated.json()["revision_hash"]})
    assert confirmed.status_code==200,confirmed.text
    frozen=__import__('app.export_checks',fromlist=['freeze']).freeze(pid)
    report=manuscript_counts.snapshot_report(frozen,rid)
    assert report["school_compliance_claim_supported"] is True
    assert report["school_evidence"]["source_hash"]=="a"*64
    assert report["calibration_deltas"]==[{"label":"混合中英文样例","delta":2}]
    assert "不构成学校认证" in report["note"]
