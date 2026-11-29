"""Which languages are in a project's tree, and how sure the answer is.

Several verdicts rest on an ABSENCE (no node in the tree, so ``node.*`` rows are
N/A; no language at all, so nothing to wire in CI). An absence is only evidence
if the search could see everywhere. So the scan returns, beside the languages
found, every reason it could not: a directory it could not read, a search cut
short, a marker found only under a fixture-like directory it did not count. A
verdict that would otherwise PASS or be N/A on an absence turns UNKNOWN when any
such note exists.

In a git repository the whole tree is listed with ``git ls-files`` (tracked and
untracked-but-not-ignored files, any depth). Elsewhere a bounded directory walk
stands in, and says when it stopped short.
"""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

_log = logging.getLogger(__name__)

#: The language a marker file proves is in the tree.
MARKERS: dict[str, tuple[str, ...]] = {
    "node": ("package.json", "tsconfig.json"),
    "python": ("pyproject.toml", "setup.py", "setup.cfg"),
    "go": ("go.mod",),
    "rust": ("Cargo.toml",),
}
#: Directories that hold other people's or generated code: markers there are never the project's own.
_NEVER = frozenset(
    {
        "node_modules",
        "vendor",
        "third_party",
        "dist",
        "build",
        "venv",
        "env",
        "site-packages",
        "__pycache__",
    }
)
#: Directories that usually hold fixtures, but might hold a real project: a marker there is a stated doubt.
_DOUBT = frozenset({"fixtures", "testdata", "tests", "test", "examples", "docs", "templates"})
_WALK_DEPTH = 3
_GIT_TIMEOUT = 20.0


@dataclass(frozen=True)
class TreeScan:
    """What the scan found.

    Attributes:
        languages: Language -> sorted marker paths (relative) that count.
        gaps: Why the answer may be incomplete; empty when the scan saw everything.
    """

    languages: dict[str, list[str]] = field(default_factory=dict)
    gaps: tuple[str, ...] = ()


def _marker_language(name: str) -> str:
    """The language whose marker file is ``name``, or ``""``."""
    return next((lang for lang, names in MARKERS.items() if name in names), "")


def _git_files(root: Path) -> tuple[list[str], str] | None:
    """``(paths, stderr note)`` from ``git ls-files``, or ``None`` when ``root`` is not a git work tree."""
    try:
        proc = subprocess.run(  # noqa: S603 — argv list, no shell
            [  # noqa: S607 — git on PATH
                "git",
                "--no-optional-locks",
                "-C",
                str(root),
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
            check=False,
        )
        top = subprocess.run(  # noqa: S603 — argv list, no shell
            ["git", "--no-optional-locks", "-C", str(root), "rev-parse", "--show-toplevel"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _log.debug("git ls-files failed in %s: %r", root, exc)
        return None
    # A project that is a subfolder of a bigger repository is judged by its own tree only: ls-files is relative to it.
    if proc.returncode != 0 or top.returncode != 0:
        return None
    note = proc.stderr.strip().splitlines()[0] if proc.stderr.strip() else ""
    return [p for p in proc.stdout.split("\0") if p], note


def _walk_files(root: Path) -> tuple[list[str], list[str]]:
    """``(paths, gaps)`` from a bounded directory walk; unreadable and cut directories are named."""
    paths: list[str] = []
    gaps: list[str] = []

    def unreadable(exc: OSError) -> None:
        gaps.append(f"cannot read directory {exc.filename}: {exc.strerror}")

    cut = False
    for here, dirs, files in os.walk(root, onerror=unreadable):
        rel = Path(here).relative_to(root)
        dirs[:] = sorted(
            d
            for d in dirs
            if not d.startswith(".")
            and d not in _NEVER
            and not (Path(here) / d / ".git").exists()
            and not (Path(here) / d / ".agents" / "config.yaml").exists()
        )
        if len(rel.parts) >= _WALK_DEPTH:
            cut = cut or bool(dirs)
            dirs[:] = []
        paths.extend(str(rel / f) for f in files)
    if cut:
        gaps.append(f"not a git work tree: directories deeper than {_WALK_DEPTH} were not searched")
    return paths, gaps


def _own_project_below(root: Path, parts: tuple[str, ...]) -> bool:
    """Whether a file sits inside a nested governed project (it is judged as its own project)."""
    return any(
        (root.joinpath(*parts[:i]) / ".agents" / "config.yaml").exists()
        for i in range(1, len(parts) + 1)
    )


def scan_tree(root: Path) -> TreeScan:
    """Find the languages in ``root`` and every reason that answer may be incomplete; never raises."""
    listed = _git_files(root)
    if listed is None:
        paths, gaps = _walk_files(root)
    else:
        paths, note = listed
        gaps = [f"git could not list part of the tree: {note}"] if note else []
    found: dict[str, list[str]] = {}
    doubtful: dict[str, list[str]] = {}
    for rel in paths:
        parts = PurePosixPath(rel).parts
        lang = _marker_language(parts[-1])
        if not lang or any(p in _NEVER or p.startswith(".") for p in parts[:-1]):
            continue
        if _own_project_below(root, parts[:-1]):
            continue
        bucket = doubtful if any(p in _DOUBT for p in parts[:-1]) else found
        bucket.setdefault(lang, []).append(rel)
    unsure = [
        f"{lang} marker only under a fixture-like folder: {paths_[0]}"
        for lang, paths_ in sorted(doubtful.items())
        if lang not in found
    ]
    return TreeScan(
        languages={lang: sorted(hits) for lang, hits in found.items()},
        gaps=(*gaps, *unsure),
    )


def detect_languages(root: Path) -> dict[str, list[str]]:
    """Language -> sorted marker paths (relative) for every language present in the tree."""
    return scan_tree(root).languages
