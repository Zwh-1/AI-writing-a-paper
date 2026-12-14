"""Acceptance-evidence manifest validation and provenance boundaries."""
import json
from pathlib import Path
from scripts.validate_acceptance_evidence import validate

ROOT=Path(__file__).resolve().parents[1]


def test_template_is_valid_but_explicitly_unrun():
    data=json.loads((ROOT/'tests/fixtures/acceptance-evidence/manifest.template.json').read_text(encoding='utf-8-sig'))
    assert validate(data)==[]
    assert all(item['status']=='not_run' for item in data['items'])
    assert {item['evidence_level'] for item in data['items']} >= {'synthetic_offline','real_service','human_visual'}


def test_passed_mock_needs_limitations_and_input_identity_is_sha256():
    item={'id':'x','area':'model_generation','evidence_level':'mock','status':'passed','input_fingerprint':'bad','procedure':'p','observations':'o','artifact_refs':[],'reviewer':'r','reviewed_at':'2026-12-13T00:00:00+08:00'}
    data={'schema_version':'1.0','suite_id':'x','created_at':'2026-12-13T00:00:00+08:00','reviewer':'r','items':[item]}
    errors=validate(data)
    assert any('SHA-256' in error for error in errors)
    assert any('limitations' in error for error in errors)
