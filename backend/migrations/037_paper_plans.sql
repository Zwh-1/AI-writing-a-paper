CREATE TABLE paper_plan_revisions(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), parent_id TEXT REFERENCES paper_plan_revisions(id),
 protocol TEXT NOT NULL, mode TEXT NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL,
 basis TEXT NOT NULL, adopted_output TEXT NOT NULL DEFAULT '{}', lineage TEXT NOT NULL DEFAULT '{}',
 state TEXT NOT NULL DEFAULT 'candidate', validation TEXT NOT NULL DEFAULT '{}', task_id TEXT,
 created_at TEXT NOT NULL, accepted_at TEXT
);
CREATE INDEX idx_paper_plans_project ON paper_plan_revisions(project_id,created_at);
CREATE TABLE paper_plan_heads(project_id TEXT PRIMARY KEY REFERENCES projects(id), revision_id TEXT NOT NULL REFERENCES paper_plan_revisions(id), generation INTEGER NOT NULL DEFAULT 1);
CREATE TABLE paper_plan_receipts(project_id TEXT NOT NULL REFERENCES projects(id), operation TEXT NOT NULL, key TEXT NOT NULL, request_hash TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(project_id,operation,key));
CREATE TABLE paper_plan_execution(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), plan_revision TEXT NOT NULL REFERENCES paper_plan_revisions(id),
 task_id TEXT, section_id TEXT NOT NULL REFERENCES sections(id), semantic_hash TEXT NOT NULL, document_hash TEXT NOT NULL,
 document TEXT NOT NULL, manifest TEXT NOT NULL, coverage TEXT NOT NULL DEFAULT '{}', state TEXT NOT NULL DEFAULT 'drafted', created_at TEXT NOT NULL
);
CREATE INDEX idx_plan_execution_scope ON paper_plan_execution(project_id,plan_revision,section_id,created_at);
CREATE TABLE paper_plan_preparation(
 project_id TEXT NOT NULL REFERENCES projects(id), plan_revision TEXT NOT NULL REFERENCES paper_plan_revisions(id), preparation_id TEXT NOT NULL,
 state TEXT NOT NULL, result TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL, PRIMARY KEY(plan_revision,preparation_id)
);
CREATE TABLE paper_plan_events(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),plan_revision TEXT NOT NULL REFERENCES paper_plan_revisions(id),kind TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL);

-- Existing resumable tasks retain their frozen legacy protocol; new writes require a plan.
INSERT OR IGNORE INTO settings(key,value) SELECT 'paper_plan_required:'||id,'true' FROM projects;

CREATE INDEX idx_paper_plan_events_revision ON paper_plan_events(plan_revision,kind,created_at);
