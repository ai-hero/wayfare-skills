// Copyright (c) 2026 A.I. Hero, Inc.
// All Rights Reserved.

// Put one PR's npm changes onto a newer base, with no network.
//
//   node lock_merge.mjs DIR ONTO HEAD
//
// Run from the repo root. Reads package.json and package-lock.json from git and
// writes DIR's two files: ONTO's content plus what HEAD changed since their
// merge base, the higher version winning where both moved.
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";

const DEP_KEYS = ["dependencies", "devDependencies", "optionalDependencies", "peerDependencies", "overrides"];
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const isMap = (x) => x !== null && typeof x === "object";

// npm's own semver, never the repo's: this runs beside a PR under review.
const npmRoot = execFileSync("npm", ["root", "-g"], { encoding: "utf8" }).trim();
const semver = createRequire(path.join(npmRoot, "npm", "package.json"))("semver");

function notLower(a, b) {
  const low = (x) => semver.valid(x) ?? (semver.validRange(x) ? semver.minVersion(x) : null);
  const [x, y] = [low(String(a).replace(/^npm:@?[^@]+@/, "")), low(String(b).replace(/^npm:@?[^@]+@/, ""))];
  return !x || !y || semver.gte(x, y);
}

function mergeMap(onto, base, head) {
  for (const name of new Set([...Object.keys(base), ...Object.keys(head)])) {
    if (same(base[name], head[name])) continue;
    // The base dropped this name after the PR branched, so it stays dropped.
    if (name in base && !(name in onto)) continue;
    if (!(name in head)) delete onto[name];
    else if (isMap(head[name]) && isMap(onto[name])) mergeMap(onto[name], isMap(base[name]) ? base[name] : {}, head[name]);
    else if (!(name in onto) || isMap(head[name]) || isMap(onto[name]) || notLower(head[name], onto[name]))
      onto[name] = head[name];
  }
}

export function mergeManifest(onto, base, head) {
  for (const key of DEP_KEYS) {
    if (!base[key] && !head[key]) continue;
    const had = Boolean(onto[key]);
    onto[key] ??= {};
    mergeMap(onto[key], base[key] ?? {}, head[key] ?? {});
    if (!had && Object.keys(onto[key]).length === 0) delete onto[key];
  }
}

export function mergeLock(onto, base, head) {
  mergeManifest(onto.packages[""], base.packages[""], head.packages[""]);
  const [o, b, h] = [onto.packages, base.packages, head.packages];
  for (const key of new Set([...Object.keys(b), ...Object.keys(h)])) {
    if (key === "" || same(b[key], h[key])) continue;
    if (!(key in h)) {
      if (same(o[key], b[key])) delete o[key];
    } else if (key in b && !(key in o)) continue;
    else if (!o[key] || same(o[key], b[key]) || notLower(h[key].version, o[key].version)) o[key] = h[key];
  }
}

function resolve(packages, from, name) {
  for (let at = from; ; ) {
    const key = `${at ? `${at}/` : ""}node_modules/${name}`;
    if (packages[key]) return key;
    if (!at) return null;
    const i = at.lastIndexOf("node_modules/");
    at = i <= 0 ? "" : at.slice(0, i - 1);
  }
}

// Merging entry by entry leaves nested copies whose parent has moved on. npm ci
// accepts such a lockfile, so nothing else reports two routers in one build.
export function prune(packages, satisfies) {
  const removed = [];
  const fits = (key, range) => satisfies(packages[key].version, range);
  for (let again = true; again; ) {
    again = false;
    for (const [key, entry] of Object.entries(packages)) {
      if (!key || !packages[key]) continue;
      for (const [name, range] of Object.entries({ ...entry.dependencies, ...entry.optionalDependencies })) {
        const own = `${key}/node_modules/${name}`;
        if (!packages[own] || fits(own, range)) continue;
        const copy = packages[own];
        delete packages[own];
        const outer = resolve(packages, key, name);
        if (outer && fits(outer, range)) {
          removed.push(own);
          again = true;
        } else packages[own] = copy;
      }
    }
  }
  const seen = new Set([""]);
  for (const queue = [""]; queue.length; ) {
    const key = queue.pop();
    const e = packages[key];
    // A workspace link reaches the folder entry it points at.
    if (e.link && packages[e.resolved] && !seen.has(e.resolved)) {
      seen.add(e.resolved);
      queue.push(e.resolved);
    }
    const dev = key.includes("node_modules/") ? {} : e.devDependencies;
    for (const name of Object.keys({ ...e.dependencies, ...e.optionalDependencies, ...e.peerDependencies, ...dev })) {
      const target = resolve(packages, key, name);
      if (target && !seen.has(target)) {
        seen.add(target);
        queue.push(target);
      }
    }
  }
  for (const key of Object.keys(packages)) {
    if (seen.has(key)) continue;
    removed.push(key);
    delete packages[key];
  }
  return removed;
}

// Every dependency that is missing or out of range. An override makes some of
// these normal, so the caller compares the list with the base's own.
export function broken(packages, satisfies) {
  const out = [];
  for (const [key, e] of Object.entries(packages)) {
    const dev = key.includes("node_modules/") ? {} : e.devDependencies;
    const peers = Object.entries(e.peerDependencies ?? {}).filter(([n]) => !e.peerDependenciesMeta?.[n]?.optional);
    for (const [name, range] of [...Object.entries({ ...e.dependencies, ...dev }), ...peers]) {
      const at = resolve(packages, key, name);
      if (e.optionalDependencies?.[name]) continue;
      if (!at || (packages[at].version && !satisfies(packages[at].version, range)))
        out.push(`${key || "root"} needs ${name}@${range}, has ${at ? packages[at].version : "none"}`);
    }
  }
  return out;
}

function main([dir, onto, head]) {
  if (!head) {
    console.error("usage: lock_merge.mjs DIR ONTO HEAD");
    process.exit(2);
  }
  const git = (...args) => execFileSync("git", args, { encoding: "utf8", maxBuffer: 1 << 28 });
  const read = (ref, file) => JSON.parse(git("show", `${ref}:${path.posix.join(dir, file)}`));
  const satisfies = (v, r) => !semver.validRange(r) || semver.satisfies(v, r, { includePrerelease: true });

  const base = git("merge-base", onto, head).trim();
  const [manifest, lock] = [read(onto, "package.json"), read(onto, "package-lock.json")];
  const known = new Set(broken(lock.packages, satisfies));
  mergeManifest(manifest, read(base, "package.json"), read(head, "package.json"));
  mergeLock(lock, read(base, "package-lock.json"), read(head, "package-lock.json"));
  const removed = prune(lock.packages, satisfies);
  lock.packages = Object.fromEntries(Object.entries(lock.packages).sort(([a], [b]) => (a < b ? -1 : 1)));
  for (const [file, data] of [["package.json", manifest], ["package-lock.json", lock]])
    fs.writeFileSync(path.join(dir, file), `${JSON.stringify(data, null, 2)}\n`);
  console.log(`merged ${dir}: removed ${removed.length} stale or unused entries`);
  const fresh = broken(lock.packages, satisfies).filter((x) => !known.has(x));
  if (fresh.length) {
    console.error(`the merged lockfile does not hold together, so run npm install instead:\n  ${fresh.join("\n  ")}`);
    process.exit(1);
  }
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) main(process.argv.slice(2));
