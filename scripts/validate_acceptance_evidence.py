"""Validate an acceptance-evidence manifest without third-party dependencies."""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

AREAS = {"literature_parsing", "project_source_evidence", "citation_audit", "word_export", "model_generation", "deployment"}
LEVELS = {"mock", "synthetic_offline", "real_material_offline", "real_service", "human_visual"}
STATUSES = {"not_run", "passed", "failed", "blocked", "needs_review"}
HASH = re.compile(r"^[0-9a-fA-F]{64}$")


def validate(data):
    errors = []
    if not isinstance(data, dict):
        return ["manifest must be an object"]
    for key in ("schema_version", "suite_id", "created_at", "reviewer", "items"):
        if key not in data:
            errors.append(f"missing {key}")
    if data.get("schema_version") != "1.0": errors.append("schema_version must be 1.0")
    for key in ("suite_id", "reviewer"):
        if not isinstance(data.get(key), str) or not data[key].strip(): errors.append(f"{key} must be non-empty")
    try: datetime.fromisoformat(data.get("created_at", "").replace("Z", "+00:00"))
    except (TypeError, ValueError): errors.append("created_at must be an ISO-8601 datetime")
    items = data.get("items")
    if not isinstance(items, list) or not items: return errors + ["items must be a non-empty array"]
    seen = set()
    for index, item in enumerate(items):
        where = f"items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{where} must be an object"); continue
        for key in ("id", "area", "evidence_level", "status", "input_fingerprint", "procedure", "observations", "reviewer", "reviewed_at"):
            if key not in item: errors.append(f"{where} missing {key}")
        ident = item.get("id")
        if not isinstance(ident, str) or not ident.strip(): errors.append(f"{where}.id must be non-empty")
        elif ident in seen: errors.append(f"duplicate item id: {ident}")
        else: seen.add(ident)
        if item.get("area") not in AREAS: errors.append(f"{where}.area is invalid")
        if item.get("evidence_level") not in LEVELS: errors.append(f"{where}.evidence_level is invalid")
        if item.get("status") not in STATUSES: errors.append(f"{where}.status is invalid")
        fingerprint = item.get("input_fingerprint")
        if fingerprint is not None and (not isinstance(fingerprint, str) or not HASH.fullmatch(fingerprint)):
            errors.append(f"{where}.input_fingerprint must be null or SHA-256")
        for key in ("procedure", "observations", "reviewer"):
            if not isinstance(item.get(key), str): errors.append(f"{where}.{key} must be a string")
        try: datetime.fromisoformat(item.get("reviewed_at", "").replace("Z", "+00:00"))
        except (TypeError, ValueError): errors.append(f"{where}.reviewed_at must be an ISO-8601 datetime")
        if item.get("evidence_level") in {"mock", "synthetic_offline"} and item.get("status") == "passed" and not item.get("limitations", "").strip():
            errors.append(f"{where} passed mock/offline evidence must state limitations")
    return errors


def main(argv):
    if len(argv) != 2:
        print("usage: validate_acceptance_evidence.py MANIFEST.json", file=sys.stderr); return 2
    path = Path(argv[1])
    try: data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as error:
        print(f"invalid manifest: {error}", file=sys.stderr); return 2
    errors = validate(data)
    if errors:
        print("Acceptance evidence invalid:\n- " + "\n- ".join(errors), file=sys.stderr); return 1
    print(f"Acceptance evidence valid: {len(data['items'])} items; validity does not imply any item passed.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
