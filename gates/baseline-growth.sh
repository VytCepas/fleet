#!/usr/bin/env sh
# baseline-growth.sh -- a baseline may shrink, never grow.
#
#   sh gates/baseline-growth.sh     exit 0 ok / UNCHECKED, 1 a baseline grew
#
# Every gates/**/*.baseline file holds accepted findings so a gate fails only on NEW ones. That
# only protects anything while the file stays honest: a finding "fixed" by adding it to the
# baseline would turn every ratchet green. This gate compares each baseline with the base
# branch's copy and fails when a non-comment line is new (or the whole file is new and has
# rows). The fix is to fix the finding. A deliberate, reviewed growth carries its marker in
# the same change: a NEW comment line in that baseline file reading
#
#   # baseline-growth-ok: <why, and the ticket>
#
# A file of counts (`10`, or `3 E501` per key) says so in a comment (yard#1202):
#
#   # baseline-counts: <what is counted>
#
# There a number may fall; a rise or a new key is growth. The line counts only once it is on the
# base branch, so a change cannot turn a list of findings into counts and lower it in one step.
#
# A baseline that is NEW in a change that also adds this gate is a seed (yard#1154): the first
# adoption records today's findings, reported as "seeded", needing no marker. Once the gate is on
# the base, a new baseline with rows is growth like any other. A baseline DELETED with rows is
# approved only by a marker, in a remaining baseline, that names the deleted file's path.
# CODEOWNERS covers gates/, so the marker needs the owner's review. Whether the reason fits
# the growth is the reviewer's call: the gate only prints it.
#
# BASE: $BASELINE_BASE, else origin/main. In CI the base branch ($GITHUB_BASE_REF, or main on
# a push) is fetched; CI with an origin that cannot read it is RED, never a pass. With no base ref at all
# (a repo with no origin remote yet) it prints UNCHECKED and exits 0: CI judges it.
set -eu
CHECK_ID=baseline-growth
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

base="${BASELINE_BASE:-}"
if [ -z "$base" ]; then
  if [ -n "${GITHUB_BASE_REF:-}" ] || [ -n "${CI:-}" ]; then
    git fetch --quiet --no-tags --depth=1 origin "${GITHUB_BASE_REF:-main}" 2>/dev/null || true
    base=FETCH_HEAD
  else
    base=origin/main
  fi
fi
if ! git rev-parse --verify --quiet "$base^{commit}" >/dev/null 2>&1; then
  # RED only where a base can exist: an `origin` remote is configured. A fresh scaffold with no
  # remote (day one, a CI-env test run) has nothing to compare against: UNCHECKED, CI judges it.
  if { [ -n "${GITHUB_BASE_REF:-}" ] || [ -n "${CI:-}" ]; } &&
    { [ -n "${BASELINE_BASE:-}" ] || git remote get-url origin >/dev/null 2>&1; }; then
    printf '[check:%s] RED: cannot read the base branch, so growth cannot be judged.\n' "$CHECK_ID"
    exit 1
  fi
  printf '[check:%s] UNCHECKED: no base ref %s here (CI judges it).\n' "$CHECK_ID" "$base"
  exit 0
fi

tmp=$(mktemp -d "${TMPDIR:-/tmp}/baseline-growth.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
bad=0
# the gate itself absent on the base: this change adopts it, so a new baseline is a seed
git cat-file -e "$base:gates/baseline-growth.sh" 2>/dev/null && adopting=0 || adopting=1

body_of() { grep -v '^[[:space:]]*#' "$1" | grep -v '^[[:space:]]*$' || true; }
notes_of() { grep '^[[:space:]]*#' "$1" || true; }
MARK='^[[:space:]]*#[[:space:]]*baseline-growth-ok:[[:space:]]*[^[:space:]]'

# every baseline the base had, plus every one the tree has now
# (any file whose name has "baseline", except scripts: the gate must not judge itself)
git ls-tree -r --name-only "$base" -- gates 2>/dev/null | grep -E '^gates/.*baseline[^/]*$' | grep -vE '\.(sh|py)$' >"$tmp/names" || true
find gates -type f -name '*baseline*' ! -name '*.sh' ! -name '*.py' 2>/dev/null >>"$tmp/names" || true
sort -u "$tmp/names" -o "$tmp/names"

# new marker lines (against the base copy) in any baseline that still exists
: >"$tmp/anymarker"
while IFS= read -r f; do
  [ -f "$f" ] || continue
  git show "$base:$f" >"$tmp/o" 2>/dev/null || : >"$tmp/o"
  notes_of "$f" >"$tmp/n.notes"
  notes_of "$tmp/o" >"$tmp/o.notes"
  grep -vxFf "$tmp/o.notes" "$tmp/n.notes" | grep -E "$MARK" >>"$tmp/anymarker" || true
done <"$tmp/names"

# rows of base baselines that are gone from the tree: a new baseline beside them is a rename
# (judged against these rows), never a seed
: >"$tmp/gone.body"
while IFS= read -r f; do
  [ -n "$f" ] && [ ! -f "$f" ] || continue
  git show "$base:$f" 2>/dev/null | grep -v '^[[:space:]]*#' | grep -v '^[[:space:]]*$' >>"$tmp/gone.body" || true
done <"$tmp/names"

while IFS= read -r f; do
  [ -n "$f" ] || continue
  if git show "$base:$f" >"$tmp/old" 2>/dev/null; then
    body_of "$tmp/old" >"$tmp/old.body"
  else
    cp "$tmp/gone.body" "$tmp/old.body"
    if [ "$adopting" -eq 1 ] && [ -f "$f" ] && [ ! -s "$tmp/gone.body" ]; then
      printf '[check:%s] %s seeded (%s row(s)) with the change that adds this gate\n' "$CHECK_ID" "$f" "$(body_of "$f" | wc -l | tr -d ' ')"
      continue
    fi
  fi
  if [ -f "$f" ]; then
    body_of "$f" >"$tmp/new.body"
    notes_of "$f" >"$tmp/new.notes"
    [ -f "$tmp/old" ] && notes_of "$tmp/old" >"$tmp/old.notes" || : >"$tmp/old.notes"
    # rows the file now has more often than the base copy did (multiplicity, not membership)
    # in a file its base copy declares as counts, a number is judged by its key instead: no more
    # rows for the key, and no higher total
    grep -qE '^[[:space:]]*#[[:space:]]*baseline-counts:[[:space:]]*[^[:space:]]' "$tmp/old.notes" && counts=1 || counts=0
    awk -v counts="$counts" '
      { count = (counts && $1 ~ /^[0-9]+$/ && length($1) < 16); key = $0; if (count) sub(/^[[:space:]]*[0-9]+[[:space:]]*/, "", key) }
      FILENAME == ARGV[1] { have[$0]++; if (count) { rows[key]++; total[key] += $1 }; next }
      count { left[key]++; sum[key] += $1; if (left[key] > rows[key] || sum[key] > total[key]) print; next }
      { seen[$0]++; if (seen[$0] > have[$0]) print }' \
      "$tmp/old.body" "$tmp/new.body" >"$tmp/grew"
    why="grew ($(wc -l <"$tmp/grew" | tr -d ' ') new row(s))"
    grep -vxFf "$tmp/old.notes" "$tmp/new.notes" | grep -E "$MARK" >"$tmp/marker" || true
  else
    [ -s "$tmp/old.body" ] || continue
    # gone from the tree with rows: renamed out of the glob, moved, or deleted
    printf '%s\n' "(file is gone; it had $(wc -l <"$tmp/old.body" | tr -d ' ') row(s))" >"$tmp/grew"
    why="disappeared"
    # a marker approves the deletion only when it names this exact path as a whole word
    awk -v f="$f" '{ for (i = 1; i <= NF; i++) { w = $i; gsub(/^[(`"'"'"']+|[,.;:)`"'"'"']+$/, "", w); if (w == f) { print; next } } }' \
      "$tmp/anymarker" >"$tmp/marker" || true
  fi
  [ -s "$tmp/grew" ] || continue
  if [ -s "$tmp/marker" ]; then
    printf '[check:%s] %s %s, approved by: %s\n' "$CHECK_ID" "$f" "$why" "$(head -n 1 "$tmp/marker" | cut -c1-120)"
    continue
  fi
  bad=1
  printf '[check:%s] RED: %s %s with no new "# baseline-growth-ok: <why>" comment (a deleted baseline: one naming %s):\n' "$CHECK_ID" "$f" "$why" "$f"
  head -n 10 "$tmp/grew" | cut -c1-120 | sed 's/^/  + /'
done <"$tmp/names"
if [ "$bad" -ne 0 ]; then
  echo "Fix the finding instead (retire a baseline by emptying it). A deliberate change adds '# baseline-growth-ok: <why, ticket>' to a baseline."
  exit 1
fi
printf '[check:%s] ok, no baseline grew\n' "$CHECK_ID"
