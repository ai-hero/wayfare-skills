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

`scripts/bump_check.py --repo DIR PR ...` applies this file to Dependabot PRs
and prints each hold line, except the npm signature check, which needs an
install. A change to a rule here changes that script too.

## Why

Until 2026-12-05 a version update waited 7 days. That bought time for a poisoned
release to be caught and yanked, and it cost a week of exposure on every fix
that was not tagged as an advisory. With attacks on package registries rising, a
week behind upstream became the larger risk, so the wait went and the signals
replaced it.

The signals catch the usual shapes of a registry compromise: a release from a
new identity, a hand publish that drops the project's CI provenance, and a new
install script that runs the payload the moment the lockfile lands. The OpenSSF
malicious-packages feed (the `MAL-` advisories in OSV) catches a release someone
has already reported. Most malicious releases are reported and pulled within
hours, which is what the 1-day buffer on a version update still buys.

What none of them catch: a payload in runtime code, published by the usual
publisher through the usual CI, and not yet reported. A stolen npm token
publishes as the real maintainer, so on a package that never had provenance the
publisher and provenance signals both pass it; a changed install script body
behind an unchanged `postinstall` line passes signal 3. Only the `MAL-` feed
and, on a version update, the buffer stand against those. Review judges
reachability and call sites; it does not read the release's code. On a security
update nothing else stands against that case. That is the trade.

The rule fails safe, so it holds often: every PyPI release without attestations,
every Go module whose tags are unsigned or hosted off both GitHub and
`go.googlesource.com`, every pin with no GitHub release, and every package new
to the lockfile needs a person. That cost is intended.

On 2026-12-06 four recurring holds became passes, each for a check a script can
make, after a fleet-wide run held about 90 Dependabot PRs on the same handful of
causes: a move to npm trusted publishing whose provenance names the package's
own repo and a commit on its default branch, an Actions release from a
GitHub-signed, reviewed merge on the default branch, a Go module on the Go
project's own host or behind a vanity path that resolves to the same GitHub repo
as before, and a same-tag digest rebuild of a Docker Official Image. Each is
written into the signal it changes, below. None of them touches the
new-dependency hold or the PyPI hold, which are where a malicious package would
get in or where the signal says nothing either way.

## What Dependabot does and does not enforce

Dependabot's `cooldown` knobs are `default-days`, `semver-major-days`,
`semver-minor-days`, `semver-patch-days` and `include`/`exclude` lists. GitHub's
options reference also states that "the `cooldown` option is only available for
*version* updates, not *security* updates"
([dependabot-options-reference#cooldown-](https://docs.github.com/en/code-security/dependabot/working-with-dependabot/dependabot-options-reference#cooldown-)).

So a Dependabot **security** PR opens at once, which is what this rule wants.
For version updates, every `updates` entry sets `cooldown: default-days: 1`, and
each `semver-*-days` either absent or exactly 1. Check CI-15 requires exactly
that. semgrep's registry rule `dependabot-missing-cooldown` (in `--config=auto`)
flags anything under 7 days, so each `default-days: 1` line carries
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
  alert and is a version update. An added entry whose name the old lockfile does
  not hold at all is a new dependency and a hold for a person: comparing it with
  its own earlier release would trust whoever published that release. An added
  second copy of a name already in the lockfile compares with that copy. A copy
  that moves up to a version already in the lockfile is judged like any update,
  against the version it replaces.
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
`null` result where the ecosystem publishes the field (signal 2 names the one
exception), or an ecosystem missing from the tables below means the signal
**cannot be read**, and the package holds. A signal the ecosystem does not have
at all (an install hook on a Go module) is not applicable, and the table says
so.

Check each call's status before reading its output, at every signal. Empty
output is a valid answer for several of them (no scripts, no attestation, no
wheel), so two failed lookups would compare equal and read as a pass;
`npm view --json` also prints its `{"error": ...}` object on stdout. A call that
did not succeed is a signal that cannot be read.

### 1. Same publisher as the previous version

A new identity publishing is the shape of a stolen-token or taken-over-account
release. Compare the new version's publisher with the old version's:

| Ecosystem | Publisher |
| -- | -- |
| npm | `npm view PKG@VER _npmUser maintainers --json` (registry `registry.npmjs.org/PKG/VER`, `._npmUser.name` and `.maintainers[].name`) |
| PyPI | the trusted publisher in `pypi.org/integrity/PKG/VER/FILE/provenance`, `.attestation_bundles[].publisher` (`kind`, `repository`, `workflow`), read for every file in `.urls[]` |
| Go | no publisher in `proxy.golang.org`; see below |
| Actions, pre-commit hooks | the GitHub release for the tag, `gh api repos/OWNER/REPO/releases/tags/TAG --jq .author.login`; with no release, the tagged commit as for Go |
| Terraform module | the module's GitHub source repo (`.source` from `registry.terraform.io/v1/modules/NS/NAME/PROVIDER/VER`), then the tag as for Actions |
| Terraform provider | the signing key, `registry.terraform.io/v1/providers/NS/NAME/VER/download/linux/amd64`, `.signing_keys.gpg_public_keys[].key_id` |
| Docker Hub image | `hub.docker.com/v2/repositories/NS/REPO/tags/TAG`, `.last_updater_username` |

The npm `_npmUser` must match the previous version's, or be a name in the
previous version's `maintainers`; a maintainer added in the new version does not
count. A package that moves to npm trusted publishing shows the CI identity
`GitHub Actions` as `_npmUser`. Only that exact `_npmUser.name` takes this
exception; any other new name fails as above. It passes when the new version
carries a provenance attestation whose SLSA predicate (fetched from
`.dist.attestations.url`) meets both of these:

- Its source repository is the one the old version names: the old version's own
  provenance when it had one, otherwise its `.repository.url`, on `github.com`.
  Compare `OWNER/REPO` case-insensitively after dropping a `git+` prefix and a
  `.git` suffix. An old version that names no repository holds.
- Its source commit (`resolvedDependencies[].digest.gitCommit`) is on that
  repo's default branch, by the `compare` test given for Actions below. Trusted
  publishing trusts a workflow file, not a branch, so a stolen push token can
  publish from a branch of the real repo; only the commit shows it was merged.

Any other repository, a commit off the default branch, no attestation, or a
failed call holds for a person. Docker Hub keeps only the tag's current updater:
on a tag bump compare it with the old tag's. On a digest bump of the same tag
there is no earlier updater to read, so the signal cannot be read and holds,
except on a Docker Official Image (Docker Hub's `library/` namespace, which a
bare `FROM node` means; `library/` on any other registry is anyone's): those are
built only by Docker's official-images pipeline from
`docker-library/official-images`, so a same-tag rebuild there passes this
signal, and the buffer below still measures it. A PyPI version with no
attestation on either side has no readable publisher, which holds: a person
compares the project's maintainers on pypi.org.

**Go substitutes the source host for the proxy.** `proxy.golang.org` serves
`.Origin.URL` (the repo) and `.Origin.Ref`, but not who tagged it. For a
GitHub-hosted module, read the GitHub release `author.login` for the tag; with
no release, read the tagged commit,
`gh api repos/OWNER/REPO/commits/TAG --jq '{a: .author.login, c: .committer.login, v: .commit.verification.verified}'`,
and compare with the previous tag's commit. For an Actions or pre-commit pin in
an organization-owned repo, and for no other ecosystem (not a Go or Terraform
module), a different release author still passes when both the old and the new
pinned commit are ones GitHub itself signed (`.committer.login == "web-flow"`
and `.commit.verification.verified`), and the new pinned commit is on the
default branch (`gh api repos/OWNER/REPO/compare/DEFAULT...SHA --jq .status` is
`identical` or `behind`), and that commit is the merge of a pull request
(`gh api repos/OWNER/REPO/commits/SHA/pulls`, one with a `merged_at`) carrying
an `APPROVED` review (`gh api repos/OWNER/REPO/pulls/N/reviews`) from a login
other than the pull request's author. That shows the release came through the
repo's own reviewed merge flow, not a push from someone's machine. GitHub signs
every commit made on github.com, so `web-flow` alone also covers a stolen write
token committing through the web or the API, or merging its own pull request
where no review is required; the approval is what one stolen token cannot
supply. Organization membership is no test: the `actions` maintainers keep
theirs private. Anything else, or a failed call, holds. The logins come from
commit emails the pusher chooses, so they count only when both commits carry a
verified signature: an unverified commit on either side means the publisher
cannot be read and holds, and a different signer fails the signal. Actions and
pre-commit hooks with no release follow the same rule. The old commit is the SHA
the diff removes, never the old tag resolved now: anyone with write access can
move a tag onto a commit that qualifies.

The commit an Actions or pre-commit pin moves to must be the one its tag names
(`gh api repos/OWNER/REPO/commits/refs%2Ftags%2FTAG --jq .sha`). Any other
commit holds: the release was judged by its tag, and says nothing about it.

Judge a Go module by its `.Origin.URL`, never its module path, and first compare
it with the old version's: a changed or missing origin holds. Whoever controls a
vanity path's redirect can point it at a repo they own, where they are also the
previous tag's author, so the comparison is only meaningful inside the same
repo. A vanity path (`go.opentelemetry.io/*`, `google.golang.org/grpc`,
`go.mongodb.org/*`) whose `.Origin.URL` is a GitHub repo is GitHub-hosted and
follows the rule above. A module whose `.Origin.URL` is
`https://go.googlesource.com/NAME`, for module path `golang.org/x/NAME`, is the
Go project's own and passes this signal. The buffer still applies, measured from
the proxy's `.Time`. A module hosted anywhere else has no readable publisher and
holds. The checksum database (`sum.golang.org`) proves the bytes never change
after the first fetch; it says nothing about who published them.

### 2. Provenance not lost

A release that drops the build provenance its predecessor carried was likely
published by hand, outside the project's CI.

- **npm**: `registry.npmjs.org/PKG/VER`, `.dist.attestations`. Present on the
  old version and absent on the new fails the signal. After checking out the PR
  head, `npm ci --ignore-scripts && npm audit signatures` must report no invalid
  signature or attestation; an invalid one fails the signal.
- **PyPI**: the integrity endpoint above, for every file of each version. An
  attestation on the old version's files and any new file without one fails the
  signal. The endpoint answers 404 for a file with no attestation: here that
  reads as "no attestation", not as a failed call.
- **Everything else**: no registry provenance to compare. The publisher signal
  (the release author, the commit signature, the Terraform signing key) carries
  this case alone.

A package with no attestation on either version passes this signal: it was not
lost. That is the one case where an absent field is a pass rather than a field
that cannot be read.

### 3. No new install-time script

An install script runs on every developer machine and CI runner the moment the
lockfile lands, which is where most registry payloads live.

- **npm**: diff `npm view PKG@VER scripts --json` against the previous version.
  A new or changed `preinstall`, `install` or `postinstall` fails the signal.
  Also read the lockfile lines the diff adds: a `hasInstallScript: true` that
  was not there before fails the signal, whichever package carries it. A script
  list that cannot be read holds. The signal compares the script lines, not the
  file they run, so an existing `postinstall` keeps running new code each
  version; the repo's `allowScripts` allowlist (fleet check REFSTACK-22) is what
  decides which packages may run one at all.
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
LOCK=ui/package-lock.json   # each lockfile the diff changes: uv.lock, go.mod, ...
osv-scanner scan source --lockfile="$LOCK" --format=json > osv.json; RC=$?
[ "$RC" -le 1 ] && jq -e '.results | length > 0' osv.json > /dev/null \
  || { echo "UNREAD: osv-scanner rc=$RC on $LOCK"; exit 2; }
jq -r '.results[].packages[]?.vulnerabilities[]?.id' osv.json | grep '^MAL-'
```

`osv-scanner` exits 1 when it finds any vulnerability and 0 when it finds none;
any other code, or an empty `.results` (a wrong path, an unparsed lockfile), is
a scan that did not run and holds. Only after that does an empty `grep` mean no
`MAL-` id. For one package version without the scanner, query the API, again
checking the call before reading the ids:

```bash
curl -fsS https://api.osv.dev/v1/query \
  -d '{"package":{"name":"PKG","ecosystem":"npm"},"version":"VER"}' > q.json \
  && jq -e 'type == "object"' q.json > /dev/null \
  || { echo "UNREAD: OSV query failed"; exit 2; }
jq -r '.vulns[]?.id' q.json | grep '^MAL-'
```

A response with a `next_page_token` has more ids: repeat the query with that
`page_token` until none comes back. OSV ecosystem names are `npm`, `PyPI`, `Go`,
`GitHub Actions` and so on. A hit fails the signal and is not a hold: never
approve, post the advisory id on the PR as a likely compromise, and tell a
person, who closes it. A failed scan or query holds.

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
| Actions, pre-commit hooks | `gh api repos/OWNER/REPO/releases/tags/TAG`, `.published_at` |
| Docker Hub image | `hub.docker.com/v2/repositories/NS/REPO/tags/TAG`, `.tag_last_pushed` |

The traps in that table:

- **PyPI takes the latest upload, not the first.** A version accepts new files
  after its first upload, so a wheel added today would inherit the version's old
  date.
- **Go's `.Time` is the commit time, which the author sets**, and
  `index.golang.org` has no per-module lookup. Encode each uppercase letter in
  `MOD` as `!` plus its lowercase. For a GitHub-hosted module, also read that
  repo's release `published_at` for the tag, which GitHub sets, and take the
  later of the two. With no release, the age is author-reported, so on a version
  update it cannot be read and holds. A `golang.org/x/*` module on
  `go.googlesource.com` is the exception: `.Time` is taken as its age. That is
  the tagged commit's time, not the tag's, so it can read older than the
  release; the buffer there measures how long the code has been on the Go
  project's branch, not how long the version has been out.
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
signal other than a `MAL-` hit, or a signal that cannot be read, is a hold with
no time. The severity is included when the package closes an alert:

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
is left for a person to close rather than to clear:

```
Release stop: PKG@VER (MAL-2026-1234) likely compromised; a person closes this PR.
```

In a goal turn any hold, and a `MAL-` stop, is `stop: awaiting-human`, not
`stop: failure`: nothing in the repo is broken, and the item keeps its status
for the next run after the time.
