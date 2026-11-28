---
kind: how-to
owner: @VytCepas
status: unreviewed
---

# Judge the fleet against the posture register

`posture` answers, for every discovered project, whether it meets the strictest
safety and quality posture, and names each gap. It is control `check.posture`,
and every line it prints starts from that id.

```sh
projects-orchestrator posture                 # every project, only the rows that are not PASS or N/A
projects-orchestrator posture <project> --all # one project, every row
projects-orchestrator posture --json          # the same, machine-readable
projects-orchestrator posture --posture <file> # a register file of your choosing
```

## The register is read, never copied

The rows live in one TSV, `contracts/posture.tsv` in the scaffolder repo's
checkout (the fleet project named `project-init`). Columns: `id`, `scope`,
`requirement`, `decided_by`. This tool carries a judge per row id, and takes the
thresholds out of the row's own text (the ruff rule list, the golangci linters,
the tsconfig flags, the linters CI must invoke), so editing the register moves
the bar.

It exits 2 and says so when the register cannot be found: the project is not in
the fleet, its checkout lacks the file, or `--posture` names a missing file. It
never reports a clean fleet for want of a register.

## Verdicts

| Verdict | Meaning | Exit |
|---|---|---|
| `PASS` | The row is met, with the evidence. | 0 |
| `FAIL` | The row is not met; the evidence says what was found. | 1 |
| `UNKNOWN` | It could not be decided (a GitHub call answered 403, the plan has no rulesets, a file did not parse, the register row has no judge in this build). **Never a pass.** | 1 |
| `EXCEPTED` | A FAIL the repo recorded in `.agents/posture-exceptions.tsv` (`id<TAB>reason`). Shown with its reason and the evidence it covers. An exception with no reason is not applied. | 0 |
| `N/A` | A language row on a tree without that language. | 0 |

The exit is 2 for an unreadable register or an unknown project.

## The GitHub row

`github.ruleset` reads `gh api repos/<owner>/<repo>/rulesets` and each active
branch ruleset's detail, with `--method GET` only. Owner and repository come
from the clone's `origin` remote and are passed as arguments, never through a
shell string. A repository's `bypass_actors` list is returned only to a caller
who can administer it; when it is withheld the row is UNKNOWN, not PASS. A FAIL
on a requirement that the readable rules do not meet outranks UNKNOWN.

Each project's report also says whether the clone's `HEAD` equals GitHub's
default-branch head, because every other row reads the local clone.

## Switching it off

Either of these, and the command then prints `check.posture: switched off`
(and `{"check": "check.posture", "disabled": true}` under `--json`) and exits 0:

```yaml
# fleet.yaml
disabled_checks:
  - check.posture
```

or `PO_DISABLED_CHECKS=check.posture` in the environment (comma-separated for
several ids).

## Why a command of its own

`hardening` is an offline checklist whose items are all "warn" and whose exit is
1 on any of them. The posture check has four verdicts, asks GitHub, owns a
register and an off switch; folding it into `hardening` would have changed what
that command does today.
