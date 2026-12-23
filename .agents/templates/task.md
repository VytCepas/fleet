# Task: <what changes, in one line>

## Goal

One or two sentences: the outcome and why it matters now.

## Validation

Written before any code. Each row is a command and the outcome that proves the
task is done. The reviewer runs these rows, not the author's summary.
`expected` is `exit N` or `contains: <text>`.

| command | expected |
|---|---|
| `just test-quick` | exit 0 |
| `<command that exercises the new behaviour>` | contains: `<observable result>` |

## Scope

- Files or areas this touches:
- Out of scope:
