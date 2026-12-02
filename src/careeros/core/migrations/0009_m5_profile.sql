-- M5: profile import. A stable, user-chosen key per fact lets re-imports update facts in
-- place (ids stay citable) and lets skills cite facts by key.
ALTER TABLE profile_facts ADD COLUMN fact_key TEXT;
CREATE UNIQUE INDEX idx_profile_facts_key ON profile_facts(fact_key) WHERE fact_key IS NOT NULL;

-- Which import produced the current profile (file name and content hash; never content).
CREATE TABLE profile_imports (
  id          INTEGER PRIMARY KEY,
  source_name TEXT NOT NULL,
  source_hash TEXT NOT NULL,
  facts_added INTEGER NOT NULL,
  facts_updated INTEGER NOT NULL,
  facts_retired INTEGER NOT NULL,
  imported_at TEXT NOT NULL
);
