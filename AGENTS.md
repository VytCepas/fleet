# projects-orchestrator

Cross-project orchestration layer for agentic development

Canonical instructions for **all** coding agents. Claude Code reads [CLAUDE.md](CLAUDE.md), which imports this file.

## Start here

- [`docs/explanation/overview.md`](docs/explanation/overview.md) — the whole system on one page
- [`.agents/project-init.md`](.agents/project-init.md) — workflow, conventions, task tracking
- [`.agents/memory/MEMORY.md`](.agents/memory/MEMORY.md) — memory index (read first for context)
- [`.agents/docs/`](.agents/docs/) — ADRs and development guides
- `just code-map` — generates a module map into `.agents/docs/`; read it before grepping
- [`.agents/CAPABILITIES.md`](.agents/CAPABILITIES.md) — generated inventory of the hooks and skills
- Per-agent wiring is generated into `.codex/`; do not hand-edit it.

## Skills (load on demand)

Before a GitHub action, check the available skills and load only the one that matches. Surfaces without a skills directory follow the rules below.

> Scaffolded with [project-init](https://github.com/VytCepas/project-init) on 2026-06-28.

## Key rules for agents

- **This repository is PUBLIC** — a commit, issue or PR body publishes. Never a client or account name, an email address, a local absolute path, private agent-config content, or `fleet.yaml`. Read `.agents/docs/guides/publishing.md` first.
- **Precedence** — `context: repo`: this repo wins on workflow, conventions and tooling. Scoped, not total: an ambient layer's safety and verification rules still apply wherever this file is silent.
- **Verify the premise before you plan against it** — an issue, a stale comment or a tool's documented behaviour is a claim, not a fact. Check it against the code, or run the tool, and say how.
- **A test that cannot fail is worse than no test** — break what a guard guards, watch it fail, restore. Assert parsed structure or behaviour, not a substring.
- **Reuse before you write** — built-in, then an existing dependency, then a maintained library, then your own code. Read the installed version's docs: `.agents/docs/guides/reuse-and-docs.md`.
- **GitHub workflow** — track work as a GitHub issue. For any push, PR, review or merge, load the `github-workflow` skill. Branch `<type>/<KEY>-<n>-<slug>`, PR title `type(KEY-N): desc` (no scope = no issue), body includes `Closes #N`.
- **Commands** — `just --list` is the command surface; prefer `just <recipe>` over raw tool invocations.
- **Lint** — `just lint` must pass before closing a task; fix the code, don't loosen the gate.
- **Token efficiency** — filter tool output before it enters the transcript: `just test-quick` while iterating, pipe noisy commands through `tail`, read line ranges, and delegate broad sweeps to the `Explore` subagent. Playbook: the `token-efficiency` skill.
- **Ownership boundaries** — each tool owns one concern: uv/bun dependencies, `just` commands, `.env` environment variables; `gates/toolchain-check.sh` holds it.
- **Docs** — Diátaxis layout in [`docs/`](docs/); record decisions with the `add-decision-record` skill.
- **Never weaken a gate to get green.** Secret scanning (gitleaks) and lifecycle gating run as git hooks (`.agents/scripts/install-hooks.sh`, installed at session start) plus CI, binding every agent; baselines only shrink (`gates/baseline-growth.sh`). Production credentials belong to review-gated CI jobs, never an agent shell (project-init ADR-012); `prod_guard` and `package_guard` are guardrails, not guarantees. Per-agent detail: `.agents/docs/guides/enforcement.md`.
- **Agent support tiers** — only the Claude Code path is functionally CI-tested; the git/CI checks are the boundary for every agent. Codex: `.codex/hooks.json` (advisory).

## Tests and CI

- **Iterate / before pushing** — `just test-quick` while editing; `just test` when done; `just ci` is the gate CI runs.
- **Pre-push hook** — runs the local gate on every push (installed at session start and by `just setup`). Never weaken a gate to get green.
- **Where CI runs** — `ci.yml` compute jobs run on `vars.CI_RUNS_ON` (self-hosted when set, GitHub-hosted otherwise); `gh run view <run-id> --json jobs --jq '.jobs[] | {name, runnerName}'` shows where. Setup: [`.agents/docs/guides/self-hosted-ci-runner.md`](.agents/docs/guides/self-hosted-ci-runner.md).
- **Not per-PR** — scheduled jobs (nightly fuzz, mutation tests) run on their cron. To run one on a branch: `gh workflow run ci.yml --ref <branch> -f cadence=nightly` if `ci.yml` has that `workflow_dispatch` input (needs `actions: write`, else HTTP 403: hand it to a maintainer).
- **Workflow files need the `workflows` permission** — GitHub refuses a push under `.github/workflows/` from an App token ("refusing to allow a GitHub App to create or update workflow"). Hand the exact push command to a maintainer.
- **Flaky locally is the machine, not the code** — if two identical runs differ, re-run in CI before concluding.
- **Heavy suites belong in CI** — mutation, browser and perf suites do not run on a shared developer machine.

## Claude Code specifics

Hooks fire automatically from the `project-init-workflow` plugin (enabled under `enabledPlugins` in `.agents/settings.json`; edit the plugin, not `settings.json`): `pre_commit_gate`, `github_command_guard`, `post_edit_lint`, `prod_guard`, `package_guard`. Full list: `.agents/CAPABILITIES.md`. Other agents get no hooks and rely on the git/CI checks.

- Skills are invocable as `/command`s. `pr-review-toolkit@claude-plugins-official` is pre-enabled in `.agents/settings.json`; `/plugin install code-review@claude-plugins-official` adds full PR reviews.
