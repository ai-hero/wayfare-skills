# v1: Find and reserve

**Status:** shipped. **Goal:** a member finds an available tool and reserves it.

Reference: entity:member@1, entity:tool@1, entity:loan@2, process:borrow-tool@1,
screen:catalog@1, component:tool-card@2, persona:weekend-member@1

The pins are the files' current versions. Where a file has moved past v1
(`loan@2` adds `due_on` and `condition_on_return`), build only what it marks v1
or with no version.

## User stories

- As a weekend member, I see which tools are free and reserve one.
- As a weekend member at the three-loan limit, I am told to return a tool first.

## Screens

| Screen | Change |
| -- | -- |
| catalog | added |

## Composites

Added: tool-card. Registry parts first used: the `app-shell` block; card,
button, badge, skeleton, empty.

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

- Hand-over and returns: the desk records them on paper until v2 brings the
  returns desk, so no v1 screen serves `borrow-tool.hand-over` or `return-tool`.
- Due dates (v2).
