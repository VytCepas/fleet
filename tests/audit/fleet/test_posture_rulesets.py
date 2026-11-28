"""The GitHub side of ``check.posture``: remote parsing, read-only calls, and every ruleset verdict."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from posture_support import git_project, github_routes, good_ruleset, ok, refused, scripted_gh

from projects_orchestrator.adapters.rulesets import (
    FAIL,
    PASS,
    UNKNOWN,
    GhResult,
    RepoFacts,
    _safe_branch,
    collect_repo_facts,
    judge_rulesets,
    parse_remote,
)

_FACTS = RepoFacts(host="github.com", owner="acme", repo="widget", default_branch="main")


def _verdict(detail: dict[str, Any], **routes: GhResult) -> tuple[str, str]:
    gh, _ = scripted_gh({**github_routes(detail), **routes})
    return judge_rulesets(_FACTS, gh)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/widget.git",
        "https://github.com/acme/widget",
        "https://user:token@github.com/acme/widget.git",
        "git@github.com:acme/widget.git",
        "ssh://git@github.com/acme/widget.git",
    ],
)
def test_parse_remote_takes_owner_and_repo_and_drops_credentials(url: str) -> None:
    assert parse_remote(url) == ("github.com", "acme", "widget")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "not a url",
        "https://github.com/acme",
        "https://github.com/a;b/c",
        "file:///x/y",
        "git@github.com:acme/..",
        "https://github.com/../widget",
        "git@github.com:acme/..git",
    ],
)
def test_parse_remote_refuses_what_is_not_an_owner_and_repo(url: str) -> None:
    assert parse_remote(url) is None


def test_parse_remote_keeps_a_repo_name_that_starts_with_a_dot() -> None:
    assert parse_remote("https://github.com/acme/.github") == ("github.com", "acme", ".github")


@pytest.mark.parametrize("branch", ["../../orgs/x", "main/../x", "a//b", ".", "x/"])
def test_a_branch_that_could_climb_out_of_branches_is_refused(branch: str) -> None:
    assert not _safe_branch(branch)


@pytest.mark.parametrize("branch", ["main", "release/1.2", "feat/x.y"])
def test_an_ordinary_branch_is_accepted(branch: str) -> None:
    assert _safe_branch(branch)


def test_a_remote_with_shell_metacharacters_is_never_sent_to_gh(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin="https://github.com/acme/wid$(touch x)get.git")
    gh, calls = scripted_gh(github_routes())
    facts = collect_repo_facts(project.path, gh)
    assert (facts.kind, calls) == ("other-host", [])
    assert judge_rulesets(facts, gh)[0] == UNKNOWN


def test_a_clone_with_no_origin_fails_the_ruleset_row_and_calls_nothing(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin=None)
    gh, calls = scripted_gh({})
    facts = collect_repo_facts(project.path, gh)
    assert judge_rulesets(facts, gh)[0] == FAIL
    assert calls == []


def test_a_non_github_origin_is_unknown(tmp_path: Path) -> None:
    project = git_project(tmp_path, origin="https://gitlab.com/acme/widget.git")
    gh, calls = scripted_gh({})
    facts = collect_repo_facts(project.path, gh)
    verdict, why = judge_rulesets(facts, gh)
    assert (verdict, calls) == (UNKNOWN, [])
    assert "gitlab.com" in why


def test_the_facts_compare_the_clones_head_with_githubs_default_branch_head(tmp_path: Path) -> None:
    project = git_project(tmp_path)
    subprocess.run(
        [
            "git",
            "-C",
            str(project.path),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "x",
        ],
        check=True,
    )
    head = subprocess.run(
        ["git", "-C", str(project.path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    routes = github_routes()
    behind = collect_repo_facts(project.path, scripted_gh(routes)[0])
    assert (behind.in_sync, behind.default_branch) == (False, "main")
    routes["repos/acme/widget/branches/main"] = ok({"commit": {"sha": head}})
    assert collect_repo_facts(project.path, scripted_gh(routes)[0]).in_sync is True
    unread = collect_repo_facts(project.path, scripted_gh({"repos/acme/widget": refused(403)})[0])
    assert (unread.in_sync, "HTTP 403" in unread.problem) == (None, True)


def test_a_ruleset_that_meets_every_requirement_is_pass() -> None:
    verdict, why = _verdict(good_ruleset())
    assert verdict == PASS
    assert "'wall'" in why


def test_the_ruleset_calls_are_gets_only() -> None:
    gh, calls = scripted_gh(github_routes())
    judge_rulesets(_FACTS, gh)
    assert [c[-1] for c in calls] == [
        "repos/acme/widget/rulesets?per_page=100",
        "repos/acme/widget/rulesets/7",
    ]
    assert all(c[:3] == ["api", "--method", "GET"] for c in calls)


@pytest.mark.parametrize(
    ("override", "gap"),
    [
        ({"bypass_actors": [{"actor_id": 1, "actor_type": "RepositoryRole"}]}, "has bypass actors"),
        (
            {"rules": [r for r in good_ruleset()["rules"] if r["type"] != "deletion"]},
            "no deletion not set",
        ),
        (
            {"rules": [r for r in good_ruleset()["rules"] if r["type"] != "non_fast_forward"]},
            "no force-push not set",
        ),
        (
            {
                "rules": [
                    r for r in good_ruleset()["rules"] if r["type"] != "required_status_checks"
                ]
            },
            "strict required status checks (at least one) not set",
        ),
        (
            {
                "conditions": {
                    "ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": ["refs/heads/main"]}
                }
            },
            "covers main",
        ),
        (
            {"conditions": {"ref_name": {"include": ["refs/heads/release/*"], "exclude": []}}},
            "covers main",
        ),
    ],
    ids=["bypass", "deletion", "force-push", "status-checks", "excluded", "other-branch"],
)
def test_each_unmet_requirement_is_a_fail_naming_it(override: dict[str, Any], gap: str) -> None:
    verdict, why = _verdict(good_ruleset(**override))
    assert verdict == FAIL
    assert gap in why


@pytest.mark.parametrize(
    ("params", "gap"),
    [
        ({"required_approving_review_count": 0}, "pull request with at least 1 approval"),
        ({"dismiss_stale_reviews_on_push": False}, "stale approvals dismissed"),
        ({"required_review_thread_resolution": False}, "threads resolved"),
    ],
)
def test_pull_request_parameters_are_each_checked(params: dict[str, Any], gap: str) -> None:
    detail = good_ruleset()
    detail["rules"][0]["parameters"].update(params)
    verdict, why = _verdict(detail)
    assert (verdict, gap in why) == (FAIL, True)


def test_strict_status_checks_need_the_strict_policy_and_at_least_one_check() -> None:
    detail = good_ruleset()
    detail["rules"][1]["parameters"]["strict_required_status_checks_policy"] = False
    assert _verdict(detail)[0] == FAIL
    detail = good_ruleset()
    detail["rules"][1]["parameters"]["required_status_checks"] = []
    assert _verdict(detail)[0] == FAIL


def test_a_ruleset_that_is_not_enforced_does_not_count() -> None:
    routes = github_routes()
    routes["repos/acme/widget/rulesets"] = ok(
        [{"id": 7, "name": "wall", "target": "branch", "enforcement": "evaluate"}]
    )
    gh, calls = scripted_gh(routes)
    verdict, why = judge_rulesets(_FACTS, gh)
    assert (verdict, "no active branch ruleset" in why) == (FAIL, True)
    assert len(calls) == 1  # the inactive ruleset's detail was never fetched


def test_no_rulesets_at_all_is_fail_but_only_when_the_list_was_read() -> None:
    assert _verdict(good_ruleset(), **{"repos/acme/widget/rulesets": ok([])})[0] == FAIL
    assert _verdict(good_ruleset(), **{"repos/acme/widget/rulesets": refused(403)})[0] == UNKNOWN


def test_a_withheld_bypass_list_is_unknown_never_pass() -> None:
    detail = good_ruleset()
    del detail["bypass_actors"]
    verdict, why = _verdict(detail)
    assert verdict == UNKNOWN
    assert "bypass list not readable" in why


def test_an_unmet_requirement_outranks_a_withheld_bypass_list() -> None:
    detail = good_ruleset(rules=[{"type": "deletion"}])
    del detail["bypass_actors"]
    assert _verdict(detail)[0] == FAIL


def test_an_unreadable_ruleset_detail_is_unknown() -> None:
    verdict, why = _verdict(good_ruleset(), **{"repos/acme/widget/rulesets/7": refused(403)})
    assert (verdict, "HTTP 403" in why) == (UNKNOWN, True)


def test_the_plan_message_and_status_are_reported() -> None:
    verdict, why = _verdict(
        good_ruleset(),
        **{
            "repos/acme/widget/rulesets": refused(
                403, "Upgrade to GitHub Pro or make this repository public"
            )
        },
    )
    assert verdict == UNKNOWN
    assert "HTTP 403" in why
    assert "Upgrade to GitHub Pro" in why


def test_a_missing_gh_is_unknown() -> None:
    def no_gh(_args: object) -> GhResult:
        return GhResult(None, error="gh is not installed")

    verdict, why = judge_rulesets(_FACTS, no_gh)
    assert (verdict, "gh is not installed" in why) == (UNKNOWN, True)
