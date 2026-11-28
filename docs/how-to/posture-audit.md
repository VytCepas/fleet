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

Exit codes, in full:

| Exit | When |
|---|---|
| 0 | every row of every project is `PASS`, `EXCEPTED` or `N/A`; or the check is switched off (it says so) |
| 1 | any row is `FAIL` or `UNKNOWN` |
| 2 | nothing could be judged: the register cannot be read, the named project is unknown, or the fleet resolved to no projects (as for `audit` and `hardening`) |

## The GitHub row

`github.ruleset` reads `gh api repos/<owner>/<repo>/rulesets` and each active
branch ruleset's detail, with `--method GET` only. Owner and repository come
from the clone's `origin` remote and are passed as arguments, never through a
shell string.

GitHub applies every active ruleset that covers a branch together, so the row
judges the union, with one condition: a requirement counts only when a ruleset
that satisfies it has **no bypass actors**. Rules split across two rulesets pass
when both bind everyone; if the ruleset carrying a rule has a bypass actor, that
rule is unmet and the row is FAIL, naming it. A ruleset that excludes the default
branch (`~DEFAULT_BRANCH`, `~ALL` or a matching ref in `exclude`) does not cover it.

A repository's `bypass_actors` list is returned only to a caller who can
administer it; when it is withheld the row is UNKNOWN, not PASS. A FAIL on a
requirement that the readable rules do not meet outranks UNKNOWN.

Each project's report also says whether the clone's `HEAD` equals GitHub's
default-branch head, because every other row reads the local clone.

## How strong each local check is

A false PASS is the worst result, so where the evidence is ambiguous the verdict
is FAIL or UNKNOWN.

- **Languages in the tree** (`config.language`, the N/A of language rows,
  `ci.lint-wired` with no language): in a git repository the whole tree is listed
  (`git ls-files`, tracked and untracked-but-not-ignored, any depth); outside git a
  walk three levels deep is used and says that it stopped. Vendored and generated
  folders (`node_modules`, `vendor`, `dist` ...) are skipped; a marker found only
  under `tests`, `fixtures`, `docs`, `templates` and the like is not counted but
  is stated. An unreadable folder, a search cut short or such a doubt turns a
  verdict that rests on an absence into UNKNOWN.
- **`ci.lint-wired`** parses the workflow YAML and counts a real, gating
  invocation only: `eslint`, `tsc`, `ruff check`, `mypy <target>`,
  `golangci-lint run`, `cargo clippy` (also behind `uv run`, `npx`, `python -m`).
  Installing a tool, `ruff format`, `--version`, a comment, a step name, a
  `devDependency`, a Makefile variable, `|| true`, `continue-on-error` and the left
  side of a pipe do not count. A command that calls `just`, `make`, an `npm`/`pnpm`/`yarn`
  script or a shell script in the repository is followed into it. A runner it cannot
  read (`tox`, `pre-commit`, a reusable workflow from another repository, a workflow
  that does not parse) turns a missing tool into UNKNOWN. If the register row stops
  naming a tool this build knows to require, the row is UNKNOWN.
- **`rust.clippy`** reads the same invocations, plus `[lints.clippy]`, `[lints.rust]`
  and `RUSTFLAGS`; an explicit `-A`/`allow` of warnings or pedantic is a FAIL.
- **`node.eslint`** is a static read of the comment-stripped config: a preset counts
  when referenced as `configs.<preset>` (or the legacy `plugin:@typescript-eslint/<kebab>`
  extends), a security plugin when its import is used again (or the legacy
  `plugin:security/` and `plugins: ['security']`). The config is not executed, so a
  shared config pulled from a package is not seen and reads as missing.
- **`hooks.installed`** compares each installed hook with its tracked copy itself
  (the shared hook health check treats an unreadable file as "not known to differ"):
  an unreadable copy is UNKNOWN, and a hook without the execute bit is FAIL, because
  git does not run it.

## Switching it off

Either of these, and the command then prints `check.posture: switched off`
(and `{"check": "check.posture", "disabled": true}` under `--json`) and exits 0:

```yaml
# fleet.yaml
disabled_checks:
  - check.posture
```

or `PO_DISABLED_CHECKS=check.posture` in the environment (comma-separated for
several ids). Only `check.posture` is read today; any other id is warned about on stderr and switches nothing. In `fleet.yaml` the value may be a list or one id as text; anything
else is warned about and ignored, never silently.

## Why a command of its own

`hardening` is an offline checklist whose items are all "warn" and whose exit is
1 on any of them. The posture check has four verdicts, asks GitHub, owns a
register and an off switch; folding it into `hardening` would have changed what
that command does today.
