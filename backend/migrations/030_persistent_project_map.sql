CREATE TABLE project_map_snapshots(
    snapshot_id TEXT PRIMARY KEY REFERENCES repository_snapshots(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    binding_id TEXT NOT NULL REFERENCES repository_bindings(id),
    map_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ready','failed')),
    fingerprint TEXT NOT NULL,
    file_count INTEGER NOT NULL CHECK(file_count>=0),
    indexed_content_count INTEGER NOT NULL CHECK(indexed_content_count>=0),
    created_at TEXT NOT NULL
);
CREATE INDEX project_map_snapshots_project ON project_map_snapshots(project_id,created_at DESC);
CREATE TABLE project_map_contents(
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL UNIQUE,
    byte_count INTEGER NOT NULL CHECK(byte_count>=0),
    line_count INTEGER NOT NULL CHECK(line_count>=0),
    preview TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE project_map_fts USING fts5(body,content='',tokenize='unicode61 remove_diacritics 2');
CREATE TABLE project_map_files(
    snapshot_id TEXT NOT NULL REFERENCES project_map_snapshots(snapshot_id),
    relative_path TEXT NOT NULL,
    content_id INTEGER NOT NULL REFERENCES project_map_contents(id),
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    symbols_json TEXT NOT NULL CHECK(json_valid(symbols_json)),
    line_count INTEGER NOT NULL CHECK(line_count>=0),
    PRIMARY KEY(snapshot_id,relative_path)
);
CREATE INDEX project_map_files_category ON project_map_files(snapshot_id,category,relative_path);
CREATE INDEX project_map_files_content ON project_map_files(content_id);
CREATE TABLE project_understanding_cache(
    project_id TEXT NOT NULL REFERENCES projects(id),
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    cache_key TEXT NOT NULL,
    packet_json TEXT NOT NULL CHECK(json_valid(packet_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(project_id,cache_key)
);
CREATE INDEX project_understanding_cache_snapshot ON project_understanding_cache(project_id,snapshot_id);
