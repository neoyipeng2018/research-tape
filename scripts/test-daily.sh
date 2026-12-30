#!/usr/bin/env bash
# Self-check for the revamped daily workflow, config-check workflow, and candidate pruning.
set -u
cd "$(dirname "$0")/.."
W=.github/workflows/daily.yml
C=.github/workflows/config-check.yml
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
fails=0

ok()  { echo "ok   $1"; }
bad() { echo "FAIL $1: $2"; fails=$((fails+1)); }
has() { grep -qF -- "$2" "$W" && ok "$1" || bad "$1" "daily.yml lacks '$2'"; }
at()  { grep -n -- "$2" "$W" | head -1 | cut -d: -f1 | grep . || echo 0; }
before() {
  [ "$(at "$1" "$2")" -lt "$(at "$1" "$3")" ] && ok "$1" || bad "$1" "'$2' does not precede '$3'"
}

# --- workflow frame -----------------------------------------------------------
has "runs on a schedule"          'cron: "0 22 * * *"'
has "dispatch is the retry"       "workflow_dispatch:"
has "one run at a time"           "group: research-tape-daily"
has "45-minute job timeout"       "timeout-minutes: 45"
has "auth probe has timeout"      "timeout -k 10 120"
has "judge step is bounded"       "timeout-minutes: 35"
has "judge chain ends on Haiku"   'JUDGES: "nvidia/nemotron-3.5-super-vl:free haiku"'
has "same judge runs claim"       'JUDGE="$j" ./scripts/claim.py'
has "same judge runs update-best" 'JUDGE="$j" ./scripts/update-best.py'
has "rolls back best/ on fail"    'git checkout -- best/'
has "commits best/ and tape/"     'git add -A tape best candidates index.html feed.xml'
has "opens digest issue"          '--label digest'

for s in validate-config.py fetch.py dedup.py triage.py claim.py update-best.py prune-candidates.sh render.py digest-issue.py lane.py; do
  has "step: $s" "scripts/$s"
done

# --- ordering guarantees ------------------------------------------------------
before "config validated before fetch" "validate-config.py" "fetch.py"
before "all lanes down before dedup"   "every configured source lane returned nothing" "dedup.py"
before "triage before claim"           "triage.py" "claim.py"
before "claim before update-best"      "claim.py" "update-best.py"
before "prune before commit"           "prune-candidates.sh" "git add"
before "render before commit"          "render.py" "git add"
before "digest issue after push"       "git push" "digest-issue.py"
before "lane check is last"            "digest-issue.py" "lane.py"

# --- retired monthly taste loop is gone ---------------------------------------
for retired in .github/workflows/monthly-taste.yml .github/workflows/taste-ledger.yml .github/workflows/taste-check.yml taste.md; do
  [ ! -e "$retired" ] && ok "retired removed: $retired" || bad "retired exists" "$retired still exists"
done
[ -f "$C" ] && ok "config-check workflow exists" || bad "config-check" "missing $C"

# --- seeded best/ files are valid JSON ----------------------------------------
for f in best/auto-research-investments.json best/judgmental-forecasting.json best/fundamental-investment-harness.json best/knowledge-graphs.json; do
  jq -e '.topic_id and (.items | length >= 1)' "$f" >/dev/null 2>&1 &&
    ok "seeded best valid: $f" || bad "seeded best" "$f invalid"
done

# --- prune window -------------------------------------------------------------
mkdir -p "$TMP/candidates"
day() { python3 -c "import datetime,sys;print(datetime.date.today()-datetime.timedelta(int(sys.argv[1])))" "$1"; }
for n in 0 1 29 30 31 400; do : > "$TMP/candidates/$(day $n).json"; done
: > "$TMP/candidates/not-a-date.json"
scripts/prune-candidates.sh "$TMP/candidates" >/dev/null || bad "prune runs" "exited non-zero"
kept=$(ls "$TMP/candidates" | wc -l | tr -d ' ')
[ "$kept" -eq 5 ] && ok "prune keeps the last 30 days" || bad "prune window" "kept $kept, expected 5"

[ "$fails" -eq 0 ] && echo "all daily workflow checks passed" || echo "$fails check(s) failed"
exit $((fails > 0))
