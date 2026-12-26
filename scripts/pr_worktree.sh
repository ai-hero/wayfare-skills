#!/usr/bin/env bash
# Copyright (c) 2026 A.I. Hero, Inc.
# All Rights Reserved.

# Check out a PR's own branch in a worktree apart from the caller's checkout,
# at the head on origin, and print its path. A second run reuses it.
#
# Usage: DIR=$(bash scripts/pr_worktree.sh PR_NUMBER)
#
# Exit 1, changing nothing, when that branch holds commits origin does not have
# or is checked out somewhere else: resetting it would lose someone's work.

set -euo pipefail
stop() { echo "pr_worktree: $*" >&2; exit 1; }

PR="${1:-}"
[[ "$PR" =~ ^[0-9]+$ ]] || stop "usage: pr_worktree.sh PR_NUMBER"
BRANCH=$(gh pr view "$PR" --json headRefName -q .headRefName) || stop "cannot read PR $PR"
[ -n "$BRANCH" ] || stop "PR $PR has no branch"
TOP=$(git rev-parse --path-format=absolute --git-common-dir)
DIR="${XDG_CACHE_HOME:-$HOME/.cache}/wayfare/$(basename "$(dirname "$TOP")")-$(cksum <<< "$TOP" | cut -d' ' -f1)/pr-$PR"
LOCAL="refs/heads/$BRANCH"
REMOTE="refs/remotes/origin/$BRANCH"
LAST="refs/wayfare/worktrees/$PR"
# Nothing local exists on a branch that is part of a head seen before: origin's
# own, or the last one this script checked out.
safe=no
for seen in "$REMOTE" "$LAST"; do
  git merge-base --is-ancestor "$LOCAL" "$seen" 2>/dev/null && safe=yes
done
git fetch -q origin "+refs/heads/$BRANCH:refs/remotes/origin/$BRANCH" || stop "cannot fetch $BRANCH"

if [ "$safe" = no ] && git show-ref -q --verify "$LOCAL"; then
  # By patch, not by hash: a rebase on GitHub rewrites commits we already had.
  # git cherry leaves merges out, and one can hold a fix of its own.
  MINE=$(( $(git cherry "$REMOTE" "$LOCAL" | grep -c '^+' || true) + $(git rev-list --count --merges "$REMOTE..$LOCAL") ))
  [ "$MINE" -eq 0 ] || stop "$BRANCH has $MINE local commit(s) that origin lacks; push or drop them first"
fi
if [ -e "$DIR" ]; then
  [ "$(git -C "$DIR" branch --show-current)" = "$BRANCH" ] || stop "$DIR is not on $BRANCH"
  [ -z "$(git -C "$DIR" status --porcelain)" ] || stop "$DIR has uncommitted changes"
  git -C "$DIR" reset -q --hard "$REMOTE"
else
  mkdir -p "$(dirname "$DIR")"
  git worktree add -q -B "$BRANCH" "$DIR" "$REMOTE" >&2 \
    || stop "cannot check out $BRANCH; is it checked out in another worktree?"
fi
git update-ref "$LAST" "$REMOTE"
printf '%s\n' "$DIR"
