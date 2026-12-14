CREATE TABLE project_fact_card_review_events(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 card_id TEXT NOT NULL REFERENCES project_fact_card_registry(card_id),
 snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id), decision TEXT NOT NULL,
 original_packet_json TEXT NOT NULL, correction_packet_json TEXT NOT NULL DEFAULT '{}',
 reviewer TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX project_fact_card_review_events_card ON project_fact_card_review_events(project_id,card_id,created_at);
CREATE TABLE project_claim_review_events(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 claim_version_id TEXT NOT NULL REFERENCES claim_versions(id), decision TEXT NOT NULL,
 original_proposition_json TEXT NOT NULL, correction_proposition_json TEXT NOT NULL DEFAULT '{}',
 reviewer TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX project_claim_review_events_claim ON project_claim_review_events(project_id,claim_version_id,created_at);
