component: tool-card@2

# ToolCard

used on: catalog

Since: v1

Registry: composite

## Takes

- tool.tool_id, name, category, status
- whether the member can reserve another tool (fewer than three open loans)

## Affordances

- **Reserve** (when the tool is `available` and the member is under the limit)
  calls `ReserveTool(tool_id)`, which sets tool.status to `reserved`; the member
  stays on the catalog and the card shows "Held for you".

## States

- **available:** the Reserve button
- **held:** "Held for you", no button
- **at limit:** "Return a tool to reserve another", no button
- **loading:** a skeleton card while the page loads
- **reserving:** the Reserve button is disabled
- **reserve failed:** "Someone else just reserved it" when the tool is no longer
  available, otherwise "Could not reserve" with Try again

## Built from

- **Registry primitives:** `card`, `button`, `badge` (status), `skeleton`
