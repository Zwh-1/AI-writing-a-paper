ALTER TABLE paper_plan_revisions ADD COLUMN outline_basis_hash TEXT;
ALTER TABLE paper_plan_revisions ADD COLUMN execution_protocol TEXT;
CREATE TABLE outline_import_mappings(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),preview_id TEXT NOT NULL REFERENCES outline_imports(id),source_node_id TEXT NOT NULL,target_node_id TEXT,decision TEXT NOT NULL CHECK(decision IN('bind','ignore','new','pending')),reviewed_by TEXT,created_at TEXT NOT NULL,UNIQUE(preview_id,source_node_id));
CREATE INDEX outline_revision_state ON outline_revisions(project_id,state,created_at);
