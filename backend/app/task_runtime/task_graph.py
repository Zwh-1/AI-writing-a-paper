"""Host-owned task graph, result classification, and parent/child aggregation.

This module is deliberately independent of model providers. It gives every entry
point one durable vocabulary for work units, child tasks, acceptance, and gaps.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any
import hashlib
import json

VERSION = "task.runtime.v1"
SPEC_VERSION = "task.spec.v2"
CHECKER_VERSION = "task.acceptance.v1"

EXECUTION_STATES = frozenset({
    "planned", "ready", "running", "sent", "received", "committed",
    "failed_known", "outcome_unknown", "cancelled",
})
ACCEPTANCE_STATES = frozenset({
    "not_required", "pending", "passed", "failed", "blocked", "human_required",
})
TASK_STATES = frozenset({
    "queued", "running", "waiting_input", "waiting_review", "incomplete",
    "succeeded", "failed", "blocked", "outcome_unknown", "cancelled", "budget_blocked",
})


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def _list(value):
    return value if isinstance(value, list) else []


def normalize_spec(project_id: str | None, root_task_id: str, spec: dict | None) -> dict:
    value = deepcopy(spec or {})
    value.setdefault("schema_version", SPEC_VERSION)
    value.setdefault("objective", "")
    value.setdefault("deliverables", [])
    value.setdefault("scope", {})
    value.setdefault("obligations", [])
    value.setdefault("side_effects", {
        "allow_project_write": False,
        "allow_external_write": False,
        "allow_execution": False,
        "allow_publish": False,
    })
    value.setdefault("budget", {})
    value.setdefault("units", [])
    value.setdefault("edges", [])
    value["project_id"] = project_id
    value["root_task_id"] = root_task_id
    value["compiler_version"] = value.get("compiler_version", VERSION)
    # A spec hash is the identity of the immutable plan, not a mutable status.
    value.pop("input_hash", None)
    value["input_hash"] = digest(value)
    return value


def _acceptance_for(task_kind: str | None, result: dict) -> tuple[str, str]:
    """Return (task_state, acceptance_state) without trusting model prose."""
    if not isinstance(result, dict):
        return "succeeded", "not_required"
    state = result.get("state")
    status = result.get("status")
    if state in ("outcome_unknown", "unknown") or status in ("outcome_unknown", "unknown"):
        return "outcome_unknown", "blocked"
    if state in ("awaiting_input", "continued") or status in ("awaiting_input", "continued"):
        return "waiting_input", "pending"
    if state in ("needs_review", "human_required") or status in ("needs_review", "human_required"):
        return "waiting_review", "human_required"
    if state in ("budget_blocked",) or status in ("budget_blocked",):
        return "budget_blocked", "blocked"
    if state in ("failed", "failed_known") or status in ("failed", "failed_known"):
        return "failed", "failed"
    if state in ("cancelled", "cancelled_before_send") or status in ("cancelled", "cancelled_before_send"):
        return "cancelled", "blocked"
    if result.get("complete") is False or status in ("limited", "partial") or result.get("limited") is True:
        return "incomplete", "pending"
    if result.get("passed") is False:
        return "incomplete", "failed"
    # These fields are explicit host contracts, not model commentary.
    if task_kind and task_kind.startswith("advanced_"):
        if result.get("human_interpretation") == "pending":
            return "waiting_review", "human_required"
        if result.get("requires_human_review") is True:
            return "waiting_review", "human_required"
    if task_kind == "knowledge_answer" and result.get("human_approval_added") is False:
        return "waiting_review", "human_required"
    if task_kind in {"knowledge_query", "knowledge_synthesize", "knowledge_assess", "knowledge_semantic_check"}:
        if result.get("semantic_quality_verified") is False or result.get("semantic_support") == "not_checked":
            return "waiting_review", "human_required"
    return "succeeded", "passed"


def classify_result(task_or_kind, result: dict) -> tuple[str, str]:
    kind = task_or_kind.get("kind") if isinstance(task_or_kind, dict) else task_or_kind
    return _acceptance_for(kind, result)


def _ensure_task_columns(task_id: str, *, parent_task_id=None, root_task_id=None,
                         relation=None, required=None, join_policy=None,
                         execution_state=None, acceptance_state=None, spec_id=None):
    from .. import db
    fields = {}
    for key, value in {
        "parent_task_id": parent_task_id,
        "root_task_id": root_task_id,
        "task_relation": relation,
        "required": required,
        "join_policy": join_policy,
        "execution_state": execution_state,
        "acceptance_state": acceptance_state,
        "spec_id": spec_id,
    }.items():
        if value is not None:
            fields[key] = value
    if not fields:
        return
    with db.transaction():
        db.execute("UPDATE tasks SET " + ",".join(f"{k}=?" for k in fields) +
                   " WHERE id=?", (*fields.values(), task_id))


def ensure_spec(task: dict, spec: dict | None = None) -> dict:
    from .. import db
    task_id = task["id"]
    project_id = task.get("project_id")
    value = normalize_spec(project_id, task_id, spec or {})
    existing = db.one("SELECT * FROM task_specs WHERE root_task_id=? ORDER BY created_at DESC LIMIT 1", (task_id,))
    if existing and existing["input_hash"] == value["input_hash"]:
        value = db.loads(existing["spec_json"], value)
        _ensure_task_columns(task_id, root_task_id=task_id, spec_id=existing["id"])
        return value
    identity = db.uid()
    with db.transaction():
        db.execute("INSERT INTO task_specs VALUES(?,?,?,?,?,?,?,?,?,?)", (
            identity, project_id, task_id, value["schema_version"], value["compiler_version"],
            value["input_hash"], db.dumps(value), "active", db.now(), db.now()))
        db.execute("UPDATE tasks SET root_task_id=COALESCE(root_task_id,id),spec_id=? WHERE id=?", (identity, task_id))
    build_units(identity, value)
    return value


def build_units(spec_id: str, spec: dict):
    from .. import db
    units = spec.get("units") if isinstance(spec.get("units"), list) else []
    edges = spec.get("edges") if isinstance(spec.get("edges"), list) else []
    unit_ids = {}
    with db.transaction():
        for raw in units:
            if not isinstance(raw, dict) or not raw.get("key"):
                continue
            key = str(raw["key"])
            identity = db.uid()
            unit_ids[key] = identity
            contract = raw.get("contract") or {}
            acceptance = raw.get("acceptance") or {}
            budget = raw.get("budget") or {}
            input_hash = raw.get("input_hash") or digest({k: raw.get(k) for k in ("kind", "inputs", "contract", "acceptance", "budget")})
            old = db.one("SELECT id FROM work_units WHERE spec_id=? AND unit_key=? AND input_hash=?", (spec_id, key, input_hash))
            if old:
                unit_ids[key] = old["id"]
                continue
            db.execute("INSERT INTO work_units VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                identity, spec_id, raw.get("parent_unit_id"), key, raw.get("kind", "custom"),
                int(raw.get("required", True)), "planned", "planned", "not_required", input_hash,
                db.dumps(contract), db.dumps(acceptance), db.dumps(budget), db.dumps(raw.get("gaps", [])),
                None, 0, db.now(), db.now()))
        for raw in edges:
            if not isinstance(raw, dict):
                continue
            producer = unit_ids.get(raw.get("producer"), raw.get("producer"))
            consumer = unit_ids.get(raw.get("consumer"), raw.get("consumer"))
            if not producer or not consumer:
                continue
            exists = db.one("SELECT id FROM work_edges WHERE spec_id=? AND producer_id=? AND consumer_id=? AND relation=?", (spec_id, producer, consumer, raw.get("relation", "needs_result")))
            if exists:
                continue
            db.execute("INSERT INTO work_edges VALUES(?,?,?,?,?,?,?,?,?)", (
                db.uid(), spec_id, producer, consumer, raw.get("relation", "needs_result"),
                db.dumps(raw.get("consumed_fields", [])), int(raw.get("required", True)),
                raw.get("join_policy", "all_required"), db.now()))


def spawn(parent: dict, kind: str, payload: dict, *, relation="required", required=True,
          join_policy="all_required", idempotency_key=None) -> dict:
    """Create a durable child task and relation; callers must use this for fan-out."""
    from .. import tasks, db
    child = tasks.enqueue(parent["project_id"], kind, payload, idempotency_key)
    root = parent.get("root_task_id") or parent["id"]
    _ensure_task_columns(child["id"], parent_task_id=parent["id"], root_task_id=root,
                         relation=relation, required=int(required), join_policy=join_policy,
                         execution_state="queued", acceptance_state="not_required")
    with db.transaction():
        exists = db.one("SELECT id FROM task_relations WHERE child_task_id=?", (child["id"],))
        if not exists:
            db.execute("INSERT INTO task_relations VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                db.uid(), parent.get("project_id"), parent["id"], child["id"], root,
                relation, int(required), join_policy, "inherit", db.dumps({}), db.now()))
    return db.one("SELECT * FROM tasks WHERE id=?", (child["id"],))


def start_units(task_id: str):
    from .. import db
    with db.transaction():
        row=db.one('SELECT spec_id FROM tasks WHERE id=?',(task_id,))
        if not row or not row['spec_id']:return
        db.execute("UPDATE work_units SET status='running',execution_state='running',updated_at=? WHERE spec_id=? AND status IN ('planned','ready') AND COALESCE(json_extract(contract_json,'$.scheduler'),'')!='cooperation.v1'",(db.now(),row['spec_id']))


def finish_units(task_id: str, state: str, acceptance: str, result=None):
    from .. import db
    execution='committed' if state in ('succeeded','incomplete','waiting_review','waiting_input') else 'outcome_unknown' if state=='outcome_unknown' else 'failed_known' if state in ('failed','blocked','budget_blocked') else 'cancelled' if state=='cancelled' else 'received'
    with db.transaction():
        row=db.one('SELECT spec_id FROM tasks WHERE id=?',(task_id,))
        if not row or not row['spec_id']:return
        db.execute("UPDATE work_units SET status=?,execution_state=?,acceptance_state=?,gap_json=?,updated_at=? WHERE spec_id=? AND status NOT IN ('succeeded','failed','cancelled') AND COALESCE(json_extract(contract_json,'$.scheduler'),'')!='cooperation.v1'",(state,execution,acceptance,db.dumps((result or {}).get('gaps',[]) if isinstance(result,dict) else []),db.now(),row['spec_id']))


def update_task_states(task: dict, result: dict | None = None):
    from .. import db
    task_id = task["id"]
    kind = task.get("kind")
    state, acceptance = classify_result(kind, result or {})
    execution = "committed" if state not in ("outcome_unknown", "failed", "cancelled", "budget_blocked") else {
        "outcome_unknown": "outcome_unknown", "failed": "failed_known", "cancelled": "cancelled", "budget_blocked": "failed_known"
    }.get(state, "received")
    with db.transaction():
        db.execute("UPDATE tasks SET execution_state=?,acceptance_state=? WHERE id=?", (execution, acceptance, task_id))
    return state, acceptance


def aggregate_children(task_id: str) -> dict:
    from .. import db
    rows = db.rows("SELECT t.*,r.required,r.join_policy,r.relation FROM tasks t JOIN task_relations r ON r.child_task_id=t.id WHERE r.parent_task_id=? ORDER BY t.created_at,t.id", (task_id,))
    required = [r for r in rows if r["required"]]
    if not required:
        return {"state": None, "children": rows, "blocking": []}
    blocking = [r for r in required if r["status"] in ("failed", "blocked", "outcome_unknown", "budget_blocked")]
    pending = [r for r in required if r["status"] in ("queued", "running", "waiting_input", "waiting_review", "incomplete")]
    if blocking:
        state = "outcome_unknown" if any(r["status"] == "outcome_unknown" for r in blocking) else "blocked" if any(r["status"] == "blocked" for r in blocking) else "incomplete"
    elif pending:
        state = "running"
    elif all(r["status"] == "succeeded" for r in required):
        state = "succeeded"
    else:
        state = "incomplete"
    return {"state": state, "children": rows, "blocking": blocking}


def propagate_parent(child: dict):
    from .. import db
    parent_id = child.get("parent_task_id")
    if not parent_id:
        return None
    summary = aggregate_children(parent_id)
    if summary["state"] is None:
        return None
    with db.transaction():
        db.execute("UPDATE tasks SET acceptance_state=?,execution_state=? WHERE id=?", (
            "passed" if summary["state"] == "succeeded" else "pending",
            "committed" if summary["state"] == "succeeded" else "received", parent_id))
    return summary


def record_output(unit_id: str, field_name: str, value_ref: str, *, evidence_class="derived",
                  ready_for=(), freshness="current", provenance=None, attempt_id=None):
    from .. import db
    with db.transaction():
        existing = db.one("SELECT id FROM unit_outputs WHERE unit_id=? AND field_name=? AND value_ref=?", (unit_id, field_name, value_ref))
        if existing:
            return existing
        identity = db.uid()
        db.execute("INSERT INTO unit_outputs VALUES(?,?,?,?,?,?,?,?,?,?)", (
            identity, unit_id, attempt_id, field_name, value_ref, evidence_class, freshness,
            db.dumps(list(ready_for)), db.dumps(provenance or {}), db.now()))
        return db.one("SELECT * FROM unit_outputs WHERE id=?", (identity,))
