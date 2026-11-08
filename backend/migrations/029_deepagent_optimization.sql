ALTER TABLE deepagent_runs ADD COLUMN active_seconds REAL NOT NULL DEFAULT 0 CHECK(active_seconds>=0);
ALTER TABLE deepagent_runs ADD COLUMN active_started_at REAL;
ALTER TABLE deepagent_runs ADD COLUMN question_manifest_blob TEXT;
ALTER TABLE deepagent_runs ADD COLUMN partial_blob TEXT;
ALTER TABLE deepagent_runs ADD COLUMN metrics_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(metrics_json));
CREATE INDEX deepagent_completed_tools ON deepagent_operations(run_id,kind,state);
