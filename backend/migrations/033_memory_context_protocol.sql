CREATE TABLE memory_events(
    sequence INTEGER NOT NULL,
    id TEXT NOT NULL UNIQUE,
    project_id TEXT NOT NULL REFERENCES projects(id),
    record_id TEXT REFERENCES studio_records(id),
    record_revision INTEGER NOT NULL,
    event_kind TEXT NOT NULL,
    actor TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(project_id,idempotency_key),
    PRIMARY KEY(project_id,sequence)
);
CREATE INDEX memory_events_project ON memory_events(project_id,sequence);
CREATE INDEX memory_events_record ON memory_events(record_id,record_revision);
CREATE VIRTUAL TABLE memory_search_fts USING fts5(record_id,project_id,revision UNINDEXED,terms,tokenize='unicode61 remove_diacritics 2');
CREATE TABLE memory_derivations(
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    record_id TEXT NOT NULL REFERENCES studio_records(id),
    record_revision INTEGER NOT NULL,
    generator_version TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('queued','running','completed','superseded','failed')),
    lease_epoch INTEGER NOT NULL DEFAULT 0,
    lease_until REAL,
    artifact_blob TEXT,
    error TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE(record_id,record_revision,generator_version)
);
CREATE INDEX memory_derivations_project ON memory_derivations(project_id,state,updated_at);
CREATE TABLE memory_dependencies(
    project_id TEXT NOT NULL REFERENCES projects(id),
    record_id TEXT NOT NULL REFERENCES studio_records(id),
    record_revision INTEGER NOT NULL,
    role TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    target_version TEXT NOT NULL,
    PRIMARY KEY(record_id,record_revision,role,target_type,target_id)
);
CREATE INDEX memory_dependencies_target ON memory_dependencies(project_id,target_type,target_id);
CREATE TABLE context_bundles(
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    task_id TEXT REFERENCES tasks(id),
    stage TEXT NOT NULL,
    parent_id TEXT REFERENCES context_bundles(id),
    memory_watermark INTEGER NOT NULL,
    input_hash TEXT NOT NULL,
    manifest_blob TEXT NOT NULL,
    wire_blob TEXT,
    wire_hash TEXT,
    state TEXT NOT NULL CHECK(state IN ('prepared','sent','returned','invalidated')),
    created_at TEXT NOT NULL,
    UNIQUE(task_id,stage,input_hash)
);
CREATE INDEX context_bundles_project ON context_bundles(project_id,created_at);
CREATE TABLE context_artifacts(
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    source_version TEXT NOT NULL,
    representation TEXT NOT NULL,
    generator_version TEXT NOT NULL,
    input_hash TEXT NOT NULL,
    artifact_blob TEXT NOT NULL,
    source_refs_json TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(project_id,source_kind,source_id,source_version,representation,generator_version,input_hash)
);
CREATE INDEX context_artifacts_source ON context_artifacts(project_id,source_kind,source_id,source_version);
CREATE INDEX studio_memory_entries ON studio_records(project_id,deleted_at,json_extract(data,'$.memory_kind'));
