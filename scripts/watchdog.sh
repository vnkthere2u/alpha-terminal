#!/usr/bin/env bash
# Daily watchdog for the macro brief (idempotent; safe to run any number of times).
#
# GitHub's built-in cron is unreliable on this repo (runs fired hours late or not at all),
# so a scheduled Claude Code task runs this script at ~06:38 and ~08:10 Dubai time from a
# clone of the repo. If today's edition is missing on main, it pushes a commit touching
# .github/trigger/brief.txt whose message starts with "trigger:". That push starts
# brief.yml, which then runs with --skip-if-done, so overlapping triggers never send a
# second brief.
#
# Usage: scripts/watchdog.sh [--dry-run]
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

TODAY=$(TZ=Asia/Dubai date +%F)
DOW=$(TZ=Asia/Dubai date +%u)   # 1=Mon ... 6=Sat 7=Sun
DRY=${1:-}

if [ "$DOW" = 6 ]; then echo "SKIP: Saturday, no brief scheduled"; exit 0; fi

git fetch -q origin main
if git cat-file -e "origin/main:docs/data/history/$TODAY.json" 2>/dev/null; then
  # An edition built before 05:00 Dubai (e.g. by a GitHub cron that fired hours late)
  # predates the prior US close and is stale: rebuild it.
  HOUR=$(git show "origin/main:docs/data/history/$TODAY.json" | python3 -c \
    'import json,sys,datetime; print(datetime.datetime.fromisoformat(json.load(sys.stdin)["generated_at"]).hour)' \
    2>/dev/null || echo 99)
  if [ "$HOUR" -ge 5 ]; then echo "OK: edition $TODAY already published"; exit 0; fi
  echo "STALE: edition $TODAY was built at ${HOUR}h Dubai, before the US close; rebuilding"
fi
if [ "$DRY" = "--dry-run" ]; then echo "DRY-RUN: edition $TODAY missing, would trigger"; exit 0; fi

TMP=$(mktemp -d)
trap 'git worktree remove --force "$TMP" >/dev/null 2>&1 || true; rm -rf "$TMP"' EXIT
git worktree add -q --detach "$TMP" origin/main
mkdir -p "$TMP/.github/trigger"
printf 'brief requested %s\n' "$(date -u +%FT%TZ)" > "$TMP/.github/trigger/brief.txt"
git -C "$TMP" add .github/trigger/brief.txt
git -C "$TMP" -c user.name="alpha-terminal-watchdog" -c user.email="watchdog@users.noreply.github.com" \
  commit -q -m "trigger: brief $TODAY"

for i in 1 2 3 4; do
  if git -C "$TMP" push -q origin HEAD:main; then
    echo "TRIGGERED: edition $TODAY missing, pushed $(git -C "$TMP" rev-parse --short HEAD)"; exit 0
  fi
  sleep $((i * 5))
  git -C "$TMP" fetch -q origin main && git -C "$TMP" rebase -q origin/main
done
echo "ERROR: could not push trigger commit"; exit 1
