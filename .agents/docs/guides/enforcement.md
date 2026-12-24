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

## Git hooks install themselves

`pre-commit`, `pre-push` and `commit-msg` (`.github/hooks/`) are copied into
`.git/hooks/` by `.agents/scripts/install-hooks.sh`. Nobody runs it by hand:
the session-setup hook calls it on every session start and `just setup` calls
it too. It is idempotent (a hook already identical to its source is left
alone). A hook is local feedback only; `ci-gate` is what binds, and it binds
whether or not a hook ran.

## Gate-weakening guard

A gate that anyone can quietly loosen is not a gate. Three mechanisms hold it:

- **`ci-gate` needs every quality job** the scaffold ships: lint-and-test,
  secret-scan, semgrep (PRs and pushes scan only findings new since the base commit),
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
