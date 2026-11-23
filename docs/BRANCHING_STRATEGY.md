# Branching, PR, release and rollback policy — DEV + PROD

**Status: PROPOSAL — team must explicitly approve before enforcement.**

## Environment mapping

| Environment | Source | Deployment policy |
|---|---|---|
| DEV | `develop` | Deploy automatically or manually after CI succeeds, as decided by team |
| PROD | Immutable tag `vX.Y.Z` on `main` | Explicit release approval; GitHub protected environment; deploy the exact reviewed tag |

The names `develop` and `main` are policy decisions, not requirements of the Skill format.

## Branches and targets

| Change | Base | PR target | Merge method |
|---|---|---|---|
| `feature/H10P-765-amount-per-visit` | `develop` | `develop` | Squash |
| `fix/H10P-763-template-order` | `develop` | `develop` | Squash |
| `refactor/H10P-801-cleanup`, `chore/...`, `docs/...` | `develop` | `develop` | Squash |
| `release/v1.4.0` | QA-accepted `develop` commit | `main` | Merge commit (preserve ancestry) |
| `hotfix/H10P-800-critical-error` | actual deployed PROD tag | `main` | Merge commit preferred; propagate fix to `develop` |

`main` may contain a newer approved release than the currently deployed tag. Use the *actual deployed* tag when preparing hotfix, and check whether main contains newer unreleased changes before merging. Don't deploy unrelated features accidentally.

## Human review and CI: proposed agreement

- No direct pushes or force pushes to protected `develop` and `main`; enforce via GitHub Rulesets/branch protection.
- All PRs: 1 non-author human approval minimum. Critical paths or PROD promotion: 2 approvals, including appropriate code owners. Team must agree what is critical and whether 2 are required for all releases.
- Required checks (must exist first): `lint`, `unit-tests`, `build`, `security-scan`; `integration-tests` when reliable and relevant.
- Require successful checks on final candidate, resolve review threads, dismiss stale approvals when code changes, block merge on failed checks.
- Require CODEOWNERS review where applicable. Multiple CODEOWNERS groups on one line do **not** guarantee sign-off from every group; coordinate that separately if needed.
- Normal feature PRs squash-merge; release PRs use merge commits to maintain `develop` → `main` ancestry and permit later synchronizations.
- Don't grant AI agent permission to auto-approve, merge, tag, or deploy.

## DEV verification and release cut

1. Merge a reviewed feature PR into `develop`.
2. CI passes; authorized DEV deployment completes.
3. QA records acceptance against an explicit DEV commit SHA. If QA fails, fix via another PR into `develop` and retest.
4. Select QA-accepted commit. Create `release/vX.Y.Z` from that commit; freeze scope.
5. If scope includes newer pending features, stabilize with feature flags or prepare a separate agreed release branch. Do not assume `develop` always exactly matches the desired release.
6. Apply only release-specific fixes to `release/vX.Y.Z`; verify again. Merge/pick those fixes back into `develop` through PR.
7. PR `release/vX.Y.Z` into `main`; recheck CI and 2 release reviewers (or approved team threshold). Use **merge commit**; resolve conflicts without silently dropping changes.
8. Tag resulting `main` commit `vX.Y.Z`; secure approval for PROD deployment of the exact tag. Check DB migration compatibility, secrets and config per environment.
9. Run smoke tests, capture release notes, owner, deploy SHA/tag and rollback target. Disable feature flag or roll back to prior known-good tag if necessary, according to the deployment plan.
10. Synchronize any divergent approved hotfix/release changes into `develop` through PR, and confirm branch comparison before next release.

## Hotfix flow

1. Identify the exact currently deployed PROD tag/commit.
2. Create `hotfix/<ticket>-<description>` based on it.
3. Implement smallest fix, test, open PR targeting `main`; urgent review still required.
4. If `main` contains additional unreleased features, *do not blindly merge and tag main*. Coordinate isolated release branch or other approved procedure so no unwanted changes enter PROD.
5. Tag PATCH, deploy with protected-environment approval, smoke test.
6. Backport the fix to `develop` through a separate PR; verify next release contains it.

## Team decision record (fill before enforcement)

- [ ] Who can approve feature PRs? Who can approve release PRs?
- [ ] Which paths need 2 approvals and which code owners?
- [ ] Exact required CI workflow job names, and whether integration tests are blocking?
- [ ] Is DEV deployment automatic on `develop`, or manually approved?
- [ ] Who approves PROD deployment? Which environment reviewers are required?
- [ ] Is the freeze/release branch mandatory for each production promotion?
- [ ] How are DB migrations, feature flags, rollback and hotfix conflicts managed?
- [ ] Which SemVer interpretation and release-note format is used?

## Worked example

See `docs/HOW_TO_USE_SKILL.md` for full steps and prompts.
