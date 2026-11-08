-- Design draft only. Not registered or applied to any workbench database.
-- Candidate: logical schema 24, after current physical migration file 027.
CREATE TABLE deepagent_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    task_id TEXT NOT NULL REFERENCES tasks(id),
    writing_session_id TEXT REFERENCES writing_sessions(id),
    writing_step_id TEXT REFERENCES writing_steps(id),
    section_id TEXT REFERENCES sections(id),
    conversation_id TEXT,
    mode TEXT NOT NULL CHECK (mode IN (
        'chapter_research','evidence_repair','paper_research',
        'assistant_research','cross_chapter_review')),
    episode_key TEXT NOT NULL,
    input_hash TEXT NOT NULL CHECK (length(input_hash)=64),
    policy_blob TEXT NOT NULL CHECK (length(policy_blob)=64),
    engine_fingerprint TEXT NOT NULL CHECK (length(engine_fingerprint)=64),
    source_manifest_blob TEXT NOT NULL CHECK (length(source_manifest_blob)=64),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN (
        'queued','running','paused','completed','limited','budget_blocked',
        'awaiting_input','outcome_unknown','stale','cancelled','failed')),
    lease_epoch INTEGER NOT NULL DEFAULT 0 CHECK (lease_epoch>=0),
    checkpoint_blob TEXT CHECK (checkpoint_blob IS NULL OR length(checkpoint_blob)=64),
    checkpoint_id TEXT,
    checkpoint_sequence INTEGER NOT NULL DEFAULT 0 CHECK (checkpoint_sequence>=0),
    resume_segment INTEGER NOT NULL DEFAULT 0 CHECK (resume_segment>=0),
    result_blob TEXT CHECK (result_blob IS NULL OR length(result_blob)=64),
    pause_reason TEXT,
    error_json TEXT CHECK (error_json IS NULL OR json_valid(error_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (id,project_id),
    UNIQUE (project_id,task_id,episode_key)
);
CREATE INDEX deepagent_runs_task ON deepagent_runs(task_id,status);
CREATE INDEX deepagent_runs_project ON deepagent_runs(project_id,updated_at);

CREATE TABLE deepagent_executions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    run_id TEXT NOT NULL,
    parent_execution_id TEXT,
    execution_path TEXT NOT NULL,
    role TEXT NOT NULL,
    delegation_call_id TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (id,run_id,project_id),
    UNIQUE (run_id,execution_path),
    FOREIGN KEY (run_id,project_id) REFERENCES deepagent_runs(id,project_id),
    FOREIGN KEY (parent_execution_id,run_id,project_id)
        REFERENCES deepagent_executions(id,run_id,project_id)
);

CREATE TABLE deepagent_operations (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    run_id TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    logical_key TEXT NOT NULL CHECK (length(logical_key)=64),
    resume_segment INTEGER NOT NULL CHECK (resume_segment>=0),
    operation_index INTEGER NOT NULL CHECK (operation_index>=0),
    kind TEXT NOT NULL CHECK (kind IN ('model','business_tool','harness_tool')),
    purpose TEXT NOT NULL,
    request_hash TEXT NOT NULL CHECK (length(request_hash)=64),
    state TEXT NOT NULL CHECK (state IN (
        'prepared','running','sending','completed','recoverable_error',
        'awaiting_input','outcome_unknown','rejected','failed_before_send','failed')),
    generation_run_id TEXT REFERENCES generation_runs(id),
    mcp_call_id TEXT REFERENCES mcp_calls(id),
    tool_observation_id TEXT REFERENCES tool_observations(id),
    result_blob TEXT CHECK (result_blob IS NULL OR length(result_blob)=64),
    source_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_refs_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (run_id,logical_key),
    FOREIGN KEY (run_id,project_id) REFERENCES deepagent_runs(id,project_id),
    FOREIGN KEY (execution_id,run_id,project_id)
        REFERENCES deepagent_executions(id,run_id,project_id)
);
CREATE INDEX deepagent_operations_state ON deepagent_operations(run_id,state);

CREATE TABLE deepagent_artifacts (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    run_id TEXT NOT NULL,
    execution_id TEXT NOT NULL,
    path TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision>=1),
    content_blob TEXT NOT NULL CHECK (length(content_blob)=64),
    content_hash TEXT NOT NULL CHECK (length(content_hash)=64),
    classification TEXT NOT NULL CHECK (classification IN (
        'research_plan','derived_analysis','gap_report','research_report','navigation')),
    source_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_refs_json)),
    created_at TEXT NOT NULL,
    UNIQUE (run_id,path,revision),
    FOREIGN KEY (run_id,project_id) REFERENCES deepagent_runs(id,project_id),
    FOREIGN KEY (execution_id,run_id,project_id)
        REFERENCES deepagent_executions(id,run_id,project_id)
);
