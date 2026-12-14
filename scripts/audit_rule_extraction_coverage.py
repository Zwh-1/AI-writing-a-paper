"""Audit the exact current rule-source scope through a strictly read-only connection."""
import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))


def audit(database):
    from app import db, rule_pipeline
    from app.rule_obligation_inventory import inventory
    from app.rule_extraction_coverage import folded, VERSION as COVERAGE_VERSION
    from app.source_payload import source_hash
    # All app reads, including adopted-layout selection, share the same read-only connection.
    previous_path, previous_connect = db.DB_PATH, db.connect
    db.DB_PATH = database.resolve()
    def readonly():
        connection = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, factory=db._Connection)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        return connection
    db.connect = readonly
    projects = []
    try:
        with db.read_session():
            for project in db.rows('SELECT id,title FROM projects ORDER BY created_at'):
                pid = project['id']
                sources = rule_pipeline.source_scope(pid)
                by_source, by_page, work = defaultdict(list), defaultdict(list), defaultdict(list)
                for row in db.rows('SELECT r.source_id,r.statement,r.state,s.page_id FROM rules r LEFT JOIN sources s ON s.id=r.source_id WHERE r.project_id=?', (pid,)):
                    by_source[row['source_id']].append(row)
                    if row['page_id']:by_page[row['page_id']].append(row)
                for row in db.rows('SELECT * FROM rule_work_items WHERE project_id=? ORDER BY updated_at DESC', (pid,)):
                    work[row['source_id']].append(row)
                counts = Counter()
                files = {}
                gaps = []
                for source in sources:
                    counts['current_sources'] += 1
                    records = [row for row in work[source['id']] if row['source_hash'] == source_hash(source)]
                    terminal = [row for row in records if row['state'] in rule_pipeline.TERMINAL]
                    if terminal:counts['sources_with_historical_completion'] += 1
                    verified = [row for row in terminal if row['version'] == rule_pipeline.VERSION and db.loads(row['result'], {}).get('coverage', {}).get('schema') == COVERAGE_VERSION and db.loads(row['result'], {}).get('coverage', {}).get('complete')]
                    if verified:counts['sources_with_current_unit_accounting'] += 1
                    statements = [folded(r['statement']) for r in by_source[source['id']]]
                    page_statements = [folded(r['statement']) for r in by_page[source['page_id']]]
                    candidates = inventory(source['text'])
                    missing = [{**item, 'recorded_elsewhere_on_same_page': any(folded(item['quote']) in value for value in page_statements)}
                               for item in candidates if not any(folded(item['quote']) in value for value in statements)]
                    counts['literal_candidate_fragments'] += len(candidates)
                    counts['candidate_fragments_without_linked_literal_statement'] += len(missing)
                    record = files.setdefault(source['file_id'], {'id': source['file_id'], 'name': source['source_file'],
                        'sources': 0, 'historically_completed_sources_with_clues': 0, 'candidate_fragments_without_linked_statement': 0})
                    record['sources'] += 1
                    record['candidate_fragments_without_linked_statement'] += len(missing)
                    if terminal and missing:
                        counts['historical_clue_fragments'] += len(missing)
                        counts['historical_clue_fragments_recorded_elsewhere_on_page'] += sum(v['recorded_elsewhere_on_same_page'] for v in missing)
                        counts['historically_completed_sources_with_clues'] += 1
                        record['historically_completed_sources_with_clues'] += 1
                    if missing:
                        gaps.append({'file_id': source['file_id'], 'file': source['source_file'], 'page': source['page_number'],
                            'source_id': source['id'], 'source_hash': source_hash(source), 'method': source['method'],
                            'historically_completed': bool(terminal), 'work_versions': sorted({row['version'] for row in records}),
                            'linked_rule_states': dict(Counter(r['state'] for r in by_source[source['id']])), 'candidate_fragments': missing})
                projects.append({**project, 'counts': dict(counts), 'files': sorted(files.values(), key=lambda f: (-f['historically_completed_sources_with_clues'], f['name'])), 'clues': gaps})
    finally:
        db.DB_PATH, db.connect = previous_path, previous_connect
    return {'schema': 'rule-extraction-coverage-audit-v1', 'database': str(database.resolve()),
            'read_only': True, 'provider_calls': 0, 'scope': 'rule_pipeline.source_scope; current adopted layout; superseded and excluded observations filtered',
            'limitations': ['Clues are literal matching diagnostics, not an adjudicated count of missing rules.',
                'Titles, examples, paraphrases, merged rules and alternate same-page observations require review.',
                'Existing completed items without unit accounting have not been reprocessed or automatically approved.'], 'projects': projects}


def markdown(report):
    lines = ['# 项目规则整理覆盖审计', '', '日期：2026-12-06。使用当前程序实际选择的规范来源范围，数据库连接只读，没有模型请求或数据回写。', '',
             '下表是需要复核的线索，不是已经认定的遗漏规则数。逐字匹配未覆盖可能来自标题、教学案例、已改写条款或同页其他来源；不能直接升级为强制要求。', '']
    for project in report['projects']:
        counts = project['counts']
        lines += ['## ' + project['title'], '', '项目 ID：`' + project['id'] + '`', '',
                  '- 当前有效来源：' + str(counts.get('current_sources', 0)),
                  '- 有相同原文指纹的历史完成记录：' + str(counts.get('sources_with_historical_completion', 0)),
                  '- 历史完成但仍有逐字覆盖线索的来源：' + str(counts.get('historically_completed_sources_with_clues', 0)),
                  '- 已具备本次新版逐单元处理记录的来源：' + str(counts.get('sources_with_current_unit_accounting', 0)), '',
                  '| 资料 | 当前来源数 | 历史完成但待复核的来源数 |', '| --- | ---: | ---: |']
        for file in project['files']:
            lines.append('| ' + file['name'].replace('|', r'\|') + ' | ' + str(file['sources']) + ' | ' + str(file['historically_completed_sources_with_clues']) + ' |')
        lines += ['', '上述历史完成线索共 ' + str(counts.get('historical_clue_fragments', 0)) +
                  ' 个片段，其中 ' + str(counts.get('historical_clue_fragments_recorded_elsewhere_on_page', 0)) +
                  ' 个已在同页其他来源的条款中找到逐字记录。其余片段也可能是标题、案例或改写内容，仍需复核。', '', '### 原文抽样', '']
        examples = [g for g in project['clues'] if g['historically_completed']]
        for clue in examples[:6]:
            lines += ['- ' + clue['file'] + '，第 ' + str(clue['page']) + ' 页，来源 `' + clue['source_id'] + '`：']
            for item in clue['candidate_fragments'][:2]:
                lines.append('  - ' + item['quote'].replace('\n', ' ')[:260] + ('（同页其他来源已有逐字条款）' if item['recorded_elsewhere_on_same_page'] else ''))
        lines.append('')
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    report = audit(args.database)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    args.report.with_suffix('.md').write_text(markdown(report), encoding='utf-8')
    print(json.dumps({'report': str(args.report.resolve()), 'projects': [{'id': p['id'], 'counts': p['counts']} for p in report['projects']]}, ensure_ascii=False))


if __name__ == '__main__':main()
