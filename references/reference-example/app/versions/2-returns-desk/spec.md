# v2: Check every return

**Status:** current. **Goal:** every returned tool is checked before it goes
back on loan, and every new loan has a due date.

Reference: entity:loan@2, entity:tool@1, process:return-tool@2,
screen:returns-desk@1, component:condition-check@1, persona:shift-volunteer@1

## User stories

- As a shift volunteer, I see the returned tools waiting for a check, oldest
  first, with how long each has waited.
- As a shift volunteer, I answer three questions about a returned tool, and it
  goes back on loan or to repair by the answer.
- As a weekend member, every tool I borrow from now on has a due date.

## Screens

| Screen | Change |
| -- | -- |
| returns-desk | added |

## Composites

Added: condition-check. Registry parts first used: list, radio-group, progress.

## Data model

`migration.sql`: `loan.due_on` and `loan.condition_on_return`, and
`tool.last_checked_on`. `due_on` is required for a new loan; loans opened before
this version keep none. `seed.sql`: the drill returned four days ago still
waiting, one loan opened in v2 with its due date (the v1 loans keep none), one
checked return.

## Contract

- `listTools("returned")`: oldest return first, with the open loan's member and
  `returned_on`.
- `recordCondition(loanId, condition)`: sets the condition and the check date,
  then the tool's status (`available` for good or worn, `in-repair` for broken).

## Out of scope

- Retiring a tool: `decision:retire-a-tool@1` takes over at `in-repair`.
- Reminders before a due date.
