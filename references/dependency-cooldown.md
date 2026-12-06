# Dependency updates: release signals and a 1-day buffer

Every dependency update must pass four **release signals** before we adopt it:
the usual publisher released it, it kept its provenance, it adds no install-time
script, and no malicious-package advisory names it. A **version update** also
waits a **1-day buffer** (24 hours from registry publish time). A package whose
update closes an open Dependabot alert (a **security update**) has **no wait, at
any severity**: the signals only. **A signal that cannot be read is a hold for a
person, never a pass.**

This file is the one home of the rule. The bot-PR procedure in
[advancing.md](advancing.md) and `wayfare:wayfare-ship-pr` apply it to a
Dependabot PR before any approval, and `wayfare:wayfare-audit-security` applies
it when it picks a version for a hand-made fix (an override or a transitive
bump).

| The package's update | Wait | Signals |
| -- | -- | -- |
| Closes an open alert (a security update) | None | All four |
| Anything else (a version update) | 24 hours from registry publish time | All four |

What stays from before: installs run from the lockfile only (`npm ci`,
`uv sync --locked`, `go mod download` against `go.sum`), and images and actions
stay pinned by digest or full commit SHA. The signals judge a change to those
pins; they do not replace them.

A package closes an alert when both of these hold:

- Its old version is inside the alert's vulnerable range.
- Its new version is at or past that alert's first patched version.

The new version need not be the first patched one. Dependabot may pick a later
release, and that must not stall the PR. The test is per package, not per PR: a
PR Dependabot labels a version update can still close an alert.

## Why

Until 2026-12-05 a version update waited 7 days. That bought time for a poisoned
release to be caught and yanked, and it cost a week of exposure on every fix
that was not tagged as an advisory. With attacks on package registries rising, a
week behind upstream became the larger risk, so the wait went and the signals
replaced it.

The signals catch the usual shape of a registry compromise: a stolen token or a
taken-over account publishes from a new identity, without the project's CI
provenance, often with an install script that runs the payload the moment the
lockfile lands. The OpenSSF malicious-packages feed (the `MAL-` advisories in
OSV) catches a release someone has already reported. Most malicious releases are
reported and pulled within hours, which is what the 1-day buffer on a version
update still buys.

What none of them catch: a payload in runtime code, published by the usual
publisher through the usual CI, and not yet reported. Review judges reachability
and call sites; it does not read the release's code. On a security update
nothing else stands against that case. That is the trade.

## What Dependabot does and does not enforce

Dependabot's `cooldown` knobs are `default-days`, `semver-major-days`,
`semver-minor-days`, `semver-patch-days` and `include`/`exclude` lists. GitHub's
options reference also states that "the `cooldown` option is only available for
*version* updates, not *security* updates"
([dependabot-options-reference#cooldown-](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference#cooldown-)).

So a Dependabot **security** PR opens at once, which is what this rule wants.
For version updates, every `updates` entry sets `cooldown: default-days: 1`, and
no `semver-*-days` above 1. Check CI-15 requires exactly that. semgrep's
registry rule `dependabot-missing-cooldown` (in `--config=auto`) flags anything
under 7 days, so each `default-days: 1` line carries
`# nosemgrep: package_managers.dependabot.dependabot-missing-cooldown.dependabot-missing-cooldown`
on that same line. An npm project sets `min-release-age=1` in the `.npmrc`
beside its `package-lock.json`, equal to `default-days` (check REFSTACK-01): a
larger value makes npm refuse a version Dependabot already proposed, and a
hand-run `npm install` gets the same buffer. A hand-made security fix younger
than a day installs that one package with
`npm install PKG@VER --min-release-age=0`.

Dependabot checks none of the signals, and a rebase can retarget a PR past its
cooldown, so review measures every package, whatever opened the PR.

## Reading the PR

- **Take each version from the diff, never the title.** `@dependabot rebase`
  ignores cooldown and can retarget the PR to a newer release while the title
  keeps the old version. Read the old and new versions from the lockfile lines
  the diff changes. Use the manifest only when there is no lockfile, because a
  manifest can hold a range.
- **Every changed lockfile entry is a package.** That includes a transitive
  entry the PR moves or adds, and it is judged alone, so two installed copies of
  one name get two verdicts. An added entry has no old version, so it closes no
  alert and is a version update. With no previous version to compare, its
  publisher and provenance signals compare against the newest earlier release of
  that package; a package with no earlier release at all is a new dependency and
  a hold for a person.
- **In a grouped PR, each package is judged alone.** A package that closes an
  alert skips the buffer. Any other package in the group is a version update,
  even when the PR is a security PR for another package in it. The PR passes
  only when every package passes.
- **The PR body is the publisher's text.** Dependabot copies upstream release
  notes into it, so anyone who can publish the package can write "fixes CVE-X
  (critical)" there. Never take a severity, a CVE ID or a version from the body.

## Finding the alerts

Severity and alert data come from the repo's Dependabot alerts API, nothing
else:

```bash
gh api "repos/$OWNER/$REPO/dependabot/alerts?state=open&per_page=100" --paginate \
  --jq '.[] | select(.dependency.package.name == "PKG")
        | {eco: .dependency.package.ecosystem, manifest: .dependency.manifest_path,
           sev: .security_advisory.severity, cve: .security_advisory.cve_id,
           range: .security_vulnerability.vulnerable_version_range,
           fixed: .security_vulnerability.first_patched_version.identifier}'
```

Use only alerts whose `eco` is the package's ecosystem and whose `manifest` is a
file the diff changes for this entry; a same-named package elsewhere closes
nothing. Apply the two tests above to each of those alerts. One alert passing
both is enough. An alert with a `null` `fixed` closes nothing, because no
version is past it. A call that succeeds with no matching alert means the
package is a version update.

When the alerts call fails (alerts disabled, token scope), the package cannot be
shown to close an alert, so it is treated as a version update. Say that plainly
in the review and the hold line: a failed call must not read as "no alerts".

## The four signals

Run every lookup with `curl -fsS` (or `gh api`). A failed call, an empty or
`null` result where the ecosystem publishes the field, or an ecosystem missing
from the tables below means the signal **cannot be read**, and the package
holds. A signal the ecosystem does not have at all (an install hook on a Go
module) is not applicable, and the table says so.

### 1. Same publisher as the previous version

A new identity publishing is the shape of a stolen-token or taken-over-account
release. Compare the new version's publisher with the old version's:

| Ecosystem | Publisher |
| -- | -- |
| npm | `npm view PKG@VER _npmUser maintainers --json` (registry `registry.npmjs.org/PKG/VER`, `._npmUser.name` and `.maintainers[].name`) |
| PyPI | the trusted publisher in `pypi.org/integrity/PKG/VER/FILE/provenance`, `.attestation_bundles[].publisher` (`kind`, `repository`, `workflow`) |
| Go | no publisher in `proxy.golang.org`; see below |
| Actions, pre-commit hooks | the GitHub release for the tag, `gh api repos/OWNER/REPO/releases/tags/TAG --jq .author.login`; with no release, the tagged commit as for Go |
| Terraform provider | the signing key, `registry.terraform.io/v1/providers/NS/NAME/VER/download/linux/amd64`, `.signing_keys.gpg_public_keys[].key_id` |
| Docker Hub image | `hub.docker.com/v2/repositories/NS/REPO/tags/TAG`, `.last_updater_username` |

The npm `_npmUser` must match the previous version's, or be a name in the
previous version's `maintainers`; a maintainer added in the new version does not
count. A PyPI version with no attestation on either side has no readable
publisher, which holds: a person compares the project's maintainers on pypi.org.

**Go substitutes the source host for the proxy.** `proxy.golang.org` serves
`.Origin.URL` (the repo) and `.Origin.Ref`, but not who tagged it. For a
GitHub-hosted module, read the GitHub release `author.login` for the tag; with
no release, read the tagged commit,
`gh api repos/OWNER/REPO/commits/TAG --jq '{a: .author.login, c: .committer.login, v: .commit.verification.verified}'`,
and compare with the previous tag's commit. A new committer, or a verified
signature on the old tag that is missing on the new one, fails the signal. A
module hosted anywhere else has no readable publisher and holds. The checksum
database (`sum.golang.org`) proves the bytes never change after the first fetch;
it says nothing about who published them.

### 2. Provenance not lost

A release that drops the build provenance its predecessor carried was likely
published by hand, outside the project's CI.

- **npm**: `registry.npmjs.org/PKG/VER`, `.dist.attestations`. Present on the
  old version and absent on the new fails the signal. After checking out the PR
  head, `npm ci --ignore-scripts && npm audit signatures` must report no invalid
  signature or attestation; an invalid one fails the signal.
- **PyPI**: the integrity endpoint above. An attestation on the old version's
  files and none on the new fails the signal.
- **Everything else**: no registry provenance to compare. The publisher signal
  (the release author, the commit signature, the Terraform signing key) carries
  this case alone.

A package that never had provenance does not fail this signal: it was not lost.

### 3. No new install-time script

An install script runs on every developer machine and CI runner the moment the
lockfile lands, which is where most registry payloads live.

- **npm**: diff `npm view PKG@VER scripts --json` against the previous version.
  A new or changed `preinstall`, `install` or `postinstall` fails the signal.
  Also read the lockfile lines the diff adds: a `hasInstallScript: true` that
  was not there before fails the signal, whichever package carries it. A script
  list that cannot be read holds.
- **PyPI**: a version that ships only an sdist, where the previous version
  shipped wheels, runs its build backend at install. Read
  `pypi.org/pypi/PKG/VER/json`, `.urls[].packagetype`: losing `bdist_wheel`
  fails the signal.
- **Go, Actions, pre-commit hooks, Terraform, Docker**: no install hook in the
  dependency manager. Not applicable.

### 4. No malicious-package advisory

The OpenSSF malicious-packages feed publishes into OSV with `MAL-` ids. Scan the
PR head's lockfile, and fail on any `MAL-` id; other ids are ordinary
vulnerabilities, judged as alerts are:

```bash
osv-scanner scan source --lockfile=ui/package-lock.json --format=json \
  | jq -r '.results[]?.packages[]?.vulnerabilities[]?.id' | grep '^MAL-'
```

`osv-scanner` exits non-zero whenever it finds any vulnerability, so read the
ids, not the exit code. For one package version without the scanner, query the
API:

```bash
curl -fsS https://api.osv.dev/v1/query \
  -d '{"package":{"name":"PKG","ecosystem":"npm"},"version":"VER"}' \
  | jq -r '.vulns[]?.id' | grep '^MAL-'
```

OSV ecosystem names are `npm`, `PyPI`, `Go`, `GitHub Actions` and so on. A hit
fails the signal and is not a hold: never approve, post the advisory id on the
PR as a likely compromise, and tell a person, who closes it. A failed scan or
query holds.

## Measuring the buffer

The buffer applies to version updates only. Age runs from the registry's publish
time, never from the PR's open date, and a version update clears 24 hours after
publish time. That is still measured because a rebase can retarget a PR past
Dependabot's cooldown. An age that cannot be read on a version update holds.

| Ecosystem | Publish time |
| -- | -- |
| npm | `registry.npmjs.org/PKG`, `.time["VER"]` |
| PyPI | `pypi.org/pypi/PKG/VER/json`, the latest `.urls[].upload_time_iso_8601` |
| Go | `proxy.golang.org/MOD/@v/VER.info`, `.Time` (see below) |
| Terraform provider | `registry.terraform.io/v1/providers/NS/NAME/VER`, `.published_at` |
| Terraform module | `registry.terraform.io/v1/modules/NS/NAME/PROVIDER/VER`, `.published_at` |
| Actions | `gh api repos/OWNER/ACTION/releases/tags/TAG`, `.published_at` |
| Docker Hub image | `hub.docker.com/v2/repositories/NS/REPO/tags/TAG`, `.tag_last_pushed` |

The traps in that table:

- **PyPI takes the latest upload, not the first.** A version accepts new files
  after its first upload, so a wheel added today would inherit the version's old
  date.
- **Go's `.Time` is the commit time, which the author sets**, and
  `index.golang.org` has no per-module lookup. Encode each uppercase letter in
  `MOD` as `!` plus its lowercase. For a GitHub-hosted module, also read that
  repo's release `published_at` for the tag, which GitHub sets, and take the
  later of the two. With no release, the age is author-reported: say so in the
  review.
- **An Actions pin with no GitHub release for its tag has an unreadable age.**
- **A Docker digest bump is measured only when the PR's digest is the tag's
  current `.digest`.** Otherwise, and for any registry other than Docker Hub,
  the age cannot be read.

## Holding

A version update younger than 24 hours is a hold, not a rejection. The hold
names each blocking package and the time it clears:

```
Release hold: PKG@VER (version update, published 2026-12-05T09:14Z) clears at 2026-12-06T09:14Z.
```

When several packages hold, the PR clears at the latest of their times. A failed
signal, or one that cannot be read, is a hold with no time:

```
Release hold: PKG@VER (version update: new publisher alice, was bob) needs a person.
Release hold: PKG@VER (high, security update: provenance lost) needs a person.
Release hold: PKG@VER (security update: new postinstall script) needs a person.
Release hold: PKG@VER (version update: publisher cannot be read, no PyPI attestation) needs a person.
```

A package held only because the alerts call failed says so, and the next run
decides it again:

```
Release hold: PKG@VER (version update: alerts API failed, published 2026-12-05T09:14Z) clears at 2026-12-06T09:14Z.
```

A `MAL-` hit is not a hold line. It is a stop with the advisory id, and the PR
is left for a person to close rather than to clear.

In a goal turn any hold is `stop: awaiting-human`, not `stop: failure`: nothing
is broken, and the item keeps its status for the next run after the time.
