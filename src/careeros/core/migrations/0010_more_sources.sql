-- More job sources: aggregated internship lists (SimplifyJobs) and Hacker News "Who is
-- hiring" threads. SQLite cannot alter a CHECK constraint, so the table is rebuilt.
-- Foreign-key checks are deferred to COMMIT. SQLite's deferred check is a counter that
-- only goes back down when parent rows are inserted after their children were orphaned,
-- so the rows are copied aside, the table is dropped and recreated under its own name,
-- and then the rows (same ids) are inserted back.
PRAGMA defer_foreign_keys = ON;

CREATE TEMP TABLE job_sources_copy AS SELECT * FROM job_sources;

DROP TABLE job_sources;

CREATE TABLE job_sources (
  id                 INTEGER PRIMARY KEY,
  kind               TEXT NOT NULL CHECK (kind IN
                       ('greenhouse','lever','ashby','rss','manual','url','simplify','hn')),
  config             TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(config)),
  enabled            INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
  rate_limit_per_min INTEGER NOT NULL DEFAULT 10,
  last_polled_at     TEXT,
  last_status        TEXT
);

INSERT INTO job_sources (id, kind, config, enabled, rate_limit_per_min, last_polled_at,
  last_status)
  SELECT id, kind, config, enabled, rate_limit_per_min, last_polled_at, last_status
  FROM job_sources_copy;

DROP TABLE job_sources_copy;
