"""``check.posture``: judge every project against the posture register, row by row.

``hardening`` is an offline checklist of three setup gaps. The posture check is a
different kind of thing: it reads a register (``posture.tsv``, owned by the
scaffolder repo and never copied here), it can ask GitHub, and each row has four
verdicts rather than two. UNKNOWN means the answer could not be had (a refused
API call, an unparseable file, a row this build has no judge for) and it never
counts as a pass. A missing or unreadable register is an error, never a clean run.

Verdicts: ``PASS``, ``FAIL`` (with the evidence), ``UNKNOWN`` (with why),
``EXCEPTED`` (a FAIL the repo records in ``.agents/posture-exceptions.tsv`` with a
reason, shown with that reason and never hidden) and ``N/A`` (a language row on a
tree without that language).

Switched off with ``disabled_checks: [check.posture]`` in ``fleet.yaml``, or
``PO_DISABLED_CHECKS=check.posture`` in the environment; either way the output
says it is off.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from projects_orchestrator.adapters.rulesets import (
    FAIL,
    PASS,
    UNKNOWN,
    GhRunner,
    RepoFacts,
    collect_repo_facts,
    run_gh,
)
from projects_orchestrator.descriptor import ProjectDescriptor
from projects_orchestrator.posture_judges import (
    JUDGES,
    Context,
    normalize_language,
)
from projects_orchestrator.posture_tree import scan_tree

_log = logging.getLogger(__name__)

CHECK_ID = "check.posture"
DISABLE_ENV = "PO_DISABLED_CHECKS"
#: The fleet project that owns the register, and where the register lives inside it.
REGISTER_PROJECT = "project-init"
REGISTER_RELPATH = "contracts/posture.tsv"
EXCEPTIONS_RELPATH = ".agents/posture-exceptions.tsv"

EXCEPTED = "EXCEPTED"
NOT_APPLICABLE = "N/A"
VERDICTS = (PASS, FAIL, UNKNOWN, EXCEPTED, NOT_APPLICABLE)

_COLUMNS = ("id", "scope", "requirement", "decided_by")
_SCOPES = frozenset({"all", "node", "python", "go", "rust"})


class RegisterError(Exception):
    """The posture register could not be found or read; the run must fail, not pass."""


@dataclass(frozen=True)
class PostureRow:
    """One row of the register.

    Attributes:
        id: The row id (``config.enforcement``).
        scope: ``all`` or the language the row applies to.
        requirement: What the repository must satisfy.
        decided_by: How a checker decides it.
    """

    id: str
    scope: str
    requirement: str
    decided_by: str


@dataclass(frozen=True)
class Register:
    """The rows read from one register file."""

    path: Path
    rows: tuple[PostureRow, ...]


@dataclass(frozen=True)
class RowResult:
    """The verdict on one row for one project.

    Attributes:
        id: Row id.
        scope: Row scope.
        verdict: One of :data:`VERDICTS`.
        detail: Evidence (FAIL, PASS), why (UNKNOWN, N/A) or the exception reason (EXCEPTED).
        underlying: For EXCEPTED, the evidence of the FAIL the exception covers.
    """

    id: str
    scope: str
    verdict: str
    detail: str
    underlying: str = ""


@dataclass(frozen=True)
class PostureReport:
    """One project's posture."""

    project: str
    path: str
    results: tuple[RowResult, ...] = ()
    repo: Mapping[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    @property
    def counts(self) -> dict[str, int]:
        """Row count per verdict, every verdict present."""
        tally = Counter(r.verdict for r in self.results)
        return {v: tally.get(v, 0) for v in VERDICTS}

    @property
    def needs_attention(self) -> bool:
        """Whether any row is FAIL or UNKNOWN (UNKNOWN is never a pass)."""
        return bool(self.counts[FAIL] or self.counts[UNKNOWN])


def load_register(path: Path) -> Register:
    """Read a register file; raises :class:`RegisterError` when it is absent, unreadable or empty."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RegisterError(
            f"cannot read the posture register {path}: {exc.strerror or exc}"
        ) from exc
    rows: list[PostureRow] = []
    seen: set[str] = set()
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        cells = line.split("\t")
        if tuple(cells[:4]) == _COLUMNS:
            continue
        if len(cells) != 4 or not all(c.strip() for c in cells):
            raise RegisterError(
                f"{path}:{number}: a row needs 4 tab-separated columns: {', '.join(_COLUMNS)}"
            )
        if cells[0] in seen:
            raise RegisterError(f"{path}:{number}: duplicate row id {cells[0]}")
        seen.add(cells[0])
        rows.append(PostureRow(*cells))
    if not rows:
        raise RegisterError(f"the posture register {path} has no rows")
    return Register(path=path, rows=tuple(rows))


def resolve_register(override: Path | None, descriptors: Iterable[ProjectDescriptor]) -> Path:
    """The register to read: ``override``, else ``contracts/posture.tsv`` of the fleet's register project.

    Raises:
        RegisterError: the override or the project's file does not exist, or the
            project is not in the fleet. A guess is never made.
    """
    if override is not None:
        if not override.is_file():
            raise RegisterError(f"--posture {override} is not a file")
        return override
    for descriptor in descriptors:
        if descriptor.name.lower() == REGISTER_PROJECT:
            path = descriptor.path / REGISTER_RELPATH
            if path.is_file():
                return path
            raise RegisterError(
                f"the register project {REGISTER_PROJECT!r} is in the fleet but {REGISTER_RELPATH} is not in its checkout"
                f" ({descriptor.path}); pull it, or pass --posture <file>"
            )
    raise RegisterError(
        f"no fleet project named {REGISTER_PROJECT!r}, so there is no register to read; pass --posture <file>"
    )


def disabled_from_env(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """Check ids named in ``PO_DISABLED_CHECKS`` (comma-separated)."""
    source = os.environ if env is None else env
    return frozenset({c.strip() for c in source.get(DISABLE_ENV, "").split(",")} - {""})


def disabled_checks(
    configured: Iterable[str], env: Mapping[str, str] | None = None
) -> frozenset[str]:
    """Check ids switched off by ``fleet.yaml`` ``disabled_checks`` or ``PO_DISABLED_CHECKS``."""
    return frozenset(configured) | disabled_from_env(env)


def load_exceptions(project: Path) -> tuple[dict[str, str], list[str]]:
    """``({id: reason}, warnings)`` from ``.agents/posture-exceptions.tsv`` (``id<TAB>reason``); no reason, no exception."""
    path = project / EXCEPTIONS_RELPATH
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        # expected: a repo with no exceptions file has no exceptions
        return {}, []
    except OSError as exc:
        return {}, [
            f"{EXCEPTIONS_RELPATH} cannot be read ({exc.strerror or exc}); no exception applied"
        ]
    found: dict[str, str] = {}
    warnings: list[str] = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#") or line.startswith("id\t"):
            continue
        row_id, _, reason = line.partition("\t")
        if row_id.strip() and reason.strip():
            found[row_id.strip()] = reason.strip()
        else:
            warnings.append(f"exception for {row_id.strip()!r} has no reason and is not applied")
    return found, warnings


def _load_config(descriptor: ProjectDescriptor) -> tuple[dict[str, Any] | None, str]:
    """``(config, problem)`` for the project's descriptor file."""
    path = descriptor.config_path
    if not path.is_file():
        return None, "no .agents/config.yaml (or legacy .claude/config.yaml)"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, yaml.YAMLError) as exc:
        return None, f"{path.name} cannot be read ({exc.__class__.__name__})"
    if not isinstance(data, dict):
        return None, f"{path.name} is not a mapping"
    return data, ""


def _judge_row(row: PostureRow, ctx: Context) -> tuple[str, str]:
    """``(verdict, detail)`` for one row; a judge that raises is UNKNOWN, never a pass."""
    if row.scope not in _SCOPES:
        return UNKNOWN, f"the register scope {row.scope!r} is not one this build knows"
    if (
        row.scope != "all"
        and row.scope not in ctx.languages
        and row.scope not in _declared_languages(ctx)
    ):
        if ctx.scan_gaps:
            return UNKNOWN, f"no {row.scope} found, but the tree scan was incomplete: " + "; ".join(
                ctx.scan_gaps
            )
        return NOT_APPLICABLE, f"no {row.scope} in the tree"
    judge = JUDGES.get(row.id)
    if judge is None:
        return (
            UNKNOWN,
            f"this build has no judge for row {row.id} (the register is newer than the checker)",
        )
    try:
        return judge(ctx)
    except Exception as exc:  # noqa: BLE001 — the engine never raises (ADR-003): a broken judge is UNKNOWN, with its name
        _log.debug("judge %s failed", row.id, exc_info=True)
        return UNKNOWN, f"the judge for {row.id} failed: {exc.__class__.__name__}: {exc}"


def _declared_languages(ctx: Context) -> set[str]:
    """Languages the config declares (a declared language is judged even before its files exist)."""
    config = ctx.config or {}
    names = {normalize_language(config.get("language"))}
    project = config.get("project")
    names.add(normalize_language(project.get("language")) if isinstance(project, dict) else "")
    return names - {""}


def _repo_block(facts: RepoFacts) -> dict[str, Any]:
    """The facts a report carries about the clone against GitHub."""
    return {
        "slug": facts.slug,
        "default_branch": facts.default_branch,
        "local_branch": facts.local_branch,
        "local_head": facts.local_head,
        "remote_head": facts.remote_head,
        "in_sync": facts.in_sync,
        "problem": facts.problem,
    }


def judge_project(
    descriptor: ProjectDescriptor, register: Register, gh: GhRunner = run_gh
) -> PostureReport:
    """Judge one project against every row; never raises."""
    config, problem = _load_config(descriptor)
    facts = collect_repo_facts(descriptor.path, gh)
    exceptions, warnings = load_exceptions(descriptor.path)
    scan = scan_tree(descriptor.path)
    results: list[RowResult] = []
    for row in register.rows:
        ctx = Context(descriptor, row, config, problem, scan.languages, facts, gh, scan.gaps)
        verdict, detail = _judge_row(row, ctx)
        if verdict == FAIL and row.id in exceptions:
            results.append(
                RowResult(row.id, row.scope, EXCEPTED, exceptions[row.id], underlying=detail)
            )
        else:
            results.append(RowResult(row.id, row.scope, verdict, detail))
    known = {row.id for row in register.rows}
    warnings += [
        f"exception for {i!r} matches no register row" for i in sorted(set(exceptions) - known)
    ]
    passed = {r.id for r in results if r.verdict == PASS}
    warnings += [
        f"exception for {i!r} is unused: the row passes" for i in sorted(set(exceptions) & passed)
    ]
    return PostureReport(
        project=descriptor.name,
        path=str(descriptor.path),
        results=tuple(results),
        repo=_repo_block(facts),
        warnings=tuple(warnings),
    )


def posture(
    descriptors: Iterable[ProjectDescriptor], register: Register, gh: GhRunner = run_gh
) -> list[PostureReport]:
    """Judge every project in order."""
    return [judge_project(d, register, gh) for d in descriptors]


def _sync_text(repo: Mapping[str, Any]) -> str:
    """One phrase on whether the clone's HEAD is GitHub's default-branch head."""
    in_sync = repo.get("in_sync")
    branch = repo.get("default_branch") or "default branch"
    if in_sync is None:
        return f"HEAD vs origin {branch}: unknown ({repo.get('problem') or 'unread'})"
    return f"local HEAD {'==' if in_sync else '!='} origin {branch} head"


def render_text(
    reports: list[PostureReport],
    register: Register,
    *,
    show_all: bool = False,
    off_hint: bool = True,
) -> str:
    """Render reports: a header naming the check id and its off switch, then each project."""
    head = f"{CHECK_ID}: {len(register.rows)} rows from {register.path}"
    if off_hint:
        head += f"  [off: disabled_checks: [{CHECK_ID}] in fleet.yaml, or {DISABLE_ENV}={CHECK_ID}]"
    lines = [head]
    for report in reports:
        tally = ", ".join(f"{n} {v}" for v, n in report.counts.items() if n)
        lines.append(f"{report.project}: {tally}  ({_sync_text(report.repo)})")
        for result in report.results:
            if not show_all and result.verdict in {PASS, NOT_APPLICABLE}:
                continue
            extra = f"  [FAIL covered: {result.underlying}]" if result.underlying else ""
            lines.append(f"  {result.verdict:<8} {result.id:<20} {result.detail}{extra}")
        lines.extend(f"  note: {w}" for w in report.warnings)
    return "\n".join(lines)


def to_json(reports: list[PostureReport], register: Register) -> dict[str, Any]:
    """The ``--json`` document: the check id, the register read, and one entry per project."""
    return {
        "check": CHECK_ID,
        "register": str(register.path),
        "rows": [r.id for r in register.rows],
        "projects": [
            {
                "project": r.project,
                "path": r.path,
                "counts": r.counts,
                "needs_attention": r.needs_attention,
                "repo": dict(r.repo),
                "rows": [
                    {
                        "id": x.id,
                        "scope": x.scope,
                        "verdict": x.verdict,
                        "detail": x.detail,
                        "underlying": x.underlying,
                    }
                    for x in r.results
                ],
                "warnings": list(r.warnings),
            }
            for r in reports
        ],
    }
