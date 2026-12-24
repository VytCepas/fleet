"""Fleet upgrade planning: semver classification and composed rows."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import make_project

from projects_orchestrator.checks import CheckResult
from projects_orchestrator.descriptor import load_descriptor
from projects_orchestrator.upgrade import build_row, plan_status, plugin_status, upgrade_plan


def test_plan_status_ok_when_current() -> None:
    assert plan_status((0, 6, 0), (0, 6, 0)) == "ok"


def test_plan_status_outdated_when_behind() -> None:
    assert plan_status((0, 5, 2), (0, 6, 0)) == "outdated"


def test_plan_status_ahead_is_ok() -> None:
    assert plan_status((0, 7, 0), (0, 6, 0)) == "ok"


def test_plan_status_unknown_when_latest_missing() -> None:
    assert plan_status((0, 5, 2), None) == "unknown"


def test_plan_status_unknown_when_current_missing() -> None:
    assert plan_status(None, (0, 6, 0)) == "unknown"


def test_build_row_marks_outdated_project(fleet_dir: Path) -> None:
    make_project(fleet_dir, "alpha")  # scaffolded at 0.5.2
    row = build_row(load_descriptor(fleet_dir / "alpha"), (0, 6, 0))
    assert row.status == "outdated"


def test_build_row_reads_cached_pr_count(fleet_dir: Path) -> None:
    make_project(fleet_dir, "alpha")
    cached = {"prs": CheckResult(project="alpha", task="prs", status="ok", detail="2")}
    row = build_row(load_descriptor(fleet_dir / "alpha"), (0, 6, 0), cached)
    assert row.open_prs == "2"


def test_upgrade_plan_all_unknown_when_upstream_unknown(fleet_dir: Path) -> None:
    make_project(fleet_dir, "alpha")
    rows = upgrade_plan([load_descriptor(fleet_dir / "alpha")], None)
    assert rows[0].status == "unknown"


# --- the plugin payload against upstream's default branch (#212) ---------------------


def test_plugin_at_upstream_is_ok() -> None:
    assert plugin_status((0, 9, 20), (0, 9, 20)) == "ok"


def test_plugin_behind_upstream_is_behind() -> None:
    assert plugin_status((0, 9, 16), (0, 9, 20)) == "behind"


def test_plugin_ahead_of_upstream_is_ok() -> None:
    assert plugin_status((0, 9, 21), (0, 9, 20)) == "ok"


def test_plugin_is_unknown_never_ok_when_either_side_is_missing() -> None:
    assert plugin_status(None, (0, 9, 20)) == "unknown"
    assert plugin_status((0, 9, 20), None) == "unknown"


def test_build_row_reads_the_visible_plugin_version(fleet_dir: Path) -> None:
    project = make_project(
        fleet_dir,
        "alpha",
        config_text="project:\n  name: alpha\n  project_init_plugin_version: 0.8.5\n",
    )
    descriptor = load_descriptor(project)
    assert descriptor is not None
    row = build_row(descriptor, None, plugin_latest=(0, 9, 20))
    assert (row.plugin_version, row.plugin_latest, row.plugin_status) == (
        "0.8.5",
        "0.9.20",
        "behind",
    )


def test_the_scaffold_record_wins_over_a_frozen_visible_plugin_version(fleet_dir: Path) -> None:
    # Before project-init#1019 the visible field was frozen at render time while
    # `upgrade` kept the record current: 0.1.0 visible against 0.9.16 recorded.
    project = make_project(
        fleet_dir,
        "alpha",
        config_text=(
            "project:\n  name: alpha\n  project_init_plugin_version: 0.1.0\n"
            'scaffold:\n  variables: {"project_init_plugin_version": "0.9.16"}\n'
        ),
    )
    assert load_descriptor(project).project_init_plugin_version == "0.9.16"


def test_a_malformed_record_falls_back_to_the_visible_plugin_version(fleet_dir: Path) -> None:
    project = make_project(
        fleet_dir,
        "alpha",
        config_text=(
            "project:\n  name: alpha\n  project_init_plugin_version: 0.8.5\n"
            "scaffold:\n  variables: [not, a, mapping]\n"
        ),
    )
    assert load_descriptor(project).project_init_plugin_version == "0.8.5"


def test_a_project_recording_no_plugin_version_is_unknown(fleet_dir: Path) -> None:
    descriptor = load_descriptor(make_project(fleet_dir, "alpha"))
    assert descriptor is not None
    row = build_row(descriptor, None, plugin_latest=(0, 9, 20))
    assert (row.plugin_version, row.plugin_status) == ("-", "unknown")


# --- the template digest: same version, different templates (yard#995) ----------------


def _digest_project(fleet_dir: Path, name: str, digest: str | None, version: str = "1.2.2"):
    line = f'  project_init_digest: "{digest}"\n' if digest is not None else ""
    config = f"project:\n  name: {name}\n  project_init_version: {version}\n{line}"
    return load_descriptor(make_project(fleet_dir, name, config_text=config))


def _templates(rows) -> list[tuple[str, int, int]]:
    return [(r.template_status, r.template_differing, r.template_compared) for r in rows]


def test_repos_on_one_version_with_different_digests_read_differs(fleet_dir: Path) -> None:
    fleet = [
        _digest_project(fleet_dir, "alpha", "aaaaaaaaaaaa"),
        _digest_project(fleet_dir, "beta", "aaaaaaaaaaaa"),
        _digest_project(fleet_dir, "gamma", "bbbbbbbbbbbb"),
    ]
    rows = upgrade_plan(fleet, (1, 2, 2))
    assert _templates(rows) == [("differs", 1, 2), ("differs", 1, 2), ("differs", 2, 2)]
    assert rows[0].template_digest == "aaaaaaaaaaaa"


def test_repos_with_one_digest_read_same(fleet_dir: Path) -> None:
    fleet = [_digest_project(fleet_dir, name, "aaaaaaaaaaaa") for name in ("alpha", "beta")]
    assert _templates(upgrade_plan(fleet, (1, 2, 2))) == [("same", 0, 1), ("same", 0, 1)]


@pytest.mark.parametrize("missing", [None, ""], ids=["no-line", "empty"])
def test_a_repo_without_a_digest_is_unknown(fleet_dir: Path, missing: str | None) -> None:
    fleet = [
        _digest_project(fleet_dir, "alpha", missing),
        _digest_project(fleet_dir, "beta", "aaaaaaaaaaaa"),
        _digest_project(fleet_dir, "gamma", "aaaaaaaaaaaa"),
    ]
    row = upgrade_plan(fleet, (1, 2, 2))[0]
    assert (row.template_digest, row.template_status, row.template_compared) == ("-", "unknown", 0)


def test_a_digest_with_no_peer_on_its_version_is_unknown(fleet_dir: Path) -> None:
    fleet = [
        _digest_project(fleet_dir, "alpha", "aaaaaaaaaaaa"),
        _digest_project(fleet_dir, "beta", "aaaaaaaaaaaa", version="1.2.1"),
    ]
    assert _templates(upgrade_plan(fleet, (1, 2, 2))) == [("unknown", 0, 0)] * 2


def test_one_selected_project_is_still_compared_with_the_whole_fleet(fleet_dir: Path) -> None:
    alpha = _digest_project(fleet_dir, "alpha", "aaaaaaaaaaaa")
    beta = _digest_project(fleet_dir, "beta", "bbbbbbbbbbbb")
    assert _templates(upgrade_plan([alpha], (1, 2, 2), peers=[alpha, beta])) == [("differs", 1, 1)]


def test_the_scaffold_record_wins_over_the_visible_digest(fleet_dir: Path) -> None:
    project = make_project(
        fleet_dir,
        "alpha",
        config_text=(
            'project:\n  name: alpha\n  project_init_digest: "aaaaaaaaaaaa"\n'
            'scaffold:\n  variables: {"project_init_digest": "bbbbbbbbbbbb"}\n'
        ),
    )
    assert load_descriptor(project).project_init_digest == "bbbbbbbbbbbb"
