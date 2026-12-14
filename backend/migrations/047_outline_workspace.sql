CREATE TABLE requirement_snapshots(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), content_json TEXT NOT NULL,
 content_hash TEXT NOT NULL, source_manifest_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL,
 UNIQUE(project_id,content_hash)
);
CREATE TABLE outline_revisions(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), parent_id TEXT REFERENCES outline_revisions(id),
 requirement_snapshot_id TEXT NOT NULL REFERENCES requirement_snapshots(id), source_kind TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('draft','checked','confirmed','projecting','projected','superseded','rejected','conflicted')),
 content_json TEXT NOT NULL, content_hash TEXT NOT NULL, check_json TEXT NOT NULL DEFAULT '{}',
 impact_json TEXT NOT NULL DEFAULT '{}', author_note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
 confirmed_at TEXT, projected_at TEXT
);
CREATE TABLE outline_heads(
 project_id TEXT PRIMARY KEY REFERENCES projects(id), draft_revision_id TEXT REFERENCES outline_revisions(id),
 confirmed_revision_id TEXT REFERENCES outline_revisions(id), generation INTEGER NOT NULL DEFAULT 0,
 draft_generation INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
);
CREATE TABLE outline_locks(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), outline_revision_id TEXT NOT NULL REFERENCES outline_revisions(id),
 node_id TEXT NOT NULL, field TEXT NOT NULL, locked_value_json TEXT NOT NULL, locked_by TEXT NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(outline_revision_id,node_id,field)
);
CREATE TABLE writing_execution_snapshots(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), task_id TEXT NOT NULL REFERENCES tasks(id),
 outline_revision_id TEXT NOT NULL REFERENCES outline_revisions(id), plan_revision_id TEXT NOT NULL REFERENCES paper_plan_revisions(id),
 requirement_snapshot_id TEXT NOT NULL REFERENCES requirement_snapshots(id), project_outline_counter INTEGER NOT NULL,
 section_revisions_json TEXT NOT NULL, source_versions_json TEXT NOT NULL DEFAULT '{}', input_hash TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('frozen','running','completed','cancelled','invalid')), created_at TEXT NOT NULL, completed_at TEXT
);
CREATE TABLE outline_migrations(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), base_outline_revision_id TEXT NOT NULL REFERENCES outline_revisions(id),
 target_outline_revision_id TEXT NOT NULL REFERENCES outline_revisions(id), state TEXT NOT NULL CHECK(state IN('preview','ready','applying','applied','rejected','conflicted')),
 mapping_json TEXT NOT NULL, preview_hash TEXT NOT NULL, created_at TEXT NOT NULL, applied_at TEXT
);
CREATE TABLE outline_migration_items(
 id TEXT PRIMARY KEY, migration_id TEXT NOT NULL REFERENCES outline_migrations(id), source_section_id TEXT, source_revision_id TEXT,
 source_node_ids_json TEXT NOT NULL DEFAULT '[]', target_node_id TEXT, target_section_id TEXT, operation TEXT NOT NULL,
 content_policy TEXT NOT NULL, selection_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'pending', reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX outline_revision_project ON outline_revisions(project_id,created_at);
CREATE INDEX outline_lock_revision ON outline_locks(outline_revision_id,node_id);
CREATE INDEX outline_migration_items_index ON outline_migration_items(migration_id,status);
