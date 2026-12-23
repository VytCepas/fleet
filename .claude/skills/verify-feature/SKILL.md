---
name: verify-feature
description: Prove a user-visible feature works by running the command or browser step the feature map names for it
when_to_use: Use before calling a change that touches user-visible behaviour done, and when adding a feature (add its map row first).
allowed-tools: Read Grep Glob Bash
---

`.agents/docs/feature-map.md` maps each user-visible feature to the one command or browser step that proves it works. A passing unit test does not stand in for that step: run it against the real app.

## Steps

1. Find the rows for the features the change touches. No row for a new feature: add one before the code.
2. Reset state as the row says, run its `proof`, and compare the output to its `expect`.
3. A browser step is run in a real browser; say "not browser-verified" if you could not, never "should work".
4. Report each row as pass or fail with the output you saw. A stale row (the command no longer exists) is a failure to fix in the same change.

## Map format

One table row per feature in `feature-map.md`:

| feature | proof | expect | reset |
|---|---|---|---|
| login | `curl -fsS -o /dev/null -w '%{http_code}' localhost:8000/login` | `200` | `just db-reset` |

`proof` is a shell command, or `browser: <url> → <what is visible>`. Keep rows few: a feature a user would notice missing.
