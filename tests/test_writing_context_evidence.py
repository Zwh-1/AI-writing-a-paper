from test_workbench import client, project, section, file
from app import db, knowledge_units as units, writing_retrieval as service
from app.writing_agent import evidence as writing_evidence
from app.resource_refs import make


def _three_unit_paper(client):
    pid = project(client)
    sid = section(client, pid)
    text = (
        "\u524d\u7f6e\u4e0a\u4e0b\u6587\uff1a\u7814\u7a76\u5bf9\u8c61\u662f\u4e24\u4e2a\u6559\u5b66\u73ed\u3002\n\n"
        "\u547d\u4e2d\u6bb5\uff1a\u4ec5\u62a5\u544a\u77ed\u671f\u6d4b\u8bd5\u7ed3\u679c\u3002\n\n"
        "\u540e\u7f6e\u4e0a\u4e0b\u6587\uff1a\u672a\u8986\u76d6\u8de8\u6821\u957f\u671f\u590d\u73b0\u3002"
    )
    original = file(client, pid, text)
    parsed = units.build(pid, original["id"])
    assert len(parsed["units"]) == 3
    return pid, sid, parsed["units"]


def test_writing_read_includes_neighbours_for_claim_scope(client):
    pid, sid, units_list = _three_unit_paper(client)
    bundle = service.read(pid, sid, [make(pid, "unit", units_list[1]["id"])], "\u7ed3\u8bba\u9002\u7528\u8303\u56f4")
    evidence = "".join(item["text"] for item in bundle["primary_evidence"])
    assert "\u7814\u7a76\u5bf9\u8c61\u662f\u4e24\u4e2a\u6559\u5b66\u73ed" in evidence
    assert "\u672a\u8986\u76d6\u8de8\u6821\u957f\u671f\u590d\u73b0" in evidence
    assert bundle["primary_evidence"][0]["requested_scope_complete"] is True


def test_writing_read_fails_closed_when_neighbour_is_excluded(client):
    pid, sid, units_list = _three_unit_paper(client)
    db.execute("UPDATE knowledge_units SET review_state='excluded' WHERE id=?", (units_list[2]["id"],))
    bundle = service.read(pid, sid, [make(pid, "unit", units_list[1]["id"])], "\u7ed3\u8bba\u9002\u7528\u8303\u56f4")
    assert not bundle["primary_evidence"]
    assert any("source_ref" in gap for gap in bundle["gaps"])


def test_registered_read_evidence_uses_same_neighbour_scope(client):
    pid, sid, units_list = _three_unit_paper(client)
    bundle = service.read(pid, sid, [make(pid, "unit", units_list[1]["id"])], "\u7ed3\u8bba\u9002\u7528\u8303\u56f4")
    source_ref = bundle["primary_evidence"][0]["source_ref"]
    observed = writing_evidence.sync_unit(
        pid, source_ref["id"], {"before": 1, "after": 1, "max_chars": 16000}
    )
    current = writing_evidence.get(pid, observed["id"], remote=True)
    assert current["version_current"] is True
    text = current["payload"]["text"]
    assert "\u7814\u7a76\u5bf9\u8c61\u662f\u4e24\u4e2a\u6559\u5b66\u73ed" in text
    assert "\u672a\u8986\u76d6\u8de8\u6821\u957f\u671f\u590d\u73b0" in text
