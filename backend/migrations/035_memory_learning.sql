CREATE TABLE memory_episode_members(
 project_id TEXT NOT NULL REFERENCES projects(id), episode_id TEXT NOT NULL REFERENCES studio_records(id),
 episode_revision INTEGER NOT NULL, member_type TEXT NOT NULL, member_id TEXT NOT NULL,
 member_version TEXT NOT NULL, role TEXT NOT NULL,
 PRIMARY KEY(episode_id,episode_revision,member_type,member_id));
CREATE INDEX memory_episode_members_task ON memory_episode_members(project_id,member_type,member_id);
CREATE TABLE memory_validations(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), record_id TEXT NOT NULL REFERENCES studio_records(id),
 record_revision INTEGER NOT NULL, method TEXT NOT NULL, status TEXT NOT NULL, actor TEXT NOT NULL,
 input_hash TEXT NOT NULL, receipt_blob TEXT NOT NULL, idempotency_key TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(project_id,idempotency_key));
CREATE INDEX memory_validations_record ON memory_validations(project_id,record_id,record_revision,created_at);
CREATE TABLE memory_usage_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL REFERENCES projects(id), task_id TEXT NOT NULL REFERENCES tasks(id),
 stage TEXT NOT NULL, attempt INTEGER NOT NULL, record_id TEXT NOT NULL REFERENCES studio_records(id),
 record_revision INTEGER NOT NULL, event_kind TEXT NOT NULL, detail_json TEXT NOT NULL, input_hash TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(task_id,stage,attempt,record_id,record_revision,event_kind,input_hash));
CREATE INDEX memory_usage_record ON memory_usage_events(project_id,record_id,record_revision,id);
CREATE TABLE memory_suppressions(
 project_id TEXT NOT NULL REFERENCES projects(id), fingerprint TEXT NOT NULL, record_id TEXT, reason TEXT NOT NULL,
 created_at TEXT NOT NULL, PRIMARY KEY(project_id,fingerprint));
CREATE TABLE memory_learning_dirty(
 project_id TEXT PRIMARY KEY REFERENCES projects(id), generation INTEGER NOT NULL DEFAULT 1,
 cursor INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
CREATE INDEX studio_memory_episode ON studio_records(project_id,json_extract(data,'$.episode_key')) WHERE kind='note' AND deleted_at IS NULL;
