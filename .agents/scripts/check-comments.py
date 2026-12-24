#!/usr/bin/env python3
"""Flag long comment blocks added in this change.

    check-comments.py [--base REF] [--max-lines N]

Policy: a comment is one to three lines of *why* (a constraint, a surprise, a
ticket), never a restatement of the code and never a justification for a
workaround. Docstrings are not forced; write one where a caller needs it.
This reads the diff against REF (default: the merge-base with the pull request's
base, else the default branch; with ``CI`` set a missing base is fetched once) and fails when it adds a run of more than N consecutive
comment lines (default 3, or ``max_block_lines`` in ``.agents/comments.toml``).
A block that must be long carries ``comment-ok: <why>`` on one of its lines.
Doc comments are not comments here (Rust ``///``, a Go block on a declaration),
and the files the scaffold owns (``.agents/`` and the like) are not judged.

Exit codes: 0 clean (or nothing to compare, outside CI), 1 a finding or, with
``CI`` set, no base to compare with, 2 usage. Stdlib only.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

# By suffix, the marker that opens a comment. An unknown suffix is not judged.
_MARKERS = {marker: re.compile(rf"^\s*({marker})(?!!)\s?(.*)$") for marker in ("#", "//", "--")}
_LANGUAGES = {
    "#": ".py .sh .bash .zsh .rb .pl .r .ps1 .tf .mk .cmake .ex .exs .nix .awk .jq",
    "//": ".rs .go .js .jsx .mjs .cjs .ts .tsx .c .h .cc .cpp .hpp .java .kt .swift .cs "
    ".scala .dart .php .scss .proto",
    "--": ".sql .lua .hs .elm",
}
_BY_SUFFIX = {suffix: marker for marker, names in _LANGUAGES.items() for suffix in names.split()}
_GO_DECL = re.compile(r"^(?:func|type|package|var|const)\b")
_SCAFFOLD_OWNED = (".agents/", ".claude/", ".github/hooks/", "gates/", "vendor/")


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["git", *args],  # noqa: S607 — git on PATH
        capture_output=True,
        text=True,
        check=False,
    )


def _base(explicit: str | None) -> str | None:
    if explicit:
        return explicit
    refs = ["origin/main", "origin/main", "origin/master"]
    if os.environ.get("GITHUB_BASE_REF"):
        refs.insert(0, f"origin/{os.environ['GITHUB_BASE_REF']}")
    for ref in refs:
        mb = _git("merge-base", "HEAD", ref)
        if mb.returncode == 0:
            return mb.stdout.strip()
    return None


def _fetch_base() -> None:
    """One try for a shallow CI checkout: a repo may keep its old depth-1 workflow."""
    argv = ["git", "fetch", "--no-tags"]
    if _git("rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        argv.append("--unshallow")
    argv += ["origin", "+refs/heads/*:refs/remotes/origin/*"]
    try:
        subprocess.run(  # noqa: S603 — argument list, no shell
            argv,
            capture_output=True,
            check=False,
            timeout=120,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except subprocess.TimeoutExpired:
        print("check-comments: fetching the base timed out", file=sys.stderr)


def _untracked_as_diff() -> str:
    """Untracked files read as all-added, so a new file is judged like a changed one."""
    names = _git("-c", "core.quotepath=off", "ls-files", "--others", "--exclude-standard")
    out = []
    for name in names.stdout.splitlines():
        try:
            body = Path(name).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        out.append(f"+++ b/{name}\n@@ -0,0 +1,{len(body)} @@")
        out.extend(f"+{ln}" for ln in body)
    return "\n".join(out) + "\n" if out else ""


def _suffix(path: str) -> str:
    """The language suffix: a template's trailing ``.tmpl`` does not count."""
    return Path(path.removesuffix(".tmpl")).suffix


def _marker(path: str) -> str | None:
    """The comment marker of *path*, or None when it is not judged."""
    if path.startswith(_SCAFFOLD_OWNED):
        return None
    if _suffix(path):
        return _BY_SUFFIX.get(_suffix(path))
    try:
        with Path(path).open("rb") as handle:
            return "#" if handle.read(2) == b"#!" else None
    except OSError:
        return None


def _python_comment_lines(path: str) -> set[int] | None:
    """The lines of *path* holding only a comment; None when it does not tokenize."""
    try:
        with Path(path).open("rb") as handle:
            return {
                token.start[0]
                for token in tokenize.tokenize(handle.readline)
                if token.type == tokenize.COMMENT and not token.line[: token.start[1]].strip()
            }
    except (OSError, SyntaxError, UnicodeDecodeError, tokenize.TokenError):
        return None


def _is_go_doc(path: str, line: int, length: int) -> bool:
    """True when the block at *line* sits directly on a top-level Go declaration."""
    if _suffix(path) != ".go":
        return False
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    after = line - 1 + length
    return after < len(lines) and bool(_GO_DECL.match(lines[after]))


def added_blocks(diff: str) -> list[tuple[str, int, list[str]]]:
    """Runs of consecutive added comment lines: (file, first line, texts)."""
    blocks: list[tuple[str, int, list[str]]] = []
    path, line, run = "", 0, None
    marker: str | None = None
    real: set[int] | None = None
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else ""
            marker = _marker(path) if path else None
            real = _python_comment_lines(path) if marker and _suffix(path) == ".py" else None
            continue
        if raw.startswith("@@"):
            m = re.search(r"\+(\d+)", raw)
            line = int(m.group(1)) if m else 0
            run = None
            continue
        if raw.startswith("+") and marker:
            m = _MARKERS[marker].match(raw[1:])
            if real is not None and line not in real:
                m = None
            doc = _suffix(path) == ".rs" and raw[1:].lstrip().startswith("///")
            if m and not doc and not (line == 1 and raw[1:].startswith("#!")):
                if run is None:
                    run = (path, line, [])
                    blocks.append(run)
                run[2].append(m.group(2))
            else:
                run = None
            line += 1
        elif raw.startswith(" "):
            run = None
            line += 1
        else:
            run = None
    return blocks


def main(argv: list[str] | None = None) -> int:
    """Run the check; return its exit code."""
    import tomllib  # lazy: its import-sort section depends on the ruff target version

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base")
    parser.add_argument("--max-lines", type=int)
    args = parser.parse_args(argv)
    limit = args.max_lines
    cfg = Path(".agents/comments.toml")
    if limit is None:
        limit = 3
        if cfg.exists():
            limit = int(tomllib.loads(cfg.read_text()).get("max_block_lines", 3))
    base = _base(args.base)
    if base is None and os.environ.get("CI"):
        _fetch_base()
        base = _base(args.base)
    if base is not None and base.startswith("-"):
        parser.error("--base must be a ref, not an option")
    if base is None:
        why = "check-comments: no base branch to compare with; nothing checked"
        remotes = _git("remote")
        here = Path.cwd()
        no_repo = not any((d / ".git").exists() for d in (here, *here.parents))
        no_remote = remotes.returncode == 0 and "origin" not in remotes.stdout.split()
        # No repo, or one never pushed, has no base at all. A repo git cannot read stays red.
        if not os.environ.get("CI") or no_repo or no_remote:
            print(why, file=sys.stderr)
            return 0
        print(f"{why}, so nothing was judged. Check out with fetch-depth: 0.", file=sys.stderr)
        return 1
    if _git("rev-parse", "--verify", "--quiet", base + "^{commit}").returncode != 0:
        parser.error(f"unknown base ref: {base}")
    diff = _git("-c", "core.quotepath=off", "diff", "-U0", "--no-color", base)
    if diff.returncode != 0:
        parser.error(f"git diff failed: {diff.stderr.strip()}")
    diff_text = diff.stdout + _untracked_as_diff()
    head = _git("rev-parse", "HEAD").stdout
    if not diff_text and head == _git("rev-parse", base + "^{commit}").stdout:
        print("check-comments: HEAD is the base; nothing compared", file=sys.stderr)
    found = [
        f"{path}:{line}: {len(texts)} added comment lines (max {limit}). Keep one to three "
        f"lines of why, or add `comment-ok: <why>` to the block."
        for path, line, texts in added_blocks(diff_text)
        if len(texts) > limit
        and not any("comment-ok:" in t for t in texts)
        and not _is_go_doc(path, line, len(texts))
    ]
    for finding in found:
        print(finding)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
