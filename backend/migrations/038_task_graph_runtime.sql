-- Unified task graph, execution/acceptance states, and durable work-unit outputs.
ALTER TABLE tasks ADD COLUMN parent_task_id TEXT;
ALTER TABLE tasks ADD COLUMN root_task_id TEXT;
ALTER TABLE tasks ADD COLUMN task_relation TEXT NOT NULL DEFAULT 'root';
ALTER TABLE tasks ADD COLUMN required INTEGER NOT NULL DEFAULT 1;
ALTER TABLE tasks ADD COLUMN join_policy TEXT NOT NULL DEFAULT 'all_required';
ALTER TABLE tasks ADD COLUMN execution_state TEXT NOT NULL DEFAULT 'queued';
ALTER TABLE tasks ADD COLUMN acceptance_state TEXT NOT NULL DEFAULT 'not_required';
ALTER TABLE tasks ADD COLUMN spec_id TEXT;
CREATE INDEX idx_tasks_parent ON tasks(parent_task_id,status);
CREATE INDEX idx_tasks_root ON tasks(root_task_id,status);
CREATE TABLE task_specs(
 id TEXT PRIMARY KEY,
 project_id TEXT REFERENCES projects(id),
 root_task_id TEXT NOT NULL REFERENCES tasks(id),
 schema_version TEXT NOT NULL,
 compiler_version TEXT NOT NULL,
 input_hash TEXT NOT NULL,
 spec_json TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'active',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX task_specs_root_input ON task_specs(root_task_id,input_hash);
CREATE TABLE work_units(
 id TEXT PRIMARY KEY,
 spec_id TEXT NOT NULL REFERENCES task_specs(id),
 parent_unit_id TEXT REFERENCES work_units(id),
 unit_key TEXT NOT NULL,
 kind TEXT NOT NULL,
 required INTEGER NOT NULL DEFAULT 1,
 status TEXT NOT NULL DEFAULT 'planned',
 execution_state TEXT NOT NULL DEFAULT 'planned',
 acceptance_state TEXT NOT NULL DEFAULT 'not_required',
 input_hash TEXT NOT NULL,
 contract_json TEXT NOT NULL DEFAULT '{}',
 acceptance_json TEXT NOT NULL DEFAULT '{}',
 budget_json TEXT NOT NULL DEFAULT '{}',
 gap_json TEXT NOT NULL DEFAULT '[]',
 output_ref TEXT,
 lease_epoch INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE(spec_id,unit_key,input_hash)
);
CREATE INDEX work_units_ready ON work_units(spec_id,status,required);
CREATE TABLE work_edges(
 id TEXT PRIMARY KEY,
 spec_id TEXT NOT NULL REFERENCES task_specs(id),
 producer_id TEXT NOT NULL REFERENCES work_units(id),
 consumer_id TEXT NOT NULL REFERENCES work_units(id),
 relation TEXT NOT NULL,
 consumed_fields_json TEXT NOT NULL DEFAULT '[]',
 required INTEGER NOT NULL DEFAULT 1,
 join_policy TEXT NOT NULL DEFAULT 'all_required',
 created_at TEXT NOT NULL,
 UNIQUE(spec_id,producer_id,consumer_id,relation)
);
CREATE TABLE work_attempts(
 id TEXT PRIMARY KEY,
 unit_id TEXT NOT NULL REFERENCES work_units(id),
 attempt_no INTEGER NOT NULL,
 request_hash TEXT NOT NULL,
 argument_hash TEXT,
 execution_state TEXT NOT NULL DEFAULT 'prepared',
 remote_id TEXT,
 reserved_cost REAL NOT NULL DEFAULT 0,
 actual_cost REAL,
 error_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE(unit_id,attempt_no)
);
CREATE TABLE unit_outputs(
 id TEXT PRIMARY KEY,
 unit_id TEXT NOT NULL REFERENCES work_units(id),
 attempt_id TEXT REFERENCES work_attempts(id),
 field_name TEXT NOT NULL,
 value_ref TEXT NOT NULL,
 evidence_class TEXT NOT NULL DEFAULT 'derived',
 freshness TEXT NOT NULL DEFAULT 'current',
 ready_for_json TEXT NOT NULL DEFAULT '[]',
 provenance_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL,
 UNIQUE(unit_id,field_name,value_ref)
);
CREATE TABLE obligation_status(
 id TEXT PRIMARY KEY,
 spec_id TEXT NOT NULL REFERENCES task_specs(id),
 obligation_id TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'pending',
 evidence_ids_json TEXT NOT NULL DEFAULT '[]',
 blocking_gaps_json TEXT NOT NULL DEFAULT '[]',
 checker_version TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE(spec_id,obligation_id)
);
CREATE TABLE task_relations(
 id TEXT PRIMARY KEY,
 project_id TEXT REFERENCES projects(id),
 parent_task_id TEXT NOT NULL REFERENCES tasks(id),
 child_task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
 root_task_id TEXT NOT NULL REFERENCES tasks(id),
 relation TEXT NOT NULL,
 required INTEGER NOT NULL DEFAULT 1,
 join_policy TEXT NOT NULL DEFAULT 'all_required',
 cancel_policy TEXT NOT NULL DEFAULT 'inherit',
 budget_scope_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL
);
CREATE INDEX task_relations_parent ON task_relations(parent_task_id,required);
CREATE INDEX task_relations_root ON task_relations(root_task_id);
