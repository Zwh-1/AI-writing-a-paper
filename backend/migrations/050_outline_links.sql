ALTER TABLE paper_plan_revisions ADD COLUMN outline_revision_id TEXT REFERENCES outline_revisions(id);
ALTER TABLE paper_plan_revisions ADD COLUMN requirement_snapshot_id TEXT REFERENCES requirement_snapshots(id);
ALTER TABLE outline_heads ADD COLUMN projected_revision_id TEXT REFERENCES outline_revisions(id);
ALTER TABLE writing_execution_snapshots ADD COLUMN frozen_json TEXT NOT NULL DEFAULT '{}';
CREATE UNIQUE INDEX outline_execution_task ON writing_execution_snapshots(task_id);
CREATE TABLE outline_imports(id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), payload TEXT NOT NULL, created_at TEXT NOT NULL, applied_revision_id TEXT REFERENCES outline_revisions(id));
CREATE TABLE outline_review_items(project_id TEXT NOT NULL REFERENCES projects(id), revision_id TEXT NOT NULL REFERENCES outline_revisions(id), section_id TEXT NOT NULL, kind TEXT NOT NULL, object_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', PRIMARY KEY(revision_id,section_id,kind,object_id));

