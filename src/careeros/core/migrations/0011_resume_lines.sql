-- Resume quality: a tight, resume-ready line per fact (the description stays the full,
-- citable statement), and an entry name so several facts render under one heading
-- (e.g. a project with three bullets).
ALTER TABLE profile_facts ADD COLUMN resume_bullet TEXT;
ALTER TABLE profile_facts ADD COLUMN entry TEXT;
