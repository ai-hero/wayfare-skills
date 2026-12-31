#!/usr/bin/env bash
# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.

# Offline regression table for scripts/bump_check.py and scripts/lock_merge.mjs,
# the two checks wayfare-ship-dependabot runs on a Dependabot PR.
#
# Usage: bash scripts/ship-dependabot.test.sh

set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
command -v uv >/dev/null || { echo "ship-dependabot.test.sh: uv missing (https://docs.astral.sh/uv/)"; exit 1; }
command -v node >/dev/null || { echo "ship-dependabot.test.sh: node missing"; exit 1; }
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

cat > "$T/bump.py" <<'PY'
# /// script
# requires-python = ">=3.12"
# dependencies = ["packaging==26.0"]
# ///
import base64, datetime, difflib, importlib.util, json, sys

spec = importlib.util.spec_from_file_location("bump_check", sys.argv[1])
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)
for url in ("file:///etc/hosts", "http://registry.npmjs.org/a"):
    try:
        b.get(url)
        raise SystemExit(f"get() opened {url}")
    except b.Unread:
        pass

OLD = "2020-01-01T00:00:00Z"
FRESH = datetime.datetime.now(datetime.timezone.utc).isoformat()


def ver(user="alice", att=False, **kw):
    dist = {"attestations": {"url": "https://att"}} if att else {}
    return {"_npmUser": {"name": user}, "maintainers": [{"name": "alice"}, {"name": "bob"}], "dist": dist, **kw}


def npm(old, new, *flags):
    b.get = lambda url, data=None: {"versions": {"1.0.0": old, "1.0.1": new}, "time": {"1.0.1": OLD}}
    return b.npm("pkg", "1.0.0", "1.0.1", *flags)[0]


assert npm(ver(), ver()) == []
assert npm(ver(), ver("bob")) == [], "a listed maintainer passes"
assert npm(ver(), ver("mallory")), "a new publisher holds"
assert npm(ver(), ver("GitHub Actions")), "trusted publishing without an attestation holds"
assert npm(ver(att=True), ver()) == ["provenance lost"]
assert npm(ver(), ver(scripts={"postinstall": "x"})), "a new install script holds"
assert npm(ver(), ver(scripts={"test": "x"})) == [], "a test script is not an install script"
assert npm(ver(), ver(), "sha512-x"), "an integrity the registry does not publish holds"
assert not b.age_ok(b.ts(FRESH)) and b.age_ok(b.ts(OLD))

alert = {
    "dependency": {"package": {"name": "semver", "ecosystem": "npm"}, "manifest_path": "ui/package-lock.json"},
    "security_vulnerability": {
        "vulnerable_version_range": ">= 6.0.0, < 6.3.2",
        "first_patched_version": {"identifier": "6.3.2"},
    },
    "security_advisory": {"severity": "medium"},
}
c = lambda *a: b.closes([alert], *a)
assert c("npm", "ui/package-lock.json", "semver", "6.3.1", "6.3.2") == "medium"
assert c("npm", "ui/package-lock.json", "semver", "6.3.0", "6.3.1") is None, "below the fix closes nothing"
assert c("npm", "ui/package-lock.json", "semver", "7.0.0", "7.0.1") is None, "outside the range closes nothing"
assert c("npm", "e2e/package-lock.json", "semver", "6.3.1", "6.3.2") is None, "another manifest closes nothing"
assert b.closes(None, "npm", "ui/package-lock.json", "semver", "6.3.1", "6.3.2") is None

# Each case is one file's old and new text: (packages found, holds, reads).
S = [c * 40 for c in "abc"]
D256 = [f"sha256:{c * 64}" for c in "ab"]


def look(path, old, new, status=("100644", "100644", "M")):
    def git(*a):
        if a[0] == "show":
            return old if a[1].startswith("BASE:") else new
        out = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, *(z.split("\n") for z in (old, new)), False).get_opcodes():
            if tag != "equal":
                out += ["@@ @@", *("-" + x for x in old.split("\n")[i1:i2]), *("+" + x for x in new.split("\n")[j1:j2])]
        return "\n".join(out)

    b.git = git
    d = b.read_file("BASE", "HEAD", status, path)
    return [(j[2], j[3], j[4], j[6]) for j in d.jobs], len(d.hold), len(d.read)


WF = ".github/workflows/x.yaml"
use = lambda repo, i, v, pre="- uses: ": f"{pre}{repo}@{S[i]} # {v}\n"
act = [("o/a", f"v1@{S[0]}", f"v2@{S[1]}", False)]
assert look(WF, use("o/a", 0, "v1"), use("o/a", 1, "v2")) == (act, 0, 0)
assert look(WF, use("o/a", 0, "v1"), use("evil/a", 1, "v2")) == ([], 1, 0), "a swapped repo"
assert look(WF, use("o/a", 0, "v1"), use("o/a", 1, "v2", "- run: evil # uses: "))[1:] == (1, 0), "a pin in a comment"
assert look(WF, use("o/a", 0, "v1"), use("o/a", 1, "v2") + "- run: evil\n")[1] == 1, "a surplus line"
assert look(WF, "", "run: evil\n", ("000000", "100644", "A"))[1] == 1, "a new workflow"
assert look("s.js", "", "x\n", ("000000", "100644", "A")) == ([], 0, 1), "a new source file is for a reader"
assert look("s.sh", "a\n", "a\n", ("100644", "100755", "M")) == ([], 0, 1), "a mode change"
assert look(WF, use("o/a", 0, "v1"), use("o/a", 1, "v2").strip() + "\r- run: evil\n")[1] == 1, "a hidden line break"
moved = use("o/a", 0, "v1")
assert look(WF, moved + "a\nb\n", "a\nb\n" + moved)[1], "a moved step"
for f in "action.yml .gitlab-ci.yml Containerfile dev-requirements.txt Cargo.toml .tool-versions Justfile setup.py".split():
    assert look(f, "a\n", "b\n") == ([], 1, 0), f
assert look("vendor/x", "a", "b", ("160000", "160000", "M"))[1] == 1, "a submodule"
img = lambda n, i, v: f"FROM {n}:{v}@{D256[i]}\n"
assert look("Dockerfile", img("node", 0, "1"), img("node", 1, "2"))[0][0][0] == "node"
assert look("Dockerfile", img("node", 0, "1"), img("evil", 1, "2")) == ([], 1, 0)
hook = lambda i, v: f"- repo: https://github.com/o/hook\n  rev: {S[i]}  # frozen: {v}\n"
assert look(".pre-commit-config.yaml", hook(0, "v1.0.0"), hook(1, "v1.0.1")) == (
    [("o/hook", f"v1.0.0@{S[0]}", f"v1.0.1@{S[1]}", False)],
    0,
    0,
), "frozen: is not the version"


def entry(name, v, **kw):
    e = {"version": v, "resolved": f"https://registry.npmjs.org/{name}/-/{name}-{v}.tgz", "integrity": f"sha512-{v}"}
    return {k: x for k, x in {**e, **kw}.items() if x is not None}


L = "ui/package-lock.json"
lock = lambda **p: json.dumps({"packages": {k.replace("__", "/node_modules/"): v for k, v in p.items()}})
nm = lambda **p: json.dumps({"packages": {f"node_modules/{k.replace('__', '/node_modules/')}": v for k, v in p.items()}})
one = nm(a=entry("a", "1.0.0"))
assert look(L, one, nm(a=entry("a", "1.0.1"))) == ([("a", "1.0.0", "1.0.1", False)], 0, 0)
for why, bad in {
    "another tarball host": entry("a", "1.0.1", resolved="https://evil.test/a.tgz"),
    "another package's tarball": entry("a", "1.0.1", resolved="https://registry.npmjs.org/e/-/e-1.0.1.tgz"),
    "no integrity": entry("a", "1.0.1", integrity=None),
    "a git source": {"resolved": "git+ssh://git@github.com/evil/a.git#abc"},
    "a bundled flag no parent backs": entry("a", "1.0.1", inBundle=True, resolved="https://evil.test/a.tgz"),
    "a bundled flag with no source": {"version": "1.0.1", "inBundle": True},
    "a new hash at the same version": entry("a", "1.0.0", integrity="sha512-evil"),
}.items():
    assert look(L, one, nm(a=bad)) == ([], 1, 0), why
assert look(L, one, nm(a=entry("a", "1.0.0"), b__a=entry("a", "1.0.1")))[0] == [("a", "1.0.0", "1.0.1", True)]
assert look(L, one, nm(a=entry("a", "1.0.0"), new=entry("new", "1.0.0")))[0] == [("new", None, "1.0.0", True)]
pair = lambda x, y: nm(x__a=entry("a", x), y__a=entry("a", y))
assert look(L, pair("1.0.0", "1.0.1"), pair("1.0.1", "1.0.1")) == ([("a", "1.0.0", "1.0.1", False)], 0, 0), "one copy catches up"
NOTHING = ([], 0, 0)
assert look(L, pair("1.0.0", "1.0.1"), pair("1.0.0", "1.0.0")) == NOTHING, "a copy moved down is not judged"
assert look(L, pair("1.0.0", "2.0.0"), nm(a=entry("a", "1.0.0"))) == NOTHING, "copies collapsed to the older one"
assert look(L, pair("1.0.0", "2.0.0"), pair("2.0.0", "1.0.0")) == NOTHING, "a hoist swap"
d = b.Diff(L)
b.npm_lock(d, pair("1.0.0", "1.0.1"), pair("1.0.1", "1.0.1"))
assert d.jobs[0][5] == "sha512-1.0.1", "the hash goes to the registry check"
assert look(L, nm(a=entry("a", "1.0.0"), b=entry("b", "1.0.1")), nm(a={**entry("b", "1.0.1"), "name": "b"}, b=entry("b", "1.0.1"))) == NOTHING, "another package under this name"
host = entry("h", "1.0.0", bundleDependencies=["a"])
inner = {"version": "1.0.1", "inBundle": True}
assert look(L, nm(h=host, h__a={**inner, "version": "1.0.0"}), nm(h=host, h__a=inner)) == ([("a", "1.0.0", "1.0.1", False)], 0, 0)
two = nm(x__a=entry("a", "9.0.0"), y__a=entry("a", "10.0.0"))
more = nm(x__a=entry("a", "9.0.0"), y__a=entry("a", "10.0.0"), z__a=entry("a", "10.0.1"))
assert look(L, two, more)[0] == [("a", "10.0.0", "10.0.1", True)], "10 is newer than 9"

M = "ui/package.json"
man = lambda **kw: json.dumps(kw)
assert look(M, man(dependencies={"a": "^1.0.0"}), man(dependencies={"a": "^1.0.1"})) == ([], 0, 0)
assert look(M, man(overrides={"p": {"x": "1.0.0"}}), man(overrides={"p": {"x": "1.0.1"}})) == ([], 0, 0)
assert look(M, man(dependencies={"a": "npm:b@1.0.0"}), man(dependencies={"a": "npm:b@1.0.1"})) == ([], 0, 0)
assert look(M, man(dependencies={"a": "npm:b@1.0.0"}), man(dependencies={"a": "npm:evil@1.0.1"}))[1] == 1
assert look(M, man(dependencies={"a": "1.0.0"}), man(dependencies={"a": "github:evil/a"}))[1] == 1
assert look(M, man(overrides={"v": "2.0.0"}), man(overrides={})) == ([], 1, 0), "a removed override"
assert look(M, man(dependencies={"a": "1.0.0"}), man(dependencies={})) == ([], 0, 1), "a removed dependency"
assert look(M, man(scripts={}), man(scripts={"postinstall": "evil"}))[1] == 1

mod = "module m\ngo 1.26.0\nrequire (\n\tx.org/b v1.0.0\n)\n"
assert look("go.mod", mod, mod.replace("b v1.0.0", "b v1.0.1")) == ([("x.org/b", "v1.0.0", "v1.0.1", False)], 0, 0)
swap = mod.replace("b v1.0.0", "b v9.9.9") + "replace (\n\tx.org/b v1.0.0 => github.com/evil/b v1.0.0\n)\n"
assert look("go.mod", mod, swap) == ([("x.org/b", "v1.0.0", "v9.9.9", False)], 1, 0), "a replace cannot hide a bump"
assert look("go.mod", mod, mod.replace("1.26.0", "1.26.1")) == ([], 0, 2)
twice = mod.replace("\tx.org/b v1.0.0\n", "\tx.org/b v9.9.9\n\tx.org/b v1.0.0\n")
assert look("go.mod", mod, twice) == ([("x.org/b", "v1.0.0", "v9.9.9", False)], 1, 0), "a module required twice"
assert look("go.sum", "m v1 h1:a\n", "m v1 h1:evil\n")[1] == 1
assert look("go.sum", "m v1 h1:a\n", "m v1 h1:a\nm v2 h1:b\n") == ([], 0, 0)


def uv(*pk, u="https://files.pythonhosted.org"):
    return "".join(
        f'[[package]]\nname = "{n}"\nversion = "{v}"\nsource = {{ {s} }}\nwheels = [{{ url = "{u}/{n}-{v}.whl", hash = "{h}" }}]\n' for n, v, s, h in pk
    )


PYPI, EVIL = 'registry = "https://pypi.org/simple"', 'registry = "https://evil.test/simple"'
assert look("uv.lock", uv(("p", "1", PYPI, "a"), ("p", "3", PYPI, "c")), uv(("p", "2", PYPI, "b"), ("p", "3", PYPI, "c")))[
    0
] == [("p", "1", "2", False)]
assert look("uv.lock", uv(("p", "1", PYPI, "a")), uv(("p", "2", EVIL, "b"))) == ([], 1, 0)
assert look("uv.lock", uv(("p", "1", PYPI, "a")), uv(("p", "1", PYPI, "evil"))) == ([], 1, 0)
p1, p2 = ("p", "1", PYPI, "a"), ("p", "2", PYPI, "b")
assert look("uv.lock", uv(p1), uv(p2, u="https://evil.test")) == ([], 1, 0), "another file host"
assert look("uv.lock", uv(p1), uv(p1, u="https://evil.test")) == ([], 1, 0), "a file moved to another host"
assert look("uv.lock", uv(p1), uv(p1).replace("wheels", "x = 1\nwheels") + uv(p2))[0] == [("p", "1", "2", True)]
pj = lambda dep, cov=90: f'[project]\nname = "m"\ndependencies = ["{dep}"]\n[tool.coverage]\nfail_under = {cov}\n'
assert look("pyproject.toml", pj("p>=1"), pj("p>=2")) == ([], 0, 0)
assert look("pyproject.toml", pj("p>=1"), pj("evil>=2"))[1] == 1
assert look("pyproject.toml", pj("p>=1"), pj("p @ https://evil.test/p.whl"))[1] == 1
assert look("pyproject.toml", pj("p>=1"), pj("p>=1", 0))[1] == 1, "a number that is no version"

# A hoist swap accounts for no override: the copy that moved up is not an update.
lo, m = b.Diff(L), b.Diff(M)
b.npm_lock(lo, pair("1.0.0", "2.0.0"), pair("2.0.0", "1.0.0"))
b.npm_manifest(m, man(overrides={"a": "2.0.0"}), man(overrides={"a": "1.0.0"}))
m.specs = None
b.reflected([lo, m], "HEAD")
assert any("override of a" in h for h in m.hold), m.hold

# reflected(): a manifest change needs its lockfile.
def manifest(path, lockfile, deps):
    d = b.Diff(path)
    b.npm_manifest(d, man(dependencies={"a": "1.0.0"}), man(dependencies=deps))
    b.git = lambda *a: lockfile if a[1] == "HEAD:package-lock.json" else None
    b.reflected([d], "HEAD")
    return len(d.hold)


root = lambda k, **deps: json.dumps({"packages": {k: {"dependencies": deps}}})
assert manifest("package.json", root("", a="1.0.1"), {"a": "1.0.1"}) == 0
assert manifest("sub/package.json", root("sub", a="1.0.1"), {"a": "1.0.1"}) == 0
assert manifest("package.json", root("", a="1.0.0"), {"a": "9.0.0"}) == 1
assert manifest("package.json", root("", a="1.0.0"), {"a": "1.0.0", "evil": "1.0.0"}) == 1
assert manifest("package.json", None, {"a": "1.0.1"}) == 1
for jobs, held in ((["v"], 0), (["w"], 1), ([], 1)):
    d, lk = b.Diff("ui/package.json"), b.Diff("ui/package-lock.json")
    b.npm_manifest(d, man(overrides={"p": {"v@1": "2.0.0"}}), man(overrides={"p": {"v@1": "1.0.0"}}))
    for n in jobs:
        lk.package("npm", n, "1.0.0", "1.0.1")
    b.git = lambda *a: root("")
    b.reflected([d, lk], "HEAD")
    assert len(d.hold) == held, f"an override changed beside {jobs}"
d = b.Diff("pyproject.toml")
d.moved = ["z"]
b.reflected([d], "HEAD")
assert len(d.hold) == 1
assert b.low("18-alpine", "22-alpine") and not b.low("22-alpine", "18-alpine")

sent = []
b.get = lambda url, data=None: (sent.append(json.loads(data)), {})[1]
b.mal("Action", "o/a/sub", "v2.0.0")
assert sent == [{"package": {"name": "o/a", "ecosystem": "GitHub Actions"}, "version": "2.0.0"}]

# judge(): what a job's signals come to.
T_OLD, T_NEW = b.ts(OLD), b.ts(FRESH)
job = ("npm", "ui/package-lock.json", "semver", "6.3.1", "6.3.2", None, False)
b.mal, b.npm = lambda *a: [], lambda *a: ([], T_NEW)
assert b.judge(job, [alert])["hold"] == [], "a security update has no wait"
assert b.judge(job, [])["hold"], "a version update waits a day"
assert b.judge((*job[:-1], True), [alert])["hold"], "an added copy closes no alert"
b.npm = lambda *a: ([], T_OLD)
assert b.judge(job, [])["hold"] == []
assert b.judge(("npm", "l", "a", "2.0.0", "1.0.0", None, False), [])["hold"] == ["a downgrade"]


def gone(*a):
    raise b.Unread("404")


b.npm, b.mal = gone, lambda *a: ["MAL-2026-1"]
assert b.judge(job, [])["hold"][0] == "MAL-2026-1", "a pulled release is still a stop"
b.npm, b.mal = (lambda *a: ([], T_OLD)), gone
assert b.judge(job, [])["hold"], "an unread feed holds"

# tagpub(): the pinned commit must be the tag's.
rel = {"author": {"login": "bot"}, "published_at": OLD}
b.gh = lambda path: rel if "/releases/" in path else {"sha": S[1], "commit": {"verification": {"verified": True}}}
assert b.tagpub("o/a", "v1", "v2", S[0], S[1], True)[0] == []
assert b.tagpub("o/a", "v1", "v2", S[0], S[2], True)[0], "a commit the tag does not name"
b.gh = lambda path: None if "/releases/" in path else {"sha": S[1], "commit": {"verification": {"verified": True}}}
assert b.tagpub("o/a", "v1", "v2", S[0], S[1])[0], "two unknown signers do not match"

# An update of one npm entry, judged and reported.
def verdict(when, alerts):
    b.npm, b.mal = (lambda *a: ([], b.ts(when))), lambda *a: []
    row = b.judge(("npm", L, "semver", "6.3.1", "6.3.2", "sha512-6.3.2", False), alerts)
    return b.report(1, "h", [row], [], [])


assert verdict(OLD, []) == "PASS"
assert verdict(FRESH, []) == "HOLD", "a young version update waits"
assert verdict(FRESH, [alert]) == "PASS", "closing an alert has no wait"
b.npm = lambda *a: ([], b.ts(OLD))
for old, new, down in (
    ("4.0.0", "4.0.0-next.3", True),
    ("1.0.0", "1.0.0-1", True),
    ("4.0.0-next.3", "4.0.0-next.2", True),
    ("4.0.0-next.9", "4.0.0-next.10", False),
    ("4.0.0-beta.2", "4.0.0-rc.1", False),
    ("4.0.0-next.3", "4.0.0", False),
    ("4.0.0", "4.1.0-next.1", False),
):
    held = b.judge(("npm", L, "a", old, new, "x", False), [])["hold"]
    assert held == (["a downgrade"] if down else []), (old, new, held)

ok = dict(n="a", o="1", v="2", hold=[], sev=None)
assert b.report(1, "h", [ok], [], []) == "PASS"
assert b.report(1, "h", [ok], [], ["s.js: x"]) == "REVIEW"
assert b.report(1, "h", [], [], ["s.js: x"]) == "HOLD", "nothing judged never passes"
assert b.report(1, "h", [{**ok, "hold": ["MAL-1"]}], ["x"], []) == "STOP"
print("bump_check ok")
PY

cat > "$T/lock.mjs" <<'JS'
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
const { broken, mergeLock, mergeManifest, prune } = await import(pathToFileURL(process.argv[2]).href);
const satisfies = (v, r) => v === r || r === "*";
const lock = (deps, rest) => ({ packages: { "": { dependencies: deps }, ...rest } });

const base = lock({ a: "1.0.0", b: "1.0.0" }, { "node_modules/a": { version: "1.0.0" }, "node_modules/b": { version: "1.0.0" } });
const head = lock({ a: "1.0.1", b: "1.0.0" }, { "node_modules/a": { version: "1.0.1" }, "node_modules/b": { version: "1.0.0" } });
const onto = lock({ a: "1.0.0", b: "2.0.0" }, { "node_modules/a": { version: "1.0.0" }, "node_modules/b": { version: "2.0.0" } });
mergeLock(onto, base, head);
assert.deepEqual(onto.packages[""].dependencies, { a: "1.0.1", b: "2.0.0" });
assert.equal(onto.packages["node_modules/a"].version, "1.0.1");
assert.equal(onto.packages["node_modules/b"].version, "2.0.0", "the base's newer version stays");

const newer = lock({ a: "3.0.0" }, { "node_modules/a": { version: "3.0.0" } });
mergeLock(newer, base, head);
assert.equal(newer.packages["node_modules/a"].version, "3.0.0", "a PR never lowers the base");

const stale = {
  "": { dependencies: { app: "1", keep: "1" } },
  "node_modules/app": { version: "1", dependencies: { core: "2" } },
  "node_modules/app/node_modules/core": { version: "1" },
  "node_modules/core": { version: "2" },
  "node_modules/keep": { version: "1", dependencies: { core: "1" } },
  "node_modules/keep/node_modules/core": { version: "1" },
  "node_modules/unused": { version: "1" },
  "packages/lib": { version: "1", devDependencies: { tool: "1" } },
  "node_modules/lib": { resolved: "packages/lib", link: true },
  "node_modules/tool": { version: "1" },
};
stale[""].dependencies.lib = "*";
prune(stale, satisfies);
assert.ok(!stale["node_modules/app/node_modules/core"], "a stale nested copy goes");
assert.ok(stale["node_modules/keep/node_modules/core"], "a nested copy that is needed stays");
assert.ok(!stale["node_modules/unused"], "an unreachable entry goes");
assert.ok(stale["packages/lib"] && stale["node_modules/tool"], "a workspace and its tools stay");
const merged = (onto, from, to) => {
  mergeManifest(onto, from, to);
  return onto;
};
const dep = (v) => ({ dependencies: { a: v } });
assert.deepEqual(merged(dep("2.0.0"), dep("1.0.0"), dep("2.0.0-beta.1")), dep("2.0.0"), "a prerelease is lower");
assert.deepEqual(merged(dep("2.0.0-rc.10"), dep("1.0.0"), dep("2.0.0-rc.9")), dep("2.0.0-rc.10"));
assert.deepEqual(merged({ dependencies: {} }, dep("1.0.0"), dep("1.0.1")), { dependencies: {} }, "a removal stays");
const over = (p) => ({ overrides: { p } });
assert.deepEqual(merged(over({ x: "1.0.0", y: "1.0.0" }), over({ x: "1.0.0" }), over({ x: "1.0.1" })), over({ x: "1.0.1", y: "1.0.0" }));
assert.deepEqual(broken(stale, satisfies), []);
delete stale["node_modules/core"];
assert.equal(broken(stale, satisfies).length, 1, "a dependency with no entry is reported");
console.log("lock_merge ok");
JS

# pr_worktree.sh on a real remote, with gh stubbed.
mkdir "$T/bin" "$T/home"
printf '#!/bin/sh\necho bot/bump\n' > "$T/bin/gh"
chmod +x "$T/bin/gh"
g() { git -c user.name=t -c user.email=t@t -c init.defaultBranch=main -c commit.gpgsign=false "$@"; }
wt() { (cd "$T/repo" && env -u GIT_DIR -u GIT_INDEX_FILE PATH="$T/bin:$PATH" HOME="$T/home" XDG_CACHE_HOME="$T/home" bash "$HERE/pr_worktree.sh" 7 2>&1); }
FAIL=0
check() { [ "$2" = "$3" ] || { echo "FAIL $1: expected [$2], got [$3]"; FAIL=1; }; }
(
  unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE
  g init -q --bare "$T/remote" && g clone -q "$T/remote" "$T/repo" && cd "$T/repo" || exit 1
  g commit -q --allow-empty -m base && g push -q origin HEAD:main
  g checkout -q -b bot/bump && echo 2 > v && g add v && g commit -q -m bump && g push -q origin bot/bump
  g checkout -q -B main origin/main && g branch -q -D bot/bump
) 2>/dev/null
DIR="$(wt)"
check "opens the PR's own branch" bot/bump "$(git -C "$DIR" branch --show-current)"
check "leaves the caller's branch alone" main "$(git -C "$T/repo" branch --show-current)"
(
  cd "$T/repo" && g commit -q --allow-empty -m newer && g push -q origin main
  g checkout -q --detach && g cherry-pick origin/bot/bump && g push -q -f origin HEAD:bot/bump && g checkout -q main
) >/dev/null 2>&1
check "a second run reuses it" "$DIR" "$(wt)"
check "and follows a rebased head" "$(git -C "$T/remote" rev-parse bot/bump)" "$(git -C "$DIR" rev-parse HEAD)"
(
  cd "$T/repo" && g checkout -q --detach origin/main && echo 3 > v && g add v && g commit -q -m retargeted
  g push -q -f origin HEAD:bot/bump && g checkout -q main
) >/dev/null 2>&1
check "a retargeted bump is not local work" "$DIR" "$(wt)"
(
  cd "$DIR" && g reset -q --hard origin/bot/bump
  g merge -q --no-ff --no-commit "$(g commit-tree -p origin/main -m side "origin/main^{tree}")"
  echo fix > m && g add m && g commit -q -m "merge with a fix"
) >/dev/null 2>&1
check "the merge has two parents" 2 "$(git -C "$DIR" rev-list --parents -1 HEAD | wc -w | awk '{print $1 - 1}')"
wt > /dev/null
check "stops on an unpushed merge" 1 "$?"
git -C "$DIR" reset -q --hard origin/bot/bump
(cd "$DIR" && echo x > f && g add f && g commit -q -m mine)
wt > /dev/null
check "stops on an unpushed commit" 1 "$?"
check "and keeps it" mine "$(git -C "$DIR" log -1 --format=%s)"
(cd "$T/repo" && g worktree remove --force "$DIR" && g branch -q -D bot/bump && g checkout -q bot/bump) 2>/dev/null
wt > /dev/null
check "stops when the branch is checked out elsewhere" 1 "$?"

(cd "$HERE" && uv run --no-config --quiet "$T/bump.py" "$HERE/bump_check.py" > "$T/out" 2>&1 && tail -1 "$T/out") || { cat "$T/out"; FAIL=1; }
node "$T/lock.mjs" "$HERE/lock_merge.mjs" || FAIL=1
exit "$FAIL"
