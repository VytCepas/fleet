"""Scaffold drift and hook health against real trees."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest
from conftest import git_init, make_project, make_project_v2

from projects_orchestrator.__main__ import main
from projects_orchestrator.controller import ControllerContext, Intent, dispatch
from projects_orchestrator.descriptor import load_descriptor
from projects_orchestrator.drift import _load_accepted, compute_drift, hook_health
from projects_orchestrator.registry import FleetConfig

CONFIG_WITH_MANIFEST = """\
project:
  name: "{name}"
  project_init_version: 0.5.2
  project_init_contract_version: 1

scaffold:
  manifest: {{"README.md": "{readme_hash}"}}
"""


def _project_with_manifest(fleet_dir: Path, readme_text: str = "hello", tamper: bool = False):
    digest = hashlib.sha256(readme_text.encode()).hexdigest()
    project = make_project(
        fleet_dir,
        "alpha",
        config_text=CONFIG_WITH_MANIFEST.format(name="alpha", readme_hash=digest),
    )
    (project / "README.md").write_text(
        readme_text + ("tampered" if tamper else ""), encoding="utf-8"
    )
    return load_descriptor(project)


def test_compute_drift_clean_when_hashes_match(fleet_dir: Path) -> None:
    assert compute_drift(_project_with_manifest(fleet_dir)).status == "clean"


def test_compute_drift_detects_modified_file(fleet_dir: Path) -> None:
    report = compute_drift(_project_with_manifest(fleet_dir, tamper=True))
    assert report.modified == ("README.md",)


def test_compute_drift_detects_missing_file(fleet_dir: Path) -> None:
    descriptor = _project_with_manifest(fleet_dir)
    (descriptor.path / "README.md").unlink()
    assert compute_drift(descriptor).missing == ("README.md",)


def test_compute_drift_without_manifest_is_no_manifest(fleet_dir: Path) -> None:
    descriptor = load_descriptor(make_project(fleet_dir, "alpha"))
    assert compute_drift(descriptor).status == "no-manifest"


def test_drift_summary_counts_changes(fleet_dir: Path) -> None:
    report = compute_drift(_project_with_manifest(fleet_dir, tamper=True))
    assert report.summary == "1 file"


def test_drift_summary_clean_is_none(fleet_dir: Path) -> None:
    assert compute_drift(_project_with_manifest(fleet_dir)).summary == "none"


def test_drift_reports_unhashable_tracked_file_as_modified(fleet_dir: Path, monkeypatch) -> None:
    # A tracked file that exists but cannot be hashed (too large / unreadable)
    # must not be silently reported as clean — it cannot match its recorded SHA.
    import projects_orchestrator.drift as drift_mod

    descriptor = _project_with_manifest(fleet_dir)
    monkeypatch.setattr(drift_mod, "_sha256", lambda _path: None)
    report = compute_drift(descriptor)
    assert report.modified == ("README.md",)
    assert report.status == "drift"


def test_hook_health_no_hooks_dir_is_dash(fleet_dir: Path) -> None:
    descriptor = load_descriptor(make_project(fleet_dir, "alpha"))
    assert hook_health(descriptor) == "-"


def _with_hooks(fleet_dir: Path, install: bool):
    project = make_project(fleet_dir, "alpha")
    source = project / ".github" / "hooks"
    source.mkdir(parents=True)
    (source / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    if install:
        installed = project / ".git" / "hooks"
        installed.mkdir(parents=True)
        (installed / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    return load_descriptor(project)


def test_hook_health_installed_is_ok(fleet_dir: Path) -> None:
    assert hook_health(_with_hooks(fleet_dir, install=True)) == "ok"


def test_hook_health_uninstalled_is_missing(fleet_dir: Path) -> None:
    assert hook_health(_with_hooks(fleet_dir, install=False)) == "missing"


def test_hook_health_installed_but_older_than_tracked_is_stale(fleet_dir: Path) -> None:
    # #241: a merge updated .github/hooks and nothing re-installed it. Every
    # surface read green, and this read `ok`.
    descriptor = _with_hooks(fleet_dir, install=True)
    (descriptor.path / ".git" / "hooks" / "pre-commit").write_text(
        "#!/bin/sh\n# the unfixed gate\n", encoding="utf-8"
    )
    assert hook_health(descriptor) == "stale"


def test_hook_health_partial_outranks_stale(fleet_dir: Path) -> None:
    # One hook absent and the other old: the absent one is the bigger gap, and
    # both have the same remedy.
    descriptor = _with_hooks(fleet_dir, install=True)
    (descriptor.path / ".github" / "hooks" / "pre-push").write_text("#!/bin/sh\n", encoding="utf-8")
    (descriptor.path / ".git" / "hooks" / "pre-commit").write_text("old\n", encoding="utf-8")
    assert hook_health(load_descriptor(descriptor.path)) == "partial"


def test_hook_health_with_no_tracked_source_is_not_stale(fleet_dir: Path) -> None:
    # hooks.expected can name a hook that has no .github/hooks source; there is
    # nothing to compare, and an unknown is not evidence of staleness.
    project = make_project_v2(fleet_dir, "alpha")
    installed = project / ".git" / "hooks"
    installed.mkdir(parents=True)
    for name in ("pre-commit", "commit-msg"):
        (installed / name).write_text("anything\n", encoding="utf-8")
    assert not (project / ".github" / "hooks").exists()
    assert hook_health(load_descriptor(project)) == "ok"


def test_hook_health_uses_v2_expected_list(fleet_dir: Path) -> None:
    project = make_project_v2(fleet_dir, "alpha")
    installed = project / ".git" / "hooks"
    installed.mkdir(parents=True)
    (installed / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    assert hook_health(load_descriptor(project)) == "partial"


def test_hook_health_v2_all_expected_installed_is_ok(fleet_dir: Path) -> None:
    project = make_project_v2(fleet_dir, "alpha")
    installed = project / ".git" / "hooks"
    installed.mkdir(parents=True)
    for name in ("pre-commit", "commit-msg"):
        (installed / name).write_text("#!/bin/sh\n", encoding="utf-8")
    assert hook_health(load_descriptor(project)) == "ok"


def test_hook_health_sees_hooks_from_inside_a_worktree(fleet_dir: Path) -> None:
    """A worktree's hooks live in the main clone, and they DO fire there.

    Regression for the false negative measured 2026-09-05: every berth that was
    a git worktree reported ``missing`` while `git hook run commit-msg` in that
    same worktree rejected a bad message with exit 1. The cause was assuming
    ``<project>/.git`` is a directory; in a worktree it is a FILE pointing at an
    admin dir, and git resolves ``hooks`` to the shared common dir instead.

    Built on a REAL worktree rather than a hand-made ``.git`` file, because the
    thing under test is git's own layout — a fixture that invents the layout can
    only prove the fixture agrees with the code.
    """
    main = make_project(fleet_dir, "alpha")
    source = main / ".github" / "hooks"
    source.mkdir(parents=True)
    (source / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")
    git_init(main)
    installed = main / ".git" / "hooks"
    installed.mkdir(parents=True, exist_ok=True)
    (installed / "pre-commit").write_text("#!/bin/sh\n", encoding="utf-8")

    worktree = fleet_dir / "alpha-wt"
    subprocess.run(
        ["git", "-C", str(main), "worktree", "add", "-q", "-b", "wt", str(worktree)],
        check=True,
        capture_output=True,
    )
    assert (worktree / ".git").is_file(), "fixture is not a real worktree"

    descriptor = load_descriptor(worktree)
    assert descriptor is not None
    assert hook_health(descriptor) == "ok"


# --- accepted local edits (#352) ----------------------------------------------------


def _accepting(fleet_dir: Path, current: str, accepted_block: str):
    """A project whose README was scaffolded as `hello`, now holds `current`."""
    recorded = hashlib.sha256(b"hello").hexdigest()
    config = CONFIG_WITH_MANIFEST.format(name="alpha", readme_hash=recorded) + accepted_block
    project = make_project(fleet_dir, "alpha", config_text=config)
    (project / "README.md").write_text(current, encoding="utf-8")
    return load_descriptor(project)


def _accept(path: str, text: str) -> str:
    return f'\ndrift:\n  accepted:\n    {path}: "{hashlib.sha256(text.encode()).hexdigest()}"\n'


def test_an_accepted_edit_is_reported_apart_from_drift(fleet_dir: Path) -> None:
    report = compute_drift(_accepting(fleet_dir, "ours", _accept("README.md", "ours")))
    assert (report.status, report.modified, report.accepted) == ("clean", (), ("README.md",))
    assert report.summary == "none"


def test_an_accepted_file_edited_again_is_drift_again(fleet_dir: Path) -> None:
    report = compute_drift(_accepting(fleet_dir, "ours, edited", _accept("README.md", "ours")))
    assert (report.status, report.modified, report.accepted) == ("drift", ("README.md",), ())


def test_an_accepted_hash_may_be_written_in_upper_case(fleet_dir: Path) -> None:
    block = _accept("README.md", "ours")
    head, digest = block.rsplit(' "', 1)
    report = compute_drift(_accepting(fleet_dir, "ours", f'{head} "{digest.upper()}'))
    assert report.accepted == ("README.md",)


def test_accepting_content_does_not_excuse_a_deleted_file(fleet_dir: Path) -> None:
    descriptor = _accepting(fleet_dir, "ours", _accept("README.md", "ours"))
    (descriptor.path / "README.md").unlink()
    report = compute_drift(descriptor)
    assert (report.status, report.missing, report.accepted) == ("drift", ("README.md",), ())


def _row(row: str) -> str:
    return f"\ndrift:\n  accepted:\n    README.md: {row}\n"


_OURS = hashlib.sha256(b"ours").hexdigest()


def test_a_row_with_a_reason_accepts_the_same_content(fleet_dir: Path) -> None:
    block = _row(f'{{sha256: {_OURS}, reason: "our own text"}}')
    report = compute_drift(_accepting(fleet_dir, "ours", block))
    assert (report.status, report.modified, report.accepted) == ("clean", (), ("README.md",))


def test_a_row_with_a_reason_is_drift_again_after_another_edit(fleet_dir: Path) -> None:
    block = _row(f'{{sha256: {_OURS}, reason: "our own text"}}')
    report = compute_drift(_accepting(fleet_dir, "ours, edited", block))
    assert (report.status, report.modified, report.accepted) == ("drift", ("README.md",), ())


def test_an_unquoted_hash_of_digits_is_still_a_hash(tmp_path: Path) -> None:
    digits = "1234567890" * 6 + "1234"
    config = tmp_path / "config.yaml"
    config.write_text(f"drift:\n  accepted:\n    a: {digits}\n    b: {{sha256: {digits}}}\n")
    assert _load_accepted(config) == ({"a": digits, "b": digits}, set())


def test_a_deleted_row_accepts_a_file_that_is_gone(fleet_dir: Path) -> None:
    descriptor = _accepting(fleet_dir, "ours", _row('{deleted: true, reason: "not used here"}'))
    (descriptor.path / "README.md").unlink()
    report = compute_drift(descriptor)
    assert (report.status, report.missing, report.accepted) == ("clean", (), ("README.md",))


def test_a_deleted_row_does_not_excuse_a_folder_in_its_place(fleet_dir: Path) -> None:
    descriptor = _accepting(fleet_dir, "ours", _row('{deleted: true, reason: "not used here"}'))
    (descriptor.path / "README.md").unlink()
    (descriptor.path / "README.md").mkdir()
    report = compute_drift(descriptor)
    assert (report.status, report.missing, report.accepted) == ("drift", ("README.md",), ())


def test_a_text_file_with_windows_line_ends_matches_the_gate_s_hash(fleet_dir: Path) -> None:
    digest = hashlib.sha256(b"a\nb\n").hexdigest()
    descriptor = _accepting(fleet_dir, "", _row(f'{{sha256: {digest}, reason: "our own text"}}'))
    (descriptor.path / "README.md").write_bytes(b"a\r\nb\r\n")
    assert compute_drift(descriptor).accepted == ("README.md",)


def test_a_deleted_row_does_not_excuse_an_edit(fleet_dir: Path) -> None:
    block = _row('{deleted: true, reason: "not used here"}')
    report = compute_drift(_accepting(fleet_dir, "ours", block))
    assert (report.status, report.modified, report.accepted) == ("drift", ("README.md",), ())


def test_a_content_row_does_not_excuse_a_deleted_file(fleet_dir: Path) -> None:
    block = _row(f'{{sha256: {_OURS}, reason: "our own text"}}')
    descriptor = _accepting(fleet_dir, "ours", block)
    (descriptor.path / "README.md").unlink()
    report = compute_drift(descriptor)
    assert (report.status, report.missing, report.accepted) == ("drift", ("README.md",), ())


@pytest.mark.parametrize(
    "row",
    ["{deleted: false}", '{deleted: "true"}', "{deleted: 1}", "{reason: only words}", "null", "[]"],
)
def test_a_deletion_is_accepted_only_by_a_plain_true(fleet_dir: Path, row: str) -> None:
    descriptor = _accepting(fleet_dir, "ours", _row(row))
    (descriptor.path / "README.md").unlink()
    report = compute_drift(descriptor)
    assert (report.status, report.missing, report.accepted) == ("drift", ("README.md",), ())


@pytest.mark.parametrize(
    "block",
    [
        "\ndrift: true\n",
        "\ndrift:\n  accepted: [README.md]\n",
        "\ndrift:\n  accepted: {}\n",
        _row("{reason: only words}"),
        _row("{sha256: null, reason: no hash}"),
        _row(f"[{_OURS}]"),
    ],
    ids=["not-a-mapping", "paths-without-hashes", "empty", "no-hash", "null-hash", "a-list"],
)
def test_a_malformed_acceptance_accepts_nothing(fleet_dir: Path, block: str) -> None:
    report = compute_drift(_accepting(fleet_dir, "ours", block))
    assert (report.status, report.modified, report.accepted) == ("drift", ("README.md",), ())


def test_the_drift_verb_lists_accepted_files_and_exits_clean(fleet_dir: Path, capsys) -> None:
    _accepting(fleet_dir, "ours", _accept("README.md", "ours"))
    assert main(["drift", "--root", str(fleet_dir)]) == 0
    assert capsys.readouterr().out.splitlines() == ["alpha: none", "  accepted: README.md"]


def test_the_controller_drift_verb_lists_accepted_files(fleet_dir: Path) -> None:
    descriptor = _accepting(fleet_dir, "ours", _accept("README.md", "ours"))
    context = ControllerContext(FleetConfig(roots=(descriptor.path.parent,)))
    lines = list(dispatch(Intent(verb="drift"), context))
    assert lines == ["alpha: none", "  accepted: README.md"]
