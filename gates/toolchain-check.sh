#!/usr/bin/env sh
# toolchain-check.sh -- the uv/bun toolchain rule over this repo, as a ratchet.
#
#   sh gates/toolchain-check.sh          judge the tree; exit 0 clean, 1 red, 3 UNCHECKED
#   sh gates/toolchain-check.sh --seed   write gates/toolchain.baseline from today's findings
#                                        (adoption only: refuses a baseline that already has rows)
#
# WHEN IT APPLIES. In a yard scaffold (.agents/config.yaml) the template declares the rule: bun owns JS wherever a package.json exists,
# uv owns Python wherever a pyproject.toml or requirements*.txt exists, lockfile or not. Elsewhere a lockfile decides: uv.lock (uv),
# bun.lock or bun.lockb (bun); with neither the gate has nothing to judge and passes. Each half applies on its own.
# WHAT IT FLAGS (matcher: gates/toolchain-match.sh) in Dockerfiles, .github/workflows, justfile, Makefile, *.sh and
# package.json: bare pip install, python -m venv, pipx (uv owns Python), npm/yarn/pnpm install|ci|run|pack|publish
# and npx (bun owns JS), and a package-lock.json, yarn.lock or pnpm-lock.yaml beside a bun-owned package.json.
# `uv pip` and `bunx` are allowed.
#
# THE RATCHET is naming-check.sh's. gates/toolchain.baseline holds one finding per line (`rule TAB subject`):
#   NEW    a finding not in the baseline                   -> red: use uv or bun
#   STALE  a baselined finding that no longer occurs       -> red: delete its line
# The baseline only shrinks. A new finding is fixed, never added by hand to the file.
#
# TOOLCHAIN_ROOT=<dir> judges <dir> (its baseline too) while the matcher stays the one beside this script.
set -eu
PKG_HOME=$(cd "$(dirname "$0")/.." && pwd)
[ -z "${TOOLCHAIN_ROOT:-}" ] || [ -d "$TOOLCHAIN_ROOT" ] || { printf 'toolchain-check: TOOLCHAIN_ROOT is not a directory: %s\n' "$TOOLCHAIN_ROOT" >&2; exit 2; }
ROOT=$(cd "${TOOLCHAIN_ROOT:-$PKG_HOME}" && pwd)
MATCH="$PKG_HOME/gates/toolchain-match.sh"
cd "$ROOT"
BASELINE="${TOOLCHAIN_BASELINE:-gates/toolchain.baseline}"
MODE=check
case "${1:-}" in
  "") ;;
  --seed) MODE=seed ;;
  *) printf 'usage: sh gates/toolchain-check.sh [--seed]\n' >&2; exit 2 ;;
esac
unchecked() { printf 'toolchain-check: UNCHECKED, %s\n' "$1" >&2; exit 3; }
[ -f "$MATCH" ] || unchecked "gates/toolchain-match.sh is missing"

T=$(mktemp -d "${TMPDIR:-/tmp}/toolchain-check.XXXXXX")
trap 'rm -rf "$T"' EXIT INT TERM HUP

# The tree as git would commit it (tracked plus untracked-not-ignored); a find when this is not a repository.
if git rev-parse --is-inside-work-tree > /dev/null 2>&1; then
  git ls-files -co --exclude-standard > "$T/all" 2> /dev/null || unchecked "could not list the tree through git"
else
  find . -type f -not -path './.git/*' -not -path '*/node_modules/*' -not -path '*/.venv/*' | sed 's|^\./||' > "$T/all"
fi
LC_ALL=C sort -u "$T/all" -o "$T/all"
# A tracked file deleted in the working tree is still listed by git; judge only what exists.
while IFS= read -r f; do [ -f "$f" ] && printf '%s\n' "$f"; done < "$T/all" > "$T/exist" || :
mv "$T/exist" "$T/all"

# A yard scaffold declares the rule itself ("uv/bun own dependencies"), so inside one (.agents/config.yaml) bun owns
# JS wherever a package.json exists and uv owns Python wherever a pyproject.toml or requirements*.txt exists, lockfile or not.
# Outside a scaffold only a lockfile says who owns the language.
SCAFFOLD=0; [ -f .agents/config.yaml ] && SCAFFOLD=1
UV=0; BUN=0
grep -E -q '(^|/)uv\.lock$' "$T/all" && UV=1
grep -E -q '(^|/)bun\.lockb?$' "$T/all" && BUN=1
if [ "$SCAFFOLD" -eq 1 ]; then
  grep -v -E '^(vendor|node_modules)/|/node_modules/|/vendor/' "$T/all" > "$T/owned" || :
  grep -E -q '(^|/)(pyproject\.toml|requirements[^/]*\.txt)$' "$T/owned" && UV=1
  grep -E -q '(^|/)package\.json$' "$T/owned" && BUN=1
fi
if [ "$UV" -eq 0 ] && [ "$BUN" -eq 0 ]; then
  printf 'toolchain-check: not applicable (no uv.lock, bun.lock/bun.lockb, or, in a scaffold, pyproject.toml/requirements*.txt/package.json)\n'
  exit 0
fi

# The files that run commands.
grep -E '(^|/)(Dockerfile(\..*)?|[^/]*\.dockerfile|[Jj]ustfile|[Mm]akefile|GNUmakefile|[^/]*\.sh|package\.json)$|^\.github/(workflows/[^/]*\.ya?ml|actions/.*/action\.ya?ml)$' "$T/all" |
  grep -v -E '^(vendor|node_modules)/|/node_modules/|(^|/)gates/toolchain-(check|match)\.sh$' > "$T/files" || :

: > "$T/raw"
set --
[ "$UV" -eq 0 ] || set -- "$@" --uv
[ "$BUN" -eq 0 ] || set -- "$@" --bun
while IFS= read -r f; do
  sh "$MATCH" "$@" "$f" >> "$T/raw" || [ $? -eq 1 ] || unchecked "the matcher failed on $f"
done < "$T/files"
awk -F'\t' 'NF >= 4 { print $1 "\t" $2 ": " $4 }' "$T/raw" > "$T/now"

if [ "$BUN" -eq 1 ]; then
  grep -E '(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml)$' "$T/all" | grep -v -E '^(vendor|node_modules)/|/node_modules/|/vendor/' | while IFS= read -r lock; do
    d=$(dirname "$lock")
    if [ -f "$d/package.json" ] && { [ "$SCAFFOLD" -eq 1 ] || [ -f "$d/bun.lock" ] || [ -f "$d/bun.lockb" ]; }; then
      printf 'toolchain.foreign-lockfile\t%s: beside a bun-owned package.json\n' "$lock"
    fi
  done >> "$T/now" || :
fi
LC_ALL=C sort -u "$T/now" -o "$T/now"

if [ "$MODE" = seed ]; then
  if [ -f "$BASELINE" ] && grep -q -v -e '^#' -e '^[[:space:]]*$' "$BASELINE"; then
    printf 'toolchain-check: %s already has rows; --seed is for adoption and will not overwrite them\n' "$BASELINE" >&2
    exit 2
  fi
  mkdir -p "$(dirname "$BASELINE")"
  {
    printf '# toolchain baseline: findings the tree carried when the toolchain gate was adopted. rule TAB subject.\n'
    printf '# This file only SHRINKS: a line whose finding no longer occurs turns the gate red until it is\n'
    printf '# deleted; a new finding is fixed, never added here. Seed it once with: sh gates/toolchain-check.sh --seed\n'
    cat "$T/now"
  } > "$BASELINE"
  printf 'toolchain-check: seeded %s with %s finding(s)\n' "$BASELINE" "$(wc -l < "$T/now" | tr -d ' ')" >&2
  exit 0
fi

[ -f "$BASELINE" ] || {
  printf 'toolchain-check: RED, no baseline at %s. An empty file is a valid baseline; a missing one is not (seed: sh gates/toolchain-check.sh --seed).\n' "$BASELINE" >&2
  exit 1
}
grep -v -e '^#' -e '^[[:space:]]*$' "$BASELINE" | LC_ALL=C sort -u > "$T/base" || :

LC_ALL=C comm -23 "$T/now" "$T/base" > "$T/new"
LC_ALL=C comm -13 "$T/now" "$T/base" > "$T/stale"
nn=$(wc -l < "$T/new" | tr -d ' ')
ns=$(wc -l < "$T/stale" | tr -d ' ')
nb=$(wc -l < "$T/base" | tr -d ' ')
nnow=$(wc -l < "$T/now" | tr -d ' ')

[ "$nn" -eq 0 ] || { printf 'NEW (use uv for Python, bun for JS; do not baseline it):\n'; sed 's/^/  /' "$T/new"; }
[ "$ns" -eq 0 ] || { printf 'STALE (fixed; delete these lines from %s):\n' "$BASELINE"; sed 's/^/  /' "$T/stale"; }
printf 'toolchain-check: %s finding(s) now, %s baselined, %s new, %s stale\n' "$nnow" "$nb" "$nn" "$ns"
[ "$nn" -eq 0 ] && [ "$ns" -eq 0 ]
