"""Initialize and validate an empty, isolated workbench database."""
import json
import os
import sqlite3
from pathlib import Path

root = Path(__file__).resolve().parents[1]
data = Path(os.environ["PAPER_DATA_DIR"]).resolve()
allowed = (root / ".runtime" / "knowledge-rebuilds").resolve()
if allowed not in data.parents:
    raise SystemExit(f"PAPER_DATA_DIR must be under {allowed}")
db_path = data / "workbench.sqlite3"
if db_path.exists() and db_path.stat().st_size:
    raise SystemExit(f"Refusing to overwrite existing database: {db_path}")

from app import db

db.init()
# Fresh workspaces fail closed: all new evidence-bearing drafts require an explicitly confirmed chapter plan.
db.set_setting("writing_evidence_policy", {"mode": "strict", "require_confirmed_citation_plan": True})
with sqlite3.connect(db_path) as connection:
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    foreign_keys = connection.execute("PRAGMA foreign_key_check").fetchall()
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    tables = {
        name: connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
        for name in (
            "projects", "files", "sources", "knowledge_parses", "knowledge_units",
            "knowledge_unit_chunks", "knowledge_unit_vectors",
        )
    }
if integrity != "ok" or foreign_keys:
    raise SystemExit(json.dumps({"integrity": integrity, "foreign_key_errors": len(foreign_keys)}))
print(json.dumps({
    "database": str(db_path),
    "schema_version": version,
    "integrity": integrity,
    "foreign_key_errors": 0,
    "writing_evidence_policy": db.setting("writing_evidence_policy", {}),
    "initial_counts": tables,
}, ensure_ascii=False))
