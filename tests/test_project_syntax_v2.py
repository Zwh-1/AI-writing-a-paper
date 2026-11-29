import pytest
from app import db
from app.project_syntax import python_syntax,brace_syntax,resolve_import,sql_syntax
from app.writing_agent import repository,code_index
from test_writing_agent import env  # noqa: F401


def test_python_ast_uses_real_body_boundaries_and_import_aliases():
    text='from .service import approve as allow\n\n@decorator\ndef execute(value):\n    if value:\n        return allow(value)\n    return False\n\nother = 1\n'
    result=python_syntax(text,'app/entry.py')
    definition=next(row for row in result['definitions'] if row['symbol']=='execute')
    assert (definition['start'],definition['end'])==(3,7)
    assert result['imports'][0]['bindings']==[{'local':'allow','imported':'approve'}]
    assert not result['diagnostics']


def test_invalid_python_reports_structure_gap_without_executing_anything():
    result=python_syntax('def broken(:\n    pass','broken.py')
    assert result['diagnostics'] and not result['definitions']


@pytest.mark.parametrize(('path','target','paths','expected'),[
    ('app/routes.py','.services',{'app/services.py'},'app/services.py'),
    ('app/api/routes.py','..services',{'app/services.py'},'app/services.py'),
    ('src/main.ts','./flow.js',{'src/flow.ts'},'src/flow.ts'),
    ('src/main.ts','./flow',{'src/flow.ts','src/flow.js'},None),
])
def test_import_resolution_requires_unique_frozen_path(path,target,paths,expected):
    assert resolve_import(path,target,paths)==expected


def test_solidity_body_boundaries_ignore_braces_in_strings_and_comments():
    text='contract Token {\n function mint() external {\n  string memory value = "}"; // }\n  if (true) { emit Mint(); }\n }\n}\n'
    result=brace_syntax(text,'contracts/Token.sol')
    fn=next(row for row in result['definitions'] if row['symbol']=='mint')
    assert fn['start']==2 and fn['end']==5
    assert result['structural_only']


def test_sql_table_navigation_does_not_claim_runtime_schema():
    result=sql_syntax('-- definition only\nCREATE TABLE logs(id INTEGER PRIMARY KEY, message TEXT);','schema.sql')
    assert result['definitions'][0]['symbol']=='logs'
    assert result['structural_only']


def test_typescript_tsconfig_alias_and_imported_call_are_resolved(env):
    root=env['root'];(root/'src/domain').mkdir(parents=True)
    (root/'tsconfig.json').write_text('{"compilerOptions":{"baseUrl":".","paths":{"@/*":["src/*"]}}}',encoding='utf-8')
    (root/'src/domain/flow.ts').write_text('export function execute(){return true;}',encoding='utf-8')
    (root/'src/main.ts').write_text("import {execute as go} from '@/domain/flow';\nexport function run(){return go();}",encoding='utf-8')
    snapshot=repository.capture(env['pid'],env['binding']['id'])
    edges=db.rows('SELECT e.*,t.relative_path FROM code_edges e LEFT JOIN code_units t ON t.id=e.to_unit_id WHERE e.snapshot_id=?',(snapshot['id'],))
    assert any(edge['relation']=='imports' and edge['resolution_state']=='resolved_import_path' and edge['relative_path']=='src/domain/flow.ts' for edge in edges)
    assert any(edge['relation']=='references_symbol' and edge['resolution_state']=='candidate_import_alias' for edge in edges)
    assert code_index.ensure_snapshot(env['pid'],snapshot['id'])['reused']


def test_navigation_replacement_has_indexes_for_both_foreign_keys(env):
    with db.connect() as connection:
        indexes={row[1] for row in connection.execute('PRAGMA index_list(code_edges)')}
    assert {'idx_code_edges_from_unit_v2','idx_code_edges_to_unit_v2','idx_code_edges_snapshot_v2'}<=indexes
    db.execute("UPDATE code_units SET parser_version='previous-navigation' WHERE snapshot_id=? AND kind='file'",(env['snapshot']['id'],))
    result=code_index.ensure_snapshot(env['pid'],env['snapshot']['id'])
    expected=db.one('SELECT COUNT(*) AS n FROM repository_snapshot_files WHERE snapshot_id=?',(env['snapshot']['id'],))['n']
    assert result['files']==expected and result['timings_ms']['atomic_publish']>=0
    with db.connect() as connection:assert connection.execute('PRAGMA foreign_key_check').fetchone() is None
