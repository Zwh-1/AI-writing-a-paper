CREATE TABLE mcp_task_relations(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),mentor_task_id TEXT NOT NULL UNIQUE REFERENCES mentor_tasks(id),external_id TEXT NOT NULL,due_date TEXT NOT NULL DEFAULT '',updated_at TEXT NOT NULL);
CREATE INDEX mcp_task_relation_project ON mcp_task_relations(project_id,mentor_task_id);
