---
name: review
description: Quick review of staged or recent changes for bugs and edge cases. Use when asked to review code; a stronger review the environment offers comes first.
when_to_use: Use for a quick review of staged changes, a commit or a range, when no stronger review is offered.
argument-hint: "[commit-range or file]"
allowed-tools: Bash(git *) Read Grep Glob
---

Review the code changes specified by: $ARGUMENTS

If no argument given, review all staged changes (`git diff --cached`). If nothing is staged, review the last commit.

Focus on:
- **Bugs** — logic errors, off-by-ones, null/undefined risks
- **Security** — injection, auth issues, secret exposure
- **Style** — naming, dead code, overly complex logic
- **Edge cases** — empty inputs, concurrency, error paths
