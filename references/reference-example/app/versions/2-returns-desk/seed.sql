-- Instances for version 2: the drill returned four days ago still waits for its
-- check (the constraint the stream names), a loan opened in v2 carries its due
-- date while the v1 loans keep none, and one checked return shows a recorded
-- condition.
INSERT INTO tool (tool_id, name, category, status, last_checked_on) VALUES
  ('T-501', 'circular saw', 'power',  'available', date('now', '-1 days')),
  ('T-601', 'pole pruner',  'garden', 'on-loan',   NULL);
INSERT INTO loan (loan_id, tool_id, member_id, handed_over_on, due_on, returned_on, condition_on_return) VALUES
  ('l-5', 'T-501', 'm-1', date('now', '-9 days'), date('now', '-2 days'), date('now', '-1 days'), 'worn'),
  ('l-6', 'T-601', 'm-1', date('now', '-1 days'), date('now', '+6 days'), NULL, NULL);
