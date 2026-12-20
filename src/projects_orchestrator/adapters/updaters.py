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
import re
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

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

# An updater that merges a release the minute it is published takes a compromised release: its config must
# hold new releases back at least this many days.
COOLDOWN_DAYS = 3

# Dependabot's own cooldown when a config sets none (GitHub docs, dependabot-options-reference.md, `cooldown`).
DEPENDABOT_DEFAULT_COOLDOWN_DAYS = 3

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


_DURATION_RE = re.compile(
    r"""["']?minimumReleaseAge["']?\s*:\s*["']?\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)"""
)
_UNIT_DAYS = (("min", 1 / 1440), ("h", 1 / 24), ("d", 1.0), ("w", 7.0), ("mo", 30.0), ("y", 365.0))


def _first_file(root: Path, updater: Updater) -> str | None:
    """The first of the updater's config paths that exists under ``root``."""
    return next((rel for rel in updater.configs if (root / rel).is_file()), None)


def _renovate_cooldown(text: str) -> float | None:
    """Days of the shortest ``minimumReleaseAge`` in a Renovate config (JSON/JSON5 text); ``None`` when unset.

    Renovate spells it as a duration string (``"3 days"``, ``"72 hours"``); a bare number is read as days.
    """
    found: list[float] = []
    for number, unit in _DURATION_RE.findall(text):
        per = next((d for prefix, d in _UNIT_DAYS if unit.lower().startswith(prefix)), 1.0)
        found.append(float(number) * per)
    return min(found) if found else None


def _dependabot_cooldown(text: str) -> float | None:
    """Effective days of the shortest cooldown across the ``updates`` entries; ``None`` if the config lists none.

    An entry's explicit ``cooldown.default-days`` wins; without one Dependabot itself waits its vendor default.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        _log.debug("unparseable dependabot config: %r", exc)
        return None
    updates = data.get("updates") if isinstance(data, dict) else None
    if not isinstance(updates, list) or not updates:
        return None
    days: list[float] = []
    for entry in updates:
        cooldown = entry.get("cooldown") if isinstance(entry, dict) else None
        value = cooldown.get("default-days") if isinstance(cooldown, dict) else None
        if isinstance(value, int | float) and not isinstance(value, bool):
            days.append(float(value))
        else:
            days.append(float(DEPENDABOT_DEFAULT_COOLDOWN_DAYS))
    return min(days)


def cooldown_gaps(root: Path, configured: list[Updater], minimum: int = COOLDOWN_DAYS) -> list[str]:
    """One sentence per configured updater whose config holds releases back less than ``minimum`` days (never raises).

    Each sentence names the file and the key to add, so it is the finding's detail as it stands.
    """
    gaps: list[str] = []
    for updater in configured:
        rel = _first_file(root, updater)
        if rel is None:
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            _log.debug("unreadable %s: %r", rel, exc)
            text = ""
        if updater.name == "dependabot":
            days, key = _dependabot_cooldown(text), "cooldown: default-days"
        else:
            days, key = _renovate_cooldown(text), "minimumReleaseAge"
        if days is None:
            gaps.append(f"{rel} sets no {key}; add {key} of at least {minimum} days")
        elif days < minimum:
            gaps.append(f"{rel} sets {key} under {minimum} days; raise it to at least {minimum}")
    return gaps
