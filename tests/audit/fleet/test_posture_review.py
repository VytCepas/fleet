"""Review findings on ``check.posture``, each pinned by a test that failed before its fix.

The rule behind all of them: a false PASS is the worst defect, so where the evidence is
ambiguous the verdict is FAIL or UNKNOWN, never PASS.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from posture_support import (
    git_project,
    github_routes,
    good_ruleset,
    ok,
    refused,
    scripted_gh,
    write_register,
)
from posture_support import judge as _judge
from posture_support import project as _project
from posture_support import workflow as _workflow
from posture_support import write as _write

from projects_orchestrator import posture as posture_check
from projects_orchestrator.__main__ import main
from projects_orchestrator.adapters.rulesets import FAIL, PASS, UNKNOWN, RepoFacts, judge_rulesets
from projects_orchestrator.registry import load_fleet_config

_PY = "the workflow files invoke them (ruff and mypy; cargo clippy)"
_NODE = "the workflow files invoke them (eslint and tsc; cargo clippy)"
_RUST = "the workflow files invoke them (cargo clippy)"
_CLIPPY = "clippy runs with warnings denied (-D warnings) and the pedantic group on"
_ESLINT = (
    "ESLint uses typescript-eslint strictTypeChecked and stylisticTypeChecked"
    " plus the security plugins"
)
_NODE_CONFIG = 'project:\n  name: "alpha"\nlanguage: javascript\n'
_FACTS = RepoFacts(host="github.com", owner="acme", repo="widget", default_branch="main")


@contextmanager
def _no_access(path: Path) -> Iterator[None]:
    """Make ``path`` unreadable for the block, then restore it."""
    mode = stat.S_IMODE(path.stat().st_mode)
    path.chmod(0)
    try:
        yield
    finally:
        path.chmod(mode)


# --- 1. a ruleset that excludes the default branch does not cover it ----------------------------------------------


@pytest.mark.parametrize("excluded", ["~DEFAULT_BRANCH", "~ALL", "refs/heads/main"])
def test_1_an_excluded_default_branch_is_not_covered(excluded: str) -> None:
    detail = good_ruleset(
        conditions={"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": [excluded]}}
    )
    gh, _ = scripted_gh(github_routes(detail))
    verdict, why = judge_rulesets(_FACTS, gh)
    assert (verdict, "covers main" in why) == (FAIL, True)


# --- 2. ci.lint-wired needs a real invocation --------------------------------------------------------------------


@pytest.mark.parametrize(
    "steps",
    [
        ["pip install ruff mypy"],
        ["ruff format --check .", "mypy --version"],
        ["echo done # ruff check . and mypy src"],
        ["ruff check . || true", "mypy src || true"],
        ["ruff check . | tee out.txt", "mypy src | tee out2.txt"],
        ["ruff check . --exit-zero", "mypy"],
        ["ruff format --check .", "mypy src"],
        ["ruff check .", "mypy --version"],
    ],
    ids=[
        "install",
        "format-and-version",
        "comment",
        "or-true",
        "pipe-left",
        "exit-zero-and-no-target",
        "ruff-format-only",
        "mypy-version-only",
    ],
)
def test_2b_a_word_in_a_command_is_not_an_invocation(tmp_path: Path, steps: list[str]) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, *steps)
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == FAIL


def test_2b_a_steps_display_name_is_not_an_invocation(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _write(
        project,
        ".github/workflows/ci.yml",
        "on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n"
        "      - name: ruff check . then mypy src\n        run: echo hi\n",
    )
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == FAIL


def test_2b_a_step_that_may_not_fail_does_not_gate(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _write(
        project,
        ".github/workflows/ci.yml",
        "on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n"
        "      - run: ruff check .\n        continue-on-error: true\n"
        "      - run: mypy src\n        continue-on-error: true\n",
    )
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == FAIL


@pytest.mark.parametrize(
    "steps",
    [
        ["uv run ruff check .", "python -m mypy src"],
        ["ruff check . && mypy src"],
        ["PYTHONPATH=src .venv/bin/ruff check src", "uv run --with pytest mypy -p pkg"],
    ],
)
def test_2_a_real_invocation_counts_however_it_is_launched(
    tmp_path: Path, steps: list[str]
) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, *steps)
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == PASS


def test_2a_a_dev_dependency_is_not_a_run(tmp_path: Path) -> None:
    project = _project(tmp_path, _NODE_CONFIG)
    _write(
        project,
        "package.json",
        '{"devDependencies": {"eslint": "9", "typescript": "5"}, "scripts": {"test": "echo ok"}}',
    )
    _workflow(project, "npm test")
    verdict, why = _judge("ci.lint-wired", project, decided_by=_NODE)
    assert (verdict, "node: eslint" in why, "node: tsc" in why) == (FAIL, True, True)


def test_2a_a_package_script_the_workflow_calls_is_followed(tmp_path: Path) -> None:
    project = _project(tmp_path, _NODE_CONFIG)
    _write(
        project,
        "package.json",
        '{"scripts": {"lint": "eslint . && npm run types", "types": "tsc --noEmit"}}',
    )
    _workflow(project, "npm run lint")
    assert _judge("ci.lint-wired", project, decided_by=_NODE)[0] == PASS


def test_2a_a_makefile_variable_is_not_a_run_but_a_target_is(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _write(project, "Makefile", "RUFF = ruff\nci: lint\n\tmypy src\nlint:\n\t$(RUFF) check .\n")
    _workflow(project, "make ci")
    verdict, why = _judge("ci.lint-wired", project, decided_by=_PY)
    assert (verdict, "python: ruff" in why, "python: mypy" in why) == (FAIL, True, False)
    _write(project, "Makefile", "ci: lint\n\tmypy src\nlint:\n\truff check .\n")
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == PASS


def test_2a_a_justfile_recipe_with_dependencies_and_a_script_are_followed(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _write(
        project,
        "justfile",
        "ci: lint types\n    echo done\nlint:\n    ruff check .\ntypes:\n    sh scripts/t.sh\n",
    )
    _write(project, "scripts/t.sh", "#!/bin/sh\nmypy src\n")
    _workflow(project, "just ci")
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == PASS


def test_2_a_runner_this_check_cannot_read_makes_a_missing_tool_unknown(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, "tox")
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == UNKNOWN


def test_2_a_workflow_that_does_not_parse_makes_a_missing_tool_unknown(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _write(project, ".github/workflows/ci.yml", "jobs: [unclosed\n")
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == UNKNOWN


# --- 3 and 9. rust.clippy: allow is not on, and a task runner is followed ---------------------------------------


def test_3_pedantic_allowed_in_cargo_or_in_the_command_is_not_on(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "Cargo.toml", '[lints.clippy]\npedantic = "allow"\n')
    _workflow(project, "cargo clippy -- -D warnings")
    verdict, why = _judge("rust.clippy", project, _CLIPPY)
    assert (verdict, why) == (FAIL, "the pedantic group is not on")
    _write(project, "Cargo.toml", "[package]\nname = 'x'\n")
    _workflow(project, "cargo clippy -- -D warnings -A clippy::pedantic")
    assert _judge("rust.clippy", project, _CLIPPY)[0] == FAIL
    _workflow(project, "cargo clippy -- -D warnings -W clippy::pedantic -A warnings")
    assert _judge("rust.clippy", project, _CLIPPY)[0] == FAIL


def test_3_pedantic_on_and_warnings_denied_by_command_or_cargo_pass(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "Cargo.toml", "[package]\nname = 'x'\n")
    _workflow(project, "cargo +nightly clippy --all-targets -- -D warnings -W clippy::pedantic")
    assert _judge("rust.clippy", project, _CLIPPY)[0] == PASS
    _write(
        project,
        "Cargo.toml",
        '[lints.clippy]\npedantic = { level = "warn", priority = -1 }\n[lints.rust]\nwarnings = "deny"\n',
    )
    _workflow(project, "cargo clippy")
    assert _judge("rust.clippy", project, _CLIPPY)[0] == PASS


def test_9_clippy_in_a_justfile_the_workflow_calls_is_found(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "Cargo.toml", "[package]\nname = 'x'\n")
    _write(project, "justfile", "lint:\n    cargo clippy -- -D warnings -W clippy::pedantic\n")
    _workflow(project, "just lint")
    assert _judge("rust.clippy", project, _CLIPPY)[0] == PASS
    _workflow(project, "echo no clippy here")
    assert _judge("rust.clippy", project, _CLIPPY)[0] == FAIL


def test_9_clippy_behind_a_runner_it_cannot_read_is_unknown_not_fail(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "Cargo.toml", "[package]\nname = 'x'\n")
    _workflow(project, "tox")
    assert _judge("rust.clippy", project, _CLIPPY)[0] == UNKNOWN


# --- 4. node.eslint reads the config, not its comments or its imports -------------------------------------------

_GOOD_CONFIG = """\
import tseslint from 'typescript-eslint';
import security from 'eslint-plugin-security';
export default tseslint.config(
  tseslint.configs.strictTypeChecked,
  ...tseslint.configs['stylisticTypeChecked'],
  security.configs.recommended,
);
"""


@pytest.mark.parametrize(
    "config",
    [
        "// tseslint.configs.strictTypeChecked, tseslint.configs.stylisticTypeChecked, security\n",
        "/* tseslint.configs.strictTypeChecked tseslint.configs.stylisticTypeChecked\n"
        " import security from 'eslint-plugin-security'; security.configs.recommended */\n",
        "export default ['strictTypeChecked', 'stylisticTypeChecked', 'security'];\n",
        _GOOD_CONFIG.replace("  security.configs.recommended,\n", ""),
        _GOOD_CONFIG.replace("tseslint.configs.strictTypeChecked", "tseslint.configs.strict"),
    ],
    ids=["line-comment", "block-comment", "strings-only", "unused-security-import", "other-preset"],
)
def test_4_names_in_comments_strings_or_unused_imports_are_not_a_config(
    tmp_path: Path, config: str
) -> None:
    project = _project(tmp_path)
    _write(project, "package.json", "{}")
    _write(project, "eslint.config.js", config)
    assert _judge("node.eslint", project, _ESLINT)[0] == FAIL


@pytest.mark.parametrize(
    "config",
    [
        _GOOD_CONFIG,
        "const security = require('eslint-plugin-security');\n"
        "module.exports = [tseslint.configs.strictTypeChecked, tseslint.configs.stylisticTypeChecked,"
        " security.configs.recommended];\n",
        '{"extends": ["plugin:@typescript-eslint/strict-type-checked",'
        ' "plugin:@typescript-eslint/stylistic-type-checked", "plugin:security/recommended"]}\n',
    ],
    ids=["flat", "require", "legacy-extends"],
)
def test_4_a_referenced_preset_and_a_used_security_plugin_pass(tmp_path: Path, config: str) -> None:
    project = _project(tmp_path)
    _write(project, "package.json", "{}")
    _write(
        project,
        "eslint.config.js" if "flat" in config or "tseslint" in config else ".eslintrc.json",
        config,
    )
    assert _judge("node.eslint", project, _ESLINT)[0] == PASS


# --- 5. a search that could not see everywhere cannot support a PASS --------------------------------------------


def test_5_an_unreadable_directory_makes_an_absence_unknown(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project.path / "hidden").mkdir()
    _write(project, "hidden/package.json", "{}")
    with _no_access(project.path / "hidden"):
        verdict, why = _judge("config.language", project)
    assert verdict == UNKNOWN
    assert "hidden" in why


def test_5_an_unreadable_directory_in_a_git_repository_is_also_stated(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    (project.path / "hidden").mkdir()
    _write(project, "hidden/go.mod", "module x\n")
    _write(project, "pyproject.toml", "")
    _workflow(project, "ruff check .", "mypy src")
    with _no_access(project.path / "hidden"):
        verdict, _ = _judge("config.language", project)
        ci_verdict, _ = _judge("ci.lint-wired", project, decided_by=_PY)
    assert verdict == UNKNOWN
    assert ci_verdict == UNKNOWN


def test_5_a_marker_deeper_than_the_old_cut_is_found(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    _write(project, "services/api/web/ui/package.json", "{}")
    verdict, why = _judge("config.language", project)
    assert verdict == FAIL
    assert "node (services/api/web/ui/package.json)" in why


def test_5_a_search_cut_short_outside_git_is_stated(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "a/b/c/d/e/package.json", "{}")
    verdict, why = _judge("config.language", project)
    assert verdict == UNKNOWN
    assert "not searched" in why


def test_5_a_marker_only_under_a_fixture_folder_is_a_stated_doubt(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    _write(project, "tests/fixtures/app/package.json", "{}")
    verdict, why = _judge("config.language", project)
    assert verdict == UNKNOWN
    assert "fixture-like" in why
    _write(project, "package.json", "{}")
    assert _judge("config.language", project)[0] == FAIL  # a real marker beside it: undeclared node


def test_5_a_language_row_is_not_na_when_the_scan_was_incomplete(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    _write(project, "tests/fixtures/app/package.json", "{}")
    assert _judge("node.eslint", project, _ESLINT, scope="node")[0] == UNKNOWN


# --- 6. hooks.installed compares or says it could not ------------------------------------------------------------


def _install(project_path: Path, name: str, tracked: str, installed: str, mode: int) -> Path:
    tracked_file = project_path / ".github" / "hooks" / name
    tracked_file.parent.mkdir(parents=True, exist_ok=True)
    tracked_file.write_text(tracked, encoding="utf-8")
    target = project_path / ".git" / "hooks" / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(installed, encoding="utf-8")
    target.chmod(mode)
    return target


def test_6_an_unreadable_installed_hook_is_unknown_not_current(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin=None)
    target = _install(project.path, "pre-commit", "#!/bin/sh\n", "#!/bin/sh\n", 0o755)
    with _no_access(target):
        verdict, why = _judge("hooks.installed", project)
    assert (verdict, "pre-commit" in why) == (UNKNOWN, True)


def test_6_an_unreadable_hooks_source_folder_is_unknown_not_ships_none(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin=None)
    _install(project.path, "pre-commit", "#!/bin/sh\n", "#!/bin/sh\n", 0o755)
    with _no_access(project.path / ".github" / "hooks"):
        verdict, why = _judge("hooks.installed", project)
    assert (verdict, "could not be read" in why) == (UNKNOWN, True)


def test_6_an_installed_hook_git_would_not_run_is_a_fail(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin=None)
    _install(project.path, "pre-commit", "#!/bin/sh\n", "#!/bin/sh\n", 0o644)
    verdict, why = _judge("hooks.installed", project)
    assert (verdict, "not executable" in why) == (FAIL, True)


def test_6_a_current_executable_hook_passes_and_a_changed_one_fails(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin=None)
    _install(project.path, "pre-commit", "#!/bin/sh\n", "#!/bin/sh\n", 0o755)
    assert _judge("hooks.installed", project)[0] == PASS
    _install(project.path, "pre-commit", "#!/bin/sh\n# new\n", "#!/bin/sh\n", 0o755)
    assert _judge("hooks.installed", project)[0] == FAIL


# --- 7. a tool dropped from the register row is not silently unjudged -------------------------------------------


def test_7_a_tool_the_row_no_longer_names_makes_the_row_unknown(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, "ruff check .", "mypy src")
    assert (
        _judge("ci.lint-wired", project, decided_by="the workflow files invoke ruff")[0] == UNKNOWN
    )
    verdict, why = _judge("ci.lint-wired", project, decided_by=_PY)
    assert verdict == PASS
    assert "mypy" in why


# --- 8. the union of rulesets, as GitHub enforces it -------------------------------------------------------------


def _two_rulesets(second_bypass: list[dict[str, object]]) -> tuple[object, list[list[str]]]:
    first = good_ruleset(
        id=1,
        name="reviews",
        rules=[
            r
            for r in good_ruleset()["rules"]
            if r["type"] in {"pull_request", "required_status_checks"}
        ],
    )
    second = good_ruleset(
        id=2,
        name="history",
        bypass_actors=second_bypass,
        rules=[{"type": "non_fast_forward"}, {"type": "deletion"}],
    )
    routes = github_routes(first)
    routes["repos/acme/widget/rulesets"] = ok(
        [
            {"id": d["id"], "name": d["name"], "target": "branch", "enforcement": "active"}
            for d in (first, second)
        ]
    )
    routes["repos/acme/widget/rulesets/2"] = ok(second)
    return scripted_gh(routes)


def test_8_rules_split_over_rulesets_pass_when_every_contributor_binds_everyone() -> None:
    gh, _ = _two_rulesets([])
    verdict, why = judge_rulesets(_FACTS, gh)
    assert verdict == PASS
    assert "'reviews'" in why
    assert "'history'" in why


def test_8_a_contributing_ruleset_with_a_bypass_actor_does_not_count() -> None:
    gh, _ = _two_rulesets(
        [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}]
    )
    verdict, why = judge_rulesets(_FACTS, gh)
    assert verdict == FAIL
    assert "no force-push only in ruleset 'history', which has bypass actors" in why


# --- 10. UNKNOWN exits 1 -----------------------------------------------------------------------------------------


def test_10_an_unknown_row_alone_makes_the_command_exit_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha")
    register = write_register(tmp_path / "p.tsv", "github.ruleset")
    gh, _ = scripted_gh({"repos/acme/widget": refused(403, "Resource not accessible")})
    real = posture_check.posture
    monkeypatch.setattr(posture_check, "posture", lambda d, r: real(d, r, gh))
    assert main(["posture", "--root", str(fleet), "--posture", str(register)]) == 1
    out = capsys.readouterr().out
    assert "1 UNKNOWN" in out
    assert "FAIL" not in out.replace("UNKNOWN", "")


# --- 11. disabled_checks: a scalar works, anything else is said ---------------------------------------------------


def test_11_a_scalar_disabled_checks_is_accepted(tmp_path: Path) -> None:
    fleet_file = tmp_path / "fleet.yaml"
    fleet_file.write_text("disabled_checks: check.posture\n", encoding="utf-8")
    config = load_fleet_config(fleet_file)
    assert config.disabled_checks == ("check.posture",)
    assert config.warnings == ()


@pytest.mark.parametrize("value", ["{a: b}", "7", "[1, [2]]"])
def test_11_a_value_that_is_neither_text_nor_a_list_is_warned_about(
    tmp_path: Path, value: str
) -> None:
    fleet_file = tmp_path / "fleet.yaml"
    fleet_file.write_text(f"disabled_checks: {value}\n", encoding="utf-8")
    config = load_fleet_config(fleet_file)
    assert config.disabled_checks == ()
    assert any("disabled_checks" in w for w in config.warnings)


def test_11_the_scalar_switch_really_turns_the_command_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha", origin=None)
    fleet_file = tmp_path / "fleet.yaml"
    fleet_file.write_text(
        f"roots:\n  - {fleet}\ndisabled_checks: check.posture\n", encoding="utf-8"
    )
    assert main(["posture", "--fleet", str(fleet_file)]) == 0
    assert "switched off" in capsys.readouterr().out


def test_the_no_access_helper_really_blocks_reads(tmp_path: Path) -> None:
    """Guards the tests above: if chmod 0 did not block reads (a root run), they would prove nothing."""
    target = tmp_path / "f"
    target.write_text("x", encoding="utf-8")
    with _no_access(target):
        assert not os.access(target, os.R_OK)
    assert os.access(target, os.R_OK)


# --- found by the first whole-fleet run: multi-line run blocks ----------------------------------------------------


def _block_workflow(project, block: str) -> None:
    indented = "".join(f"          {line}\n" for line in block.splitlines())
    _write(
        project,
        ".github/workflows/ci.yml",
        f"on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n      - run: |\n{indented}",
    )


def test_a_heredoc_or_a_multi_line_string_is_text_not_commands(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _block_workflow(
        project,
        "cat <<EOF > notes.txt\nruff check .\nmypy src\nEOF\n"
        'gh pr comment --body "please run\nruff check . and\nmypy src"\n',
    )
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == FAIL


def test_a_block_with_loops_and_quoted_multi_line_strings_still_finds_the_real_commands(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _block_workflow(
        project,
        'missing=""\nfor dep in a "b@^5" c; do\n  [ -d "$dep" ] || missing="$missing $dep"\ndone\n'
        'echo "multi\nline"\nruff check .\nmypy src\n',
    )
    verdict, why = _judge("ci.lint-wired", project, decided_by=_PY)
    assert (verdict, why) == (PASS, "CI runs ruff, mypy")


def test_a_nested_governed_project_does_not_make_a_non_git_walk_incomplete(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "child/.agents/config.yaml", "project: {}\n")
    _write(project, "child/a/b/c/d/e/x.txt", "")
    assert _judge("config.language", project)[0] == PASS


def test_a_script_with_continuations_and_loops_is_read_as_a_whole(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _write(
        project,
        "scripts/lint.sh",
        '#!/bin/sh\nmissing=""; \\\nfor dep in a b; do\n  echo "$dep"\ndone\n'
        "ruff check . \\\n  --select E\nmypy src\n",
    )
    _workflow(project, "sh scripts/lint.sh")
    assert _judge("ci.lint-wired", project, decided_by=_PY) == (PASS, "CI runs ruff, mypy")


def test_a_shell_dash_c_string_is_analysed_as_commands(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, "sh -c 'ruff check . && mypy src'")
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == PASS
    _workflow(project, 'bash -c "pip install ruff mypy"')
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == FAIL


# --- 12, 13. `||` decides whether a command gates ------------------------------------------------------------------


@pytest.mark.parametrize(
    "steps",
    [
        ['ruff check . || echo "lint warnings only"', "mypy src || printf done"],
        ["ruff check . || exit 0", "mypy src || exit 0"],
        ["ruff check . || (echo hint)", "mypy src || notify-send hint"],
        ["ruff check . || { echo hint; }", "mypy src || :"],
    ],
    ids=["echo-printf", "exit-0", "subshell-and-command", "brace-group-and-colon"],
)
def test_12_an_or_branch_that_can_succeed_masks_the_failure(
    tmp_path: Path, steps: list[str]
) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, *steps)
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == FAIL


@pytest.mark.parametrize(
    "steps",
    [
        ["ruff check . || exit 1", "mypy src || exit 2"],
        ["ruff check . || false", "mypy src || exit"],
        ['ruff check . || { echo "fix lint"; exit 1; }', "mypy src || exit $?"],
    ],
    ids=["exit-nonzero", "false-and-bare-exit", "brace-group-with-exit"],
)
def test_13_an_or_branch_that_certainly_fails_keeps_the_command_gating(
    tmp_path: Path, steps: list[str]
) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, *steps)
    assert _judge("ci.lint-wired", project, decided_by=_PY)[0] == PASS


# --- 14. disabled_checks names only what a check reads --------------------------------------------------------------


def test_14_an_id_no_check_reads_is_warned_about_not_silently_accepted(tmp_path: Path) -> None:
    fleet_file = tmp_path / "fleet.yaml"
    fleet_file.write_text("disabled_checks: [check.posture, check.lint]\n", encoding="utf-8")
    config = load_fleet_config(fleet_file)
    assert config.disabled_checks == ("check.posture", "check.lint")
    warning = " ".join(config.warnings)
    assert "check.lint" in warning
    assert "names check.lint," in warning  # the valid id is not blamed


def test_14_the_environment_switch_warns_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fleet = tmp_path / "fleet"
    git_project(fleet, "alpha", origin=None)
    monkeypatch.setenv(posture_check.DISABLE_ENV, "check.lint")
    register = write_register(tmp_path / "p.tsv", "config.renovate")
    assert main(["posture", "--root", str(fleet), "--posture", str(register)]) == 1  # still on
    assert "check.lint" in capsys.readouterr().err


# --- 15. exit codes ---------------------------------------------------------------------------------------------------


def test_15_a_fleet_with_no_projects_is_exit_two_text_and_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(posture_check.DISABLE_ENV, raising=False)
    empty = tmp_path / "empty"
    empty.mkdir()
    register = write_register(tmp_path / "p.tsv", "config.renovate")
    args = ["posture", "--root", str(empty), "--posture", str(register)]
    assert main(args) == 2
    assert main([*args, "--json"]) == 2
    capsys.readouterr()
