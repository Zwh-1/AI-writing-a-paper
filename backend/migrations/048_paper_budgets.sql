CREATE TABLE counting_rules(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), scope TEXT NOT NULL, unit TEXT NOT NULL,
 algorithm_version TEXT NOT NULL, normalization TEXT NOT NULL, school_requirement_status TEXT NOT NULL DEFAULT 'pending',
 note TEXT NOT NULL DEFAULT '', confirmed_at TEXT, created_at TEXT NOT NULL
);
CREATE INDEX idx_counting_rules_project ON counting_rules(project_id,created_at);
CREATE TABLE paper_budgets(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), outline_revision_id INTEGER NOT NULL,
 paper_plan_revision_id TEXT, counting_rule_id TEXT NOT NULL REFERENCES counting_rules(id), total_min INTEGER NOT NULL,
 total_target INTEGER NOT NULL, total_max INTEGER NOT NULL, reserve INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'draft', confirmed_at TEXT, created_at TEXT NOT NULL, superseded_at TEXT
);
CREATE INDEX idx_paper_budgets_project ON paper_budgets(project_id,created_at);
CREATE TABLE paper_budget_sections(
 budget_revision_id TEXT NOT NULL REFERENCES paper_budgets(id) ON DELETE CASCADE, section_id TEXT NOT NULL REFERENCES sections(id),
 weight REAL NOT NULL DEFAULT 1, rationale TEXT NOT NULL DEFAULT '', min_words INTEGER NOT NULL DEFAULT 0,
 target_words INTEGER NOT NULL DEFAULT 0, max_words INTEGER NOT NULL DEFAULT 0, locked INTEGER NOT NULL DEFAULT 0,
 scope_note TEXT NOT NULL DEFAULT '', material_status TEXT NOT NULL DEFAULT 'unknown', evidence_summary TEXT NOT NULL DEFAULT '{}',
 actual_count INTEGER NOT NULL DEFAULT 0, count_revision_id TEXT NOT NULL DEFAULT '', delta INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(budget_revision_id,section_id)
);
CREATE INDEX idx_paper_budget_sections_section ON paper_budget_sections(section_id,budget_revision_id);
CREATE TABLE paper_budget_events(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), budget_revision_id TEXT NOT NULL REFERENCES paper_budgets(id),
 kind TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL
);
ALTER TABLE projects ADD COLUMN current_budget_revision_id TEXT REFERENCES paper_budgets(id);
