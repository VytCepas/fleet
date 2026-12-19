"""Dependency-updater adapter: is a bot configured AND actually acting on the repo.

A config file proves nothing on its own: Renovate and Dependabot only act once
their GitHub App is installed, and an uninstalled one leaves the repo silently
un-updated. The only evidence from outside is that the bot has opened a PR or
issue there. That question goes to ``gh`` through the shared timeout-bounded
runner (the same plumbing as :mod:`adapters.github`); ``gh`` resolves the repo
from the project's own remote, so no slug is parsed here.

Which file names and which bot login belong to which updater is data, in
:data:`UPDATERS`, and nowhere else.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from projects_orchestrator.descriptor import ProjectDescriptor
from projects_orchestrator.runner import run_command

ACTIVE = "active"
SILENT = "silent"
UNKNOWN = "unknown"

_log = logging.getLogger(__name__)

_GH_TIMEOUT = 20.0


@dataclass(frozen=True)
class Updater:
    """One dependency updater: how its config is spelled and who it acts as.

    Attributes:
        name: Display name.
        configs: Repo-relative config paths whose presence means "configured".
        author: ``gh --author`` login of the bot's GitHub App.
    """

    name: str
    configs: tuple[str, ...]
    author: str


UPDATERS: tuple[Updater, ...] = (
    Updater(
        "renovate",
        (
            "renovate.json",
            "renovate.json5",
            ".renovaterc",
            ".renovaterc.json",
            ".github/renovate.json",
            ".github/renovate.json5",
        ),
        "app/renovate",
    ),
    Updater("dependabot", (".github/dependabot.yml", ".github/dependabot.yaml"), "app/dependabot"),
)

# A newborn repo's bot has had no chance to act yet: silent inside this many days is a warn, not a fail.
GRACE_DAYS = 14

# A PR or an issue from the bot both prove the App is installed.
_NOUNS = ("pr", "issue")


def configured_updaters(root: Path) -> list[Updater]:
    """Return the updaters whose config file exists under ``root``."""
    return [u for u in UPDATERS if any((root / rel).is_file() for rel in u.configs)]


def _has_activity(updater: Updater, descriptor: ProjectDescriptor) -> bool | None:
    """Whether the bot ever opened a PR or issue; ``None`` when GitHub cannot say."""
    for noun in _NOUNS:
        result = run_command(
            f"gh {noun} list --state all --author {updater.author} --limit 1 --json number",
            cwd=descriptor.path,
            timeout=_GH_TIMEOUT,
        )
        try:
            rows = json.loads(result.stdout) if result.ok else None
        except ValueError as exc:
            _log.debug("unparseable gh output for %s: %r", updater.name, exc)
            rows = None
        if not isinstance(rows, list):
            return None
        if rows:
            return True
    return False


def updater_state(descriptor: ProjectDescriptor) -> tuple[str, list[Updater]]:
    """Classify a project's updater: ``(state, configured updaters)``; never raises.

    State is ``none`` (no config), ``active`` (some configured bot has acted),
    ``silent`` (configured, no bot activity) or ``unknown`` (GitHub unreachable,
    never a pass).
    """
    configured = configured_updaters(descriptor.path)
    if not configured:
        return "none", []
    answers = [_has_activity(u, descriptor) for u in configured]
    if any(a is True for a in answers):
        return ACTIVE, configured
    if any(a is None for a in answers):
        return UNKNOWN, configured
    return SILENT, configured


def repo_age_days(descriptor: ProjectDescriptor) -> int | None:
    """Whole days since the repo's first commit; ``None`` when git cannot say.

    A shallow clone reports its boundary commit as a root, so the age would read young: unknown, not young.
    """
    shallow = run_command(
        "git rev-parse --is-shallow-repository", cwd=descriptor.path, timeout=_GH_TIMEOUT
    )
    if not shallow.ok or shallow.stdout.strip() != "false":
        return None
    result = run_command(
        "git log --max-parents=0 --format=%ct HEAD", cwd=descriptor.path, timeout=_GH_TIMEOUT
    )
    try:
        first = min(int(ln) for ln in result.stdout.split()) if result.ok else None
    except ValueError as exc:
        _log.debug("unparseable git log for %s: %r", descriptor.name, exc)
        first = None
    return None if first is None else max(0, int((time.time() - first) // 86400))
