#!/usr/bin/env sh
# config-check.sh -- the toolchain rules that are plain facts about a config file.
#
#   sh gates/config-check.sh     exit 0 clean, 1 red (one line per finding)
#
#   mise     mise.toml owns toolchain VERSIONS only: no table but [tools] (no tasks, no env).
#   age      the 7-day release-age hold is still there: [tool.uv] exclude-newer in
#            pyproject.toml, [install] minimumReleaseAge in bunfig.toml, minimumReleaseAge in
#            renovate.json. A value shorter than 7 days is red too.
#   js       TypeScript only: no "allowJs": true in a tsconfig*.json, and no tracked .js/.jsx
#            product file in a repo that has a tsconfig. Tooling configs (*.config.*, dot-rc
#            files) and anything under vendor/, dist/, node_modules/ are not product code. An
#            accepted legacy file is a path in gates/js.baseline, which only shrinks
#            (gates/baseline-growth.sh holds that line).
#
# Each rule applies only to a file the repo has: no bunfig.toml, no bun rule.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
bad=0
red() {
  printf '[check:config] RED %s\n' "$1"
  bad=1
}

# a repo's tracked files; outside git, fall back to find
list_files() {
  if git rev-parse --git-dir >/dev/null 2>&1; then
    git ls-files --cached --others --exclude-standard
  else
    find . -type f -not -path './.git/*' -not -path '*/node_modules/*' | sed 's|^\./||'
  fi
}
files=$(list_files)

# --- mise: versions only
for f in mise.toml .mise.toml; do
  [ -f "$f" ] || continue
  grep -nE '^[[:space:]]*\[' "$f" | grep -vE '^[0-9]+:[[:space:]]*\[tools\][[:space:]]*(#.*)?$' |
    while IFS= read -r line; do
      printf '[check:config] RED %s:%s: mise owns versions only (only [tools]; no tasks, no env)\n' "$f" "$line"
    done | grep . && bad=1
done

# --- release-age hold
# days_ok <value>: "7 days", "1 week", "168 hours" are fine at >= 7 days; anything else (a
# timestamp) is accepted because its age cannot be read from a literal.
days_ok() {
  printf '%s' "$1" | awk '{
    n = $1 + 0; u = $2
    if (u ~ /^(second|minute)/) bad = 1
    else if (u ~ /^hour/) bad = (n < 168)
    else if (u ~ /^day/) bad = (n < 7)
    else if (u ~ /^week/) bad = (n < 1)
    else bad = 0
    exit bad
  }'
}
if [ -f pyproject.toml ] && grep -qE '^[[:space:]]*\[tool\.uv\][[:space:]]*(#.*)?$' pyproject.toml; then
  v=$(sed -n "s/^[[:space:]]*exclude-newer[[:space:]]*=[[:space:]]*[\"']\\([^\"']*\\)[\"'].*/\\1/p" pyproject.toml | head -n 1)
  if [ -z "$v" ]; then
    red "pyproject.toml: [tool.uv] has no exclude-newer (the 7-day release-age hold)"
  else days_ok "$v" || red "pyproject.toml: exclude-newer = \"$v\" is shorter than 7 days"; fi
fi
if [ -f bunfig.toml ]; then
  v=$(sed -n 's/^[[:space:]]*minimumReleaseAge[[:space:]]*=[[:space:]]*\([0-9][0-9]*\).*/\1/p' bunfig.toml | head -n 1)
  if [ -z "$v" ]; then
    red "bunfig.toml: no minimumReleaseAge (the 7-day release-age hold)"
  elif [ "$v" -lt 604800 ]; then red "bunfig.toml: minimumReleaseAge = $v is shorter than 7 days (604800 s)"; fi
fi
if [ -f renovate.json ]; then
  v=$(sed -n 's/.*"minimumReleaseAge"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' renovate.json | head -n 1)
  if [ -z "$v" ]; then
    red "renovate.json: no minimumReleaseAge (the 7-day release-age hold)"
  else days_ok "$v" || red "renovate.json: minimumReleaseAge \"$v\" is shorter than 7 days"; fi
fi

# --- TypeScript only
ts_configs=$(printf '%s\n' "$files" | grep -E '(^|/)tsconfig[^/]*\.json$' || true)
if [ -n "$ts_configs" ]; then
  printf '%s\n' "$ts_configs" | while IFS= read -r f; do
    [ -f "$f" ] || continue
    if grep -Eq '"allowJs"[[:space:]]*:[[:space:]]*true' "$f"; then
      printf '[check:config] RED %s: allowJs is on (TypeScript only: plain JS escapes tsc and the type-aware lint)\n' "$f"
    fi
  done | grep . && bad=1
  js=$(printf '%s\n' "$files" | grep -E '\.(js|jsx)$' |
    grep -vE '(^|/)(vendor|dist|node_modules|\.agents)/' |
    grep -vE '(\.config\.[cm]?js$|(^|/)\.[A-Za-z0-9_-]+rc\.[cm]?js$)' || true)
  if [ -n "$js" ]; then
    if [ -f gates/js.baseline ]; then
      js=$(printf '%s\n' "$js" | grep -vxFf gates/js.baseline || true)
    fi
    if [ -n "$js" ]; then
      printf '%s\n' "$js" | while IFS= read -r f; do
        printf '[check:config] RED %s: plain JavaScript product file (write .ts; a tooling config is *.config.js)\n' "$f"
      done
      bad=1
    fi
  fi
fi

[ "$bad" -eq 0 ] && printf '[check:config] ok\n'
exit "$bad"
