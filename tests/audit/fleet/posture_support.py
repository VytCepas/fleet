"""Builders shared by the posture tests: a register file, a git-backed project, a scripted ``gh``."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from conftest import make_project

from projects_orchestrator.adapters.rulesets import GhResult, GhRunner
from projects_orchestrator.descriptor import ProjectDescriptor, load_descriptor
from projects_orchestrator.posture import PostureRow, Register, judge_project

HEADER = "id\tscope\trequirement\tdecided_by\n"

#: A register of only the rows the verdict-path tests need.
ROWS = {
    "config.renovate": ("all", "dependency updates are automated", "renovate.json exists"),
    "github.codeowners": ("all", "a CODEOWNERS file exists", ".github/CODEOWNERS"),
    "github.ruleset": ("all", "the default branch has an active ruleset", "gh api rulesets"),
    "node.eslint": ("node", "ESLint uses strictTypeChecked and the security plugins", "config"),
}


def write_register(path: Path, *ids: str, extra: str = "") -> Path:
    """Write a register holding ``ids`` (from :data:`ROWS`) plus any ``extra`` raw lines."""
    lines = "".join(f"{i}\t" + "\t".join(ROWS[i]) + "\n" for i in ids)
    path.write_text("# a comment\n" + HEADER + lines + extra, encoding="utf-8")
    return path


def git_project(
    base: Path, name: str = "alpha", origin: str | None = "https://github.com/acme/widget.git"
) -> ProjectDescriptor:
    """A governed project that is also a git repo, optionally with an origin remote."""
    project = make_project(base, name, layout=".agents")
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    if origin:
        subprocess.run(["git", "-C", str(project), "remote", "add", "origin", origin], check=True)
    descriptor = load_descriptor(project)
    assert descriptor is not None
    return descriptor


def ok(payload: Any) -> GhResult:
    """A successful ``gh api`` answer."""
    return GhResult(0, stdout=json.dumps(payload))


def refused(status: int = 403, message: str = "Forbidden") -> GhResult:
    """A refused ``gh api`` answer."""
    return GhResult(1, stderr=f"gh: {message} (HTTP {status})\n")


def scripted_gh(routes: dict[str, GhResult]) -> tuple[GhRunner, list[list[str]]]:
    """A ``gh`` runner answering by endpoint (query string ignored); every call is recorded."""
    calls: list[list[str]] = []

    def run(args: Sequence[str]) -> GhResult:
        calls.append(list(args))
        return routes.get(args[-1].split("?")[0], refused(404, "Not Found"))

    return run, calls


def good_ruleset(**over: Any) -> dict[str, Any]:
    """A ruleset detail that satisfies every requirement of the github.ruleset row."""
    detail: dict[str, Any] = {
        "id": 7,
        "name": "wall",
        "target": "branch",
        "enforcement": "active",
        "bypass_actors": [],
        "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
        "rules": [
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 1,
                    "dismiss_stale_reviews_on_push": True,
                    "required_review_thread_resolution": True,
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": True,
                    "required_status_checks": [{"context": "CI gate"}],
                },
            },
            {"type": "non_fast_forward"},
            {"type": "deletion"},
        ],
    }
    detail.update(over)
    return detail


def github_routes(detail: dict[str, Any] | None = None) -> dict[str, GhResult]:
    """Routes for the repository acme/widget with one ruleset."""
    detail = good_ruleset() if detail is None else detail
    listing = [
        {"id": detail["id"], "name": detail["name"], "target": "branch", "enforcement": "active"}
    ]
    return {
        "repos/acme/widget": ok({"default_branch": "main"}),
        "repos/acme/widget/branches/main": ok({"commit": {"sha": "0" * 40}}),
        "repos/acme/widget/rulesets": ok(listing),
        f"repos/acme/widget/rulesets/{detail['id']}": ok(detail),
    }


def judge(
    row_id: str,
    project: ProjectDescriptor,
    requirement: str = "",
    decided_by: str = "",
    scope: str = "all",
) -> tuple[str, str]:
    """Judge one hand-made row through the production path (``judge_project``); returns ``(verdict, detail)``."""
    register = Register(
        Path("test-register.tsv"), (PostureRow(row_id, scope, requirement, decided_by),)
    )
    report = judge_project(project, register, scripted_gh({})[0])
    return report.results[0].verdict, report.results[0].detail


def project(tmp_path: Path, config: str | None = None) -> ProjectDescriptor:
    """A governed project named alpha (``.agents`` layout)."""
    descriptor = load_descriptor(
        make_project(tmp_path, "alpha", config_text=config, layout=".agents")
    )
    assert descriptor is not None
    return descriptor


def write(project: ProjectDescriptor, rel: str, text: str) -> None:
    """Write ``text`` at ``rel`` inside the project, creating folders."""
    path = project.path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def workflow(project: ProjectDescriptor, *steps: str, extra_job: str = "") -> None:
    """Write a valid workflow whose one job has a ``run`` step per entry of ``steps``."""
    body = "".join(f"      - run: {json.dumps(s)}\n" for s in steps)
    write(
        project,
        ".github/workflows/ci.yml",
        "name: ci\non: push\njobs:\n  lint:\n    runs-on: ubuntu-latest\n"
        f"{extra_job}    steps:\n{body}",
    )
