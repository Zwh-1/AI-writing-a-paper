"""Rebuild a clean thesis literature corpus from verified original PDFs only.

The source workbench database is read-only. No historical parse, chunk, vector,
graph, citation, generation, or task rows are copied into the clean workspace.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE_PROJECT = "bcc2b1c6944946508906ee6e0ecaa80a"
parser = argparse.ArgumentParser()
parser.add_argument("--source-project", default=DEFAULT_SOURCE_PROJECT)
args = parser.parse_args()
if not os.environ.get("PAPER_DATA_DIR"):
    raise SystemExit("Set PAPER_DATA_DIR to an initialized .runtime/knowledge-rebuilds workspace first")
TARGET = Path(os.environ["PAPER_DATA_DIR"]).resolve()
ALLOWED = (ROOT / ".runtime" / "knowledge-rebuilds").resolve()
if ALLOWED not in TARGET.parents:
    raise SystemExit(f"Target must be inside {ALLOWED}")
TARGET_DB = TARGET / "workbench.sqlite3"
if not TARGET_DB.is_file():
    raise SystemExit("Target database does not exist; initialize it with prepare_clean_knowledge_data.ps1")

sys.path[:0] = [str(ROOT / ".runtime" / "python-deps"), str(ROOT / ".runtime" / "advanced-deps"), str(ROOT), str(ROOT / "backend")]
from app import db, parsers, reference_service, knowledge_service, knowledge_units
from app import main as main_module
from app.config import DATA

db.init()
if not db.setting("writing_evidence_policy", {}).get("require_confirmed_citation_plan"):
    raise SystemExit("Target workspace is not configured with the strict evidence-writing policy")
marker_key = "clean_rebuild_source_project"
prior_marker = db.setting(marker_key)
if prior_marker and prior_marker != args.source_project:
    raise SystemExit("Target workspace was already seeded from a different source project")

source_db = ROOT / "data" / "workbench.sqlite3"
source_data = source_db.parent
if not source_db.is_file():
    raise SystemExit(f"Source database not found: {source_db}")
source = sqlite3.connect(source_db.resolve().as_uri() + "?mode=ro", uri=True)
source.row_factory = sqlite3.Row
project = source.execute("SELECT * FROM projects WHERE id=?", (args.source_project,)).fetchone()
if not project:
    raise SystemExit("Source project not found")
files = source.execute(
    "SELECT * FROM files WHERE project_id=? AND role='research' AND active=1 ORDER BY name,id",
    (args.source_project,),
).fetchall()
if not files:
    raise SystemExit("No active research originals found; refusing to seed an empty corpus")
refs = source.execute(
    "SELECT * FROM bibliography WHERE project_id=? ORDER BY created_at,id",
    (args.source_project,),
).fetchall()
source.close()

# Every original must be present and byte-identical before any target write.
originals = []
for row in files:
    path = source_data / "objects" / row["sha256"]
    if not path.is_file() or path.stat().st_size != row["size"]:
        raise SystemExit(f"Original is missing or has the wrong size: {row['name']}")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise SystemExit(f"Original hash mismatch: {row['name']}")
    originals.append((dict(row), raw))

existing = db.one("SELECT id FROM projects WHERE title=?", (project["title"],))
if existing and not prior_marker:
    raise SystemExit("Target contains an unmarked project; refusing to mix a rebuild into it")
if existing:
    pid = existing["id"]
else:
    created = main_module.create_project({
        "title": project["title"],
        "paper_type": project["paper_type"],
        "brief": db.loads(project["brief"], {}),
    })
    pid = created["id"]
    db.set_setting(marker_key, args.source_project)

report_path = TARGET / "clean-rebuild-report.json"
report = {
    "source_project_id": args.source_project,
    "target_project_id": pid,
    "input_policy": "active research originals only; no derived/history rows copied",
    "external_requests": False,
    "files": [],
}
for index, (old, raw) in enumerate(originals, 1):
    found = db.one("SELECT * FROM files WHERE project_id=? AND sha256=? AND role='research'", (pid, old["sha256"]))
    if found:
        new_file = found
        created = False
    else:
        new_file, created = parsers.register_file(pid, old["name"], raw, "research", "selected_content")
    parsed = parsers.parse_file(new_file["id"])
    structured = knowledge_service.build_project(pid, {"file_id": new_file["id"]})
    if structured.get("failures"):
        raise RuntimeError(f"Structured parsing failed for {old['name']}: {structured['failures']}")
    # Keep metadata as unverified until a person confirms title/author/year.
    linked = [r for r in refs if r["file_id"] == old["id"]]
    new_reference_ids = []
    for ref in linked:
        metadata = db.loads(ref["metadata"], {})
        prior = db.one("SELECT id FROM bibliography WHERE project_id=? AND file_id=?", (pid, new_file["id"]))
        if prior:
            new_reference_ids.append(prior["id"])
        else:
            saved = reference_service.save(pid, metadata, new_file["id"], verification="unverified")
            new_reference_ids.append(saved["id"])
    row = {
        "source_file_id": old["id"],
        "target_file_id": new_file["id"],
        "name": old["name"],
        "sha256": old["sha256"],
        "size": old["size"],
        "uploaded_new": created,
        "raw_parse_cached": bool(parsed.get("cached")),
        "pages": parsed.get("pages"),
        "structured_units": int(structured.get("files", [{}])[0].get("units", 0)),
        "indexed_vectors": structured.get("index", {}).get("indexed", 0),
        "index_mode": structured.get("index", {}).get("mode"),
        "reference_ids": new_reference_ids,
        "metadata_verification": "unverified",
    }
    report["files"].append(row)
    report["completed"] = index
    report["updated_at"] = db.now()
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"completed": index, "total": len(originals), "file": old["name"],
                      "pages": row["pages"], "units": row["structured_units"],
                      "vectors": row["indexed_vectors"], "mode": row["index_mode"]}, ensure_ascii=False), flush=True)

report["completed"] = len(originals)
report["target_counts"] = {
    "research_files": db.one("SELECT COUNT(*) n FROM files WHERE project_id=? AND role='research' AND active=1", (pid,))["n"],
    "bibliography_records": db.one("SELECT COUNT(*) n FROM bibliography WHERE project_id=?", (pid,))["n"],
    "current_parses": db.one("SELECT COUNT(*) n FROM knowledge_heads h JOIN files f ON f.id=h.file_id WHERE f.project_id=?", (pid,))["n"],
    "knowledge_units": db.one("SELECT COUNT(*) n FROM knowledge_units u JOIN knowledge_parses p ON p.id=u.parse_id JOIN knowledge_heads h ON h.parse_id=p.id WHERE p.project_id=?", (pid,))["n"],
    "vectors": db.one("SELECT COUNT(*) n FROM knowledge_unit_vectors v JOIN knowledge_units u ON u.id=v.unit_id JOIN knowledge_parses p ON p.id=u.parse_id JOIN knowledge_heads h ON h.parse_id=p.id WHERE p.project_id=?", (pid,))["n"],
}
report["strict_policy"] = db.setting("writing_evidence_policy", {})
report["external_requests"] = False
report["updated_at"] = db.now()
report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps({"report": str(report_path), "target_project_id": pid,
                  "target_counts": report["target_counts"], "strict_policy": report["strict_policy"]}, ensure_ascii=False), flush=True)
