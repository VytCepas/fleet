# Enforcement guide — guards, escape hatches, and per-surface wiring

Reference detail for the enforcement rules stated in [AGENTS.md](../../../AGENTS.md).
The rules live there; this guide holds the mechanics so the always-loaded
instruction file stays lean (PI-657, epic #641).

## `prod_guard` — destructive infra/DB commands

Destructive infra/DB commands are flagged by the `prod_guard` hook: it **asks
interactively** in normal sessions and **hard-blocks in fully autonomous
mode**. Escape hatch: `safety.allow` in `.agents/config.yaml`.

On the non-Claude surfaces (Codex/Cursor/Antigravity) the same guard fires via
the shared adapter (`.agents/hooks/admission_agent_adapter.py`) and hard-blocks
wherever the surface actually enforces the hook (those surfaces are
non-interactive, so "ask" isn't possible). Hook enforcement is best-effort and
surface-dependent — e.g. some Codex versions gate project-scoped hooks behind
a one-time trust/enable step — so treat it as a guardrail, not a guarantee
(PI-394). The real guarantee is credential separation: production credentials
belong to review-gated CI jobs, never to a shell an agent runs in (ADR-012).

## `package_guard` — supply-chain install check

`uv add` / `bun add` / `pip install` / `npm install` / `cargo add` are checked
against the PyPI/npm/crates.io registry before the install runs: a name that
doesn't exist (likely a typo or hallucinated dependency) or that's
suspiciously close to a popular package (possible typosquat) is flagged by the
`package_guard` hook — same ask/hard-block split as `prod_guard`. Network
failures fail open (never blocks an install just because the registry couldn't
be reached). A guardrail, not a substitute for lockfile pinning and hash
verification (PI-564).

## Release-age hold — new versions wait 7 days

A lockfile pins whatever was newest when it was written, poisoned or not. So the
resolvers only take versions published at least 7 days ago: `exclude-newer` in
`pyproject.toml`, `minimumReleaseAge` in `bunfig.toml`, and `minimumReleaseAge`
in `renovate.json` so update PRs ask for nothing the resolver would refuse.
Don't lower the hold to get a fresh release. Exempt that one package instead
(`exclude-newer-package` / `minimumReleaseAgeExcludes`).

## Secret scan

The pre-commit hook refuses a commit when gitleaks is missing, for a
contributor without mise and for a CI job that commits too. `git commit
--no-verify` is git's own emergency bypass; CI still scans. `.gitleaks.toml`
allows one line: the hash map in `.agents/config.yaml`.

## Claude Code sandbox

`.claude/settings.json` turns the Bash sandbox on and refuses unsandboxed
retries. It runs on macOS, Linux and WSL2 (Linux needs `bubblewrap` and
`socat`). Where it is unavailable, Windows included, commands run unsandboxed
and `/status` says why; if it fails to initialize, the first command is refused
and later ones run unsandboxed. In an unprivileged container see
`sandbox.enableWeakerNestedSandbox`. To turn it off on one machine, put
`{"sandbox": {"enabled": false}}` in `.claude/settings.local.json`.

What follows from it:

- Git over SSH cannot reach your keys inside the sandbox. To let Claude push,
  add `"sandbox": {"excludedCommands": ["git push *", "git fetch *", "git pull *"]}`
  to your own settings; those commands then run unsandboxed, under the
  permission rules.
- `Read` deny rules also bind sandboxed commands, so a **committed** file that
  matches one (a test fixture, an `.env.test`) shows as deleted to git there,
  and commits fail. Rename the file, or narrow that rule in a reviewed change.
- Sandboxed commands write to the project, the temporary folder and the
  language's package cache. Other folders go in
  `sandbox.filesystem.allowWrite`.
- That package cache is shared with your other projects and is not checked
  again, so code a sandboxed command writes there can run later outside the
  sandbox.

Managed (organization) settings win: a project cannot loosen them.

## Locked image builds

The Dockerfile (container delivery) installs from the lockfile only. Before the
first build of a new project, write the lockfile and commit it: `uv lock`
(Python), `bun install` (Node), `go mod tidy` (Go), `cargo generate-lockfile`
(Rust).

## Git hooks install themselves

`pre-commit`, `pre-push` and `commit-msg` (`.github/hooks/`) are copied into
`.git/hooks/` by `.agents/scripts/install-hooks.sh`. Nobody runs it by hand:
the session-setup hook calls it on every session start and `just setup` calls
it too. It is idempotent (a hook already identical to its source is left
alone). A hook is local feedback only; `ci-gate` is what binds, and it binds
whether or not a hook ran.

## A review before the push (opt in)

Nothing is asked until the project says so. Once `.agents/ship.config` holds the
line `agent-review required`, and the `gate-review` tool is on PATH, `pre-push`
refuses a branch that `gate-review check` does not name as reviewed, and prints
the command that records a review. Every branch in the push is checked. The file
is read from the pushed commit and from the default branch on `origin`, never
from the working tree, and either one is enough: the change that turns the rule
off needs one last review.

- No review needed: tags, branch deletions, and a branch that changes only
  Markdown under `docs/`, `README.md`, `CHANGELOG.md` or `CONTRIBUTING.md`
  compared with the default branch. Markdown an agent loads is not docs, wherever
  it lies: `AGENTS.md`, `CLAUDE.md`, `CLAUDE.local.md`, `SKILL.md`, `MEMORY.md`,
  and anything in a dot folder such as `.claude/`. A project with
  `.agents/review-tiers.tsv` leaves the docs question to `gate-review`.
- A `gate-review` that crashes or answers nothing refuses the push: no answer is
  not a review. `git push --no-verify` is the way past a broken tool.

## Workflow security — safe defaults and `zizmor`

The `zizmor` job (also `just lint`, when zizmor is installed) reads
`.github/workflows/` for unpinned actions, persisted logins, broad permissions,
cache poisoning and script injection. Fix a finding; where it cannot be fixed, put
`# zizmor: ignore[<audit>] <one line why>` on the reported line.

When you add a job: keep the top level at `contents: read` and grant more on that
job only; set `persist-credentials: false` on the checkout unless a later step
pushes or fetches; restore no shared cache in a job that publishes.

## Gate-weakening guard

A gate that anyone can quietly loosen is not a gate. Three mechanisms hold it:

- **`ci-gate` needs every quality job** the scaffold ships: lint-and-test,
  secret-scan, semgrep (PRs and pushes scan only findings new since the base commit),
  zizmor,
  license-scan, integration-tests (python), build-image with Trivy and
  dockerfile-lint (delivery service), governance (overlay). A job the preset
  does not ship is not in the list. `Check PR title, branch, and linked issue`
  (validate-pr) is a second required context set by `setup-github.sh`.
- **CODEOWNERS** (when an owner is set) covers `gates/`, `.github/hooks/`, `.agents/scripts/`, `.agents/hooks/`,
  the CI workflows, `justfile`, `naming-exemptions.tsv` and CODEOWNERS
  itself, so editing a gate needs the owner's review.
- **`gates/baseline-growth.sh`** (the scaffolded justfile runs it in
  `just gate-checks`, so in `just lint`; a hand-written justfile has to call the
  `gates/*.sh` scripts itself) fails when any `gates/*baseline*` file gains a line against the base branch.
  A baseline only shrinks; fix the finding. A deliberate, reviewed growth adds
  a comment `# baseline-growth-ok: <why, ticket>` to that baseline file in the
  same change; the owner sees it in review.

`gates/config-check.sh` (also in `just gate-checks`) turns three rules that
were prose into failures: `mise.toml` has only `[tools]`; the 7-day release-age
hold is still in `pyproject.toml`, `bunfig.toml` and `renovate.json`; no
`allowJs` and no `.js`/`.jsx` product file next to a `tsconfig` (accepted
legacy files are listed in `gates/js.baseline`, which only shrinks). When the
auto memory tier is on, `lint-memory.sh` runs there as well.

`gates/drift-check.sh` (also in `just gate-checks`) fails when a shared file, one
the template ships and every project runs alike (gate scripts, hooks,
scripts, rules, skills, workflows), was edited or deleted here. Change it in the template and
upgrade, or put it back with `sh gates/drift-check.sh --restore <path>`. A
difference this project needs is a row under `drift.accepted` in
`.agents/config.yaml`, with a reason; `--rows` prints the rows. A row holds for
one exact content, so a later edit is red again. After an upgrade conflict resolved by
hand, run `project-init upgrade --adopt-base <path>` first; what still differs needs a row. Files a project fills in
(AGENTS.md, docs, the justfile, tool configs, `ci.yml`, `deploy*.yml`) are never judged.

## Per-surface wiring matrix

Only the Claude Code path is functionally CI-tested. Agent overlays are
validated by contract tests on the rendered files, not by running those
agents; the real security boundary for every agent is the git/CI enforcement
described in AGENTS.md.

- **Codex** — skills are discoverable under `.agents/skills/`; the command +
  destructive-command (`prod_guard`) + package-guard (`package_guard`) guards
  are wired via `.codex/hooks.json` (adapter:
  `.agents/hooks/admission_agent_adapter.py`). **Advisory**: some Codex versions
  gate project-scoped hooks behind a one-time trust/enable step before they
  fire, so git + CI remain the real boundary.
