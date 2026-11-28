"""The per-row judges: each reads one repository, each has a green and a red case."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from posture_support import git_project
from posture_support import judge as _judge
from posture_support import project as _project
from posture_support import workflow as _workflow
from posture_support import write as _write

from projects_orchestrator.descriptor import ProjectDescriptor
from projects_orchestrator.posture_judges import (
    FAIL,
    PASS,
    UNKNOWN,
    normalize_language,
)
from projects_orchestrator.posture_tree import detect_languages

_TSCONFIG_REQ = (
    "tsconfig compilerOptions (after extends) set strict, noUncheckedIndexedAccess,"
    " noImplicitReturns to true and allowUnreachableCode to false"
)
_RUFF_REQ = "ruff selects at least Yard's rule set (E F W I N UP B SIM D C901 PLR0912)"
_GOLANGCI_REQ = "golangci-lint enables at least Yard's linters (revive errcheck gosec)"


# --- config rows -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "verdict"),
    [("hard", PASS), ("advisory", FAIL), (None, FAIL)],
    ids=["hard", "advisory", "absent"],
)
def test_enforcement(tmp_path: Path, value: str | None, verdict: str) -> None:
    line = f"  enforcement: {value}\n" if value else ""
    project = _project(tmp_path, f'project:\n  name: "alpha"\n{line}')
    assert _judge("config.enforcement", project)[0] == verdict


def test_a_project_with_no_descriptor_file_fails_the_config_rows(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.config_path.unlink()
    verdict, why = _judge("config.enforcement", project)
    assert verdict == FAIL
    assert "no .agents/config.yaml" in why


def test_an_unparseable_descriptor_is_unknown_not_fail(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.config_path.write_text("project: [unclosed\n", encoding="utf-8")
    assert _judge("config.enforcement", project)[0] == UNKNOWN


@pytest.mark.parametrize(
    ("variables", "verdict"),
    [
        ('{"lifecycle_off": "", "lifecycle_tier": "github"}', PASS),
        ('{"lifecycle_off": "true", "lifecycle_tier": "github"}', FAIL),
        ('{"lifecycle_off": "", "lifecycle_tier": "none"}', FAIL),
        ("{}", FAIL),
    ],
)
def test_lifecycle(tmp_path: Path, variables: str, verdict: str) -> None:
    project = _project(tmp_path, f"scaffold:\n  variables: {variables}\n")
    assert _judge("config.lifecycle", project)[0] == verdict


def test_languages_in_the_tree_must_be_declared(tmp_path: Path) -> None:
    project = _project(tmp_path, 'language: python\nscaffold:\n  variables: {"node": ""}\n')
    _write(project, "pyproject.toml", "")
    assert _judge("config.language", project)[0] == PASS
    _write(project, "go.mod", "module x\n")
    verdict, why = _judge("config.language", project)
    assert verdict == FAIL
    assert "go (go.mod)" in why


def test_a_scaffold_variable_declares_a_language(tmp_path: Path) -> None:
    project = _project(tmp_path, 'scaffold:\n  variables: {"node": "true"}\n')
    _write(project, "package.json", "{}")
    assert _judge("config.language", project)[0] == PASS


def test_language_detection_skips_vendored_and_fixture_trees(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "node_modules/x/package.json", "{}")
    _write(project, "tests/fixtures/go.mod", "")
    _write(project, "sub/deeper/deepest/more/Cargo.toml", "")
    _write(project, "apps/web/package.json", "{}")
    assert detect_languages(project.path) == {"node": ["apps/web/package.json"]}


def test_a_nested_governed_project_is_not_part_of_its_parents_tree(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "child/.agents/config.yaml", "project: {}\n")
    _write(project, "child/package.json", "{}")
    assert detect_languages(project.path) == {}


def test_normalize_language() -> None:
    assert [normalize_language(x) for x in ("TypeScript", "golang", "none", None)] == [
        "node",
        "go",
        "",
        "",
    ]


# --- repository rows -------------------------------------------------------------------------------------------


def test_codeowners_and_renovate_are_found_in_their_places(tmp_path: Path) -> None:
    project = _project(tmp_path)
    assert _judge("github.codeowners", project)[0] == FAIL
    assert _judge("config.renovate", project)[0] == FAIL
    _write(project, "docs/CODEOWNERS", "* @x\n")
    _write(project, ".github/renovate.json", "{}")
    assert _judge("github.codeowners", project)[0] == PASS
    assert _judge("config.renovate", project)[0] == PASS


def test_hooks_installed_follows_hook_health(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin=None)
    assert _judge("hooks.installed", project)[0] == FAIL  # ships none
    _write(project, ".github/hooks/pre-commit", "#!/bin/sh\n")
    assert "missing" in _judge("hooks.installed", project)[1]
    _write(project, ".git/hooks/pre-commit", "#!/bin/sh\n")
    (project.path / ".git" / "hooks" / "pre-commit").chmod(0o755)
    assert _judge("hooks.installed", project)[0] == PASS


# --- CI wiring -------------------------------------------------------------------------------------------------

_LINT_DECIDED = "the workflow files invoke them (ruff and mypy; cargo clippy)"


def test_ci_must_invoke_the_linter_and_the_type_checker(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    assert _judge("ci.lint-wired", project, decided_by=_LINT_DECIDED)[0] == FAIL  # no workflows
    _workflow(project, "ruff check .")
    verdict, why = _judge("ci.lint-wired", project, decided_by=_LINT_DECIDED)
    assert (verdict, "python: mypy" in why) == (FAIL, True)
    _workflow(project, "ruff check .", "mypy src")
    assert _judge("ci.lint-wired", project, decided_by=_LINT_DECIDED)[0] == PASS


def test_a_tool_named_only_in_a_comment_is_not_wired(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, "echo hi")
    _write(
        project,
        ".github/workflows/ci.yml",
        "# ruff check . and mypy src\n" + (project.path / ".github/workflows/ci.yml").read_text(),
    )
    assert _judge("ci.lint-wired", project, decided_by=_LINT_DECIDED)[0] == FAIL


def test_a_workflow_that_calls_a_runner_is_judged_by_the_runner_file(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _workflow(project, "just ci")
    _write(project, "justfile", "ci:\n    ruff check .\n    mypy src\n")
    verdict, _ = _judge("ci.lint-wired", project, decided_by=_LINT_DECIDED)
    assert verdict == PASS


def test_a_reusable_workflow_hides_the_invocations_so_it_is_unknown(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    _write(
        project,
        ".github/workflows/ci.yml",
        "on: push\njobs:\n  lint:\n    uses: acme/shared/.github/workflows/lint.yml@v1\n",
    )
    assert _judge("ci.lint-wired", project, decided_by=_LINT_DECIDED)[0] == UNKNOWN


# --- node ------------------------------------------------------------------------------------------------------

_STRICT = {
    "strict": True,
    "noUncheckedIndexedAccess": True,
    "noImplicitReturns": True,
    "allowUnreachableCode": False,
}


def test_tsconfig_flags_are_read_from_the_register_and_followed_through_extends(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path)
    _write(project, "package.json", "{}")
    _write(project, "tsconfig.base.json", json.dumps({"compilerOptions": _STRICT}))
    _write(project, "tsconfig.json", '{\n  // jsonc comment\n  "extends": "./tsconfig.base",\n}\n')
    assert _judge("node.tsconfig", project, _TSCONFIG_REQ)[0] == PASS
    _write(
        project,
        "tsconfig.base.json",
        json.dumps({"compilerOptions": {**_STRICT, "strict": False}}),
    )
    verdict, why = _judge("node.tsconfig", project, _TSCONFIG_REQ)
    assert verdict == FAIL
    assert "strict is False" in why


def test_tsconfig_that_is_unset_or_unextendable_is_not_a_pass(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "package.json", "{}")
    _write(project, "tsconfig.json", '{"extends": "@acme/strictest/tsconfig.json"}')
    assert _judge("node.tsconfig", project, _TSCONFIG_REQ)[0] == UNKNOWN
    _write(project, "tsconfig.json", "{not json")
    assert _judge("node.tsconfig", project, _TSCONFIG_REQ)[0] == UNKNOWN
    (project.path / "tsconfig.json").unlink()
    assert _judge("node.tsconfig", project, _TSCONFIG_REQ)[0] == FAIL


def test_a_solution_style_tsconfig_is_judged_by_what_it_references(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "package.json", "{}")
    _write(
        project, "tsconfig.json", '{"files": [], "references": [{"path": "./tsconfig.app.json"}]}'
    )
    _write(project, "tsconfig.app.json", json.dumps({"compilerOptions": _STRICT}))
    assert _judge("node.tsconfig", project, _TSCONFIG_REQ)[0] == PASS


def test_a_register_row_whose_flag_list_cannot_be_read_is_unknown(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "package.json", "{}")
    assert _judge("node.tsconfig", project, "be strict, somehow")[0] == UNKNOWN


def test_eslint_must_name_the_presets_the_register_names(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "package.json", "{}")
    requirement = (
        "ESLint uses typescript-eslint strictTypeChecked and stylisticTypeChecked"
        " plus the security plugins"
    )
    assert _judge("node.eslint", project, requirement)[0] == FAIL  # no config
    _write(project, "eslint.config.js", "export default [...tseslint.configs.strictTypeChecked]")
    verdict, why = _judge("node.eslint", project, requirement)
    assert verdict == FAIL
    assert "stylisticTypeChecked" in why
    assert "strictTypeChecked" not in why.replace("stylisticTypeChecked", "")
    _write(
        project,
        "eslint.config.js",
        "import security from 'eslint-plugin-security';\n"
        "export default [tseslint.configs.strictTypeChecked,"
        " tseslint.configs.stylisticTypeChecked, security.configs.recommended];\n",
    )
    assert _judge("node.eslint", project, requirement)[0] == PASS


# --- python ----------------------------------------------------------------------------------------------------


def _select(project: ProjectDescriptor, toml_body: str) -> None:
    _write(project, "ruff.toml", toml_body)


def test_ruff_rule_selection_is_covered_by_prefix_and_all(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    assert _judge("python.ruff", project, _RUFF_REQ)[0] == FAIL  # no configuration
    full = '"E", "F", "W", "I", "N", "UP", "B", "SIM", "D", "C901"'
    _select(project, f'[lint]\nselect = [{full}, "PLR0912"]\n')
    assert _judge("python.ruff", project, _RUFF_REQ)[0] == PASS
    _select(project, f'[lint]\nselect = [{full}, "PLR"]\n')
    assert _judge("python.ruff", project, _RUFF_REQ)[0] == PASS  # PLR covers PLR0912
    _select(project, '[lint]\nselect = ["E", "F"]\n')
    verdict, why = _judge("python.ruff", project, _RUFF_REQ)
    assert verdict == FAIL
    assert "not selected" in why
    _select(project, '[lint]\nselect = ["ALL"]\nignore = ["D"]\n')
    verdict, why = _judge("python.ruff", project, _RUFF_REQ)
    assert (verdict, "ignored: D" in why) == (FAIL, True)
    _select(project, '[lint]\nselect = ["ALL"]\nignore = ["E501"]\n')
    assert _judge("python.ruff", project, _RUFF_REQ)[0] == PASS


def test_ruff_in_pyproject_and_extend_select_count(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(
        project,
        "pyproject.toml",
        '[tool.ruff.lint]\nselect = ["E", "F", "W"]\n'
        'extend-select = ["I", "N", "UP", "B", "SIM", "D", "C901", "PLR0912"]\n',
    )
    assert _judge("python.ruff", project, _RUFF_REQ)[0] == PASS


def test_mypy_must_be_strict(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "pyproject.toml", "")
    assert _judge("python.mypy", project)[0] == FAIL
    _write(project, "mypy.ini", "[mypy]\nstrict = False\n")
    assert _judge("python.mypy", project)[0] == FAIL
    _write(project, "mypy.ini", "[mypy]\nstrict = True\n")
    assert _judge("python.mypy", project)[0] == PASS
    (project.path / "mypy.ini").unlink()
    _write(project, "pyproject.toml", "[tool.mypy]\nstrict = true\n")
    assert _judge("python.mypy", project)[0] == PASS


# --- go and rust -----------------------------------------------------------------------------------------------


def test_golangci_enabled_set_counts_defaults_enable_and_disable(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "go.mod", "module x\n")
    assert _judge("go.golangci", project, _GOLANGCI_REQ)[0] == FAIL  # no file
    _write(project, ".golangci.yml", "linters:\n  enable: [revive, gosec]\n")
    assert _judge("go.golangci", project, _GOLANGCI_REQ)[0] == PASS  # errcheck is a default
    _write(project, ".golangci.yml", "linters:\n  enable: [revive]\n")
    verdict, why = _judge("go.golangci", project, _GOLANGCI_REQ)
    assert (verdict, "gosec" in why) == (FAIL, True)
    _write(
        project, ".golangci.yml", 'version: "2"\nlinters:\n  default: all\n  disable: [revive]\n'
    )
    assert _judge("go.golangci", project, _GOLANGCI_REQ)[0] == FAIL
    _write(
        project,
        ".golangci.yml",
        'version: "2"\nlinters:\n  default: none\n  enable: [revive, errcheck, gosec]\n',
    )
    assert _judge("go.golangci", project, _GOLANGCI_REQ)[0] == PASS


def test_clippy_needs_denied_warnings_and_pedantic(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _write(project, "Cargo.toml", "[package]\nname = 'x'\n")
    requirement = "clippy runs with warnings denied (-D warnings) and the pedantic group on"
    assert _judge("rust.clippy", project, requirement)[0] == FAIL
    _workflow(project, "cargo clippy -- -D warnings")
    verdict, why = _judge("rust.clippy", project, requirement)
    assert (verdict, why) == (FAIL, "the pedantic group is not on")
    _write(project, "Cargo.toml", "[lints.clippy]\npedantic = { level = 'warn', priority = -1 }\n")
    assert _judge("rust.clippy", project, requirement)[0] == PASS
