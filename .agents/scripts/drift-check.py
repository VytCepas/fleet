#!/usr/bin/env python3
"""drift-check.py -- red when a file the template ships was edited or deleted in this project.

Run it as ``sh gates/drift-check.sh``. An edit made here helps one project, and the next upgrade
meets it as a conflict; made in the template, it reaches every project.

JUDGED: the shared machinery (``_JUDGED`` below), against ``.agents/.upgrade-base.json``, the text
the recorded template version delivered. NOT JUDGED: what a project is meant to fill in, such as
AGENTS.md, docs, the justfile, tool configs, ci.yml and deploy*.yml; and vendor/naming/, which
gates/doc-check.sh compares with its own manifest.

EXCEPTIONS are rows in ``.agents/config.yaml``, above the scaffold record, one line each:

    drift:
      accepted:
        gates/example.sh: {sha256: <64 hex>, reason: "why this project differs"}
        .agents/rules/go.md: {deleted: true, reason: "no Go here"}

A row holds for one exact content. It is red once its file changes again or needs no row.
A deleted file counts only while the scaffold record lists it: `project-init remove` and a
template that retires a file take it off that list, so an edited leftover is settled by deleting it.

AFTER A CONFLICT resolved by hand, the recorded text is still the old one, and --restore would
bring it back: run `project-init upgrade --adopt-base PATH`, which records the new one. What then
still differs is this project's own edit and needs a row.

LIMIT: the gate runs from the tree it judges. A change that also edits the recorded text, this
script, gates/drift-check.sh or .agents/hooks/python-resolve.sh can pass; CODEOWNERS and review
hold that line.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import sys
from pathlib import Path

BASE = ".agents/.upgrade-base.json"
CONFIG = ".agents/config.yaml"
_RECORD_MARKER = "# --- scaffold record"

_JUDGED = (
    "gates/*.sh",
    ".agents/agents/*",
    ".agents/hooks/*",
    ".agents/rules/*",
    ".agents/scripts/*",
    ".agents/skills/*",
    ".agents/observability/*.py",
    ".agents/project-init.md",
    ".junie/skills/*",
    "*/hooks.json",
    ".github/hooks/*",
    ".github/workflows/*",
)
_NOT_JUDGED = ("*README.md", ".github/workflows/ci.yml", ".github/workflows/deploy*.yml")

_ROW = re.compile(r"""^(?:"([^"]+)"|'([^']+)'|([^\s#"'][^:]*)):(.*)$""")
_VALUE = re.compile(
    r"""^\{\s*(?:sha256:\s*["']?([0-9a-fA-F]{64})["']?|deleted:\s*(true))\s*,"""
    r"""\s*reason:\s*("(?:[^"\\]|\\.)*")\s*\}(?:\s+\#.*)?$"""
)
_NO_REASON = ("", "todo", "tbd", "why")
# .gitattributes checks these out with LF everywhere; any other text may be CRLF on Windows.
_ALWAYS_LF = ("*.sh", ".github/hooks/*")


class UnreadableError(Exception):
    """The record this gate compares with cannot be used, so nothing can be called clean."""


def is_judged(path: str) -> bool:
    """Whether *path* is shared machinery (``*`` also crosses ``/``)."""
    return any(fnmatch.fnmatchcase(path, p) for p in _JUDGED) and not any(
        fnmatch.fnmatchcase(path, p) for p in _NOT_JUDGED
    )


def digest(path: str, data: bytes) -> str:
    """SHA-256 of *data*, read with LF line ends unless *path* must have them on disk."""
    if not any(fnmatch.fnmatchcase(path, p) for p in _ALWAYS_LF):
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def say(text: str) -> None:
    """Print one line; a control character in a path or a row shows as its escape."""
    print("".join(c if c.isprintable() else ascii(c)[1:-1] for c in text))


def read_base() -> dict[str, str]:
    """The judged part of the recorded template text."""
    try:
        raw = json.loads(Path(BASE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UnreadableError(f"{BASE} cannot be read ({type(exc).__name__})") from exc
    if not isinstance(raw, dict) or not all(isinstance(v, str) for v in raw.values()):
        raise UnreadableError(f"{BASE} is not a map of path to text")
    for path in raw:
        parts = path.replace("\\", "/").split("/")
        if ":" in parts[0] or not {"", ".", ".."}.isdisjoint(parts):
            raise UnreadableError(f"{BASE} names {path}, not a plain path inside the project")
    base = {path: text for path, text in raw.items() if is_judged(path)}
    if not base:
        raise UnreadableError(f"{BASE} records no shared file")
    return base


def read_config() -> tuple[str, str]:
    """The project's own part of the config, and the scaffold record below it."""
    try:
        text = Path(CONFIG).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        raise UnreadableError(f"{CONFIG} cannot be read ({type(exc).__name__})") from exc
    own, _, record = text.partition(_RECORD_MARKER)
    return own, record


def read_shipped(record: str) -> set[str]:
    """The paths the scaffold record lists as delivered."""
    line = re.search(r"^  manifest: (\{.*\})$", record, re.MULTILINE)
    try:
        return set(json.loads(line[1])) if line else set()
    except ValueError as exc:
        raise UnreadableError(f"the manifest in {CONFIG} is not JSON") from exc


def read_accepted(own: str, record: str, red: list[str]) -> dict[str, str]:
    """``{path: sha256 or "deleted"}`` from the config; each unusable row is added to *red*."""
    if re.search(r"^drift:", record, re.MULTILINE):
        red.append(f"{CONFIG}: drift: is below the scaffold record, where an upgrade drops it")
    if len(re.findall(r"^drift:", own, re.MULTILINE)) > 1:
        red.append(f"{CONFIG}: more than one drift: block")
    accepted: dict[str, str] = {}
    in_drift = in_rows = False
    for number, line in enumerate(own.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            in_drift, in_rows = line.startswith("drift:"), False
        elif in_drift and not in_rows and re.match(r"^\s+accepted:", line):
            in_rows = True
            if line.split("#")[0].split(":", 1)[1].strip() not in ("", "{}"):
                red.append(f"{CONFIG}:{number}: write each accepted file on its own line")
        elif in_rows:
            _read_row(line, number, accepted, red)
    return accepted


def _read_row(line: str, number: int, accepted: dict[str, str], red: list[str]) -> None:
    row = _ROW.match(line.strip())
    value = _VALUE.match(row[4].strip()) if row else None
    if row is None or value is None:
        red.append(
            f"{CONFIG}:{number}: not an exception row; write "
            'PATH: {sha256: <64 hex>, reason: "..."} or PATH: {deleted: true, reason: "..."}'
        )
        return
    path = row[1] or row[2] or row[3].rstrip()
    if path in accepted:
        red.append(f"{CONFIG}:{number}: a second row for {path}")
    if re.sub(r"[\W_]", "", value[3]).lower() in _NO_REASON:
        red.append(f"{CONFIG}:{number}: {path} has no reason")
    accepted[path] = value[1].lower() if value[1] else "deleted"


def current(path: str) -> str:
    """The state of *path* in the tree, in the terms an exception row uses."""
    try:
        return digest(path, Path(path).read_bytes())
    except FileNotFoundError:
        return "deleted"
    except OSError as exc:
        return f"unreadable ({type(exc).__name__})"


def find_drift(
    base: dict[str, str], shipped: set[str], accepted: dict[str, str]
) -> tuple[dict[str, str], list[str]]:
    """``({path: state} with no valid row, the findings to print)``."""
    drifted: dict[str, str] = {}
    red: list[str] = []
    for path, text in sorted(base.items()):
        state = current(path)
        row = accepted.get(path)
        if state == digest(path, text.encode()) or (state == "deleted" and path not in shipped):
            if row is not None:
                red.append(f"{path}: needs no exception any more; delete its row in {CONFIG}")
        elif state != row:
            drifted[path] = state
            what = state if state.startswith(("deleted", "unreadable")) else "edited"
            again = " again since its row was written" if row is not None else ""
            red.append(
                f"{path}: {what} here{again}; it differs from the text the template delivered"
            )
    red += [
        f"{path}: has a row in {CONFIG}, but is not a file this gate judges"
        for path in sorted(set(accepted) - set(base))
    ]
    return drifted, red


def print_rows(drifted: dict[str, str]) -> int:
    """Print the rows *drifted* needs, for a person to add with a reason each."""
    print("drift:\n  accepted:")
    code = 0
    for path, state in drifted.items():
        if state.startswith("unreadable"):
            say(f"    # {path}: {state}, so it has no row")
            code = 1
            continue
        key = "deleted: true" if state == "deleted" else f"sha256: {state}"
        say(f'    {path}: {{{key}, reason: ""}}')
    return code


def restore(base: dict[str, str], paths: list[str]) -> int:
    """Write the recorded template text back to each of *paths*, or refuse before writing any."""
    root = Path(os.path.realpath("."))
    refused = [path for path in paths if path not in base]
    # A symlink on the way would send the write to another file, perhaps outside the project.
    refused += [p for p in paths if p in base and os.path.realpath(root / p) != str(root / p)]
    if refused:
        say(f"[check:drift] cannot restore: {', '.join(refused)}")
        return 1
    code = 0
    for path in paths:
        target = Path(path)
        is_new = not target.exists()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(base[path].encode())
            if is_new and base[path].startswith("#!"):
                target.chmod(0o755)
        except OSError as exc:
            say(f"[check:drift] RED {path}: not restored ({type(exc).__name__})")
            code = 1
        else:
            say(f"[check:drift] restored {path}")
    return code


def main(argv: list[str]) -> int:
    """Run one mode and return its exit code."""
    if argv[:1] in (["-h"], ["--help"]):
        print("usage: sh gates/drift-check.sh [--rows | --restore PATH...]\n")
        print(__doc__)
        return 0
    if argv and argv[0] != "--rows" and (argv[0] != "--restore" or len(argv) == 1):
        print("usage: sh gates/drift-check.sh [--rows | --restore PATH...]", file=sys.stderr)
        return 2
    red: list[str] = []
    try:
        base = read_base()
        if argv[:1] == ["--restore"]:
            return restore(base, argv[1:])
        own, record = read_config()
        shipped = read_shipped(record)
        if not shipped:
            raise UnreadableError(f"{CONFIG} has no scaffold record")
        accepted = read_accepted(own, record, red)
    except UnreadableError as exc:
        say(f"[check:drift] RED {exc}; `project-init upgrade --apply` writes it")
        return 1
    drifted, findings = find_drift(base, shipped, accepted)
    if argv:
        return print_rows(drifted)
    red += findings
    for finding in red:
        say(f"[check:drift] RED {finding}")
    if drifted:
        print(
            "[check:drift] fix: change it in the template and upgrade, or put it back with\n"
            "  sh gates/drift-check.sh --restore PATH\n"
            "  After an upgrade conflict resolved by hand, record the new template text instead:\n"
            "  project-init upgrade --adopt-base PATH\n"
            f"  To keep a difference, add its row (--rows prints it) to {CONFIG} with a reason."
        )
    if red:
        return 1
    print(f"[check:drift] ok: {len(base)} shared files, {len(accepted)} accepted")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
