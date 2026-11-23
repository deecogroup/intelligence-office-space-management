# Team workflow agreement — DC-7

Status: pending team review. No approvals or GitHub enforcement are claimed.

## Proposed baseline

- Integration: `develop`; production history: `main`.
- Normal PRs: merge commit with a shared feature prefix, one non-author human approval.
- Selective releases: branch from actual PROD, cherry-pick selected DEV PR merge commits with -m 1 -x, and retest.
- Release PRs: merge commit, two human approvals including relevant owners.
- Every commit and PR title begins with the shared feature ID, e.g. [DC-7].
- Invalidate stale approvals and require resolved conversations and checks on
  the final candidate before merging.
- No direct commits/pushes to develop or main. DEV branch protection is unavailable; agents must enforce the PR workflow.
- Production: approved immutable `vX.Y.Z` tag and environment approval.

## Checks to agree

Since #17 the repository has CI in `.github/workflows/ci.yml` with these fixed job
names: `backend-checks`, `frontend-checks`, `migrations-check`, `secret-scan`,
`image-build` and `docs-check`. Application jobs are skipped for docs-only changes
(a skipped job counts as passed); `secret-scan` and `docs-check` always run.
Do not mark a check required until it has run successfully on `develop`.

## Sign-off record

Complete these entries in a reviewed PR; keep status pending until real team
members confirm the decisions. Link the approval discussion and settings evidence.

Decided in the #17 spec on 21 Nov 2026 (team confirmation still to be recorded below):

- Decision owner: Di Truong (#17 owner); team confirmation: pending
- Feature reviewer(s) and minimum approval count: one reviewer per PR, not the author.
  Any developer may review; the module owner in `.github/CODEOWNERS` is preferred. Enforced
  by process only, because GitHub branch protection is not available on this plan.
- Release reviewer(s), code owners and sensitive paths: two approvals including the owner of
  the changed modules. Code owners: Vy `directory`, Thuy `parking`, Ti `billing`,
  Bao `channels`, Di `platform`, `.github` and `infra`. Sensitive paths: `.github/`, `infra/`.
- Required check names: `backend-checks`, `frontend-checks`, `migrations-check`,
  `secret-scan`, `image-build`, `docs-check`. Successful run links: pending (first run on
  `develop`).
- Process enforcement in place of branch protection: the PR template checklist, CODEOWNERS,
  the rule that agents never push to `develop` or `main`, and a weekly check by Di of direct
  pushes with `git log --first-parent`.
- DEV deployment mode and QA owner: pending (#19)
- PROD approvers and rollback owner: pending (#19)
- Branch/tag ruleset and production environment evidence: not available on this plan; revisit
  if the organisation upgrades
- Agreement date and approval discussion link: pending

## Walkthrough evidence

- Ticket: DC-7 — reusable development workflow.
- Branch: `DC-7.setup-git-branching-skill`; target: `dev`.
- Local verification: record actual results in the PR.
- Draft PR URL and human reviewers: pending publication.
- Team acceptance and enforcement verification: pending.

The implementation can prepare this agreement; team consensus and production
configuration remain separate actions requiring the named owners.
