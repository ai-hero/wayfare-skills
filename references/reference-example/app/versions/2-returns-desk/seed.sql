-- Instances for version 2: the drill returned four days ago still waits for its
-- check (the constraint the stream names), the open loans gain due dates, and
-- one checked return shows a recorded condition.
UPDATE loan SET due_on = date(handed_over_on, '+7 days') WHERE returned_on IS NULL;

INSERT INTO tool (tool_id, name, category, status, last_checked_on) VALUES
  ('T-501', 'circular saw', 'power', 'available', date('now', '-1 days'));
INSERT INTO loan (loan_id, tool_id, member_id, handed_over_on, due_on, returned_on, condition_on_return) VALUES
  ('l-5', 'T-501', 'm-1', date('now', '-9 days'), date('now', '-2 days'), date('now', '-1 days'), 'worn');
