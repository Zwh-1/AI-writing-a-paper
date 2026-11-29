"""Capability index and on-demand retrieval coverage.

The point of these tests is the boundary the mechanism promises: a requirement
selects a small set of capabilities, only those paths are read, and everything
else in the snapshot stays out of the answer. They also pin the three things a
derived index must never do - treat a file name as proof, treat a static import
as a runtime call, or silently drop what the budget could not load.
"""
import pytest
from fastapi import HTTPException

from app import db, capability_index, capability_match, capability_vocabulary
from app.writing_agent import repository
from test_writing_agent import env  # noqa: F401


def snapshot_with(env, files):
    """Capture a snapshot with the given extra files under the bound root."""
    for path, text in files.items():
        target = env['root'] / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8', newline='')
    return repository.capture(env['pid'], env['binding']['id'])


def build(env, snapshot):
    return capability_index.build(env['pid'], snapshot['id'])


def names(result):
    return [row['name'] for row in result['capabilities']]


def test_small_module_becomes_one_capability_with_paths_and_symbols(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts':
            'export function revokeCredential(id: string) { return id; }\n'
            'export function revocationReason(id: string) { return id; }\n',
        'backend/src/domain/credential/index.ts':
            'export * from "./revocation";\n',
    })
    state = build(env, snapshot)
    assert state['status'] == 'ready'
    record = capability_index.get(env['pid'], 'backend-src-domain-credential', snapshot['id'])
    assert record['kind'] == 'module'
    assert record['entry_path'] == 'backend/src/domain/credential/index.ts'
    paths = {item['relative_path'] for item in record['code_paths']}
    assert 'backend/src/domain/credential/revocation.ts' in paths
    assert {'revokeCredential', 'revocationReason'} <= {item['name'] for item in record['symbols']}
    assert record['scenarios'] and record['summary']
    assert record['confidence'] > 0


def test_contract_layer_is_typed_and_named_from_the_layer(env):
    snapshot = snapshot_with(env, {
        'contracts/contracts/core/credential/SBTBase.sol':
            'contract SBTBase {\n  function locked() public pure returns (bool) { return true; }\n}\n',
        'contracts/contracts/core/credential/EvolutionSBT.sol':
            'contract EvolutionSBT {\n  function evolve() public {}\n}\n',
    })
    build(env, snapshot)
    record = capability_index.get(env['pid'], 'contracts-contracts-credential', snapshot['id'])
    assert record['kind'] == 'contract'
    assert record['name'].endswith('合约')


def test_tests_and_config_never_become_capabilities(env):
    snapshot = snapshot_with(env, {
        'backend/tests/credential/revocation.test.ts': 'it("works", () => {});\n',
        'frontend/src/features/credential/package.json': '{"name":"credential"}\n',
    })
    build(env, snapshot)
    slugs = {row['slug'] for row in db.rows(
        'SELECT slug FROM capabilities WHERE project_id=?', (env['pid'],))}
    assert not any('credential' in slug and 'tests' in slug for slug in slugs)
    assert 'frontend-src-features-credential' not in slugs


def test_requirement_matches_the_right_module_and_ignores_the_rest(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts':
            'export function revokeCredential(id: string) { return "已撤销"; }\n',
        'backend/src/domain/billing/invoice.ts':
            'export function issueInvoice(id: string) { return "账单"; }\n',
        'backend/src/domain/credential/issuance.ts':
            'export function issueCredential(id: string) { return "已发行"; }\n',
    })
    build(env, snapshot)
    result = capability_match.match(env['pid'], snapshot['id'], '凭证撤销')
    assert result['capabilities']
    assert '凭证' in names(result)[0] or '凭证' in ''.join(names(result))
    selected = {item['relative_path'] for item in result['context']}
    assert 'backend/src/domain/credential/revocation.ts' in selected
    assert 'backend/src/domain/billing/invoice.ts' not in selected


def test_context_only_reads_selected_ranges_and_reports_the_budget(env):
    body = '\n'.join(f'export const value{number} = {number};' for number in range(400))
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/ledger.ts': body + '\n',
        'backend/src/domain/credential/other.ts': body + '\n',
    })
    build(env, snapshot)
    packed = capability_match.pack(env['pid'], snapshot['id'], '凭证台账', token_budget=1200)
    assert packed['context_stats']['token_budget'] == 1200
    assert packed['context_stats']['estimated_tokens'] <= 1200
    assert packed['unloaded'], 'a truncated budget must name what it skipped'
    for item in packed['context']:
        assert item['text']
        assert isinstance(item['char_start'], int) and isinstance(item['char_end'], int)
        assert item['char_end'] > item['char_start']
    assert packed['read_scope'] == 'exact_snapshot_ranges_not_evidence'


def test_dependency_is_static_navigation_not_a_runtime_claim(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts':
            'import { score } from "../reputation/score";\n'
            'export function revokeCredential() { return score(); }\n',
        'backend/src/domain/reputation/score.ts':
            'export function score() { return 1; }\nexport function penalize() { return 2; }\n',
    })
    build(env, snapshot)
    record = capability_index.get(env['pid'], 'backend-src-domain-credential', snapshot['id'])
    dependency = next((item for item in record['dependencies'] if 'reputation' in item['slug']), None)
    assert dependency is not None
    assert dependency['relation'] == 'static_import'
    assert dependency['runtime_call_graph'] is False
    assert dependency['via']['from'].endswith('revocation.ts')


def test_index_is_reused_until_the_fingerprint_changes(env, monkeypatch):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
    })
    build(env, snapshot)

    def unexpected(*args, **kwargs):
        raise AssertionError('an unchanged snapshot must reuse its capability index')
    monkeypatch.setattr(capability_index, 'derive', unexpected)
    again = capability_index.build(env['pid'], snapshot['id'])
    assert again['reused'] is True


def test_new_snapshot_gets_its_own_capability_set(env):
    first = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
    })
    build(env, first)
    second = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
        'backend/src/domain/archive/growth.ts': 'export function growth() {}\n',
        'backend/src/domain/archive/progress.ts': 'export function progress() {}\n',
    })
    state = build(env, second)
    assert state['snapshot_id'] == second['id']
    slugs = {row['slug'] for row in db.rows(
        'SELECT c.slug FROM capabilities c JOIN capability_bindings b '
        'ON b.capability_id=c.id WHERE b.snapshot_id=?', (second['id'],))}
    assert 'backend-src-domain-archive' in slugs
    assert 'backend-src-domain-archive' not in {row['slug'] for row in db.rows(
        'SELECT c.slug FROM capabilities c JOIN capability_bindings b '
        'ON b.capability_id=c.id WHERE b.snapshot_id=?', (first['id'],))}


def test_annotation_overrides_derived_text_without_rewriting_it(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
    })
    build(env, snapshot)
    original = capability_index.get(env['pid'], 'backend-src-domain-credential', snapshot['id'])
    updated = capability_index.annotate(env['pid'], 'backend-src-domain-credential', {
        'name': '凭证撤销与发行', 'summary': '作者补充的功能描述',
        'scenarios': ['第四章凭证生命周期'], 'keywords': ['撤销后重发'],
        'pinned': True})
    assert updated['name'] == '凭证撤销与发行'
    assert updated['summary'] == '作者补充的功能描述'
    assert updated['annotated'] is True
    assert updated['scenarios'] == ['第四章凭证生命周期']
    derived = db.one('SELECT name,summary FROM capabilities WHERE id=?', (original['capability_id'],))
    assert derived['name'] == original['name']
    # The annotation survives a rebuild because it lives in its own table.
    capability_index.build(env['pid'], snapshot['id'], force=True)
    assert capability_index.get(env['pid'], 'backend-src-domain-credential')['name'] == '凭证撤销与发行'


def test_pinned_capability_is_always_returned(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
        'backend/src/domain/billing/invoice.ts': 'export function invoice() {}\n',
        'backend/src/domain/billing/settle.ts': 'export function settle() {}\n',
    })
    build(env, snapshot)
    capability_index.annotate(env['pid'], 'backend-src-domain-billing', {'pinned': True})
    result = capability_match.match(env['pid'], snapshot['id'], '凭证撤销', limit=4)
    # The pinned module is unrelated to the requirement, so it can only appear
    # because pinning put it there; assert on the slug, not on the translated name.
    assert 'backend-src-domain-billing' in [row['slug'] for row in result['capabilities']]


def test_kind_filter_keeps_pages_out_of_a_contract_question(env):
    snapshot = snapshot_with(env, {
        'contracts/contracts/core/credential/SBTBase.sol': 'contract SBTBase { function locked() public {} }\n',
        'contracts/contracts/core/credential/EvolutionSBT.sol': 'contract EvolutionSBT { function evolve() public {} }\n',
        'frontend/src/features/credential/revocation-panel.tsx': 'export function Panel() { return null; }\n',
        'frontend/src/features/credential/revocation-list.tsx': 'export function List() { return null; }\n',
    })
    build(env, snapshot)
    result = capability_match.match(env['pid'], snapshot['id'], '凭证撤销', kinds=['contract'])
    assert result['capabilities']
    assert all(row['kind'] == 'contract' for row in result['capabilities'])


def test_vocabulary_override_renames_derived_capabilities(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
    })
    build(env, snapshot)
    capability_index.set_vocabulary(env['pid'], {
        'terms': {'credential': '凭证模块'},
        'rename': {'credential': '凭证管理'}})
    capability_index.build(env['pid'], snapshot['id'], force=True)
    assert capability_index.get(env['pid'], 'backend-src-domain-credential')['name'] == '凭证管理'


def test_unbuilt_snapshot_builds_lazily_on_first_match(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
    })
    assert not db.one('SELECT 1 FROM capability_indexes WHERE snapshot_id=?', (snapshot['id'],))
    result = capability_match.match(env['pid'], snapshot['id'], '凭证')
    assert result['capabilities']
    assert db.one('SELECT status FROM capability_indexes WHERE snapshot_id=?', (snapshot['id'],))['status'] == 'ready'


def test_match_rejects_a_blank_requirement(env):
    snapshot = snapshot_with(env, {'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n'})
    with pytest.raises(HTTPException):
        capability_match.match(env['pid'], snapshot['id'], '   ')


def test_match_rejects_a_foreign_snapshot(env):
    other = db.uid()
    with pytest.raises(HTTPException):
        capability_match.match(env['pid'], other, '凭证')


def test_tools_expose_capability_search_only_with_code(env):
    from app.writing_agent import tools
    with_code = {item['function']['name'] for item in tools.schemas(include_code=True)}
    without = {item['function']['name'] for item in tools.schemas(include_code=False)}
    assert 'search_capabilities' in with_code and 'read_capability' in with_code
    assert 'search_capabilities' not in without and 'read_capability' not in without
    assert 'search_capabilities' in tools.CODE_TOOLS


def test_catalogue_lists_entry_symbols_and_code_paths(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() {}\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() {}\n',
    })
    build(env, snapshot)
    listing = capability_index.catalogue(env['pid'], snapshot['id'], limit=5)
    assert listing['items']
    row = listing['items'][0]
    for field in ('name', 'summary', 'scenarios', 'entry_path', 'symbols',
                  'dependencies', 'code_paths', 'kind', 'keywords'):
        assert field in row
    assert listing['index_version']


def test_catalogue_search_finds_a_module_by_chinese_word(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/reputation/score.ts': 'export function score() { return 1; }\n',
        'backend/src/domain/reputation/penalty.ts': 'export function penalize() { return 2; }\n',
    })
    build(env, snapshot)
    listing = capability_index.catalogue(env['pid'], snapshot['id'], query='信誉')
    assert listing['items']
    assert any('信誉' in row['name'] for row in listing['items'])


def test_http_endpoints_match_and_load(env):
    snapshot = snapshot_with(env, {
        'backend/src/domain/credential/revocation.ts': 'export function revoke() { return 1; }\n',
        'backend/src/domain/credential/issue.ts': 'export function issue() { return 2; }\n',
    })
    build(env, snapshot)
    base = f"/api/v1/projects/{env['pid']}/capability-catalogue"
    listing = env['client'].get(base, params={'snapshot_id': snapshot['id'], 'limit': 5})
    assert listing.status_code == 200, listing.text
    assert listing.json()['items']
    matched = env['client'].post(base + '/match', json={
        'snapshot_id': snapshot['id'], 'requirement': '凭证撤销'})
    assert matched.status_code == 200, matched.text
    assert matched.json()['capabilities']
    loaded = env['client'].post(base + '/context', json={
        'snapshot_id': snapshot['id'], 'requirement': '凭证撤销', 'token_budget': 2000})
    assert loaded.status_code == 200, loaded.text
    assert loaded.json()['context']
    annotated = env['client'].patch(base + '/backend-src-domain-credential',
                                    json={'note': '本章引用'})
    assert annotated.status_code == 200, annotated.text
    assert annotated.json()['note'] == '本章引用'
