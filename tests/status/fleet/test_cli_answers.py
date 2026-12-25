"""What a command says beside its answer: warnings, project detail, renamed names."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml
from conftest import git_init, make_project
from jsonschema import Draft7Validator

from projects_orchestrator import freshness
from projects_orchestrator.__main__ import main
from projects_orchestrator.adapters import project_init
from projects_orchestrator.registry import FleetConfig, discover


def _noisy(fleet_dir: Path) -> Path:
    make_project(fleet_dir, "alpha", tooling={"test": "just test"})
    for name in ("broken-one", "broken-two"):
        (fleet_dir / name / ".claude").mkdir(parents=True)
    return fleet_dir


def _err(argv: list[str], capsys) -> list[str]:
    main(argv)
    lines = capsys.readouterr().err.splitlines()
    # The scheduled-pass advisory is not a discovery warning.
    return [x for x in lines if x.startswith("warning:") and "watch has never run" not in x]


def test_discovery_warnings_are_one_summary_line(fleet_dir: Path, capsys) -> None:
    lines = _err(["status", "alpha", "--root", str(_noisy(fleet_dir))], capsys)
    assert len(lines) == 1 and "2 discovery warning" in lines[0] and "--verbose" in lines[0]


@pytest.mark.parametrize(
    "argv", [["status", "alpha", "--verbose"], ["doctor"], ["audit"], ["projects"]]
)
def test_warnings_show_in_full_where_they_are_the_answer(
    fleet_dir: Path, capsys, argv: list[str]
) -> None:
    lines = _err([*argv, "--root", str(_noisy(fleet_dir))], capsys)
    assert sum("broken-" in x for x in lines) == 2


def test_audit_of_one_project_summarises(fleet_dir: Path, capsys) -> None:
    assert len(_err(["audit", "alpha", "--root", str(_noisy(fleet_dir))], capsys)) == 1


def test_an_empty_fleet_shows_its_warnings_in_full(tmp_path: Path, capsys) -> None:
    lines = _err(["status", "--fleet", str(tmp_path / "missing.yaml")], capsys)
    assert any("cannot read fleet file" in x for x in lines)


def test_status_of_a_project_shows_path_test_command_and_issues(fleet_dir: Path, capsys) -> None:
    project = make_project(fleet_dir, "alpha", tooling={"test": "just test"})
    main(["status", "alpha", "--root", str(fleet_dir)])
    out = capsys.readouterr().out
    assert f"path: {project.resolve()}" in out
    assert "test: just test" in out and "open issues: not read" in out


def test_status_json_of_a_project_adds_the_same(fleet_dir: Path, capsys) -> None:
    project = make_project(fleet_dir, "alpha")
    main(["status", "alpha", "--root", str(fleet_dir), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert (payload["path"], payload["test_command"], payload["open_issues"]) == (
        str(project.resolve()),
        None,
        None,
    )


def _with_origin(project: Path, url: str) -> None:
    git_init(project)
    subprocess.run(["git", "remote", "add", "origin", url], cwd=project, check=True)


def _fleet_of(fleet_dir: Path):
    return discover(FleetConfig(roots=(fleet_dir,)))


@pytest.mark.parametrize("asked", ["project-init", "Checkout"])
def test_a_project_answers_to_its_folder_name(fleet_dir: Path, asked: str) -> None:
    project = make_project(fleet_dir, "checkout")
    config = project / ".claude" / "config.yaml"
    config.write_text(config.read_text().replace('"checkout"', '"project-init"'))
    _with_origin(project, "https://github.com/example/yard.git")
    assert _fleet_of(fleet_dir).get(asked).name == "project-init"
    # `heal` and `deploy` act on what this returns: a remote's name could be anybody's repository.
    assert _fleet_of(fleet_dir).get("yard") is None


def test_the_old_name_of_this_project_still_finds_it(fleet_dir: Path) -> None:
    make_project(fleet_dir, "fleet")
    assert _fleet_of(fleet_dir).get("projects-orchestrator").name == "fleet"


def test_this_repos_own_descriptor_passes_the_vendored_schema() -> None:
    root = Path(__file__).resolve().parents[3]
    schema = root / "fixtures/deploy/scaffolder/schemas/descriptor.schema.json"
    config = yaml.safe_load((root / ".agents/config.yaml").read_text(encoding="utf-8"))
    validator = Draft7Validator(json.loads(schema.read_text(encoding="utf-8")))
    assert [e.message for e in validator.iter_errors(config)] == []
    assert config["project"]["name"] == "fleet"


def test_fetched_upstream_addresses_name_the_new_repository() -> None:
    assert project_init.UPSTREAM_REPO == "VytCepas/yard"
    assert "/VytCepas/yard/" in freshness.UPSTREAM_SCHEMA_URL
    assert "/VytCepas/yard/" in freshness.UPSTREAM_CONTRACT_URL
