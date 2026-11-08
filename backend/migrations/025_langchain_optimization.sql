CREATE TABLE ai_context_receipts(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), task_id TEXT NOT NULL REFERENCES tasks(id),
 stage TEXT NOT NULL, kind TEXT NOT NULL, schema_version TEXT NOT NULL, scope_key TEXT NOT NULL,
 input_hash TEXT NOT NULL, result_blob TEXT NOT NULL, result_hash TEXT NOT NULL, epoch INTEGER NOT NULL,
 created_at TEXT NOT NULL, UNIQUE(project_id,task_id,stage,kind,schema_version,scope_key,input_hash)
);
CREATE INDEX ai_context_receipts_task ON ai_context_receipts(project_id,task_id,stage);
CREATE TABLE provider_attempt_details(
 attempt_id TEXT PRIMARY KEY REFERENCES provider_attempts(id), project_id TEXT NOT NULL REFERENCES projects(id),
 task_id TEXT NOT NULL REFERENCES tasks(id), prepared_blob TEXT, prepared_hash TEXT,
 measurement_receipt_id TEXT REFERENCES ai_context_receipts(id), last_transport_activity_at REAL,
 terminal_blob TEXT, terminal_hash TEXT
);
CREATE TABLE ai_task_execution(
 task_id TEXT PRIMARY KEY REFERENCES tasks(id), project_id TEXT NOT NULL REFERENCES projects(id),
 policy_blob TEXT NOT NULL, policy_hash TEXT NOT NULL, task_class TEXT NOT NULL,
 task_deadline_at REAL, next_eligible_at REAL, work_cursor_blob TEXT,
 last_semantic_progress_at REAL, claimed_epoch INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
);
CREATE INDEX ai_task_execution_ready ON ai_task_execution(task_class,next_eligible_at);
CREATE TABLE quality_experiments(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), dataset_hash TEXT NOT NULL,
 dataset_blob TEXT NOT NULL, input_guard_blob TEXT NOT NULL, treatments_blob TEXT NOT NULL, policy_blob TEXT NOT NULL,
 budget_limit REAL NOT NULL CHECK(budget_limit>=0), currency TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE quality_experiment_items(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), experiment_id TEXT NOT NULL REFERENCES quality_experiments(id),
 case_id TEXT NOT NULL, variant_id TEXT NOT NULL, repetition INTEGER NOT NULL CHECK(repetition>=0),
 task_id TEXT REFERENCES tasks(id), status TEXT NOT NULL, candidate_hash TEXT, result_ref TEXT,
 UNIQUE(experiment_id,case_id,variant_id,repetition)
);
CREATE TABLE quality_assessments(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), item_id TEXT NOT NULL REFERENCES quality_experiment_items(id),
 candidate_hash TEXT NOT NULL, reviewer TEXT NOT NULL, annotation_blob TEXT NOT NULL, annotation_hash TEXT NOT NULL,
 created_at TEXT NOT NULL, supersedes_id TEXT REFERENCES quality_assessments(id)
);
CREATE TABLE ai_trace_links(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), task_id TEXT NOT NULL REFERENCES tasks(id),
 span_id TEXT NOT NULL, parent_span_id TEXT, object_kind TEXT NOT NULL, object_id TEXT NOT NULL,
 epoch INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(project_id,task_id,span_id,object_kind,object_id)
);
CREATE INDEX ai_trace_links_task ON ai_trace_links(project_id,task_id,span_id);
