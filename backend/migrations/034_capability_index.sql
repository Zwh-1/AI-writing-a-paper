-- Capability index: feature-level capabilities derived from a frozen snapshot,
-- so a writing request can load only the code context it actually needs.
CREATE TABLE capability_indexes(
    snapshot_id TEXT PRIMARY KEY REFERENCES repository_snapshots(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    index_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('building','ready','failed')),
    fingerprint TEXT NOT NULL,
    capability_count INTEGER NOT NULL DEFAULT 0 CHECK(capability_count>=0),
    diagnostics_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(diagnostics_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX capability_indexes_project ON capability_indexes(project_id,updated_at DESC);

CREATE TABLE capabilities(
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'module',
    scenarios_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(scenarios_json)),
    keywords_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(keywords_json)),
    tags_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(tags_json)),
    origin TEXT NOT NULL DEFAULT 'derived' CHECK(origin IN ('derived','annotated','manual')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id,slug)
);
CREATE INDEX capabilities_project ON capabilities(project_id,slug);

CREATE TABLE capability_bindings(
    capability_id TEXT NOT NULL REFERENCES capabilities(id),
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    entry_path TEXT NOT NULL,
    entry_symbol TEXT NOT NULL DEFAULT '',
    dependencies_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(dependencies_json)),
    symbols_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(symbols_json)),
    confidence REAL NOT NULL DEFAULT 0.5,
    derivation TEXT NOT NULL DEFAULT 'structural',
    file_count INTEGER NOT NULL DEFAULT 0,
    line_count INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(capability_id,snapshot_id)
);
CREATE INDEX capability_bindings_snapshot ON capability_bindings(snapshot_id,capability_id);

CREATE TABLE capability_code_paths(
    capability_id TEXT NOT NULL REFERENCES capabilities(id),
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    relative_path TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('entry','core','module','data')),
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    symbols TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(capability_id,snapshot_id,relative_path,role)
);
CREATE INDEX capability_code_paths_lookup ON capability_code_paths(snapshot_id,capability_id,role);

CREATE VIRTUAL TABLE capability_fts USING fts5(
    capability_id UNINDEXED,
    snapshot_id UNINDEXED,
    terms,
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE capability_annotations(
    project_id TEXT NOT NULL REFERENCES projects(id),
    capability_id TEXT NOT NULL REFERENCES capabilities(id),
    name TEXT,
    summary TEXT,
    scenarios_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(scenarios_json)),
    keywords_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(keywords_json)),
    tags_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(tags_json)),
    pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0,1)),
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY(project_id,capability_id)
);

CREATE TABLE capability_match_log(
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    requirement TEXT NOT NULL,
    match_version TEXT NOT NULL,
    result_json TEXT NOT NULL CHECK(json_valid(result_json)),
    created_at TEXT NOT NULL
);
CREATE INDEX capability_match_log_project ON capability_match_log(project_id,created_at DESC);
