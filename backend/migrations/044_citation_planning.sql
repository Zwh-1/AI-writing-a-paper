CREATE TABLE citation_plan_revisions(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), parent_id TEXT REFERENCES citation_plan_revisions(id),
 snapshot TEXT NOT NULL, reviewer TEXT NOT NULL, created_at TEXT NOT NULL, request_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 UNIQUE(project_id,request_key)
);
CREATE TABLE citation_plan_heads(project_id TEXT PRIMARY KEY REFERENCES projects(id), revision_id TEXT REFERENCES citation_plan_revisions(id), generation INTEGER NOT NULL DEFAULT 0, paused INTEGER NOT NULL DEFAULT 0);
CREATE TABLE reading_card_revisions(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),reference_id TEXT NOT NULL REFERENCES bibliography(id), content TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE INDEX citation_cards_ref ON reading_card_revisions(project_id,reference_id,created_at);
CREATE TABLE citation_claims(project_id TEXT NOT NULL REFERENCES projects(id),id TEXT NOT NULL,section_id TEXT NOT NULL,content TEXT NOT NULL,PRIMARY KEY(project_id,id));
CREATE INDEX citation_claim_section ON citation_claims(project_id,section_id);
CREATE TABLE citation_assignments(project_id TEXT NOT NULL,id TEXT NOT NULL,claim_id TEXT NOT NULL,reference_id TEXT NOT NULL REFERENCES bibliography(id),content TEXT NOT NULL,PRIMARY KEY(project_id,id),FOREIGN KEY(project_id,claim_id) REFERENCES citation_claims(project_id,id));
CREATE INDEX citation_assignment_ref ON citation_assignments(project_id,reference_id);
CREATE TABLE citation_assignment_ranges(project_id TEXT NOT NULL,assignment_id TEXT NOT NULL,origin_id TEXT NOT NULL,scope TEXT NOT NULL,FOREIGN KEY(project_id,assignment_id) REFERENCES citation_assignments(project_id,id));
CREATE INDEX citation_ranges_origin ON citation_assignment_ranges(project_id,origin_id);
CREATE TABLE citation_occurrence_links(citation_id TEXT NOT NULL REFERENCES citations(id),plan_id TEXT NOT NULL REFERENCES citation_plan_revisions(id),assignment_id TEXT NOT NULL,content TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(citation_id,plan_id,assignment_id));
CREATE INDEX citation_occurrence_plan ON citation_occurrence_links(plan_id,assignment_id);
CREATE INDEX citation_occurrence_node ON citations(revision_id,node_id);
CREATE TABLE citation_review_events(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),target TEXT NOT NULL,content TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE INDEX citation_review_target ON citation_review_events(project_id,target,created_at);
