#!/usr/bin/env bash
# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.

# Tests for run-tests.sh: a failure anywhere has to fail the whole run.
set -uo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
RUN="$HERE/run-tests.sh"
PASS=0
FAIL=0
check() { # name expected actual
  if [ "$2" = "$3" ]; then
    PASS=$((PASS + 1))
  else
    FAIL=$((FAIL + 1))
    printf 'FAIL  %s\n      expected: [%s]\n      actual:   [%s]\n' "$1" "$2" "$3"
  fi
}

W="$(mktemp -d)"
trap 'rm -rf "$W"' EXIT
echo 'echo quiet-output' > "$W/good.test.sh"
echo 'echo why-it-broke; exit 3' > "$W/bad one.test.sh"
echo 'kill -9 $$' > "$W/killed.test.sh"
# shellcheck disable=SC2016
echo '[ -z "${GIT_DIR:-}${GIT_INDEX_FILE:-}${GIT_WORK_TREE:-}" ]' > "$W/env.test.sh"

for jobs in 1 4; do
  out=$(TEST_JOBS=$jobs bash "$RUN" "$W/good.test.sh" "$W/env.test.sh" 2>&1); rc=$?
  check "jobs=$jobs: all pass" "0 1" "$rc $(grep -c '2 suites passed' <<<"$out")"
  check "jobs=$jobs: a passing suite's output is not printed" "0" "$(grep -c quiet-output <<<"$out")"
  out=$(TEST_JOBS=$jobs bash "$RUN" "$W/bad one.test.sh" "$W/good.test.sh" 2>&1); rc=$?
  check "jobs=$jobs: one failure fails the run" "1" "$rc"
  check "jobs=$jobs: and shows its output" "1" "$(grep -c '^why-it-broke$' <<<"$out")"
  check "jobs=$jobs: the other suites still run" "1" "$(grep -c '^ok .*good.test.sh' <<<"$out")"
  TEST_JOBS=$jobs bash "$RUN" "$W/killed.test.sh" "$W/good.test.sh" > /dev/null 2>&1; rc=$?
  check "jobs=$jobs: a killed suite fails the run" "1" "$rc"
done
bash "$RUN" "$W/missing.test.sh" > /dev/null 2>&1; rc=$?
check "a suite that is not there fails the run" "1" "$rc"
GIT_DIR=/nonexistent GIT_INDEX_FILE=/x GIT_WORK_TREE=/y bash "$RUN" "$W/env.test.sh" > /dev/null 2>&1; rc=$?
check "git's variables from a commit hook do not reach a suite" "0" "$rc"

# With no arguments, which is how CI and the hook call it.
mkdir -p "$W/repo/scripts" "$W/repo/assets/x/hooks"
cp "$RUN" "$W/repo/scripts/"
for t in scripts/validate scripts/other assets/x/hooks/y; do echo 'exit 0' > "$W/repo/$t.test.sh"; done
out=$(cd "$W" && bash repo/scripts/run-tests.sh 2>&1); rc=$?
check "no arguments: every suite runs once" "0 assets/x/hooks/y.test.sh scripts/other.test.sh scripts/validate.test.sh" \
  "$rc $(awk '$1 == "ok" {print $3}' <<<"$out" | sort | paste -sd' ' -)"

# Each waits for the other, so they pass only when they run together.
for p in a:b b:a; do
  echo "touch '$W/${p%:*}.up'; for i in 1 2 3 4 5 6 7 8 9 10; do [ -e '$W/${p#*:}.up' ] && exit 0; sleep 1; done; exit 1" > "$W/meet-${p%:*}.test.sh"
done
TEST_JOBS=2 bash "$RUN" "$W/meet-a.test.sh" "$W/meet-b.test.sh" > /dev/null 2>&1; rc=$?
check "two jobs run at the same time" "0" "$rc"

for bad in 0 abc -1; do
  TEST_JOBS=$bad bash "$RUN" "$W/good.test.sh" > /dev/null 2>&1; rc=$?
  check "TEST_JOBS=$bad is refused" "1" "$rc"
done

echo "run-tests.test.sh: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
