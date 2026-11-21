# How to install and use the Git Branching Workflow Skill

## 1. Install into a repository

Copy these **including hidden files** into the repository root:

```text
.github/skills/git-branching-workflow/SKILL.md
.github/PULL_REQUEST_TEMPLATE.md
.github/CODEOWNERS.example  # edit and rename to CODEOWNERS
 docs/BRANCHING_STRATEGY.md
 docs/HOW_TO_USE_SKILL.md
```

On macOS Finder: press **Cmd + Shift + .** to show `.github`. In a terminal:

```bash
unzip -l git-branching-workflow.zip
ls -la .github/skills/git-branching-workflow
```

Commit the files via PR. Set up branches `develop` and `main` if not already present, and then configure GitHub rulesets and a `production` environment. **Do not enable example CODEOWNERS verbatim**; replace owners with real GitHub teams. Review all proposed checks; required job names must match real CI jobs.

## 2. Invoke the Skill with an agent

Ask the assistant to **use `git-branching-workflow`**. Supported tools discover repository Skills according to their own version/configuration. If a tool doesn't load `.github/skills` automatically, point it at the `SKILL.md` path or copy/symlink instructions into that tool's supported Skills location. Verify the agent cites the policy file before making Git changes.

Example start-a-ticket prompt:

> Use `.github/skills/git-branching-workflow/SKILL.md` and follow `docs/BRANCHING_STRATEGY.md`. Implement H10P-765 on a feature branch from `develop`, add tests, prepare a draft PR targeting `develop`. Do not merge, tag or deploy.

Example release prompt:

> Following `git-branching-workflow`, draft a release plan for v1.4.0 from the DEV QA-approved commit. List included PRs, checks, reviewers, rollback plan and GitHub steps. Do not merge/tag/deploy until approved.

Example review prompt:

> Check this PR against `git-branching-workflow`: source and destination branches, ticket, changed paths, test evidence, CI checks, human approvals, review threads and deployment risk. Report blockers; do not approve on behalf of humans.

Example hotfix prompt:

> Following `git-branching-workflow`, propose a hotfix for H10P-800 based on the exact current PROD tag. Check for unreleased changes on `main`. Prepare PR and backport plan, but do not merge or deploy.

## 3. Walkthrough: change H10P-765, DEV to PROD

**A. Start from DEV branch**

```bash
git fetch origin
git switch develop
git pull --ff-only origin develop
git switch -c feature/H10P-765-amount-per-visit
# implement + tests; run project checks
git add -A
git commit -m "feat: support amount per visit (H10P-765)"
git push -u origin feature/H10P-765-amount-per-visit
gh pr create --base develop --draft --title "feat: support amount per visit (H10P-765)"
```

Fill PR template; mark ready when test evidence is ready. Wait for approvals and green required checks. Authorized maintainer squash-merges into `develop`.

**B. DEV validation**

CI builds `develop` and deploys to DEV (if that is the approved mechanism). Confirm deploy SHA, run smoke/integration tests and obtain QA acceptance against commit SHA. Fix failures via another `fix/...` PR into `develop`.

**C. Cut and promote a release**

After team selects QA-accepted `develop` commit and agrees version:

```bash
git fetch origin
git switch develop
git pull --ff-only origin develop
# Ensure HEAD is the agreed QA-accepted SHA; otherwise use an explicit agreed SHA.
git switch -c release/v1.4.0
git push -u origin release/v1.4.0
gh pr create --base main --head release/v1.4.0 --title "release: v1.4.0"
```

Release PR gets required checks and reviewers. Authorized maintainer uses **merge commit**, not squash, to merge into `main`. If release branch had fixes, merge them back to `develop` through PR. Do not overwrite `main` to match `develop`.

**D. Release PROD**

After PR merged, choose the **approved `main` commit SHA**, create the annotated tag under authorized control (example only):

```bash
git fetch origin
git switch main
git pull --ff-only origin main
git tag -a v1.4.0 <APPROVED_MAIN_SHA> -m "Release v1.4.0"
git push origin v1.4.0
```

Deploy the immutable `v1.4.0` tag through a GitHub Actions job with `production` environment approval, run smoke tests, record result and rollback tag. Don't deploy from a moving branch ref.

## 4. GitHub settings to enforce

1. Ruleset for `develop` and `main`: PR required, approvals, required checks, resolved conversations, no direct push or force-push, enforce for admins where appropriate.
2. Required checks: actual existing job names such as `build`, `lint`, `unit-tests`, `security-scan`; only configure after CI exists.
3. `CODEOWNERS`: real team handles and code owner review. If each of multiple teams must approve, implement additional policy/process rather than relying only on multiple handles in CODEOWNERS.
4. Environment `production`: required reviewers, deployment branch/tag policies and least-privilege secrets.
5. Protect `v*` release tags with rulesets as supported. Restrict who may create them.
6. Use separate DEV/PROD configuration and credentials; no production secrets on DEV jobs.

## 5. Validation checklist

- [ ] Skill present at `.github/skills/git-branching-workflow/SKILL.md`
- [ ] Agent can find or is explicitly directed to Skill
- [ ] Branch feature PR base is `develop`, not `main`
- [ ] CI and reviewer conditions actually block merging
- [ ] DEV deploy reports exact commit SHA
- [ ] Release PR targets `main` and is merge-committed
- [ ] PROD deployment uses approved immutable tag and human gate
- [ ] Hotfix comes from deployed PROD tag and reaches `develop` afterward
