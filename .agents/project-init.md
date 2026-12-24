# Project: projects-orchestrator

> Cross-project orchestration layer for agentic development

Scaffolded with [project-init](https://github.com/VytCepas/project-init) on 2026-06-28.

| | |
|---|---|
| Language | python |
| Memory stack | auto |
| MCPs | none |

## Workflow

1. **Start of session** — read [`memory/MEMORY.md`](../.agents/memory/MEMORY.md), then check [`.agents/docs/decisions/`](../.agents/docs/decisions/) for relevant decisions.
2. **During work** — permanent decisions → [`.agents/docs/decisions/`](../.agents/docs/decisions/); reusable facts → [`memory/`](../.agents/memory/).

## Tools

Slash commands: `/status` (git state, recent commits, open TODOs), `/review` (staged changes or a file), `/plan <task>` (acceptance tests first, then the plan), `/request-review` (mark the PR ready). Skills: `report-upstream-issue`, `token-efficiency`, `checkpoint`, `diagram`, `verify-test-strength`, `verify-feature`, `local-ci`, `add-hook`, `add-command`, `audit`. Every skill, agent, script and hook is listed in `CAPABILITIES.md`, generated from what this project ships.

Hooks run automatically (from the `project-init-workflow` plugin; the list is in `CAPABILITIES.md`). Secret scanning and lifecycle gating are git hooks (`.agents/scripts/install-hooks.sh`) mirrored in CI.

**Rules** (`.agents/rules/`): per-filetype conventions. Claude Code reads the copy in `.claude/rules/` and loads a rule when the session reads a matching file.

## Coding standards

- No comments unless the WHY is non-obvious.
- No premature abstractions (three similar lines before extracting), no error handling for impossible scenarios, no backwards-compatibility shims.
- Prefer editing existing files over creating new ones.

## Test-first for design

When a task shapes an interface or a fix, drive it with `/plan`: acceptance tests first (red), commit them, implement until green, lint.
Test conventions: one assertion per test, `test_<unit>_<scenario>`, `uv run pytest`. Real DB/API instances, no mocks.

## GitHub lifecycle

Issues are the work items; the board moves cards itself (`board-automation.yml`). Run the scripts: the LLM's job is commit messages and CI fixes. Single trunk: feature PRs squash-merge into `main`; no direct commits to `main` (the pre-push hook enforces it).

1. `.agents/scripts/create-issue.sh <type> "description" --priority <p> --area "<a>" --size <s> --acceptance "<criterion>"`
2. `start-issue.sh <n> <type>` — branch `<issue_type>/<project_abbr>-<n>-<slug>`, push, draft PR
3. `git commit -m "type(<KEY>-<n>): message"` — `commit-msg` validates the format
4. `push-branch.sh`, then `finish-pr.sh <n>` — pushes, marks ready, monitors CI and review, merges when clean

Keep going until merged: fix CI or review failures and rerun with the next `--review-cycle`. Without an issue: `create-pr-without-issue.sh <type> "description"`. Commit and PR formats: the quick-ref in [AGENTS.md](../AGENTS.md). Types: `feat` · `fix` · `chore` · `docs` · `test`.

One-time per repo: `.agents/scripts/setup-github.sh` provisions the board, branch protection and the review settings, and prints the manual step for any it cannot set. `watch-pr.sh <n> --merge` waits for CI and merges explicitly; GitHub-native auto-merge needs "Allow auto-merge" and a required-checks rule on `main`. `promote-review.sh` marks the PR ready; `/request-review` may add a local `reviewer` agent pass; the GitHub review gate stays.

## Conventions

- Hooks and scripts prefer bash/python; LLM calls only for generative steps.
- `AGENTS.md` is the canonical root file and `CLAUDE.md` imports it. Everything else lives under `.agents/`.

## Compact Instructions

The canonical preserve-list lives in [CLAUDE.md](../CLAUDE.md).
