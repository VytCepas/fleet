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
from projects_orchestrator.drift import HOOKS_SOURCE_DIR, _hooks_dir, hook_health
from projects_orchestrator.posture_ci import scan_ci
from projects_orchestrator.posture_tree import MARKERS

if TYPE_CHECKING:
    from projects_orchestrator.descriptor import ProjectDescriptor
    from projects_orchestrator.posture import PostureRow

_log = logging.getLogger(__name__)

Verdict = tuple[str, str]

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
        scan_gaps: Why the tree scan may be incomplete (unreadable folders, a search cut short, a marker
            only under a fixture-like folder); a verdict resting on an absence turns UNKNOWN when any exist.
    """

    descriptor: ProjectDescriptor
    row: PostureRow
    config: dict[str, Any] | None
    config_problem: str
    languages: dict[str, list[str]]
    facts: RepoFacts
    gh: GhRunner
    scan_gaps: tuple[str, ...] = ()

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
        names |= {lang for lang in MARKERS if variables.get(lang)}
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
    if ctx.scan_gaps:
        return (
            UNKNOWN,
            "no undeclared language found, but the tree scan was incomplete: "
            + "; ".join(ctx.scan_gaps),
        )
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


def _hook_names(ctx: Context) -> list[str]:
    """The hooks the repo ships: the contract's ``hooks.expected`` list, else the tracked folder's files."""
    declared = list(ctx.descriptor.hooks_expected)
    if declared:
        return declared
    try:
        return sorted(p.name for p in (ctx.root / HOOKS_SOURCE_DIR).iterdir() if p.is_file())
    except OSError:
        # expected: an unreadable tracked folder leaves nothing to compare; hook_health already judged presence
        return []


def judge_hooks(ctx: Context) -> Verdict:
    """``hooks.installed``: each shipped hook is installed, runnable and (where a tracked copy exists) current.

    ``hook_health`` answers ``ok`` when a byte comparison could not be made (an
    unreadable file counts as "not known to differ"), so the judge reads each pair
    itself: an unreadable copy is UNKNOWN, never PASS; a hook without the execute
    bit is installed but git does not run it, which is a FAIL.
    """
    health = hook_health(ctx.descriptor)
    if health == "-":
        source = ctx.root / HOOKS_SOURCE_DIR
        try:
            # hook_health reads an unlistable folder as "ships none"; that is unknown, not a FAIL.
            next(source.iterdir(), None) if source.is_dir() else None
        except OSError as exc:
            return UNKNOWN, f"{HOOKS_SOURCE_DIR} could not be read: {exc.strerror or exc}"
        return FAIL, "the repo ships no git hooks (.github/hooks is empty or absent)"
    if health != "ok":
        return FAIL, f"git hooks are {health} in the clone"
    installed_dir = _hooks_dir(ctx.root)
    failing: list[str] = []
    unreadable: list[str] = []
    uncompared = 0
    for name in _hook_names(ctx):
        installed, tracked = installed_dir / name, ctx.root / HOOKS_SOURCE_DIR / name
        try:
            data = installed.read_bytes()
            same = tracked.read_bytes() == data if tracked.is_file() else None
        except OSError as exc:
            unreadable.append(f"{name} ({exc.strerror or exc})")
            continue
        uncompared += same is None
        if same is False:
            failing.append(f"{name} differs from .github/hooks")
        if not os.access(installed, os.X_OK):
            failing.append(f"{name} is installed but not executable, so git does not run it")
    if failing:
        return FAIL, "; ".join(failing)
    if unreadable:
        return UNKNOWN, "could not read to compare: " + ", ".join(unreadable)
    note = f" ({uncompared} with no tracked copy to compare)" if uncompared else ""
    return PASS, "every shipped git hook is installed, executable and current" + note


# --- CI wiring -------------------------------------------------------------------------------------------------

#: The checking tools CI must run per language. The register row must name every one of them (see the judge).
_LINT_TOOLS: dict[str, tuple[str, ...]] = {
    "node": ("eslint", "tsc"),
    "python": ("ruff", "mypy"),
    "go": ("golangci-lint",),
    "rust": ("cargo clippy",),
}


def _hidden(scan: Any) -> list[str]:
    """Why a tool that was not found might still be run: what the CI scan could not read."""
    why = list(scan.unresolved) + list(scan.problems)
    if scan.reusable:
        why.append("a workflow calls a reusable workflow of another repository")
    return why


def judge_ci_lint(ctx: Context) -> Verdict:
    """``ci.lint-wired``: CI runs each language's linter and type checker (a real invocation, through a runner if need be)."""
    langs = sorted(set(ctx.languages) | _declared(ctx))
    if not langs:
        if ctx.scan_gaps:
            return UNKNOWN, "no language found, but the tree scan was incomplete: " + "; ".join(
                ctx.scan_gaps
            )
        return PASS, "no language in the tree, nothing to wire"
    scan = scan_ci(ctx.root)
    if not scan.has_workflows:
        return FAIL, "no workflow files under .github/workflows"
    dropped = [
        t for lang in langs for t in _LINT_TOOLS.get(lang, ()) if t not in ctx.row.decided_by
    ]
    if dropped:
        return UNKNOWN, "the register row no longer names " + ", ".join(
            dropped
        ) + ", so what to require is unknown"
    missing = [
        f"{lang}: {t}" for lang in langs for t in _LINT_TOOLS.get(lang, ()) if t not in scan.tools
    ]
    if missing:
        hidden = _hidden(scan)
        if hidden:
            return UNKNOWN, "not found: " + ", ".join(missing) + "; could not read: " + "; ".join(
                hidden
            )
        return FAIL, "no gating workflow step (or runner it calls) runs " + ", ".join(missing)
    if ctx.scan_gaps:
        return UNKNOWN, "CI runs the tools, but the tree scan was incomplete: " + "; ".join(
            ctx.scan_gaps
        )
    return PASS, "CI runs " + ", ".join(t for lang in langs for t in _LINT_TOOLS.get(lang, ()))


# --- node ------------------------------------------------------------------------------------------------------


def _strip_comments(text: str, *, hash_comments: bool = False) -> str:
    """Remove ``//`` and ``/* */`` comments (and ``#`` ones for YAML) outside quoted strings."""
    out: list[str] = []
    i, n, quote = 0, len(text), ""
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif ch == quote:
                quote = ""
        elif ch in {'"', "'", "`"}:
            quote = ch
            out.append(ch)
        elif text.startswith("//", i) or (hash_comments and ch == "#"):
            i = text.find("\n", i) - 1 if "\n" in text[i:] else n
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 1
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _strip_jsonc(text: str) -> str:
    """Remove comments and trailing commas from JSON with comments."""
    return re.sub(r",(\s*[}\]])", r"\1", _strip_comments(text))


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
    """``(relative path, comment-stripped text)`` of every ESLint configuration in the tree."""
    found: list[tuple[str, str]] = []
    for folder in _dirs_of(ctx, "node", "package.json", "tsconfig.json"):
        for name in _ESLINT_NAMES:
            if (folder / name).is_file():
                text = _strip_comments(
                    _read(folder / name), hash_comments=name.endswith(("yml", "yaml"))
                )
                found.append((str((folder / name).relative_to(ctx.root)), text))
        try:
            inline = json.loads(_read(folder / "package.json") or "{}").get("eslintConfig")
        except (ValueError, AttributeError):
            inline = None  # expected: an unparseable package.json carries no readable eslintConfig
        if inline is not None:
            found.append((str((folder / "package.json").relative_to(ctx.root)), json.dumps(inline)))
    return found


def _preset_used(text: str, name: str) -> bool:
    """Whether the config REFERENCES the typescript-eslint preset ``name`` (a mention in a string or comment is not)."""
    kebab = re.sub(r"(?<!^)([A-Z])", r"-\1", name).lower()
    return bool(
        re.search(rf"configs\s*\.\s*{name}\b", text)
        or re.search(rf"configs\s*\[\s*['\"]{name}['\"]\s*\]", text)
        or re.search(rf"plugin:@typescript-eslint/{kebab}['\"]", text)
    )


_SECURITY_IMPORTS = (
    r"import\s+(?:\*\s+as\s+)?(\w+)\s+from\s+['\"][^'\"]*security[^'\"]*['\"];?",
    r"(?:const|let|var)\s+(\w+)\s*=\s*require\(\s*['\"][^'\"]*security[^'\"]*['\"]\s*\);?",
)


def _security_used(text: str) -> bool:
    """Whether a security plugin is wired in: an import that is used again, or the legacy ``plugin:security/`` forms."""
    if "plugin:security/" in text or re.search(r"plugins\s*:\s*\[[^\]]*['\"]security['\"]", text):
        return True
    for pattern in _SECURITY_IMPORTS:
        for match in re.finditer(pattern, text):
            rest = text.replace(match.group(0), "", 1)
            if re.search(rf"\b{re.escape(match.group(1))}\b", rest):
                return True
    return False


def judge_eslint(ctx: Context) -> Verdict:
    """``node.eslint``: typescript-eslint strict and stylistic type-checked plus a security plugin.

    Strength: a static read of the comment-stripped config. A preset counts when it is
    referenced as ``configs.<preset>`` (or the legacy ``plugin:@typescript-eslint/<kebab>``
    extends); a security plugin counts when its import is used again, or via the legacy
    ``plugin:security/`` or ``plugins: ['security']`` forms. The config is not executed, so a
    shared config pulled in from a package is not seen and reads as missing (FAIL).
    """
    wanted = re.findall(r"\b[a-z]+(?:[A-Z][a-z]+)+\b", ctx.row.requirement)
    need_security = "security" in ctx.row.requirement
    if not wanted and not need_security:
        return UNKNOWN, "the register row names no ESLint preset that could be read"
    configs = _eslint_configs(ctx)
    if not configs:
        return FAIL, "no ESLint configuration file in the tree"
    best: tuple[str, list[str]] | None = None
    for rel, text in configs:
        absent = [w for w in wanted if not _preset_used(text, w)]
        if need_security and not _security_used(text):
            absent.append("a used security plugin")
        if not absent:
            what = [*wanted, *(["a security plugin"] if need_security else [])]
            return PASS, f"{rel} references {', '.join(what)}"
        if best is None or len(absent) < len(best[1]):
            best = (rel, absent)
    assert best is not None  # noqa: S101 — configs is non-empty here
    return FAIL, f"{best[0]} does not reference {', '.join(best[1])}"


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


_ON = {"warn", "deny", "forbid"}
_LEVELS = {
    "-A": "allow",
    "--allow": "allow",
    "-D": "deny",
    "--deny": "deny",
    "-W": "warn",
    "--warn": "warn",
}


def _cargo_level(value: object) -> str:
    """A Cargo lint level from ``"warn"`` or ``{level = "warn"}``."""
    if isinstance(value, dict):
        value = value.get("level")
    return value if isinstance(value, str) else ""


def _table(value: object) -> dict[str, Any]:
    """``value`` when it is a table, else an empty one."""
    return value if isinstance(value, dict) else {}


def _cargo_levels(ctx: Context) -> tuple[list[str], list[str], list[str]]:
    """``(pedantic levels, warnings levels, unreadable files)`` over every Cargo.toml of the tree."""
    pedantic: list[str] = []
    warnings: list[str] = []
    unreadable: list[str] = []
    for folder in _dirs_of(ctx, "rust", "Cargo.toml"):
        try:
            data = _toml(folder / "Cargo.toml")
        except (ValueError, OSError) as exc:
            unreadable.append(f"Cargo.toml ({exc.__class__.__name__})")
            continue
        for lints in (
            _table(data.get("lints")),
            _table(_table(data.get("workspace")).get("lints")),
        ):
            pedantic.append(_cargo_level(_table(lints.get("clippy")).get("pedantic")))
            warnings.append(_cargo_level(_table(lints.get("rust")).get("warnings")))
    return [p for p in pedantic if p], [w for w in warnings if w], unreadable


def _clippy_flags(
    commands: tuple[tuple[str, ...], ...], rustflags: tuple[str, ...]
) -> dict[str, list[str]]:
    """The lint level each ``cargo clippy`` command ends up with, per subject (last flag wins in a command)."""
    outcome: dict[str, list[str]] = {"warnings": [], "pedantic": []}
    denied = any(re.search(r"-D\s*warnings|--deny[ =]warnings", f) for f in rustflags)
    for command in commands:
        if command[:2] != ("cargo", "clippy"):
            continue
        levels = {"warnings": "deny" if denied else "", "pedantic": ""}
        flags = command[2:]
        for index, flag in enumerate(flags):
            match = re.fullmatch(r"(-[ADW]|--allow|--deny|--warn)=?(.*)", flag)
            if match is None:
                continue
            lint = match.group(2) or (flags[index + 1] if index + 1 < len(flags) else "")
            if lint == "warnings":
                levels["warnings"] = _LEVELS[match.group(1)]
            elif lint in {"clippy::pedantic", "pedantic"}:
                levels["pedantic"] = _LEVELS[match.group(1)]
        for subject, level in levels.items():
            outcome[subject].append(level)
    return outcome


def judge_clippy(ctx: Context) -> Verdict:
    """``rust.clippy``: warnings denied and the pedantic group on, in Cargo.toml or in the CI clippy invocation.

    The CI invocation is found the way ``ci.lint-wired`` finds it (workflow steps, followed through a
    task runner). An explicit ``-A``/``allow`` of either lint, in a command or in Cargo.toml, is a FAIL
    even when something else turns it on: the setting is contradicted, not met.
    """
    need_deny = "-D warnings" in ctx.row.requirement
    need_pedantic = "pedantic" in ctx.row.requirement
    if not (need_deny or need_pedantic):
        return (
            UNKNOWN,
            "the register row names neither a deny nor a pedantic requirement that could be read",
        )
    scan = scan_ci(ctx.root)
    ci = _clippy_flags(scan.commands, scan.rustflags)
    pedantic, warnings, unreadable = _cargo_levels(ctx)
    gaps: list[str] = []
    if need_deny:
        levels = [*ci["warnings"], *warnings]
        if "allow" in levels or not any(level in {"deny", "forbid"} for level in levels):
            gaps.append("warnings are not denied")
    if need_pedantic:
        levels = [*ci["pedantic"], *pedantic]
        if "allow" in levels or not any(level in _ON for level in levels):
            gaps.append("the pedantic group is not on")
    if gaps and (unreadable or scan.unresolved or scan.problems or scan.reusable):
        return UNKNOWN, "; ".join(gaps) + "; could not read: " + "; ".join(
            [*unreadable, *_hidden(scan)]
        )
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
