---
kind: standard
status: experimental
owner_issue: harbor#1809
---
# Code-design standard

How code is designed: what to reuse, when to abstract, where policy lives, how a fix is proven and how failure is
surfaced. It sits beside `standards/naming.md` (what things are called) and `standards/modularity.md` (how a system
is cut into parts). Each rule states the ideal state, then the check that enforces it, then why. **A rule nothing
mechanical enforces says "review only"**: a rule with no mechanism stays visible as one, never dressed up as checked
(AGENTS.md, "A rule with no mechanism is a wish").

Every check named here is a row of `standards/naming/controls.tsv`; read its `mode` there, not here. "Review" means
the model reviewers of `skills/audit-review-fanout/` (one lens per brief in its `lenses/`): a reviewer that reads
and judges, not a check that decides. In Harbor, `check.gate-push-review` refuses a push no review record covers.

This file reaches other repos in the vendored package (`vendor/naming/code-design.md`), through its
`standard.code-design` row in `standards/naming/kit.tsv`.

## Rules

### CD1 · A solved problem uses the vetted library

Retry with backoff, date parsing, input validation and the like are solved problems: the code calls the vetted
library, or hands the case to the existing controller as a config row, and writes only the thin adapter. A
hand-rolled version is written only after checking that no library fits, and the change says so.

*Check.* `context.library-first`: a write-time note, born warn, that names the library when a Write, Edit or Bash write adds a
hand-rolled retry loop, date parse or validation chain to `.py`, `.js`/`.ts` or `.sh` source. The problems are data:
one detector per row of `context-rules/user/library-first.tsv`. It fires where Harbor's injection hook is installed;
`contracts/member-context-rules.tsv` has no row for it, so a member laptop does not get it. Beyond those detectors,
review only: the `design` lens, "Hand-rolled where a library exists".

*Why.* A vetted library carries the edge cases a hand-roll rediscovers one incident at a time. The rule as standing
text did not bind; the reasoning and the measurement are in the comment of `context-rules/user/library-first.md`.

### CD2 · A second case before a system

A controller, adapter, plugin point or config-driven system is built only once a second case exists. One case stays
a plain function. The moment index says it at the moment of writing new code (`docs/agent/INDEX.md`, the row "about
to write a new script, helper or module"); the doctrine, "one adapter is a hypothetical seam; two is a real one", is
`docs/explanation/modularity.md` (the shape question).

*Check.* Review only: the `design` lens, "A seam with one side" and "The wrong abstraction". For splitting an existing
file, `sh bin/lint-module-shape.sh --seam <file>` says whether the split is earned (AGENTS.md, "Module shape").

*Why.* A seam with one side is indirection with a design word on it: it costs every reader and buys nothing until
something varies across it.

### CD3 · Per-client policy is data

Anything that differs per client, tenant, market or source (a threshold, a mapping, an on/off) is a row, a seed or a
config entry read by shared code. Shared code never branches on a client's name.

*Check.* Review only in Harbor: the `design` lens, "A case hard-coded into shared code". A deterministic literals
check exists downstream, not in this tree.

*Why.* A branch per client turns every new client into a code change and a release, and the policy can no longer be
read or audited in one place.

### CD4 · A fix starts red

A bug fix or new behaviour starts with a test that fails without the change, for the reported reason; the smallest
change turns it green; no test is deleted, skipped or loosened to get there. A test that cannot fail is a defect
(`policy/constitution.md`, №2 rule 10). What done looks like is the "Test first" section of
`skills/test-strength/SKILL.md`.

*Check.* `check.gate-test-edits`, warn: `gate-push` prints a WARN for each test file a branch deletes, each skip or
focus marker it adds, and each test whose diff removes more assertions than it adds; it never refuses. That the test
was red first: review only, the `tests` lens ("Would the tests fail if this change were reverted?").

*Why.* A green that was never red proves nothing about the change; loosening a test to reach green is the
reward-hacking shape the check above reports.

### CD5 · No silent fallback

An error is surfaced, logged with its cause, or re-raised. It is never swallowed into a default that reads as
success: no empty catch, no ignored exit code, no `|| true` over a step whose failure matters.

*Check.* Review only: the `failure-handling` lens (`skills/audit-review-fanout/lenses/failure-handling.md`).

*Why.* A false green is a defect: a failure turned into a default is found later, further from its cause.

### CD6 · One tool owns dependencies

Where a repo declares uv or bun its dependency owner, every build surface (Dockerfile, workflow, justfile, Makefile,
script, `package.json` scripts) uses that tool, never pip, venv, pipx or the npm family.

*Check.* `context.toolchain-owner`: a write-time note, born warn, naming the uv or bun form when a Write or Edit adds
such a command (`context-rules/user/toolchain-owner.md`). That file says the repo-wide gate is the scaffolder's; this
note is the write-time half.

*Why.* Two owners of one lockfile drift, and a build that installs a different way from the developer's tests a
different program.

### CD7 · Complexity and style are linted, not argued

A repo lints each language with its own tool and fails on the configured caps. What this tree derives:

| Language | Lint | Caps from config | Enforced by |
|---|---|---|---|
| POSIX sh | shellcheck, its POSIX findings (SC3xxx) only; `.shellcheckrc` | none | `posix.shellcheck` |
| TypeScript (`tools/ui`) | eslint, the scaffolder's profile (`tools/ui/eslint-profile.mjs`) | `complexity` 10, `max-params` 5, `max-depth` 4, at error | `tests/status/console/unit.test.sh`; the copy is held by `status.ui-gates-copied` |
| Python | none in this tree | none | review only |

`evals/quality/quality.toml` sets ruff rules and `max_complexity = 10` under `[scoring]`: they score the code an
agent writes in the quality bench, and lint no repo. They are not a cap.

*Why.* A cap a linter holds is not argued in review, and review time goes to what no linter can see.

## Not yet enforced

Proposals only: none is built, and encoding one is a person's decision (AGENTS.md, "Encoding a fix is a human-gated
act").

| Rule | Today | A check that would close it |
|---|---|---|
| CD1 | note on three problems, three languages | more detector rows in `library-first.tsv`; promotion to block by a person's PR |
| CD2 | review only | a lint over added lines that flags a new interface, protocol or abstract class with one implementation |
| CD3 | review only in Harbor | the downstream literals check, generalised over a register of client names and carried by the kit |
| CD4 | warn on loosened tests; red-first by review | a `gate-push` warning for a `fix` commit that touches source and no test |
| CD5 | review only | a lint over added lines for empty catch blocks, bare excepts and `\|\| true` on a command whose status is used |
| CD7, Python | review only | a ruff config with the complexity cap, rendered into each Python repo by the scaffolder |