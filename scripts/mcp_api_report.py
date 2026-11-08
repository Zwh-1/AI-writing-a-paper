"""Record actual API extension evidence without rewriting the free release baseline."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument('--junit', type=Path, action='append', required=True)
    cli.add_argument('--browser', type=Path)
    cli.add_argument('--package', type=Path)
    cli.add_argument('--probe', type=Path)
    args = cli.parse_args()
    cases = {}
    for path in args.junit:
        for case in ET.parse(path).findall('.//testcase'):
            name = case.get('classname') + '.' + case.get('name')
            cases[name] = {'name': name, 'passed': not any(case.find(t) is not None for t in ('failure', 'error', 'skipped'))}
    evidence = []
    for path in [*args.junit, *[p for p in (args.browser, args.package, args.probe) if p]]:
        evidence.append({'path': str(path.resolve()), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    record = {'schema': 'yantai.mcp.api_implementation.v1', 'recorded_at': datetime.now(timezone.utc).isoformat(),
              'scope': 'JSON API execution; subscription services remain demonstration only',
              'tests': {'total': len(cases), 'passed': sum(case['passed'] for case in cases.values()), 'cases': list(cases.values())},
              'evidence': evidence, 'real_vendor_calls': 0, 'paid_vendor_calls': 0, 'real_user_uploads': 0,
              'vendor_acceptance_complete': False, 'original_all_gates_complete': False,
              'limitations': ['No actual vendor credentials or billing receipts used', 'Vendor-specific multipart/asynchronous/signature flows require dedicated adapters or MCP gateway', 'Uninstalled optional runtimes and public deployment retain prior acceptance limits']}
    for key, path in [('browser', args.browser), ('package', args.package), ('probe', args.probe)]:
        if path: record[key] = json.loads(path.read_text(encoding='utf-8-sig'))
    target = ROOT / 'docs/mcp/api-implementation-record.v1.json'
    target.parent.mkdir(exist_ok=True)
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'passed': record['tests']['passed'], 'total': len(cases), 'vendor_acceptance_complete': False}))


if __name__ == '__main__': main()
