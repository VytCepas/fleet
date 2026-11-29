"""``check.posture``: one test per verdict path, the register contract and the switch.

Every verdict is asserted on parsed structure (the report's verdict and evidence
fields, the exit code), never on a substring of rendered text alone.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import make_project
from posture_support import (
    git_project,
    github_routes,
    good_ruleset,
    refused,
    scripted_gh,
    write_register,
)

from projects_orchestrator import posture as posture_check
from projects_orchestrator.__main__ import main
from projects_orchestrator.descriptor import load_descriptor
from projects_orchestrator.posture import (
    EXCEPTED,
    FAIL,
    NOT_APPLICABLE,
    PASS,
    UNKNOWN,
    RegisterError,
    judge_project,
    load_register,
    resolve_register,
)


def _verdicts(report) -> dict[str, str]:
    return {r.id: r.verdict for r in report.results}


def _result(report, row_id: str):
    return next(r for r in report.results if r.id == row_id)


# --- the five verdict paths ------------------------------------------------------------------------------------


def test_a_satisfied_row_is_pass(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    (project.path / "renovate.json").write_text("{}", encoding="utf-8")
    register = load_register(write_register(tmp_path / "p.tsv", "config.renovate"))
    gh, _ = scripted_gh({})
    report = judge_project(project, register, gh)
    assert _verdicts(report) == {"config.renovate": PASS}
    assert report.needs_attention is False


def test_an_unmet_row_is_fail_and_carries_the_evidence(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    register = load_register(write_register(tmp_path / "p.tsv", "config.renovate"))
    gh, _ = scripted_gh({})
    report = judge_project(project, register, gh)
    result = _result(report, "config.renovate")
    assert (result.verdict, result.detail) == (FAIL, "no renovate.json or .github/renovate.json")
    assert report.needs_attention is True


def test_an_unreadable_github_answer_is_unknown_with_why_and_never_a_pass(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    register = load_register(write_register(tmp_path / "p.tsv", "github.ruleset"))
    routes = github_routes()
    routes["repos/acme/widget/rulesets"] = refused(403, "Upgrade to GitHub Pro to enable rulesets")
    gh, _ = scripted_gh(routes)
    report = judge_project(project, register, gh)
    result = _result(report, "github.ruleset")
    assert result.verdict == UNKNOWN
    assert "HTTP 403" in result.detail
    assert "Upgrade to GitHub Pro" in result.detail
    assert report.needs_attention is True
    assert report.counts[PASS] == 0


def test_a_recorded_exception_turns_a_fail_into_excepted_with_its_reason(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    (project.path / ".agents" / "posture-exceptions.tsv").write_text(
        "id\treason\nconfig.renovate\tdependencies are pinned by the vendor\n", encoding="utf-8"
    )
    register = load_register(write_register(tmp_path / "p.tsv", "config.renovate"))
    gh, _ = scripted_gh({})
    report = judge_project(project, register, gh)
    result = _result(report, "config.renovate")
    assert result.verdict == EXCEPTED
    assert result.detail == "dependencies are pinned by the vendor"
    assert result.underlying == "no renovate.json or .github/renovate.json"
    assert report.needs_attention is False
    # shown, never hidden:
    text = posture_check.render_text([report], register)
    assert "EXCEPTED" in text
    assert "dependencies are pinned by the vendor" in text


def test_an_exception_without_a_reason_does_not_apply(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    (project.path / ".agents" / "posture-exceptions.tsv").write_text(
        "config.renovate\t\n", encoding="utf-8"
    )
    register = load_register(write_register(tmp_path / "p.tsv", "config.renovate"))
    gh, _ = scripted_gh({})
    report = judge_project(project, register, gh)
    assert _result(report, "config.renovate").verdict == FAIL
    assert any("has no reason" in w for w in report.warnings)


def test_an_exception_never_turns_an_unknown_into_a_pass(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    (project.path / ".agents" / "posture-exceptions.tsv").write_text(
        "github.ruleset\tplan has no rulesets\n", encoding="utf-8"
    )
    register = load_register(write_register(tmp_path / "p.tsv", "github.ruleset"))
    gh, _ = scripted_gh({"repos/acme/widget": refused(403)})
    assert _result(judge_project(project, register, gh), "github.ruleset").verdict == UNKNOWN


def test_a_language_row_applies_only_where_the_language_is_present(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    register = load_register(write_register(tmp_path / "p.tsv", "node.eslint"))
    gh, _ = scripted_gh({})
    assert _verdicts(judge_project(project, register, gh)) == {"node.eslint": NOT_APPLICABLE}
    (project.path / "package.json").write_text("{}", encoding="utf-8")
    assert _verdicts(judge_project(project, register, gh)) == {"node.eslint": FAIL}


# --- the register: read, never copied, and loud when absent -----------------------------------------------------


def test_a_row_the_build_has_no_judge_for_is_unknown(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    path = write_register(
        tmp_path / "p.tsv", extra="brand.new-row\tall\tsomething new\tnobody yet\n"
    )
    gh, _ = scripted_gh({})
    result = _result(judge_project(project, load_register(path), gh), "brand.new-row")
    assert result.verdict == UNKNOWN
    assert "no judge" in result.detail


def test_the_register_text_moves_the_bar(tmp_path: Path) -> None:
    # The ruff row's rule list is read from the register, not carried here.
    project = git_project(tmp_path)
    (project.path / "pyproject.toml").write_text(
        '[tool.ruff.lint]\nselect = ["E", "F"]\n', encoding="utf-8"
    )
    gh, _ = scripted_gh({})

    def verdict(rule_list: str) -> str:
        row = f"python.ruff\tpython\tselects at least ({rule_list})\tpyproject\n"
        path = tmp_path / "p.tsv"
        path.write_text(row, encoding="utf-8")
        return _result(judge_project(project, load_register(path), gh), "python.ruff").verdict

    assert verdict("E F") == PASS
    assert verdict("E F B") == FAIL


def test_a_missing_register_override_is_an_error() -> None:
    with pytest.raises(RegisterError, match="is not a file"):
        resolve_register(Path("/nonexistent/posture.tsv"), [])


def test_no_register_project_in_the_fleet_is_an_error_naming_the_override(tmp_path: Path) -> None:
    project = git_project(tmp_path, "alpha")
    with pytest.raises(RegisterError, match="--posture"):
        resolve_register(None, [project])


def test_the_register_project_without_the_file_is_an_error(tmp_path: Path) -> None:
    project = load_descriptor(make_project(tmp_path, "project-init"))
    assert project is not None
    with pytest.raises(RegisterError, match=r"contracts/posture\.tsv"):
        resolve_register(None, [project])


def test_the_register_is_read_from_the_register_projects_checkout(tmp_path: Path) -> None:
    project = load_descriptor(make_project(tmp_path, "project-init"))
    assert project is not None
    (project.path / "contracts").mkdir()
    write_register(project.path / "contracts" / "posture.tsv", "config.renovate")
    assert resolve_register(None, [project]) == project.path / "contracts" / "posture.tsv"


def test_a_register_with_no_rows_or_a_ragged_row_is_an_error(tmp_path: Path) -> None:
    empty = tmp_path / "empty.tsv"
    empty.write_text("# only comments\nid\tscope\trequirement\tdecided_by\n", encoding="utf-8")
    with pytest.raises(RegisterError, match="no rows"):
        load_register(empty)
    ragged = tmp_path / "ragged.tsv"
    ragged.write_text("a.b\tall\tonly three\n", encoding="utf-8")
    with pytest.raises(RegisterError, match="4 tab-separated"):
        load_register(ragged)


def test_the_cli_fails_loudly_with_no_register_and_never_passes(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha")
    assert main(["posture", "--root", str(fleet)]) == 2
    err = capsys.readouterr().err
    assert "check.posture" in err
    assert "--posture" in err
    assert main(["posture", "--root", str(fleet), "--json"]) == 2
    assert "error" in json.loads(capsys.readouterr().out)


# --- the command: exit codes, output, the switch ----------------------------------------------------------------


def test_the_cli_exits_one_on_fail_and_on_unknown_and_zero_on_clean(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    project = git_project(fleet, "alpha", origin=None)
    register = write_register(tmp_path / "p.tsv", "config.renovate")
    args = ["posture", "--root", str(fleet), "--posture", str(register)]
    assert main(args) == 1  # FAIL
    (project.path / "renovate.json").write_text("{}", encoding="utf-8")
    assert main(args) == 0  # PASS
    capsys.readouterr()
    codeowners = write_register(tmp_path / "q.tsv", "github.ruleset")
    assert (
        main(["posture", "--root", str(fleet), "--posture", str(codeowners)]) == 1
    )  # no origin: FAIL
    capsys.readouterr()


def test_the_cli_json_names_the_check_and_every_row(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha", origin=None)
    register = write_register(tmp_path / "p.tsv", "config.renovate", "github.codeowners")
    main(["posture", "--root", str(fleet), "--posture", str(register), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert doc["check"] == "check.posture"
    assert doc["rows"] == ["config.renovate", "github.codeowners"]
    project = doc["projects"][0]
    assert {r["id"]: r["verdict"] for r in project["rows"]} == {
        "config.renovate": "FAIL",
        "github.codeowners": "FAIL",
    }
    assert project["counts"]["FAIL"] == 2


def test_the_text_output_carries_the_check_id_and_the_off_switch(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha", origin=None)
    register = write_register(tmp_path / "p.tsv", "config.renovate")
    main(["posture", "--root", str(fleet), "--posture", str(register)])
    first = capsys.readouterr().out.splitlines()[0]
    assert first.startswith("check.posture:")
    assert "disabled_checks" in first
    assert "PO_DISABLED_CHECKS" in first


def test_fleet_yaml_disabled_checks_switches_it_off_and_says_so(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha", origin=None)
    fleet_file = tmp_path / "fleet.yaml"
    fleet_file.write_text(
        f"roots:\n  - {fleet}\ndisabled_checks:\n  - check.posture\n", encoding="utf-8"
    )
    # no register is supplied: a switched-off check does not even look for one
    assert main(["posture", "--fleet", str(fleet_file)]) == 0
    assert "check.posture: switched off" in capsys.readouterr().out
    assert main(["posture", "--fleet", str(fleet_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"check": "check.posture", "disabled": True}


def test_the_environment_switches_it_off(tmp_path: Path, capsys, monkeypatch) -> None:
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha", origin=None)
    monkeypatch.setenv(posture_check.DISABLE_ENV, "check.other, check.posture")
    assert main(["posture", "--root", str(fleet)]) == 0
    assert "switched off" in capsys.readouterr().out


def test_an_unknown_project_is_an_error(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha", origin=None)
    assert main(["posture", "nope", "--root", str(fleet)]) == 2
    assert "unknown project" in capsys.readouterr().err


def test_the_ruleset_row_reads_the_origins_repository_through_an_argument_list(
    tmp_path: Path,
) -> None:
    project = git_project(tmp_path, origin="https://user:secret@github.com/acme/widget.git")
    register = load_register(write_register(tmp_path / "p.tsv", "github.ruleset"))
    gh, calls = scripted_gh(github_routes())
    report = judge_project(project, register, gh)
    assert _result(report, "github.ruleset").verdict == PASS
    assert report.repo["slug"] == "acme/widget"
    assert calls  # the endpoints were read ...
    for args in calls:
        assert args[:3] == ["api", "--method", "GET"]  # ... read-only ...
        assert len(args) == 4  # ... as separate arguments, no flags that write
        assert "secret" not in " ".join(args)
    assert "secret" not in json.dumps(posture_check.to_json([report], register))


def test_a_ruleset_missing_a_requirement_is_fail_naming_it(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    register = load_register(write_register(tmp_path / "p.tsv", "github.ruleset"))
    weak = good_ruleset(rules=[{"type": "deletion"}])
    gh, _ = scripted_gh(github_routes(weak))
    result = _result(judge_project(project, register, gh), "github.ruleset")
    assert result.verdict == FAIL
    for gap in ("pull request with at least 1 approval", "threads resolved", "no force-push"):
        assert gap in result.detail
    assert "no deletion" not in result.detail
