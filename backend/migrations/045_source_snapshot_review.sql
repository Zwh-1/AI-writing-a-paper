CREATE TABLE repository_snapshot_file_decisions(
 snapshot_id TEXT NOT NULL REFERENCES repository_snapshots(id),
 relative_path TEXT NOT NULL,
 decision TEXT NOT NULL CHECK(decision IN ('pending','include','exclude')),
 note TEXT NOT NULL DEFAULT '',
 decided_by TEXT NOT NULL DEFAULT '',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 PRIMARY KEY(snapshot_id,relative_path)
);
CREATE INDEX idx_snapshot_file_decisions_snapshot ON repository_snapshot_file_decisions(snapshot_id,decision,relative_path);
