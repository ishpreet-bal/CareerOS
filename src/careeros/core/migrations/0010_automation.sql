-- ADR 0010: automation the user turned on - answer bank, browser application attempts,
-- emails sent from the user's mailbox. All PERSONAL (storage.classification).

CREATE TABLE answer_bank (
  id            INTEGER PRIMARY KEY,
  question_key  TEXT NOT NULL,             -- normalized question text
  question      TEXT NOT NULL,             -- as first seen
  answer        TEXT,                      -- NULL while waiting for the user
  scope         TEXT NOT NULL DEFAULT '*', -- '*' or 'company:<id>'
  source        TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user','profile','pending')),
  options       TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(options)),
  seen_count    INTEGER NOT NULL DEFAULT 1,
  first_job_id  INTEGER REFERENCES jobs(id),
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  UNIQUE (question_key, scope)
);

CREATE TABLE apply_attempts (
  id               INTEGER PRIMARY KEY,
  application_id   INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  mode             TEXT NOT NULL CHECK (mode IN ('check','fill','submit')),
  result           TEXT NOT NULL CHECK (result IN
                     ('submitted','filled','blocked','needs_you','failed','unconfirmed')),
  reasons          TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(reasons)),
  fields           TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(fields)),
  url              TEXT,
  screenshot_path  TEXT,
  started_at       TEXT NOT NULL,
  finished_at      TEXT
);
CREATE INDEX idx_apply_attempts_app ON apply_attempts(application_id);

CREATE TABLE email_log (
  id            INTEGER PRIMARY KEY,
  outreach_id   INTEGER NOT NULL REFERENCES outreach(id) ON DELETE CASCADE,
  to_address    TEXT NOT NULL,
  message_id    TEXT NOT NULL,
  result        TEXT NOT NULL CHECK (result IN ('sent','failed')),
  error         TEXT,
  sent_at       TEXT NOT NULL
);

ALTER TABLE contacts ADD COLUMN connection TEXT;   -- how the user knows them (alumni etc.)
ALTER TABLE outreach ADD COLUMN message_id TEXT;   -- RFC 5322 Message-ID when CareerOS sent it
