#!/usr/bin/env bash
# Configure or check GitHub repository governance for the scaffolded workflow.
#
# Usage: setup-github.sh [branch] [--protect]
#   Applies the repo merge policy, branch protection and the owner-binding
#   repository ruleset to the default branch, by default (ADR-031): require CI
#   green, one approving review, resolved threads; block force-push and
#   deletion; no admin bypass. Idempotent: both are update-or-replace.
#   The posture is read from .agents/config.yaml — hard unless an explicit
#   `--enforcement advisory` was recorded (`enforcement: advisory` AND
#   `is_enforcement_lowered: true`), which keeps classic protection with the admin
#   escape and no ruleset.
#   It never LOWERS live protection: the live branch protection and ruleset are
#   read first, a stricter live approval count is kept, and an advisory config
#   that would drop enforce_admins, approvals or an existing ruleset is refused
#   (exit 3) — the config comes from whichever checkout runs this, so a branch
#   could otherwise lower the live repo's protection.
#   Exit 1 when any protection layer was not applied, or the live state could
#   not be read, naming GitHub's error.
#   [branch]          defaults to the repo's default branch. Under hard
#                     enforcement it must BE the default branch (exit 2
#                     otherwise): the ruleset binds ~DEFAULT_BRANCH, so protecting
#                     another branch would split the two layers.
#   --protect         accepted for compatibility; protection is the default now.
#   --allow-lowering  with a recorded advisory posture only: lower live
#                     protection deliberately (the ruleset is left in place,
#                     never deleted).
#
# Requires: gh and admin permission on the repository.

case "${1-}" in
-h | --help) # the header above is the help; nothing else runs (#992)
  sed -n '2,/^[^#]/s/^# \{0,1\}//p' "$0"
  exit 0
  ;;
esac
set -euo pipefail

# This script hard-requires the GitHub CLI (PI-362).
command -v gh >/dev/null 2>&1 || {
  echo "error: GitHub CLI (gh) not found — install: https://cli.github.com" >&2
  exit 1
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
# shellcheck source=/dev/null
. "$SCRIPT_DIR/gh-host.sh"

BRANCH=""
ALLOW_LOWERING=0
for arg in "$@"; do
  case "$arg" in
  --protect) ;; # the default now (ADR-031); accepted so old callers keep working
  --allow-lowering) ALLOW_LOWERING=1 ;;
  --*)
    echo "Unknown option: $arg" >&2
    exit 1
    ;;
  *) BRANCH="$arg" ;;
  esac
done

ENFORCEMENT="$(gh_enforcement)"
HOST="$(gh_host)"
if ! gh auth status -h "$HOST" >/dev/null 2>&1; then
  echo "ERROR: gh is not authenticated for $HOST. Run: gh auth login --hostname $HOST" >&2
  exit 1
fi

REPO=$(gh repo view --json nameWithOwner -q .nameWithOwner)
OWNER=${REPO%/*}
NAME=${REPO#*/}
WEB_BASE="https://$HOST"

# A protection layer that was not applied is a failure, not a warning: the run
# ends non-zero and names GitHub's own error (stderr of the failing call).
GH_ERR=$(mktemp "${TMPDIR:-/tmp}/setup-github.XXXXXX")
PROTECTION=$(mktemp "${TMPDIR:-/tmp}/setup-github.XXXXXX")
RULESET=$(mktemp "${TMPDIR:-/tmp}/setup-github.XXXXXX")
trap 'rm -f "$GH_ERR" "$PROTECTION" "$RULESET"' EXIT
FAILED_LAYERS=""
gh_error() { tr '\n' ' ' <"$GH_ERR"; }
layer_failed() {
  echo "ERROR: $1 was not applied: $(gh_error)" >&2
  FAILED_LAYERS="$FAILED_LAYERS $2"
}
# GitHub's own wording when the plan has no rulesets (HTTP 403), and only that:
# any other failure is named as itself, never as a plan limit.
is_plan_limit() {
  grep -qE "Upgrade to GitHub [A-Za-z ]+ (or make this repository public )?to enable this feature" "$GH_ERR"
}

# The ruleset binds ~DEFAULT_BRANCH; branch protection goes to $BRANCH. Under
# hard enforcement they must be the same branch, or the posture is split.
if ! DEFAULT_BRANCH=$(gh repo view --json defaultBranchRef -q .defaultBranchRef.name 2>"$GH_ERR") ||
  [ -z "$DEFAULT_BRANCH" ]; then
  echo "ERROR: cannot read the repository's default branch: $(gh_error)" >&2
  exit 1
fi
BRANCH="${BRANCH:-$DEFAULT_BRANCH}"
if [ "$ENFORCEMENT" = "hard" ] && [ "$BRANCH" != "$DEFAULT_BRANCH" ]; then
  echo "ERROR: hard enforcement protects the default branch ($DEFAULT_BRANCH) with branch" >&2
  echo "  protection and the owner-binding ruleset together; '$BRANCH' would get one layer" >&2
  echo "  and not the other. Run without a branch argument. Nothing was changed." >&2
  exit 2
fi

echo "Configuring GitHub governance for $REPO ($BRANCH)"

# Protection no longer waits for --protect (ADR-031). A lower posture comes
# only from the recorded config, never from a flag left off.
echo "Enforcement: $ENFORCEMENT (.agents/config.yaml)"
if [ "$ENFORCEMENT" = "advisory" ]; then
  echo "NOTE: enforcement is advisory because it was lowered explicitly (is_enforcement_lowered); a posture check reports it."
fi

# --- read the live state first: this script never lowers it -----------------
LIVE_ADMINS=false
LIVE_APPROVALS=0
if LIVE=$(gh api "repos/$OWNER/$NAME/branches/$BRANCH/protection" \
  --jq '[.enforce_admins.enabled, (.required_pull_request_reviews.required_approving_review_count // 0)] | @tsv' 2>"$GH_ERR"); then
  LIVE_ADMINS=$(printf '%s\n' "$LIVE" | cut -f1)
  LIVE_APPROVALS=$(printf '%s\n' "$LIVE" | cut -f2)
elif ! grep -q "HTTP 404" "$GH_ERR"; then
  # Unreadable (403, 5xx, network): we cannot prove a write would not lower it.
  echo "ERROR: cannot read live branch protection for $BRANCH: $(tr '\n' ' ' <"$GH_ERR")" >&2
  exit 1
fi
case "$LIVE_APPROVALS" in '' | *[!0-9]*) LIVE_APPROVALS=0 ;; esac

# The live ruleset, read before any write. A plan without rulesets is a known
# state (reported below); any other failure stops the run, because a write we
# cannot compare with the live value could lower it.
RULESETS_AVAILABLE=1
RULESET_ID=""
LIVE_RULESET_APPROVALS=0
if IDS=$(gh api "repos/$OWNER/$NAME/rulesets" \
  --jq '.[]? | select(.name == "project-init-baseline") | .id' 2>"$GH_ERR"); then
  RULESET_ID=$(printf '%s\n' "$IDS" | head -1)
elif is_plan_limit; then
  RULESETS_AVAILABLE=0
  PLAN_LIMIT_MSG=$(gh_error)
else
  echo "ERROR: cannot read the live repository rulesets: $(gh_error)" >&2
  exit 1
fi
if [ -n "$RULESET_ID" ]; then
  if ! LIVE_RULESET_APPROVALS=$(gh api "repos/$OWNER/$NAME/rulesets/$RULESET_ID" \
    --jq '[.rules[]? | select(.type == "pull_request") | .parameters.required_approving_review_count] | max // 0' 2>"$GH_ERR"); then
    echo "ERROR: cannot read the live ruleset $RULESET_ID: $(gh_error)" >&2
    exit 1
  fi
  case "$LIVE_RULESET_APPROVALS" in '' | *[!0-9]*) LIVE_RULESET_APPROVALS=0 ;; esac
fi

if [ "$ENFORCEMENT" = "advisory" ] && [ "$ALLOW_LOWERING" != 1 ]; then
  if [ "$LIVE_ADMINS" = "true" ] || [ "$LIVE_APPROVALS" -gt 0 ] || [ -n "$RULESET_ID" ]; then
    echo "ERROR: refusing to lower live protection on $BRANCH (enforce_admins=$LIVE_ADMINS," >&2
    echo "  approvals=$LIVE_APPROVALS, baseline ruleset=${RULESET_ID:-none}): this checkout's" >&2
    echo "  .agents/config.yaml records advisory enforcement. Nothing was changed." >&2
    echo "  Re-run with --allow-lowering to lower it deliberately (ADR-031)." >&2
    exit 3
  fi
fi
if [ "$ALLOW_LOWERING" = 1 ] && [ "$ENFORCEMENT" = "hard" ]; then
  echo "NOTE: --allow-lowering ignored — enforcement is hard (no recorded is_enforcement_lowered)."
fi

# Repo merge policy: squash-only + delete-branch-on-merge. Squash keeps history
# linear (one commit per PR) and reuses the PR title (ADR-006); deleting the head
# branch on merge keeps the branch list clean.
if gh api "repos/$OWNER/$NAME" -X PATCH \
  -F allow_squash_merge=true -F allow_merge_commit=false \
  -F allow_rebase_merge=false -F delete_branch_on_merge=true >/dev/null 2>"$GH_ERR"; then
  echo "Repo merge policy: squash-only + delete-branch-on-merge"
else
  layer_failed "the repo merge policy" merge-policy
fi

# Contexts must match the bare check-run names GitHub reports — NOT
# "<workflow> / <job name>" (PI #555). Two traps avoided here:
#   1. CI's lint job is a matrix, so its check-runs are "Lint and test (3.11)"…
#      not "Lint and test"; requiring the un-expanded/prefixed name never matches
#      and leaves the branch permanently `blocked`. Instead require the single
#      "CI gate" job (ci.yml), which `needs:` the whole matrix + secret scan —
#      robust to matrix changes and language-agnostic.
#   2. review/decision is a derived status only posted on review events and is
#      unsatisfiable for a solo owner (you can't approve your own PR), so it is
#      NOT required here — it stays the advisory signal watch-pr.sh treats it as.
#
# ADR-031: hard enforcement requires one approving review and binds admins,
# whatever the profile. GitHub refuses self-approval, so a repo with one human
# needs a second identity to approve — e.g. the PR is authored by an agent's
# App identity and the human approves it. PI-715's zero-approval default
# survives only under an explicitly recorded advisory posture, where the admin
# escape is the point. required_conversation_resolution stays on either way.
# A stricter live approval count is kept, never lowered to the baseline's 1.
if [ "$ENFORCEMENT" = "hard" ]; then
  REQUIRED_APPROVALS=$((LIVE_APPROVALS > 1 ? LIVE_APPROVALS : 1))
  ENFORCE_ADMINS=true
else
  REQUIRED_APPROVALS=0
  ENFORCE_ADMINS=false
fi
cat >"$PROTECTION" <<JSON
{
  "required_status_checks": {
    "strict": true,
    "contexts": [
      "CI gate",
      "Check PR title, branch, and linked issue"
    ]
  },
  "enforce_admins": $ENFORCE_ADMINS,
  "required_pull_request_reviews": {
    "required_approving_review_count": $REQUIRED_APPROVALS,
    "dismiss_stale_reviews": true,
    "require_code_owner_reviews": false,
    "require_last_push_approval": false
  },
  "restrictions": null,
  "required_conversation_resolution": true,
  "allow_force_pushes": false,
  "allow_deletions": false
}
JSON

if gh api "repos/$OWNER/$NAME/branches/$BRANCH/protection" -X PUT --input "$PROTECTION" >/dev/null 2>"$GH_ERR"; then
  echo "Branch protection applied to $BRANCH"
else
  layer_failed "branch protection on $BRANCH" branch-protection
fi

# Repository ruleset (#251, ADR-031): the hard enforcement layer, for every
# profile. A ruleset with an empty bypass_actors binds *everyone*
# (owners/admins included), so it cannot be admin-bypassed. Forks do NOT
# inherit branch/tag rulesets, so it is applied directly to this repo.
# Only GitHub saying the plan lacks rulesets is reported as that; any other
# failure of the live read stopped the run above, named as itself.
if [ "$ENFORCEMENT" != "hard" ]; then
  if [ -n "$RULESET_ID" ]; then
    echo "Enforcement is advisory (--allow-lowering) — existing ruleset $RULESET_ID left in place, not deleted."
  else
    echo "Enforcement is advisory (recorded explicitly) — no owner-binding ruleset."
  fi
elif [ "$RULESETS_AVAILABLE" = 1 ]; then
  # Keep a stricter approval count an owner set on the live ruleset.
  RULESET_APPROVALS=$((LIVE_RULESET_APPROVALS > 1 ? LIVE_RULESET_APPROVALS : 1))
  cat >"$RULESET" <<RULESET_JSON
{
  "name": "project-init-baseline",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "rules": [
    { "type": "non_fast_forward" },
    { "type": "deletion" },
    { "type": "pull_request", "parameters": {
        "required_approving_review_count": $RULESET_APPROVALS,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": false,
        "require_last_push_approval": false,
        "required_review_thread_resolution": true } },
    { "type": "required_status_checks", "parameters": {
        "strict_required_status_checks_policy": true,
        "required_status_checks": [
          { "context": "CI gate" },
          { "context": "Check PR title, branch, and linked issue" } ] } }
  ],
  "bypass_actors": []
}
RULESET_JSON
  # Update-or-create, not create-only. A POST that fails because the ruleset
  # already exists left a STALE ruleset in place forever: its required checks kept
  # blocking every PR, and re-running this script — the remedy every diagnostic
  # points at — changed nothing (PI-825). Idempotence is the whole point of a
  # setup script you are told to re-run.
  if [ -n "$RULESET_ID" ]; then
    if gh api "repos/$OWNER/$NAME/rulesets/$RULESET_ID" -X PUT --input "$RULESET" >/dev/null 2>"$GH_ERR"; then
      echo "Repository ruleset 'project-init-baseline' updated (id $RULESET_ID) — required checks re-synced"
    else
      layer_failed "the repository ruleset update (id $RULESET_ID)" ruleset
    fi
  elif gh api "repos/$OWNER/$NAME/rulesets" -X POST --input "$RULESET" >/dev/null 2>"$GH_ERR"; then
    echo "Repository ruleset 'project-init-baseline' applied (binds everyone — empty bypass)"
  else
    layer_failed "the repository ruleset" ruleset
  fi
else
  echo "ERROR: this repository's plan has no rulesets, so the owner-binding layer is missing: $PLAN_LIMIT_MSG" >&2
  FAILED_LAYERS="$FAILED_LAYERS ruleset"
fi

if gh api "repos/$OWNER/$NAME/code-review-settings" -X PUT -f copilot_code_review_enabled=true >/dev/null 2>&1; then
  echo "Copilot code review enabled"
else
  echo "WARNING: Enable Copilot code review manually if your plan supports it:" >&2
  echo "  $WEB_BASE/$OWNER/$NAME/settings/code_review" >&2
fi

# --- GitHub Project board field provisioning ---
# Creates the single-select metadata fields used by board-automation.yml.
# Requires a token with 'project' scope (set PROJECT_TOKEN env var, or ensure
# gh auth token has project scope). Skips fields that already exist.
echo ""
echo "Provisioning GitHub Project board fields..."

# GitHub reserves the field name "Type" (its built-in issue-type field), so a
# new board's type field is "Work type"; must match TYPE_FIELD in
# board-automation.yml (test-guarded, #1034). A board that already has a custom
# "Type" single-select (created before the reservation) keeps using it.
TYPE_FIELD="Work type"
LEGACY_TYPE_FIELD="Type"

# The board's type vocabulary as name:COLOR — the one list the create mutation,
# the existing-field option sync and the manual-setup hint all read. It must
# match the TYPE_LABEL selector in board-automation.yml (test-guarded, #1016).
TYPE_OPTIONS="feature:BLUE bug:RED chore:GRAY documentation:PURPLE test:YELLOW spike:ORANGE tech-debt:PINK"
option_names() {
  local o out=""
  for o in $1; do out="${out:+$out, }${o%%:*}"; done
  printf '%s' "$out"
}

# Single source of truth for the board number (PI #556): the PROJECT_NUMBER env
# var overrides; otherwise read github_project_number from .agents/config.yaml
# (shared with board-automation.yml / create-issue.sh); default 1. Account-scoped
# numbering means a real board is rarely #1, so all three consumers must agree or
# board state silently splits across projects.
if [ -z "${PROJECT_NUMBER:-}" ]; then
  PROJECT_NUMBER=$(grep -E '^[[:space:]]*github_project_number:' "$SCRIPT_DIR/../config.yaml" 2>/dev/null |
    head -n1 | sed 's/#.*$//' | grep -oE '[0-9]+' | head -n1 || true)
fi
if [ -z "$PROJECT_NUMBER" ]; then
  echo "NOTE: no github_project_number in .agents/config.yaml and PROJECT_NUMBER is unset; using board #1." >&2
  PROJECT_NUMBER=1
fi

# Use PROJECT_TOKEN if set, otherwise fall through to default gh auth
if [ -n "${PROJECT_TOKEN:-}" ]; then
  export GH_TOKEN="$PROJECT_TOKEN"
fi

# Query the project board with gh's built-in gojq (-q) instead of an external
# jq, so the script has no jq dependency (PI-362). Two short round-trips on a
# one-time admin script is negligible.
#
# One owner kind per request: a query naming both user() and organization()
# always carries a NOT_FOUND error for one of them, and on any GraphQL error gh
# exits 1 and prints the raw body, ignoring -q (#1016). __OWNER__ is filled in
# with user, then organization; only a successful request's output is kept.
owner_graphql() {
  local query="$1" kind out
  shift
  for kind in user organization; do
    if out=$(gh api graphql -f query="${query//__OWNER__/$kind}" "$@" 2>/dev/null); then
      printf '%s\n' "$out"
      return 0
    fi
  done
  return 1
}

PROJECT_QUERY='
  query($owner: String!, $number: Int!) {
    __OWNER__(login: $owner) {
      projectV2(number: $number) {
        id
        fields(first: 50) { nodes { ... on ProjectV2SingleSelectField { name } } }
      }
    }
  }'

PROJECT_ID=$(owner_graphql "$PROJECT_QUERY" \
  -f owner="$OWNER" -F number="$PROJECT_NUMBER" \
  -q '(.data.user.projectV2 // .data.organization.projectV2 // {}).id // empty' || true)

if [ -z "$PROJECT_ID" ]; then
  echo "WARNING: Project #$PROJECT_NUMBER not found for $REPO." >&2
  echo "  Ensure PROJECT_TOKEN has 'project' scope, or create these fields manually:" >&2
  echo "  • Priority     — options: high, medium, low" >&2
  echo "  • Size         — options: XS, S, M, L, XL" >&2
  echo "  • Agent ready  — options: Yes, No" >&2
  echo "  • Confidence   — options: high, medium, low, unknown" >&2
  echo "  • $TYPE_FIELD    — options: $(option_names "$TYPE_OPTIONS")" >&2
  echo "  Settings: $WEB_BASE/users/$OWNER/projects/$PROJECT_NUMBER/settings/fields" >&2
else
  EXISTING_FIELDS=$(owner_graphql "$PROJECT_QUERY" \
    -f owner="$OWNER" -F number="$PROJECT_NUMBER" \
    -q '((.data.user.projectV2 // .data.organization.projectV2).fields.nodes // [])[] | .name // empty' || true)

  FIELD_QUERY='
    query($owner: String!, $number: Int!, $name: String!) {
      __OWNER__(login: $owner) { projectV2(number: $number) { field(name: $name) {
        ... on ProjectV2SingleSelectField { id options { id name color description } } } } }
    }'
  # One line, no double quotes: it is embedded verbatim in a JSON request body.
  UPDATE_OPTIONS_MUTATION='mutation($fieldId: ID!, $opts: [ProjectV2SingleSelectFieldOptionInput!]) { updateProjectV2Field(input: { fieldId: $fieldId, singleSelectOptions: $opts }) { projectV2Field { ... on ProjectV2SingleSelectField { options { id } } } } }'
  # Emits: field id / missing names / existing ids / full option list as JSON.
  # __WANT__ is replaced with the spec's options (script constants, not input).
  # shellcheck disable=SC2016 # jq program, not shell expansion
  OPTIONS_PLAN_JQ='((.data.user.projectV2 // .data.organization.projectV2 // {}).field // {}) as $f
    | [($f.options // [])[] | {id, name, color, description}] as $have
    | [[__WANT__][] | .name as $n | select(any($have[]; .name == $n) | not)] as $miss
    | "\($f.id // "")\n\([$miss[].name] | join(" "))\n\([$have[].id] | join(" "))\n\($have + $miss | tojson)"'

  # Add the spec's options that an EXISTING single-select field lacks (#1016).
  # updateProjectV2Field's singleSelectOptions overwrites the whole list, and an
  # option keeps its identity (and every item's value) only when its id is sent
  # back — GitHub GraphQL reference, ProjectV2SingleSelectFieldOptionInput.id.
  # So every existing option is re-sent with its id, and the result is checked.
  # Board options absent from the spec are kept, deliberately: never removed.
  ensure_single_select_options() {
    local field_name="$1" spec="$2" want="" o plan field_id missing old_ids opts
    for o in $spec; do
      want="${want:+$want,}{\"name\":\"${o%%:*}\",\"color\":\"${o#*:}\",\"description\":\"\"}"
    done
    plan=$(owner_graphql "$FIELD_QUERY" -f owner="$OWNER" \
      -F number="$PROJECT_NUMBER" -f name="$field_name" \
      -q "${OPTIONS_PLAN_JQ/__WANT__/$want}" || true)
    field_id=$(printf '%s\n' "$plan" | sed -n 1p)
    missing=$(printf '%s\n' "$plan" | sed -n 2p)
    old_ids=$(printf '%s\n' "$plan" | sed -n 3p)
    opts=$(printf '%s\n' "$plan" | sed -n 4p)
    if ! printf '%s' "$field_id" | grep -Eq '^[A-Za-z0-9_-]+$' || [ -z "$opts" ]; then
      echo "  WARNING: could not read the options of '$field_name' — add any missing ones manually:" >&2
      echo "    expected: $(option_names "$spec")" >&2
      echo "    $WEB_BASE/users/$OWNER/projects/$PROJECT_NUMBER/settings/fields" >&2
      return 0
    fi
    if [ -z "$missing" ]; then
      echo "  '$field_name' already has every option"
      return 0
    fi
    local body after id lost=""
    body=$(mktemp "${TMPDIR:-/tmp}/setup-github.XXXXXX")
    printf '{"query":"%s","variables":{"fieldId":"%s","opts":%s}}' \
      "$UPDATE_OPTIONS_MUTATION" "$field_id" "$opts" >"$body"
    if ! after=$(gh api graphql --input "$body" \
      -q '[.data.updateProjectV2Field.projectV2Field.options[]?.id] | join(" ")' 2>&1); then
      rm -f "$body"
      echo "  WARNING: could not add options to '$field_name' ($missing) — add them manually:" >&2
      [ -n "$after" ] && echo "    reason: $after" >&2
      echo "    $WEB_BASE/users/$OWNER/projects/$PROJECT_NUMBER/settings/fields" >&2
      return 0
    fi
    rm -f "$body"
    for id in $old_ids; do
      case " $after " in *" $id "*) ;; *) lost="$lost $id" ;; esac
    done
    if [ -n "$lost" ]; then
      echo "  WARNING: '$field_name' option ids changed after the update:$lost" >&2
      echo "    items that used them may have lost their $field_name value — check the board." >&2
    else
      echo "  Added to '$field_name': $missing"
    fi
  }

  ensure_single_select_field() {
    local field_name="$1"
    local mutation="$2"
    local spec="${3:-}"
    if printf '%s\n' "$EXISTING_FIELDS" | grep -Fxq "$field_name"; then
      if [ -n "$spec" ]; then
        ensure_single_select_options "$field_name" "$spec"
      else
        echo "  '$field_name' already exists — skipping"
      fi
      return 0
    fi
    # Capture stderr instead of discarding it (PI #556 minor): a swallowed
    # `2>/dev/null` made a transient/first-call failure look permanent and printed
    # a bare WARNING even when the mutation actually succeeds on retry, misleading
    # the user into manual creation. Surface the real GraphQL error so the cause
    # (scope, rate-limit, transient) is visible.
    local err
    if err=$(gh api graphql -f query="$mutation" -f projectId="$PROJECT_ID" 2>&1 >/dev/null); then
      echo "  Created '$field_name'"
    else
      # Repo: $REPO  Project: #$PROJECT_NUMBER
      echo "  WARNING: could not create '$field_name' for $REPO — add it manually:" >&2
      [ -n "$err" ] && echo "    reason: $err" >&2
      echo "    $WEB_BASE/users/$OWNER/projects/$PROJECT_NUMBER/settings/fields" >&2
    fi
  }

  ensure_single_select_field "Priority" '
    mutation($projectId: ID!) {
      createProjectV2Field(input: {
        projectId: $projectId
        dataType: SINGLE_SELECT
        name: "Priority"
        singleSelectOptions: [
          { name: "high",   color: RED,    description: "" }
          { name: "medium", color: YELLOW, description: "" }
          { name: "low",    color: GRAY,   description: "" }
        ]
      }) { projectV2Field { ... on ProjectV2SingleSelectField { id } } }
    }'

  ensure_single_select_field "Size" '
    mutation($projectId: ID!) {
      createProjectV2Field(input: {
        projectId: $projectId
        dataType: SINGLE_SELECT
        name: "Size"
        singleSelectOptions: [
          { name: "XS", color: BLUE,   description: "" }
          { name: "S",  color: GREEN,  description: "" }
          { name: "M",  color: YELLOW, description: "" }
          { name: "L",  color: ORANGE, description: "" }
          { name: "XL", color: RED,    description: "" }
        ]
      }) { projectV2Field { ... on ProjectV2SingleSelectField { id } } }
    }'

  ensure_single_select_field "Agent ready" '
    mutation($projectId: ID!) {
      createProjectV2Field(input: {
        projectId: $projectId
        dataType: SINGLE_SELECT
        name: "Agent ready"
        singleSelectOptions: [
          { name: "Yes", color: GREEN, description: "" }
          { name: "No",  color: GRAY,  description: "" }
        ]
      }) { projectV2Field { ... on ProjectV2SingleSelectField { id } } }
    }'

  ensure_single_select_field "Confidence" '
    mutation($projectId: ID!) {
      createProjectV2Field(input: {
        projectId: $projectId
        dataType: SINGLE_SELECT
        name: "Confidence"
        singleSelectOptions: [
          { name: "high",    color: GREEN,  description: "" }
          { name: "medium",  color: YELLOW, description: "" }
          { name: "low",     color: ORANGE, description: "" }
          { name: "unknown", color: GRAY,   description: "" }
        ]
      }) { projectV2Field { ... on ProjectV2SingleSelectField { id } } }
    }'

  TYPE_OPTIONS_GRAPHQL=""
  for o in $TYPE_OPTIONS; do
    TYPE_OPTIONS_GRAPHQL="$TYPE_OPTIONS_GRAPHQL
          { name: \"${o%%:*}\", color: ${o#*:}, description: \"\" }"
  done
  if printf '%s\n' "$EXISTING_FIELDS" | grep -Fxq "$LEGACY_TYPE_FIELD" &&
    ! printf '%s\n' "$EXISTING_FIELDS" | grep -Fxq "$TYPE_FIELD"; then
    echo "  Using the board's existing '$LEGACY_TYPE_FIELD' field as its type field"
    TYPE_FIELD="$LEGACY_TYPE_FIELD"
  fi
  ensure_single_select_field "$TYPE_FIELD" "
    mutation(\$projectId: ID!) {
      createProjectV2Field(input: {
        projectId: \$projectId
        dataType: SINGLE_SELECT
        name: \"$TYPE_FIELD\"
        singleSelectOptions: [$TYPE_OPTIONS_GRAPHQL
        ]
      }) { projectV2Field { ... on ProjectV2SingleSelectField { id } } }
    }" "$TYPE_OPTIONS"
fi

if [ -n "$FAILED_LAYERS" ]; then
  echo "ERROR: protection not fully applied (enforcement: $ENFORCEMENT) — failed:$FAILED_LAYERS. Fix the error above and re-run." >&2
  exit 1
fi
