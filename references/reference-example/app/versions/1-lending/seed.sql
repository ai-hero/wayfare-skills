-- Instances for version 1: a free drill, a held ladder, and a member at the
-- three-loan limit, so every catalog and card state can be reached.
INSERT INTO member (member_id, subject, display_name, joined_on) VALUES
  ('m-1', 'sub-ana',  'Ana',  '2026-03-02'),
  ('m-2', 'sub-ravi', 'Ravi', '2026-04-11');

INSERT INTO tool (tool_id, name, category, status) VALUES
  ('T-101', 'cordless drill', 'power',  'available'),
  ('T-102', 'cordless drill', 'power',  'returned'),
  ('T-201', 'step ladder',    'ladder', 'reserved'),
  ('T-301', 'hedge shears',   'garden', 'on-loan'),
  ('T-302', 'spade',          'garden', 'on-loan'),
  ('T-401', 'socket set',     'hand',   'on-loan');

-- Ravi holds three open loans: the limit.
INSERT INTO loan (loan_id, tool_id, member_id, handed_over_on, returned_on) VALUES
  ('l-1', 'T-301', 'm-2', date('now', '-6 days'), NULL),
  ('l-2', 'T-302', 'm-2', date('now', '-5 days'), NULL),
  ('l-3', 'T-401', 'm-2', date('now', '-2 days'), NULL),
  ('l-4', 'T-102', 'm-1', date('now', '-11 days'), date('now', '-4 days'));
