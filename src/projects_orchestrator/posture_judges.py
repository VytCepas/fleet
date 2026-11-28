"""The judges behind ``check.posture``: one function per row id of the posture register.

The register (a TSV owned by the scaffolder repo) says WHAT each row requires. A
judge knows HOW to read one repository for it. Where a row's text carries the
thresholds (the ruff rule set, the golangci linters, the tsconfig flags, the
tools CI must invoke) the judge parses them out of the row, so editing the
register moves the bar and no copy of it is kept here. When a row's text no
longer parses, the verdict is UNKNOWN, never a pass.

A judge returns ``(verdict, evidence)``. It never raises: a file it cannot read
or parse is UNKNOWN with the reason.
"""

from __future__ import annotations

import configparser
import json
import logging
import os
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from projects_orchestrator.adapters.rulesets import (
    FAIL,
    PASS,
    UNKNOWN,
    GhRunner,
    RepoFacts,
    judge_rulesets,
)
from projects_orchestrator.drift import hook_health

if TYPE_CHECKING:
    from projects_orchestrator.descriptor import ProjectDescriptor
    from projects_orchestrator.posture import PostureRow

_log = logging.getLogger(__name__)

Verdict = tuple[str, str]

#: The language a marker file proves is in the tree.
_MARKERS: dict[str, tuple[str, ...]] = {
    "node": ("package.json", "tsconfig.json"),
    "python": ("pyproject.toml", "setup.py", "setup.cfg"),
    "go": ("go.mod",),
    "rust": ("Cargo.toml",),
}
_ALIASES = {
    "node": "node",
    "javascript": "node",
    "typescript": "node",
    "js": "node",
    "ts": "node",
    "python": "python",
    "go": "go",
    "golang": "go",
    "rust": "rust",
}
#: Directories whose contents are not the project's own code.
_PRUNE = frozenset(
    {
        "node_modules",
        "vendor",
        "third_party",
        "fixtures",
        "testdata",
        "tests",
        "test",
        "examples",
        "docs",
        "templates",
        "dist",
        "build",
        "venv",
        "env",
        "site-packages",
        "__pycache__",
    }
)
_MAX_DEPTH = 2
_MAX_EXTENDS = 8


@dataclass(frozen=True)
class Context:
    """Everything a judge may read about one project and one row.

    Attributes:
        descriptor: The project under judgement.
        row: The register row being judged (its text carries the thresholds).
        config: The parsed ``config.yaml``, ``None`` when absent or unreadable.
        config_problem: Why ``config`` is ``None``; ``""`` when it is not.
        languages: Language -> marker files proving it is in the tree.
        facts: Origin and GitHub facts for the repository.
        gh: The ``gh`` runner (injectable for tests).
    """

    descriptor: ProjectDescriptor
    row: PostureRow
    config: dict[str, Any] | None
    config_problem: str
    languages: dict[str, list[str]]
    facts: RepoFacts
    gh: GhRunner

    @property
    def root(self) -> Path:
        """The project's root directory."""
        return self.descriptor.path


def normalize_language(name: object) -> str:
    """Map a declared language spelling to node, python, go or rust; ``""`` otherwise."""
    return _ALIASES.get(str(name).strip().lower(), "") if name else ""


def _read(path: Path) -> str:
    """File text, ``""`` when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _log.debug("cannot read %s: %r", path, exc)
        return ""


def _walk(root: Path) -> list[tuple[Path, list[str]]]:
    """Directories of the tree down to ``_MAX_DEPTH``, with their file names; own-project subtrees pruned."""
    found: list[tuple[Path, list[str]]] = []
    for here, dirs, files in os.walk(root):
        depth = len(Path(here).relative_to(root).parts)
        dirs[:] = sorted(
            d
            for d in dirs
            if depth < _MAX_DEPTH
            and not d.startswith(".")
            and d not in _PRUNE
            and not (Path(here) / d / ".agents" / "config.yaml").exists()
        )
        found.append((Path(here), files))
    return found


def detect_languages(root: Path) -> dict[str, list[str]]:
    """Language -> sorted marker paths (relative) for every language present in the tree."""
    present: dict[str, list[str]] = {}
    for here, files in _walk(root):
        for lang, names in _MARKERS.items():
            hits = [str((here / n).relative_to(root)) for n in names if n in files]
            present.setdefault(lang, []).extend(hits)
    return {lang: sorted(hits) for lang, hits in present.items() if hits}


def _dirs_of(ctx: Context, lang: str, *names: str) -> list[Path]:
    """Directories holding ``names`` for ``lang``, the root first."""
    rels = [Path(m) for m in ctx.languages.get(lang, []) if Path(m).name in names]
    return sorted({ctx.root / r.parent for r in rels}, key=lambda p: (len(p.parts), str(p)))


def _worst(verdicts: list[Verdict]) -> Verdict:
    """Combine verdicts: any FAIL, else any UNKNOWN, else PASS; evidence of the worst kind."""
    for kind in (FAIL, UNKNOWN):
        hits = [e for v, e in verdicts if v == kind]
        if hits:
            return kind, "; ".join(hits)
    return PASS, "; ".join(e for _, e in verdicts)


def _no_config(ctx: Context) -> Verdict | None:
    """The verdict for a project whose config cannot be read, or ``None`` when it can."""
    if ctx.config is not None:
        return None
    if ctx.config_problem.startswith("no "):
        return FAIL, ctx.config_problem
    return UNKNOWN, ctx.config_problem


def _section(ctx: Context, *keys: str) -> Any:
    """Walk ``keys`` down the parsed config; ``None`` when any step is missing."""
    node: Any = ctx.config
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


# --- config rows -----------------------------------------------------------------------------------------------


def judge_enforcement(ctx: Context) -> Verdict:
    """``config.enforcement``: project.enforcement is ``hard``."""
    if (early := _no_config(ctx)) is not None:
        return early
    value = _section(ctx, "project", "enforcement")
    if value == "hard":
        return PASS, "project.enforcement is hard"
    return (
        FAIL,
        f"project.enforcement is {value!r}, not 'hard'"
        if value
        else "project.enforcement is not recorded",
    )


def judge_lifecycle(ctx: Context) -> Verdict:
    """``config.lifecycle``: lifecycle_off is empty and lifecycle_tier is not none."""
    if (early := _no_config(ctx)) is not None:
        return early
    off = _section(ctx, "scaffold", "variables", "lifecycle_off")
    tier = _section(ctx, "scaffold", "variables", "lifecycle_tier")
    if off:
        return FAIL, f"scaffold.variables.lifecycle_off is {off!r}"
    if tier in (None, "", "none"):
        what = "not recorded" if tier is None else repr(tier)
        return FAIL, f"scaffold.variables.lifecycle_tier is {what}"
    return PASS, f"lifecycle is on (tier {tier})"


def judge_renovate(ctx: Context) -> Verdict:
    """``config.renovate``: renovate.json or .github/renovate.json exists."""
    for rel in ("renovate.json", ".github/renovate.json"):
        if (ctx.root / rel).is_file():
            return PASS, f"{rel} exists"
    return FAIL, "no renovate.json or .github/renovate.json"


def _declared(ctx: Context) -> set[str]:
    """Languages the config declares, normalized."""
    names: set[str] = set()
    variables = _section(ctx, "scaffold", "variables")
    if isinstance(variables, dict):
        names |= {lang for lang in _MARKERS if variables.get(lang)}
    for value in (_section(ctx, "project", "language"), _section(ctx, "language")):
        if normalize_language(value):
            names.add(normalize_language(value))
    return names


def judge_language(ctx: Context) -> Verdict:
    """``config.language``: every language present in the tree is declared."""
    if ctx.config is None and not ctx.config_problem.startswith("no "):
        return UNKNOWN, ctx.config_problem
    missing = sorted(set(ctx.languages) - _declared(ctx))
    if missing:
        proofs = [f"{lang} ({ctx.languages[lang][0]})" for lang in missing]
        return FAIL, "present in the tree but not declared: " + ", ".join(proofs)
    return PASS, "every language in the tree is declared: " + (
        ", ".join(sorted(ctx.languages)) or "none present"
    )


# --- repository rows -------------------------------------------------------------------------------------------


def judge_ruleset(ctx: Context) -> Verdict:
    """``github.ruleset``: delegated to the rulesets adapter."""
    return judge_rulesets(ctx.facts, ctx.gh)


def judge_codeowners(ctx: Context) -> Verdict:
    """``github.codeowners``: a CODEOWNERS file exists."""
    for rel in (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS"):
        if (ctx.root / rel).is_file():
            return PASS, f"{rel} exists"
    return FAIL, "no .github/CODEOWNERS, CODEOWNERS or docs/CODEOWNERS"


def judge_hooks(ctx: Context) -> Verdict:
    """``hooks.installed``: the fleet's hook_health says ok."""
    health = hook_health(ctx.descriptor)
    if health == "ok":
        return PASS, "all shipped git hooks are installed and current"
    if health == "-":
        return FAIL, "the repo ships no git hooks (.github/hooks is empty or absent)"
    return FAIL, f"git hooks are {health} in the clone"


# --- CI wiring -------------------------------------------------------------------------------------------------

_LINT_TOOLS: dict[str, tuple[tuple[str, str], ...]] = {
    "node": (("eslint", r"\beslint\b"), ("tsc", r"\btsc\b")),
    "python": (("ruff", r"\bruff\b"), ("mypy", r"\bmypy\b")),
    "go": (("golangci-lint", r"golangci-lint"),),
    "rust": (("cargo clippy", r"cargo\s+clippy"),),
}
_WRAPPERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"\bjust\b", ("justfile", "Justfile", ".justfile")),
    (r"\bmake\b", ("Makefile", "makefile", "GNUmakefile")),
    (r"\b(?:npm|pnpm|yarn|bun)\b", ("package.json",)),
)
_REUSABLE = re.compile(r"^\s*uses:\s*\S+/\.github/workflows/", re.MULTILINE)


def _uncommented(text: str) -> str:
    """``text`` without whole-line ``#`` comments (a tool named in a comment is not run)."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _workflow_texts(root: Path) -> list[str]:
    """Uncommented text of every workflow file."""
    folder = root / ".github" / "workflows"
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix in {".yml", ".yaml"})
    except OSError:
        # expected: no .github/workflows folder means no workflow files, which the judge reports
        return []
    return [_uncommented(_read(p)) for p in files]


def _wrapper_texts(root: Path, workflows: str) -> list[tuple[str, str]]:
    """``(name, text)`` of each task runner file a workflow invokes."""
    out: list[tuple[str, str]] = []
    for pattern, names in _WRAPPERS:
        if not re.search(pattern, workflows):
            continue
        out.extend((n, _uncommented(_read(root / n))) for n in names if (root / n).is_file())
    return out


def _wanted_tools(ctx: Context, lang: str) -> list[tuple[str, str]]:
    """The linters of ``lang`` that this row's own text names."""
    return [(n, p) for n, p in _LINT_TOOLS.get(lang, ()) if n in ctx.row.decided_by]


def judge_ci_lint(ctx: Context) -> Verdict:
    """``ci.lint-wired``: workflows invoke each language's linter and type checker, directly or via a runner."""
    langs = sorted(set(ctx.languages) | _declared(ctx))
    if not langs:
        return PASS, "no language in the tree, nothing to wire"
    workflows = "\n".join(_workflow_texts(ctx.root))
    if not workflows.strip():
        return FAIL, "no workflow files under .github/workflows"
    wrappers = _wrapper_texts(ctx.root, workflows)
    missing: list[str] = []
    for lang in langs:
        wanted = _wanted_tools(ctx, lang)
        if not wanted:
            return UNKNOWN, f"the register row names no linter for {lang}"
        for name, pattern in wanted:
            if not (
                re.search(pattern, workflows) or any(re.search(pattern, t) for _, t in wrappers)
            ):
                missing.append(f"{lang}: {name}")
    if missing and _REUSABLE.search(workflows):
        return (
            UNKNOWN,
            "a reusable workflow hides the invocations; not found in this repo: "
            + ", ".join(missing),
        )
    if missing:
        return FAIL, "no workflow (or runner it invokes) runs " + ", ".join(missing)
    return PASS, "workflows run " + ", ".join(
        f"{n}" for lang in langs for n, _ in _wanted_tools(ctx, lang)
    )


# --- node ------------------------------------------------------------------------------------------------------


def _strip_jsonc(text: str) -> str:
    """Remove ``//`` and ``/* */`` comments and trailing commas outside strings."""
    out: list[str] = []
    i, n, in_str = 0, len(text), False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif text.startswith("//", i):
            i = text.find("\n", i) - 1 if "\n" in text[i:] else n
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 1
        else:
            out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _load_tsconfig(path: Path) -> dict[str, Any]:
    """Parse a tsconfig; raises ``ValueError`` or ``OSError`` when it cannot be read."""
    data = json.loads(_strip_jsonc(path.read_text(encoding="utf-8")))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data


def _extends_target(base: Path, spec: str, root: Path) -> Path | None:
    """The file an ``extends`` entry names, inside the project, or ``None``."""
    if spec.startswith((".", "/")):
        candidates = [base / spec, base / f"{spec}.json"]
    else:
        folders = [
            p / "node_modules" for p in (base, *base.parents) if p == root or root in p.parents
        ]
        candidates = [
            c for f in folders for c in (f / spec, f / f"{spec}.json", f / spec / "tsconfig.json")
        ]
    for cand in candidates:
        resolved = cand.resolve()
        if resolved.is_file() and root.resolve() in resolved.parents:
            return resolved
    return None


def _tsconfig_options(path: Path, root: Path, depth: int = 0) -> tuple[dict[str, Any], list[str]]:
    """The effective compilerOptions after ``extends``, and the extends that could not be read."""
    options: dict[str, Any] = {}
    unresolved: list[str] = []
    data = _load_tsconfig(path)
    extends = data.get("extends")
    specs = (
        [extends] if isinstance(extends, str) else (extends if isinstance(extends, list) else [])
    )
    for spec in specs:
        target = _extends_target(path.parent, str(spec), root) if depth < _MAX_EXTENDS else None
        if target is None:
            unresolved.append(str(spec))
            continue
        try:
            parent, parent_unresolved = _tsconfig_options(target, root, depth + 1)
        except (ValueError, OSError):
            # expected: an unreadable parent config is listed as unresolved, which makes the verdict UNKNOWN
            unresolved.append(str(spec))
            continue
        options.update(parent)
        unresolved += parent_unresolved
    own = data.get("compilerOptions")
    options.update(own if isinstance(own, dict) else {})
    return options, unresolved


def _tsconfig_files(ctx: Context) -> list[Path]:
    """Every tsconfig.json to judge, a references-only solution file replaced by what it references."""
    files = [d / "tsconfig.json" for d in _dirs_of(ctx, "node", "tsconfig.json", "package.json")]
    out: list[Path] = []
    for path in (f for f in files if f.is_file()):
        try:
            data = _load_tsconfig(path)
        except (ValueError, OSError):
            # expected: the unparseable file is kept and judged, where it becomes UNKNOWN with the reason
            out.append(path)
            continue
        refs = data.get("references") if "compilerOptions" not in data else None
        targets = [
            _ref_file(path.parent, r.get("path"))
            for r in (refs if isinstance(refs, list) else [])
            if isinstance(r, dict)
        ]
        out += [t for t in targets if t is not None] or [path]
    return sorted(set(out))


def _ref_file(base: Path, ref: object) -> Path | None:
    """The tsconfig a ``references`` entry points at, or ``None``."""
    if not isinstance(ref, str):
        return None
    target = base / ref
    target = target / "tsconfig.json" if target.is_dir() else target
    return target if target.is_file() else None


def _split_names(text: str | None) -> list[str]:
    """Names in ``a, b and c``."""
    return [p for p in re.split(r",\s*|\s+and\s+", text or "") if p]


def _tsconfig_flags(requirement: str) -> tuple[list[str], list[str]]:
    """``(must be true, must be false)`` read from the row's text."""
    match = re.search(r"\bset ([\w, ]+?) to true(?: and ([\w, ]+?) to false)?(?:\s|$)", requirement)
    if match is None:
        return [], []
    return _split_names(match.group(1)), _split_names(match.group(2))


def _judge_one_tsconfig(
    path: Path, root: Path, must_true: list[str], must_false: list[str]
) -> Verdict:
    """Verdict for one tsconfig file."""
    rel = str(path.relative_to(root))
    try:
        options, unresolved = _tsconfig_options(path, root)
    except (ValueError, OSError) as exc:
        return UNKNOWN, f"{rel} cannot be parsed ({exc})"
    gaps = [f"{f} is {options.get(f, 'unset')!r}" for f in must_true if options.get(f) is not True]
    gaps += [
        f"{f} is {options.get(f, 'unset')!r}" for f in must_false if options.get(f) is not False
    ]
    if gaps and unresolved:
        return UNKNOWN, f"{rel}: " + ", ".join(gaps) + "; extends not readable: " + ", ".join(
            unresolved
        )
    if gaps:
        return FAIL, f"{rel}: " + ", ".join(gaps)
    return PASS, f"{rel} sets every required option"


def judge_tsconfig(ctx: Context) -> Verdict:
    """``node.tsconfig``: the strict flag set after ``extends``."""
    must_true, must_false = _tsconfig_flags(ctx.row.requirement)
    if not must_true:
        return UNKNOWN, "the register row's compilerOptions list could not be read"
    files = _tsconfig_files(ctx)
    if not files:
        return FAIL, "no tsconfig.json in the tree"
    return _worst([_judge_one_tsconfig(f, ctx.root, must_true, must_false) for f in files])


_ESLINT_NAMES = (
    "eslint.config.js",
    "eslint.config.mjs",
    "eslint.config.cjs",
    "eslint.config.ts",
    "eslint.config.mts",
    "eslint.config.cts",
    ".eslintrc",
    ".eslintrc.js",
    ".eslintrc.cjs",
    ".eslintrc.json",
    ".eslintrc.yml",
    ".eslintrc.yaml",
)


def _eslint_configs(ctx: Context) -> list[tuple[str, str]]:
    """``(relative path, text)`` of every ESLint configuration in the tree."""
    found: list[tuple[str, str]] = []
    for folder in _dirs_of(ctx, "node", "package.json", "tsconfig.json"):
        found.extend(
            (str((folder / n).relative_to(ctx.root)), _read(folder / n))
            for n in _ESLINT_NAMES
            if (folder / n).is_file()
        )
        pkg = _read(folder / "package.json")
        if '"eslintConfig"' in pkg:
            found.append((str((folder / "package.json").relative_to(ctx.root)), pkg))
    return found


def judge_eslint(ctx: Context) -> Verdict:
    """``node.eslint``: typescript-eslint strict and stylistic type-checked plus a security plugin."""
    wanted = re.findall(r"\b[a-z]+(?:[A-Z][a-z]+)+\b", ctx.row.requirement)
    if "security" in ctx.row.requirement:
        wanted.append("security")
    if not wanted:
        return UNKNOWN, "the register row names no ESLint preset that could be read"
    configs = _eslint_configs(ctx)
    if not configs:
        return FAIL, "no ESLint configuration file in the tree"
    best: tuple[str, list[str]] | None = None
    for rel, text in configs:
        absent = [w for w in wanted if w not in text]
        if not absent:
            return PASS, f"{rel} names {', '.join(wanted)}"
        if best is None or len(absent) < len(best[1]):
            best = (rel, absent)
    assert best is not None  # noqa: S101 — configs is non-empty here
    return FAIL, f"{best[0]} does not name {', '.join(best[1])}"


# --- python ----------------------------------------------------------------------------------------------------


def _toml(path: Path) -> dict[str, Any]:
    """Parse a TOML file; raises ``ValueError`` or ``OSError``."""
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _ruff_layers(folder: Path, depth: int = 0) -> list[dict[str, Any]] | None:
    """The ruff settings of ``folder``, parent (``extend``) layers first; ``None`` when it has none."""
    for name in ("ruff.toml", ".ruff.toml", "pyproject.toml"):
        path = folder / name
        if not path.is_file():
            continue
        data = _toml(path)
        if name == "pyproject.toml":
            data = data.get("tool", {}).get("ruff")
            if not isinstance(data, dict):
                continue
        parent = data.get("extend")
        layers: list[dict[str, Any]] = []
        if isinstance(parent, str) and depth < _MAX_EXTENDS:
            base = (folder / parent).resolve()
            layers = (
                _ruff_layers(base.parent, depth + 1) or []
                if base.name in {"ruff.toml", ".ruff.toml", "pyproject.toml"}
                else []
            )
        return [*(layers or []), data]
    return None


def _ruff_effective(layers: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """``(selected, ignored)`` rule prefixes after merging layers."""
    selected = ["E4", "E7", "E9", "F"]
    ignored: list[str] = []
    for data in layers:
        lint = {
            **{
                k: v
                for k, v in data.items()
                if k in {"select", "ignore", "extend-select", "extend-ignore"}
            },
            **(data.get("lint") or {}),
        }
        if "select" in lint:
            selected = [str(x) for x in lint["select"]]
        selected += [str(x) for x in lint.get("extend-select", [])]
        if "ignore" in lint:
            ignored = [str(x) for x in lint["ignore"]]
        ignored += [str(x) for x in lint.get("extend-ignore", [])]
    return selected, ignored


def judge_ruff(ctx: Context) -> Verdict:
    """``python.ruff``: the selected rules cover the register's rule set."""
    match = re.search(r"\(([A-Z][A-Z0-9 ]+)\)", ctx.row.requirement)
    if match is None:
        return UNKNOWN, "the register row's rule list could not be read"
    required = match.group(1).split()
    verdicts: list[Verdict] = []
    for folder in _dirs_of(ctx, "python", "pyproject.toml", "setup.py", "setup.cfg"):
        try:
            layers = _ruff_layers(folder)
        except (ValueError, OSError) as exc:
            verdicts.append((UNKNOWN, f"ruff configuration cannot be parsed ({exc})"))
            continue
        if layers is None:
            continue
        selected, ignored = _ruff_effective(layers)
        everything = "ALL" in selected
        uncovered = [
            r for r in required if not everything and not any(r.startswith(s) for s in selected)
        ]
        killed = [r for r in required if any(r.startswith(i) for i in ignored if i)]
        rel = str(folder.relative_to(ctx.root) / "ruff") if folder != ctx.root else "ruff"
        if uncovered or killed:
            gaps = ([f"not selected: {' '.join(uncovered)}"] if uncovered else []) + (
                [f"ignored: {' '.join(killed)}"] if killed else []
            )
            verdicts.append((FAIL, f"{rel} " + "; ".join(gaps)))
        else:
            verdicts.append((PASS, f"{rel} selects the whole rule set"))
    return (
        _worst(verdicts) if verdicts else (FAIL, "no ruff configuration (ruff.toml or [tool.ruff])")
    )


def _truthy(value: object) -> bool:
    """INI/TOML truthiness for mypy flags."""
    return value is True or str(value).strip().lower() in {"true", "1", "yes", "on"}


def _mypy_strict(folder: Path) -> tuple[bool | None, str]:
    """``(strict?, source file)`` for the first mypy configuration in ``folder``; ``None`` when there is none."""
    for name in ("mypy.ini", ".mypy.ini", "pyproject.toml", "setup.cfg"):
        path = folder / name
        if not path.is_file():
            continue
        if name == "pyproject.toml":
            section = _toml(path).get("tool", {}).get("mypy")
            if isinstance(section, dict):
                return _truthy(section.get("strict")), name
            continue
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(_read(path))
        if parser.has_section("mypy"):
            return _truthy(parser.get("mypy", "strict", fallback="")), name
    return None, ""


def judge_mypy(ctx: Context) -> Verdict:
    """``python.mypy``: mypy runs with strict = True."""
    verdicts: list[Verdict] = []
    for folder in _dirs_of(ctx, "python", "pyproject.toml", "setup.py", "setup.cfg"):
        try:
            strict, source = _mypy_strict(folder)
        except (ValueError, OSError, configparser.Error) as exc:
            verdicts.append((UNKNOWN, f"mypy configuration cannot be parsed ({exc})"))
            continue
        if strict is None:
            continue
        verdicts.append(
            (PASS, f"{source} sets strict")
            if strict
            else (FAIL, f"{source} does not set strict = True")
        )
    return (
        _worst(verdicts)
        if verdicts
        else (FAIL, "no mypy configuration (mypy.ini, setup.cfg or [tool.mypy])")
    )


# --- go and rust -----------------------------------------------------------------------------------------------

_GOLANGCI_DEFAULT = {"errcheck", "govet", "ineffassign", "staticcheck", "unused"}


def _golangci_enabled(data: dict[str, Any]) -> tuple[set[str] | None, set[str]]:
    """``(enabled set or None for everything, disabled set)`` from a golangci config (v1 and v2)."""
    raw = data.get("linters")
    linters: dict[str, Any] = raw if isinstance(raw, dict) else {}
    enable = {str(x) for x in linters.get("enable") or []}
    disable = {str(x) for x in linters.get("disable") or []}
    mode = str(linters.get("default", "standard"))
    if linters.get("enable-all") is True or mode == "all":
        return None, disable
    if linters.get("disable-all") is True or mode == "none":
        return enable, disable
    return (_GOLANGCI_DEFAULT | enable), disable


def judge_golangci(ctx: Context) -> Verdict:
    """``go.golangci``: the enabled linters cover the register's list."""
    match = re.search(r"\(([a-z][a-z ]+)\)", ctx.row.requirement)
    if match is None:
        return UNKNOWN, "the register row's linter list could not be read"
    required = match.group(1).split()
    verdicts: list[Verdict] = []
    for folder in _dirs_of(ctx, "go", "go.mod"):
        for name in (".golangci.yml", ".golangci.yaml"):
            if not (folder / name).is_file():
                continue
            try:
                data = yaml.safe_load(_read(folder / name))
            except yaml.YAMLError as exc:
                verdicts.append((UNKNOWN, f"{name} cannot be parsed ({exc.__class__.__name__})"))
                break
            enabled, disabled = _golangci_enabled(data if isinstance(data, dict) else {})
            lacking = [
                r for r in required if r in disabled or (enabled is not None and r not in enabled)
            ]
            verdicts.append(
                (FAIL, f"{name} does not enable {' '.join(lacking)}")
                if lacking
                else (PASS, f"{name} enables every required linter")
            )
            break
    return _worst(verdicts) if verdicts else (FAIL, "no .golangci.yml")


def judge_clippy(ctx: Context) -> Verdict:
    """``rust.clippy``: warnings denied and the pedantic group on, in Cargo.toml or the CI invocation."""
    need_deny = "-D warnings" in ctx.row.requirement
    need_pedantic = "pedantic" in ctx.row.requirement
    if not (need_deny or need_pedantic):
        return (
            UNKNOWN,
            "the register row names neither a deny nor a pedantic requirement that could be read",
        )
    texts = _workflow_texts(ctx.root)
    cargo = ""
    for folder in _dirs_of(ctx, "rust", "Cargo.toml"):
        cargo += _read(folder / "Cargo.toml")
    workflows = "\n".join(texts)
    gaps: list[str] = []
    if need_deny and not (
        re.search(r"clippy[^\n]*(?:-D\s*warnings|-Dwarnings)", workflows)
        or re.search(r"^warnings\s*=\s*\"deny\"", cargo, re.MULTILINE)
    ):
        gaps.append("warnings are not denied")
    if need_pedantic and not (
        re.search(r"^pedantic\s*=", cargo, re.MULTILINE) or "clippy::pedantic" in workflows
    ):
        gaps.append("the pedantic group is not on")
    return (FAIL, "; ".join(gaps)) if gaps else (PASS, "clippy denies warnings with pedantic on")


JUDGES: dict[str, Callable[[Context], Verdict]] = {
    "config.enforcement": judge_enforcement,
    "config.lifecycle": judge_lifecycle,
    "config.renovate": judge_renovate,
    "config.language": judge_language,
    "github.ruleset": judge_ruleset,
    "github.codeowners": judge_codeowners,
    "hooks.installed": judge_hooks,
    "ci.lint-wired": judge_ci_lint,
    "node.tsconfig": judge_tsconfig,
    "node.eslint": judge_eslint,
    "python.ruff": judge_ruff,
    "python.mypy": judge_mypy,
    "go.golangci": judge_golangci,
    "rust.clippy": judge_clippy,
}
