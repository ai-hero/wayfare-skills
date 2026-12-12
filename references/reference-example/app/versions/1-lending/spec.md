# v1: Borrow and return

**Status:** shipped. **Goal:** a member finds an available tool and reserves it;
a volunteer hands it over and takes it back.

Reference: entity:member@1, entity:tool@1, entity:loan@2, process:borrow-tool@1,
screen:catalog@1, component:tool-card@2, persona:weekend-member@1

The pins are the files' current versions. Where a file has moved past v1
(`loan@2` adds `due_on` and `condition_on_return`), build only what it marks v1
or with no version.

## User stories

- As a weekend member, I see which tools are free and reserve one.
- As a weekend member at the three-loan limit, I am told to return a tool first.
- As a shift volunteer, I hand a reserved tool over and take it back.

## Screens

| Screen | Change |
| -- | -- |
| catalog | added |

## Composites

Added: tool-card. Registry parts first used: card, button, badge, skeleton,
empty.

## Data model

`migration.sql`: the member, tool and loan aggregates. A loan references its
tool and member by id. `seed.sql`: a free drill, a held ladder, a member at the
limit.

## Contract

- `listTools(status)`: one page of tools in that status.
- `reserveTool(toolId)`: sets the tool to `reserved`; fails with
  `failed-precondition` when it is not `available` or the member is at the
  limit.

## Out of scope

- Checking a returned tool (v2).
- Due dates (v2).
