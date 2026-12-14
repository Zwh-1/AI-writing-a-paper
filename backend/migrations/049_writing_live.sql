-- Additive side tables. Do not rewrite frozen task payloads or old evidence.
CREATE TABLE IF NOT EXISTS task_request_signatures(
 task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 signature TEXT NOT NULL, author_signature TEXT
);
CREATE TABLE IF NOT EXISTS writing_events(
 id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 epoch INTEGER NOT NULL, run_id TEXT, attempt_id TEXT, section_id TEXT, stage TEXT,
 kind TEXT NOT NULL, seq INTEGER, payload TEXT, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_writing_task_event ON writing_events(task_id,id);
CREATE INDEX IF NOT EXISTS idx_writing_run_event ON writing_events(run_id,seq);
CREATE INDEX IF NOT EXISTS idx_writing_attempt_event ON writing_events(attempt_id,kind);
CREATE INDEX IF NOT EXISTS idx_writing_task_epoch ON writing_events(task_id,epoch,id);
