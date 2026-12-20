"""deps: the fleet audit holds a project to a dependency updater that is configured AND acting (category ``deps``).

``gh`` is stubbed at the adapter's ``run_command`` seam; the files are real fixtures.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from conftest import make_project

from projects_orchestrator.adapters import updaters
from projects_orchestrator.audit import audit_project
from projects_orchestrator.descriptor import load_descriptor
from projects_orchestrator.runner import RunResult


def _gh(
    monkeypatch,
    *,
    bots: set[str] = frozenset(),
    down: bool = False,
    age_days: int = 400,
    shallow: bool = False,
) -> list[str]:
    """Stub ``gh``: a PR from each bot in ``bots`` exists; ``down`` makes every call fail."""
    seen: list[str] = []

    def fake(command: str, **_: object) -> RunResult:
        if command.startswith("git rev-parse"):
            return RunResult(command=command, returncode=0, stdout="true" if shallow else "false")
        if command.startswith("git log"):
            return RunResult(
                command=command, returncode=0, stdout=str(int(time.time()) - age_days * 86400)
            )
        seen.append(command)
        if down:
            return RunResult(command=command, returncode=1, stderr="no network")
        hit = any(f"--author {b} " in command for b in bots) and " pr list" in command
        return RunResult(
            command=command, returncode=0, stdout=json.dumps([{"number": 1}] if hit else [])
        )

    monkeypatch.setattr(updaters, "run_command", fake)
    return seen


def _deps(fleet_dir: Path):
    found = [
        f
        for f in audit_project(load_descriptor(fleet_dir / "alpha"), None).findings
        if f.category == "deps"
    ]
    assert len(found) in (
        1,
        2,
    )  # the updater finding, plus the cooldown one when an updater is configured
    return found[0]


def _cooldown(fleet_dir: Path):
    found = [
        f
        for f in audit_project(load_descriptor(fleet_dir / "alpha"), None).findings
        if f.category == "deps"
    ]
    return found[1:]


@pytest.fixture
def project(fleet_dir: Path) -> Path:
    return make_project(fleet_dir, "alpha", layout=".agents")


@pytest.mark.usefixtures("project")
def test_no_config_fails(fleet_dir, monkeypatch) -> None:
    seen = _gh(monkeypatch)
    finding = _deps(fleet_dir)
    assert (finding.severity, "no dependency updater" in finding.message) == ("fail", True)
    assert seen == []  # nothing to ask GitHub about


@pytest.mark.parametrize(
    ("relpath", "bot"),
    [
        ("renovate.json", "app/renovate"),
        (".github/renovate.json5", "app/renovate"),
        (".github/dependabot.yml", "app/dependabot"),
    ],
)
def test_config_and_active_bot_is_ok(fleet_dir, project, monkeypatch, relpath, bot) -> None:
    (project / relpath).parent.mkdir(parents=True, exist_ok=True)
    (project / relpath).write_text("{}", encoding="utf-8")
    _gh(monkeypatch, bots={bot})
    assert _deps(fleet_dir).severity == "ok"


def test_config_and_silent_bot_fails(fleet_dir, project, monkeypatch) -> None:
    (project / "renovate.json").write_text("{}", encoding="utf-8")
    _gh(monkeypatch)
    finding = _deps(fleet_dir)
    assert finding.severity == "fail"
    assert "App is not installed" in finding.message


def test_github_down_is_unchecked_not_a_pass(fleet_dir, project, monkeypatch) -> None:
    (project / "renovate.json").write_text("{}", encoding="utf-8")
    _gh(monkeypatch, down=True)
    assert _deps(fleet_dir).severity == "warn"


@pytest.mark.parametrize(("age", "severity"), [(3, "warn"), (400, "fail")])
def test_silent_bot_gets_a_grace_period_only_on_a_young_repo(
    fleet_dir, project, monkeypatch, age, severity
) -> None:
    (project / "renovate.json").write_text("{}", encoding="utf-8")
    _gh(monkeypatch, age_days=age)
    finding = _deps(fleet_dir)
    assert finding.severity == severity
    if severity == "warn":
        assert "under 14 days old" in finding.message


def test_shallow_clone_age_is_unknown_so_no_grace(fleet_dir, project, monkeypatch) -> None:
    (project / "renovate.json").write_text("{}", encoding="utf-8")
    _gh(
        monkeypatch, age_days=3, shallow=True
    )  # a shallow root looks young; it must not buy a grace
    assert _deps(fleet_dir).severity == "fail"


def test_grace_message_is_stable_across_days(fleet_dir, project, monkeypatch) -> None:
    (project / "renovate.json").write_text("{}", encoding="utf-8")
    _gh(monkeypatch, age_days=3)
    first = _deps(fleet_dir).message
    _gh(monkeypatch, age_days=4)
    assert _deps(fleet_dir).message == first  # the digest keys findings by message


_DEPENDABOT = "version: 2\nupdates:\n  - package-ecosystem: pip\n    directory: /\n    schedule:\n      interval: weekly\n{cd}"


def _dependabot(project: Path, cooldown: str) -> None:
    (project / ".github").mkdir(exist_ok=True)
    (project / ".github/dependabot.yml").write_text(
        _DEPENDABOT.format(cd=cooldown), encoding="utf-8"
    )


def test_dependabot_cooldown_long_enough_is_ok(fleet_dir, project, monkeypatch) -> None:
    _dependabot(project, "    cooldown:\n      default-days: 5\n")
    _gh(monkeypatch, bots={"app/dependabot"})
    (finding,) = _cooldown(fleet_dir)
    assert (finding.severity, "at least 3 days" in finding.message) == ("ok", True)


def test_dependabot_cooldown_too_short_warns(fleet_dir, project, monkeypatch) -> None:
    _dependabot(project, "    cooldown:\n      default-days: 1\n")
    _gh(monkeypatch, bots={"app/dependabot"})
    (finding,) = _cooldown(fleet_dir)
    assert finding.severity == "warn"
    assert ".github/dependabot.yml" in finding.message and "default-days" in finding.message
    assert "under 3 days" in finding.message


@pytest.mark.parametrize("cooldown", ["", "    cooldown:\n      semver-major-days: 10\n"])
def test_dependabot_unset_cooldown_is_the_vendor_default_and_clean(
    fleet_dir, project, monkeypatch, cooldown
) -> None:
    _dependabot(project, cooldown)  # Dependabot itself waits 3 days when none is set
    _gh(monkeypatch, bots={"app/dependabot"})
    (finding,) = _cooldown(fleet_dir)
    assert finding.severity == "ok"


def test_dependabot_explicit_one_day_warns(fleet_dir, project, monkeypatch) -> None:
    _dependabot(project, "    cooldown:\n      default-days: 1\n")
    _gh(monkeypatch, bots={"app/dependabot"})
    assert [f.severity for f in _cooldown(fleet_dir)] == ["warn"]


def test_dependabot_one_entry_too_short_warns(fleet_dir, project, monkeypatch) -> None:
    _dependabot(project, "    cooldown:\n      default-days: 7\n")
    extra = (
        "  - package-ecosystem: github-actions\n    directory: /\n"
        "    cooldown:\n      default-days: 1\n"
    )
    path = project / ".github/dependabot.yml"
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")
    _gh(monkeypatch, bots={"app/dependabot"})
    assert [f.severity for f in _cooldown(fleet_dir)] == ["warn"]


@pytest.mark.parametrize(
    ("body", "severity"),
    [
        ('{"minimumReleaseAge": "3 days"}', "ok"),
        ('{"packageRules": [{"minimumReleaseAge": "2 weeks"}]}', "ok"),
        ("{ minimumReleaseAge: '72 hours' }", "ok"),
        ('{"minimumReleaseAge": "1 day"}', "warn"),
        ('{"minimumReleaseAge": "12 hours"}', "warn"),
        ('{"extends": ["config:recommended"]}', "warn"),
        ('{"packageRules": [{"minimumReleaseAge": null}]}', "warn"),
        ("{ minimumReleaseAge: null }", "warn"),
    ],
)
def test_renovate_cooldown(fleet_dir, project, monkeypatch, body, severity) -> None:
    (project / "renovate.json5").write_text(body, encoding="utf-8")
    _gh(monkeypatch, bots={"app/renovate"})
    (finding,) = _cooldown(fleet_dir)
    assert finding.severity == severity
    if severity == "warn":
        assert "renovate.json5" in finding.message and "minimumReleaseAge" in finding.message


@pytest.mark.usefixtures("project")
def test_no_updater_gets_no_second_finding(fleet_dir, monkeypatch) -> None:
    _gh(monkeypatch)
    assert _deps(fleet_dir).severity == "fail"
    assert _cooldown(fleet_dir) == []
