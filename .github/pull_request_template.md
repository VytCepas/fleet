<!-- PR Title Format: type(PROJECT-123): description  OR  type: description (no linked issue) -->
<!-- Valid types: feat | fix | chore | docs | test -->

## Summary

Closes #<!-- issue number -->

<!-- 2-4 bullet points describing what changed and why -->

-

## Changes

<!-- List the key files/components changed -->

-

## Reuse and docs

<!-- Both lines are required before the PR leaves draft; validate-pr checks them. -->
<!-- Reuse: "none" if nothing was hand-built, else what you built, the library you rejected, why, and when to revisit. -->
<!-- Docs: the docs you read and their version, or "n/a" for a change that touches no framework or library API. -->

Reuse: <!-- e.g. none | date picker hand-built; rejected <lib> (bundle size); revisit if it needs ranges -->
Docs: <!-- e.g. framework docs shipped in node_modules for the locked version | n/a -->

## Risk

<!-- One of low | med | high; also apply the label risk:<tier>. watch-pr.sh reads it to size the review (config review_cycles_<tier>). low = docs/comments, med = ordinary product code, high = migrations, auth, money, data deletion. -->

Risk: <!-- low | med | high -->

## Test plan

- [ ] Tests pass
- [ ] Lint passes
- [ ] Manual smoke test (describe what you clicked/ran)
