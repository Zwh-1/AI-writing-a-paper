CREATE TABLE literature_libraries (
 project_id TEXT PRIMARY KEY REFERENCES projects(id),
 enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN(0,1)),
 paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN(0,1)),
 created_at TEXT NOT NULL
);
CREATE TABLE literature_parse_reviews (
 parse_id TEXT PRIMARY KEY REFERENCES knowledge_parses(id),
 project_id TEXT NOT NULL REFERENCES projects(id),
 file_id TEXT NOT NULL REFERENCES files(id),
 base_parse_id TEXT REFERENCES knowledge_parses(id),
 base_input_hash TEXT NOT NULL,
 reference_revision TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'candidate' CHECK(state IN('candidate','published','superseded','rejected')),
 revision INTEGER NOT NULL DEFAULT 1,
 data_json TEXT NOT NULL DEFAULT '{}',
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL
);
CREATE INDEX literature_review_project ON literature_parse_reviews(project_id,file_id,state);
CREATE TABLE literature_file_versions (
 id TEXT PRIMARY KEY,
 project_id TEXT NOT NULL REFERENCES projects(id),
 reference_id TEXT NOT NULL REFERENCES bibliography(id),
 file_id TEXT NOT NULL REFERENCES files(id),
 previous_file_id TEXT REFERENCES files(id),
 state TEXT NOT NULL DEFAULT 'candidate' CHECK(state IN('candidate','current','historical')),
 reason TEXT NOT NULL,
 reviewer TEXT NOT NULL,
 created_at TEXT NOT NULL,
 UNIQUE(reference_id,file_id)
);
CREATE UNIQUE INDEX literature_current_file ON literature_file_versions(reference_id) WHERE state='current';
CREATE TABLE literature_page_runs (
 id TEXT PRIMARY KEY,
 project_id TEXT NOT NULL REFERENCES projects(id),
 parse_id TEXT NOT NULL REFERENCES knowledge_parses(id),
 page_number INTEGER NOT NULL CHECK(page_number>0),
 configuration_hash TEXT NOT NULL,
 input_hash TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('running','complete','failed')),
 result_json TEXT NOT NULL DEFAULT '{}',
 error TEXT,
 created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL,
 UNIQUE(parse_id,page_number,configuration_hash,input_hash)
);
