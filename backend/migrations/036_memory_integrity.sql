CREATE TABLE memory_episode_snapshots(
 project_id TEXT NOT NULL REFERENCES projects(id), episode_id TEXT NOT NULL REFERENCES studio_records(id),
 episode_revision INTEGER NOT NULL, task_id TEXT NOT NULL REFERENCES tasks(id), attempt INTEGER NOT NULL,
 fingerprint TEXT NOT NULL, snapshot_blob TEXT NOT NULL, source_refs_json TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(episode_id,episode_revision));
CREATE INDEX memory_episode_snapshots_task ON memory_episode_snapshots(project_id,task_id,attempt);
CREATE TABLE memory_metadata(
 project_id TEXT NOT NULL REFERENCES projects(id), record_id TEXT PRIMARY KEY REFERENCES studio_records(id),
 topic TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL);
CREATE TABLE memory_export_manifests(
 project_id TEXT NOT NULL REFERENCES projects(id), record_id TEXT NOT NULL, record_revision INTEGER NOT NULL,
 representation TEXT NOT NULL, generator_version TEXT NOT NULL, manifest_blob TEXT NOT NULL,
 PRIMARY KEY(project_id,record_id,representation));
ALTER TABLE memory_derivations ADD COLUMN detail_json TEXT NOT NULL DEFAULT '{}';
CREATE INDEX studio_memory_page ON studio_records(project_id,updated_at DESC,id) WHERE kind='note' AND deleted_at IS NULL AND json_extract(data,'$.memory_kind') IS NOT NULL;
CREATE INDEX studio_memory_identity ON studio_records(project_id,json_extract(data,'$.memory_kind'),json_extract(data,'$.subject'),json_extract(data,'$.scope.kind'),json_extract(data,'$.scope.id')) WHERE kind='note' AND deleted_at IS NULL;
CREATE INDEX studio_memory_non_episode ON studio_records(project_id,updated_at DESC,id) WHERE kind='note' AND deleted_at IS NULL AND json_extract(data,'$.memory_kind') IS NOT NULL AND json_extract(data,'$.memory_kind')!='episode';
