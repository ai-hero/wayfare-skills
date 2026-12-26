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
echo '[ -z "${GIT_DIR:-}" ]' > "$W/env.test.sh"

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
GIT_DIR=/nonexistent bash "$RUN" "$W/env.test.sh" > /dev/null 2>&1; rc=$?
check "GIT_DIR from a commit hook does not reach a suite" "0" "$rc"

echo "run-tests.test.sh: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
