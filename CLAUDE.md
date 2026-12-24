# projects-orchestrator — Claude Code entry point

@AGENTS.md

The import line must stay bare: Claude expands `@path` only, never a link, backticks or a fence.
`AGENTS.md` is the source of truth; only the loading facts and compaction directives below live here.

## How Claude Code loads this project

- **Only in a session started here.** Run `claude` from this directory; elsewhere none of this project's settings, hooks or plugins load.
- **From `.claude/`, not `.agents/`.** Claude Code reads its config from `.claude/`, a copy generated from `.agents/`, and does not read `.agents/` itself.
- **Skills and hooks come from project-scoped plugins** (`project-init-workflow`, `project-init-lifecycle`). For every session: `claude plugin marketplace add VytCepas/project-init`, then `claude plugin install project-init-workflow@project-init --scope user` (and `project-init-lifecycle@project-init`).

## Compact Instructions

When compacting this conversation, preserve:
- The project ticket key and GitHub issue number being worked on (e.g. `PI-42`, GitHub `#42`)
- Files modified in this session (list by path)
- Test results: pass/fail count and any failing test names
- Unresolved errors or lint failures
- Any decisions made that aren't yet committed to `.agents/docs/decisions/`
