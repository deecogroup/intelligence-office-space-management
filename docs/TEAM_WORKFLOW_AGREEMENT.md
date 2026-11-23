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

This repository currently contains documentation and no CI workflows or
application test commands. Do not configure nonexistent required checks.
For DC-7, record local Skill validation and `git diff --check` in the PR.
Build, unit and integration tests are not applicable to the current contents.

Before adding application code, agree and implement the exact job names for
lint, unit tests, build and security scanning; decide when integration tests
must block a merge. Run each workflow successfully before marking it required.
Documentation PRs need an agreed documentation check rather than application
jobs that never run for their paths.

## Sign-off record

Complete these entries in a reviewed PR; keep status pending until real team
members confirm the decisions. Link the approval discussion and settings evidence.

- Decision owner: pending
- Feature reviewer(s) and minimum approval count: pending
- Release reviewer(s), code owners and sensitive paths: pending
- Required check names and successful run links: pending
- DEV deployment mode and QA owner: pending
- PROD approvers and rollback owner: pending
- Branch/tag ruleset and production environment evidence: pending
- Agreement date and approval discussion link: pending

## Walkthrough evidence

- Ticket: DC-7 — reusable development workflow.
- Branch: `DC-7.setup-git-branching-skill`; target: `dev`.
- Local verification: record actual results in the PR.
- Draft PR URL and human reviewers: pending publication.
- Team acceptance and enforcement verification: pending.

The implementation can prepare this agreement; team consensus and production
configuration remain separate actions requiring the named owners.
