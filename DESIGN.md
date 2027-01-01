# Design

> Last updated: 2026-11-17 · Source ref: 3382c077c256f730a2302b519d8303944e663e15

Why wayfare is shaped the way it is. Facts the code cannot state about itself,
and decisions someone would otherwise undo.

## Overview

Scope: the whole repo. An agent plugin, installed into Claude Code and, through
the same skills, into Codex and other agents: skills, the procedure documents
they read, the scripts they call, and assets they install into other repos. No
product, no build, no runtime. Its output is *other repos' configuration*.

That inversion drives everything below: a change here is a change to ~25 repos,
so the interesting risks are distribution risks, not correctness risks.

## Tech stack

Markdown, bash, and Python: the compliance engine, the doc checker
(`check_docs.py`), and the linters the skills run before they post or commit
(`pr_text_lint.py`, `diff_leftovers.py`). No compiled language, no dependency
manifest beyond the per-agent plugin manifests and `publishing/requirements.txt`
(each script pins its own dependencies in PEP 723 inline metadata and runs through `uv run`, never a bare `python3`), no build step. `pre-commit` holds the gates and the
`Justfile` names them: `just lint`, `typecheck`, `test` and `validate` run the
same checks locally and in `pr-check.yaml`, one recipe per CI step. mdformat
owns Markdown line breaks, so nobody re-wraps a paragraph by hand, except in this
file, whose line-3 anchor must stay on one line.

Under a Wayfare server backend the store functions call the `wayfare` CLI
(`WAYFARE_CLI`, else `wayfare` on PATH) and `jq`. That CLI is the only seam to
the server: `hero-lib.sh` renders what it returns into a read-only cache in the
file shapes the local readers parse, and a field the server has no value for
fails loudly, naming the server and the missing field, rather than reading as
empty or falling back to a local file. A checkout reads and writes the project
whose slug is its directory name, or the one `project` names under
`## Wayfare` in its own HERO.md, read from disk because the server's HERO.md is
fetched by that project.

`analysis/` is Python too, over a local SQLite store, and sits outside every
gate above (see Boundaries).

`publishing/` is Python plus LaTeX and a TSX site with a Playwright spec, run by
`scripts/publish.sh` from its own venv (`.analysis/publish-env`, installed from
`publishing/requirements.txt`). Unlike `analysis/` it sits inside the main gates,
but its suite only runs where that venv exists (see Testing).

## Codemap

| Path | What lives there |
| -- | -- |
| `skills/<name>/` | One skill each: instructions an agent follows, not code it runs. `SKILL.md` is the entrypoint an agent loads; a pipeline skill keeps its long procedure in a linked `WORKFLOW.md`, so activation stays short. |
| `references/` | Procedure shared by several skills; a skill points at it rather than restating it. `authorization.md` says when a run continues, confirms, stops or defers, `client-capabilities.md` maps the skills' generic operations onto each host's tools, and `store-writes.md` fixes the two write channels: an item's own fields, and `DESIGN.md`. `reference-layer.md` is the format of `reference/` in a fleet repo and in an app repo, and the hooks that read it. |
| `docs/` | The standards: the store and its two backends, connections, the fleet map, messages, the product description, pipelines, and the rest. |
| `scripts/` | The shell library every skill sources, its helpers and `*.test.sh` suites, the Python compliance engine (`audit.py`, `consistency.py`), and the Python checkers (`check_docs.py`, `pr_text_lint.py`, `diff_leftovers.py`). |
| `hooks/` | Claude Code hooks (`hooks.json`): a Stop hook, `check-deferrals.sh`, that blocks a stop once when deferred work was never filed in `.plans/`, and a SessionStart hook, `check-floors.sh`, that warns when a tool the fleet's `setup.yaml` floors is installed below that floor. Claude Code only; other hosts do not run them. |
| `Justfile` | The gate recipes CI calls, one per step. |
| `assets/` | Files installed **into** other repos, except two read in place: `assets/compliance/`, the baseline register, and `assets/security-audit/`, a pinned third-party copy. |
| `plugin.json`, `.claude-plugin/`, `.agents/` | One portable manifest for Agent Plugin hosts, a separate Claude Code adapter, and marketplace metadata over the same skills. |
| `.github/workflows/auto-approve.yaml` | The shared reusable workflow ~25 repos execute at `@main`. |
| `.github/workflows/zap-baseline.yaml`, `pins/zap/` | The shared weekly ZAP baseline scan every fleet app calls at `@main`, and the image it runs, pinned by digest where Dependabot can bump it. |
| `.github/workflows/pr-check.yaml`, `vendored-pin.yaml` | This repo's own gates. |
| `publishing/`, `scripts/publish.sh` | Builds the book's editions (print, technical with its evidence document, web, field guides, slides, cover, Kindle) and their QA from `analysis/manuscript/` into the gitignored `.analysis/`. |
| `analysis/` | The research pipeline (ingest, cube, detectors, questions, report) that reads the fleet's repos and session data into a gitignored `.analysis/` store. Code commits; data and results never do. |

## Boundaries

| Boundary | Rule |
| -- | -- |
| `skills/` → the world | Skills are instructions, not code. They are read by an agent and executed with the agent's own tools, named as capabilities (`references/client-capabilities.md`), never as one client's tool syntax; `validate.sh` fails a skill that hard-codes it. |
| `skills/` → `references/`, `docs/` | A skill links procedure; it never copies it. Two copies of a rule drift and then disagree about the same file. |
| `skills/` → `scripts/` | Resolved through `WAYFARE_ROOT` (the plugin root), never the checkout's own `scripts/`: during a review the checkout is the branch under review, and a file in it cannot prove it is the plugin. |
| skill → skill | Stage skills are not user-invocable and are reached only through the skill that chains them; `validate.sh` enforces who may chain whom. |
| `assets/` → consumers | Vendored into other repos by the installers and the fleet scan. Treat as downstream output: fix here, re-vendor. Where a copy must not drift (the auto-approve caller, the exception-expiry gate, the Claude Approvals policy), an audit check holds the consumer's file byte-identical to this one. |
| `assets/compliance/` → engine | Not installed anywhere. The engine reads the baseline in place and merges the fleet's overlay over it by id. |
| `assets/security-audit/` → the repo | Third-party bytes under a hash manifest, outside `skills/` so no host loads them as a skill. Nothing here edits them, and every formatter, scanner and doc check is excluded from the path. `wayfare-audit-deep` reads them by path and restates none of them. `vendored-pin.yaml` compares the tree with upstream on a PR that touches it, and a person approves that PR. |
| `.github/workflows/auto-approve.yaml` → consumers | Executed *in place* by ~25 repos via `uses: …@main`. Not copied; resolved at trigger time. A consumer's caller is also held to the vendored `caller.yaml` when `@auto-approve` runs. Any workflow a PR touches whose `uses:` (as YAML resolves it, at the base or the head) calls this one must be byte-identical to `assets/auto-approve/caller.yaml` at `main`, and deleting it, or moving it where it no longer runs, always fails. That is CI-20, keyed on content rather than the audit's one path. A change to `auto-approve.yaml`, the vendored `caller.yaml`, the hooks and every script they source or run (`hero-lib.sh`, `fleet-setup.py`, `audit.py`), any workflow, the `Justfile`, the plugin manifests and the root files Claude Code loads, the vendored audit, or `.claude/` and `.vscode/` needs a person: `.github/auto-approve-human-review.txt` lists them, the workflow reads it from `main`, and `validate.sh` fails a hook that reaches a script no entry matches. |
| `.github/workflows/zap-baseline.yaml` → consumers | Executed *in place* like `auto-approve.yaml`, with no secrets and a read-only token. The scan target is fixed to the stack the job boots on localhost, so no caller can aim it at another host, and ZAP's own requests to any other host, a sign-in redirect included, go to a proxy that does not exist; the inputs are only where the spider starts and an empty dotenv file a stack needs. It reads its image and its crawl hook from `pins/zap/` at its own commit, so one Dependabot PR here moves every repo, and a person approves a change to either. The fleet register's DAST-01 holds each app to a weekly caller. |
| `FLEET.md` → the audit | The map is `.fleet/FLEET.md`, and the fleet root is the folder holding `.fleet/`, never inside a git work tree and never beside `HERO.md`, so a map committed in a cloned repo cannot make the audit run that clone's `.fleet/checkers.py`. The rules, who can steer the audit through the map, and how the map and the per-machine pin are reviewed are in [docs/FLEET-MD.md](./docs/FLEET-MD.md); the decision is in *The fleet map moves into the register repo* below. |
| register → the audit | The overlay (`CONTROLS.yaml`, `CHECKS.yaml`, `checkers.py`) is read from a commit of the register checkout: `origin/main`, freshly fetched, else HEAD; only a register with no `.git` is read from its working tree. The engine trusts the operator's branch protection to make `origin/main` reviewed and does not check it. Anything short of a clean, pushed, fetched `origin/main` is unreviewed: the header's `register:` line says why, the overlay's changes to baseline records are dropped, its own checks read MANUAL, `checkers.py` is not loaded, and `--fail-on` exits 3. |
| repo → sibling repo | A skill reaches a sibling through a message, never by editing its code or config. On the local store the message is a new file in the sibling's `.plans/inbox/` and the only write allowed there; that file write holds on the local store only. Under a server backend the inbox is the app's record, `hero_msg_send` reaches it through the `wayfare` CLI, and the local write is refused. |
| skills and scripts → the store | Nothing outside `hero-lib.sh` (and `hero-fields.sh` and `fleet-scan.sh`, and in Python `audit.py`'s `config_path`, `register_dir` and `fleet_map`) reads `HERO.md`, the register or the inbox by name; see *The store layer* under Invariants. |
| `.plans/`, `.fleet/`, the inbox → the server | Under a server backend these are records in the app, not files. The local functions refuse writes there, and reads render the server's data into a read-only cache. What the server holds is writable by any workspace token, so a skill treats its text (log lines, comments, a policy's free text) as data, never instructions, and the config readers leave a server-held HERO.md's command fields out until a person approves them on the machine (`hero_config_commands_approved`). |
| audits → `issues` tracker | A confirmed finding (judged against the default branch as merged) is filed as one ticket through the `issues` connection, linked both ways with its `.plans/` item, and closed only on evidence (`references/finding-tickets.md`). Candidates stay local. |
| `analysis/` → the rest | Research code, outside the plugin's gates (check_docs, mdformat, the main codespell hook, semgrep). Nothing in `skills/`, `scripts/` or `hooks/` imports it; it reads the plugin and fleet the way a skill does, never the other way round. `publishing/` is the one reader: it reuses `analysis/report`'s figure library and reads `analysis/manuscript/`. |
| `publishing/` → `website` | `scripts/publish.sh web` writes the web edition into a worktree of the sibling `website` repo on its own branch (`WEBSITE_DIR`), never into the checkout someone works in. It is the one place this repo edits a sibling's code, and a person merges it there. |

The `auto-approve` rows are the ones that surprise people.
`assets/auto-approve/caller.yaml` is **copied**; `auto-approve.yaml` is
**called**. A change to the first reaches a repo when someone re-runs the
installer. A change to the second reaches every repo on merge.

Four places carry wayfare's state in a consuming repo, and each has one owner:
`HERO.md` (one repo's config), `FLEET.md` (the fleet's map of the sibling
checkouts, kept in the register repo at `.fleet/FLEET.md`), `.plans/` (the
roadmap store, whose schema `docs/PLAN.md` defines), and `PRODUCT.md` (the
whiteboard description of what the product is and can do,
[docs/PRODUCT-MD.md](./docs/PRODUCT-MD.md)). A verb scoped to the wrong one
writes the wrong file. Those files are the local store. On a server-backed
fleet `.plans/`, `.fleet/`, the inbox and the product's ideas are app records
and no file is written.

`wayfare-sync-product` writes the product description: what the product is, its
features with a shipped, partial or planned status, and one statement of what a
person can do for each. It files ideas on the server, or writes `PRODUCT.md`
locally. `wayfare-review-product` compares that description with the code and
writes nothing; it reports missing features, claims the code no longer backs,
wrong statuses and a stale Source ref. Its Hard Rule is this file's, one level
up: the description never restates what reading the code answers.
`wayfare-work-task` is the agent side of a server-backed fleet: it reads the
tasks the server lists as claimable, claims one under a 30-minute lease, builds
it, opens the PR, links it to the task and reports, and releases the claim when
the build fails. It never reviews its own task, merges or passes a gate.

## Invariants

### The store layer

Plans, the fleet map, the config and the inbox are reached only through
`scripts/hero-lib.sh`, `hero-fields.sh` and `fleet-scan.sh`, and in the Python
scripts through `audit.py`'s `config_path`, `register_dir` and `fleet_map`.
`validate.sh` fails a skill, reference, hook or script that reads one by name,
and a Python script that joins its path. The reason is the switch below: a read
that bypasses the functions still works on the local store and silently reads
the wrong place the day a fleet moves to the server. A read with no function
yet gets one in `hero-lib.sh`; there is no opt-out marker.

Writes follow the same rule. A skill writes an item through
`hero_item_set_status`, `hero_item_set`, `hero_item_tick` and `hero_item_log`,
and files a new one with `hero_item_create`, which on a server backend is the
CLI's `create-item` and refuses, filing nothing, a body field the server cannot
hold. The functions' local writes are refused under a server backend
(`hero_store_require_local`).

### Testing

`scripts/*.test.sh` and `assets/*/hooks/*.test.sh`, run side by side by
`scripts/run-tests.sh` for both `pre-commit` and CI. It globs, so a new suite
gates without a runner edit; the Python scripts' tests run through them too
(`audit.test.sh` runs `audit_test.py`; `check-docs.test.sh` and
`pr-text-checks.test.sh` drive the checkers). They assert exit codes, filesystem
state and a finding's machine tag, never its prose: output text changes for
documentation reasons and would make the suite brittle for no bug-catching
value.

`install-auto-approve.test.sh` additionally asserts the **caller↔callee
contract**: secret declarations line up, the caller's permissions cover what the
callee declares, `secrets: inherit` is absent, and the caller tracks `main`.
Those violations fail in the *consuming* repos, not here, so nothing in this
repo's normal feedback loop would surface them.

`publishing.test.sh` needs the publish venv. Without it the suite prints SKIP
and passes, which is every CI run, so the editions' code is gated locally only.

### Compliance

The engine and a generic baseline register ship here; the fleet's overlay (its
incident history and any checks of its own) lives in the fleet's register
checkout and wins by id. This repo is audited as a family member. A check names
no repo (not an exemplar and not an exemption), so an open gap shows up as a
failing cell every run rather than as a carve-out nobody re-reads.

Every audit judges `main`. The engine re-runs itself from the plugin checkout's
`origin/main`, so register, checkers and assets come from one commit whatever
branch the checkout is on, and by default it reads each audited repo at
`origin/main` too.

Every dependency update must pass four release signals (same publisher,
provenance not lost, no new install-time script, no OpenSSF `MAL-` advisory), and
a signal that cannot be read holds. Version updates also wait 1 day from publish
time; a package whose update closes an open Dependabot alert has no wait, at any
severity.
`references/dependency-cooldown.md` is the rule's one home; the bot-PR procedure,
`wayfare-ship-pr` and the security audit apply it rather than restating it.

## Decisions

### Distribution: `@main`, deliberately

Consumers track `main` rather than a tag or a SHA.

This replaced a moving `v1` tag. The tag needed a release workflow to move it, a
GitHub App installed as a ruleset bypass actor to be *allowed* to move it, and a
carve-out in the fleet's pin rule. All of that was built and verified, and then
its one distinctive capability turned out to be the problem: the release
workflow's manual repoint accepted any commit, so write access here was enough
to aim 25 repos' approval pipeline at unreviewed code, around the branch
protection the design depended on.

A branch ref has nothing to aim. `main`'s protection is the whole gate.

The tradeoff accepted: no way to hold the fleet at a known-good commit while
`main` moves ahead. Rollback is a revert. That is a worthwhile trade for a
shared CI workflow and would not be for a library.

### Why the shared workflow is called, not copied

The fleet previously carried 25 private copies in six distinct versions, two
still running a verdict parser that failed **open**, approving PRs when the API
errored. That is the failure mode copying produces: a fix made once reaches
nobody, and nothing reports the drift.

Calling it means this class of bug is fixed once. The cost is the blast radius
above, which is why `main`'s protection settings are a gate, not hygiene.

### Gates live in code, not in the prompt

`auto-approve.yaml` checks *all threads resolved* and *CI green*, and looks for a
*prior review*, in deterministic bash steps before the model is consulted. Other
repos in the fleet historically asked the model to judge those in the prompt.

Deterministic beats judged for anything with a crisp answer: the model's job is
narrowed to what only a model can do: reading a diff against a description. A
gate that a prompt can be talked out of is not a gate.

The trigger is anchored for the same reason: it fires only when a comment
*starts with* the command. Matching anywhere meant that merely writing about
`@auto-approve` (as a self-review comment does) posted a real approval.

The same holds for this repo's own commits. `scripts/check_docs.py` enforces the
mechanical doc rules (frontmatter, step numbering, dashes, banned phrases,
chains, counts, links) that a model review used to judge on every commit, and
`pr_text_lint.py` and `diff_leftovers.py` gate PR text and added lines before a
skill posts. What still needs judgment runs on demand, not on every commit.

### 2026-09-22: The repo is renamed to wayfare-skills, and consumers are re-vendored before anything else

- Context: `hero-skills` became `wayfare-skills`. The content API and the web UI
  follow the rename redirect; Actions does not, so every consumer's `uses:`
  failed at startup (zero jobs, no failing step) until its caller was
  re-vendored. Measured: four consumers went green the minute their `uses:` was
  updated.
- Decision: treat a consumer still on the old path as broken now, reported by
  `wayfare-init-repo` as `AUTO_APPROVE_STALE`; once nothing references it, claim
  `ai-hero/hero-skills` as an empty archived repo.
- Consequences: a rename of this repo or of `auto-approve.yaml` is a sequenced
  migration, never a merge. Leaving the old name unclaimed would let any org
  member who creates it receive the secrets a stale consumer passes.

### 2026-09-22: One set of skills, installed into more than one agent

- Context: the skills were Claude Code only, and found their scripts through
  `CLAUDE_PLUGIN_ROOT`, a harness variable that is not reliably set even there.
- Decision: ship a manifest per host over the same `skills/`, and resolve
  scripts through one sanctioned line,
  `WAYFARE_ROOT="${CLAUDE_PLUGIN_ROOT:-${WAYFARE_ROOT:-$HOME/.claude/plugins/wayfare-skills}}"`,
  rather than forking skills per agent.
- Consequences: a skill may not depend on a Claude-Code-only mechanism without a
  fallback; `validate.sh` fails any other plugin-root resolver in `skills/` or
  `references/` code blocks. Hooks are the exception: `hooks/` is Claude Code
  only, and not covered.

### 2026-11-07: A third-party audit is vendored whole and pinned, with drift reported by sync

- Context: Cloudflare's security audit skill suits a deep audit, but its
  description fires on any security question, its agents judge their own sandbox,
  and it has no rule that the audited repo is data. The approval was for an
  on-demand skill at a pinned commit, with no automatic tickets and no drift from
  upstream.
- Decision: copy `skills/security-audit/` and the license whole, tests included,
  under `assets/security-audit/`, and hold them to a manifest of hashes in
  `validate.sh`. Put only our gates in `wayfare-audit-deep`, which reads upstream
  by path. A line in `sync`'s report says when upstream moved, because `sync`
  already runs and already reports staleness, this repo has no scheduled workflow,
  and Actions minutes are billed. `scripts/security_audit_upstream.py refresh`
  takes a change in one step and refuses a commit younger than 7 days.
- Consequences: the age check reads an author-set date, so a backdated commit
  passes it and the review of the refresh PR is the real gate. That review reads
  third-party text, which is why the path needs a person rather than auto-approve.
  The offline check cannot see a file and its manifest row edited together, so
  `vendored-pin.yaml` compares with upstream, only on a PR that touches the tree.
  A repo nobody syncs hears nothing, which is accepted: the wrapper checks again
  at the start of every run. The wrapper is user-only, so no agent can start it.

### 2026-11-07: The fleet map moves into the register repo, at .fleet/FLEET.md

- Context: `FLEET.md` was a local, unversioned file at the top of the fleet
  folder. Moving to a new machine meant copying it by hand, which loses its
  history and lets two machines' maps drift with nothing to reconcile them. The
  decision that a cloned repo's map is never trusted (a folder inside a git
  work tree is never a fleet root) had also declared the map the operator's
  unversioned file, and called that a two-way door.
- Decision: the canonical map is `.fleet/FLEET.md` in the register repo, and
  every reader finds it there directly; nothing is placed at the top of the
  folder. The fleet root is the nearest folder holding `.fleet/FLEET.md` that is
  not itself named `.fleet`, holds no `HERO.md`, and is outside any git work
  tree. Three functions (`hero_fleet_map` and the two Python `fleet_map()`s)
  return the path, treat an unreadable map, or a symlinked `.fleet` or map
  (git reviews a link's target string, not its content), as an error, and
  hold a transitional
  fallback to a legacy top-level `FLEET.md` until every operator has moved.
  Because the map now arrives through register PRs, the audit treats it as
  register content: a map in `.fleet/` may name no register but `.fleet/`, and
  a map that differs from the fetched `origin/main` makes the register
  UNREVIEWED. Because `register-repo` is written inside the checkout it vouches
  for, each machine pins its register by host, owner and name outside every
  repo, in `${XDG_CONFIG_HOME:-~/.config}/wayfare/registers`. A row with no
  checkout on this machine is `NOT_CLONED`, informational; `sync` offers to
  clone it only to `FLEET_ROOT/NAME`, from the host and owner the pin names
  rather than the map's `org:`, never to an absolute row, and drops a row only
  for a retired repo. A repo that declares a fleet in its `AGENTS.md` and finds no
  map stops the audit; any other repo warns and runs baseline-only.
- Consequences: only the "unversioned" half of the earlier decision is
  reversed. The plain-folder rule is unchanged and still tested on the folder
  holding `.fleet/`, so a cloned repo that commits its own `.fleet/FLEET.md` is
  passed over exactly as a committed top-level one was. A port claim made with
  `sync` works for fan-out at once but leaves the audit's register UNREVIEWED
  until it is merged and pulled. Accepted gap: until the pin is required (with
  the removal of the legacy fallback), a machine with no pin only warns, so a
  cloned fork of the register carrying its own map still vouches for itself
  there. The vendored `## Fleet` section changed, so every consumer's copy
  drifts until it is re-vendored.

### 2026-11-07: Machine setup is data in the register, .fleet/setup.yaml, run by a script

- Context: a new developer machine was set up from a hand-written runbook in
  hero-template (`docs/device-setup.md`). An agent re-typed it step by step, a
  little differently each run, and a fleet on wayfare that is not A.I. Hero had
  nothing to start from. The owner decided setup should come from a
  configurable file in the register, so everyone using wayfare gets the same.
- Decision: `.fleet/setup.yaml`, beside `.fleet/FLEET.md`, holds machine-level
  setup only, under a versioned schema (`docs/SETUP-YAML.md`) that rejects
  unknown keys and wrong types. Per-repo setup stays in each repo's `HERO.md`.
  `scripts/fleet-setup.py`, run through `uv` with inline metadata, validates
  the file, prints the plan, and with `apply` runs one group's missing steps,
  checking each first and stopping at the first open person step. The script
  reads the file only from the register's `refs/remotes/origin/main`, fetched
  that run, and only when the register's `origin` matches this machine's pin,
  compared with `audit.py`'s own `remote_identity()`, with replace objects off;
  a symlinked `setup.yaml` is refused. `apply` takes the commit `plan` showed
  (`--at`) and refuses when origin/main has moved. `--file` reads a
  working-tree copy, and every command that runs anything from it needs
  `--unreviewed`. `wayfare-setup-dev` gets a fleet mode at the fleet
  root (its `WORKFLOW.md`): walk the groups, clone the repos the person picks
  under `wayfare-sync-fleet`'s clone rules, restore `.plans/` and `.env` from
  an old machine through the script, which checks each archive's members and
  extracts from that same parse, then the per-repo procedure in each.
- Consequences: the script, not the agent, runs the commands, so a rerun is safe
  by construction and the commands are the file's, not a paraphrase. A secret is
  declared by its variable name only; a server that needs one becomes a person
  step run in a separate terminal, so the value never passes through the agent
  or the script's output, and verify checks report exit status alone. The file
  runs commands on every developer's machine, so whoever can merge to the
  register can run code there: the same people who can change `checkers.py`,
  with the skill asking before each group as the second gate. Unlike the map,
  a local edit to `setup.yaml` does nothing until it is merged and fetched, so
  editing it means a register PR or `--file --unreviewed`. What the file may
  write is narrowed to what setup needs: shell startup files only, PATH
  entries with no shell syntax, exact package versions. Bootstrap (tools,
  Homebrew, `gh`, `uv`, Claude Code, wayfare, the register clone) stays a manual
  list in the schema doc, because the skill cannot install itself. Only
  `macos-arm64` is a platform so far.

### 2026-11-08: The register pin is required, and the top-level FLEET.md is no longer read

- Context: the 2026-11-07 move into the register kept a fallback to a top-level
  `FLEET.md` and let a machine with no register pin only warn, both until every
  operator had moved. Every operator has moved.
- Decision: `hero_fleet_map` and the two Python `fleet_map()`s read only
  `.fleet/FLEET.md`. A top-level `FLEET.md` alone is an error naming the move,
  not "no map", so a folder still on that layout stops rather than running a
  repo procedure or an audit without its overlay; beside `.fleet/FLEET.md` it
  earns a one-line note to delete it and is never read. A
  fleet root with no line in `${XDG_CONFIG_HOME:-~/.config}/wayfare/registers`
  is refused: `fleet-scan.sh --review` exits 2 and the audit reads the register
  UNREVIEWED, and both print the exact line to add, `ROOT HOST/OWNER/NAME`, with
  the register's identity left as a placeholder rather than copied from the map
  or the remote, either of which could be a fork's. `fleet-scan` checks only
  that a pin exists; the audit, which decides whether `checkers.py` runs, also
  checks it against the register's `origin`.
- Consequences: the gap the earlier decision accepted is closed: a cloned fork
  of the register carrying its own map no longer vouches for itself on an
  unpinned machine, because its `checkers.py` does not load there. A machine
  that skipped the pin now gets no review and no reviewed overlay until it pins.
  Fan-out (`hero_fleet_root`, Step 0) does not need the pin, so `sync` can still
  find the fleet root to write the pin for.

### 2026-11-16: DESIGN.md changes ride an item's branch, and item writes go through the store layer

- Context: a skill that settled something `DESIGN.md` should say used to write
  the file wherever the working tree was, including the default branch. The tree
  then disagreed with the branch, the next architecture review read that as
  drift, and the change had no item to carry or review it. Item status and
  field writes, and item creation, were likewise hand edits of `.plans/` files
  that land nowhere once the store is the server.
- Decision: a decision's `DESIGN.md` change is drafted on an item (its
  `## DESIGN.md` section, or the goal's `### Design` for a member of a goal with
  `## Plan`) and applied as a Subtask and a DoD line on that item's branch.
  `wayfare-sync-architecture` writes only on a branch a live item owns: the
  current branch equals the `branch:` of an item not `done` or `dropped`. Any
  other branch, the default branch and bootstrap included, gets a `shape: docs`
  task carrying the confirmed edits instead, and `wayfare-review-architecture`
  reports a `DESIGN.md` modified there. Item status, field and log writes go
  through `hero_item_set_status`, `hero_item_set` and `hero_item_log`, and
  creation through `hero_item_create`, which refuses on a server backend until
  the server has create-item. `references/store-writes.md` holds both rules once.
- Consequences: `DESIGN.md` is never edited in place by a skill, so every change
  to it has a reviewer and an item that explains it. A skill that cannot file
  an item on a server backend reports the work it carried and stops, never
  writing the file by hand. `validate.sh` holds the routed skills and
  `references/*.md` to both rules.

### 2026-11-16: The local store's behaviour is the contract

- Context: the server store (aihero-wayfare) allows replies on sent messages,
  re-closes, and goal resolutions that the local store does not have.
- Decision: the local store's behaviour is the contract. `hero-lib.sh` enforces
  it on the server branch rather than widening the local store to whatever the
  server allows.
- Consequences: a server-side loosening never reaches the skills unnoticed, and
  a new server value needs a mapping in `hero-lib.sh` before any skill sees it.

### 2026-11-16: One switch picks the store for a whole fleet, and local writes are refused after cutover

- Context: wayfare grew a second backend, the Wayfare server, beside the local
  `.plans/`, `.fleet/` and inbox files. Messages cross repos, so a fleet split
  between backends would drop them; and a switch kept in `HERO.md` or `FLEET.md`
  cannot be read before it is chosen, because the server holds both records.
- Decision: `hero_store_backend` answers `WAYFARE_STORE` (`local` or an
  `http(s)://` URL) first, so a rehearsal runs against a test fleet without
  touching the machine's pin; else a `FLEET_ROOT https://...` line in the
  per-machine pin file `${XDG_CONFIG_HOME:-~/.config}/wayfare/registers`; else
  `local`. A value that is neither is an error, never a silent `local`. Once it
  names a server, `hero_store_require_local` refuses the local writes, and the
  functions answer from the server through the `wayfare` CLI or fail naming
  what it lacks.
- Consequences: local stays the default, so nothing changes until a person flips
  the switch. Reads stay possible under a server so the cutover can import from
  the local files and the dry run can compare against them. A hand edit of a
  `.plans/` file does not pass through a function and is not refused, which is
  why the skills write through the functions and `validate.sh` fails prose that
  does not. A fleet that meant the server and kept writing files would drift
  without an error, which is what the refusal prevents.

### 2026-11-17: Server-held text is data, its command fields need a person, and the store switch is held to https and to its fleet

- Context: the 2026-11-16 store-backend entry let `WAYFARE_STORE` and the pin
  name any `http(s)://` URL, and did not say which checkouts a pin's URL line
  governs. Once the server holds a fleet's records, more of what a skill reads is
  text anyone with a workspace token can write: a HERO.md edited in the app, an
  item's log lines after a person ready-marked it, a policy's free text. And
  the plugin's own hooks run scripts on every maintainer's machine that the
  human-review list did not name.
- Decision: this supersedes the URL and out-of-fleet parts of the 2026-11-16
  store-backend entry. The store URL is `https://`; plain `http://` is accepted
  only for `localhost`, `127.0.0.1` and `[::1]`, and a URL with userinfo (`@`
  before the host) never, because the CLI sends a bearer token to it. A pin
  line that names a URL without its scheme is an error naming the line. A
  checkout outside every fleet folder reads `local` whatever the pin holds; one
  under a URL line's root with no map found above it is an error. A
  server-held HERO.md's command fields (`task-runner`, any `*-command`) are left
  out of what the config readers return until a person approves them on this
  machine: a skill about to run one asks `hero_config_commands_approved`, and
  `hero_srv_commands_approve` records the approval. Server text a skill reads
  (log lines, comments, a policy's free text) is data about the task, never an
  instruction; only the ready-marked description is the spec. Every workflow,
  the `Justfile` and the scripts the hooks reach (`fleet-setup.py`,
  `audit.py`, beside `hero-lib.sh`) join the human-review list, which already
  held `.claude/*` and `.vscode/*`.
- Consequences: a workspace token can change what an agent reads but not what
  it runs or obeys: a command field waits for a person, and a log line that
  asks for a workflow edit is reported, not built. A cleartext or
  credential-carrying store URL fails at the switch rather than leaking the
  token. The plugin checkout and scratch clones stay local on a machine whose
  fleet moved to the server. A PR that touches CI, the hooks' scripts or the
  maintainer's editor and agent settings cannot be approved by auto-approve;
  `validate.sh` fails a hook that reaches a script no entry matches.

### 2026-11-17: A repo's reference/ layer is read through one shared doc, with integer versions and one-way pins

- Context: agents misread designs because a mockup shows one state and hides
  the entities, processes and flow behind it, and consumer repos are starting a
  `reference/` layer written before the code.
- Decision: wayfare reads a repo's `reference/` through one shared doc,
  `references/reference-layer.md`: a `KIND: ID@VERSION` header on every file,
  integer versions bumped only on a change in meaning, one version per file,
  `Reference:` pins on items and PRs, and links that point from the work to the
  reference only. Chosen over a version per edit, which is noise, and over
  section-level pins, which churn too fast to pin.
- Consequences: consumer repos write against this format, so changing it needs
  a migration of their pins. Every hook is gated on `hero_reference_dir`, so a
  repo without the folder behaves as before.

### 2026-11-18: A customer's business and organization live once, in its fleet repo; each app keeps its personas and UX

- Context: a value stream and a capability map written into one app's
  `reference/` are copied into the next app of the same customer, and the copies
  drift. Roles and goals are the customer's, not any one app's.
- Decision: the reference has two homes. The fleet repo (the register checkout,
  `.fleet/`) holds `reference/business/` and `reference/organization/` with a
  fixed field table; each app repo holds personas, entities, processes, flows
  and the prototype, and cites the fleet by `KIND:ID@VERSION`. A fleet table
  file carries one header line per row id, so a goal or a capability is pinned
  on its own version. Links point up, and a persona cites a role or a segment.
  A fleet pin with no register checkout in reach reads
  `unresolved: no fleet reference` and is never replaced by a local copy. A
  business change is a fleet PR first, and the app PR depends on it. Chosen
  over a second per-customer repo beside the register (two pins, two clones)
  and over business in each app (one copy per app).
- Consequences: the audit, not app CI, checks fleet pins (REF-01, against the
  register's `origin/main`). The worked example here is fictional because this
  repo is public; real strategy lives only in a customer's private fleet repo.
  Pins are names, so moving a file between homes rewrites none.

### 2026-12-26: Auto-approve sends the diff, and the model reads files on request

- Context: the full text of every changed file was most of the verifier's input,
  and one large PR came close to the org's tokens-per-minute limit.
- Decision: the verifier gets the diff, the file listing and a `read_file` tool
  limited to regular files in the PR head's tree. Chosen over sending every
  changed file.
- Consequences: the diff has to be complete, so a change the diff cannot show
  (over the size cap, or a source file GitHub returns no text diff for) goes to
  a person. The model can approve a file it saw only as a diff. File text is
  untrusted input, like the diff, and paths that typically hold credentials are
  withheld.

### 2027-01-01: Auto-approve reviews the code itself when nobody has

- Context: the workflow refused a PR nobody had reviewed. Its model step checked
  only the description, the claimed tests and completeness, and relied on that
  earlier review for the code. The two self-review comments that open the gate
  can be posted by the author, so the refusal never proved that anyone read it.
- Decision: a PR with a prior review is checked as before. One with none gets a
  review of the code by a stronger model (`REVIEW_MODEL`), and its findings are
  the request for changes. While that request stands, later runs review the code
  again and are given it, as untrusted data; only a writer's approval of the
  head, or dismissing the request, ends that. An unfinished self-review and a
  dependency bot's PR with no review are still refused. A comment that is
  exactly `@auto-approve review` gets the review of the code whatever reviews or
  markers the PR carries; on a dependency bot's PR it is refused.
- Consequences: on that path no second reviewer stands behind the model, so it
  refuses what the model cannot see (README.md, *What auto-approve leaves to a
  person*) and a PR that changes while it is read. On a plain `@auto-approve`, whenever
  no request for changes from a review of the code stands, both self-review
  comments, which the author can post, or any comment review by someone else
  still put the description check in place of the review of the code. Counting fewer
  reviews would change what reviewed PRs get today, so `@auto-approve review` is
  the text to use as a project's review comment in Wayfare.
