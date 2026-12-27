---
kind: decision-record
owner: @VytCepas
status: accepted
date: 2026-06-28
---

# MCP choices

## Context

Model Context Protocol (MCP) servers extend Claude Code's toolset. Each server loads its full tool-definition set into the conversation on startup — even tools never used. This adds token overhead proportional to the number of tools.

## Decision

No MCP is installed by default. These in particular are intentionally absent — to reduce token overhead, and (for the DB MCPs) to avoid an unmaintained, CVE-prone dependency:

| MCP | Tokens saved | Replacement |
|---|---|---|
| GitHub MCP (~35 tools) | ~2000 tokens | `gh` CLI built-in |
| Linear MCP (~15 tools) | ~800 tokens | `gh` CLI + GitHub Issues |
| Filesystem MCP (~10 tools) | ~500 tokens | Claude Code built-in Read/Write/Edit/Glob/Grep |
| Postgres / SQLite DB MCP | — | native `psql`/`sqlite3` via Bash |

The DB MCPs were removed in PI-387: the reference servers (`@modelcontextprotocol/server-postgres`, `mcp-server-sqlite`) were archived with unpatched SQL-injection CVEs, and a DB MCP overlaps with the agent's native shell access — the same rationale as Filesystem above. A project that wants structured, guard-railed DB access can add a maintained server (e.g. `@bytebase/dbhub`) itself.

**No third-party MCP servers ship with this scaffold** (decided 2026-11-26): none are pinned and none are run resident. Docs lookup uses the docs the installed package ships or WebFetch; browser automation uses a pinned CLI, not an MCP server. A project that needs a server adds it itself, pinned, and records it in `.agents/governance/ai-declarations.md` when governance is on.

## Consequences

- Agents use `gh issue list`, `gh pr create`, etc. for project management
- File ops use Claude Code built-ins — no MCP config needed
- Token budget stays ~3300 tokens lower per session; more context for actual work
- project-init offers no MCP catalog, `--mcps` or `--browser`; the empty set is the decision, not an omission
