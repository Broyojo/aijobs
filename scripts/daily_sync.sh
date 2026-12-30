#!/bin/zsh
# Daily sync: fetch every board, have Haiku read new postings, publish the site data,
# and write a report to data/sync/YYYY-MM-DD.md. Meant for launchd or cron (see README.md);
# safe to run by hand. Settings come from ~/.config/aijobs/env:
#   export ANTHROPIC_API_KEY=...   # without it, postings are not read and the site uses keyword labels
#   export AIJOBS_PUSH=1           # commit and push docs/data/jobs.json when it changes
#
#   scripts/daily_sync.sh            # normal run
#   scripts/daily_sync.sh --force    # run even on low battery or if today already ran

set -u
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:$HOME/.local/bin:$HOME/.cargo/bin"
REPO="${0:A:h:h}"
cd "$REPO" || exit 1

DAY=$(date +%Y-%m-%d)
SYNC_DIR="$REPO/data/sync"
LOG="$SYNC_DIR/$DAY.log"
REPORT="$SYNC_DIR/$DAY.md"
LOCK="$SYNC_DIR/.lock"
FORCE=0
[[ "${1:-}" == "--force" ]] && FORCE=1
mkdir -p "$SYNC_DIR"

notify() {
  [[ -x /usr/bin/osascript ]] || return 0
  /usr/bin/osascript -e "display notification \"$1\" with title \"aijobs sync\"" >/dev/null 2>&1
}
log() { print -r -- "[$(date +%H:%M:%S)] $*" >> "$LOG"; }

# One run at a time; a lock older than 8 hours is from a crashed run.
if ! mkdir "$LOCK" 2>/dev/null; then
  if [[ -n $(find "$LOCK" -maxdepth 0 -mmin +480 2>/dev/null) ]]; then
    rmdir "$LOCK" && mkdir "$LOCK" || exit 0
  else
    exit 0
  fi
fi
trap 'rmdir "$LOCK" 2>/dev/null' EXIT

if [[ $FORCE == 0 && -f "$REPORT" ]] && grep -q '^Status: done' "$REPORT"; then
  exit 0  # already synced today
fi

# Skip on low battery; launchd tries again at the next scheduled time.
if [[ $FORCE == 0 ]] && command -v pmset >/dev/null; then
  batt=$(pmset -g batt)
  if print -r -- "$batt" | grep -q "Battery Power"; then
    pct=$(print -r -- "$batt" | grep -o '[0-9]*%' | head -1 | tr -d '%')
    if [[ -n "$pct" && "$pct" -lt 30 ]]; then
      log "skipped: on battery at ${pct}%"
      exit 0
    fi
  fi
fi

[[ -f "$HOME/.config/aijobs/env" ]] && source "$HOME/.config/aijobs/env"

START=$(date -u +%Y-%m-%dT%H:%M:%SZ)
PROBLEMS=()
log "start $START"
[[ -z "${ANTHROPIC_API_KEY:-}" ]] && PROBLEMS+=("no ANTHROPIC_API_KEY; new postings were not read")

# 1. Back up the database; keep the two newest backups.
[[ -f data/jobs.db ]] && cp data/jobs.db "data/jobs.db.bak-$(date +%m%d)"
ls -t data/jobs.db.bak-* 2>/dev/null | tail -n +3 | xargs rm -f

# 2. Fetch, then retry once any board that errored.
uv run aijobs fetch >> "$LOG" 2>&1
errored() {
  sqlite3 data/jobs.db "SELECT company FROM runs r WHERE at >= '$START' AND id = (SELECT max(id) FROM runs WHERE company = r.company) AND status = 'error'"
}
failed=($(errored))
if (( ${#failed} )); then
  log "retrying: ${failed[*]}"
  sleep 60
  uv run aijobs fetch "${failed[@]}" >> "$LOG" 2>&1
  failed=($(errored))
  (( ${#failed} )) && PROBLEMS+=("fetch failed after retry: ${failed[*]}")
fi

# 3. Have Haiku read the new and changed postings (batch API), and wait for the results.
if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
uv run aijobs classify --collect >> "$LOG" 2>&1   # anything left from an earlier run
uv run aijobs classify --batch >> "$LOG" 2>&1 || PROBLEMS+=("classify --batch failed")
for i in {1..72}; do   # up to 6 hours
  waiting=$(sqlite3 data/jobs.db "SELECT count(*) FROM ai_batches WHERE collected_at IS NULL")
  [[ "$waiting" == 0 ]] && break
  sleep 300
  uv run aijobs classify --collect >> "$LOG" 2>&1
done
waiting=$(sqlite3 data/jobs.db "SELECT count(*) FROM ai_batches WHERE collected_at IS NULL")
[[ "$waiting" != 0 ]] && PROBLEMS+=("$waiting batch(es) still running after 6 hours; site uses older readings")
fi

# 4. Export the site data, and publish it if AIJOBS_PUSH=1.
if uv run aijobs site >> "$LOG" 2>&1; then
  if [[ "${AIJOBS_PUSH:-0}" == 1 ]] && ! git diff --quiet HEAD -- docs/data/jobs.json; then
    git commit -q -m "Refresh site data from the $DAY fetch" -- docs/data/jobs.json >> "$LOG" 2>&1 \
      && { git push -q >> "$LOG" 2>&1 || PROBLEMS+=("git push failed (see log)"); } \
      || PROBLEMS+=("git commit failed (see log)")
  fi
else
  PROBLEMS+=("aijobs site failed")
fi

# 5. Report.
uv run python scripts/sync_report.py "$START" "$REPORT" "${PROBLEMS[@]}" >> "$LOG" 2>&1 \
  || PROBLEMS+=("report failed")
log "done"

if (( ${#PROBLEMS} )); then
  notify "Finished with problems: ${PROBLEMS[1]}"
else
  notify "Done. Report in data/sync/$DAY.md"
fi
