-- Operational capacity leases share the database with request and work-unit receipts.
CREATE TABLE runtime_resource_leases(
 lease_id TEXT NOT NULL,
 resource_key TEXT NOT NULL,
 task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
 task_epoch INTEGER NOT NULL DEFAULT 0,
 unit_id TEXT REFERENCES work_units(id) ON DELETE SET NULL,
 attempt_id TEXT REFERENCES provider_attempts(id) ON DELETE SET NULL,
 state TEXT NOT NULL DEFAULT 'active',
 expires_at REAL NOT NULL,
 created_at REAL NOT NULL,
 updated_at REAL NOT NULL,
 PRIMARY KEY(lease_id,resource_key)
);
CREATE INDEX runtime_resource_active ON runtime_resource_leases(resource_key,state,expires_at);
CREATE INDEX runtime_resource_task ON runtime_resource_leases(task_id,state);
CREATE TABLE runtime_rate_events(
 id TEXT PRIMARY KEY,
 resource_key TEXT NOT NULL,
 tokens INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL
);
CREATE INDEX runtime_rate_window ON runtime_rate_events(resource_key,created_at);
CREATE TABLE runtime_resource_metrics(
 resource_key TEXT PRIMARY KEY,
 completed INTEGER NOT NULL DEFAULT 0,
 failed INTEGER NOT NULL DEFAULT 0,
 latency_ms REAL NOT NULL DEFAULT 0,
 blocked_until REAL NOT NULL DEFAULT 0,
 updated_at REAL NOT NULL
);
