#!/usr/bin/env sh
# drift-check.sh -- a file the template ships is edited in the template, not here (yard#1185).
#
#   sh gates/drift-check.sh                  exit 0 clean, 1 red, 2 wrong usage, 3 UNCHECKED
#   sh gates/drift-check.sh --rows           print the exception rows today's red files need
#   sh gates/drift-check.sh --restore PATH   put back the text the template delivered
#
# The judged paths and the exception format are in .agents/scripts/drift-check.py.
set -eu
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
if [ ! -f .agents/scripts/drift-check.py ]; then
  printf '[check:drift] RED .agents/scripts/drift-check.py is missing, so nothing was judged\n'
  exit 1
fi
# -I: a file beside the script cannot stand in for a standard module such as json.
rc=0
if [ -f .agents/hooks/python-resolve.sh ] && command -v bash >/dev/null 2>&1; then
  bash .agents/hooks/python-resolve.sh -I .agents/scripts/drift-check.py "$@" || rc=$?
else
  python3 -I .agents/scripts/drift-check.py "$@" || rc=$?
fi
if [ "$rc" -eq 127 ]; then
  printf '[check:drift] UNCHECKED: no Python 3 found\n' >&2
  rc=3
fi
exit "$rc"
