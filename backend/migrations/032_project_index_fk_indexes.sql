-- Parent replacement must not scan every unrelated edge for each old unit.
CREATE INDEX IF NOT EXISTS idx_code_edges_snapshot_v2 ON code_edges(snapshot_id);
CREATE INDEX IF NOT EXISTS idx_code_edges_from_unit_v2 ON code_edges(from_unit_id);
CREATE INDEX IF NOT EXISTS idx_code_edges_to_unit_v2 ON code_edges(to_unit_id);
