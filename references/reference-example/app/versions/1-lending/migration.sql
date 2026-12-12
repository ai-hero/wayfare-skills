-- version 1: members, tools and loans.

-- entity: member@1
-- aggregate: member (root). Sign-in belongs to the identity provider; only its
-- subject is stored.
CREATE TABLE member (
  member_id    TEXT PRIMARY KEY,
  subject      TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL,
  joined_on    TEXT NOT NULL CHECK (joined_on = date(joined_on))
);

-- entity: tool@1
-- aggregate: tool (root).
CREATE TABLE tool (
  tool_id  TEXT PRIMARY KEY,
  name     TEXT NOT NULL,
  category TEXT NOT NULL CHECK (category IN ('power', 'hand', 'garden', 'ladder')),
  status   TEXT NOT NULL CHECK (status IN ('available', 'reserved', 'on-loan', 'returned', 'in-repair', 'retired'))
);

-- entity: loan@1
-- aggregate: loan (root). It holds tool_id and member_id as references, never a
-- copy of either.
CREATE TABLE loan (
  loan_id        TEXT PRIMARY KEY,
  tool_id        TEXT NOT NULL REFERENCES tool (tool_id),
  member_id      TEXT NOT NULL REFERENCES member (member_id),
  handed_over_on TEXT NOT NULL CHECK (handed_over_on = date(handed_over_on)),
  returned_on    TEXT CHECK (returned_on IS NULL OR returned_on = date(returned_on))
);

-- At most one open loan per tool.
CREATE UNIQUE INDEX loan_open_per_tool ON loan (tool_id) WHERE returned_on IS NULL;
