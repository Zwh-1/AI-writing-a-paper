ALTER TABLE counting_rules ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE counting_rules ADD COLUMN calibration_json TEXT NOT NULL DEFAULT '{}';
