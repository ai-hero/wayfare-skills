entity: tool@1

# Tool

One physical tool on the library's shelves. Two identical drills are two tools.

- **Owned by:** this app.
- **Identity:** `tool_id`, the number on the tag fixed to the tool.
- **Grain:** one per physical tool.
- **Aggregate:** tool, the root.
- **Since:** v1.

## Attributes

| Attribute | Type | Required | Since | Notes |
| -- | -- | -- | -- | -- |
| tool_id | string | yes | v1 | the tag number |
| name | string | yes | v1 | for example "cordless drill" |
| category | string | yes | v1 | one of `power`, `hand`, `garden`, `ladder` |
| status | enum | yes | v1 | `available`, `reserved`, `on-loan`, `returned`, `in-repair`, `retired` |
| last_checked_on | date | no | v2 | set by the returns desk's condition check |

## Relationships

- **loan:** one-to-many; at most one loan is open at a time.

## Instances

The seeds hold a free drill, a held ladder, tools on loan, a returned drill
waiting for its check, and (v2) a checked saw back on the shelf.

## Rules

- Only an `available` tool can be reserved.
- (v2) A `returned` tool is not `available` until its condition is recorded.
