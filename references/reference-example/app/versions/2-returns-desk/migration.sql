-- version 2: the condition check, and a due date on every new loan.

-- entity: loan@2
-- Required for a loan created from this version on; a loan opened before it has
-- none, so the column cannot be NOT NULL. The store rejects a new loan without it.
ALTER TABLE loan ADD COLUMN due_on TEXT CHECK (due_on IS NULL OR due_on = date(due_on));
ALTER TABLE loan ADD COLUMN condition_on_return TEXT
  CHECK (condition_on_return IS NULL OR condition_on_return IN ('good', 'worn', 'broken'));

-- entity: tool@1
ALTER TABLE tool ADD COLUMN last_checked_on TEXT
  CHECK (last_checked_on IS NULL OR last_checked_on = date(last_checked_on));
