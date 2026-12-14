-- Evidence closure metadata. Existing project_fact_cards packets remain backward compatible.
CREATE TABLE project_fact_card_registry(
    card_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id),
    snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
    question_hash TEXT NOT NULL,
    card_kind TEXT NOT NULL CHECK(card_kind IN ('fact','flow')),
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','accepted','needs_revision','rejected')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(project_id,snapshot_id,question_hash)
);
CREATE INDEX project_fact_card_registry_project ON project_fact_card_registry(project_id,snapshot_id,card_kind,updated_at DESC);

CREATE TABLE project_runtime_evidence(
    evidence_id TEXT PRIMARY KEY REFERENCES evidence_items(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    snapshot_id TEXT REFERENCES repository_snapshots(id),
    run_id TEXT NOT NULL,
    command_or_operation TEXT NOT NULL,
    environment_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT,
    finished_at TEXT,
    result_status TEXT NOT NULL CHECK(result_status IN ('succeeded','failed','incomplete','outcome_unknown')),
    result_json TEXT NOT NULL DEFAULT '{}',
    artifact_refs_json TEXT NOT NULL DEFAULT '[]',
    executor TEXT NOT NULL DEFAULT '',
    verification_status TEXT NOT NULL DEFAULT 'observed' CHECK(verification_status IN ('observed','declared','unverified')),
    created_at TEXT NOT NULL,
    UNIQUE(project_id,run_id)
);
CREATE INDEX project_runtime_evidence_project ON project_runtime_evidence(project_id,created_at DESC);
CREATE INDEX project_runtime_evidence_snapshot ON project_runtime_evidence(snapshot_id,created_at DESC);

CREATE TABLE project_fact_card_reviews(
    card_id TEXT PRIMARY KEY REFERENCES project_fact_card_registry(card_id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    status TEXT NOT NULL CHECK(status IN ('open','accepted','needs_revision','rejected')),
    note TEXT NOT NULL DEFAULT '',
    reviewer TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL,
    UNIQUE(project_id,card_id)
);

CREATE TABLE project_claim_reviews(
    claim_version_id TEXT PRIMARY KEY REFERENCES claim_versions(id),
    project_id TEXT NOT NULL REFERENCES projects(id),
    status TEXT NOT NULL CHECK(status IN ('unreviewed','supported','partial','blocked','rejected')),
    note TEXT NOT NULL DEFAULT '',
    reviewer TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL,
    UNIQUE(project_id,claim_version_id)
);

CREATE TABLE project_claim_evidence_status(
    project_id TEXT NOT NULL REFERENCES projects(id),
    claim_version_id TEXT NOT NULL REFERENCES claim_versions(id),
    evidence_id TEXT NOT NULL REFERENCES evidence_items(id),
    status TEXT NOT NULL CHECK(status IN ('unreviewed','supported','partial','blocked','rejected')),
    note TEXT NOT NULL DEFAULT '',
    reviewer TEXT NOT NULL DEFAULT '',
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY(claim_version_id,evidence_id)
);
CREATE INDEX project_claim_evidence_status_project ON project_claim_evidence_status(project_id,claim_version_id,status);

