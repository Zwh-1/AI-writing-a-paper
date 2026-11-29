"""Derive reusable capabilities from a frozen snapshot instead of scanning later.

A capability is a feature-level unit a chapter can cite: it names a business
subject, carries the paths and symbols that implement it, and records which
other capabilities it relies on. Derivation reads only the persistent project
map and static navigation already built for the same snapshot, so building the
index never re-reads source files and never executes project code.

Nothing here decides truth. A capability is a navigation handle; every quoted
claim still needs the exact byte range read and registered as evidence.
"""
from __future__ import annotations

import re
import time
from collections import Counter, defaultdict
from pathlib import PurePosixPath

from . import capability_vocabulary as vocabulary
from . import db
from .capability_vocabulary import CJK
from .writing_agent.common import digest, fail, owned

VERSION = 'capability.index.v1'
DERIVATION_VERSION = 'capability.derive.v5'
MAX_CAPABILITIES = 1500
MAX_PATHS_PER_CAPABILITY = 40
MAX_SYMBOLS_PER_CAPABILITY = 60
MAX_DEPENDENCIES = 24
# A capability keeps at most this share of an oversized layer; the rest stay
# reachable through ordinary retrieval rather than flooding the catalogue.
MIN_DIRECT_FILES = 2
# Ordering matters: the first matching prefix decides the layer name.
LAYER_PREFIXES = tuple(sorted(vocabulary.LAYER_NAMES, key=len, reverse=True))

DATA_SUFFIX = {'.sql', '.prisma', '.graphql', '.proto'}
DOC_SUFFIX = {'.md', '.txt', '.rst'}

TRIM = (
    'service', 'services', 'controller', 'controllers', 'handler', 'handlers',
    'repository', 'repositories', 'repo', 'usecase', 'usecases', 'adapter',
    'adapters', 'factory', 'factories', 'manager', 'providers', 'provider',
    'client', 'clients', 'module', 'modules', 'domain', 'entity',
    'schema', 'schemas', 'impl', 'impls', 'core', 'base', 'abstract',
    'default', 'registry', 'registries', 'resolver', 'resolvers',
    'validator', 'validators', 'verifier', 'verifiers', 'consumer',
    'consumers', 'listener', 'listeners', 'scheduler', 'schedulers',
    'worker', 'workers', 'dto', 'vo', 'request', 'response', 'exception',
    'exceptions', 'constant', 'constants', 'enum', 'enums',
)

GENERIC = {
    'service', 'api', 'index', 'main', 'app', 'src', 'lib', 'core', 'common',
    'base', 'util', 'utils', 'helper', 'helpers', 'type', 'types', 'model',
    'models', 'module', 'modules', 'data', 'db', 'test', 'tests', 'mock',
}


def _tokens(value):
    """Split a path segment into lowercase words without losing CJK runs."""
    spaced = re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', str(value))
    spaced = re.sub(r'([A-Z]+)([A-Z][a-z])', r'\1 \2', spaced)
    spaced = re.sub(r'[_.\-]+', ' ', spaced)
    return [word.casefold() for word in re.findall(r'[A-Za-z][A-Za-z0-9]*|[\u3400-\u9fff]+', spaced) if word]


def _subject(value):
    """Keep the meaningful middle of a name: drop plumbing words at both ends."""
    words = _tokens(value)
    original = list(words)
    while words and words[-1] in TRIM:
        words.pop()
    while words and words[0] in TRIM:
        words.pop(0)
    if not words:
        words = original
    return ' '.join(words)


def _layer(path):
    for prefix in LAYER_PREFIXES:
        if path.startswith(prefix):
            return prefix
    parts = PurePosixPath(path).parts
    return (parts[0] + '/') if parts else ''


def _chain(pid, path, ignore):
    """Meaningful directory segments under a layer, plus the file stem."""
    prefix = _layer(path)
    rest = path[len(prefix):]
    parts = [part for part in rest.split('/') if part]
    if not parts:
        return prefix, [], ''
    segments = []
    for part in parts[:-1]:
        name = _subject(part)
        if not name or part.casefold() in ignore or name.casefold() in ignore:
            continue
        if name in GENERIC:
            continue
        segments.append(name)
    stem = PurePosixPath(parts[-1]).stem
    if stem.casefold() in vocabulary.PAGE_STEMS:
        stem = ''
    leaf = _subject(stem) if stem else ''
    if leaf in GENERIC or leaf.casefold() in vocabulary.PAGE_STEMS:
        leaf = ''
    return prefix, segments, leaf


def _assign(pid, paths, ignore):
    """Group files into feature-level capabilities.

    A module is a directory with its own code, so a directory that directly
    holds at least ``MIN_DIRECT_FILES`` files becomes a capability. A directory
    with a single file is usually a leaf detail of the module above it, so it
    joins the nearest ancestor that qualifies. When no ancestor qualifies the
    file joins its layer's top-level subject, which is the only grouping the
    repository actually provides.
    """
    prefix_of, segments_of, leaf_of = {}, {}, {}
    direct = Counter()
    for path in paths:
        prefix, segments, leaf = _chain(pid, path, ignore)
        prefix_of[path], segments_of[path], leaf_of[path] = prefix, segments, leaf
        if segments:
            direct[(prefix, tuple(segments))] += 1
    groups = defaultdict(list)
    fallback = defaultdict(list)
    depths = {}
    for path in paths:
        prefix, segments, leaf = prefix_of[path], segments_of[path], leaf_of[path]
        chosen = None
        for depth in range(len(segments), 0, -1):
            key = (prefix, tuple(segments[:depth]))
            if direct.get(key, 0) >= MIN_DIRECT_FILES:
                # The module's own name is the subject; one parent segment is
                # kept only when the same name occurs elsewhere, so two modules
                # called "review" under different domains stay distinguishable
                # without every name growing a long path.
                chosen = ' '.join(segments[depth - 1:])
                depths[(prefix, chosen)] = (segments, depth)
                break
        if chosen:
            groups[(prefix, chosen)].append(path)
        elif segments:
            # No module-sized directory anywhere above: keep the domain subject.
            groups[(prefix, segments[0])].append(path)
            depths[(prefix, segments[0])] = (segments, 1)
        elif leaf:
            groups[(prefix, leaf)].append(path)
        else:
            fallback[prefix].append(path)
    # Files directly at a layer root have no subject at all. They form one
    # capability per layer rather than being silently dropped.
    for prefix, subset in fallback.items():
        groups[(prefix, vocabulary.layer_name(pid, prefix))].extend(subset)
    # Disambiguate same-named modules in one layer with their parent segment.
    repeated = Counter(subject for (_, subject) in groups)
    for (prefix, subject), subset in list(groups.items()):
        if repeated[subject] <= 1 or (prefix, subject) not in depths:
            continue
        segments, depth = depths[(prefix, subject)]
        if depth >= 2 and segments[depth - 2] != subject:
            name = f'{segments[depth - 2]} {subject}'
        else:
            # A top-level module repeated across layers keeps its own name; the
            # layer is already part of the capability's identity and slug.
            name = ' '.join(segments[:2]) if len(segments) > 1 else subject
        if name == subject:
            continue
        groups.pop((prefix, subject))
        groups[(prefix, name)].extend(subset)
    return groups


def _slug(prefix, subject):
    raw = f'{prefix}{subject}'.casefold()
    value = re.sub(r'[^a-z0-9\u3400-\u9fff]+', '-', raw).strip('-')
    return value[:120] or 'capability'


def _kind(pid, paths, layer):
    suffix = {PurePosixPath(path).suffix.lower() for path in paths}
    if '.sol' in suffix or '.circom' in suffix:
        return 'contract'
    if suffix & DATA_SUFFIX:
        return 'data'
    name = vocabulary.layer_name(pid, layer)
    if any('前端' in name for _ in (0,)):
        return 'interface'
    if '安全' in name:
        return 'security'
    if '入口' in name:
        return 'entry'
    if any(path.startswith('frontend/') for path in paths):
        return 'interface'
    if any('/security/' in path for path in paths):
        return 'security'
    return 'module'


def _summary(pid, name, layer, paths, symbols):
    """Deterministic description built only from observed structure."""
    where = vocabulary.layer_name(pid, layer)
    text = f'{name}位于{where}，涉及{len(paths)}个源码文件'
    if symbols:
        text += '，主要符号为' + '、'.join(symbols[:4])
    return text + '。'


def _file_rows(snapshot_id):
    return db.rows('SELECT relative_path,category,line_count,content_id FROM project_map_files '
                   'WHERE snapshot_id=? ORDER BY relative_path', (snapshot_id,))


def _symbol_rows(snapshot_id):
    rows = db.rows("SELECT relative_path,symbol,kind,line_start,line_end FROM code_units "
                   "WHERE snapshot_id=? AND kind IN ('function','class','contract','table','variable') "
                   "ORDER BY relative_path,line_start", (snapshot_id,))
    grouped = defaultdict(list)
    for row in rows:
        grouped[row['relative_path']].append(row)
    return grouped


def _import_edges(snapshot_id):
    """Static import edges only; they are navigation, never a runtime call graph."""
    rows = db.rows("SELECT source.relative_path AS source_path,target.relative_path AS target_path "
                   "FROM code_edges e "
                   "JOIN code_units source ON source.id=e.from_unit_id "
                   "JOIN code_units target ON target.id=e.to_unit_id "
                   "WHERE e.snapshot_id=? AND e.relation='imports' "
                   "AND e.resolution_state='resolved_import_path'",
                   (snapshot_id,))
    edges = defaultdict(set)
    for row in rows:
        if row['source_path'] != row['target_path']:
            edges[row['source_path']].add(row['target_path'])
    return edges


def eligible(path):
    """Skip dependencies, tests, prompt files and non-source artifacts."""
    from .project_grounding import DEPENDENCY
    from .project_map import PROMPT_FILES
    if PurePosixPath(path).name in PROMPT_FILES or DEPENDENCY.search(path):
        return False
    if PurePosixPath(path).suffix.lower() in DOC_SUFFIX | vocabulary.IGNORED_SUFFIX:
        return False
    if re.search(r'(?:^|/)(?:tests?|__tests__|spec|mocks?|fixtures?|test-support)(?:/|$)', path):
        return False
    if re.search(r'\.(?:test|spec)\.[a-z]+$', path, re.I):
        return False
    return True


def derive(pid, snapshot_id):
    """Build the capability set for one snapshot without touching source bytes."""
    started = time.perf_counter()
    ignore = vocabulary.ignore_names(pid)
    files = _file_rows(snapshot_id)
    symbols_by_path = _symbol_rows(snapshot_id)
    edges = _import_edges(snapshot_id)
    paths = [row['relative_path'] for row in files if eligible(row['relative_path'])]
    groups = _assign(pid, paths, ignore)
    meta = {}
    for (prefix, subject), subset in groups.items():
        grouping = prefix + '/'.join(subject.split())
        for path in subset:
            meta[path] = (prefix, subject, grouping)
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0][1]))
    skipped = len(files) - len(paths)
    if len(ordered) > MAX_CAPABILITIES:
        # Keep the largest modules; the remainder stay reachable through
        # ordinary retrieval rather than being silently reported as covered.
        dropped = sum(len(subset) for _, subset in ordered[MAX_CAPABILITIES:])
        ordered = ordered[:MAX_CAPABILITIES]
        skipped += dropped
    return {'files': files, 'symbols': symbols_by_path, 'edges': edges,
            'groups': ordered, 'meta': meta, 'skipped': skipped,
            'elapsed_ms': round((time.perf_counter() - started) * 1000, 3)}


def _paths_for(capability_paths):
    """Split a capability's files into entry/core/data roles."""
    entry, core, data = [], [], []
    for path in capability_paths:
        suffix = PurePosixPath(path).suffix.lower()
        stem = PurePosixPath(path).stem.casefold()
        if suffix in DATA_SUFFIX:
            data.append(path)
        elif stem in {'index', 'main', 'app', 'server', 'router', 'routes', 'mod'}:
            entry.append(path)
        else:
            core.append(path)
    if not entry and len(capability_paths) > 1:
        entry = sorted(capability_paths, key=lambda item: (len(PurePosixPath(item).parts), len(item)))[:1]
    if not core:
        core = [path for path in capability_paths if path not in entry]
    return entry[:4], core, data


def _symbols_of(paths, symbols_by_path, limit=MAX_SYMBOLS_PER_CAPABILITY):
    result, seen = [], set()
    for path in paths:
        for row in symbols_by_path.get(path, []):
            name = row['symbol']
            if not name or name in seen:
                continue
            seen.add(name)
            result.append({'name': name, 'kind': row['kind'], 'path': path,
                           'line_start': row['line_start'], 'line_end': row['line_end']})
            if len(result) >= limit:
                return result
    return result


def _dependencies(paths, meta, edges, own_key, limit=MAX_DEPENDENCIES):
    """Capabilities reached by a resolved static import, with the evidence path."""
    reached = {}
    for path in paths:
        for target in edges.get(path, ()):
            entry = meta.get(target)
            if not entry:
                continue
            key = (entry[0], entry[1])
            if key == own_key:
                continue
            record = reached.setdefault(key, {'key': key, 'files': [], 'from': path, 'to': target})
            if len(record['files']) < 5:
                record['files'].append(target)
    ordered = sorted(reached.values(), key=lambda row: (-len(row['files']), row['key'][1]))
    result = []
    for row in ordered[:limit]:
        prefix, subject = row['key']
        result.append({'slug': _slug(prefix, subject), 'name': subject, 'layer': prefix,
                       'via': {'from': row['from'], 'to': row['to']},
                       'relation': 'static_import', 'runtime_call_graph': False})
    return result


def _terms(name, keywords, paths, symbols, layer_name):
    """One bag of searchable text per capability, all from indexed structure."""
    parts = [name, layer_name, *keywords]
    parts.extend(paths[:24])
    parts.extend(row['name'] for row in symbols[:24])
    return ' '.join(part for part in parts if part)


def _capability_keywords(pid, subject, names, layer, paths):
    """Translate the vocabulary of a capability into both working languages.

    Keywords come from three places, and each answers a different question a
    writer might ask: the directory subject (what the module is), the public
    symbol names (what it exposes), and the layer (where it sits). Symbol names
    are split from camelCase so ``revokeCredential`` contributes both its words.
    """
    extra = []
    for name in names:
        extra.extend(_tokens(name))
    for path in paths[:8]:
        extra.extend(_tokens(PurePosixPath(path).stem))
    words = vocabulary.keywords_for(pid, subject, [layer, *extra])
    # Keep the derived words only when they add meaning; single letters from a
    # symbol name are noise, and the glossary already covers the common ones.
    return [word for word in dict.fromkeys(words) if len(word) > 1 or CJK.match(word)][:40]


def _fingerprint(snapshot, vocabulary_digest):
    """Identify the derivation inputs, not its output.

    The manifest hash pins the file set, the derivation version pins the
    heuristics, and the vocabulary digest pins the naming overrides. Together
    they decide the result, so an unchanged triple can skip derivation entirely
    instead of re-deriving and then comparing.
    """
    return digest([VERSION, DERIVATION_VERSION, snapshot['id'], snapshot['manifest_hash'],
                   vocabulary_digest])


def _vocabulary_digest(pid):
    return digest(vocabulary.overrides(pid))


def build(pid, snapshot_id, *, progress=None, force=False):
    """Derive and publish one ready capability index, or reuse the existing one.

    ``force`` rebuilds even when the fingerprint is unchanged, which is what a
    vocabulary edit needs; overrides themselves are persisted beforehand through
    :func:`set_vocabulary`, so that the naming layer stays a single entry point.
    """
    from . import project_map
    from .writing_agent import code_index
    snapshot = owned('snapshot', snapshot_id, pid)
    if snapshot['state'] != 'ready':
        fail('SNAPSHOT_UNSTABLE', '代码快照尚未就绪，不能建立能力索引', 409)
    fingerprint = _fingerprint(snapshot, _vocabulary_digest(pid))
    old = db.one('SELECT * FROM capability_indexes WHERE snapshot_id=?', (snapshot_id,))
    if (not force and old and old['status'] == 'ready' and old['index_version'] == VERSION
            and old['fingerprint'] == fingerprint):
        return {'snapshot_id': snapshot_id, 'status': 'ready', 'reused': True,
                'capability_count': old['capability_count']}
    # Symbols and import edges come from the navigation index. Deriving without
    # it would quietly produce capabilities with no functions and no
    # dependencies, which looks like a thin project rather than a missing step.
    code_index.ensure_snapshot(pid, snapshot_id)
    project_map.ensure_snapshot(pid, snapshot_id)
    derived = derive(pid, snapshot_id)
    if progress:
        progress('整理能力清单', 0, len(derived['groups']))
    line_counts = {row['relative_path']: row['line_count'] for row in derived['files']}
    symbols_by_path = derived['symbols']
    edges = derived['edges']
    meta = derived['meta']
    stamp = db.now()
    existing = {row['slug']: row for row in db.rows(
        'SELECT id,slug FROM capabilities WHERE project_id=?', (pid,))}
    rows_capability, rows_binding, rows_path, rows_fts = [], [], [], []
    for number, ((prefix, subject), paths) in enumerate(derived['groups'], 1):
        name = vocabulary.label(pid, subject, prefix) or subject
        if not name:
            continue
        slug = _slug(prefix, subject)
        entry, core, data = _paths_for(paths)
        symbols = _symbols_of([*entry, *core, *data], symbols_by_path)
        dependencies = _dependencies(paths, meta, edges, (prefix, subject))
        layer = vocabulary.layer_name(pid, prefix)
        keywords = _capability_keywords(pid, subject, [row['name'] for row in symbols], layer, paths)
        kind = _kind(pid, paths, prefix)
        scenarios = [f'{template}：{name}' for template in vocabulary.SCENARIOS.get(kind, ())]
        capability_id = existing.get(slug, {}).get('id') or db.uid()
        rows_capability.append((capability_id, pid, slug, name,
                                _summary(pid, name, prefix, paths, [row['name'] for row in symbols]),
                                kind, db.dumps(scenarios),
                                db.dumps(keywords),
                                db.dumps([layer]), 'derived', stamp, stamp))
        rows_binding.append((capability_id, snapshot_id, pid, entry[0] if entry else paths[0],
                             next((row['name'] for row in symbols if row['path'] == (entry[0] if entry else paths[0])), ''),
                             db.dumps(dependencies),
                             db.dumps(symbols),
                             0.7 if entry else 0.5, 'structural', len(paths),
                             sum(line_counts.get(path, 0) for path in paths[:MAX_PATHS_PER_CAPABILITY]),
                             fingerprint, stamp))
        for role, subset in (('entry', entry), ('core', core[:MAX_PATHS_PER_CAPABILITY]),
                             ('data', data[:MAX_PATHS_PER_CAPABILITY])):
            for path in subset:
                spans = [row for row in symbols if row['path'] == path]
                rows_path.append((capability_id, snapshot_id, path, role,
                                  spans[0]['line_start'] if spans else 1,
                                  spans[-1]['line_end'] if spans else max(1, line_counts.get(path, 1)),
                                  ' '.join(row['name'] for row in spans)[:600]))
        rows_fts.append((capability_id, snapshot_id,
                         _terms(name, keywords, paths, symbols, layer)))
        if progress and number % 25 == 0:
            progress('整理能力清单', number, len(derived['groups']))
    with db.transaction() as connection:
        connection.execute('DELETE FROM capability_code_paths WHERE snapshot_id=?', (snapshot_id,))
        connection.execute('DELETE FROM capability_bindings WHERE snapshot_id=?', (snapshot_id,))
        connection.execute('DELETE FROM capability_fts WHERE snapshot_id=?', (snapshot_id,))
        for values in rows_capability:
            connection.execute(
                'INSERT INTO capabilities VALUES(?,?,?,?,?,?,?,?,?,?,?,?) '
                'ON CONFLICT(project_id,slug) DO UPDATE SET name=excluded.name,summary=excluded.summary,'
                'kind=excluded.kind,scenarios_json=excluded.scenarios_json,keywords_json=excluded.keywords_json,'
                'tags_json=excluded.tags_json,updated_at=excluded.updated_at', values)
        connection.executemany('INSERT INTO capability_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)', rows_binding)
        connection.executemany('INSERT INTO capability_code_paths VALUES(?,?,?,?,?,?,?)', rows_path)
        connection.executemany('INSERT INTO capability_fts(capability_id,snapshot_id,terms) VALUES(?,?,?)', rows_fts)
        connection.execute(
            'INSERT INTO capability_indexes VALUES(?,?,?,?,?,?,?,?,?) '
            'ON CONFLICT(snapshot_id) DO UPDATE SET index_version=excluded.index_version,status=excluded.status,'
            'fingerprint=excluded.fingerprint,capability_count=excluded.capability_count,'
            'diagnostics_json=excluded.diagnostics_json,updated_at=excluded.updated_at',
            (snapshot_id, pid, VERSION, 'ready', fingerprint, len(rows_binding),
             db.dumps({'derive_ms': derived['elapsed_ms'], 'files_considered': len(derived['files']),
                       'files_skipped': derived['skipped'],
                       'runtime_call_graph': False, 'semantic_support': 'not_granted'}),
             stamp, stamp))
    return {'snapshot_id': snapshot_id, 'status': 'ready', 'reused': False,
            'capability_count': len(rows_binding),
            'timings_ms': {'derive': derived['elapsed_ms']}}

def _annotation(pid, capability_id):
    return db.one('SELECT * FROM capability_annotations WHERE project_id=? AND capability_id=?',
                  (pid, capability_id))


def _record(pid, row, snapshot_id=None):
    """One catalogue entry in the documented data model."""
    binding = db.one('SELECT * FROM capability_bindings WHERE capability_id=? AND snapshot_id=?',
                     (row['id'], snapshot_id)) if snapshot_id else db.one(
        'SELECT * FROM capability_bindings WHERE capability_id=? ORDER BY created_at DESC LIMIT 1',
        (row['id'],))
    paths = db.rows('SELECT relative_path,role,line_start,line_end,symbols FROM capability_code_paths '
                    'WHERE capability_id=? AND snapshot_id=? ORDER BY role,relative_path',
                    (row['id'], binding['snapshot_id'])) if binding else []
    annotation = _annotation(pid, row['id'])
    from .capability_match import _effective
    record = _effective({**row,
                         'scenarios': db.loads(row['scenarios_json'], []),
                         'keywords': db.loads(row['keywords_json'], []),
                         'tags': db.loads(row['tags_json'], []),
                         'entry_path': binding['entry_path'] if binding else '',
                         'entry_symbol': binding['entry_symbol'] if binding else '',
                         'dependencies': db.loads(binding['dependencies_json'], []) if binding else [],
                         'symbols': db.loads(binding['symbols_json'], []) if binding else [],
                         'confidence': binding['confidence'] if binding else 0.0},
                        annotation)
    return {'capability_id': row['id'], 'slug': row['slug'], 'name': record['name'],
            'summary': record['summary'], 'kind': record['kind'],
            'scenarios': record['scenarios'], 'keywords': record['keywords'],
            'tags': record['tags'], 'origin': row['origin'],
            'annotated': bool(record.get('annotated')),
            'pinned': bool(record.get('pinned')),
            'note': record.get('note') or '',
            'entry_path': record['entry_path'], 'entry_symbol': record['entry_symbol'],
            'confidence': record['confidence'],
            'symbols': [{'name': item['name'], 'kind': item['kind'],
                         'path': item['path'], 'line_start': item['line_start'],
                         'line_end': item['line_end']} for item in record['symbols'][:60]],
            'dependencies': record['dependencies'],
            'code_paths': [{'relative_path': item['relative_path'], 'role': item['role'],
                            'line_start': item['line_start'], 'line_end': item['line_end'],
                            'symbols': item['symbols'].split()[:12]} for item in paths],
            'snapshot_id': binding['snapshot_id'] if binding else None,
            'updated_at': row['updated_at']}


def catalogue(pid, snapshot_id=None, *, query='', kind='', limit=60, cursor=''):
    """Return the structured capability list, optionally filtered or searched."""
    from . import security
    security.require_project(pid)
    limit = max(1, min(int(limit), 500))
    if snapshot_id:
        owned('snapshot', snapshot_id, pid)
        state = db.one('SELECT * FROM capability_indexes WHERE snapshot_id=?', (snapshot_id,))
        if not state or state['status'] != 'ready':
            build(pid, snapshot_id)
    else:
        latest = db.one('SELECT snapshot_id FROM capability_indexes WHERE project_id=? '
                        "AND status='ready' ORDER BY updated_at DESC LIMIT 1", (pid,))
        snapshot_id = latest['snapshot_id'] if latest else None
    if not snapshot_id:
        return {'project_id': pid, 'snapshot_id': None, 'items': [], 'total': 0,
                'status': 'not_built',
                'next_action': '绑定代码来源并建立快照后即可生成能力清单'}
    ids = []
    if query.strip():
        from .capability_match import tokenize
        words = tokenize(query)[:12]
        expression = ' OR '.join('"' + word.replace('"', '""') + '"' for word in words)
        try:
            ids = [row['capability_id'] for row in db.rows(
                'SELECT capability_id FROM capability_fts WHERE snapshot_id=? AND capability_fts MATCH ? '
                'ORDER BY bm25(capability_fts) LIMIT 400', (snapshot_id, expression))]
        except Exception as error:
            if 'fts5' not in str(error).lower() and 'syntax' not in str(error).lower():
                raise
            ids = []
    args = [snapshot_id, pid]
    sql = ('SELECT c.* FROM capabilities c JOIN capability_bindings b '
           'ON b.capability_id=c.id AND b.snapshot_id=? WHERE c.project_id=?')
    if kind:
        sql += ' AND c.kind=?'
        args.append(kind)
    if ids:
        sql += ' AND c.id IN (' + ','.join('?' for _ in ids) + ')'
        args.extend(ids)
    sql += ' ORDER BY c.slug LIMIT ?'
    args.append(limit + 1)
    rows = db.rows(sql, args)
    more = len(rows) > limit
    rows = rows[:limit]
    items = [_record(pid, row, snapshot_id) for row in rows]
    if ids:
        order = {value: position for position, value in enumerate(ids)}
        items.sort(key=lambda item: order.get(item['capability_id'], 10 ** 6))
    return {'project_id': pid, 'snapshot_id': snapshot_id, 'items': items,
            'total': len(items), 'has_more': more,
            'next_cursor': items[-1]['slug'] if more and items else None,
            'index_version': VERSION,
            'policy': '能力清单是检索入口；引用其代码前仍需读取实际行范围并登记证据。'}


def get(pid, capability_id, snapshot_id=None):
    """Read one capability by id or slug."""
    from . import security
    security.require_project(pid)
    row = db.one('SELECT * FROM capabilities WHERE project_id=? AND (id=? OR slug=?)',
                 (pid, capability_id, capability_id))
    if not row:
        fail('NOT_FOUND', '能力不存在或不属于当前项目', 404)
    return _record(pid, row, snapshot_id)


def annotate(pid, capability_id, body, *, clear=False):
    """Attach an author correction; derivation stays untouched and reversible.

    This is how the mechanism stays extensible without hand-editing generated
    data: the index can always be rebuilt, and every manual change survives it
    because annotations live in their own table keyed by capability.
    """
    from . import security
    security.require_project(pid)
    row = db.one('SELECT * FROM capabilities WHERE project_id=? AND (id=? OR slug=?)',
                 (pid, capability_id, capability_id))
    if not row:
        fail('NOT_FOUND', '能力不存在或不属于当前项目', 404)
    if clear:
        db.execute('DELETE FROM capability_annotations WHERE project_id=? AND capability_id=?',
                   (pid, row['id']))
        return _record(pid, row)
    allowed = {'name', 'summary', 'scenarios', 'keywords', 'tags', 'pinned', 'note'}
    if not isinstance(body, dict) or set(body) - allowed:
        fail('INVALID_ANNOTATION', '标注字段无效')
    current = _annotation(pid, row['id'])
    values = {'name': (current or {}).get('name'), 'summary': (current or {}).get('summary'),
              'scenarios_json': (current or {}).get('scenarios_json', '[]'),
              'keywords_json': (current or {}).get('keywords_json', '[]'),
              'tags_json': (current or {}).get('tags_json', '[]'),
              'pinned': (current or {}).get('pinned', 0), 'note': (current or {}).get('note', '')}
    for field in ('name', 'summary', 'note'):
        if field in body:
            if not isinstance(body[field], str) or len(body[field]) > 2000:
                fail('INVALID_ANNOTATION', f'{field}必须是不超过2000字的文本')
            values[field] = body[field]
    for field, column in (('scenarios', 'scenarios_json'), ('keywords', 'keywords_json'),
                          ('tags', 'tags_json')):
        if field in body:
            if not isinstance(body[field], list) or any(not isinstance(item, str) for item in body[field]):
                fail('INVALID_ANNOTATION', f'{field}必须是字符串数组')
            values[column] = db.dumps(body[field][:60])
    if 'pinned' in body:
        if type(body['pinned']) is not bool:
            fail('INVALID_ANNOTATION', 'pinned必须是布尔值')
        values['pinned'] = 1 if body['pinned'] else 0
    db.execute('INSERT INTO capability_annotations VALUES(?,?,?,?,?,?,?,?,?,?) '
               'ON CONFLICT(project_id,capability_id) DO UPDATE SET name=excluded.name,'
               'summary=excluded.summary,scenarios_json=excluded.scenarios_json,'
               'keywords_json=excluded.keywords_json,tags_json=excluded.tags_json,'
               'pinned=excluded.pinned,note=excluded.note,updated_at=excluded.updated_at',
               (pid, row['id'], values['name'], values['summary'], values['scenarios_json'],
                values['keywords_json'], values['tags_json'], values['pinned'],
                values['note'], db.now()))
    return _record(pid, row)


def set_vocabulary(pid, body):
    """Merge vocabulary overrides; a rebuild is explicit and never automatic."""
    from . import security
    security.require_project(pid)
    if not isinstance(body, dict):
        fail('INVALID_VOCABULARY', '词表必须是对象')
    allowed = {'terms', 'ignore', 'rename', 'layer_names', 'snapshot_id', 'rebuild'}
    if set(body) - allowed:
        fail('INVALID_VOCABULARY', '词表字段无效')
    current = db.setting('capability_vocabulary:' + pid, {})
    if not isinstance(current, dict):
        current = {}
    merged = {**current}
    for field in ('terms', 'rename', 'layer_names'):
        if field in body:
            if not isinstance(body[field], dict) or any(
                    not isinstance(key, str) or not isinstance(value, str)
                    for key, value in body[field].items()):
                fail('INVALID_VOCABULARY', f'{field}必须是字符串到字符串的映射')
            merged[field] = {**merged.get(field, {}), **body[field]}
    if 'ignore' in body:
        if not isinstance(body['ignore'], list) or any(not isinstance(item, str) for item in body['ignore']):
            fail('INVALID_VOCABULARY', 'ignore必须是字符串数组')
        merged['ignore'] = list(dict.fromkeys([*merged.get('ignore', []), *body['ignore']]))[:200]
    db.set_setting('capability_vocabulary:' + pid, merged)
    result = {'project_id': pid, 'vocabulary': merged, 'rebuilt': None}
    if body.get('rebuild') and body.get('snapshot_id'):
        result['rebuilt'] = build(pid, body['snapshot_id'], force=True)
    return result
