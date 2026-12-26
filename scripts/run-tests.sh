#!/usr/bin/env bash
# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.

# Run the shell suites side by side: `just test` and the commit hook both call
# this. With no arguments it runs every suite; with arguments, only those.
#
#     run-tests.sh [SUITE...]        TEST_JOBS=1 runs them one at a time
#
# A suite must keep its state in its own `mktemp -d`. One that writes to a
# fixed path or to this checkout fails here only some of the time.
set -uo pipefail

if [ "${1:-}" = --one ]; then
  out=$(mktemp) || exit 1
  start=$SECONDS
  # Output is held until the end, so this line is all that names a hung suite.
  echo "start        $2"
  bash "$2" > "$out" 2>&1
  rc=$?
  # One printf per suite, so two that finish together do not interleave.
  if [ "$rc" -eq 0 ]; then
    printf 'ok    %4ds  %s\n' "$((SECONDS - start))" "$2"
  else
    printf 'FAIL  %4ds  %s (exit %s)\n%s\n' "$((SECONDS - start))" "$2" "$rc" "$(cat "$out")"
  fi
  rm -f "$out"
  [ "$rc" -eq 0 ]
  exit
fi

self="$(cd "$(dirname "$0")" && pwd)/$(basename "$0")"

if [ "$#" -eq 0 ]; then
  cd "$(dirname "$self")/.." || exit 1
  # validate.test.sh takes longer than any other suite. Started last, as the
  # glob would have it, it runs alone at the end.
  set -- scripts/validate.test.sh
  for t in scripts/*.test.sh assets/*/hooks/*.test.sh; do
    [ "$t" = scripts/validate.test.sh ] || set -- "$@" "$t"
  done
fi
for t in "$@"; do
  [ -f "$t" ] || { echo "run-tests: no such suite: $t" >&2; exit 1; }
done

# A commit hook inherits GIT_DIR, and a suite's fixture `git init` or
# `git config` then lands in the real repo: it set core.bare=true here and
# wrote a `t` identity into .git/config.
# shellcheck disable=SC2046
unset $(git rev-parse --local-env-vars 2>/dev/null)

jobs=${TEST_JOBS:-$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 2)}
# xargs reads 0 as "no limit", which starts every suite at once.
case $jobs in '' | *[!0-9]* | 0*) echo "run-tests: TEST_JOBS must be 1 or more, not '$jobs'" >&2; exit 1 ;; esac
# Past 8 the longest suite sets the time, and a laptop has other work.
[ "$jobs" -le 8 ] || jobs=8

printf '%s\0' "$@" | xargs -0 -n 1 -P "$jobs" bash "$self" --one
rc=$?
if [ "$rc" -eq 0 ]; then
  echo "run-tests: $# suites passed in ${SECONDS}s, $jobs at a time"
else
  echo "run-tests: a suite failed; see the FAIL line above, or a start line with no result" >&2
  exit 1
fi
