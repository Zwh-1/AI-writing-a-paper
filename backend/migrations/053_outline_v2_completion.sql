ALTER TABLE outline_revisions ADD COLUMN actor_id TEXT NOT NULL DEFAULT 'author';
ALTER TABLE outline_revisions ADD COLUMN based_project_counter INTEGER;
ALTER TABLE outline_revisions ADD COLUMN basis_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE outline_migrations ADD COLUMN task_targets_json TEXT NOT NULL DEFAULT '{}';
