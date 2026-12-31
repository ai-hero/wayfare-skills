#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["packaging==26.0"]
# ///
# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.

"""Apply references/dependency-cooldown.md to Dependabot PRs.

    bump_check.py --repo DIR 101 102

Accounts for every change in each PR's diff and prints one verdict per PR, with
the head it judged:

    PASS    every change is a package update that passes
    REVIEW  the packages pass, and the listed other changes need a reader
    HOLD    a signal failed or could not be read; a person decides
    STOP    a malicious-package advisory names a version in the PR

Signature checks need an install and are not made here: run
`npm audit signatures` on the PR head.

Exit 0 when every PR passes, 1 for any other verdict, 2 when it could not run.
"""

import argparse
import base64
import datetime as D
import functools
import gzip
import itertools
import json
import re
import subprocess
import sys
import threading
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from packaging.requirements import Requirement
from packaging.version import Version as V

NOW = D.datetime.now(D.timezone.utc)
REPO = "."


class Unread(Exception):
    pass


locks = {}
gl = threading.Lock()


def once(f):
    c = {}

    @functools.wraps(f)
    def w(*a):
        with gl:
            lock = locks.setdefault((f.__name__, a), threading.Lock())
        with lock:
            if a not in c:
                try:
                    c[a] = (1, f(*a))
                except Exception as e:
                    c[a] = (0, e)
        ok, v = c[a]
        if ok:
            return v
        raise v

    return w


@once
def get(url, data=None):
    # Part of every URL is a name from the PR. urlopen also reads file:// paths.
    if not url.startswith("https://"):
        raise Unread(url[:70])
    ask = urllib.request.Request(
        url,
        data=data.encode() if data else None,
        headers={"User-Agent": "dep-check", "Accept-Encoding": "gzip"},
    )
    for i in range(3):
        try:
            # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            with urllib.request.urlopen(ask, timeout=60) as r:
                b = r.read()
                return json.loads(gzip.decompress(b) if r.headers.get("Content-Encoding") == "gzip" else b)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise Unread("404 " + url[:80])
        except Exception:
            pass
    raise Unread("failed " + url[:80])


sem = threading.Semaphore(8)


@once
def gh(path):
    with sem:
        for i in range(2):
            p = subprocess.run(["gh", "api", path], capture_output=True, text=True)
            if p.returncode == 0:
                return json.loads(p.stdout)
            if "404" in p.stderr or "422" in p.stderr:
                return None
    raise Unread("gh " + path[:70])


def git(*a):
    # Not text=True: it turns a lone carriage return into a newline, which hides
    # whatever follows it from a reader of the diff.
    p = subprocess.run(["git", "-C", REPO, *a], capture_output=True)
    return p.stdout.decode("utf-8", "surrogateescape") if p.returncode == 0 else None


def ts(s):
    return D.datetime.fromisoformat(s.replace("Z", "+00:00"))


def age_ok(t):
    return (NOW - t).total_seconds() >= 86400


def slug(u):
    m = re.search(r"github\.com[/:]([\w.-]+)/([\w.-]+)", u or "")
    return (m[1] + "/" + re.sub(r"\.git$", "", m[2])).lower() if m else None


def on_default(repo, sha):
    d = gh(f"repos/{repo}")
    c = gh(f"repos/{repo}/compare/{d['default_branch']}...{sha}") if d else None
    return bool(c) and c["status"] in ("identical", "behind")


@once
def prov(url):
    a = get(url)
    for x in a["attestations"]:
        if "slsa" in x["predicateType"]:
            s = json.loads(base64.b64decode(x["bundle"]["dsseEnvelope"]["payload"]))["predicate"]["buildDefinition"]
            dep = s["resolvedDependencies"][0]
            return slug(dep["uri"]), dep["digest"].get("gitCommit")
    raise Unread("no slsa predicate")


# returns (hold reasons, publish time or None)
def npm(n, o, v, integrity=None):
    p = get("https://registry.npmjs.org/" + n.replace("/", "%2f"))
    h = []
    a, b = p["versions"].get(o), p["versions"].get(v)
    if not a or not b:
        return ["version missing from registry"], None
    ua, ub = (x.get("_npmUser", {}).get("name") for x in (a, b))
    if not ua or not ub:
        h.append("publisher cannot be read")
    elif ub != ua and ub not in [m["name"] for m in a.get("maintainers", [])]:
        if ub == "GitHub Actions":
            at = b["dist"].get("attestations")
            src = None
            if at:
                try:
                    rp, sha = prov(at["url"])
                    oa = a["dist"].get("attestations")
                    src = (
                        prov(oa["url"])[0]
                        if oa
                        else slug(
                            (a.get("repository") or {}).get("url")
                            if isinstance(a.get("repository"), dict)
                            else a.get("repository")
                        )
                    )
                    if not src or src != rp:
                        h.append(f"trusted publishing from {rp}, was {src}")
                    elif not on_default(rp, sha):
                        h.append("provenance commit off default branch")
                except Unread as e:
                    h.append(f"provenance cannot be read ({e})")
            else:
                h.append("GitHub Actions publisher without attestation")
        else:
            h.append(f"new publisher {ub}, was {ua}")
    if a["dist"].get("attestations") and not b["dist"].get("attestations"):
        h.append("provenance lost")
    for s in ("preinstall", "install", "postinstall"):
        x, y = (z.get("scripts", {}).get(s) for z in (a, b))
        if y and x != y:
            h.append(f"new or changed {s} script")
    if integrity and integrity != b["dist"].get("integrity"):
        h.append("lockfile integrity differs from the registry's")
    return h, ts(p["time"][v])


def signer(repo, ref):
    c = gh(f"repos/{repo}/commits/{urllib.parse.quote(ref, safe='')}")
    if not c:
        raise Unread("commit")
    return (
        (c.get("author") or {}).get("login"),
        (c.get("committer") or {}).get("login"),
        c["commit"]["verification"]["verified"],
        c["sha"],
    )


def tagpub(repo, otag, ntag, osha=None, nsha=None, actions=False):
    h = []
    ra, rb = (gh(f"repos/{repo}/releases/tags/{urllib.parse.quote(t, safe='')}") for t in (otag, ntag))
    t = ts(rb["published_at"]) if rb else None
    try:
        # The release is judged by its tag, so a pin to any other commit would
        # borrow that release's verdict.
        if nsha and signer(repo, f"refs/tags/{ntag}")[3] != nsha:
            return [f"the pinned commit is not the one tag {ntag} names"], t
        logins = [((x or {}).get("author") or {}).get("login") for x in (ra, rb)]
        if all(logins) and logins[0] == logins[1]:
            return h, t
        A, B = signer(repo, osha or otag), signer(repo, nsha or ntag)
        if not (ra and rb):
            if not (A[2] and B[2]) or not all(A[:2] + B[:2]):
                h.append("publisher cannot be read, unsigned commit")
            elif A[:2] != B[:2]:
                h.append(f"different signer {B[0]}, was {A[0]}")
        else:
            h.append(f"release author {logins[1]}, was {logins[0]}")
        if (
            h
            and actions
            and (gh(f"repos/{repo}") or {}).get("owner", {}).get("type") == "Organization"
            and all(x[1] == "web-flow" and x[2] for x in (A, B))
            and on_default(repo, B[3])
        ):
            for pr in gh(f"repos/{repo}/commits/{B[3]}/pulls") or []:
                if pr.get("merged_at") and any(
                    r["state"] == "APPROVED" and r["user"]["login"] != pr["user"]["login"]
                    for r in gh(f"repos/{repo}/pulls/{pr['number']}/reviews") or []
                ):
                    h = []
                    break
    except Unread as e:
        h.append(f"publisher cannot be read ({e})")
    return h, t


def gomod(m, o, v):
    def enc(s):
        return re.sub("[A-Z]", lambda x: "!" + x[0].lower(), s)

    a, b = (get(f"https://proxy.golang.org/{enc(m)}/@v/{enc(x)}.info") for x in (o, v))
    ua, ub = ((x.get("Origin") or {}).get("URL") for x in (a, b))
    if not ua or ua != ub:
        return [f"origin changed or missing ({ub}, was {ua})"], None
    if ub.startswith("https://go.googlesource.com/") and m.startswith("golang.org/x/"):
        return [], ts(b["Time"])
    r = slug(ub)
    if not r:
        return [f"host {ub} has no readable publisher"], None

    def tag(x):
        return ((x.get("Origin") or {}).get("Ref") or "").replace("refs/tags/", "")

    if not tag(b):
        return ["pseudo-version, no tag"], None
    h, t = tagpub(r, tag(a), tag(b))
    return h, (max(t, ts(b["Time"])) if t else None)


def docker(img, otag, odig, ntag, ndig):
    lib = "/" not in img
    ns = ("library/" if lib else "") + img
    h = []

    def g(t):
        return get(f"https://hub.docker.com/v2/repositories/{ns}/tags/{t}")

    b = g(ntag)
    if b.get("digest") != ndig:
        return [f"digest is no longer the current {ntag}"], None
    if otag == ntag:
        if not lib:
            h.append("same-tag digest, publisher cannot be read")
    else:
        a = g(otag)
        if not b.get("last_updater_username"):
            h.append("updater cannot be read")
        elif a.get("last_updater_username") != b.get("last_updater_username"):
            h.append(f"updater {b.get('last_updater_username')}, was {a.get('last_updater_username')}")
    return h, ts(b["tag_last_pushed"])


def pypi(n, o, v, files=()):
    h = []
    a, b = (get(f"https://pypi.org/pypi/{n}/{x}/json") for x in (o, v))

    def pubs(ver, j):
        s = []
        for u in j["urls"]:
            try:
                s.append(
                    json.dumps(
                        [
                            {k: x["publisher"].get(k) for k in ("kind", "repository", "workflow")}
                            for x in get(f"https://pypi.org/integrity/{n}/{ver}/{u['filename']}/provenance")[
                                "attestation_bundles"
                            ]
                        ],
                        sort_keys=True,
                    )
                )
            except Unread as e:
                if "404" not in str(e):
                    raise
                s.append(None)
        return s

    A, B = pubs(o, a), pubs(v, b)
    if any(A) and not all(B):
        h.append("provenance lost")
    elif not any(B):
        h.append("publisher cannot be read, no PyPI attestation")
    elif set(A) != set(B):
        h.append("trusted publisher changed")

    def w(j):
        return any(u["packagetype"] == "bdist_wheel" for u in j["urls"])

    known = {u["digests"]["sha256"] for u in b["urls"]}
    if any(x.removeprefix("sha256:") not in known for x in files):
        h.append("a lockfile hash is not one PyPI publishes")
    if w(a) and not w(b):
        h.append("wheel lost")
    return h, ts(max(u["upload_time_iso_8601"] for u in b["urls"]))


def mal(eco, n, v):
    name, version = n, v
    if eco in ("Go", "Action"):
        version = v.lstrip("v")
    if eco == "Action":
        eco, name = "GitHub Actions", "/".join(n.split("/")[:2])
    q = get(
        "https://api.osv.dev/v1/query",
        json.dumps({"package": {"name": name, "ecosystem": eco}, "version": version}),
    )
    if q.get("next_page_token"):
        raise Unread("osv paged")
    return [x["id"] for x in q.get("vulns", []) if x["id"].startswith("MAL-")]


def low(a, b):
    """Whether version a is below b."""
    try:
        return V(a) < V(b)
    except ValueError:
        # An image tag such as 22-alpine: compare its leading number.
        x, y = (re.match(r"v?(\d+(?:\.\d+)*)", v) for v in (a, b))
        return bool(x and y) and V(x[1]) < V(y[1])


def prerelease_down(o, v):
    """Whether npm orders v, a prerelease of o's own version, below o."""

    # Python's version rules cannot read next.3, and read 1.0.0-1 as above 1.0.0.
    def key(x):
        parts = x.split("+")[0].partition("-")[2].split(".")
        return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts]

    if "-" not in v or v.split("-")[0] != o.split("-")[0]:
        return False
    return "-" not in o or key(v) < key(o)


def newest(versions):
    def key(v):
        try:
            return (1, V(v), v)
        except ValueError:
            return (0, V("0"), v)

    return max(versions, key=key)


class Diff:
    """What one file's change amounts to: packages to judge, and the rest."""

    def __init__(self, path):
        self.path, self.jobs, self.hold, self.read = path, [], [], []
        self.specs, self.moved, self.overrides = None, [], []

    def package(self, eco, name, old, new, extra=None, added=False):
        self.jobs.append((eco, self.path, name, old, new, extra, added))


DEP_KEYS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies", "overrides")
RANGE = re.compile(r"[\^~<>=v ]*\d[\w.+-]*(?:(?: \|\| | - | )[\^~<>=]*\d[\w.+-]*)*")


def leaves(x, at=()):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from leaves(v, (*at, k))
    else:
        yield at, x


def without(d, keys):
    return {k: v for k, v in d.items() if k not in keys}


def npm_manifest(d, old, new):
    old, new = json.loads(old), json.loads(new)
    if without(old, DEP_KEYS) != without(new, DEP_KEYS):
        d.hold.append("a field outside the dependency lists changed")
    was, now = (dict(leaves({k: x.get(k, {}) for k in DEP_KEYS})) for x in (old, new))
    for at in was.keys() - now.keys():
        # An override is often the only thing keeping a vulnerable version out.
        (d.hold if at[0] == "overrides" else d.read).append(f"{' > '.join(map(str, at))} removed")
    for at, spec in now.items():
        if was.get(at) == spec or isinstance(spec, dict):
            continue
        alias, prev = (re.fullmatch(r"npm:(@?[^@]+)@(.+)", str(x)) for x in (spec, was.get(at)))
        if alias and prev and alias[1] == prev[1]:
            spec = alias[2]
        if not RANGE.fullmatch(str(spec)):
            d.hold.append(f"{at[-1]} is set to {spec}, not a registry version")
        if at[0] == "overrides":
            named = [x for x in at[1:] if x != "."]
            d.overrides.append(re.sub(r"(?<=.)@.*", "", named[-1]))
    d.specs = {k: new.get(k) or {} for k in DEP_KEYS if k != "overrides"}


def npm_lock(d, old, new):
    old, new = json.loads(old), json.loads(new)
    if without(old, ("packages",)) != without(new, ("packages",)):
        d.hold.append("a lockfile field outside packages changed")
    old, new = old["packages"], new["packages"]
    copies = {}
    for k, e in old.items():
        if "node_modules/" in k and e.get("version"):
            copies.setdefault(e.get("name") or k.split("node_modules/")[-1], []).append(e)
    left = {}
    for k, e in new.items():
        if "node_modules/" in k:
            at = (e.get("name") or k.split("node_modules/")[-1], e.get("version"))
            left[at] = left.get(at, 0) + 1
    pinned = ("name", "version", "resolved", "integrity", "link", "inBundle")
    for k, e in new.items():
        was = old.get(k)
        if was == e:
            continue
        if "node_modules/" not in k:
            if was is None or without(was, DEP_KEYS) != without(e, DEP_KEYS):
                d.hold.append(f"workspace entry {k or 'root'} changed")
            continue
        name = e.get("name") or k.split("node_modules/")[-1]
        if was and all(was.get(f) == e.get(f) for f in pinned):
            if e.get("hasInstallScript") and not was.get("hasInstallScript"):
                d.hold.append(f"{name}: hasInstallScript added")
            continue
        version = e.get("version")
        tarball = f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"
        # A bundled copy ships inside a parent's tarball, which is judged. npm
        # ignores the flag on an entry no parent bundles and downloads it.
        parents = k.split("/node_modules/")[:-1]
        bundled = (
            e.get("inBundle")
            and not e.get("resolved")
            and not e.get("integrity")
            and any(
                (new.get("/node_modules/".join(parents[: i + 1])) or {}).get("bundleDependencies")
                for i in range(len(parents))
            )
        )
        if not version or e.get("link") or not (bundled or (e.get("resolved") == tarball and e.get("integrity"))):
            d.hold.append(f"{name}: not a plain npm registry entry")
            continue
        replaced = was and was.get("version") and (was.get("name") or k.split("node_modules/")[-1]) == name
        same = [c for c in copies.get(name, []) if c["version"] == version]
        if same:
            known = {c["integrity"] for c in same if c.get("integrity")}
            if bundled:
                continue
            if e.get("integrity") in known:
                # npm swaps which copy it hoists, so one entry can move up with no
                # update at all. Judged, that swap would account for a lowered
                # override in reflected(). An update leaves fewer old copies.
                fewer = replaced and left.get((name, was["version"]), 0) < sum(
                    c["version"] == was["version"] for c in copies[name]
                )
                if fewer and not low(version, was["version"]):
                    d.package("npm", name, was["version"], version, e["integrity"])
                continue
            if known:
                d.hold.append(f"{name}@{version}: integrity changed at the same version")
                continue
            # Only a bundled copy was here, so the registry's hash is the check.
            d.package("npm", name, version, version, e["integrity"], added=True)
            continue
        if e.get("hasInstallScript") and not any(c.get("hasInstallScript") for c in copies.get(name, [])):
            d.hold.append(f"{name}: hasInstallScript added")
        prev = was["version"] if replaced else newest([c["version"] for c in copies[name]]) if name in copies else None
        d.package("npm", name, prev, version, e.get("integrity"), added=not replaced)


def go_requires(text):
    """(module, version) pairs, the direct modules, and every other line."""
    found, direct, rest, block = [], set(), [], None
    for raw in text.splitlines():
        line, _, note = (x.strip() for x in raw.partition("//"))
        if not line:
            continue
        if block:
            if line == ")":
                block = None
                continue
            words = [block, *line.split()]
        else:
            words = line.split()
            if words[1:] == ["("]:
                block = words[0]
                continue
        if words[0] == "require" and len(words) == 3:
            found.append((words[1], words[2]))
            if note != "indirect":
                direct.add(words[1])
        else:
            rest.append(" ".join(words))
    return found, direct, rest


def go_mod(d, old, new):
    (was, had, rest), (now, _, rest2) = go_requires(old), go_requires(new)
    for line in sorted(set(rest) ^ set(rest2)):
        # The go command checks a toolchain against the checksum database.
        (d.read if re.fullmatch(r"(go|toolchain) \S+", line) else d.hold).append(f"go.mod line: {line}")
    was, mods = dict(was), dict(now)
    if len(mods) != len(now):
        d.hold.append("a module is required twice")
    for name in sorted(had - mods.keys()):
        d.read.append(f"{name} no longer required")
    for name, v in dict.fromkeys(now):
        if was.get(name) != v:
            d.package("Go", name, was.get(name), v)


def go_sum(d, old, new):
    was = {tuple(x.split()[:2]): x.split()[2:] for x in old.splitlines() if x.strip()}
    for x in new.splitlines():
        k = tuple(x.split()[:2])
        if k in was and was[k] != x.split()[2:]:
            d.hold.append(f"{' '.join(k)}: hash changed at the same version")


def uv_lock(d, old, new):
    old, new = tomllib.loads(old), tomllib.loads(new)
    if without(old, ("package",)) != without(new, ("package",)):
        d.hold.append("a lockfile field outside package changed")

    def files(p):
        return sorted((x.get("url", ""), x.get("hash", "")) for x in [p.get("sdist") or {}, *p.get("wheels", [])] if x)

    was, now = old.get("package", []), new.get("package", [])
    kept = {(x["name"], x.get("version")) for x in now}
    for p in now:
        if p in was:
            continue
        name, version, source = p["name"], p.get("version"), p.get("source")
        same = [x for x in was if x["name"] == name and x.get("version") == version and x.get("source") == source]
        if same:
            if files(p) != files(same[0]):
                d.hold.append(f"{name}@{version}: files changed at the same version")
            continue
        if source != {"registry": "https://pypi.org/simple"}:
            d.hold.append(f"{name}: source is not pypi.org")
            continue
        if not files(p) or any(not u.startswith("https://files.pythonhosted.org/") or not h for u, h in files(p)):
            d.hold.append(f"{name}: a file is not on files.pythonhosted.org, or has no hash")
            continue
        prev = [x for x in was if x["name"] == name]
        gone = [x for x in prev if (name, x.get("version")) not in kept]
        old_v = newest([x["version"] for x in gone or prev]) if prev else None
        d.package("PyPI", name, old_v, version, tuple(h for _, h in files(p)), added=not gone)


def py_manifest(d, old, new):
    def split(doc):
        """The dependency lists, and the document without them."""
        p = doc.get("project") or {}
        lists = {"dependencies": p.pop("dependencies", [])}
        lists |= {f"extra {k}": v for k, v in (p.pop("optional-dependencies", None) or {}).items()}
        lists |= {f"group {k}": v for k, v in (doc.pop("dependency-groups", None) or {}).items()}
        return lists, doc

    (was, rest), (now, rest2) = split(tomllib.loads(old)), split(tomllib.loads(new))
    if rest != rest2 or was.keys() != now.keys():
        d.hold.append("something outside the dependency lists changed")
        return
    for k in now:
        for x, y in itertools.zip_longest(was[k], now[k]):
            if x == y:
                continue
            a, b = (Requirement(z) if isinstance(z, str) else None for z in (x, y))
            if not a or not b or b.url or (a.name, a.extras, str(a.marker)) != (b.name, b.extras, str(b.marker)):
                d.hold.append(f"{k}: {y or f'{x} removed'}")
            else:
                d.moved.append(re.sub(r"[-_.]+", "-", b.name).lower())


PINS = (
    ("Docker", re.compile(r"(?P<name>[\w./-]+):(?P<v>[\w.-]+)@(?P<id>sha256:[0-9a-f]{64})")),
    ("Action", re.compile(r"(?P<name>[\w.-]+/[\w./-]+)@(?P<id>[0-9a-f]{40})\s*#\s*(?P<v>\S+)$")),
    ("Hook", re.compile(r"(?P<name>rev):\s*(?P<id>[0-9a-f]{40})\s*#\s*(?:frozen:\s*)?(?P<v>\S+)$")),
)


def pin(d, a, b, new):
    """Judge a line pair that differs only in one pinned version."""
    for eco, pat in PINS:
        x, y = list(pat.finditer(a)), list(pat.finditer(b))
        if len(x) != 1 or len(y) != 1:
            continue
        x, y = x[0], y[0]
        if (
            x["id"] == y["id"]
            or x["name"] != y["name"]
            or a[: x.start()] + a[x.end() :] != b[: y.start()] + b[y.end() :]
        ):
            return False
        name = y["name"]
        if eco == "Hook":
            above = new.splitlines()[: new.splitlines().index(b)]
            name = next((slug(line) for line in reversed(above) if "repo:" in line), None)
            if not name:
                return False
        d.package("Docker" if eco == "Docker" else "Action", name, f"{x['v']}@{x['id']}", f"{y['v']}@{y['id']}")
        return True
    return False


# The only files whose changes a reader may clear. Anything else can add or
# redirect a dependency or run in CI, and a list of those is never complete.
READABLE = re.compile(r"\.(ts|tsx|js|jsx|mjs|cjs|go|py|sh|css|html|svg|md|mdx|snap)$")
NOT_READABLE = re.compile(r"(^|/)(\.github/|setup\.py$|\.pnpmfile\.cjs$|\.yarn/)")
# Line breaks that YAML or an editor honors and a line diff does not show.
HIDDEN_BREAK = re.compile("\r(?!\n)|[\v\f\x85\u2028\u2029]")


READERS = {
    "package-lock.json": npm_lock,
    "package.json": npm_manifest,
    "go.mod": go_mod,
    "go.sum": go_sum,
    "go.work.sum": go_sum,
    "uv.lock": uv_lock,
    "pyproject.toml": py_manifest,
}


def read_file(base, ref, status, path):
    d = Diff(path)
    note = (d.read if READABLE.search(path) and not NOT_READABLE.search(path) else d.hold).append
    old_mode, new_mode, kind = status
    if "160000" in (old_mode, new_mode) or "120000" in (old_mode, new_mode):
        d.hold.append("a submodule or symlink changed")
        return d
    if kind != "M" or old_mode != new_mode:
        note({"A": "file added", "D": "file deleted"}.get(kind, "file mode or type changed"))
        return d
    old, new = git("show", f"{base}:{path}"), git("show", f"{ref}:{path}")
    if old is None or new is None:
        d.hold.append("file cannot be read")
        return d
    if len(HIDDEN_BREAK.findall(new)) > len(HIDDEN_BREAK.findall(old)):
        d.hold.append("a hidden line break was added")
        return d
    reader = READERS.get(path.split("/")[-1])
    if reader:
        reader(d, old, new)
        return d
    hunks = []
    for x in git("diff", "-U0", "--no-renames", "--no-ext-diff", base, ref, "--", path).split("\n"):
        if x.startswith("@@"):
            hunks.append(([], []))
        elif hunks and x[:1] in ("-", "+"):
            hunks[-1][x[0] == "+"].append(x[1:])
    if not hunks:
        note("a change with no text diff")
    for gone, came in hunks:
        # Paired inside one hunk only, so a line moved elsewhere is not a pair.
        if len(gone) != len(came):
            note(f"{len(came)} lines added, {len(gone)} removed: {(came or gone)[0].strip()[:60]}")
            continue
        for a, b in zip(gone, came):
            if not pin(d, a, b, new):
                note(f"line: {b.strip()[:80]}")
    return d


def parents(path):
    """The folders from path's own up to the root, as prefixes."""
    at = path.rpartition("/")[0]
    while at:
        yield at + "/"
        at = at.rpartition("/")[0]
    yield ""


def reflected(files, ref):
    """Hold a manifest change its lockfile does not carry: nothing judged it."""
    for d in files:
        if d.specs is not None:
            for top in parents(d.path):
                text = git("show", f"{ref}:{top}package-lock.json")
                if text is not None:
                    entry = json.loads(text)["packages"].get(d.path[len(top) :].rpartition("/")[0]) or {}
                    if any((entry.get(k) or {}) != v for k, v in d.specs.items()):
                        d.hold.append(f"does not match {top}package-lock.json")
                    break
            else:
                d.hold.append("no package-lock.json covers it")
        if d.overrides:
            # The lockfile does not record overrides, so only a judged move of the
            # same package accounts for one.
            locks = {top + "package-lock.json" for top in parents(d.path)}
            judged = {j[2] for x in files if x.path in locks for j in x.jobs}
            d.hold += [f"override of {n} changed with no lockfile change" for n in d.overrides if n not in judged]
        if d.moved:
            locks = {top + "uv.lock" for top in parents(d.path)}
            judged = {re.sub(r"[-_.]+", "-", j[2]).lower() for x in files if x.path in locks for j in x.jobs}
            d.hold += [f"{n}: no uv.lock change goes with it" for n in d.moved if n not in judged]


OPS = {
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "=": lambda a, b: a == b,
}
ECO = {"npm": "npm", "Go": "go", "PyPI": "pip", "Action": "actions"}


def closes(alerts, eco, path, name, old, new):
    """The severity of an open alert this update closes, or None."""
    for a in alerts or []:
        fix = (a["security_vulnerability"].get("first_patched_version") or {}).get("identifier")
        d = a["dependency"]
        if not fix or d["package"]["name"] != name or d["package"]["ecosystem"] != ECO.get(eco):
            continue
        # Go alerts name go.mod; npm alerts name the lockfile.
        if d["manifest_path"].lstrip("/") != path:
            continue
        try:
            terms = re.findall(r"([<>=]+)\s*([\w.\-+]+)", a["security_vulnerability"]["vulnerable_version_range"])
            if terms and all(OPS[o](V(old), V(v)) for o, v in terms) and V(new) >= V(fix):
                return a["security_advisory"]["severity"]
        except (KeyError, ValueError):
            continue
    return None


def read_alerts(slug_):
    p = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", f"repos/{slug_}/dependabot/alerts?state=open&per_page=100"],
        capture_output=True,
        text=True,
    )
    return [a for page in json.loads(p.stdout) for a in page] if p.returncode == 0 else None


def judge(job, alerts):
    eco, path, n, o, v, extra, added = job
    # An added copy replaces nothing, so it closes no alert.
    sev = closes(alerts, eco, path, n, o, v) if o and not added else None
    h, bad, t = [], [], None
    if eco != "Docker":
        # First and alone: a reported release is often gone from the registry,
        # and the failed lookup below must not turn its STOP into a HOLD.
        try:
            bad = mal(eco, n, v.split("@")[0])
        except Exception as e:
            h.append(f"malicious-package feed cannot be read ({e})")
    try:
        if o is None:
            h.append("new dependency")
        else:
            if eco == "npm":
                found, t = npm(n, o, v, extra)
            elif eco == "Go":
                found, t = gomod(n, o, v)
            elif eco == "PyPI":
                found, t = pypi(n, o, v, extra)
            else:
                (otag, oid), (ntag, nid) = o.split("@"), v.split("@")
                if eco == "Docker":
                    found, t = docker(n, otag, oid, ntag, nid)
                else:
                    found, t = tagpub("/".join(n.split("/")[:2]), otag, ntag, oid, nid, True)
            h += found
            down = low(v.split("@")[0], o.split("@")[0]) or (eco == "npm" and prerelease_down(o, v))
            if down and not added:
                h.append("a downgrade")
            if not sev and t is None and not found:
                h.append("age cannot be read")
            elif not sev and t and not age_ok(t):
                h.append(f"published {t:%Y-%m-%dT%H:%MZ}, clears {t + D.timedelta(days=1):%Y-%m-%dT%H:%MZ}")
    except Unread as e:
        h.append(f"unread: {e}")
    except Exception as e:
        h.append(f"unread: {type(e).__name__} {e}")
    return dict(n=n, o=(o or "").split("@")[0], v=v.split("@")[0], hold=bad + h, sev=sev, file=path)


def run(ref, onto, alerts):
    """(package rows, unexplained changes that hold, changes to read)."""
    base = git("merge-base", onto, ref).strip()
    raw = git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", base, ref).split("\0")
    files = []
    for meta, path in zip(raw[::2], raw[1::2]):
        m = meta.lstrip(":").split()
        files.append(read_file(base, ref, (m[0], m[1], m[4][0]), path))
    reflected(files, ref)
    jobs = list(dict.fromkeys(j for d in files for j in d.jobs))
    with ThreadPoolExecutor(6) as ex:
        rows = list(ex.map(lambda j: judge(j, alerts), jobs))
    return rows, [f"{d.path}: {x}" for d in files for x in d.hold], [f"{d.path}: {x}" for d in files for x in d.read]


def report(num, head, rows, holds, reads):
    # Two lockfiles in one PR can carry the same package and verdict.
    bad = list({(x["n"], x["o"], x["v"], *x["hold"]): x for x in rows if x["hold"]}.values())
    stop = any(h.startswith("MAL-") for x in bad for h in x["hold"])
    if not rows and not holds:
        holds = ["no package update found in the diff"]
    verdict = "STOP" if stop else "HOLD" if bad or holds else "REVIEW" if reads else "PASS"
    print(f"#{num} {verdict} at {head[:12]} ({len(rows)} packages)")
    for x in bad:
        kind = f"{x['sev']}, security update" if x["sev"] else "version update"
        what = f"{x['n']}@{x['v']}"
        mals = [h for h in x["hold"] if h.startswith("MAL-")]
        if mals:
            print(f"  Release stop: {what} ({', '.join(mals)}) likely compromised; a person closes this PR.")
        else:
            print(f"  Release hold: {what} ({kind}: {'; '.join(x['hold'])}) from {x['o'] or 'nothing'}.")
    for x in holds:
        print(f"  Release hold: {x}; needs a person.")
    for x in reads:
        print(f"  Read before approving: {x}")
    return verdict


def main():
    global REPO
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("prs", nargs="+", type=int)
    args = ap.parse_args()
    REPO = args.repo
    view = subprocess.run(
        ["gh", "repo", "view", "--json", "nameWithOwner,defaultBranchRef"],
        cwd=REPO,
        capture_output=True,
        text=True,
    )
    if view.returncode:
        print(f"bump_check: cannot read the repo: {view.stderr.strip()}", file=sys.stderr)
        return 2
    info = json.loads(view.stdout)
    branch = info["defaultBranchRef"]["name"]
    refs = {n: f"refs/wayfare/bumps/{n}" for n in args.prs}
    if git("fetch", "-q", "origin", branch, *(f"+refs/pull/{n}/head:{r}" for n, r in refs.items())) is None:
        print("bump_check: cannot fetch the PR heads", file=sys.stderr)
        return 2
    alerts = read_alerts(info["nameWithOwner"])
    if alerts is None:
        print("alerts API failed: every package is judged as a version update")

    def one(n):
        # One unreadable PR must not cost the others their verdict.
        try:
            author = (gh(f"repos/{info['nameWithOwner']}/pulls/{n}") or {}).get("user") or {}
            if author.get("login") != "dependabot[bot]":
                return [], [f"opened by {author.get('login')}, not Dependabot"], []
            return run(refs[n], f"origin/{branch}", alerts)
        except Exception as e:
            return [], [f"check failed: {type(e).__name__} {e}"], []

    try:
        with ThreadPoolExecutor(8) as ex:
            results = list(ex.map(one, args.prs))
        heads = {n: git("rev-parse", r).strip() for n, r in refs.items()}
    finally:
        for r in refs.values():
            git("update-ref", "-d", r)
    return 0 if all([report(n, heads[n], *x) == "PASS" for n, x in zip(args.prs, results)]) else 1


if __name__ == "__main__":
    sys.exit(main())
