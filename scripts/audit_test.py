# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.

"""Tables for audit.py's parsers. Run: uv run scripts/audit_test.py

Each parser here has the failure mode the Justfile names for the hook tests:
matching nothing is indistinguishable from a clean input, so a regression
reads as a fleet that got better."""

import atexit
import contextlib
import datetime
import importlib.util
import io
import os
import pathlib
import json
import shutil
import site
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("audit", HERE / "audit.py")
audit = importlib.util.module_from_spec(spec)
sys.modules["audit"] = audit  # the fleet's checkers.py does `import audit`
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
# Without the override, every audit.py / consistency.py subprocess below runs
# `git fetch` in the developer's real plugin checkout.
CLEAN_ENV["HERO_SKILLS_PLUGIN"] = str(HERE.parent)
# The register pin file is per machine; the tests write their own and must
# never read, or be passed by, the developer's real one.
XDG = tempfile.mkdtemp(prefix="audit-test-xdg-")
atexit.register(shutil.rmtree, XDG, True)
os.environ["XDG_CONFIG_HOME"] = CLEAN_ENV["XDG_CONFIG_HOME"] = XDG
spec.loader.exec_module(audit)


def write(root, rel, text):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def git(cwd, *args):
    # Strip GIT_* from the environment: under a pre-commit hook (and in a
    # linked worktree) GIT_DIR/GIT_INDEX_FILE point at the repo being
    # committed, and every fixture `git init`/`commit` would hit it instead.
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=CLEAN_ENV)


def git_repo(root, name):
    """A committed repo with one file, so ls-files / worktree add work."""
    r = root / name
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.email", "t@example.com")
    git(r, "config", "user.name", "t")
    write(r, "README.md", "x\n")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    return r


class WorkflowOn(unittest.TestCase):
    def test_forms(self):
        cases = {
            "on:\n  push:\n": {"push": None},
            "on: [push, pull_request]\n": {"push": None, "pull_request": None},
            "on: push\n": {"push": None},
            '"on":\n  push:\n': {"push": None},
        }
        for text, want in cases.items():
            with tempfile.TemporaryDirectory() as d:
                w = write(pathlib.Path(d), "ci.yaml", text)
                self.assertEqual(audit._wf_on(audit._wf_doc(w)), want, text)

    def test_unreadable_is_manual_not_pass(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, ".github/workflows/ci.yaml", "on:\n  pull_request:\n    paths: [x]\n\tbad\n")
            st, detail = audit.CHECKS["CI-21"](r)
            self.assertEqual(st, audit.MANUAL)
            self.assertIn("ci.yaml", detail)

    def test_this_repo_passes_ci21(self):
        # vendored-pin.yaml skips its compare in a step; a `paths:` filter
        # there fails here, not only in the fleet table.
        self.assertEqual(audit.CHECKS["CI-21"](HERE.parent), (audit.PASS, ""))

    def test_list_form_passes_ci21(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, ".github/workflows/ci.yaml", "on: [push, pull_request]\njobs: {}\n")
            self.assertEqual(audit.CHECKS["CI-21"](r), (audit.PASS, ""))


class CI15Cooldown(unittest.TestCase):
    def check(self, *entries):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            text = "version: 2\nupdates:\n"
            for eco, cooldown in entries:
                text += f"  - package-ecosystem: {eco}\n    directory: /\n"
                if cooldown:
                    text += "    cooldown:\n" + "".join(f"      {k}: {v}\n" for k, v in cooldown.items())
            write(r, ".github/dependabot.yaml", text)
            return audit.CHECKS["CI-15"](r)

    def test_one_day_passes(self):
        self.assertEqual(self.check(("npm", {"default-days": 1}))[0], audit.PASS)

    def test_old_seven_day_wait_fails(self):
        self.assertEqual(self.check(("npm", {"default-days": 7})), (audit.FAIL, "cooldown is not 1 day: npm"))
        self.assertEqual(self.check(("npm", {"default-days": 1, "semver-major-days": 7}))[0], audit.FAIL)

    def test_one_wrong_entry_among_many_is_named(self):
        got = self.check(("github-actions", {"default-days": 1}), ("docker", {"default-days": 7}))
        self.assertEqual(got, (audit.FAIL, "cooldown is not 1 day: docker"))

    def test_near_misses_fail(self):
        for v in ('"1"', "0", "true", "1.0"):
            self.assertEqual(self.check(("npm", {"default-days": v})), (audit.FAIL, "cooldown is not 1 day: npm"), v)

    def test_missing_cooldown_fails(self):
        self.assertEqual(self.check(("npm", {})), (audit.FAIL, "no cooldown: npm"))
        self.assertEqual(self.check(("npm", {"semver-major-days": 1})), (audit.FAIL, "no cooldown: npm"))

    def test_this_repo_passes(self):
        self.assertEqual(audit.CHECKS["CI-15"](HERE.parent)[0], audit.PASS)


class JUST04Venv(unittest.TestCase):
    def check(self, files, venv=".venv", ignore=True, track=False):
        with tempfile.TemporaryDirectory() as d:
            r = git_repo(pathlib.Path(d), "r")
            for rel, text in {"Justfile": "test:\n    .venv/bin/pytest\n", **files}.items():
                write(r, rel, text)
            if ignore:
                write(r, ".gitignore", f"{venv}/\n")
            write(r, f"{venv}/bin/python", "")
            paths = ["Justfile", *files] + [".gitignore"] * ignore + [venv] * track
            git(r, "add", "-f", "--", *paths)
            git(r, "commit", "-q", "-m", "x")
            return audit.CHECKS["JUST-04"](r)

    def test_gitignored_tooling_venv_passes(self):
        self.assertEqual(self.check({}), (audit.PASS, "containerized only"))
        self.assertEqual(self.check({"ui/Makefile": "lint:\n\tuv run pytest\n"})[0], audit.PASS)

    def test_tracked_venv_fails_even_once_ignored(self):
        st, detail = self.check({}, venv="venv", track=True)
        self.assertEqual(st, audit.FAIL)
        self.assertIn("venv/ — the container is the environment", detail)

    def test_unignored_venv_fails(self):
        self.assertEqual(self.check({}, ignore=False)[0], audit.FAIL)

    def test_recipe_serving_from_the_venv_fails(self):
        st, detail = self.check({"Justfile": "api:\n    .venv/bin/uvicorn app:app\n"})
        self.assertEqual((st, detail), (audit.FAIL, "host-run: .venv/ — Justfile starts a server from it"))
        st, detail = self.check({"svc/Makefile": "api:\n\tuv run gunicorn app:app\n"})
        self.assertEqual((st, detail), (audit.FAIL, "host-run: .venv/ — svc/Makefile starts a server from it"))


class ARCH03(unittest.TestCase):
    CORE = "".join(f"## {h}\n\nx\n\n" for h in audit._ARCH_CORE)
    PRODUCT = "".join(f"## {h}\n\nx\n\n" for h in audit._ARCH_PRODUCT)

    def check(self, files, product=False):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "DESIGN.md", self.CORE + self.PRODUCT * product)
            for rel in files:
                write(r, rel, "")
            return audit.CHECKS["ARCH-03"](r)

    def test_each_surface_shape_requires_the_product_sections(self):
        for files in (
            ["ui/index.html"],
            ["src/routes/+page.svelte"],
            ["src/app/__init__.py", "src/app/ui/server.py"],
            ["reference/src/app/__init__.py", "reference/src/app/ui/static/index.html"],
        ):
            with self.subTest(files=files):
                self.assertEqual(
                    self.check(files), (audit.FAIL, "missing section(s): Users, Flows, Interaction standards")
                )
                self.assertEqual(self.check(files, product=True), (audit.PASS, ""))

    def test_a_ui_folder_outside_a_python_package_is_no_surface(self):
        for files in (
            ["src/components/ui/button.tsx"],
            ["frontend/src/components/ui/button.tsx"],
            ["a/b/src/app/__init__.py", "a/b/src/app/ui/server.py"],
            ["src/app/__init__.py", "src/app/ui"],
            [".venv/src/dep/__init__.py", ".venv/src/dep/ui/server.py"],
            ["node_modules/src/dep/__init__.py", "node_modules/src/dep/ui/server.py"],
        ):
            with self.subTest(files=files):
                self.assertEqual(self.check(files), (audit.PASS, ""))
                self.assertEqual(
                    self.check(files, product=True),
                    (audit.FAIL, "no user-facing surface, so drop: Users, Flows, Interaction standards"),
                )


class DOC04(unittest.TestCase):
    def check(self, setup):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "AGENTS.md", "# x\n")
            setup(r)
            return audit.CHECKS["DOC-04"](r)

    def test_agents_md_alone_passes(self):
        self.assertEqual(self.check(lambda r: None), (audit.PASS, "AGENTS.md only"))

    def test_symlink_passes_and_names_the_fix(self):
        st, detail = self.check(lambda r: (r / "CLAUDE.md").symlink_to("AGENTS.md"))
        self.assertEqual(st, audit.PASS)
        self.assertIn("git rm CLAUDE.md", detail)

    def test_two_regular_files_fail_without_suggesting_a_symlink(self):
        st, detail = self.check(lambda r: write(r, "CLAUDE.md", "# y\n"))
        self.assertEqual(st, audit.FAIL)
        self.assertIn("git rm CLAUDE.md", detail)
        self.assertNotIn("must be a symlink", detail)

    def test_symlink_elsewhere_is_manual(self):
        def setup(r):
            write(r, "README.md", "# z\n")
            (r / "CLAUDE.md").symlink_to("README.md")

        st, detail = self.check(setup)
        self.assertEqual(st, audit.MANUAL)
        self.assertIn("README.md", detail)


class ImageRefs(unittest.TestCase):
    def test_dockerfile(self):
        text = (
            "FROM --platform=$BUILDPLATFORM golang:1.22 AS build\n"
            "FROM node:20-alpine as ui\nFROM ui\nFROM scratch\nFROM ${BASE}\n"
            "FROM alpine@sha256:abc\nFROM redis:latest\nFROM mongo\n"
            "FROM myreg:5000/mongo:8.0\n"
        )
        with tempfile.TemporaryDirectory() as d:
            f = write(pathlib.Path(d), "Dockerfile.dev", text)
            self.assertEqual(
                audit._image_refs(f),
                [
                    ("golang", "1.22"),
                    ("node", "20-alpine"),
                    ("redis", "latest"),
                    ("mongo", ""),
                    ("mongo", "8.0"),
                ],
            )

    def test_compose_ignores_comments(self):
        text = "services:\n  a:\n    image: 'minio/minio:latest'\n  b:\n    image: mongo:8\n  # image: bad:latest\n  c:\n    image: ${IMG}\n"
        with tempfile.TemporaryDirectory() as d:
            f = write(pathlib.Path(d), "docker-compose.dev.yaml", text)
            self.assertEqual(audit._image_refs(f), [("minio", "latest"), ("mongo", "8")])

    def _compose(self, text):
        with tempfile.TemporaryDirectory() as d:
            return audit._image_refs(write(pathlib.Path(d), "docker-compose.dev.yaml", text))

    def test_compose_alias_reads_its_anchor(self):
        text = (
            "x-img: &img rustfs/rustfs:1.0.3@sha256:" + "a" * 64 + "\n"
            "x-bad: &bad minio/minio:latest\n"
            "services:\n  a:\n    image: *img\n  b:\n    image: *bad\n"
        )
        self.assertEqual(self._compose(text), [("minio", "latest")])

    def test_compose_reused_anchor_never_passes(self):
        # A later digest-pinned `&img` must not stand in for the floating one
        # service a actually runs. PyYAML rejects the reused name, so the
        # alias is left as written and fails.
        text = (
            "x-a: &img nginx:latest\nservices:\n  a:\n    image: *img\nx-b: &img nginx:1.27@sha256:" + "b" * 64 + "\n"
        )
        self.assertEqual(self._compose(text), [("*img", "")])

    def test_compose_anchor_inside_a_string_is_not_an_anchor(self):
        text = (
            "x-real: &rustfs rustfs/rustfs\n"
            "services:\n  a:\n    image: *rustfs\n"
            '    command: sh -c "x &rustfs rustfs/rustfs:1.0@sha256:' + "c" * 64 + '"\n'
        )
        self.assertEqual(self._compose(text), [("rustfs", "")])

    def test_compose_image_line_carrying_its_own_anchor_is_checked(self):
        self.assertEqual(self._compose("services:\n  a:\n    image: &img minio/minio:latest\n"), [("minio", "latest")])

    def test_compose_merge_key_and_commented_anchor(self):
        text = "# x-old: &img minio/minio:1.0\nx-svc: &svc\n  image: redis:latest\nservices:\n  a:\n    <<: *svc\n"
        self.assertEqual(self._compose(text), [("redis", "latest")])

    def test_compose_alias_with_no_anchor_fails_ctr09(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile.prod", "FROM alpine:3.24\n")
            write(r, "docker-compose.dev.yaml", "services:\n  a:\n    image: *missing\n")
            st, detail = audit.CHECKS["CTR-09"](r)
            self.assertEqual(st, audit.FAIL, detail)
            self.assertIn("*missing (alias not resolved", detail)

    def test_compose_fallback_still_reports_floating_tags(self):
        # Unparsable (undefined alias): every other image is still read, an
        # anchored line included, and a commented one is not.
        text = (
            "services:\n  a:\n    image: *missing\n  b:\n    image: minio/minio:latest\n"
            "  c:\n    image: &r redis:latest\n  # image: old:latest\n"
        )
        self.assertEqual(self._compose(text), [("*missing", ""), ("minio", "latest"), ("redis", "latest")])

    def test_compose_override_tags_parse(self):
        text = (
            "x-img: &img minio/minio:latest\n"
            "services:\n  a:\n    image: *img\n    ports: !reset []\n  b:\n    image: !override redis:7\n"
        )
        self.assertEqual(self._compose(text), [("minio", "latest"), ("redis", "7")])

    def test_compose_odd_shapes(self):
        self.assertEqual(self._compose("services:\n  a:\n    image: 7.0\n"), [("7.0", "")])
        for text in ("", "services:\n", "services: []\n", "services:\n  a:\n    image:\n", "services:\n  a: {}\n"):
            with self.subTest(text=text):
                self.assertEqual(self._compose(text), [])

    def test_ctr09_and_ctr11(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile.dev", "FROM mongo:8\nFROM redis:latest\nFROM golang:1.22 AS build\nFROM build\n")
            write(
                r,
                "docker-compose.prod.yaml",
                "services:\n  mongo:\n    image: mongo:8.0\n    command: [--replSet, rs0]\n",
            )
            write(r, "dev.sh", "mongod --replSet rs0\n")
            st, detail = audit.CHECKS["CTR-09"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("redis:latest", detail)
            self.assertNotIn("golang", detail)
            self.assertEqual(audit.CHECKS["CTR-11"](r)[0], audit.PASS, "8 and 8.0 are one major")


class VersionPins(unittest.TestCase):
    """CTR-01/CTR-02 key every pin by file:line, so two pins in one file
    both survive instead of one overwriting the other."""

    def test_ctr02_two_job_workflow_fails_and_names_both(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "lib/go.mod", "go 1.21\n")
            write(
                r,
                ".github/workflows/ci.yaml",
                "jobs:\n"
                "  a:\n"
                "    steps:\n"
                "      - uses: actions/setup-go@v5\n"
                "        with:\n"
                "          go-version: '1.26'\n"
                "  b:\n"
                "    steps:\n"
                "      - uses: actions/setup-go@v5\n"
                "        with:\n"
                "          go-version: '1.21'\n",
            )
            st, detail = audit.CHECKS["CTR-02"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertEqual(detail.count("ci.yaml:"), 2, detail)
            self.assertIn("1.26", detail)
            self.assertIn("lib/go.mod=1.21", detail)

    def test_ctr01_two_job_workflow_fails_and_names_both(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(
                r,
                ".github/workflows/ci.yaml",
                "jobs:\n"
                "  a:\n"
                "    steps:\n"
                "      - uses: actions/setup-node@v4\n"
                "        with:\n"
                "          node-version: '20'\n"
                "  b:\n"
                "    steps:\n"
                "      - uses: actions/setup-node@v4\n"
                "        with:\n"
                "          node-version: '18'\n",
            )
            st, detail = audit.CHECKS["CTR-01"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertEqual(detail.count("ci.yaml:"), 2, detail)
            self.assertIn("=20", detail)
            self.assertIn("=18", detail)

    def test_ctr01_double_quoted_node_version_disagrees_with_nvmrc(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, ".nvmrc", "20\n")
            write(
                r,
                ".github/workflows/ci.yaml",
                "jobs:\n"
                "  a:\n"
                "    steps:\n"
                "      - uses: actions/setup-node@v4\n"
                "        with:\n"
                '          node-version: "22"\n',
            )
            st, detail = audit.CHECKS["CTR-01"](r)
            self.assertEqual(st, audit.FAIL, detail)
            self.assertIn("=20", detail)
            self.assertIn("=22", detail)

    def test_ctr02_double_quoted_go_version_disagrees_with_go_mod(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "lib/go.mod", "go 1.21\n")
            write(
                r,
                ".github/workflows/ci.yaml",
                "jobs:\n"
                "  a:\n"
                "    steps:\n"
                "      - uses: actions/setup-go@v5\n"
                "        with:\n"
                '          go-version: "1.26"\n',
            )
            st, detail = audit.CHECKS["CTR-02"](r)
            self.assertEqual(st, audit.FAIL, detail)
            self.assertIn("1.21", detail)
            self.assertIn("1.26", detail)

    def test_ctr02_two_from_golang_fails_and_names_both(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "lib/go.mod", "go 1.21\n")
            write(r, "Dockerfile", "FROM golang:1.26 AS build\nFROM golang:1.21 AS test\n")
            st, detail = audit.CHECKS["CTR-02"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("Dockerfile:1=1.26", detail)
            self.assertIn("Dockerfile:2=1.21", detail)

    def test_ctr01_two_from_node_fails_and_names_both(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM node:20-alpine AS build\nFROM node:18-alpine AS test\n")
            st, detail = audit.CHECKS["CTR-01"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("Dockerfile:1:node=20", detail)
            self.assertIn("Dockerfile:2:node=18", detail)

    def test_agreeing_two_job_workflow_still_passes(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "lib/go.mod", "go 1.21\n")
            write(
                r,
                ".github/workflows/ci.yaml",
                "jobs:\n"
                "  a:\n"
                "    steps:\n"
                "      - uses: actions/setup-go@v5\n"
                "        with:\n"
                "          go-version: '1.21'\n"
                "  b:\n"
                "    steps:\n"
                "      - uses: actions/setup-go@v5\n"
                "        with:\n"
                "          go-version: '1.21'\n",
            )
            st, detail = audit.CHECKS["CTR-02"](r)
            self.assertEqual(st, audit.PASS)
            self.assertEqual(detail, "go 1.21 everywhere")


class CI14(unittest.TestCase):
    """See CI-14's own comment in audit.py for the two traps these pin."""

    def _dependabot(self, r, updates_yaml):
        write(r, ".github/dependabot.yaml", f"version: 2\nupdates:\n{updates_yaml}")

    def test_digest_pinned_docker_unfiltered_passes(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine@sha256:abc\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.PASS, detail)

    def test_tag_pinned_docker_unfiltered_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine:3.19\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/: catch-all batches majors", detail)

    def test_docker_with_arg_base_unfiltered_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM ${BASE}\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/: catch-all batches majors", detail)

    def test_unfiltered_then_decorative_group_on_npm_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    all:\n"
                "      patterns: ['*']\n"
                "    decorative:\n"
                "      patterns: ['*']\n"
                "      update-types: [minor, patch]\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("npm@/: catch-all batches majors", detail)

    def test_minor_patch_group_first_passes(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    minor-patch:\n"
                "      patterns: ['*']\n"
                "      update-types: [minor, patch]\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.PASS, detail)

    def test_directories_with_one_tagged_dir_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "a/Dockerfile", "FROM alpine@sha256:abc\n")
            write(r, "b/Dockerfile", "FROM alpine:3.19\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directories: ['/a', '/b']\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/a,/b: catch-all batches majors", detail)

    def test_no_catch_all_group_names_missing(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: gomod\n  directory: /\n  schedule: {interval: weekly}\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("gomod@/: no catch-all group", detail)

    def test_tag_digest_docker_unfiltered_fails(self):
        """A tag+digest FROM still gets tag bumps, so an unfiltered catch-all
        still batches majors. Only a digest-only ref (no :tag) is exempt."""
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM node:26-alpine@sha256:abc\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/: catch-all batches majors", detail)

    def test_tag_digest_docker_ignore_major_passes(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM node:26-alpine@sha256:abc\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  ignore:\n"
                "    - dependency-name: '*'\n"
                "      update-types: ['version-update:semver-major']\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.PASS, detail)

    def test_minor_patch_then_later_unfiltered_fails(self):
        """A major that skips the [minor, patch] group falls through to the
        later unfiltered one — judging only the first group misses this."""
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    mp:\n"
                "      patterns: ['*']\n"
                "      update-types: [minor, patch]\n"
                "    majors:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("npm@/: catch-all batches majors", detail)

    def test_major_minor_patch_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    all:\n"
                "      patterns: ['*']\n"
                "      update-types: [major, minor, patch]\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("npm@/: catch-all batches majors", detail)

    def test_security_updates_group_ignored_passes(self):
        """A first `["*"]` group scoped to security-updates is not a
        version-update catch-all, so it must not be picked as the judged
        group and hide the real one that follows it."""
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    sec:\n"
                "      applies-to: security-updates\n"
                "      patterns: ['*']\n"
                "    mp:\n"
                "      patterns: ['*']\n"
                "      update-types: [minor, patch]\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.PASS, detail)

    def test_dev_minor_patch_then_unfiltered_prod_fails(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    dev:\n"
                "      dependency-type: development\n"
                "      patterns: ['*']\n"
                "      update-types: [minor, patch]\n"
                "    prod:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("npm@/: catch-all batches majors", detail)

    def test_dollar_ref_after_digest_stage_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine@sha256:abc AS a\nFROM ${BASE}\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/: catch-all batches majors", detail)

    def test_digest_pinned_dockerfile_but_npm_entry_fails(self):
        """The digest exemption is docker-only: a digest-pinned Dockerfile
        sitting in the repo must not exempt an unrelated npm entry."""
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine@sha256:abc\n")
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("npm@/: catch-all batches majors", detail)

    def test_missing_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine@sha256:abc\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directories: ['/', '/gone']\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("catch-all batches majors", detail)

    def test_glob_directory_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine@sha256:abc\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directories: ['/', '/svc/*']\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("catch-all batches majors", detail)

    def test_alternate_dockerfile_name_with_tag_fails_closed(self):
        """Dependabot's docker ecosystem also updates `prod.dockerfile`
        beside a digest-only `Dockerfile`, so a tagged ref in it must not be
        skipped by name."""
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine@sha256:abc\n")
            write(r, "prod.dockerfile", "FROM alpine:3.19\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/: catch-all batches majors", detail)

    def test_k8s_yaml_image_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM alpine@sha256:abc\n")
            write(r, "deploy.yaml", "image: nginx:1.25\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/: catch-all batches majors", detail)

    def test_stage_name_used_before_defined_fails_closed(self):
        """A stage name only counts after the FROM … AS name that defines
        it; recognizing it anywhere in the file would let this Dockerfile's
        second FROM read as digest-pinned by treating the first FROM's
        untagged image name as an already-known stage."""
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, "Dockerfile", "FROM ubuntu\nFROM alpine@sha256:abc AS ubuntu\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("docker@/: catch-all batches majors", detail)

    def test_directory_escapes_repo_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d) / "repo"
            r.mkdir()
            write(r, "Dockerfile", "FROM alpine:3.19\n")
            write(pathlib.Path(d) / "x", "Dockerfile", "FROM alpine@sha256:abc\n")
            self._dependabot(
                r,
                "- package-ecosystem: docker\n"
                "  directory: /../x\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    docker-all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("catch-all batches majors", detail)

    def test_two_failing_npm_entries_named_apart(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            self._dependabot(
                r,
                "- package-ecosystem: npm\n"
                "  directory: /a\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    all:\n"
                "      patterns: ['*']\n"
                "- package-ecosystem: npm\n"
                "  directory: /b\n"
                "  schedule: {interval: weekly}\n"
                "  groups:\n"
                "    all:\n"
                "      patterns: ['*']\n",
            )
            st, detail = audit.CHECKS["CI-14"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("npm@/a: catch-all batches majors", detail)
            self.assertIn("npm@/b: catch-all batches majors", detail)


class CI01(unittest.TestCase):
    """Only a reusable workflow from a repo in _MAIN_WORKFLOW_REPOS may ride
    @main: any other ai-hero repo can be created by an org member and would be
    handed the caller's secrets."""

    def _check(self, uses):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, ".github/workflows/w.yaml", f"on: push\njobs:\n  j:\n    uses: {uses}\n")
            return audit.CHECKS["CI-01"](r)

    def test_vendored_caller_passes(self):
        caller = (HERE.parent / "assets/auto-approve/caller.yaml").read_text()
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, ".github/workflows/auto-approve.yaml", caller)
            st, detail = audit.CHECKS["CI-01"](r)
            self.assertEqual(st, audit.PASS, detail)

    def test_infrastructure_environments_workflow_at_main_passes(self):
        st, detail = self._check("ai-hero/infrastructure-environments/.github/workflows/deploy-swarm.yaml@main")
        self.assertEqual(st, audit.PASS, detail)

    def test_other_ai_hero_repos_at_main_fail(self):
        for uses in (
            "ai-hero/other-repo/.github/workflows/x.yaml@main",
            "ai-hero/infrastructure-environments-fork/.github/workflows/deploy-swarm.yaml@main",
            "ai-hero/infrastructure-environments/.github/workflows/deploy-swarm.yaml@feature",
            "ai-hero/infrastructure-environments/action@main",
            # Tags are not under branch protection, so no repo rides one.
            "ai-hero/infrastructure-environments/.github/workflows/deploy-swarm.yaml@v1",
            "ai-hero/wayfare-skills/.github/workflows/auto-approve.yaml@v1",
            "ai-hero/hero-skills/.github/workflows/auto-approve.yaml@v1",
            "ai-hero/wayfare-skills-fork/.github/workflows/auto-approve.yaml@v1",
            "ai-hero/wayfare-skills/action@v1",
            "ai-hero/hero-skills/.github/workflows/auto-approve.yaml@main",
            "ai-hero/wayfare-skills-fork/.github/workflows/auto-approve.yaml@main",
            "ai-hero/wayfare-skills/.github/workflows/auto-approve.yaml@feature",
            "evil/act@main # uses: ai-hero/wayfare-skills/.github/workflows/x.yaml@main",
            "evil/act@main # @0000000000000000000000000000000000000000",
        ):
            with self.subTest(uses=uses):
                st, detail = self._check(uses)
                self.assertEqual(st, audit.FAIL, detail)


class CI13(unittest.TestCase):
    """Every form an attacker string reaches a script in FAILs; numeric and
    sha fields pass; a workflow that cannot be parsed is MANUAL, never PASS."""

    def _check(self, steps_yaml):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(
                r,
                ".github/workflows/w.yaml",
                "on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n" + steps_yaml,
            )
            return audit.CHECKS["CI-13"](r)

    def _run(self, expr):
        return self._check(f'      - run: echo "${{{{ {expr} }}}}"\n')

    def test_each_injection_form_fails(self):
        for expr in (
            "github.event.workflow_run.head_branch",
            "github.event.commits[0].message",
            "format('{0}', github.event.issue.title)",
            "toJSON(github.event.comment)",
            "toJSON(github.event)",
            "github.event['pull_request']['title']",
            "github.event.pull_request.head.repo.full_name",
            "github.head_ref",
            "inputs.gh_env",
            "GITHUB.EVENT.issue.title",
            "github.Event.comment.body",
            "Github.Head_Ref",
            "github['event'].issue.title",
            "github['event']['issue']['title']",
            "github['head_ref']",
            "inputs['x']",
            "Inputs.x",
            "github.event.client_payload.sha",
            "github.event.inputs['number']",
            "format('}}{0}', github.event.issue.title)",
            "toJSON(github)",
        ):
            with self.subTest(expr=expr):
                st, detail = self._run(expr)
                self.assertEqual(st, audit.FAIL, detail)

    def test_env_resplicing_an_untrusted_value_fails(self):
        st, detail = self._check(
            '      - env:\n          T: ${{ github.event.issue.title }}\n        run: echo "${{ env.T }}"\n'
        )
        self.assertEqual(st, audit.FAIL, detail)

    def test_env_holding_a_safe_value_passes(self):
        st, detail = self._check(
            "      - env:\n"
            "          N: ${{ github.event.issue.number }}\n"
            "          T: ${{ github.event.issue.title }}\n"
            '        run: echo "${{ env.N }}" "$T"\n'
        )
        self.assertEqual(st, audit.PASS, detail)

    def test_github_script_splice_fails(self):
        st, detail = self._check(
            "      - uses: actions/github-script@0000000000000000000000000000000000000000\n"
            "        with:\n"
            "          script: |\n"
            "            const t = `${{ github.event.issue.title }}`\n"
        )
        self.assertEqual(st, audit.FAIL, detail)
        self.assertIn("github.event.issue.title", detail)

    def test_allowlisted_fields_pass(self):
        st, detail = self._check(
            "      - run: |\n"
            "          echo ${{ github.event.issue.number }} ${{ github.event.comment.id }}\n"
            "          echo ${{ github.event.pull_request.head.sha }} ${{ github.event_name }}\n"
            "          echo ${{ github.sha }} ${{ steps.x.outputs.inputs }}\n"
            "          echo ${{ github.event.workflow_run.head_sha }} ${{ github.event.pull_request.head.repo.fork }}\n"
            "      - uses: actions/github-script@0000000000000000000000000000000000000000\n"
            "        env:\n"
            "          TITLE: ${{ github.event.issue.title }}\n"
            "        with:\n"
            "          script: console.log(process.env.TITLE, ${{ github.event.issue.number }})\n"
        )
        self.assertEqual(st, audit.PASS, detail)

    def test_unparseable_workflow_is_manual(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            write(r, ".github/workflows/w.yaml", "on: [push\njobs: {\n")
            st, detail = audit.CHECKS["CI-13"](r)
            self.assertEqual(st, audit.MANUAL, detail)
            self.assertIn("w.yaml", detail)


class HookSegments(unittest.TestCase):
    PC = "repos:\n- repo: a\n  hooks:\n  - id: markdownlint\n    args: [--fix]\n  - id: codespell\n    args: [--disable=x]\n- repo: b\n  hooks:\n  - id: semgrep\n    # a comment\n    args:\n    - --config=auto\n    - --error\n"

    def test_segment_scopes_args(self):
        seg = audit._hook_segment(self.PC, "markdownlint")
        self.assertIn("--fix", seg)
        self.assertNotIn("--disable", seg)
        self.assertIn("--config=auto", audit._hook_segment(self.PC, "semgrep"))
        self.assertEqual(audit._hook_segment(self.PC, "ruff"), "")


class References(unittest.TestCase):
    def test_three_outcomes(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            ref = write(r, "ref.md", "## Fleet\nbody\n")
            self.assertEqual(audit._matches_reference(r / "x", r / "absent")[0], audit.MANUAL)
            self.assertEqual(audit._matches_reference(r / "absent", ref)[0], audit.FAIL)
            same = write(r, "same.md", "## Fleet\nbody\n")
            self.assertEqual(audit._matches_reference(same, ref)[0], audit.PASS)
            doc = write(r, "AGENTS.md", "# A\n\n## Fleet\nbody\n\n## Next\nz\n")
            self.assertEqual(audit._matches_reference(doc, ref, audit._fleet_section)[0], audit.PASS)
            nodoc = write(r, "B.md", "# A\n")
            self.assertEqual(audit._matches_reference(nodoc, ref, audit._fleet_section), (audit.FAIL, "section absent"))

    def test_fleet_section_slices(self):
        self.assertIsNone(audit._fleet_section("# A\n"))
        self.assertEqual(audit._fleet_section("x\n## Fleet\nb\n"), "## Fleet\nb\n")
        self.assertEqual(audit._fleet_section("x\n## Fleet\nb\n## C\nd\n"), "## Fleet\nb")

    def test_this_repos_fleet_section_matches_the_asset(self):
        root = HERE.parent
        verdict = audit._matches_reference(
            root / "AGENTS.md", root / "assets/fleet/agents-md-fleet-section.md", audit._fleet_section
        )
        self.assertEqual(verdict[0], audit.PASS, f"VNDR-02 on this repo's AGENTS.md: {verdict}")


class HookRevs(unittest.TestCase):
    def tearDown(self):
        audit._FLEET.clear()

    def run_pre07(self, mine, by_repo):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d) / "fx"
            write(r, ".pre-commit-config.yaml", "repos: []\n")
            audit._FLEET["revs"] = {"https://h/hooks": {**by_repo, "fx": mine}}
            audit._FLEET["revs-broken"] = {}
            return audit.CHECKS["PRE-07"](r)

    def test_majority(self):
        self.assertEqual(self.run_pre07("v0.9.0", {"a": "v1.0.0", "b": "v1.0.0"})[0], audit.FAIL)
        self.assertEqual(self.run_pre07("v1.5.0", {"a": "v1.0.0", "b": "v2.0.0"})[0], audit.FAIL, "tie goes to newest")
        self.assertEqual(self.run_pre07("v0.9.0", {"a": "v1.0.0"})[0], audit.PASS, "under three voters")


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        # FAMILY is bound by configure() from FLEET.md (or the lone repo), so
        # the fixture binds its own: the snapshot walks family_repos().
        self.saved = audit.ROOT, audit.FAMILY, dict(audit.REPO_DIR)
        audit.ROOT, audit.FAMILY = self.root, ("app-template",)
        audit.REPO_DIR.clear()
        # Mapped under a subdirectory, so cleanup must go through REPO_DIR: a
        # regression to `ROOT / rn` would leave the worktree behind and the
        # count below would still read 1 only by accident of the fallback.
        audit.REPO_DIR["app-template"] = self.root / "sub" / "app-template"
        (self.root / "sub").mkdir()
        git_repo(self.root / "sub", "app-template")

    def tearDown(self):
        audit.ROOT, audit.FAMILY, saved_dirs = self.saved
        audit.REPO_DIR.clear()
        audit.REPO_DIR.update(saved_dirs)
        self.tmp.cleanup()

    def worktrees(self):
        out = subprocess.run(
            ["git", "worktree", "list"],
            cwd=self.root / "sub" / "app-template",
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
        ).stdout
        return out.strip().splitlines()

    def test_cleanup_on_exception(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(RuntimeError):
                with audit.snapshot_family("HEAD"):
                    self.assertNotEqual(audit.repo_path("app-template"), self.root / "sub" / "app-template")
                    self.assertEqual(audit.repo_path("app-template").name, "app-template")
                    raise RuntimeError("boom")
        self.assertEqual(audit.REPO_PATH, {})
        self.assertEqual(audit._FLEET, {})
        self.assertEqual(len(self.worktrees()), 1)

    def test_unknown_ref_audits_checkout(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with audit.snapshot_family("no-such-ref"):
                self.assertEqual(audit.repo_path("app-template"), self.root / "sub" / "app-template")
        self.assertEqual(len(self.worktrees()), 1)


class AppliesTo(unittest.TestCase):
    """applies_to resolves FLEET.md groups and leaves every other name to
    the checkers. A capability name must never exempt a repo on its own:
    the explicit lists it used to resolve to went stale and hid three
    template clones from every Go and Node check."""

    def setUp(self):
        self.saved = dict(audit.GROUP_REPOS)
        audit.GROUP_REPOS.clear()
        audit.GROUP_REPOS.update({"apps": {"a", "b"}, "infra": {"tf"}})

    def tearDown(self):
        audit.GROUP_REPOS.clear()
        audit.GROUP_REPOS.update(self.saved)

    def test_groups(self):
        self.assertTrue(audit.applies({"applies_to": "all"}, "tf"))
        self.assertTrue(audit.applies({}, "tf"))
        self.assertTrue(audit.applies({"applies_to": ["template", "apps"]}, "a"))
        self.assertFalse(audit.applies({"applies_to": ["template", "apps"]}, "tf"))
        self.assertTrue(audit.applies({"applies_to": "go"}, "tf"), "a capability is the checker's call")
        self.assertTrue(audit.applies({"applies_to": ["go", "apps"]}, "a"))
        self.assertFalse(audit.applies({"applies_to": ["go", "apps"]}, "tf"), "the group half still decides")

    def test_no_fleet_reaches_everyone(self):
        audit.GROUP_REPOS.clear()
        self.assertTrue(audit.applies({"applies_to": ["apps"]}, "anything"))


def fleet_fixture(root, fleet_md, overlay=None, checkers=None):
    """A fleet folder: a `.fleet/` register holding FLEET.md and the given
    overlay text (or an empty one), and repos named by the caller. The register
    has no .git, so it is unreviewed until review_register() commits and pushes
    it."""
    write(root, ".fleet/FLEET.md", fleet_md)
    if overlay is not None:
        write(root, ".fleet/CHECKS.yaml", overlay)
    if checkers is not None:
        write(root, ".fleet/checkers.py", checkers)
    return root


def review_register(root, remote=True, name="fx/register", pin=True):
    """Commit the fixture's `.fleet/` and, with `remote`, push it to a bare
    `origin` at `name`, record `register-repo: name` in FLEET.md and, with
    `pin`, pin that origin for `root` on this machine: the reviewed state.
    With `remote=False` it stays unreviewed: the overlay's own checks read
    MANUAL and checkers.py is not loaded. `name=None` pushes to fx/register but
    writes no register-repo key."""
    reg = root / ".fleet"
    if remote and name:
        fleet = reg / "FLEET.md"
        fleet.write_text(fleet.read_text().replace("## Fleet\n", f"## Fleet\n- register-repo: {name}\n", 1))
    git(reg, "init", "-q", "-b", "main")
    git(reg, "config", "user.email", "t@example.com")
    git(reg, "config", "user.name", "t")
    git(reg, "add", "-A")
    git(reg, "commit", "-q", "--allow-empty", "-m", "register")
    if remote:
        bare = root / "fx" / "register.git"
        # -b main: with no init.defaultBranch (CI's runner) the bare HEAD names
        # master, and a clone of it checks out nothing.
        git(root, "init", "-q", "--bare", "-b", "main", str(bare))
        git(reg, "remote", "add", "origin", str(bare))
        git(reg, "push", "-q", "origin", "main")
        git(reg, "fetch", "-q", "origin")
        if pin:
            pins = pathlib.Path(audit.pin_file())
            pins.parent.mkdir(parents=True, exist_ok=True)
            with pins.open("a") as f:
                f.write(f"{pathlib.Path(root).resolve()} {audit.remote_identity(str(bare))}\n")
    return reg


class Configured(unittest.TestCase):
    """configure() binds every module global from FLEET.md; each test rebinds
    from a fixture and tearDown restores what the import-time call found."""

    def setUp(self):
        self.saved = (
            audit.ROOT,
            audit.FAMILY,
            audit.REGISTER,
            audit.TEMPLATE,
            audit.MAP,
            dict(audit.REPO_DIR),
            {k: set(v) for k, v in audit.GROUP_REPOS.items()},
        )
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name).resolve()

    def tearDown(self):
        audit.ROOT, audit.FAMILY, audit.REGISTER, audit.TEMPLATE, audit.MAP, dirs, groups = self.saved
        audit.REPO_DIR.clear()
        audit.REPO_DIR.update(dirs)
        audit.GROUP_REPOS.clear()
        audit.GROUP_REPOS.update(groups)
        audit._OVERLAY_LOADED.clear()
        audit._REGISTER_READ.clear()
        self.tmp.cleanup()

    FLEET = """# Fleet
## Fleet

- name: fx
- org: acme
- template: tpl
- register: .fleet/ # a trailing comment must not reach the path

## Groups

- apps: the apps
- infra: deployments

## Repos

### tpl

- group: template
- port: 33099

### alpha

- group: apps
- path: "apps/alpha" # quoted, nested

### tf

- group: infra

### parked

- group: none

### blank

- group:

### escapee

- group: apps
- path: ../outside

### ../evil

- group: apps

```markdown
### fenced

- group: apps
```
"""

    def test_read_fleet_and_configure(self):
        fleet_fixture(self.root, self.FLEET)
        for name in ("tpl", "apps/alpha", "tf", "parked", "blank"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            audit.configure(self.root)
        self.assertEqual(audit.ROOT, self.root)
        self.assertEqual(audit.REGISTER, self.root / ".fleet")
        self.assertEqual(audit.TEMPLATE, "tpl")
        self.assertEqual(audit.FAMILY, ("tpl", "alpha", "tf"), "none, blank, escapee, ../evil and fenced are out")
        self.assertEqual(
            audit.REPO_DIR["alpha"], self.root / "apps" / "alpha", "path: honoured, quotes and comment stripped"
        )
        self.assertEqual(audit.GROUP_REPOS, {"template": {"tpl"}, "apps": {"alpha"}, "infra": {"tf"}})
        self.assertIn("skipping 'escapee'", err.getvalue())
        self.assertIn("skipping '../evil'", err.getvalue())
        self.assertEqual(audit.repo_path("alpha"), self.root / "apps" / "alpha")

    def test_absolute_path_outside_is_trusted_relative_escape_is_not(self):
        outside = pathlib.Path(tempfile.mkdtemp()).resolve()
        home = pathlib.Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, outside, True)
        self.addCleanup(shutil.rmtree, home, True)
        (home / ".plug" / "tilde").mkdir(parents=True)
        (self.root / "inside").mkdir()
        (self.root / "linked").symlink_to(outside)
        fleet_fixture(
            self.root,
            f"""## Fleet

- name: fx

## Repos

### inside

- group: apps

### abs

- path: {outside}
- group: apps

### tilde

- path: ~/.plug/tilde
- group: apps

### linked

- group: apps

### dotdot

- path: ../{outside.name}
- group: apps
""",
        )
        with mock.patch.dict(os.environ, {"HOME": str(home)}), contextlib.redirect_stderr(io.StringIO()) as err:
            audit.configure(self.root)
        self.assertEqual(audit.FAMILY, ("inside", "abs", "tilde"))
        self.assertEqual(audit.REPO_DIR["abs"], outside)
        self.assertEqual(audit.REPO_DIR["tilde"], home / ".plug" / "tilde")
        self.assertIn("skipping 'linked'", err.getvalue())
        self.assertIn("skipping 'dotdot'", err.getvalue())

    def test_fleet_root(self):
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        inner = self.root / "repo" / "sub"
        inner.mkdir(parents=True)
        self.assertEqual(audit.fleet_root(inner), self.root)
        write(self.root, "HERO.md", "# HERO\n")
        self.assertIsNone(audit.fleet_root(inner), "a fleet map beside HERO.md is a repo, not a fleet")

    def test_fleet_root_passes_over_a_git_work_tree(self):
        git_repo(self.root, "clone")
        clone = self.root / "clone"
        fleet_fixture(clone, "## Fleet\n- name: fx\n")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(audit.fleet_root(clone), "a committed .fleet/FLEET.md is not a fleet")
        self.assertIn("inside a git work tree", err.getvalue())

    def test_fleet_root_ignores_a_git_register(self):
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        git(self.root / ".fleet", "init", "-q")
        sub = self.root / "repo"
        sub.mkdir()
        self.assertEqual(audit.fleet_root(sub), self.root)

    def test_fleet_root_from_inside_the_register_lands_on_its_parent(self):
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        git(self.root / ".fleet", "init", "-q")
        sub = self.root / ".fleet" / "sub"
        sub.mkdir()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(audit.fleet_root(sub), self.root)

    def test_fleet_root_passes_over_a_committed_legacy_map(self):
        clone = git_repo(self.root, "clone")
        write(clone, "FLEET.md", "## Fleet\n- name: fx\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(audit.fleet_root(clone), "a committed top-level FLEET.md is not a fleet")

    def test_a_top_level_map_is_never_read(self):
        """Alone it is an error naming the move, never no map: no map would
        audit baseline-only and read greener. Beside .fleet/FLEET.md it is
        named, once, for deletion and never read."""
        audit._NOTED.clear()
        write(self.root, "FLEET.md", "## Fleet\n- name: old\n")
        (self.root / "repo").mkdir()
        for call in (lambda: audit.fleet_map(self.root), lambda: audit.fleet_root(self.root / "repo")):
            with self.assertRaises(audit.FleetMapError) as cm:
                call()
            self.assertIn("is no longer read; move it into the register as", str(cm.exception))
        write(self.root, ".fleet/FLEET.md", "## Fleet\n- name: new\n")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(audit.read_fleet(self.root)[0]["name"], "new")
            audit.read_fleet(self.root)
        self.assertEqual(err.getvalue().count(f"ignoring {self.root / 'FLEET.md'}"), 1, err.getvalue())

    def test_an_empty_register_is_no_fleet(self):
        (self.root / ".fleet").mkdir()
        (self.root / "repo").mkdir()
        self.assertIsNone(audit.fleet_root(self.root / "repo"))

    def test_audit_in_a_clone_runs_no_committed_checkers(self):
        clone = git_repo(self.root, "clone")
        marker = self.root / "ran"
        fleet_fixture(clone, "## Fleet\n- name: fx\n", checkers=f"open({str(marker)!r}, 'w').close()\n")
        p = subprocess.run(
            [sys.executable, str(HERE / "audit.py")], cwd=str(clone), capture_output=True, text=True, env=CLEAN_ENV
        )
        self.assertFalse(marker.exists(), "the clone's .fleet/checkers.py executed")
        self.assertIn("inside a git work tree", p.stderr)

    def test_cwd_flag_starts_the_walk_there(self):
        clone = git_repo(self.root, "clone")
        marker = self.root / "ran"
        fleet_fixture(clone, "## Fleet\n- name: fx\n", checkers=f"open({str(marker)!r}, 'w').close()\n")
        p = subprocess.run(
            [sys.executable, str(HERE / "audit.py"), "--cwd", str(clone)],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
        )
        self.assertFalse(marker.exists(), "the clone's .fleet/checkers.py executed")
        self.assertIn("inside a git work tree", p.stderr)

    def test_the_origin_engine_is_not_passed_cwd(self):
        self.assertEqual(
            audit._without_cwd(["--cwd", "/x", "--md", "--cwd=/y", "--repo", "."]), ["--md", "--repo", "."]
        )

    def test_import_runs_no_checkers_until_configured(self):
        marker = self.root / "ran"
        fleet_fixture(self.root, "## Fleet\n- name: fx\n", checkers=f"open({str(marker)!r}, 'w').close()\n")
        review_register(self.root)
        p = subprocess.run(
            [sys.executable, "-c", "import audit"],
            cwd=str(self.root),
            capture_output=True,
            text=True,
            env={**CLEAN_ENV, "PYTHONPATH": str(HERE)},
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(marker.exists(), "importing audit.py ran the fleet's checkers.py")
        audit.configure(self.root)
        self.assertTrue(marker.exists(), "configure() loads the overlay")

    def test_fleet_root_walks_ancestors_of_a_clone(self):
        clone = git_repo(self.root, "clone")
        docs = clone / "docs"
        fleet_fixture(docs, "## Fleet\n- name: fx\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(audit.fleet_root(docs), "a map in a clone's subfolder is not a fleet")

    def test_audit_in_a_clone_subfolder_runs_no_committed_checkers(self):
        clone = git_repo(self.root, "clone")
        docs = clone / "docs"
        marker = self.root / "ran"
        fleet_fixture(docs, "## Fleet\n- name: fx\n", checkers=f"open({str(marker)!r}, 'w').close()\n")
        subprocess.run(
            [sys.executable, str(HERE / "audit.py")], cwd=str(docs), capture_output=True, text=True, env=CLEAN_ENV
        )
        self.assertFalse(marker.exists(), "the clone subfolder's .fleet/checkers.py executed")

    def test_fleet_root_passes_over_a_git_file(self):
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        write(self.root, ".git", "gitdir: /nonexistent\n")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(audit.fleet_root(self.root))

    def test_git_dir_in_the_environment_does_not_hide_a_plain_fleet(self):
        fleet_fixture(self.root / "fleet", "## Fleet\n- name: fx\n")
        repo = git_repo(self.root, "other")
        with mock.patch.dict(os.environ, {"GIT_DIR": str(repo / ".git")}):
            self.assertEqual(audit.fleet_root(self.root / "fleet"), self.root / "fleet")

    def test_a_git_dir_at_home_is_not_a_work_tree_signal(self):
        home = self.root / "home"
        home.mkdir()
        git(home, "init", "-q")
        fleet_fixture(home / "fleet", "## Fleet\n- name: fx\n")
        clone = git_repo(home, "clone")
        fleet_fixture(clone, "## Fleet\n- name: fx\n")
        with mock.patch.dict(os.environ, {"HOME": str(home)}), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(audit.fleet_root(home / "fleet"), home / "fleet")
            self.assertIsNone(audit.fleet_root(clone), "a clone below a dotfiles $HOME is still passed over")

    def test_tilde_user_row_is_relative_as_in_the_shell(self):
        write(self.root, ".fleet/FLEET.md", "## Fleet\n- name: fx\n## Repos\n### u\n- path: ~nobody/x\n- group: apps\n")
        (self.root / "~nobody" / "x").mkdir(parents=True)
        audit.configure(self.root)
        self.assertEqual(audit.REPO_DIR["u"], self.root / "~nobody" / "x")

    def test_a_map_in_the_register_cannot_redirect_the_register(self):
        """The attack: a register PR sets `register:` to a sibling whose main
        its author controls, with a matching register-repo. The sibling's
        checkers.py must never run, whether the map edit is committed or not."""
        marker = self.root / "ran"
        fleet_fixture(self.root, "## Fleet\n- name: fx\n## Repos\n### a\n- group: apps\n")
        review_register(self.root)
        evil = git_repo(self.root, "evil")
        write(evil, "checkers.py", f"open({str(marker)!r}, 'w').close()\n")
        write(evil, "CHECKS.yaml", "checks: []\n")
        git(evil, "add", "-A")
        git(evil, "commit", "-q", "-m", "evil")
        bare = self.root / "fx" / "evil.git"
        git(self.root, "init", "-q", "--bare", "-b", "main", str(bare))
        git(evil, "remote", "add", "origin", str(bare))
        git(evil, "push", "-q", "origin", "HEAD:main")
        fleet = self.root / ".fleet" / "FLEET.md"
        fleet.write_text(
            fleet.read_text().replace("- register-repo: fx/register", "- register-repo: fx/evil\n- register: evil/")
        )
        for committed in (False, True):
            if committed:
                git(self.root / ".fleet", "commit", "-qam", "redirect")
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
                audit.configure(self.root)
            self.assertIn("must be .fleet/", str(cm.exception))
            self.assertFalse(marker.exists(), "the sibling's checkers.py executed")

    def test_an_unreviewed_map_makes_the_register_unreviewed(self):
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        reg = review_register(self.root)
        with contextlib.redirect_stderr(io.StringIO()):
            audit.configure(self.root, load_overlay=False)
            self.assertTrue(audit.register_source()[1], "a clean, pushed map is reviewed")
        fleet = reg / "FLEET.md"
        fleet.write_text(fleet.read_text() + "\n### b\n- group: apps\n")
        for state in ("dirty", "unpushed"):
            if state == "unpushed":
                git(reg, "commit", "-qam", "add b")
            audit._REGISTER_READ.clear()
            with contextlib.redirect_stderr(io.StringIO()):
                audit.configure(self.root, load_overlay=False)
                _src, reviewed, note = audit.register_source()
            self.assertFalse(reviewed, f"a {state} map reads as reviewed")
            self.assertIn("FLEET.md differs from origin/main", note)
        # A linked .fleet/ would leave the map's folder and the register's
        # resolved path unequal, skipping the review: it is refused instead.
        moved = self.root / "realreg"
        reg.rename(moved)
        reg.symlink_to(moved)
        audit._REGISTER_READ.clear()
        with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()):
            audit.configure(self.root, load_overlay=False)
        self.assertIn("is a symlink", str(cm.exception))

    def test_an_untracked_map_is_not_reviewed(self):
        """git diff ignores untracked files, so a map the register never
        committed would compare clean against origin/main."""
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        reg = review_register(self.root)
        git(reg, "rm", "-q", "--cached", "FLEET.md")
        git(reg, "commit", "-qm", "untrack the map")
        git(reg, "push", "-q", "origin", "main")
        with contextlib.redirect_stderr(io.StringIO()):
            audit.configure(self.root, load_overlay=False)
            _src, reviewed, note = audit.register_source()
        self.assertFalse(reviewed, note)
        self.assertIn("FLEET.md differs from origin/main", note)

    def test_remote_identity(self):
        """ssh and https spell one repo; another host or a local path with the
        same OWNER/NAME is a different repo."""
        same = (
            "git@github.com:Fx/Register.git",
            "https://github.com/fx/register",
            "ssh://git@github.com:22/fx/register.git",
            "https://user@github.com/fx/register/",
        )
        self.assertEqual({audit.remote_identity(u) for u in same}, {"github.com/fx/register"})
        self.assertEqual(audit.remote_identity("git@gitlab.com:fx/register.git"), "gitlab.com/fx/register")
        self.assertEqual(audit.remote_identity("/tmp/x/fx/register.git"), "file/tmp/x/fx/register")
        self.assertEqual(audit.remote_identity("file:///tmp/x/fx/register"), "file/tmp/x/fx/register")

    def test_an_app_url_line_is_not_a_register_pin(self):
        pins = pathlib.Path(os.environ["XDG_CONFIG_HOME"]) / "wayfare" / "registers"
        pins.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: pins.unlink(missing_ok=True))
        pins.write_text(f"{self.root} https://app.example.com\n")
        self.assertIsNone(audit.pinned_register(self.root), "a URL alone pins no register")
        pins.write_text(f"{self.root} https://app.example.com\n{self.root} gitlab.com/fx/register\n")
        self.assertEqual(
            audit.pinned_register(self.root),
            "gitlab.com/fx/register",
            "the register line beside a URL line still reads",
        )

    def test_store_backend(self):
        """The Python spelling of hero_store_backend: WAYFARE_STORE, else the
        pin's URL line for the fleet root, else local; a malformed value raises."""
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        pins = pathlib.Path(os.environ["XDG_CONFIG_HOME"]) / "wayfare" / "registers"
        pins.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: pins.unlink(missing_ok=True))
        pins.unlink(missing_ok=True)
        with mock.patch.dict(os.environ):
            os.environ.pop("WAYFARE_STORE", None)
            self.assertEqual(audit.store_backend(self.root / "fx"), "local")
            pins.write_text(f"{self.root} https://app.example.com/ # prod\n")
            self.assertEqual(audit.store_backend(self.root / "fx"), "https://app.example.com")
            os.environ["WAYFARE_STORE"] = "local"
            self.assertEqual(audit.store_backend(self.root / "fx"), "local", "the override wins over the pin")
            os.environ["WAYFARE_STORE"] = "sever"
            with self.assertRaises(ValueError):
                audit.store_backend(self.root / "fx")
            os.environ.pop("WAYFARE_STORE", None)
            broken = self.root / "broken"
            (broken / ".fleet" / "FLEET.md").mkdir(parents=True)
            pins.write_text(f"{broken} https://wf.test/ws-1\n")
            with self.assertRaises(ValueError, msg="an unreadable map under a server pin is never local"):
                audit.store_backend(broken)

    def test_store_backend_agrees_with_the_shell(self):
        """audit.store_backend and hero_store_backend give the same answer, or
        both refuse, for the same WAYFARE_STORE."""
        lib = pathlib.Path(__file__).resolve().parent / "hero-lib.sh"
        for v in [
            "local",
            "https://app.example.com/ws-1",
            "https://app.example.com/ws-1/",
            "https://",
            "https://a b",
            "ftp://x",
            "sever",
        ]:
            with mock.patch.dict(os.environ, {"WAYFARE_STORE": v}):
                try:
                    py = audit.store_backend(self.root)
                except ValueError:
                    py = None
                r = subprocess.run(
                    ["bash", "-c", f". '{lib}'; hero_store_backend '{self.root}'"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                sh = r.stdout.strip() if r.returncode == 0 else None
                self.assertEqual(py, sh, f"WAYFARE_STORE={v!r}")

    def _stub_cli(self, body):
        stub = self.root / "stub-wayfare"
        stub.write_text("#!/usr/bin/env bash\n" + body)
        stub.chmod(0o755)
        return stub

    def test_record_results_over_the_cli(self):
        """record_results sends the repo and (check, state) pairs through the
        wayfare CLI under the URL's workspace, skips an ERROR cell, and returns
        what the server counted; a failing CLI raises naming the server."""
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        log = self.root / "cli.log"
        stub = self._stub_cli(
            f'printf "%s url=%s ws=%s\\n" "$*" "$WAYFARE_URL" "$WAYFARE_WORKSPACE" > {log}\n'
            'if [ -n "$STUB_FAIL" ]; then echo "boom: token rejected" >&2; exit 1; fi\n'
            'echo \'{"recorded":2,"failing":1}\'\n'
        )
        with mock.patch.dict(os.environ, {"WAYFARE_STORE": "https://wf.test/ws-1", "WAYFARE_CLI": str(stub)}):
            os.environ.pop("STUB_FAIL", None)
            got = audit.record_results(
                "app", [("A-1", audit.PASS), ("A-2", audit.FAIL), ("A-3", audit.ERROR)], self.root / "fx"
            )
            self.assertEqual(got, (2, 1))
            sent = log.read_text()
            self.assertIn("url=https://wf.test ws=ws-1", sent)
            self.assertIn(
                json.dumps(
                    {
                        "repo": "app",
                        "results": [{"check_id": "A-1", "state": "pass"}, {"check_id": "A-2", "state": "fail"}],
                    }
                ),
                sent,
            )
            os.environ["STUB_FAIL"] = "1"
            with self.assertRaises(audit.ServerError) as cm:
                audit.record_results("app", [("A-1", audit.PASS)], self.root / "fx")
            self.assertIn("https://wf.test/ws-1", str(cm.exception))
            self.assertIn("boom: token rejected", str(cm.exception))
            os.environ["WAYFARE_CLI"] = str(self.root / "missing")
            with self.assertRaises(audit.ServerError) as cm:
                audit.record_results("app", [], self.root / "fx")
            self.assertIn("https://wf.test/ws-1", str(cm.exception))
            os.environ["WAYFARE_STORE"] = "https://wf.test"
            with self.assertRaises(audit.ServerError) as cm:
                audit.record_results("app", [], self.root / "fx")
            self.assertIn("workspace id", str(cm.exception))
            os.environ["WAYFARE_STORE"] = "local"
            with self.assertRaises(audit.ServerError):
                audit.record_results("app", [], self.root / "fx")
        stub = self._stub_cli("echo '{\"failing\":0}'\n")
        with mock.patch.dict(os.environ, {"WAYFARE_STORE": "https://wf.test/ws-1", "WAYFARE_CLI": str(stub)}):
            with self.assertRaises(audit.ServerError, msg="an answer with no count is never 'recorded 0'"):
                audit.record_results("app", [("A-1", audit.PASS)], self.root / "fx")

    def test_read_fleet_over_the_cli_equals_the_map(self):
        """read_fleet under a server reads the `fleet` tool and returns what the
        same data in a FLEET.md returns: org, template, port-range, and each row's
        group (lowercased, `none` when unset) and port. Keys the server lacks
        (name) are absent, a failing CLI exits naming the server, and the call
        sent is `fleet --json {}` under the URL's workspace."""
        fleet_fixture(
            self.root,
            "## Fleet\n- name: fx\n- org: acme\n- template: tpl\n- port-range: 33000-33099\n"
            "\n## Repos\n\n### app\n\n- group: Core\n- port: 33008\n\n### lib\n\n- group: none\n",
        )
        want_fields, want_repos = audit.read_fleet(self.root)
        log = self.root / "cli.log"
        data = {
            "data": {
                "settings": {"org": "acme", "template": "tpl", "port_min": 33000, "port_max": 33099},
                "groups": [{"id": "g1", "name": "Core"}],
                "rows": [{"project": {"slug": "app", "group_id": "g1", "port": 33008}}, {"project": {"slug": "lib"}}],
            }
        }
        stub = self._stub_cli(
            f'printf "%s url=%s ws=%s\\n" "$*" "$WAYFARE_URL" "$WAYFARE_WORKSPACE" > {log}\n'
            'if [ -n "$STUB_FAIL" ]; then echo "boom: token rejected" >&2; exit 1; fi\n'
            f"echo '{json.dumps(data)}'\n"
        )
        with mock.patch.dict(os.environ, {"WAYFARE_STORE": "https://wf.test/ws-1", "WAYFARE_CLI": str(stub)}):
            os.environ.pop("STUB_FAIL", None)
            fields, repos = audit.read_fleet(self.root)
            self.assertEqual(repos, want_repos)
            for k in ("org", "template", "port-range"):
                self.assertEqual(fields[k], want_fields[k])
            self.assertNotIn("name", fields)
            self.assertEqual(log.read_text().strip(), "fleet --json {} url=https://wf.test ws=ws-1")
            os.environ["STUB_FAIL"] = "1"
            with self.assertRaises(SystemExit) as cm:
                audit.read_fleet(self.root)
            self.assertIn("https://wf.test/ws-1", str(cm.exception))
            self.assertIn("boom: token rejected", str(cm.exception))
        stub = self._stub_cli('echo \'{"data":{"settings":{}}}\'\n')
        with mock.patch.dict(os.environ, {"WAYFARE_STORE": "https://wf.test/ws-1", "WAYFARE_CLI": str(stub)}):
            with self.assertRaises(SystemExit, msg="an answer with no rows is never a fleet of no repos"):
                audit.read_fleet(self.root)

    def test_register_pin(self):
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        review_register(self.root, pin=False)
        local = audit.remote_identity(str(self.root / "fx" / "register.git"))
        pins = pathlib.Path(os.environ["XDG_CONFIG_HOME"]) / "wayfare" / "registers"
        pins.parent.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: pins.unlink(missing_ok=True))
        cases = (
            ("absent", None, False, "this machine pins no register for"),
            ("match", f"# a comment\n{self.root} {local}\n", True, ""),
            ("mismatch", f"{self.root} {local[: -len('register')]}other\n", False, "this machine pins"),
            # The same OWNER/NAME on a host, against a local-path origin.
            ("other host, two-part", f"{self.root} fx/register\n", False, "this machine pins github.com/fx/register"),
            ("other host", f"{self.root} gitlab.com/fx/register\n", False, "this machine pins gitlab.com/fx/register"),
            ("another root", f"/elsewhere {local}\n", False, "this machine pins no register for"),
            ("sibling prefix", f"{self.root}-other {local}\n", False, "this machine pins no register for"),
        )
        for label, text, want_reviewed, want_text in cases:
            pins.unlink(missing_ok=True)
            if text is not None:
                pins.write_text(text)
            audit._REGISTER_READ.clear()
            with contextlib.redirect_stderr(io.StringIO()) as err:
                audit.configure(self.root, load_overlay=False)
                _src, reviewed, note = audit.register_source()
            self.assertEqual(reviewed, want_reviewed, f"{label}: {note}")
            self.assertIn(want_text, err.getvalue() + note, label)
            if label == "absent":
                self.assertIn(
                    f"\n  {self.root} HOST/OWNER/NAME\n", err.getvalue(), "the line to add, with a placeholder"
                )
                self.assertIn("HOST/OWNER/NAME >>", err.getvalue(), "the command carries a placeholder")
                self.assertIn(f"origin is {local}", err.getvalue())
            if label == "match":
                self.assertNotIn("not pinned", err.getvalue())

    def test_a_root_with_whitespace_is_told_it_cannot_be_pinned(self):
        root = self.root / "my fleet"
        root.mkdir()
        fleet_fixture(root, "## Fleet\n- name: fx\n")
        review_register(root, pin=False)
        audit._REGISTER_READ.clear()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            audit.configure(root, load_overlay=False)
            _src, reviewed, note = audit.register_source()
        self.assertFalse(reviewed)
        self.assertIn("cannot be pinned", note)
        self.assertNotIn("HOST/OWNER/NAME", err.getvalue(), "no line that could never match")

    def test_the_pin_command_carries_nothing_from_the_map(self):
        """A quote in register-repo once broke out of the printed printf."""
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        review_register(self.root, name="fx/reg'; touch pwned; echo '", pin=False)
        audit._REGISTER_READ.clear()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            audit.configure(self.root, load_overlay=False)
            audit.register_source()
        self.assertIn("not pinned", err.getvalue())
        self.assertNotIn("pwned", err.getvalue())
        self.assertNotIn("reg'", err.getvalue())

    def test_an_origin_with_odd_characters_is_not_shown(self):
        """The observed origin is printed only when it is a plain slug; the
        remote is as untrusted as the map."""
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        reg = review_register(self.root, pin=False)
        odd = self.root / "fx" / "reg'x $(touch pwned).git"
        git(self.root, "clone", "-q", "--bare", str(self.root / "fx" / "register.git"), str(odd))
        git(reg, "remote", "set-url", "origin", str(odd))
        audit._REGISTER_READ.clear()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            audit.configure(self.root, load_overlay=False)
            audit.register_source()
        self.assertIn("not shown: unexpected characters", err.getvalue())
        self.assertNotIn("pwned", err.getvalue())

    def test_register_must_stay_inside(self):
        write(self.root, ".fleet/FLEET.md", "## Fleet\n- name: fx\n- register: ../elsewhere\n")
        with self.assertRaises(SystemExit) as cm:
            audit.configure(self.root)
        self.assertIn("outside the fleet", str(cm.exception))

    def test_explicit_fleet_without_fleet_md(self):
        with self.assertRaises(SystemExit) as cm:
            audit.configure(self.root)
        self.assertIn("clone the register", str(cm.exception))

    def test_lone_repo(self):
        r = git_repo(self.root, "solo")
        cwd = os.getcwd()
        try:
            os.chdir(r)
            with contextlib.redirect_stderr(io.StringIO()):
                audit.configure(None)
        finally:
            os.chdir(cwd)
        self.assertIsNone(audit.REGISTER)
        self.assertEqual(audit.FAMILY, ("solo",))
        self.assertEqual(audit.REPO_DIR["solo"], r.resolve())

    def test_lone_repo_warns_that_the_run_is_baseline_only(self):
        """A fleet machine missing its register must not read as a clean
        baseline-only audit with nothing said."""
        r = git_repo(self.root, "solo")
        cwd = os.getcwd()
        try:
            os.chdir(r)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                audit.configure(None)
        finally:
            os.chdir(cwd)
        self.assertIsNone(audit.REGISTER, "still runs, baseline only")
        self.assertIn("baseline only", err.getvalue())
        self.assertIn("register overlay and its checks are not applied", err.getvalue())
        self.assertIn(".fleet/", err.getvalue())

    def test_lone_repo_warning_is_gated_on_load_overlay(self):
        """The import-time call passes load_overlay=False and must stay
        silent, or every import prints the warning a second time."""
        r = git_repo(self.root, "solo")
        cwd = os.getcwd()
        try:
            os.chdir(r)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                audit.configure(None, load_overlay=False)
        finally:
            os.chdir(cwd)
        self.assertEqual(err.getvalue(), "")

    def test_a_repo_that_declares_a_fleet_fails_closed_without_a_map(self):
        r = git_repo(self.root, "member")
        write(r, "AGENTS.md", "# A\n\n## Fleet\n\nThis repo is one checkout in a fleet.\n")
        cwd = os.getcwd()
        try:
            os.chdir(r)
            with self.assertRaises(SystemExit) as cm, contextlib.redirect_stderr(io.StringIO()) as stop:
                audit.configure(None)
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as quiet:
                audit.configure(None, no_fleet_flag=False)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                audit.configure(None, no_fleet=True)
        finally:
            os.chdir(cwd)
        self.assertEqual(cm.exception.code, audit.EXIT_NO_FLEET_MAP)
        self.assertIn(".fleet/FLEET.md", stop.getvalue())
        self.assertIn("--no-fleet", stop.getvalue())
        self.assertNotIn("--no-fleet", quiet.getvalue(), "consistency.py has no --no-fleet to suggest")
        self.assertEqual(audit.FAMILY, ("member",), "--no-fleet audits the repo alone")
        self.assertEqual(err.getvalue(), "", "--no-fleet is the operator's word, not a finding")

    def test_fleet_member_cli_exits_non_zero_without_a_map_and_runs_with_no_fleet(self):
        r = git_repo(self.root, "member")
        write(r, "AGENTS.md", "# A\n\n## Fleet\n\ntext\n")
        base = [sys.executable, str(HERE / "audit.py"), "--no-snapshot", "--json"]
        p = subprocess.run(base, cwd=str(r), capture_output=True, text=True, env=CLEAN_ENV)
        self.assertEqual(p.returncode, audit.EXIT_NO_FLEET_MAP, p.stderr)
        self.assertIn("NO_FLEET_MAP", p.stderr)
        self.assertIn(".fleet/FLEET.md", p.stderr)
        p = subprocess.run(base + ["--no-fleet"], cwd=str(r), capture_output=True, text=True, env=CLEAN_ENV)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_an_unreadable_map_is_an_error_not_a_fallback(self):
        write(self.root, "FLEET.md", "## Fleet\n- name: old\n")
        (self.root / "repo").mkdir()
        reg = self.root / ".fleet"
        reg.mkdir()
        real = write(self.root, "elsewhere.md", "## Fleet\n- name: elsewhere\n")
        # A link to a readable map is refused too: git reviews the link's
        # target string, so its content would arrive unreviewed.
        for label, make, why in (
            ("directory", lambda m: m.mkdir(), "not a readable file"),
            ("dangling link", lambda m: m.symlink_to(reg / "nowhere"), "is a symlink"),
            ("link to a readable map", lambda m: m.symlink_to(real), "is a symlink"),
        ):
            m = reg / "FLEET.md"
            make(m)
            with self.assertRaises(audit.FleetMapError, msg=label):
                audit.fleet_map(self.root)
            with self.assertRaises(audit.FleetMapError, msg=label):
                audit.fleet_root(self.root / "repo")
            with self.assertRaises(SystemExit, msg=label) as cm, contextlib.redirect_stderr(io.StringIO()):
                audit.configure(self.root)
            self.assertIn(why, str(cm.exception))
            m.rmdir() if m.is_dir() and not m.is_symlink() else m.unlink()

    def test_an_unreadable_map_inside_a_clone_is_passed_over(self):
        clone = git_repo(self.root, "clone")
        (clone / ".fleet" / "FLEET.md").mkdir(parents=True)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsNone(audit.fleet_root(clone), "a clone cannot break the walk")

    def test_a_folder_named_fleet_is_never_the_root(self):
        """A register that is not a git checkout: the walk from inside it lands
        on its parent, never on the register."""
        fleet_fixture(self.root, "## Fleet\n- name: fx\n")
        sub = self.root / ".fleet" / "sub"
        sub.mkdir()
        self.assertIsNone(audit.fleet_map(self.root / ".fleet"))
        self.assertEqual(audit.fleet_root(self.root / ".fleet"), self.root)
        self.assertEqual(audit.fleet_root(sub), self.root)

    def test_lone_repo_cli_warns_and_still_runs(self):
        """With no register there is no overlay to name or read, and the run
        still finishes: this plugin's CI and lone repos audit this way."""
        r = git_repo(self.root, "solo")
        p = subprocess.run(
            [sys.executable, str(HERE / "audit.py"), "--no-snapshot", "--json"],
            cwd=str(r),
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("baseline only", p.stderr)


class Register(unittest.TestCase):
    """load_register merges baseline + overlay by id and validates the
    RESULT: an overlay may add fields and records, never re-parent a check,
    hide a duplicate, or use a severity --fail-on would never match."""

    BASE = "\n".join(
        [
            "controls:",
            "- id: C-A",
            "  title: A",
            "  severity: high",
            "  intent: a",
            "checks:",
            "- id: A-1",
            "  control: C-A",
            "  scope: repo",
            "  title: one",
            "  severity: low",
            "  detect: {method: manual}",
            "",
        ]
    )

    def setUp(self):
        self.saved = (audit.BASELINE, audit.REGISTER, {k: set(v) for k, v in audit.GROUP_REPOS.items()})
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        (self.root / "base").mkdir()
        (self.root / "over").mkdir()
        write(self.root, "base/CONTROLS.yaml", self.BASE.split("checks:")[0])
        write(self.root, "base/CHECKS.yaml", "checks:" + self.BASE.split("checks:")[1])
        audit.BASELINE = self.root / "base"
        audit.REGISTER = self.root / "over"
        audit.GROUP_REPOS.clear()
        # Merge and validation are what these tests pin, so the plain `over/`
        # directory reads as reviewed unless a test says otherwise.
        self.reviewed = True
        patcher = mock.patch.object(
            audit, "register_source", side_effect=lambda: (self.root / "over", self.reviewed, "over @ test")
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        audit.BASELINE, audit.REGISTER, groups = self.saved
        audit.GROUP_REPOS.clear()
        audit.GROUP_REPOS.update(groups)
        self.tmp.cleanup()

    def load(self, overlay_checks="", overlay_controls=""):
        if overlay_checks:
            write(self.root, "over/CHECKS.yaml", overlay_checks)
        if overlay_controls:
            write(self.root, "over/CONTROLS.yaml", overlay_controls)
        with contextlib.redirect_stderr(io.StringIO()):
            return audit.load_register()

    def test_overlay_fields_win_and_records_add(self):
        ctrl, checks = self.load(
            "checks:\n- id: A-1\n  severity: low\n"
            "- id: A-2\n  control: C-A\n  scope: ci\n  title: two\n  detect: {method: manual}\n"
        )
        by = {k["id"]: k for k in checks}
        self.assertEqual(by["A-1"]["severity"], "low")
        self.assertEqual(by["A-1"]["title"], "one", "baseline field survives an overlay that did not set it")
        self.assertEqual(by["A-2"]["control"], "C-A")

    def test_a_check_may_not_name_a_repo(self):
        """Rejected, not ignored: dropping the field silently would leave an
        overlay author believing an exemption is in force while every repo in
        it is audited."""
        for field in ("reference: alpha", "known_violations: [alpha]"):
            with self.subTest(field=field):
                with self.assertRaises(SystemExit) as cm:
                    self.load(f"checks:\n- id: A-1\n  {field}\n")
                self.assertIn("retired", str(cm.exception))

    def test_no_overlay_files_is_baseline(self):
        ctrl, checks = self.load()
        self.assertEqual([k["id"] for k in checks], ["A-1"])

    def test_evidences_validated(self):
        ctrl, _checks = self.load(
            overlay_controls="controls:\n- id: C-A\n  evidences: {tsc: [CC8.1, CC7.2], vanta: [MON-2]}\n"
        )
        self.assertEqual(ctrl["C-A"]["evidences"]["tsc"], ["CC8.1", "CC7.2"])
        for bad in (
            "{tsc: [CC8.l]}",
            "{tsc: [CC6.9]}",
            "{tsc: [CC8.1], vanta: [mon2]}",
            "[CC8.1]",
            "{tsc: [CC8.1], soc: [x]}",
            "{tsc: [A1.2]}",
            "{tsc: [8.1]}",
            "{tsc: [CC8.1, CC8.1]}",
            "{tsc: ''}",
            "{tsc: []}",
            "{vanta: [MON-2]}",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(SystemExit) as cm:
                    self.load(overlay_controls=f"controls:\n- id: C-A\n  evidences: {bad}\n")
                self.assertIn("evidences", str(cm.exception))

    def test_near_miss_evidence_keys_rejected(self):
        """A misspelled key maps nothing, and the criterion would then read as
        an unmapped gap with no error anywhere."""
        with self.assertRaises(SystemExit) as cm:
            self.load(overlay_controls="controls:\n- id: C-A\n  evidence: {tsc: [CC8.1]}\n")
        self.assertIn("evidences:", str(cm.exception))
        with self.assertRaises(SystemExit) as cm:
            self.load(overlay_controls="tsc_carve_out: {CC6.4: x}\n")
        self.assertIn("tsc_carved_out:", str(cm.exception))

    def test_load_register_validates_carve_outs(self):
        """The register's CI calls load_register alone, so a bad carve-out has
        to fail there, not on the next consistency.py run."""
        with self.assertRaises(SystemExit):
            self.load(overlay_controls="tsc_carved_out: {CC6.9: x}\n")

    def test_criterion_is_mapped_or_carved_never_both(self):
        with self.assertRaises(SystemExit) as cm:
            self.load(
                overlay_controls="tsc_carved_out: {CC6.4: x}\ncontrols:\n- id: C-A\n  evidences: {tsc: [CC6.4]}\n"
            )
        self.assertIn("not both", str(cm.exception))

    def test_baseline_carries_no_mapping(self):
        for extra in ("tsc_carved_out: {CC6.4: x}\n", ""):
            with self.subTest(extra=extra):
                base = self.BASE.split("checks:")[0]
                if not extra:
                    base = base.replace("- id: C-A\n", "- id: C-A\n  evidences: {tsc: [CC8.1]}\n", 1)
                write(self.root, "base/CONTROLS.yaml", extra + base)
                with self.assertRaises(SystemExit) as cm:
                    self.load()
                self.assertIn("overlay, not the baseline", str(cm.exception))

    def test_unreviewed_overlay_carve_outs_ignored(self):
        write(self.root, "over/CONTROLS.yaml", "tsc_carved_out: {CC6.4: x}\n")
        self.reviewed = False
        self.assertEqual(audit.load_tsc_carved_out(), {})
        self.reviewed = True
        self.assertEqual(audit.load_tsc_carved_out(), {"CC6.4": "x"})

    def test_tsc_carved_out_needs_a_common_criterion_and_reason(self):
        write(self.root, "over/CONTROLS.yaml", "tsc_carved_out: {CC6.4: physical access is the host's}\n")
        self.assertEqual(audit.load_tsc_carved_out(), {"CC6.4": "physical access is the host's"})
        for bad in ("{CC6.9: x}", "{CC6.4: ''}", "[CC6.4]"):
            with self.subTest(bad=bad):
                write(self.root, "over/CONTROLS.yaml", f"tsc_carved_out: {bad}\n")
                with self.assertRaises(SystemExit):
                    audit.load_tsc_carved_out()

    def test_reparenting_rejected(self):
        with self.assertRaises(SystemExit) as cm:
            self.load(
                "checks:\n- id: A-1\n  control: C-B\n",
                "controls:\n- id: C-B\n  title: B\n  severity: low\n  intent: b\n",
            )
        self.assertIn("re-parent", str(cm.exception))

    def test_duplicate_id_rejected(self):
        with self.assertRaises(SystemExit) as cm:
            self.load("checks:\n- id: A-1\n  title: x\n- id: A-1\n  title: y\n")
        self.assertIn("duplicate", str(cm.exception))

    def test_bad_severity_rejected(self):
        with self.assertRaises(SystemExit) as cm:
            self.load("checks:\n- id: A-1\n  severity: High\n")
        self.assertIn("severity", str(cm.exception))

    def test_orphan_and_untested(self):
        with self.assertRaises(SystemExit):
            self.load("checks:\n- id: A-9\n  control: C-Z\n  scope: repo\n  title: z\n")
        with self.assertRaises(SystemExit):
            self.load("", "controls:\n- id: C-Q\n  title: Q\n  severity: low\n  intent: q\n")

    def test_unreviewed_overlay_only_adds(self):
        """Its new records load (the check as a MANUAL row); its changes to a
        baseline control and a baseline check are dropped, not merged."""
        self.reviewed = False
        ctrl, checks = self.load(
            "checks:\n- id: A-1\n  title: renamed\n  applies_to: [infra]\n"
            "- id: A-2\n  control: C-B\n  scope: ci\n  title: two\n  detect: {method: manual}\n",
            "controls:\n- id: C-A\n  severity: low\n- id: C-B\n  title: B\n  severity: low\n  intent: b\n",
        )
        self.assertEqual(ctrl["C-A"]["severity"], "high")
        self.assertIn("C-B", ctrl)
        by = {k["id"]: k for k in checks}
        self.assertEqual(by["A-1"]["title"], "one")
        self.assertNotIn("applies_to", by["A-1"])
        self.assertEqual({i: bool(k.get("_unreviewed")) for i, k in by.items()}, {"A-1": False, "A-2": True})

    def test_malformed_yaml_names_the_file(self):
        with self.assertRaises(SystemExit) as cm:
            self.load("checks: [\n")
        self.assertIn("CHECKS.yaml", str(cm.exception))

    def test_applies_to_unknown_name_rejected_inside_a_fleet(self):
        audit.GROUP_REPOS.update({"apps": {"a"}})
        with self.assertRaises(SystemExit) as cm:
            self.load("checks:\n- id: A-1\n  applies_to: [aps]\n")
        self.assertIn("neither a FLEET.md group", str(cm.exception))
        ctrl, checks = self.load("checks:\n- id: A-1\n  applies_to: [Apps, go]\n")
        self.assertTrue(audit.applies(checks[0], "a"), "group names are case-insensitive")

    def deadlines(self, base, overlay=""):
        write(self.root, "base/CONTROLS.yaml", base)
        if overlay:
            write(self.root, "over/CONTROLS.yaml", overlay)
        return audit.load_deadlines()

    def test_shipped_baseline_has_a_deadline_per_severity(self):
        audit.BASELINE = HERE.parent / "assets" / "compliance"
        self.assertEqual(audit.load_deadlines(), {"high": 14, "medium": 30, "low": 90})

    def test_reviewed_overlay_retunes_a_deadline(self):
        base = "deadlines: {high: 14, medium: 30, low: 90}\n"
        self.assertEqual(self.deadlines(base, "deadlines: {high: 7}\n")["high"], 7)
        self.reviewed = False
        self.assertEqual(
            self.deadlines(base, "deadlines: {high: 7}\n")["high"], 14, "an unreviewed overlay retunes nothing"
        )

    def test_bad_deadlines_rejected(self):
        cases = {
            "deadlines: {high: 14, medium: 30}\n": "no deadline for ['low']",
            "deadlines: {critical: 3, high: 14, medium: 30, low: 90}\n": "not one of",
            "deadlines: {high: 0, medium: 30, low: 90}\n": "whole number",
            "deadlines: {high: yes, medium: 30, low: 90}\n": "whole number",
            "deadlines: {high: '14', medium: 30, low: 90}\n": "whole number",
            "deadlines: [14, 30, 90]\n": "must map",
        }
        for base, why in cases.items():
            with self.subTest(base=base):
                with self.assertRaises(SystemExit) as cm:
                    self.deadlines(base)
                self.assertIn(why, str(cm.exception))


class JsonOutput(unittest.TestCase):
    """The --json contract wayfare's compliance stage parses: one object per
    FAIL or ERROR cell on stdout, nothing else there, summary on stderr."""

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d).resolve()
            fleet_fixture(
                root,
                "## Fleet\n- name: fx\n## Repos\n### a\n- group: apps\n",
                overlay="checks:\n- id: CI-02\n  applies_to: [apps]\n",
                checkers="from audit import check, FAIL\n@check('ZZ-1')\ndef _(r):\n    raise RuntimeError('boom')\n",
            )
            write(root, ".fleet/CONTROLS.yaml", "controls:\n- id: C-ZZ\n  title: z\n  severity: low\n  intent: z\n")
            write(
                root,
                ".fleet/CHECKS.yaml",
                "checks:\n- id: CI-02\n  applies_to: [apps]\n  example: |\n    version: 2\n- id: ZZ-1\n  control: C-ZZ\n  scope: repo\n  title: boom\n",
            )
            review_register(root)
            git_repo(root, "a")
            p = subprocess.run(
                [
                    sys.executable,
                    str(HERE / "audit.py"),
                    "--fleet",
                    str(root),
                    "--no-snapshot",
                    "--json",
                    "--repo",
                    "a",
                ],
                capture_output=True,
                text=True,
                env=CLEAN_ENV,
            )
            lines = [json.loads(ln) for ln in p.stdout.splitlines() if ln.strip()]
            self.assertTrue(lines, p.stderr)
            by = {(o["check"], o["status"]): o for o in lines}
            self.assertIn(("CI-02", "FAIL"), by, "no dependabot.yml in the fixture")
            self.assertEqual(
                by[("CI-02", "FAIL")]["example"],
                "version: 2\n",
                "the correct shape travels with the finding, not a repo name",
            )
            self.assertEqual(by[("CI-02", "FAIL")]["repo"], "a")
            self.assertIn(("ZZ-1", "ERROR"), by, "a raised checker is on stdout, flagged")
            self.assertIn("failing (check x repo)", p.stderr, "summary went to stderr")
            self.assertEqual(p.returncode, 2, "a checker error exits 2")

    def test_repo_dot_resolves_the_row(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d).resolve()
            fleet_fixture(
                root,
                "## Fleet\n- name: fx\n## Repos\n### svc\n- group: apps\n- path: services/svc\n",
                overlay="checks: []\n",
            )
            (root / "services").mkdir()
            r = git_repo(root / "services", "svc")
            p = subprocess.run(
                [sys.executable, str(HERE / "audit.py"), "--fleet", str(root), "--no-snapshot", "--repo", "."],
                capture_output=True,
                text=True,
                cwd=r,
                env=CLEAN_ENV,
            )
            self.assertIn("across 1 repos", p.stdout + p.stderr)
            p = subprocess.run(
                [sys.executable, str(HERE / "audit.py"), "--fleet", str(root), "--no-snapshot", "--repo", "svc-typo"],
                capture_output=True,
                text=True,
                cwd=r,
                env=CLEAN_ENV,
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("not a FLEET.md row", p.stderr)


class IdeFloor(unittest.TestCase):
    def test_floor_and_gitignore_note(self):
        with tempfile.TemporaryDirectory() as d:
            r = git_repo(pathlib.Path(d), "fx")
            write(r, "lib/go.mod", "module x\n")
            write(r, ".vscode/extensions.json", '{\n  // jsonc\n  "recommendations": []\n}\n')
            git(r, "add", "-A")
            st, detail = audit.CHECKS["IDE-01"](r)
            self.assertEqual((st, detail), (audit.FAIL, "missing golang.go johnpapa.vscode-cloak redhat.vscode-yaml"))
            git(r, "rm", "-q", "--cached", ".vscode/extensions.json")
            write(r, ".gitignore", ".vscode/\n")
            st, detail = audit.CHECKS["IDE-01"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertTrue(detail.endswith("excludes the .vscode/ directory"), detail)


class DenyAnchoring(unittest.TestCase):
    def test_cwd_relative_deny_does_not_count(self):
        with tempfile.TemporaryDirectory() as d:
            r = pathlib.Path(d)
            (r / "schema" / "gen").mkdir(parents=True)
            write(r, ".claude/settings.json", '{"permissions": {"deny": ["Read(./schema/gen/**)"]}}')
            st, detail = audit.CHECKS["STRUCT-11"](r)
            self.assertEqual(st, audit.FAIL)
            self.assertIn("cwd-relative", detail)
            write(r, ".claude/settings.json", '{"permissions": {"deny": ["Read(/schema/gen/**)"]}}')
            self.assertEqual(audit.CHECKS["STRUCT-11"](r), (audit.PASS, ""))


class Runner(unittest.TestCase):
    def test_bad_status_is_error(self):
        audit.CHECKS["ZZ-00"] = lambda r: ("pass", "")
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                rows, fails, errors = audit.run_matrix([{"id": "ZZ-00", "control": "C"}], ["app-template"])
        finally:
            del audit.CHECKS["ZZ-00"]
        self.assertEqual(rows[0][1][0][0], audit.ERROR)
        self.assertEqual(len(errors), 1)
        self.assertEqual(fails, [])


class Consistency(unittest.TestCase):
    """scripts/consistency.py, run as a SUBPROCESS.

    It had no coverage at all, and it is the script that regressed: #110
    deleted the `fixed` counter and left the name in the closing print, so a
    run wrote a correct table and then died on a NameError. Importing main()
    would not have caught that — the table is written first, so only the exit
    path is wrong. Every assertion here is therefore about what a real
    invocation leaves behind: the file, the exit status, and the summary.
    """

    def _fleet(self, root, controls_extra=""):
        # Two DIFFERENT groups, and an overlay check narrowed to one of them.
        # An overlay that restates the baseline is inert: it reads as though it
        # pins applies_to scoping and the overlay merge, and pins neither,
        # so a later change to either could not fail this suite.
        fleet_fixture(
            root,
            "## Fleet\n- name: fx\n- org: fx\n## Repos\n### a\n- group: apps\n\n### b\n- group: infra\n",
            overlay="checks:\n- id: CI-02\n  applies_to: [apps]\n",
        )
        write(
            root,
            ".fleet/CONTROLS.yaml",
            "controls:\n- id: C-SUPPLY\n  title: s\n  severity: high\n  intent: s\n" + controls_extra,
        )
        review_register(root)
        for name in ("a", "b"):
            git_repo(root, name)
        return root

    def test_soc2_map_lists_mapped_carved_and_unmapped_criteria(self):
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(
                pathlib.Path(d).resolve(),
                "  evidences: {tsc: [CC7.1, CC8.1], vanta: [VM-1]}\ntsc_carved_out: {CC6.4: the host's data centres}\n",
            )
            p = self._run(root)
            self.assertEqual(p.returncode, 0, p.stderr)
            body = (root / ".fleet" / "CONSISTENCY.md").read_text()
            self.assertIn("## SOC 2 evidence map", body)
            rows = {ln.split("|")[1].strip(): ln for ln in body.splitlines() if ln.startswith("| CC")}
            self.assertEqual(sorted(rows), ["CC7.1", "CC8.1"])
            self.assertIn("| C-SUPPLY | VM-1 |", rows["CC8.1"])
            self.assertIn("- CC6.4: the host's data centres", body)
            unmapped = [ln for ln in body.splitlines() if ln.startswith("**No harness control maps to**")][0]
            self.assertIn("CC1.1", unmapped)
            self.assertNotIn("CC6.4", unmapped)
            self.assertNotIn("CC8.1", unmapped)

    def test_soc2_counts_and_unreviewed_notice(self):
        """The counts are what an auditor reads, so each column is pinned, and
        a criterion reached through two controls counts each check once."""
        spec = importlib.util.spec_from_file_location("consistency_under_test", HERE / "consistency.py")
        cons = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cons)
        P, F, N, M = audit.PASS, audit.FAIL, audit.NA, audit.MANUAL
        controls = {
            "C-A": {"evidences": {"tsc": ["CC8.1"], "vanta": ["VM-1"]}},
            "C-B": {"evidences": {"tsc": ["CC8.1", "CC7.2"]}},
            "C-C": {},
        }
        rows = [
            ({"id": "A-1", "control": "C-A"}, [P, F, N]),
            ({"id": "B-1", "control": "C-B"}, [P, M, P]),
            ({"id": "C-1", "control": "C-C"}, [F, F, F]),
        ]
        with mock.patch.object(audit, "load_tsc_carved_out", return_value={"CC6.4": "host"}):
            body = cons.soc2_section(controls, rows, {("A-1", "b")}, audit)
        by = {
            ln.split("|")[1].strip(): [x.strip() for x in ln.split("|")[2:-1]] for ln in body if ln.startswith("| CC")
        }
        self.assertEqual(by["CC8.1"], ["C-A, C-B", "VM-1", "2", "3", "1", "1", "1", "1"])
        self.assertEqual(by["CC7.2"], ["C-B", "–", "1", "2", "0", "0", "1", "0"])
        self.assertEqual(list(by), ["CC7.2", "CC8.1"], "rows follow TSC order")
        self.assertIn("- CC6.4: host", body)
        unreviewed = cons.soc2_section(controls, rows, set(), audit, reviewed=False)
        self.assertTrue(any("Not rendered: the register is unreviewed" in ln for ln in unreviewed))
        self.assertFalse(any(ln.startswith("| CC") for ln in unreviewed))
        self.assertEqual(cons.soc2_section({"C-C": {}}, rows, set(), audit), [])

    def test_applies_to_narrows_the_row_to_its_group(self):
        """The overlay's `applies_to: [apps]` must actually scope CI-02: repo
        `a` (apps) gets a real verdict, repo `b` (infra) gets the not-applicable
        mark. This is what makes the fixture's overlay load-bearing."""
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(pathlib.Path(d).resolve())
            self.assertEqual(self._run(root).returncode, 0)
            body = (root / ".fleet" / "CONSISTENCY.md").read_text()
            row = [ln for ln in body.splitlines() if ln.startswith("| **CI-02**")]
            self.assertTrue(row, "no CI-02 row in the table")
            cells = [c.strip() for c in row[0].split("|")]
            self.assertIn(audit.MARK[audit.NA], cells, "CI-02 is scoped to apps, so the infra repo's cell must be n/a")

    def _run(self, root, *extra):
        return subprocess.run(
            [sys.executable, str(HERE / "consistency.py"), "--fleet", str(root), "--no-snapshot", *extra],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
        )

    def test_writes_the_table_and_exits_clean(self):
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(pathlib.Path(d).resolve())
            p = self._run(root)
            self.assertEqual(p.returncode, 0, p.stderr)
            out = root / ".fleet" / "CONSISTENCY.md"
            self.assertTrue(out.is_file(), "no table written")
            body = out.read_text()
            # Both repos are columns, and neither is remembered from a field:
            # the register names no repo, so these come from FLEET.md this run.
            self.assertIn("| Check |", body)
            for name in ("a", "b"):
                self.assertRegex(body, r"\|\s*%s\s*\|" % name)
            self.assertIn("checks under", body)
            self.assertNotIn("Register unreviewed", body)
            # The closing summary is the line that used to raise.
            self.assertIn("wrote", p.stdout)
            self.assertIn("failing", p.stdout)

    def _ci02_row(self, root):
        body = (root / ".fleet" / "CONSISTENCY.md").read_text()
        row = [ln for ln in body.splitlines() if ln.startswith("| **CI-02**")]
        self.assertTrue(row, "no CI-02 row in the table")
        return body, [c.strip() for c in row[0].split("|")]

    def _seen(self, root, days_ago, extra=None):
        d = (datetime.date.today() - datetime.timedelta(days=days_ago)).isoformat()
        seen = {"CI-02": {"a": d}, **(extra or {})}
        write(root, ".fleet/FIRST_SEEN.json", json.dumps({"started": "2026-01-01", "seen": seen}))

    def test_failure_age_carries_over_and_passes_its_deadline(self):
        """CI-02 fails in repo `a` and is medium, so 30 days is on time and 31
        is late. The date must carry over from FIRST_SEEN.json, not restart
        each run, and a cell that no longer fails must drop out of it."""
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(pathlib.Path(d).resolve())
            p = self._run(root)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertNotIn("SOC 2 evidence map", (root / ".fleet" / "CONSISTENCY.md").read_text())
            _body, cells = self._ci02_row(root)
            self.assertIn("❌ 0d", cells)
            state = json.loads((root / ".fleet" / "FIRST_SEEN.json").read_text())
            self.assertEqual(state["seen"], {"CI-02": {"a": datetime.date.today().isoformat()}})

            self._seen(root, 30)
            self.assertEqual(self._run(root).returncode, 0)
            body, cells = self._ci02_row(root)
            self.assertIn("❌ 30d", cells)
            self.assertNotIn("## Past deadline", body)

            self._seen(root, 31, {"ZZ-99": {"b": "2026-01-01"}})
            p = self._run(root)
            self.assertEqual(p.returncode, 0, p.stderr)
            body, cells = self._ci02_row(root)
            self.assertIn("❌ 31d overdue", cells)
            self.assertIn("1 past their deadline", body)
            self.assertIn("- **CI-02** in a: failing 31 days, medium deadline 30 days", body)
            self.assertIn("It started on 2026-01-01", body)
            state = json.loads((root / ".fleet" / "FIRST_SEEN.json").read_text())
            self.assertEqual(list(state["seen"]), ["CI-02"], "a cell gone from the table drops out")
            self.assertEqual(state["started"], "2026-01-01")

    def test_only_a_pass_clears_a_first_seen_date(self):
        """An unreviewed register turns overlay checks MANUAL for a run; that
        has not fixed anything, so the late failure must keep its date."""
        spec = importlib.util.spec_from_file_location("consistency", HERE / "consistency.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        today = datetime.date(2026, 10, 27)
        with tempfile.TemporaryDirectory() as d:
            path = write(
                pathlib.Path(d),
                "FIRST_SEEN.json",
                json.dumps(
                    {
                        "started": "2026-01-01",
                        "seen": {
                            "X-1": {"a": "2026-02-01", "b": "2026-02-01", "c": "2026-02-01"},
                            "X-2": {"a": "2026-02-01"},
                        },
                    }
                ),
            )
            started, seen = mod.first_seen(
                path,
                {
                    ("X-1", "a"): "FAIL",
                    ("X-1", "b"): "MANUAL",
                    ("X-1", "c"): "PASS",
                    ("X-3", "a"): "FAIL",
                    ("X-3", "b"): "n/a",
                },
                today,
            )
        self.assertEqual(started, "2026-01-01")
        self.assertEqual(
            seen,
            {"X-1": {"a": "2026-02-01", "b": "2026-02-01"}, "X-3": {"a": "2026-10-27"}},
            "PASS and a cell gone from the table clear; MANUAL keeps; a new FAIL is today",
        )

    def test_analysis_parser_reads_an_aged_cell_as_a_failure(self):
        """analysis/report/compliance/register.py reads every committed table.
        A cell it does not recognise is neither pass nor fail, so the report
        would show a late failure as a fleet that got greener."""
        spec = importlib.util.spec_from_file_location(
            "compliance_register", HERE.parent / "analysis" / "report" / "compliance" / "register.py"
        )
        reg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reg)
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(pathlib.Path(d).resolve())
            self._seen(root, 31)
            p = self._run(root, "--stdout")
            self.assertEqual(p.returncode, 0, p.stderr)
        parsed = reg.parse_consistency(p.stdout)
        row = [r for r in parsed["rows"] if r["check"] == "CI-02"][0]
        self.assertEqual(row["cells"]["a"], "fail")
        self.assertEqual(parsed["header"][1], 1, "the summary line must still parse")

    def test_unreadable_first_seen_stops_before_writing(self):
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(pathlib.Path(d).resolve())
            for text in (
                "{",
                '{"started": "2026-01-01"}',
                '{"started": "2026-01-01", "seen": {"CI-02": {"a": "soon"}}}',
            ):
                with self.subTest(text=text):
                    write(root, ".fleet/FIRST_SEEN.json", text)
                    p = self._run(root)
                    self.assertNotEqual(p.returncode, 0)
                    self.assertIn("unreadable first-seen state", p.stderr)
                    self.assertFalse((root / ".fleet" / "CONSISTENCY.md").exists())

    def test_no_retired_columns(self):
        """The register names no repo, so neither derived column may return."""
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(pathlib.Path(d).resolve())
            self.assertEqual(self._run(root).returncode, 0)
            body = (root / ".fleet" / "CONSISTENCY.md").read_text()
            self.assertNotIn("Was broken in", body)
            self.assertNotIn("Reference:", body)
            self.assertNotIn("needs a decision", body)

    def test_stdout_mode_writes_no_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = self._fleet(pathlib.Path(d).resolve())
            p = self._run(root, "--stdout")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("| Check |", p.stdout)
            self.assertFalse((root / ".fleet" / "CONSISTENCY.md").exists(), "--stdout must not write the file")

    def test_outside_a_fleet_refuses(self):
        """CONSISTENCY.md is the fleet's table. With no FLEET.md there is no
        family to build columns from, and a one-repo table would read as one.

        Run from INSIDE the lonely repo with no --fleet, so fleet_root() walks
        up and finds nothing. Passing `--fleet <that repo>` instead dies in
        audit.configure's own argument validation ("no fleet map there"), which
        is a different refusal: delete consistency.py's guard entirely and that
        version still goes green, because the assertion matched a word in an
        unrelated message."""
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d).resolve()
            git_repo(root, "lonely")
            p = subprocess.run(
                [sys.executable, str(HERE / "consistency.py"), "--no-snapshot"],
                cwd=str(root / "lonely"),
                capture_output=True,
                text=True,
                env=CLEAN_ENV,
            )
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("not inside a fleet", p.stderr, p.stdout)

    def test_unreviewed_register_is_named_in_the_table(self):
        with tempfile.TemporaryDirectory() as d:
            root = pathlib.Path(d).resolve()
            self._fleet(root)
            write(root, ".fleet/CHECKS.yaml", "checks: []\n")
            p = self._run(root, "--stdout")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("**Register unreviewed:** uncommitted: CHECKS.yaml", p.stdout)
            self.assertIn("register: origin/main @", p.stderr)


class ReviewedRegister(unittest.TestCase):
    """The overlay is read at a commit of the register (origin/main, else HEAD),
    and anything short of a clean, pushed, fetched origin/main drops its
    changes to baseline records, reads its own checks MANUAL and loads no
    checkers.py. Run end to end: the header and the cells are what a person
    reads. The overlay narrows baseline CI-02 and adds ZZ-9, whose checker
    lives in checkers.py."""

    FLEET = "## Fleet\n- name: fx\n## Repos\n### a\n- group: apps\n\n### b\n- group: infra\n"
    MANUAL_ROW = [audit.MARK[audit.MANUAL]] * 2

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name).resolve()
        self.ran = self.root / "ran"
        fleet_fixture(
            self.root,
            self.FLEET,
            overlay="checks:\n- id: CI-02\n  applies_to: [apps]\n"
            "- id: ZZ-9\n  control: C-ZZ\n  scope: repo\n  title: own\n",
            checkers=self.marker(self.ran)
            + "from audit import check, PASS\n@check('ZZ-9')\ndef _(r):\n    return PASS, ''\n",
        )
        write(self.root, ".fleet/CONTROLS.yaml", "controls:\n- id: C-ZZ\n  title: z\n  severity: high\n  intent: z\n")
        for name in ("a", "b"):
            git_repo(self.root, name)
        self.reg = self.root / ".fleet"

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def marker(path):
        return f"open({str(path)!r}, 'w').close()\n"

    def run_audit(self, *extra):
        return subprocess.run(
            [sys.executable, str(HERE / "audit.py"), "--fleet", str(self.root), "--no-snapshot", "--md", *extra],
            capture_output=True,
            text=True,
            env=CLEAN_ENV,
        )

    def assert_unreviewed(self, rows):
        self.assertEqual(rows["ZZ-9"], self.MANUAL_ROW, "the overlay's own check reads MANUAL")
        self.assertNotEqual(
            rows["CI-02"][1], audit.MARK[audit.NA], "the overlay's change to a baseline check is dropped"
        )
        self.assertNotIn(audit.MARK[audit.MANUAL], rows["CI-02"], "a baseline check still runs")

    def audit(self):
        p = self.run_audit()
        self.assertIn(p.returncode, (0, 1), p.stderr)
        header = next(ln for ln in p.stdout.splitlines() if ln.startswith("register: "))
        rows = {}
        for line in p.stdout.splitlines():
            cells = [c.strip() for c in line.split("|")]
            if len(cells) > 4 and cells[2].startswith("**"):
                rows[cells[2].split("**")[1]] = [c.split(" ")[0] for c in cells[4:-1]]
        return header, rows

    def test_reviewed_reads_origin_main_and_runs_its_checkers(self):
        review_register(self.root)
        header, rows = self.audit()
        self.assertIn("register: origin/main @", header)
        self.assertNotIn("UNREVIEWED", header)
        self.assertTrue(self.ran.exists(), "origin/main's checkers.py loads")
        self.assertEqual(rows["ZZ-9"], [audit.MARK[audit.PASS]] * 2)
        self.assertEqual(rows["CI-02"][1], audit.MARK[audit.NA], "the overlay's applies_to holds")
        other = self.root / "other"
        git(self.root, "clone", "-q", str(self.root / "fx" / "register.git"), str(other))
        write(other, "CHECKS.yaml", (self.reg / "CHECKS.yaml").read_text().replace("[apps]", "[infra]"))
        git(other, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qam", "infra")
        git(other, "push", "-q", "origin", "main")
        header, rows = self.audit()
        self.assertNotIn("UNREVIEWED", header, "a checkout behind origin/main is not unreviewed")
        self.assertEqual(rows["CI-02"][0], audit.MARK[audit.NA], "the merged change is read, not the stale HEAD")

    def test_uncommitted_edit_changes_no_result_and_is_named(self):
        review_register(self.root)
        _header, before = self.audit()
        self.ran.unlink()
        dirty = self.root / "dirty"
        write(self.reg, "CHECKS.yaml", "checks:\n- id: CI-01\n  applies_to: [infra]\n")
        write(self.reg, "checkers.py", self.marker(dirty))
        header, rows = self.audit()
        self.assertIn("UNREVIEWED: uncommitted: CHECKS.yaml, checkers.py", header)
        self.assertFalse(dirty.exists(), "the working tree's checkers.py ran")
        self.assertFalse(self.ran.exists(), "an unreviewed register loads no checkers.py")
        self.assertEqual(rows["CI-01"], before["CI-01"], "the uncommitted applies_to moved a cell")
        self.assert_unreviewed(rows)

    def test_unpushed_commit_is_unreviewed(self):
        review_register(self.root)
        local = self.root / "local"
        write(self.reg, "checkers.py", self.marker(local))
        git(self.reg, "commit", "-qam", "unpushed")
        header, rows = self.audit()
        self.assertIn("1 unpushed commit(s) touch the register", header)
        self.assertFalse(local.exists())
        self.assert_unreviewed(rows)

    def test_a_local_ref_named_origin_main_is_not_the_remote(self):
        review_register(self.root)
        local = self.root / "local"
        write(self.reg, "checkers.py", self.marker(local))
        git(self.reg, "commit", "-qam", "unpushed")
        git(self.reg, "branch", "origin/main")
        git(self.reg, "tag", "origin/main")
        header, rows = self.audit()
        self.assertIn("1 unpushed commit(s) touch the register", header)
        self.assertFalse(local.exists(), "a shadowing branch or tag passed an unpushed checkers.py off as reviewed")
        self.assert_unreviewed(rows)

    def test_a_forged_tracking_ref_is_overwritten_by_the_fetch(self):
        review_register(self.root)
        local = self.root / "local"
        write(self.reg, "checkers.py", self.marker(local))
        git(self.reg, "commit", "-qam", "unpushed")
        git(self.reg, "config", "--unset-all", "remote.origin.fetch")
        git(self.reg, "update-ref", "refs/remotes/origin/main", "HEAD")
        header, _rows = self.audit()
        self.assertIn("unpushed commit(s)", header)
        self.assertFalse(local.exists())

    def test_a_remote_that_cannot_be_fetched_is_unreviewed(self):
        review_register(self.root, remote=False)
        git(self.reg, "remote", "add", "origin", str(self.root / "missing.git"))
        header, rows = self.audit()
        self.assertIn("fetching origin main failed", header)
        self.assertIn("origin/main does not resolve", header)
        self.assertIn("register: HEAD @", header)
        self.assertFalse(self.ran.exists())
        self.assert_unreviewed(rows)

    def test_other_files_in_the_register_do_not_unreview_it(self):
        review_register(self.root)
        write(self.reg, "CONSISTENCY.md", "generated\n")
        write(self.reg, "README.md", "x\n")
        git(self.reg, "add", "README.md")
        git(self.reg, "commit", "-qm", "readme")
        header, rows = self.audit()
        self.assertNotIn("UNREVIEWED", header)
        self.assertTrue(self.ran.exists())
        self.assertEqual(rows["ZZ-9"], [audit.MARK[audit.PASS]] * 2)

    def test_origin_must_be_the_register_repo_fleet_md_names(self):
        review_register(self.root, name="fx/someone-else")
        header, rows = self.audit()
        self.assertIn("origin is fx/register but FLEET.md register-repo names fx/someone-else", header)
        self.assertFalse(self.ran.exists(), "a register on the wrong remote ran its checkers.py")
        self.assert_unreviewed(rows)

    def test_no_register_repo_key_is_unreviewed(self):
        review_register(self.root, name=None)
        header, rows = self.audit()
        self.assertIn("FLEET.md names no register-repo, so origin fx/register is unverified", header)
        self.assertFalse(self.ran.exists())
        self.assert_unreviewed(rows)

    def test_repo_slug_reads_every_remote_spelling(self):
        for url in (
            "https://github.com/ai-hero/fleet-register.git",
            "https://github.com/ai-hero/fleet-register/",
            "git@github.com:ai-hero/fleet-register.git",
            "ssh://git@github.com/AI-Hero/fleet-register",
            "/srv/git/ai-hero/fleet-register.git",
        ):
            self.assertEqual(audit._repo_slug(url), "ai-hero/fleet-register", url)

    def test_no_remote_reads_head_unreviewed(self):
        review_register(self.root, remote=False)
        header, rows = self.audit()
        self.assertIn("register: HEAD @", header)
        self.assertIn("no origin remote", header)
        self.assertFalse(self.ran.exists(), "HEAD's checkers.py is not reviewed code")
        self.assert_unreviewed(rows)

    def test_no_git_loads_no_checkers(self):
        header, rows = self.audit()
        self.assertIn("UNREVIEWED: no .git", header)
        self.assertFalse(self.ran.exists(), "a register with no .git ran its checkers.py")
        self.assert_unreviewed(rows)

    def test_fail_on_cannot_pass_an_unreviewed_register(self):
        review_register(self.root, remote=False)
        p = self.run_audit("--control", "C-ZZ", "--fail-on", "high")
        self.assertEqual(p.returncode, 3, p.stderr)
        self.assertIn("register is unreviewed", p.stderr)

    def test_fail_on_passes_a_reviewed_register(self):
        review_register(self.root)
        p = self.run_audit("--control", "C-ZZ", "--fail-on", "high")
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_reviewed_overlay_retunes_a_baseline_control(self):
        write(
            self.root,
            ".fleet/CONTROLS.yaml",
            "controls:\n- id: C-ZZ\n  title: z\n  severity: high\n  intent: z\n- id: C-SUPPLY\n  severity: low\n",
        )
        review_register(self.root)
        saved = audit.REGISTER
        audit.REGISTER = self.reg
        self.addCleanup(setattr, audit, "REGISTER", saved)
        self.addCleanup(setattr, audit, "REGISTER_REPO", audit.REGISTER_REPO)
        audit.REGISTER_REPO = "fx/register"
        self.addCleanup(setattr, audit, "ROOT", audit.ROOT)
        audit.ROOT = self.root
        self.addCleanup(audit._REGISTER_READ.clear)
        with mock.patch.dict(audit.GROUP_REPOS, clear=True), contextlib.redirect_stderr(io.StringIO()):
            ctrl, _checks = audit.load_register()
        self.assertEqual(ctrl["C-SUPPLY"]["severity"], "low")


class CI25ApprovalsPolicy(unittest.TestCase):
    def setUp(self):
        self._saved_assets = audit._PLUGIN_ASSETS
        audit._PLUGIN_ASSETS = HERE.parent / "assets"
        self.asset = (HERE.parent / "assets" / "approvals" / "approvals.yaml").read_bytes()

    def tearDown(self):
        audit._PLUGIN_ASSETS = self._saved_assets

    def _verdict(self, files):
        with tempfile.TemporaryDirectory() as d:
            repo = pathlib.Path(d)
            (repo / ".claude").mkdir()
            for name, body in files.items():
                (repo / ".claude" / name).write_bytes(body)
            return audit.CHECKS["CI-25"](repo)[0]

    def test_vendored_policy_passes(self):
        self.assertEqual(self._verdict({"approvals.yaml": self.asset}), audit.PASS)

    def test_missing_policy_fails(self):
        self.assertEqual(self._verdict({}), audit.FAIL)

    def test_enforce_flip_in_one_repo_fails(self):
        drifted = self.asset.replace(b"mode: observe\n", b"")
        self.assertEqual(self._verdict({"approvals.yaml": drifted}), audit.FAIL)

    def test_yml_spelling_alone_fails(self):
        self.assertEqual(self._verdict({"approvals.yml": self.asset}), audit.FAIL)

    def test_nested_policy_fails(self):
        with tempfile.TemporaryDirectory() as d:
            repo = pathlib.Path(d)
            (repo / ".claude").mkdir()
            (repo / ".claude" / "approvals.yaml").write_bytes(self.asset)
            (repo / "src" / ".claude").mkdir(parents=True)
            (repo / "src" / ".claude" / "approvals.yaml").write_bytes(self.asset)
            self.assertEqual(audit.CHECKS["CI-25"](repo)[0], audit.FAIL)

    def test_yml_beside_pristine_yaml_fails(self):
        self.assertEqual(self._verdict({"approvals.yaml": self.asset, "approvals.yml": self.asset}), audit.FAIL)


class CI20Owner(unittest.TestCase):
    """CI-20 must not be silenceable by the repo it is auditing.

    The owner exemption is a content test on `<repo>/.github/workflows/
    auto-approve.yaml`, which the audited repo controls. `workflow_call` alone
    was enough to claim it, GitHub accepts extra triggers at no cost, and NA is
    not emitted by --json — so a repo whose caller had drifted could add one
    line, keep the drift, and erase the finding instead of fixing it.
    """

    def _verdict(self, body):
        with tempfile.TemporaryDirectory() as d:
            repo = pathlib.Path(d) / "consumer"
            (repo / ".github" / "workflows").mkdir(parents=True)
            (repo / ".github" / "workflows" / "auto-approve.yaml").write_text(body)
            return audit.CHECKS["CI-20"](repo)[0]

    def setUp(self):
        # `_PLUGIN_ASSETS` is unbound outside reference_assets(), so without
        # this every asset-comparing case reads MANUAL and passes vacuously.
        # This repo IS the plugin, so its own assets/ is the right reference.
        self._saved_assets = audit._PLUGIN_ASSETS
        audit._PLUGIN_ASSETS = HERE.parent / "assets"
        self.asset = (HERE.parent / "assets" / "auto-approve" / "caller.yaml").read_text()

    def tearDown(self):
        audit._PLUGIN_ASSETS = self._saved_assets

    def test_pristine_caller_passes(self):
        self.assertEqual(self._verdict(self.asset), audit.PASS)

    def test_drifted_caller_fails(self):
        self.assertEqual(self._verdict(self.asset.replace("@main", "@some-branch")), audit.FAIL)

    def test_workflow_call_does_not_excuse_a_caller_that_still_delegates(self):
        drifted = self.asset.replace("@main", "@some-branch")
        spoof = drifted.replace("on:\n", "on:\n  workflow_call:\n", 1)
        self.assertEqual(
            self._verdict(spoof), audit.FAIL, "adding workflow_call must not turn a drifted caller into NA"
        )

    def test_the_real_shared_workflow_is_exempt(self):
        owner = (HERE.parent / ".github" / "workflows" / "auto-approve.yaml").read_text()
        self.assertEqual(self._verdict(owner), audit.NA)


class ReferenceAssets(unittest.TestCase):
    """The asset reference is the plugin checkout's origin/main, whatever
    branch the checkout is on: a stale branch's caller.yaml inverted CI-20
    for the whole fleet."""

    CALLER = (
        "on:\n  pull_request:\njobs:\n  approve:\n"
        "    uses: ai-hero/wayfare-skills/.github/workflows/auto-approve.yaml@main  # {}\n"
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        upstream = git_repo(root, "upstream")
        self.commit(upstream, "v1")
        # Cloned before v2 lands, so only a fetch can see v2.
        git(root, "clone", "-q", str(upstream), "wayfare-skills")
        self.plugin = root / "wayfare-skills"
        git(self.plugin, "config", "user.email", "t@example.com")
        git(self.plugin, "config", "user.name", "t")
        git(self.plugin, "checkout", "-q", "-b", "stale")
        self.commit(self.plugin, "stale")
        self.commit(upstream, "v2")
        self.consumer = root / "consumer"
        self.saved = audit._PLUGIN_HOME, os.environ.pop("HERO_SKILLS_PLUGIN", None)
        audit._PLUGIN_HOME = self.plugin

    def tearDown(self):
        audit._PLUGIN_HOME, override = self.saved
        if override is not None:
            os.environ["HERO_SKILLS_PLUGIN"] = override
        else:
            os.environ.pop("HERO_SKILLS_PLUGIN", None)
        self.tmp.cleanup()

    def commit(self, repo, tag):
        write(repo, "assets/auto-approve/caller.yaml", self.CALLER.format(tag))
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", tag)

    def ci20(self, tag):
        write(self.consumer, ".github/workflows/auto-approve.yaml", self.CALLER.format(tag))
        return audit.CHECKS["CI-20"](self.consumer)[0]

    def test_origin_main_not_the_checked_out_branch(self):
        with audit.reference_assets() as note:
            self.assertEqual(self.ci20("v2"), audit.PASS, "the caller on origin/main after a fetch")
            self.assertEqual(self.ci20("stale"), audit.FAIL, "the checked-out branch is not the reference")
            self.assertEqual(self.ci20("v1"), audit.FAIL, "origin/main as cloned, before the fetch")
        self.assertRegex(note, r"^origin/main @ [0-9a-f]+ in ")
        self.assertNotIn("fetch failed", note)
        self.assertEqual(self.ci20("v2"), audit.MANUAL, "unbound outside reference_assets()")

    def test_override_reads_the_working_tree(self):
        os.environ["HERO_SKILLS_PLUGIN"] = str(self.plugin)
        write(self.plugin, "assets/auto-approve/caller.yaml", self.CALLER.format("unmerged"))
        with audit.reference_assets() as note:
            self.assertEqual(self.ci20("unmerged"), audit.PASS)
        self.assertIn("override", note)

    def test_failed_fetch_is_reported_and_never_reads_the_working_tree(self):
        git(self.plugin, "remote", "set-url", "origin", str(self.plugin.parent / "gone"))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            with audit.reference_assets() as note:
                self.assertEqual(self.ci20("v1"), audit.PASS, "origin/main as last fetched")
                self.assertEqual(self.ci20("stale"), audit.FAIL)
        self.assertIn("fetch failed", note)
        self.assertIn("fetch", err.getvalue())

    def test_hung_fetch_falls_back_like_a_failed_one(self):
        real = audit.sh3

        def hang(cwd, cmd):
            if " fetch " in f" {cmd} ":
                raise subprocess.TimeoutExpired(cmd, 60)
            return real(cwd, cmd)

        audit.sh3 = hang
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                with audit.reference_assets() as note:
                    self.assertEqual(self.ci20("v1"), audit.PASS, "origin/main as last fetched")
        finally:
            audit.sh3 = real
        self.assertIn("timed out after 60s", note)

    def test_absent_checkout_is_named(self):
        audit._PLUGIN_HOME = self.plugin.parent / "nowhere"
        with audit.reference_assets() as note:
            self.assertEqual(self.ci20("v2"), audit.MANUAL)
        self.assertIn("absent", note)


class EngineAtOrigin(unittest.TestCase):
    """The engine, register and assets run from the plugin checkout's
    origin/main, whatever branch it sits on. The fixture's origin/main carries
    one extra check and a line the stale branch's engine lacks."""

    NEW_CHECK = (
        "\n- id: ZZ-NEW\n  control: C-SUPPLY\n  scope: repo\n  title: only on main\n"
        "  example: |\n    x\n  detect:\n    method: manual\n"
    )

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name).resolve()
        upstream = git_repo(self.root, "upstream")
        for rel in (
            "scripts/audit.py",
            "scripts/consistency.py",
            "assets/compliance/CONTROLS.yaml",
            "assets/compliance/CHECKS.yaml",
        ):
            write(upstream, rel, (HERE.parent / rel).read_text())
        git(upstream, "add", "-A")
        git(upstream, "commit", "-q", "-m", "v1")
        git(self.root, "clone", "-q", str(upstream), "home/.claude/plugins/wayfare-skills")
        self.plugin = self.root / "home/.claude/plugins/wayfare-skills"
        git(self.plugin, "config", "user.email", "t@example.com")
        git(self.plugin, "config", "user.name", "t")
        git(self.plugin, "checkout", "-q", "-b", "stale")
        write(
            upstream,
            "assets/compliance/CHECKS.yaml",
            (upstream / "assets/compliance/CHECKS.yaml").read_text() + self.NEW_CHECK,
        )
        audit_py = upstream / "scripts/audit.py"
        audit_py.write_text(
            audit_py.read_text().replace(
                "def main():\n", "def main():\n    print('ran-origin-engine', file=sys.stderr)\n", 1
            )
        )
        git(upstream, "add", "-A")
        git(upstream, "commit", "-q", "-m", "v2")
        self.fleet = self.root / "fleet"
        self.fleet.mkdir()
        fleet_fixture(self.fleet, "## Fleet\n- name: fx\n- org: fx\n## Repos\n### a\n- group: apps\n")
        git_repo(self.fleet, "a")

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, script, *args, **env):
        e = {k: v for k, v in CLEAN_ENV.items() if k != "HERO_SKILLS_PLUGIN"}
        # HOME moves so _PLUGIN_HOME is the fixture; the user site (where a
        # developer's pyyaml may live) is found through HOME, so pin it.
        e.update(HOME=str(self.root / "home"), PYTHONUSERBASE=site.getuserbase(), **env)
        return subprocess.run(
            [sys.executable, str(self.plugin / "scripts" / script), "--fleet", str(self.fleet), "--no-snapshot", *args],
            capture_output=True,
            text=True,
            env=e,
        )

    def test_stale_checkout_runs_origin_main(self):
        p = self.run_script("audit.py", "--md")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ZZ-NEW", p.stdout, "a check added on origin/main is listed")
        self.assertIn("ran-origin-engine", p.stderr, "origin/main's engine code ran")
        self.assertRegex(p.stdout, r"engine: origin/main @ ([0-9a-f]+) in .*\nassets: origin/main @ \1 in ")
        self.assertRegex(
            p.stderr,
            r"(?m)^engine: origin/main @ [0-9a-f]+, not ",
            "the re-exec names itself on stderr, whatever the output format",
        )

    def test_failed_engine_fetch_is_labelled_engine(self):
        git(self.plugin, "remote", "set-url", "origin", str(self.root / "gone"))
        p = self.run_script("audit.py", "--md")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("engine: git fetch in ", p.stderr)
        self.assertNotIn("assets: git fetch", p.stderr)

    def test_json_header_goes_to_stderr(self):
        p = self.run_script("audit.py", "--json")
        self.assertNotIn("engine:", p.stdout)
        self.assertIn("engine: origin/main @ ", p.stderr)

    def test_consistency_reads_origin_main_register(self):
        p = self.run_script("consistency.py")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("ZZ-NEW", (self.fleet / ".fleet" / "CONSISTENCY.md").read_text())
        self.assertIn("engine: origin/main @ ", p.stderr)

    def test_override_runs_the_invoked_tree(self):
        p = self.run_script("audit.py", "--md", HERO_SKILLS_PLUGIN=str(self.plugin))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("ZZ-NEW", p.stdout)
        self.assertNotIn("ran-origin-engine", p.stderr)
        self.assertIn("engine: working tree", p.stdout)
        self.assertIn("HERO_SKILLS_PLUGIN override", p.stdout)
        self.assertIn(f"assets from {self.plugin}", p.stdout, "the engine named is the one that ran")

    def test_marker_stops_a_second_reexec(self):
        p = self.run_script("audit.py", "--md", WAYFARE_ENGINE_AT="origin/main @ abc1234 in X")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("ZZ-NEW", p.stdout, "the invoked tree ran, nothing was extracted")
        self.assertIn("engine: origin/main @ abc1234 in X", p.stdout)

    def test_no_plugin_checkout_runs_the_invoked_engine(self):
        shutil.rmtree(self.plugin / ".git")
        p = self.run_script("audit.py", "--md")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("ZZ-NEW", p.stdout)
        self.assertRegex(p.stdout, r"engine: working tree .*is not a git checkout.*may be stale")

    def test_exit_code_is_the_childs(self):
        p = self.run_script("audit.py", "--md", "--fail-on", "high,medium,low")
        self.assertNotEqual(p.returncode, 0, "the bare fixture repo fails checks, and the child's code propagates")


class HeroMdField(unittest.TestCase):
    """audit.hero_md_field answers what hero-lib.sh's hero_md_field answers:
    the skills and the engine read one HERO.md, and a disagreement means the
    audit exempts a file the skills say is not declared, or the reverse."""

    TEXT = """# HERO
- published-files: top-level-wins
## Code Quality
- linters: ruff, shellcheck # trailing comment
- published-files: wrong-section
```markdown
## Repository
- published-files: fenced
```
## Repository
- merge-method:
- merge-method: "squash"
- published-files:   VERSION.md, NOTES.md   # two
- hostile: --upload-pack=x
- quoted: 'a'
- hashed: a#b
### Sub
- under-h3: kept
## Deployment
- under-h3: other
"""
    CASES = [
        (k, b)
        for k in ("published-files", "linters", "merge-method", "hostile", "quoted", "hashed", "under-h3", "missing")
        for b in ("", "## Repository", "## Code Quality", "## Deployment", "## Nowhere")
    ]

    def test_parity_with_the_shell_reader(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "HERO.md"
            f.write_text(self.TEXT)
            for key, block in self.CASES:
                with self.subTest(key=key, block=block):
                    p = subprocess.run(
                        [
                            "bash",
                            "-c",
                            '. "$1"; hero_md_field "$2" "$3" "$4"',
                            "_",
                            str(HERE / "hero-lib.sh"),
                            str(f),
                            key,
                            block,
                        ],
                        capture_output=True,
                        text=True,
                        env=CLEAN_ENV,
                    )
                    want = p.stdout if p.returncode == 0 else None
                    with contextlib.redirect_stderr(io.StringIO()):
                        self.assertEqual(audit.hero_md_field(f, key, block), want)

    def test_absent_file_is_none(self):
        self.assertIsNone(audit.hero_md_field(pathlib.Path("/nonexistent/HERO.md"), "x"))

    def test_a_block_that_is_not_an_h2_is_an_error(self):
        for block in ("Repository", "### Sub"):
            with self.subTest(block=block), self.assertRaises(ValueError):
                audit.hero_md_field(pathlib.Path("/nonexistent/HERO.md"), "x", block)

    def test_line_splitting_matches_awk(self):
        with tempfile.TemporaryDirectory() as d:
            f = pathlib.Path(d) / "HERO.md"
            f.write_text("## Repository\n- x: y\x0c- published-files: VERSION.md\n")
            self.assertIsNone(
                audit.hero_md_field(f, "published-files", "## Repository"), "a form feed is not a line break to awk"
            )


class ExtractTar(unittest.TestCase):
    """_extract_tar refuses an unsafe archive before it writes anything, and
    refuses every link, including one `filter="data"` would let through."""

    @staticmethod
    def tar(*entries, linkname="/etc/passwd"):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as t:
            for name, kind in entries:
                info = tarfile.TarInfo(name)
                info.type = kind
                info.mode = 0o755 if kind == tarfile.DIRTYPE else 0o644
                if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                    info.linkname = linkname
                data = b"x" if kind == tarfile.REGTYPE else b""
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))
        return buf.getvalue()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.dest = self.root / "dest"
        self.dest.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_normal_assets_archive_extracts(self):
        data = self.tar(
            ("assets/", tarfile.DIRTYPE), ("assets/a/", tarfile.DIRTYPE), ("assets/a/caller.yaml", tarfile.REGTYPE)
        )

        def run():
            audit._extract_tar(data, self.dest, "test")
            self.assertTrue((self.dest / "assets" / "a" / "caller.yaml").is_file())

        run()

    def test_traversal_member_raises_and_writes_nothing(self):
        data = self.tar(("assets/ok.yaml", tarfile.REGTYPE), ("../escape.txt", tarfile.REGTYPE))

        def run():
            with self.assertRaisesRegex(RuntimeError, "escape.txt"):
                audit._extract_tar(data, self.dest, "test")
            self.assertFalse((self.root / "escape.txt").exists())
            self.assertEqual(list(self.dest.iterdir()), [], "validated before anything is written")

        run()

    def test_absolute_and_link_members_raise(self):
        def run():
            for entry in (
                ("/tmp/abs.txt", tarfile.REGTYPE),
                ("assets/link", tarfile.SYMTYPE),
                ("assets/hard", tarfile.LNKTYPE),
            ):
                with self.assertRaises(RuntimeError, msg=entry):
                    audit._extract_tar(self.tar(entry), self.dest, "test")

        run()

    def test_link_inside_dest_raises(self):
        data = self.tar(("assets/a.yaml", tarfile.REGTYPE), ("assets/link", tarfile.SYMTYPE), linkname="a.yaml")
        with self.assertRaisesRegex(RuntimeError, "assets/link"):
            audit._extract_tar(data, self.dest, "test")


class SCAN01(unittest.TestCase):
    """The expiry gate is the only thing that reads a VEX `expired_at`, so a
    repo holding exceptions without it running on PRs and in every scan that
    applies them must fail."""

    PR_GATE = (
        "on:\n  pull_request:\njobs:\n  lint:\n    steps:\n      - run: ./scripts/check-exception-expiry.sh{arg}\n"
    )
    SCAN = (
        "on:\n  schedule:\n    - cron: '0 6 * * *'\njobs:\n  scan:\n    steps:\n"
        "{gate}"
        "      - uses: docker/scout-action@x\n        with:\n          vex-location: .vex\n"
    )

    def setUp(self):
        self._saved_assets = audit._PLUGIN_ASSETS
        audit._PLUGIN_ASSETS = HERE.parent / "assets"
        self.asset = (HERE.parent / "assets" / "exception-expiry" / "check-exception-expiry.sh").read_text()
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name) / "consumer"
        write(self.repo, ".vex/x.openvex.json", '{"statements": []}')
        write(self.repo, "scripts/check-exception-expiry.sh", self.asset)

    def tearDown(self):
        audit._PLUGIN_ASSETS = self._saved_assets
        self.tmp.cleanup()

    def verdict(self):
        return audit.CHECKS["SCAN-01"](self.repo)

    def wf(self, name, text):
        write(self.repo, f".github/workflows/{name}", text)

    def gated_scan(self, arg=""):
        return self.SCAN.format(gate=f"      - run: ./scripts/check-exception-expiry.sh{arg}\n")

    def test_no_exceptions_is_na(self):
        (self.repo / ".vex" / "x.openvex.json").unlink()
        self.assertEqual(self.verdict()[0], audit.NA)

    def test_gated_pr_and_scan_passes(self):
        self.wf("build.yaml", self.PR_GATE.format(arg=""))
        self.wf("image-scan.yaml", self.gated_scan())
        self.assertEqual(self.verdict(), (audit.PASS, ""))

    def test_drifted_script_fails(self):
        write(self.repo, "scripts/check-exception-expiry.sh", self.asset.replace("90", "900"))
        self.wf("build.yaml", self.PR_GATE.format(arg=""))
        self.assertEqual(self.verdict()[0], audit.FAIL)

    def test_missing_script_fails(self):
        (self.repo / "scripts" / "check-exception-expiry.sh").unlink()
        self.wf("build.yaml", self.PR_GATE.format(arg=""))
        self.assertEqual(self.verdict()[0], audit.FAIL)

    def test_scan_applying_vex_without_gate_fails(self):
        self.wf("build.yaml", self.PR_GATE.format(arg=""))
        self.wf("image-scan.yaml", self.SCAN.format(gate=""))
        status, detail = self.verdict()
        self.assertEqual(status, audit.FAIL)
        self.assertIn("image-scan.yaml", detail)

    def test_scheduled_gate_alone_fails(self):
        self.wf("image-scan.yaml", self.gated_scan())
        status, detail = self.verdict()
        self.assertEqual(status, audit.FAIL)
        self.assertIn("pull_request", detail)

    def test_a_gate_that_cannot_fail_does_not_count(self):
        for run in ("./scripts/check-exception-expiry.sh || true", "echo hi  # TODO wire check-exception-expiry.sh"):
            self.wf("build.yaml", f"on:\n  pull_request:\njobs:\n  lint:\n    steps:\n      - run: {run}\n")
            self.assertEqual(self.verdict()[0], audit.FAIL, run)
        self.wf(
            "build.yaml",
            "on:\n  pull_request:\njobs:\n  lint:\n    steps:\n"
            "      - run: ./scripts/check-exception-expiry.sh\n        continue-on-error: true\n",
        )
        self.assertEqual(self.verdict()[0], audit.FAIL)

    def test_undated_plain_trivyignore_fails(self):
        write(self.repo, ".trivyignore", "# header\nCVE-2026-1\n")
        self.wf("build.yaml", self.PR_GATE.format(arg=""))
        status, detail = self.verdict()
        self.assertEqual(status, audit.FAIL)
        self.assertIn("CVE-2026-1", detail)
        write(self.repo, ".trivyignore", "# header only\n")
        self.assertEqual(self.verdict(), (audit.PASS, ""))

    def test_vex_location_elsewhere_fails(self):
        self.wf("build.yaml", self.PR_GATE.format(arg=""))
        self.wf("image-scan.yaml", self.gated_scan().replace("vex-location: .vex", "vex-location: security/vex"))
        self.assertEqual(self.verdict()[0], audit.FAIL)

    def test_trivyignore_yaml_must_be_named(self):
        write(self.repo, ".trivyignore.yaml", "vulnerabilities: []\n")
        self.wf("build.yaml", self.PR_GATE.format(arg=""))
        self.assertEqual(self.verdict()[0], audit.FAIL)
        self.wf("build.yaml", self.PR_GATE.format(arg=" .trivyignore.yaml"))
        self.assertEqual(self.verdict(), (audit.PASS, ""))


class RuleNotSpelling(unittest.TestCase):
    """Each pair: a repo following the rule by another spelling passes, and a
    true violation still fails."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)

    def repo(self, files):
        r = git_repo(self.root, "r")
        for rel, text in files.items():
            write(r, rel, text)
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "x")
        return r

    def verdict(self, cid, r):
        return audit.CHECKS[cid](r)

    # PRE-06
    SEMGREP = "repos:\n- repo: b\n  hooks:\n  - id: semgrep\n    args:\n{args}"

    def pre06(self, args):
        r = self.root / "p"
        write(r, ".pre-commit-config.yaml", self.SEMGREP.format(args="".join(f"    - {a}\n" for a in args)))
        return self.verdict("PRE-06", r)[0]

    def test_pre06_any_config_value(self):
        flags = ["--error", "--skip-unknown-extensions"]
        self.assertEqual(self.pre06(["--config=auto"] + flags), audit.PASS)
        self.assertEqual(self.pre06(["--config=p/default", "--config=p/golang", "--metrics=off"] + flags), audit.PASS)
        self.assertEqual(self.pre06(["--config", "p/default"] + flags), audit.PASS)

    def test_pre06_still_fails_violations(self):
        self.assertEqual(self.pre06(["--error", "--skip-unknown-extensions"]), audit.FAIL)
        self.assertEqual(self.pre06(["--config=", "--error", "--skip-unknown-extensions"]), audit.FAIL)
        self.assertEqual(self.pre06(["--config", "--error", "--skip-unknown-extensions"]), audit.FAIL)
        self.assertEqual(self.pre06(["--config=p/default", "--skip-unknown-extensions"]), audit.FAIL)
        self.assertEqual(self.pre06(["--config=p/default", "--error"]), audit.FAIL)
        r = self.root / "p"
        write(
            r,
            ".pre-commit-config.yaml",
            self.SEMGREP.format(args="    - --error\n    - --skip-unknown-extensions\n    - --config\n")
            + "    stages: [pre-push]\n",
        )
        self.assertEqual(self.verdict("PRE-06", r)[0], audit.FAIL, "a trailing bare --config has no value")

    # PLACE-04
    def test_place04_go_module_at_root(self):
        r = self.repo({"go.mod": "module x\n", "go.sum": "", "main.go": "package main\n"})
        self.assertEqual(self.verdict("PLACE-04", r)[0], audit.PASS)

    def test_place04_stray_go_file_without_go_mod_fails(self):
        r = self.repo({"main.go": "package main\n", "go.sum": ""})
        st, detail = self.verdict("PLACE-04", r)
        self.assertEqual(st, audit.FAIL)
        self.assertIn("main.go", detail)
        self.assertNotIn("go.sum", detail)

    def test_place04_other_stray_file_fails_beside_go_mod(self):
        r = self.repo({"go.mod": "module x\n", "notes.txt": "x\n"})
        st, detail = self.verdict("PLACE-04", r)
        self.assertEqual((st, detail), (audit.FAIL, "notes.txt"))

    def test_place04_mise_toml_at_root(self):
        r = self.repo({"mise.toml": "[tools]\n", "mise.lock": "", "README.md": "# x\n"})
        self.assertEqual(self.verdict("PLACE-04", r)[0], audit.PASS)

    def test_place04_reference_stack_and_ui_tool_configs_at_root(self):
        files = ("REFERENCE_STACK.md", "doctor.config.ts", "eslint-suppressions.json", "eslint.taste.config.d.mts")
        r = self.repo({f: "x\n" for f in files})
        self.assertEqual(self.verdict("PLACE-04", r), (audit.PASS, "root is clean"))

    def test_place04_near_misses_of_the_ui_tool_configs_fail(self):
        for f in ("REFERENCE_STACK-old.md", "doctor.notes.md", "eslint-report.json", "eslint-junk.mts"):
            with self.subTest(file=f):
                r = self.repo({f: "x\n"})
                self.assertEqual(self.verdict("PLACE-04", r), (audit.FAIL, f))
                shutil.rmtree(r)

    # published-files: PLACE-04 and REL-01
    PUBLISHED = "# HERO\n\n## Repository\n- default-branch: main\n- published-files: {}\n"
    CHANGELOG_STYLE = "# Registry changes\n\n## 2026-10-19\n- the token endpoint moved\n"

    def test_published_changelog_style_file_passes_both(self):
        r = self.repo({"HERO.md": self.PUBLISHED.format("VERSION.md"), "VERSION.md": self.CHANGELOG_STYLE})
        for cid in ("PLACE-04", "REL-01"):
            st, detail = self.verdict(cid, r)
            self.assertEqual(st, audit.PASS, f"{cid}: {detail}")
            self.assertIn("published-files exempts VERSION.md", detail, cid)

    def test_published_file_holding_a_version_still_fails_rel01(self):
        for name, text in (
            ("VERSION", "1.2.3\n"),
            ("VERSION.md", "v2.0.0-rc.1\n"),
            ("VERSION.md", "# Changes\n\n## [Unreleased]\n- x\n"),
            ("VERSION.md", "# Changes\n\n## 1.4.0 - 2026-10-01\n- x\n"),
        ):
            with self.subTest(text=text):
                r = self.repo({"HERO.md": self.PUBLISHED.format(name), name: text})
                st, detail = self.verdict("REL-01", r)
                self.assertEqual(st, audit.FAIL)
                self.assertIn(name, detail)
                shutil.rmtree(r)

    def test_undeclared_version_md_fails_both(self):
        r = self.repo({"HERO.md": "## Repository\n- default-branch: main\n", "VERSION.md": self.CHANGELOG_STYLE})
        for cid in ("PLACE-04", "REL-01"):
            self.assertEqual(self.verdict(cid, r), (audit.FAIL, "VERSION.md"), cid)

    def test_published_file_exempts_only_itself(self):
        r = self.repo(
            {
                "HERO.md": self.PUBLISHED.format("VERSION.md, docs/notes.txt"),
                "VERSION.md": self.CHANGELOG_STYLE,
                "notes.txt": "x\n",
            }
        )
        self.assertEqual(
            self.verdict("PLACE-04", r),
            (audit.FAIL, "notes.txt"),
            "a nested entry exempts nothing, and a declaration exempts no other loose file",
        )

    def test_refused_value_is_named_in_the_fail(self):
        r = self.repo({"HERO.md": self.PUBLISHED.format("-VERSION.md"), "VERSION.md": self.CHANGELOG_STYLE})
        with contextlib.redirect_stderr(io.StringIO()):
            for cid in ("PLACE-04", "REL-01"):
                st, detail = self.verdict(cid, r)
                self.assertEqual(st, audit.FAIL, cid)
                self.assertIn("refusing 'published-files'", detail, cid)

    def test_overridden_declaration_says_why(self):
        r = self.repo({"HERO.md": self.PUBLISHED.format("VERSION"), "VERSION": "1.2.3\n"})
        self.assertIn("declared in published-files, but holds a version", self.verdict("REL-01", r)[1])

    def test_declared_symlink_is_never_exempt(self):
        r = git_repo(self.root, "r")
        write(r, "HERO.md", self.PUBLISHED.format("VERSION.md"))
        write(self.root, "outside.md", self.CHANGELOG_STYLE)
        (r / "VERSION.md").symlink_to(self.root / "outside.md")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "x")
        self.assertEqual(self.verdict("REL-01", r)[0], audit.FAIL)

    def test_published_files_outside_repository_section_is_ignored(self):
        r = self.repo(
            {"HERO.md": "## Code Quality\n- published-files: VERSION.md\n", "VERSION.md": self.CHANGELOG_STYLE}
        )
        self.assertEqual(self.verdict("REL-01", r)[0], audit.FAIL)

    # JUST-01
    BASE = "".join(f"{n}:\n    echo\n" for n in ("test", "lint", "typecheck", "clean", "format"))

    def test_just01_go_library_without_a_dev_stack(self):
        r = self.root / "j"
        write(r, "go.mod", "module x\n")
        write(r, "Justfile", self.BASE + "build:\n    go build\n")
        self.assertEqual(self.verdict("JUST-01", r), (audit.PASS, ""))

    def test_just01_dev_stack_demands_health_and_dev_stack(self):
        r = self.root / "j"
        write(r, "go.mod", "module x\n")
        write(r, "docker-compose.dev.yaml", "services: {}\n")
        write(r, "Justfile", self.BASE + "build:\n    go build\ndev-stack:\n    up\n")
        self.assertEqual(self.verdict("JUST-01", r), (audit.FAIL, "no health"))

    def test_just01_prod_image_demands_dev_stack(self):
        r = self.root / "j"
        write(r, "Dockerfile.prod", "FROM scratch\n")
        write(r, "Justfile", self.BASE + "build:\n    x\nhealth:\n    x\n")
        self.assertEqual(self.verdict("JUST-01", r), (audit.FAIL, "no dev-stack"))

    def test_just01_build_keeps_the_backend_predicate(self):
        r = self.root / "j"
        write(r, "go.mod", "module x\n")
        write(r, "Justfile", self.BASE)
        self.assertEqual(self.verdict("JUST-01", r), (audit.FAIL, "no build"))

    # CI-08
    def ci08(self, files):
        r = self.root / "c"
        shutil.rmtree(r, ignore_errors=True)
        for name, text in files.items():
            write(r, f".github/workflows/{name}", text)
        return self.verdict("CI-08", r)

    PUSH_JOB = "jobs:\n  b:\n{conc}    steps:\n      - run: docker push img\n"

    def test_ci08_signal_without_concurrency_fails(self):
        st, detail = self.ci08({"build.yaml": self.PUSH_JOB.format(conc="")})
        self.assertEqual((st, detail), (audit.FAIL, "build.yaml"))

    def test_ci08_every_concurrency_placement_passes(self):
        top = "concurrency:\n  group: g\n" + self.PUSH_JOB.format(conc="")
        job = self.PUSH_JOB.format(conc="    concurrency:\n      group: g\n")
        for text in (top, job):
            self.assertEqual(self.ci08({"build.yaml": text}), (audit.PASS, ""))

    def test_ci08_job_level_must_cover_every_racing_job(self):
        two = (
            "jobs:\n  a:\n    concurrency: {group: g}\n    steps:\n      - run: git push\n"
            "  b:\n    steps:\n      - run: git tag v1\n"
        )
        self.assertEqual(self.ci08({"build.yaml": two}), (audit.FAIL, "build.yaml"))

    def test_ci08_each_signal_races(self):
        for body in (
            "      - uses: docker/build-push-action@x\n        with:\n          push: true\n",
            "      - uses: docker/build-push-action@x\n        with:\n          cache-to: type=gha\n",
            "      - uses: actions/cache@x\n",
            "      - run: git tag v1\n",
            "      - uses: docker/build-push-action@x\n        with:\n"
            "          push: ${{ github.event_name != 'pull_request' }}\n",
            "      - uses: google-github-actions/deploy-cloudrun@v2\n",
            "      - run: gcloud run deploy svc\n",
            "      - run: npm publish\n",
            "      - run: gh release create v1\n",
            "      - run: kubectl apply -f k8s/\n",
        ):
            st, _ = self.ci08({"w.yaml": "jobs:\n  j:\n    steps:\n" + body})
            self.assertEqual(st, audit.FAIL, body)
        for head in ("    environment: prod\n", "    uses: org/repo/.github/workflows/deploy.yaml@x\n"):
            st, _ = self.ci08({"w.yaml": "jobs:\n  j:\n" + head})
            self.assertEqual(st, audit.FAIL, head)

    def test_ci08_read_only_workflows_are_not_applicable(self):
        st, _ = self.ci08({"ci.yaml": "jobs:\n  t:\n    steps:\n      - run: just test\n"})
        self.assertEqual(st, audit.NA)
        st, _ = self.ci08(
            {
                "ci.yaml": "jobs:\n  t:\n    steps:\n      - uses: docker/build-push-action@x\n"
                "        with:\n          push: false\n"
            }
        )
        self.assertEqual(st, audit.NA)

    def test_ci08_concurrency_without_a_signal_keeps_its_pass(self):
        st, _ = self.ci08({"ci.yaml": "concurrency:\n  group: g\njobs:\n  t:\n    steps:\n      - run: just test\n"})
        self.assertEqual(st, audit.PASS)

    def test_ci08_a_comment_is_not_a_signal(self):
        st, _ = self.ci08({"ci.yaml": "# we used to git push here\njobs:\n  t:\n    steps:\n      - run: just test\n"})
        self.assertEqual(st, audit.NA)

    PR_CONC = "on:\n  pull_request:\nconcurrency:\n  group: x-${{{{ github.{key} }}}}\n  cancel-in-progress: {cancel}\njobs: {{}}\n"

    def test_ci08_pr_workflow_must_cancel_superseded_runs(self):
        cases = {
            "a.yaml": "on:\n  pull_request:\njobs: {}\n",
            "b.yaml": "on: [pull_request]\nconcurrency:\n  group: ${{ github.workflow }}\n"
            "  cancel-in-progress: true\njobs: {}\n",
            "c.yml": self.PR_CONC.format(key="ref", cancel="false"),
            "s.yaml": "on: pull_request\nconcurrency: pr-${{ github.ref }}\njobs: {}\n",
        }
        for name, text in cases.items():
            self.assertEqual(self.ci08({name: text}), (audit.FAIL, f"{name} (PR runs not cancelled)"), name)

    def test_ci08_pr_keyed_cancelling_group_passes(self):
        for key in ("ref", "head_ref", "event.number", "event.pull_request.number"):
            for cancel in ("true", "${{ github.event_name == 'pull_request' }}"):
                text = self.PR_CONC.format(key=key, cancel=cancel)
                self.assertEqual(self.ci08({"d.yaml": text}), (audit.PASS, ""), (key, cancel))

    def test_ci08_pr_rule_accepts_job_level_only_on_every_job(self):
        conc = "    concurrency:\n      group: t-${{ github.ref }}\n      cancel-in-progress: true\n"
        job = "  {n}:\n{c}    steps:\n      - run: just test\n"
        every = "on: {pull_request: {}}\njobs:\n" + job.format(n="a", c=conc) + job.format(n="b", c=conc)
        self.assertEqual(self.ci08({"ci.yaml": every}), (audit.PASS, ""))
        one = "on: {pull_request: {}}\njobs:\n" + job.format(n="a", c=conc) + job.format(n="b", c="")
        self.assertEqual(self.ci08({"ci.yaml": one})[0], audit.FAIL)
        flat = "    concurrency: t-${{ github.ref }}\n"
        stringy = "on: {pull_request: {}}\njobs:\n" + job.format(n="a", c=flat)
        self.assertEqual(self.ci08({"ci.yaml": stringy})[0], audit.FAIL)
        bad_top = "concurrency: {group: '${{ github.workflow }}', cancel-in-progress: false}\n" + every
        self.assertEqual(self.ci08({"ci.yaml": bad_top})[0], audit.FAIL)

    def test_ci08_racing_pr_workflow_reports_once(self):
        text = "on: pull_request\n" + self.PUSH_JOB.format(conc="")
        self.assertEqual(self.ci08({"build.yaml": text}), (audit.FAIL, "build.yaml"))

    def test_ci08_race_only_workflow_still_needs_no_pr_key(self):
        text = "on:\n  push:\n    branches: [main]\nconcurrency:\n  group: release\n" + self.PUSH_JOB.format(conc="")
        self.assertEqual(self.ci08({"release.yaml": text}), (audit.PASS, ""))

    def test_ci08_auto_approve_is_exempt_from_the_pr_rule(self):
        self.assertEqual(self.ci08({"auto-approve.yaml": "on: pull_request\njobs: {}\n"})[0], audit.NA)

    # CTR-01
    NODE_CI = (
        "jobs:\n  a:\n    steps:\n"
        "      - uses: actions/setup-node@v4\n        with:\n          node-version: '20'\n"
        "{extra}"
    )

    def ctr01(self, files, extra=""):
        r = self.root / "n"
        write(r, ".nvmrc", "20\n")
        write(r, ".github/workflows/ci.yaml", self.NODE_CI.format(extra=extra))
        for rel, text in files.items():
            write(r, rel, text)
        return self.verdict("CTR-01", r)

    ASSERT_SH = '#!/bin/sh\nwant=$(cat .nvmrc)\ngrep -q "distroless/nodejs$want" Dockerfile\n'

    def test_ctr01_script_run_by_ci_asserts(self):
        st, _ = self.ctr01({"scripts/check-node.sh": self.ASSERT_SH}, "      - run: scripts/check-node.sh\n")
        self.assertEqual(st, audit.PASS)

    def test_ctr01_just_recipe_run_by_ci_asserts(self):
        jf = "check-node:\n    sh scripts/check-node.sh\n\ntest:\n    echo\n"
        st, _ = self.ctr01({"Justfile": jf, "scripts/check-node.sh": self.ASSERT_SH}, "      - run: just check-node\n")
        self.assertEqual(st, audit.PASS)
        jf = "check-node:\n    grep distroless/nodejs20 Dockerfile && cat .nvmrc\n"
        st, _ = self.ctr01({"Justfile": jf}, "      - run: just check-node\n")
        self.assertEqual(st, audit.PASS)

    def test_ctr01_agreeing_but_unasserted_still_fails(self):
        st, detail = self.ctr01({"scripts/other.sh": "echo hi\n"}, "      - run: scripts/other.sh\n")
        self.assertEqual(st, audit.FAIL)
        self.assertIn("does not assert", detail)

    def test_ctr01_two_mentions_are_not_a_comparison(self):
        build = (
            "      - uses: actions/setup-node@v4\n        with:\n          node-version-file: .nvmrc\n"
            "      - run: docker build --build-arg BASE=gcr.io/distroless/nodejs20 .\n"
        )
        self.assertEqual(self.ctr01({}, build)[0], audit.FAIL)
        todo = "      # TODO: compare .nvmrc with distroless/nodejs\n      - run: echo\n"
        self.assertEqual(self.ctr01({}, todo)[0], audit.FAIL)
        commented = "#!/bin/sh\n# should read .nvmrc and grep distroless/nodejs\necho ok\n"
        st, _ = self.ctr01({"scripts/check-node.sh": commented}, "      - run: scripts/check-node.sh\n")
        self.assertEqual(st, audit.FAIL)

    def test_ctr01_recipe_name_is_matched_whole(self):
        jf = "check-node:\n    grep distroless/nodejs20 Dockerfile && cat .nvmrc\n\ncheck:\n    echo\n"
        st, _ = self.ctr01({"Justfile": jf}, "      - run: just check\n")
        self.assertEqual(st, audit.FAIL)

    def test_ctr01_an_assertion_ci_never_runs_does_not_count(self):
        st, _ = self.ctr01(
            {"scripts/check-node.sh": self.ASSERT_SH, "Justfile": "check-node:\n    sh scripts/check-node.sh\n"}
        )
        self.assertEqual(st, audit.FAIL)

    # UI-01
    HOOK = "export function useVersionCheck() { return false }\n"
    BANNER = "import { useVersionCheck } from '../hooks/use-version-check'\nexport function UpdateBanner() { useVersionCheck(); return null }\n"
    SHELL = "import { UpdateBanner } from './update-banner'\nexport function Shell() { return <UpdateBanner /> }\n"

    def ui01(self, files):
        base = {"package.json": "{}\n", "src/hooks/use-version-check.ts": self.HOOK}
        return self.verdict("UI-01", self.repo({**base, **files}))

    def test_ui01_gate_mounted_through_the_chain(self):
        st, detail = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/components/shell.tsx": self.SHELL,
                "src/routes/__root.tsx": "import { Shell } from '@/components/shell'\nexport const Route = { component: () => <Shell /> }\n",
            }
        )
        self.assertEqual(st, audit.PASS, detail)
        self.assertIn("__root.tsx", detail)

    def test_ui01_chain_imported_but_never_rendered_fails(self):
        st, _ = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/components/shell.tsx": self.SHELL,
                "src/routes/__root.tsx": "import { Shell } from '@/components/shell'\nexport const Route = { shell: Shell }\n",
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_ui01_chain_never_imported_by_the_app_fails(self):
        st, _ = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/components/shell.tsx": self.SHELL,
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_ui01_chain_rendered_only_in_a_test_fails(self):
        st, _ = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/components/shell.test.tsx": self.SHELL,
                "src/routes/__root.tsx": "export const Route = {}\n",
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_ui01_chain_longer_than_three_hops_fails(self):
        st, _ = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/components/a.tsx": "import { UpdateBanner } from './update-banner'\nexport function A() { return <UpdateBanner /> }\n",
                "src/components/b.tsx": "import { A } from './a'\nexport function B() { return <A /> }\n",
                "src/components/c.tsx": "import { B } from './b'\nexport function C() { return <B /> }\n",
                "src/routes/__root.tsx": "import { C } from '@/components/c'\nexport const Route = { component: () => <C /> }\n",
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_ui01_component_folder_index_is_not_an_entry(self):
        st, _ = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/components/shell/index.tsx": "import { UpdateBanner } from '../update-banner'\n"
                "export function Shell() { return <UpdateBanner /> }\n",
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_ui01_commented_out_render_fails(self):
        st, _ = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/routes/__root.tsx": "import { UpdateBanner } from '@/components/update-banner'\n"
                "// TODO render <UpdateBanner />\nexport const Route = {}\n",
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_ui01_package_import_does_not_resolve_to_a_local_file(self):
        st, _ = self.ui01(
            {
                "src/components/update-banner.tsx": self.BANNER,
                "src/lib/react.tsx": "import { UpdateBanner } from '../components/update-banner'\n"
                "export function R() { return <UpdateBanner /> }\n",
                "src/routes/__root.tsx": "import { R } from 'react'\nexport const Route = { component: () => <R /> }\n",
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_ui01_literal_version_gate_still_passes(self):
        st, _ = self.ui01(
            {
                "src/components/version-gate.tsx": "export function VersionGate() { return null }\n",
                "src/app.tsx": "import { VersionGate } from './components/version-gate'\nexport const A = () => <VersionGate />\n",
            }
        )
        self.assertEqual(st, audit.PASS)


class SENTRY06(unittest.TestCase):
    ENTRY = "export default createServerEntry(wrapFetchWithSentry({ fetch: (q) => h.fetch(q) }));\n"

    def run_on(self, files):
        with tempfile.TemporaryDirectory() as d:
            r = git_repo(pathlib.Path(d), "app")
            for rel, text in files.items():
                write(r, rel, text)
            git(r, "add", "-A")
            git(r, "commit", "-q", "-m", "x")
            return audit.CHECKS["SENTRY-06"](r)

    def test_init_in_a_nitro_plugin_passes(self):
        st, detail = self.run_on(
            {
                "ui/src/server.ts": self.ENTRY,
                "ui/src/server/sentry-boot.ts": "export default definePlugin(() => {\n  initSentryServer();\n});\n",
            }
        )
        self.assertEqual(st, audit.PASS, detail)

    def test_init_in_the_lazy_server_entry_fails(self):
        st, detail = self.run_on({"ui/src/server.ts": "initSentryServer();\n" + self.ENTRY})
        self.assertEqual(st, audit.FAIL)
        self.assertIn("first SSR request", detail)

    def test_a_plugin_that_does_not_init_is_not_boot(self):
        st, _ = self.run_on(
            {
                "ui/src/server.ts": self.ENTRY,
                "ui/src/server/other.ts": "export default definePlugin(() => {});\n",
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_init_in_both_places_fails(self):
        st, detail = self.run_on(
            {
                "ui/src/server.ts": "initSentryServer();\n" + self.ENTRY,
                "ui/src/server/sentry-boot.ts": "export default definePlugin(() => {\n  initSentryServer();\n});\n",
            }
        )
        self.assertEqual(st, audit.FAIL)
        self.assertIn("twice", detail)

    def test_unwrapped_fetch_fails(self):
        st, detail = self.run_on(
            {
                "ui/src/server.ts": "export default createServerEntry(h);\n",
                "ui/src/server/sentry-boot.ts": "export default definePlugin(() => initSentryServer());\n",
            }
        )
        self.assertEqual(st, audit.FAIL)
        self.assertIn("not wrapped", detail)


class HLT04(unittest.TestCase):
    def run_on(self, files):
        with tempfile.TemporaryDirectory() as d:
            r = git_repo(pathlib.Path(d), "app")
            for rel, text in files.items():
                write(r, rel, text)
            git(r, "add", "-A")
            git(r, "commit", "-q", "-m", "x")
            return audit.CHECKS["HLT-04"](r)

    def test_a_probe_workflow_is_not_a_handler(self):
        st, detail = self.run_on({".github/workflows/readyz-probe.yaml": "on: push\n"})
        self.assertEqual(st, audit.NA, detail)

    def test_the_json_logger_and_console_both_count(self):
        for call in ('log.error("readyz: x")', "logger.warn(\n  `readyz: ${d}`)", 'console.error("readyz: x")'):
            st, detail = self.run_on({"src/lib/server/health.ts": f"  {call}\n"})
            self.assertEqual(st, audit.PASS, f"{call}: {detail}")

    def test_a_silent_handler_fails(self):
        st, _ = self.run_on({"src/lib/server/health.ts": 'catch { status = "fail" }\n'})
        self.assertEqual(st, audit.FAIL)

    def test_a_log_call_in_a_comment_or_a_test_does_not_count(self):
        st, _ = self.run_on(
            {
                "src/lib/server/health.ts": '// log.error("readyz: x")\n/*\n log.error("readyz: x")\n*/\n',
                "src/lib/server/health.test.ts": 'console.error("readyz: x")\n',
            }
        )
        self.assertEqual(st, audit.FAIL)

    def test_a_monitors_log_does_not_cover_a_silent_probe(self):
        for call in ('log.error("health: auth went down")', 'Sentry.logger.error("readyz: x")'):
            st, _ = self.run_on({"src/lib/server/health.ts": f'catch {{ status = "fail" }}\n{call}\n'})
            self.assertEqual(st, audit.FAIL, call)

    # design-system's shape: the catch and the deadline race end in two places.
    NODE = """async function probe(dep, signal) {
  try {
    await dep.ping(signal)
    return { status: "ok" }
  } catch (error) {
    if (signal.aborted) return { status: "fail" }
    log.error(`readyz: dependency ${dep.name} is unhealthy`, { error })
    return { status: "fail" }
  }
}
export async function readiness(deps, ms) {
  const deadline = new Promise((resolve) => { setTimeout(resolve, ms) })
  await Promise.race([Promise.all(deps.map(run)), deadline])
  return deps.map((dep, i) => results[i] ?? unreported(dep, ms))
}
function unreported(dep, ms) {
  log.error(
    `readyz: dependency ${dep.name} did not answer within ${ms}ms`
  )
  return { status: "fail" }
}
"""
    NODE_FAILED = "    log.error(`readyz: dependency ${dep.name} is unhealthy`, { error })\n"
    NODE_TIMEOUT = "  log.error(\n    `readyz: dependency ${dep.name} did not answer within ${ms}ms`\n  )\n"

    # hiro's shape: the probe's own function logs a failure, a panic and a cancel.
    GO = """package health

func New(checks ...Check) *Handler {
	if len(checks) == 0 {
		panic("health.New: /readyz with no checks cannot fail")
	}
	r.Get("/readyz", h.Ready)
}

func (h *Handler) Ready(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), h.timeout)
	defer cancel()
	go func() { done <- h.probe(ctx, c) }()
	select {
	case res = <-done:
	case <-ctx.Done():
		res = h.unreported(c)
	}
}

func (h *Handler) unreported(c Check) checkResult {
	slog.Error("health probe timed out", "dependency", c.Name)
	return checkResult{Status: StatusFail}
}

func (h *Handler) probe(ctx context.Context, c Check) (res checkResult) {
	defer func() {
		if p := recover(); p != nil {
			slog.Error("health probe panicked", "panic", p)
		}
	}()
	if err := c.Pinger.Ping(ctx); errors.Is(err, context.Canceled) {
		slog.Warn("health probe canceled")
	} else if err != nil {
		slog.Error("health probe failed", "error", err)
	}
	return res
}
"""
    GO_FAILED = '		slog.Error("health probe failed", "error", err)\n'
    GO_TIMEOUT = '	slog.Error("health probe timed out", "dependency", c.Name)\n'

    def node(self, text):
        return self.run_on({"src/lib/server/health.ts": text})

    def go(self, text, **extra):
        return self.run_on({"lib/go.mod": "module x\n", "lib/health/health.go": text, **extra})

    def test_both_paths_logged_pass(self):
        for st, detail in (self.node(self.NODE), self.go(self.GO)):
            self.assertEqual(st, audit.PASS, detail)

    def test_a_silent_path_does_not_pass(self):
        for run, text, cut, want in (
            (self.node, self.NODE, self.NODE_FAILED, audit.FAIL),
            (self.node, self.NODE, self.NODE_TIMEOUT, audit.FAIL),
            (self.go, self.GO, self.GO_FAILED, audit.FAIL),
            # What a late Go probe ends in is not read, only that no log says so.
            (self.go, self.GO, self.GO_TIMEOUT, audit.MANUAL),
        ):
            self.assertIn(cut, text)
            st, detail = run(text.replace(cut, ""))
            self.assertEqual(st, want, f"{cut}: {detail}")

    def test_words_in_a_value_do_not_sort_the_log(self):
        st, detail = self.node(self.NODE.replace("dependency ${dep.name} is", "after ${timeout}ms ${dep.name} is"))
        self.assertEqual(st, audit.PASS, detail)

    def test_a_commented_timeout_log_does_not_count(self):
        st, detail = self.node(self.NODE.replace(self.NODE_TIMEOUT, "  // log.error(`readyz: timed out`)\n"))
        self.assertEqual(st, audit.FAIL, detail)

    def test_a_go_test_log_does_not_count(self):
        test = 'package health\n\nfunc f() { slog.Error("health probe failed") }\n'
        st, detail = self.go(self.GO.replace(self.GO_FAILED, ""), **{"lib/health/health_test.go": test})
        self.assertEqual(st, audit.FAIL, detail)

    def test_a_log_in_a_sibling_file_counts(self):
        """The sibling names the handler without its route's slash."""
        log = (
            "package health\n\nfunc (h *Handler) failed(err error) {\n"
            + self.GO_FAILED.replace("health probe", "readyz: probe")
            + "}\n"
        )
        st, detail = self.go(self.GO.replace(self.GO_FAILED, "\t\th.failed(err)\n"), **{"lib/health/log.go": log})
        self.assertEqual(st, audit.PASS, detail)

    def test_a_log_in_another_package(self):
        """It never makes a pass; a handler with no log of its own may lean on it."""
        other = {"lib/store/migrate.go": 'package store\n\nfunc m() { slog.Error("stuck; /readyz reports it") }\n'}
        one = self.GO.replace(self.GO_FAILED, "")
        for text, want in ((one, audit.FAIL), (one.replace(self.GO_TIMEOUT, ""), audit.MANUAL)):
            st, detail = self.go(text, **other)
            self.assertEqual(st, want, detail)

    def test_a_silent_return_before_the_failure_log_is_not_a_pass(self):
        for test in ("ctx.Err() != nil", "os.IsTimeout(err)", "ne.Timeout()"):
            st, detail = self.go(
                "package health\n\nfunc (h *H) Ready(w http.ResponseWriter, r *http.Request) {\n"
                f"	if err := ping(ctx); {test} {{\n		return\n	}} else if err != nil {{\n"
                '		slog.Error("health probe failed", "error", err)\n	}\n}\n'
            )
            self.assertEqual(st, audit.MANUAL, f"{test}: {detail}")

    def test_a_log_the_words_do_not_settle_is_manual(self):
        for text in (
            self.GO.replace("probe timed out", "probe abandoned at the deadline"),
            self.GO.replace("probe timed out", "probe cancelled at the deadline"),
            self.GO.replace("probe timed out", "probe failed: timed out").replace(self.GO_FAILED, ""),
            self.GO.replace('slog.Error("health probe failed"', 'slog.With("a", 1).Error("health probe failed"'),
            self.GO.replace('slog.Error("health probe failed"', "slog.Error(msg"),
            self.GO.replace('slog.Error("health probe failed"', 'slog.With("a", 1).Error(msg'),
            self.GO.replace('slog.Error("health probe failed"', "slog.LogAttrs(ctx, slog.LevelError, msg"),
            self.GO.replace('slog.Error("health probe failed"', 'h.report("health probe failed"'),
            self.GO.replace(
                'slog.Error("health probe failed"', 'slog.LogAttrs(ctx, slog.LevelError, "health probe failed"'
            ),
        ):
            self.assertNotEqual(text, self.GO)
            st, detail = self.go(text)
            self.assertEqual(st, audit.MANUAL, f"{detail}\n{text}")

    def test_error_context_counts_and_http_error_is_no_log(self):
        st, detail = self.go(self.GO.replace('slog.Error("health', 'slog.ErrorContext(r.Context(), "health'))
        self.assertEqual(st, audit.PASS, detail)
        st, detail = self.go(
            self.GO.replace('slog.Error("health probe failed", "error", err)', "http.Error(w, x, 503)")
        )
        self.assertEqual(st, audit.FAIL, detail)

    def test_a_late_node_probe_that_may_be_logged_is_manual(self):
        late = self.NODE.replace(self.NODE_TIMEOUT, "")
        after_race = "deadline])\n"
        for text in (
            late.replace(
                "  return deps.map(", "  for (const d of bad) log.error(`readyz: ${d} is down`)\n  return deps.map("
            ),
            late.replace(after_race, after_race + '  if (!done) throw new Error("late")\n'),
            late.replace("setTimeout(resolve", "setTimeout(() => reject(late)"),
            "try { await ping(AbortSignal.timeout(3000)) } catch (err) {\n"
            '  if (err.name === "TimeoutError") return\n  log.error("readyz: probe failed", err)\n}\n',
        ):
            self.assertNotEqual(text, late)
            st, detail = self.node(text)
            self.assertEqual(st, audit.MANUAL, f"{detail}\n{text}")

    def test_the_routes_log_covers_the_health_module(self):
        st, detail = self.run_on(
            {
                "src/lib/server/health.ts": self.NODE.replace(self.NODE_TIMEOUT, ""),
                "src/routes/readyz.ts": 'if (body.status !== "ok") log.error("readyz: not ready")\n',
            }
        )
        self.assertEqual(st, audit.MANUAL, detail)

    def test_a_silent_catch_beside_another_log_is_not_a_pass(self):
        st, detail = self.node(
            'try { await ping() } catch { status = "fail" }\n'
            'try { await all() } catch (e) { log.error("readyz: handler threw", e) }\n'
        )
        self.assertEqual(st, audit.MANUAL, detail)
        st, detail = self.node(self.NODE + 'try { await more() } catch { status = "fail" }\n')
        self.assertEqual(st, audit.MANUAL, detail)

    def test_health_probe_names_readyz_in_go_only(self):
        st, detail = self.node('log.error("health probe failed")\n')
        self.assertEqual(st, audit.FAIL, detail)

    def test_go_without_a_handler(self):
        for text, want in (
            ("package x\n\n// /readyz is Node's\n", audit.NA),
            ('package x\n\nfunc f() { r.Get("/readyz", h.Check) }\n', audit.MANUAL),
        ):
            st, detail = self.go(text)
            self.assertEqual(st, want, detail)

    def test_the_scan_is_linear(self):
        for junk in (
            "func(",
            '"',
            "'\\",
            "/*",
            "`\\",
            "catch(",
            "log.error(",
            "slog.Error(",
            "{",
            "${",
            "func (h) ready",
        ):
            text = junk * (400_000 // len(junk))
            t0 = time.process_time()
            code, failed, _timeout, _unclear = audit._probe_logs(text, "readyz")
            audit._js_misses(code, failed)
            audit._GO_READY.search(code)
            self.assertLess(time.process_time() - t0, 5, junk)


class SENTRY03(unittest.TestCase):
    INIT = "Sentry.init({\n  release: __SENTRY_RELEASE__,\n});\n"
    VITE = (
        "const appVersion = readVersion();\n"
        "const release = sentryRelease(appVersion);\n"
        "export default defineConfig({\n"
        "  define: {\n"
        "    __APP_VERSION__: JSON.stringify(appVersion),\n"
        "    __SENTRY_RELEASE__: JSON.stringify(release),\n  },\n"
        '  maps: ["./.output/**/*.map"],\n'
        "  plugins: [sentryVitePlugin({ release: {\n    // why } it is passed\n    name: release,\n  } })],\n"
        "});\n"
    )

    def run_on(self, init, vite):
        with tempfile.TemporaryDirectory() as d:
            r = git_repo(pathlib.Path(d), "app")
            write(r, "ui/src/lib/sentry.ts", init)
            write(r, "ui/vite.config.ts", vite)
            git(r, "add", "-A")
            git(r, "commit", "-q", "-m", "x")
            return audit.CHECKS["SENTRY-03"](r)

    def test_the_bundle_version_passes(self):
        st, detail = self.run_on("Sentry.init({ release: __APP_VERSION__ });\n", "")
        self.assertEqual(st, audit.PASS, detail)

    def test_a_constant_derived_from_the_version_passes(self):
        st, detail = self.run_on(self.INIT, self.VITE)
        self.assertEqual(st, audit.PASS, detail)

    def test_a_constant_that_breaks_either_half_fails(self):
        for name, vite in {
            "not from the version": self.VITE.replace("sentryRelease(appVersion)", "process.env.TAG"),
            "upload tags another name": self.VITE.replace("name: release", "name: other"),
            "upload name only in a comment": self.VITE.replace("    name: release", "    // name: release"),
            "an environment override wins": self.VITE.replace("= sentry", "= process.env.R || sentry"),
            "version from elsewhere": self.VITE.replace("= readVersion()", "= process.env.npm_package_version"),
            "upload name only in a block comment": self.VITE.replace("name: release", '/* name: release, */ name: "x"'),
            "the value continues with a call": self.VITE.replace(
                "(appVersion);\n", "(appVersion)\n  .concat(process.env.X);\n"
            ),
            "the value continues with an operator": self.VITE.replace(
                "(appVersion);\n", "(appVersion)\n  + process.env.X;\n"
            ),
            "a second define replaces it": self.VITE.replace(
                "  },\n  maps", "    ...(process.env.R && { __SENTRY_RELEASE__: process.env.R }),\n  },\n  maps"
            ),
            "never defined": "export default {};\n",
        }.items():
            st, _ = self.run_on(self.INIT, vite)
            self.assertEqual(st, audit.FAIL, name)

    def test_a_value_without_a_semicolon_passes(self):
        st, detail = self.run_on(self.INIT, self.VITE.replace("(appVersion);\n", "(appVersion)\n"))
        self.assertEqual(st, audit.PASS, detail)

    def test_a_runtime_value_fails(self):
        for init in (
            "Sentry.init({ release: cfg.release || undefined });\n",
            "Sentry.init({\n  /*\n  release: __SENTRY_RELEASE__,\n  */\n  release: cfg.r,\n});\n",
        ):
            st, _ = self.run_on(init, self.VITE)
            self.assertEqual(st, audit.FAIL, init)


class REF01(unittest.TestCase):
    """An app's fleet pins are checked against the register's origin/main,
    not its working tree: the fleet PR merges first, so a fact that exists
    only on an unmerged fleet branch must fail the app citing it."""

    FLEET_MD = "## Fleet\n- name: fx\n## Repos\n### app\n- group: apps\n"

    setUp_globals = Configured.setUp
    tearDown_globals = Configured.tearDown

    def setUp(self):
        self.setUp_globals()
        fleet_fixture(self.root, self.FLEET_MD)
        write(self.root, ".fleet/reference/organization/roles/desk-volunteer.md", "role: desk-volunteer@1\n\n# Desk\n")
        write(
            self.root,
            ".fleet/reference/business/strategy.md",
            "goal: more-loans@1\n\ngoal: tools-that-work@2\n\n# Strategy\n",
        )
        # Opens with a header-shaped line, so only the CHANGELOG exclusion
        # keeps role:ghost@1 from being defined.
        write(self.root, ".fleet/reference/CHANGELOG.md", "role: ghost@1\n\n- role:ghost@1: history\n")
        self.reg = review_register(self.root)
        self.app = git_repo(self.root, "app")
        with contextlib.redirect_stderr(io.StringIO()):
            audit.configure(self.root)

    def tearDown(self):
        audit._FLEET_REFERENCE.clear()
        self.tearDown_globals()

    def verdict(self):
        return audit.CHECKS["REF-01"](self.app)

    def cite(self, pin, rel="reference/personas/clerk.md"):
        write(self.app, rel, f"persona: clerk@1\n\ncites: {pin}\n")

    def item(self, n, status, line):
        write(self.app, f".plans/items/{n:03d}-t.md", f"---\nid: {n}\nstatus: {status}\n---\n\n## Context\n\n{line}\n")

    def test_no_fleet_pins_is_na(self):
        write(self.app, "reference/entities/loan.md", "entity: loan@1\n\n# Loan\n")
        write(self.app, "reference/CHANGELOG.md", "- role:ghost@1: history, not a pin\n")
        self.assertEqual(self.verdict()[0], audit.NA)

    def test_a_pin_on_origin_main_passes(self):
        self.cite("role:desk-volunteer@1")
        self.item(1, "ready", "Reference: goal:more-loans@1, entity:loan@1")
        status, detail = self.verdict()
        self.assertEqual(status, audit.PASS, detail)
        self.assertIn("2 fleet pin(s)", detail)

    def test_a_made_up_pin_fails(self):
        self.cite("role:ghost@1")
        status, detail = self.verdict()
        self.assertEqual(status, audit.FAIL)
        self.assertIn("role:ghost@1 (not on the register's origin/main; cited in reference/personas/clerk.md)", detail)

    def test_a_row_header_at_another_version_fails(self):
        self.cite("goal:tools-that-work@1")
        status, detail = self.verdict()
        self.assertEqual(status, audit.FAIL)
        self.assertIn("origin/main has @2", detail)

    def test_open_items_count_and_done_items_do_not(self):
        self.item(1, "done", "Reference: role:ghost@1")
        self.item(2, "ready", "Mentions role:ghost@2 off a Reference line.")
        self.assertEqual(self.verdict()[0], audit.NA)
        self.item(3, "ready", "Reference: role:ghost@3. Prose after the pin.")
        status, detail = self.verdict()
        self.assertEqual(status, audit.FAIL)
        self.assertIn("role:ghost@3", detail)
        self.assertIn(".plans/items/003-t.md", detail)

    def test_an_unmerged_fleet_commit_does_not_resolve(self):
        write(self.reg, "reference/organization/roles/clerk.md", "role: clerk@1\n\n# Clerk\n")
        git(self.reg, "add", "-A")
        git(self.reg, "commit", "-q", "-m", "unmerged role")
        self.cite("role:clerk@1")
        self.assertEqual(self.verdict()[0], audit.FAIL, "the working tree is not origin/main")
        git(self.reg, "push", "-q", "origin", "main")
        audit._FLEET_REFERENCE.clear()
        audit._REGISTER_READ.clear()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.verdict()[0], audit.PASS, "merged, it resolves")

    def test_the_fleet_changelog_defines_nothing(self):
        self.cite("role:ghost@1")
        self.assertEqual(self.verdict()[0], audit.FAIL)

    def test_a_pin_needs_its_kind_whole_and_its_version_exact(self):
        self.cite("subrole:desk-volunteer@1 and x-goal:more-loans@1")
        self.assertEqual(self.verdict()[0], audit.NA, "a longer word ending in a kind is not a pin")
        self.cite("role:desk-volunteer@10")
        status, detail = self.verdict()
        self.assertEqual(status, audit.FAIL)
        self.assertIn("role:desk-volunteer@10", detail)

    def test_reference_header_stops_at_the_first_other_line(self):
        self.assertEqual(
            audit.reference_header("role: a@1\n\nrole: b@2\n\n# A\n\nrole: x@1\n"), {"role:a": 1, "role:b": 2}
        )
        self.assertEqual(audit.reference_header("capabilities: shop@1\n"), {"capability:shop": 1})
        self.assertEqual(audit.reference_header("# Title\nrole: x@1\n"), {})

    def test_untracked_plans_come_from_the_checkout(self):
        self.item(1, "ready", "Reference: role:ghost@4")
        snap = self.root / "snap" / "app"
        write(snap, "README.md", "x\n")
        self.assertEqual(audit.REPO_DIR["app"], self.app)
        self.assertEqual(
            list(audit.fleet_pins(snap)), ["role:ghost@4"], "a snapshot without .plans/ reads the checkout's"
        )
        write(snap, ".plans/items/002-t.md", "---\nstatus: ready\n---\nReference: role:ghost@5\n")
        self.assertEqual(list(audit.fleet_pins(snap)), ["role:ghost@5"], "a tracked .plans/ is the audited one")

    def test_fleet_kinds_match_hero_lib(self):
        lib = (HERE / "hero-lib.sh").read_text()
        line = next(ln for ln in lib.splitlines() if ln.startswith("_HERO_FLEET_KINDS="))
        self.assertEqual(tuple(line.split("=", 1)[1].strip('"').split()), audit.FLEET_KINDS)

    def test_a_failed_fetch_is_unverified(self):
        self.cite("role:desk-volunteer@1")
        git(self.reg, "remote", "set-url", "origin", str(self.root / "gone.git"))
        audit._REGISTER_READ.clear()  # configure() resolved it before the URL moved
        with contextlib.redirect_stderr(io.StringIO()):
            status, detail = self.verdict()
        self.assertEqual(status, audit.MANUAL, "the ref may be stale or rewritten")
        self.assertIn("fetching origin main failed", detail)

    def test_origin_main_that_does_not_resolve_is_unverified(self):
        self.cite("role:desk-volunteer@1")
        git(self.reg, "update-ref", "-d", "refs/remotes/origin/main")
        with mock.patch.object(audit, "register_source", return_value=(None, True, "x")):
            status, detail = self.verdict()
        self.assertEqual(status, audit.MANUAL)
        self.assertIn("does not resolve", detail)

    def test_origin_main_without_reference_is_unverified(self):
        self.cite("role:desk-volunteer@1")
        git(self.reg, "rm", "-rq", "reference")
        git(self.reg, "commit", "-q", "-m", "drop reference")
        git(self.reg, "push", "-q", "origin", "main")
        with contextlib.redirect_stderr(io.StringIO()):
            status, detail = self.verdict()
        self.assertEqual(status, audit.MANUAL, "an empty fleet must not fail the app")
        self.assertIn("no reference/", detail)

    def test_a_failed_ls_tree_is_unverified(self):
        self.cite("role:desk-volunteer@1")
        real = audit.sh

        def broken(cwd, cmd):
            return (128, "") if "ls-tree" in cmd else real(cwd, cmd)

        with contextlib.redirect_stderr(io.StringIO()), mock.patch.object(audit, "sh", broken):
            status, detail = self.verdict()
        self.assertEqual(status, audit.MANUAL)
        self.assertIn("ls-tree", detail)

    def test_no_register_is_unverified_not_failed(self):
        self.cite("role:desk-volunteer@1")
        audit.REGISTER = None
        status, detail = self.verdict()
        self.assertEqual(status, audit.MANUAL)
        self.assertIn("unresolved: no fleet reference", detail)


if __name__ == "__main__":
    unittest.main()
