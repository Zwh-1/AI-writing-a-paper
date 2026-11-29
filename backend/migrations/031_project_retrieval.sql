CREATE TABLE project_source_metadata(
    binding_id TEXT PRIMARY KEY REFERENCES repository_bindings(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_kind TEXT NOT NULL CHECK(source_kind IN ('unknown','working_directory','git_commit','frozen_copy','imported_package')),
    origin_root TEXT NOT NULL DEFAULT '',
    copied_from TEXT NOT NULL DEFAULT '',
    copied_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE project_retrieval_indexes(
    snapshot_id TEXT PRIMARY KEY REFERENCES repository_snapshots(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    index_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('building','ready','failed')),
    fingerprint TEXT NOT NULL,
    file_count INTEGER NOT NULL DEFAULT 0,
    unit_count INTEGER NOT NULL DEFAULT 0,
    new_content_count INTEGER NOT NULL DEFAULT 0,
    diagnostics_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
CREATE TABLE project_search_contents(
    id INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL,
    index_version TEXT NOT NULL,
    line_count INTEGER NOT NULL,
    character_count INTEGER NOT NULL,
    UNIQUE(sha256,index_version)
);
CREATE TABLE project_search_units(
    id INTEGER PRIMARY KEY,
    content_id INTEGER NOT NULL REFERENCES project_search_contents(id),
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    byte_count INTEGER NOT NULL,
    complete_lines INTEGER NOT NULL CHECK(complete_lines IN (0,1))
);
CREATE INDEX project_search_units_content ON project_search_units(content_id,char_start);
CREATE VIRTUAL TABLE project_search_fts USING fts5(terms,content='',tokenize='unicode61 remove_diacritics 2');
CREATE TABLE project_search_files(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    relative_path TEXT NOT NULL,
    content_id INTEGER NOT NULL REFERENCES project_search_contents(id),
    category TEXT NOT NULL,
    metadata_hash TEXT NOT NULL,
    UNIQUE(snapshot_id,relative_path)
);
CREATE INDEX project_search_files_content ON project_search_files(content_id,snapshot_id);
CREATE INDEX project_search_files_snapshot ON project_search_files(snapshot_id,relative_path);
CREATE VIRTUAL TABLE project_search_paths_fts USING fts5(terms,content='',tokenize='unicode61 remove_diacritics 2');
CREATE TABLE project_reading_receipts(
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    relative_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    char_start INTEGER NOT NULL,
    char_end INTEGER NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    permission_stamp TEXT NOT NULL,
    evidence_id TEXT REFERENCES evidence_items(id),
    created_at TEXT NOT NULL,
    UNIQUE(project_id,snapshot_id,relative_path,char_start,char_end,permission_stamp)
);
CREATE INDEX project_reading_receipts_snapshot ON project_reading_receipts(project_id,snapshot_id,relative_path);
CREATE TABLE project_evidence_search(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_id TEXT NOT NULL UNIQUE REFERENCES evidence_items(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    payload_hash TEXT NOT NULL
);
CREATE INDEX project_evidence_search_project ON project_evidence_search(project_id,evidence_id);
CREATE VIRTUAL TABLE project_evidence_search_fts USING fts5(terms,content='',tokenize='unicode61 remove_diacritics 2');
CREATE TABLE project_retrieval_runs(
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    snapshot_id TEXT REFERENCES repository_snapshots(id),
    section_id TEXT,
    query TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    receipt_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX project_retrieval_runs_project ON project_retrieval_runs(project_id,created_at DESC);
CREATE INDEX code_units_snapshot_symbol_v2 ON code_units(snapshot_id,lower(symbol),relative_path);
CREATE TABLE project_fact_cards(
    project_id TEXT NOT NULL REFERENCES projects(id),
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    question_hash TEXT NOT NULL,
    packet_json TEXT NOT NULL,
    dependencies_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(project_id,snapshot_id,question_hash)
);
