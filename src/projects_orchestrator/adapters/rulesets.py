"""A repository's GitHub facts and its ruleset verdict, read-only through ``gh api``.

The ``github.ruleset`` posture row (``check.posture``) asks whether the default
branch has an active ruleset that binds everyone. Only GitHub knows, and GitHub
often declines to say: a token without the right scope answers 403, a private
repository on a plan without rulesets answers 403 too, and the ``bypass_actors``
field is returned only to a caller who may administer the repository. Every one
of those is UNKNOWN here, never a pass.

Every call is a ``gh api --method GET`` built as an argument list, so an owner or
repository name is never interpolated into a shell string and nothing here can
write to a repository or its settings. The owner and repository come from the
clone's ``origin`` remote; the URL itself (which may carry credentials) is parsed
and discarded, never printed.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

PASS = "PASS"  # noqa: S105 — a verdict word, not a password
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

_GH_TIMEOUT = 30.0
_GIT_TIMEOUT = 10.0
_DEFAULT_HOST = "github.com"

#: ``scp`` form (``git@host:owner/repo``) and URL form (``scheme://[user@]host[:port]/owner/repo``).
_SCP_URL = re.compile(r"^(?:[\w.-]+@)?(?P<host>[\w.-]+):(?P<path>[\w.-]+/[\w.-]+?)(?:\.git)?/?$")
_PLAIN_URL = re.compile(
    r"^(?:https?|ssh|git)://(?:[^@/]+@)?(?P<host>[\w.-]+)(?::\d+)?/(?P<path>[\w.-]+/[\w.-]+?)(?:\.git)?/?$"
)
_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
_BRANCH = re.compile(r"^[A-Za-z0-9._/-]+$")
_HTTP_STATUS = re.compile(r"HTTP (\d{3})")


def _safe_name(name: str) -> bool:
    """An owner or repo name that keeps the API path at repos/<owner>/<repo>: never `.` or `..`."""
    return bool(_NAME.match(name)) and name not in {".", ".."}


def _safe_branch(branch: str) -> bool:
    """A branch name with no empty, `.` or `..` segment, so the path cannot climb out of /branches/."""
    return bool(_BRANCH.match(branch)) and all(s not in {"", ".", ".."} for s in branch.split("/"))


@dataclass(frozen=True)
class GhResult:
    """What one ``gh`` invocation produced.

    Attributes:
        returncode: Exit code, ``None`` when ``gh`` never ran or timed out.
        stdout: Captured standard output.
        stderr: Captured standard error.
        error: Why it never ran (``gh`` missing, timed out); empty otherwise.
    """

    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        """Whether ``gh`` ran and exited 0."""
        return self.returncode == 0


GhRunner = Callable[[Sequence[str]], GhResult]


def run_gh(args: Sequence[str]) -> GhResult:
    """Run ``gh <args>`` as an argument list with a timeout; never raises."""
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"}
    try:
        proc = subprocess.run(  # noqa: S603 — argv list, no shell; the executable is the fixed name gh
            ["gh", *args],  # noqa: S607 — gh is resolved on PATH like every forge adapter here
            capture_output=True,
            text=True,
            timeout=_GH_TIMEOUT,
            check=False,
            env=env,
        )
    except FileNotFoundError:
        # expected: no gh on PATH is an answer (UNKNOWN, with why), not a fault
        return GhResult(None, error="gh is not installed")
    except subprocess.TimeoutExpired:
        # expected: a timeout is reported on the result as the reason, not raised
        return GhResult(None, error=f"gh timed out after {_GH_TIMEOUT:.0f}s")
    except OSError as exc:
        return GhResult(None, error=f"gh could not run: {exc}")
    return GhResult(proc.returncode, proc.stdout, proc.stderr)


def _git(root: Path, *args: str) -> str:
    """Run a read-only git probe in ``root`` (no index lock); ``""`` on any failure."""
    try:
        proc = subprocess.run(  # noqa: S603 — argv list, no shell
            ["git", "--no-optional-locks", "-C", str(root), *args],  # noqa: S607 — git on PATH
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _log.debug("git %s failed in %s: %r", args, root, exc)
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def parse_remote(url: str) -> tuple[str, str, str] | None:
    """Split a git remote URL into ``(host, owner, repo)``; credentials are dropped.

    Returns ``None`` for anything that is not ``owner/repo`` on a host, or whose
    owner or repo name holds a character GitHub names cannot.
    """
    text = url.strip()
    match = _PLAIN_URL.match(text) or _SCP_URL.match(text)
    if match is None:
        return None
    owner, _, repo = match.group("path").partition("/")
    if not (_safe_name(owner) and _safe_name(repo)):
        return None
    return match.group("host").lower(), owner, repo


def _is_github(host: str) -> bool:
    """Whether ``host`` is github.com or a GitHub Enterprise Cloud host."""
    return host == _DEFAULT_HOST or host.endswith(".ghe.com")


@dataclass(frozen=True)
class RepoFacts:
    """What the clone and GitHub say about one repository.

    Attributes:
        host: Origin host, ``""`` when there is no origin remote.
        owner: Repository owner, ``""`` when unparseable.
        repo: Repository name, ``""`` when unparseable.
        default_branch: GitHub's default branch, ``""`` when unread.
        remote_head: Commit at the tip of that branch on GitHub, ``""`` when unread.
        local_head: The clone's ``HEAD`` commit, ``""`` when unreadable.
        local_branch: The clone's checked-out branch, ``""`` when detached.
        problem: Why GitHub could not be read, ``""`` when it was.
        kind: ``github`` | ``no-origin`` | ``other-host``.
    """

    host: str = ""
    owner: str = ""
    repo: str = ""
    default_branch: str = ""
    remote_head: str = ""
    local_head: str = ""
    local_branch: str = ""
    problem: str = ""
    kind: str = "github"

    @property
    def in_sync(self) -> bool | None:
        """Whether the clone's HEAD is GitHub's default-branch head; ``None`` when either is unread."""
        if not (self.local_head and self.remote_head):
            return None
        return self.local_head == self.remote_head

    @property
    def slug(self) -> str:
        """``owner/repo``, or ``""``."""
        return f"{self.owner}/{self.repo}" if self.owner and self.repo else ""


def gh_problem(result: GhResult, what: str) -> str:
    """Say why a ``gh api`` call gave no usable answer, naming the HTTP status when there is one."""
    if result.error:
        return f"{what}: {result.error}"
    detail = (result.stderr or result.stdout).strip().splitlines()
    first = re.sub(r"\s+", " ", detail[0])[:160] if detail else "no message"
    match = _HTTP_STATUS.search(result.stderr)
    status = f"HTTP {match.group(1)}" if match else f"exit {result.returncode}"
    return f"{what} answered {status}: {first}"


def _api(gh: GhRunner, host: str, path: str) -> tuple[Any, str]:
    """GET ``path`` through ``gh api`` and return ``(json, "")`` or ``(None, problem)``."""
    args = ["api", "--method", "GET"]
    if host != _DEFAULT_HOST:
        args += ["--hostname", host]
    result = gh([*args, path])
    if not result.ok:
        return None, gh_problem(result, f"gh api {path.split('?')[0]}")
    try:
        return json.loads(result.stdout), ""
    except ValueError:
        # expected: a body that is not JSON is the problem string returned to the caller
        return None, f"gh api {path.split('?')[0]} returned something that is not JSON"


def collect_repo_facts(root: Path, gh: GhRunner = run_gh) -> RepoFacts:
    """Read the clone's origin and HEAD, then GitHub's default branch and its head; never raises."""
    local_head = _git(root, "rev-parse", "HEAD")
    local_branch = _git(root, "symbolic-ref", "--short", "-q", "HEAD")
    url = _git(root, "config", "--get", "remote.origin.url")
    base = {"local_head": local_head, "local_branch": local_branch}
    if not url:
        return RepoFacts(**base, kind="no-origin", problem="the clone has no origin remote")
    parsed = parse_remote(url)
    if parsed is None:
        return RepoFacts(**base, kind="other-host", problem="origin is not an owner/repo remote")
    host, owner, repo = parsed
    named = {**base, "host": host, "owner": owner, "repo": repo}
    if not _is_github(host):
        return RepoFacts(**named, kind="other-host", problem=f"origin is {host}, not GitHub")
    info, problem = _api(gh, host, f"repos/{owner}/{repo}")
    branch = info.get("default_branch") if isinstance(info, dict) else None
    if not isinstance(branch, str) or not _safe_branch(branch):
        return RepoFacts(**named, problem=problem or "GitHub gave no default branch")
    tip, problem = _api(gh, host, f"repos/{owner}/{repo}/branches/{branch}")
    commit = tip.get("commit") if isinstance(tip, dict) else None
    sha = commit.get("sha", "") if isinstance(commit, dict) else ""
    return RepoFacts(**named, default_branch=branch, remote_head=str(sha), problem=problem)


def _covers(detail: dict[str, Any], default_branch: str) -> bool:
    """Whether a ruleset's ref conditions include the default branch and do not exclude it."""
    conditions = detail.get("conditions")
    ref_name = conditions.get("ref_name") if isinstance(conditions, dict) else None
    if not isinstance(ref_name, dict):
        return False
    ref = f"refs/heads/{default_branch}"

    def hit(patterns: object) -> bool:
        listed = patterns if isinstance(patterns, list) else []
        return any(
            p in {"~DEFAULT_BRANCH", "~ALL"} or fnmatch.fnmatchcase(ref, str(p)) for p in listed
        )

    return hit(ref_name.get("include")) and not hit(ref_name.get("exclude"))


def _params(detail: dict[str, Any], rule_type: str) -> dict[str, Any] | None:
    """The parameters of the ruleset's rule of ``rule_type`` (``{}`` when it has none), else ``None``."""
    for rule in detail.get("rules") or []:
        if isinstance(rule, dict) and rule.get("type") == rule_type:
            params = rule.get("parameters")
            return params if isinstance(params, dict) else {}
    return None


def _approvals(detail: dict[str, Any]) -> bool:
    params = _params(detail, "pull_request")
    count = params.get("required_approving_review_count") if params is not None else None
    return isinstance(count, int) and not isinstance(count, bool) and count >= 1


def _flag(rule_type: str, key: str) -> Callable[[dict[str, Any]], bool]:
    def check(detail: dict[str, Any]) -> bool:
        params = _params(detail, rule_type)
        return params is not None and params.get(key) is True

    return check


def _checks_listed(detail: dict[str, Any]) -> bool:
    params = _params(detail, "required_status_checks")
    listed = params.get("required_status_checks") if params is not None else None
    return (
        params is not None
        and params.get("strict_required_status_checks_policy") is True
        and isinstance(listed, list)
        and len(listed) >= 1
    )


#: The six things the row asks of the rules, in the order evidence is printed.
_REQUIREMENTS: tuple[tuple[str, Callable[[dict[str, Any]], bool]], ...] = (
    ("pull request with at least 1 approval", _approvals),
    ("stale approvals dismissed", _flag("pull_request", "dismiss_stale_reviews_on_push")),
    ("threads resolved", _flag("pull_request", "required_review_thread_resolution")),
    ("strict required status checks (at least one)", _checks_listed),
    ("no force-push", lambda d: _params(d, "non_fast_forward") is not None),
    ("no deletion", lambda d: _params(d, "deletion") is not None),
)


def _bypass(detail: dict[str, Any]) -> int | None:
    """How many bypass actors a ruleset has, ``None`` when GitHub did not say."""
    actors = detail.get("bypass_actors")
    return len(actors) if isinstance(actors, list) else None


def _unmet(covering: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Split the requirements into ``(unmet, unproven)`` across the covering rulesets.

    A requirement is met when some covering ruleset that provably has no bypass
    actors satisfies it. A ruleset that satisfies it but has bypass actors does not
    bind everyone (unmet); one whose bypass list GitHub withheld is unproven.
    """
    unmet: list[str] = []
    unproven: list[str] = []
    for label, holds in _REQUIREMENTS:
        owners = [d for d in covering if holds(d)]
        if any(_bypass(d) == 0 for d in owners):
            continue
        with_bypass = [d for d in owners if (_bypass(d) or 0) > 0]
        hidden = [d for d in owners if _bypass(d) is None]
        if hidden:
            unproven.append(
                f"{label} (ruleset {hidden[0].get('name')!r}: bypass list not readable)"
            )
        elif with_bypass:
            unmet.append(
                f"{label} only in ruleset {with_bypass[0].get('name')!r}, which has bypass actors"
            )
        else:
            unmet.append(f"{label} not set")
    return unmet, unproven


def _read_active(
    facts: RepoFacts, gh: GhRunner, listing: list[Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch the detail of each active branch ruleset: ``(details, why-unread)``."""
    details: list[dict[str, Any]] = []
    unread: list[str] = []
    for item in listing:
        if not (
            isinstance(item, dict)
            and item.get("enforcement") == "active"
            and item.get("target") == "branch"
        ):
            continue
        ruleset_id = item.get("id")
        if not isinstance(ruleset_id, int) or isinstance(ruleset_id, bool):
            unread.append(f"ruleset {item.get('name')!r} has no numeric id")
            continue
        detail, problem = _api(
            gh, facts.host, f"repos/{facts.owner}/{facts.repo}/rulesets/{ruleset_id}"
        )
        if isinstance(detail, dict):
            details.append(detail)
        else:
            unread.append(f"ruleset {item.get('name')!r}: {problem}")
    return details, unread


def judge_rulesets(facts: RepoFacts, gh: GhRunner = run_gh) -> tuple[str, str]:
    """Judge the ``github.ruleset`` row: ``(PASS | FAIL | UNKNOWN, evidence)``.

    FAIL is only ever said about what GitHub actually returned. A refused or
    plan-unavailable call, an unreadable bypass list and an unreadable ruleset
    detail are UNKNOWN, and an unmet requirement outranks them (a FAIL stays a
    FAIL however much else is unreadable).
    """
    if facts.kind == "no-origin":
        return FAIL, "no origin remote, so no GitHub ruleset can bind the default branch"
    if facts.kind == "other-host" or not facts.default_branch:
        return UNKNOWN, facts.problem or "GitHub gave no default branch"
    listing, problem = _api(
        gh, facts.host, f"repos/{facts.owner}/{facts.repo}/rulesets?per_page=100"
    )
    if not isinstance(listing, list):
        return UNKNOWN, problem or "the rulesets list was not a list"
    if not listing:
        return FAIL, "the repository has no rulesets (the list was read and is empty)"
    details, unread = _read_active(facts, gh, listing)
    covering = [d for d in details if _covers(d, facts.default_branch)]
    if not covering:
        if unread:
            return UNKNOWN, "; ".join(unread)
        return (
            FAIL,
            f"no active branch ruleset covers {facts.default_branch} ({len(listing)} rulesets read)",
        )
    unmet, unproven = _unmet(covering)
    names = ", ".join(repr(d.get("name")) for d in covering)
    if unmet:
        return FAIL, f"{facts.default_branch} ruleset(s) {names}: " + "; ".join(unmet)
    if unproven or unread:
        return UNKNOWN, "; ".join([*unproven, *unread])
    return PASS, f"{facts.default_branch} is bound by ruleset(s) {names}, no bypass actors"
