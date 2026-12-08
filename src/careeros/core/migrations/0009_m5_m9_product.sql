-- M5-M9: contacts the user enters, outreach drafts, manual AI bridge exchanges.
-- All three are PERSONAL (storage.classification). CareerOS never sends anything:
-- 'sent' is recorded only when the user says they sent a message themselves.

CREATE TABLE contacts (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL,
  role         TEXT,
  company_id   INTEGER REFERENCES companies(id),
  email        TEXT,
  profile_url  TEXT,                       -- recorded as given by the user; never fetched
  source       TEXT,                       -- where the user found this contact
  notes        TEXT,
  created_at   TEXT NOT NULL
);

CREATE TABLE outreach (
  id               INTEGER PRIMARY KEY,
  application_id   INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
  contact_id       INTEGER REFERENCES contacts(id),
  kind             TEXT NOT NULL CHECK (kind IN
                     ('recruiter','hiring_manager','alumni','referral','follow_up')),
  status           TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
                     ('draft','sent','replied','no_reply','closed')),
  subject          TEXT NOT NULL,
  body             TEXT NOT NULL,
  document_id      INTEGER REFERENCES documents(id),
  checks           TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(checks)),
  parent_id        INTEGER REFERENCES outreach(id),
  sent_at          TEXT,
  follow_up_due    TEXT,
  created_at       TEXT NOT NULL,
  updated_at       TEXT NOT NULL,
  CHECK (status = 'draft' OR sent_at IS NOT NULL)
);
CREATE INDEX idx_outreach_app ON outreach(application_id);

CREATE TABLE bridge_exchanges (
  id             INTEGER PRIMARY KEY,
  purpose        TEXT NOT NULL,              -- e.g. cover_letter, outreach, research
  application_id INTEGER REFERENCES applications(id) ON DELETE CASCADE,
  target_ref     TEXT,                       -- what an accepted reply replaces
  prompt_path    TEXT NOT NULL,
  prompt_sha     TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'exported' CHECK (status IN
                   ('exported','accepted','rejected')),
  reply_sha      TEXT,
  issues         TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(issues)),
  document_id    INTEGER REFERENCES documents(id),
  created_at     TEXT NOT NULL,
  imported_at    TEXT
);
