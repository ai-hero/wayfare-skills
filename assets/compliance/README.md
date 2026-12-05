# Compliance register: the baseline

`scripts/audit.py` computes (check × repo) results from a register with two
halves:

| Half | Where | Holds |
| -- | -- | -- |
| baseline | this directory, shipped with the plugin | controls and checks any repo on this workflow is held to; generic rationale only |
| overlay | the fleet's register checkout, `.fleet/`, which also holds `FLEET.md` | the fleet's incident history, `applies_to: [GROUP, …]` narrowings, any controls or checks of its own, and a `checkers.py` holding the checkers that know its repos by name. It may NOT name a repo in a check: `reference:` and `known_violations` are retired and rejected at load |

Merged by id, overlay fields winning, once the overlay is reviewed: committed
and pushed to the register's `origin/main`. An overlay short of that only adds
records (its checks read MANUAL) and its `checkers.py` is not loaded
([docs/FLEET-MD.md](../../docs/FLEET-MD.md), `register`). A check's `applies_to`
may name FLEET.md groups (`template`, `apps`, `infra`, …); a repo outside them
reads n/a, which is how a fleet keeps an infra repo in the family without
holding it to app-shaped conventions. It may instead name a capability (`go`,
`ships-image`, the closed set in `audit.py`'s `CAPABILITIES`), which the checker
detects for itself and the engine ignores. Any other name fails to load.
Explicit per-capability repo lists are not a thing: they are a copy of what
detection answers, and copies go stale.

A control may carry `evidences: {tsc: [CC8.1], vanta: [MON-2]}`: the Trust
Services Criteria and Vanta tests it is evidence for. It is metadata, never a
result. `tsc:` must name at least one of the 2017 common criteria (CC1.1 to
CC9.2), each once; the load rejects anything else and a malformed Vanta id. A
top-level `tsc_carved_out: {CC6.4: <reason>}` names the criteria a subservice
organization covers. `consistency.py` renders a SOC 2 evidence map from both:
each mapped criterion with this run's results for its controls' checks, then the
carve-outs, then the common criteria nothing maps to. The mapping is a fleet's,
so it lives in the overlay, and the load rejects it in the baseline. It applies
only once the overlay is reviewed; until then the map is replaced by one line
saying so.

A mapped register that is not cloned is an error, never a baseline-only run: the
audit would report a fleet that got greener because its overlay was missing. The
register is `.fleet/`, which also holds `FLEET.md`, and a map there may name no
other `register:`. Outside a fleet only the baseline applies and the family is
the current repo, except that a repo whose `AGENTS.md` carries the vendored
`## Fleet` section and finds no map stops with rc 4 (`NO_FLEET_MAP`): it is a
fleet repo on a machine missing its register. `--no-fleet` audits such a repo
alone on purpose, for one that is confirmed standalone. Results are never
stored: a stored result is a copy, and copies drift. `scripts/consistency.py`
writes the fleet's human table into the register checkout, never here. Beside it
goes the one piece of history no run can derive: `FIRST_SEEN.json`, the date
each open failure was first seen. The table measures each failure's age from it
against the severity `deadlines:` in `CONTROLS.yaml`.

The audit reads this register, and the engine that checks it, at the plugin
checkout's origin/main rather than the branch it sits on, so both come from one
commit; the report header's `engine:` line names it.
`HERO_SKILLS_PLUGIN=<checkout>` runs the invoked tree instead, to test unmerged
work.

Unlike the other assets, nothing here is installed into a repo. A repo that
carries a copy of the register fails REG-01.
