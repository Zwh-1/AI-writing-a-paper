CREATE TABLE IF NOT EXISTS revision_markdown(
 revision_id TEXT PRIMARY KEY REFERENCES revisions(id) ON DELETE CASCADE, syntax TEXT NOT NULL, source TEXT NOT NULL,
 structure_hash TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS section_approval_events(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), section_id TEXT NOT NULL REFERENCES sections(id),
 revision_id TEXT NOT NULL REFERENCES revisions(id), action TEXT NOT NULL CHECK(action IN ('submit','approve','revoke')),
 previous_id TEXT, actor TEXT NOT NULL, note TEXT NOT NULL, context_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS section_decisions ON section_approval_events(section_id,action);
CREATE TABLE IF NOT EXISTS manuscript_revisions(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), manifest TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS export_snapshots(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), manuscript_id TEXT NOT NULL REFERENCES manuscript_revisions(id),
 options TEXT NOT NULL, payload BLOB NOT NULL, payload_hash TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS export_attempts(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), snapshot_id TEXT NOT NULL REFERENCES export_snapshots(id),
 task_id TEXT, attempt INTEGER NOT NULL, status TEXT NOT NULL, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS export_attempt_project ON export_attempts(project_id,created_at);
CREATE TABLE IF NOT EXISTS export_quality_reports(
 id TEXT PRIMARY KEY, export_id TEXT NOT NULL REFERENCES exports(id) ON DELETE CASCADE, kind TEXT NOT NULL,
 page INTEGER, decision TEXT NOT NULL, details TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS export_reviews ON export_quality_reports(export_id,kind,page);
