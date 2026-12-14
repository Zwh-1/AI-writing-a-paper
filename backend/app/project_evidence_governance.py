"""Project-source evidence governance.

This module keeps static source evidence, runtime observations, and human review
separate while reusing the repository snapshot and writing evidence contracts.
"""
from __future__ import annotations

import re
from typing import Any

from . import db, security
from .writing_agent.common import blob, digest, owned, fail, state, unblob
from .writing_agent import evidence

_SCOPE_DECISIONS = {"pending", "include", "exclude"}
_CARD_STATES = {"open", "accepted", "needs_revision", "rejected"}
_CLAIM_STATES = {"unreviewed", "supported", "partial", "blocked", "rejected"}
_RUN_RESULTS = {"succeeded", "failed", "incomplete", "outcome_unknown"}
_SECRET_KEY = re.compile(r"(secret|token|password|credential|api[_-]?key|private[_-]?key|mnemonic)", re.I)
_SECRET_VALUE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*|\bsk-[A-Za-z0-9_-]{16,}|((?:api[_-]?key|secret|password)\s*[=:]\s*)[^\s,;]+")


def _json(value: Any, default):
    return value if isinstance(value, type(default)) else default


def _redact(value, key=""):
    if _SECRET_KEY.search(str(key)):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str):
        return _SECRET_VALUE.sub(lambda m: (m.group(1) or m.group(2) or "") + "[REDACTED]", value)
    return value


def _ready_snapshot(pid: str, snapshot_id: str):
    snapshot = owned("snapshot", snapshot_id, pid)
    if snapshot["state"] != "ready":
        fail("SNAPSHOT_UNSTABLE", "源码快照尚未稳定，不能登记当前项目证据", 409)
    return snapshot


def scope_preview(pid: str, snapshot_id: str):
    snapshot = _ready_snapshot(pid, snapshot_id)
    rows = db.rows(
        "SELECT f.relative_path,f.blob_sha256,f.encoding,f.parse_state,f.observed_metadata_json,"
        "d.decision,d.note,d.decided_by,d.updated_at "
        "FROM repository_snapshot_files f LEFT JOIN repository_snapshot_file_decisions d "
        "ON d.snapshot_id=f.snapshot_id AND d.relative_path=f.relative_path "
        "WHERE f.snapshot_id=? ORDER BY f.relative_path", (snapshot_id,))
    manifest = unblob(snapshot["manifest_blob"]) if snapshot.get("manifest_blob") else {}
    excluded = {x.get("path"): x for x in _json(manifest.get("excluded", []), []) if isinstance(x, dict)}
    gaps = {x.get("path"): x for x in _json(manifest.get("gaps", []), []) if isinstance(x, dict)}
    items = []
    for row in rows:
        item = dict(row)
        item["observed_metadata"] = db.loads(item.pop("observed_metadata_json"), {})
        item["decision"] = item["decision"] or ("exclude" if row["relative_path"] in excluded else "pending")
        item["reason_code"] = (excluded.get(row["relative_path"]) or gaps.get(row["relative_path"]) or {}).get("reason", "")
        items.append(item)
    return {
        "schema": "repository-scope-review.v1",
        "snapshot": {k: snapshot[k] for k in ("id", "project_id", "mode", "state", "head_commit", "manifest_hash", "created_at")},
        "coverage": manifest.get("coverage", "unknown"),
        "files": items,
        "counts": {
            "total": len(items),
            "pending": sum(x["decision"] == "pending" for x in items),
            "include": sum(x["decision"] == "include" for x in items),
            "exclude": sum(x["decision"] == "exclude" for x in items),
            "gaps": len(gaps), "excluded_by_capture": len(excluded),
        },
        "limitations": ["筛选决定不等于源码功能已验证", "静态索引不等于完整运行时调用图"],
    }


def save_scope_decisions(pid: str, snapshot_id: str, body: dict):
    _ready_snapshot(pid, snapshot_id)
    decisions = body.get("decisions")
    if not isinstance(decisions, list) or not decisions or len(decisions) > 2000:
        fail("INVALID_SCOPE_DECISIONS", "请提供一至2000条文件筛选决定")
    paths = {r["relative_path"]: r for r in db.rows("SELECT * FROM repository_snapshot_files WHERE snapshot_id=?", (snapshot_id,))}
    reviewer = str(body.get("reviewer", "author"))[:200]
    with db.transaction():
        for item in decisions:
            if not isinstance(item, dict) or set(item) - {"relative_path", "decision", "note", "decided_by"}:
                fail("INVALID_SCOPE_DECISIONS", "文件筛选决定字段无效")
            path, decision = item.get("relative_path"), item.get("decision")
            if path not in paths or decision not in _SCOPE_DECISIONS:
                fail("INVALID_SCOPE_DECISIONS", "文件路径或筛选决定无效")
            db.execute(
                "INSERT INTO repository_snapshot_file_decisions(snapshot_id,relative_path,decision,note,decided_by,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(snapshot_id,relative_path) DO UPDATE SET decision=excluded.decision,note=excluded.note,decided_by=excluded.decided_by,updated_at=excluded.updated_at",
                (snapshot_id, path, decision, str(item.get("note", ""))[:2000], str(item.get("decided_by", reviewer))[:200], db.now(), db.now()),
            )
    return scope_preview(pid, snapshot_id)


def _runtime_payload(body: dict):
    result = body.get("result_status")
    if result not in _RUN_RESULTS:
        fail("INVALID_RUNTIME_RESULT", "运行结果必须是 succeeded、failed、incomplete 或 outcome_unknown")
    command = body.get("command_or_operation")
    if not isinstance(command, str) or not command.strip() or len(command) > 4000:
        fail("INVALID_RUNTIME_RESULT", "运行命令或操作不能为空")
    environment = body.get("environment", {})
    result_data = body.get("result", {})
    artifacts = body.get("artifact_refs", [])
    if not isinstance(environment, dict) or not isinstance(result_data, dict) or not isinstance(artifacts, list):
        fail("INVALID_RUNTIME_RESULT", "运行环境、结果和产物必须是结构化对象")
    if len(artifacts) > 100 or any(not isinstance(x, (str, dict)) for x in artifacts):
        fail("INVALID_RUNTIME_RESULT", "运行产物引用格式无效")
    return command.strip(), _redact(environment), _redact(result_data), artifacts, result


def register_runtime(pid: str, body: dict):
    security.require_project(pid)
    command, environment, result_data, artifacts, result_status = _runtime_payload(body)
    snapshot_id = body.get("snapshot_id")
    if snapshot_id:
        _ready_snapshot(pid, snapshot_id)
    run_id = str(body.get("run_id") or db.uid())[:200]
    if db.one("SELECT evidence_id FROM project_runtime_evidence WHERE project_id=? AND run_id=?", (pid, run_id)):
        return runtime_list(pid, run_id)[0]
    proof = []
    observed_requested = body.get("verification_status") == "observed"
    for reference in artifacts:
        identity = reference.get("artifact_id") if isinstance(reference, dict) else reference
        artifact = db.one("SELECT id,sha256,metadata FROM artifacts WHERE id=? AND project_id=?", (identity, pid))
        if not artifact:
            fail("INVALID_RUNTIME_ARTIFACT", "运行产物不存在或不属于当前项目")
        metadata = db.loads(artifact["metadata"], {})
        if metadata.get("actual_execution") is True or metadata.get("run_id") == run_id or metadata.get("receipt"):
            proof.append(artifact["id"])
    verification_status = "observed" if observed_requested and proof else "declared"
    if observed_requested and not proof:
        fail("RUNTIME_PROOF_REQUIRED", "标记为实际观测需要至少一个本项目且含执行凭据的运行产物")
    payload = {"run_id": run_id, "command_or_operation": command, "environment": environment,
               "result": result_data, "result_status": result_status, "artifact_refs": artifacts,
               "actual_execution": verification_status == "observed", "execution_outcome": result_status,
               "verification_status": verification_status, "verified_artifact_ids": proof}
    eid = db.uid()
    version = digest([run_id, environment, result_data, artifacts, result_status])
    locator = {"run_id": run_id, "snapshot_id": snapshot_id}
    db.execute("INSERT INTO evidence_items VALUES(?,?,?,?,?,?,?,?,?,?,?)", (eid, pid, "test_run", "run", run_id, version, db.dumps(locator), blob(payload), db.dumps(["独立运行记录" ]), "current", db.now()))
    db.execute("INSERT INTO project_runtime_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (eid, pid, snapshot_id, run_id, command, db.dumps(environment), body.get("started_at"), body.get("finished_at"), result_status, db.dumps(result_data), db.dumps(artifacts), str(body.get("executor", ""))[:200], verification_status, db.now()))
    return runtime_get(pid, eid)


def runtime_list(pid: str, run_id: str = ""):
    security.require_project(pid)
    rows = db.rows("SELECT r.*,e.kind,e.origin_version,e.validity FROM project_runtime_evidence r JOIN evidence_items e ON e.id=r.evidence_id WHERE r.project_id=?" + (" AND r.run_id=?" if run_id else "") + " ORDER BY r.created_at DESC", (pid, run_id) if run_id else (pid,))
    return [runtime_wire(r) for r in rows]


def runtime_wire(row):
    result = dict(row)
    result["environment"] = db.loads(result.pop("environment_json"), {})
    result["result"] = db.loads(result.pop("result_json"), {})
    result["artifact_refs"] = db.loads(result.pop("artifact_refs_json"), [])
    return result


def runtime_get(pid: str, evidence_id: str):
    row = db.one("SELECT r.*,e.kind,e.origin_version,e.validity FROM project_runtime_evidence r JOIN evidence_items e ON e.id=r.evidence_id WHERE r.project_id=? AND r.evidence_id=?", (pid, evidence_id))
    if not row: fail("NOT_FOUND", "运行证据不存在", 404)
    return runtime_wire(row)


def _card(pid, card_id):
    row = db.one("SELECT * FROM project_fact_card_registry WHERE card_id=? AND project_id=?", (card_id, pid))
    if not row: fail("NOT_FOUND", "项目事实卡不存在", 404)
    packet = db.one("SELECT packet_json,dependencies_json FROM project_fact_cards WHERE project_id=? AND snapshot_id=? AND question_hash=?", (pid, row["snapshot_id"], row["question_hash"]))
    result = dict(row); result["packet"] = db.loads(packet["packet_json"], {}) if packet else {}; result["dependencies"] = db.loads(packet["dependencies_json"], {}) if packet else {}
    result["review_history"] = db.rows("SELECT id,decision,reviewer,note,created_at FROM project_fact_card_review_events WHERE project_id=? AND card_id=? ORDER BY created_at", (pid, card_id))
    return result


def save_card(pid: str, body: dict):
    security.require_project(pid)
    snapshot_id = body.get("snapshot_id"); _ready_snapshot(pid, snapshot_id)
    kind = body.get("card_kind", "fact")
    if kind not in ("fact", "flow"): fail("INVALID_FACT_CARD", "事实卡类型无效")
    question = body.get("question", "")
    packet = body.get("packet", {})
    if not isinstance(question, str) or not question.strip() or not isinstance(packet, dict): fail("INVALID_FACT_CARD", "事实卡问题和载荷无效")
    dependencies = body.get("dependencies", {})
    if not isinstance(dependencies, dict): fail("INVALID_FACT_CARD", "事实卡依赖必须是对象")
    evidence_ids = packet.get("evidence_refs", packet.get("evidence_ids", []))
    if not isinstance(evidence_ids, list) or len(evidence_ids) > 100: fail("INVALID_FACT_CARD", "事实卡证据引用无效")
    for evidence_id in evidence_ids:
        item = owned("evidence", evidence_id, pid)
        if item["origin_type"] == "code" and item["origin_id"] != snapshot_id:
            fail("STALE_FACT_EVIDENCE", "事实卡代码证据必须来自所绑定的源码快照", 409)
    qh = digest(question.strip()); existing = db.one("SELECT * FROM project_fact_card_registry WHERE project_id=? AND snapshot_id=? AND question_hash=?", (pid, snapshot_id, qh))
    cid = existing["card_id"] if existing else db.uid(); now = db.now()
    with db.transaction():
        if existing:
            db.execute("UPDATE project_fact_card_registry SET card_kind=?,status='open',updated_at=? WHERE card_id=?", (kind, now, cid))
            db.execute("DELETE FROM project_fact_card_reviews WHERE card_id=?", (cid,))
        else:
            db.execute("INSERT INTO project_fact_card_registry VALUES(?,?,?,?,?,?,?,?)", (cid, pid, snapshot_id, qh, kind, "open", now, now))
        db.execute("INSERT INTO project_fact_cards VALUES(?,?,?,?,?,?) ON CONFLICT(project_id,snapshot_id,question_hash) DO UPDATE SET packet_json=excluded.packet_json,dependencies_json=excluded.dependencies_json,updated_at=excluded.updated_at", (pid, snapshot_id, qh, db.dumps(packet), db.dumps(dependencies), now))
    return _card(pid, cid)


def cards(pid: str, snapshot_id: str = "", kind: str = ""):
    security.require_project(pid); params = [pid]; where = "WHERE project_id=?"
    if snapshot_id: where += " AND snapshot_id=?"; params.append(snapshot_id)
    if kind: where += " AND card_kind=?"; params.append(kind)
    rows = db.rows("SELECT * FROM project_fact_card_registry " + where + " ORDER BY updated_at DESC", tuple(params))
    return [_card(pid, r["card_id"]) for r in rows]


def review_card(pid: str, card_id: str, body: dict):
    value = _card(pid, card_id); status = body.get("status")
    if status not in _CARD_STATES: fail("INVALID_REVIEW", "事实卡审阅状态无效")
    correction = body.get("correction", {})
    if not isinstance(correction, dict): fail("INVALID_REVIEW", "事实卡修正必须是对象")
    now = db.now(); reviewer = str(body.get("reviewer", "author"))[:200]; note = str(body.get("note", ""))[:2000]
    with db.transaction():
        if correction:
            packet = {**value["packet"], **correction}
            evidence_ids = packet.get("evidence_refs", packet.get("evidence_ids", []))
            if not isinstance(evidence_ids, list): fail("INVALID_REVIEW", "修正后的证据引用无效")
            for evidence_id in evidence_ids: owned("evidence", evidence_id, pid)
            db.execute("UPDATE project_fact_cards SET packet_json=?,updated_at=? WHERE project_id=? AND snapshot_id=? AND question_hash=?", (db.dumps(packet), now, pid, value["snapshot_id"], value["question_hash"]))
        db.execute("INSERT INTO project_fact_card_review_events VALUES(?,?,?,?,?,?,?,?,?,?)", (db.uid(), pid, card_id, value["snapshot_id"], status, db.dumps(value["packet"]), db.dumps(correction), reviewer, note, now))
        db.execute("UPDATE project_fact_card_registry SET status=?,updated_at=? WHERE card_id=? AND project_id=?", (status, now, card_id, pid))
        db.execute("INSERT INTO project_fact_card_reviews VALUES(?,?,?,?,?,?) ON CONFLICT(card_id) DO UPDATE SET status=excluded.status,note=excluded.note,reviewer=excluded.reviewer,reviewed_at=excluded.reviewed_at", (card_id, pid, status, note, reviewer, now))
    return _card(pid, card_id)


def claim_status(pid: str, claim_id: str):
    row = db.one("SELECT * FROM claim_versions WHERE id=? AND project_id=?", (claim_id, pid))
    if not row: fail("NOT_FOUND", "论点不存在", 404)
    value = dict(row); value["proposition"] = db.loads(value.pop("proposition_json"), {})
    value["review"] = db.one("SELECT status,note,reviewer,reviewed_at FROM project_claim_reviews WHERE project_id=? AND claim_version_id=?", (pid, claim_id)) or {"status": "unreviewed"}
    links = db.rows("SELECT l.evidence_id,l.relation,e.kind,e.origin_type,e.origin_id,e.origin_version,e.validity,s.status,s.note AS review_note FROM claim_evidence_links l JOIN evidence_items e ON e.id=l.evidence_id LEFT JOIN project_claim_evidence_status s ON s.project_id=? AND s.claim_version_id=l.claim_version_id AND s.evidence_id=l.evidence_id WHERE l.claim_version_id=?", (pid, claim_id))
    value["evidence"] = [dict(x) for x in links]
    value["review_history"] = db.rows("SELECT id,decision,reviewer,note,created_at FROM project_claim_review_events WHERE project_id=? AND claim_version_id=? ORDER BY created_at", (pid, claim_id))
    return value


def review_claim(pid: str, claim_id: str, body: dict):
    value = claim_status(pid, claim_id); status = body.get("status", "unreviewed")
    if status not in _CLAIM_STATES: fail("INVALID_REVIEW", "论点审阅状态无效")
    now = db.now(); reviewer = str(body.get("reviewer", "author"))[:200]; note = str(body.get("note", ""))[:2000]
    correction = body.get("correction", {})
    if not isinstance(correction, dict): fail("INVALID_REVIEW", "论点修正必须是对象")
    original = value["proposition"]
    with db.transaction():
        if correction:
            proposition = {**original, **correction}
            db.execute("UPDATE claim_versions SET proposition_json=? WHERE id=? AND project_id=?", (db.dumps(proposition), claim_id, pid))
        db.execute("INSERT INTO project_claim_review_events VALUES(?,?,?,?,?,?,?,?,?)", (db.uid(), pid, claim_id, status, db.dumps(original), db.dumps(correction), reviewer, note, now))
        db.execute("INSERT INTO project_claim_reviews VALUES(?,?,?,?,?,?) ON CONFLICT(claim_version_id) DO UPDATE SET status=excluded.status,note=excluded.note,reviewer=excluded.reviewer,reviewed_at=excluded.reviewed_at", (claim_id, pid, status, note, reviewer, now))
        for item in body.get("evidence", []):
            eid = item.get("evidence_id");
            if not db.one("SELECT 1 FROM claim_evidence_links WHERE claim_version_id=? AND evidence_id=?", (claim_id, eid)): fail("INVALID_REVIEW", "论点与证据关系不存在")
            es = item.get("status", status)
            if es not in _CLAIM_STATES: fail("INVALID_REVIEW", "证据审阅状态无效")
            db.execute("INSERT INTO project_claim_evidence_status VALUES(?,?,?,?,?,?,?) ON CONFLICT(claim_version_id,evidence_id) DO UPDATE SET status=excluded.status,note=excluded.note,reviewer=excluded.reviewer,reviewed_at=excluded.reviewed_at", (pid, claim_id, eid, es, str(item.get("note", note))[:2000], reviewer, now))
    return claim_status(pid, claim_id)


def overview(pid: str, snapshot_id: str = ""):
    security.require_project(pid)
    return {"schema": "project-evidence-governance.v1", "snapshot_scope": scope_preview(pid, snapshot_id) if snapshot_id else None,
            "cards": cards(pid, snapshot_id), "runtime": runtime_list(pid),
            "claim_count": db.one("SELECT COUNT(*) n FROM claim_versions WHERE project_id=?", (pid,))["n"]}

