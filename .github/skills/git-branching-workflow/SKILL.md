---
name: git-branching-workflow
description: Follow the repository's develop/main Git branch, pull request, CI, release and hotfix policy. Use when starting a ticket, creating a branch or PR, reviewing, merging, deploying to DEV, preparing a PROD release, or fixing production.
---

# Git branching workflow — develop and main

Read `docs/BRANCHING_STRATEGY.md`, `docs/HOW_TO_USE_SKILL.md`, and
`.github/PULL_REQUEST_TEMPLATE.md` when they exist before taking action. This
skill is an instruction, **not** a GitHub permission enforcement mechanism.

Read `docs/TEAM_WORKFLOW_AGREEMENT.md` for proposed checks and pending team
decisions. Verify real rulesets and CI before claiming enforcement. Branch
protection may be unavailable on the current plan; enforce the branch-and-PR
workflow in agent behavior even when GitHub accepts direct pushes. For branch
names, bases, PR targets and merge methods, this skill supersedes older
examples in those supporting documents. Documentation-only changes need
relevant local checks; report application tests as not applicable when no
application exists.

## Branches and targets

| Change | Branch name | Base | PR target | Merge method |
| --- | --- | --- | --- | --- |
| Feature | `feature/H10P-765.amount-per-visit` | `develop` | `develop` | Squash |
| Bug fix | `fix/H10P-763.template-order` | `develop` | `develop` | Squash |
| Refactor / chore / docs / test | `refactor/H10P-801.cleanup`, `chore/...`, `docs/...`, `test/...` | `develop` | `develop` | Squash |
| Release | `release/v1.4.0` | QA-accepted `develop` commit | `main` | Merge commit (preserve ancestry) |
| Hotfix | `hotfix/H10P-800.critical-error` | Actual deployed PROD tag | `main` | Merge commit preferred; propagate fix to `develop` |

- `develop`: integration branch. Changes enter only via reviewed, authorized
  PR merges; successful merges trigger DEV CI/deployment.
- `main`: PROD code branch. Verify actual protection settings. Tagged releases
  are eligible for PROD after explicit approval.

### Branch naming

- Format: `<type>/<TICKET-ID>.<description>`.
- `<type>` is one of `feature`, `fix`, `refactor`, `chore`, `docs`, `test`,
  `release`, `hotfix`.
- `<TICKET-ID>` is `<PREFIX>-<number>`, e.g. `DC-99` →
  `feature/DC-99.parking`.
  - `<PREFIX>` is the project's ticket prefix from the `create-github-issue`
    configuration: `configs/<project-slug>.json` in
    `deecogroup/dee-co-claude-skills`, field `prefix` (2 to 4 uppercase
    letters, e.g. `DC` for DeeCo). Read it locally if the repo is checked
    out, otherwise with
    `gh api repos/deecogroup/dee-co-claude-skills/contents/configs/<project-slug>.json --jq .content | base64 -d`.
  - The prefix belongs to the project, not the repository. If the project is
    not clear from the request or the repository, list `configs/` and ask
    which project. Never invent a prefix.
  - If the user gives a full ID (e.g. `DC-99` or an issue title
    `[DC-0099] ...`), copy it exactly. If the user gives only a number
    (e.g. `99`), add the project prefix and keep the number as given:
    `DC-99`.
- `<description>` is short lowercase kebab-case, e.g. `amount-per-visit`.
- Multiple branches for one ticket share the ID and use distinct
  descriptions, e.g. `feature/H10P-755.payment-api` and
  `feature/H10P-755.payment-ui`.
- Release branches are `release/vX.Y.Z` (no ticket ID).
- Use `chore` for onboarding/administration and `docs` for documentation.

## Mandatory branch safeguards

- Never create implementation commits directly on `develop` or `main`,
  including documentation, skill, configuration, quick fixes and reverts.
  Never push a local branch or commit directly to either remote branch. Update
  them through reviewed, authorized PR merges only.
- Before editing task files, inspect the current branch and worktree. If on
  `develop` or `main`, create or switch to the appropriate task branch first.
  For an existing dirty worktree, preserve changes and move them to the task
  branch only when safe; do not reset, discard or automatically stash them.
  If switching is blocked, stop dependent edits/commits and report the blocker.
- Immediately before every commit and push, recheck `git branch --show-current`
  and `git status --short`. Stop if HEAD is detached or the current branch is
  `develop` or `main`. Push the task branch using an explicit same-name
  refspec, e.g. `git push -u origin HEAD:refs/heads/feature/H10P-765.amount-per-visit`;
  never use an implicit push or a refspec targeting `develop` or `main`.
- If task commits already exist locally on `develop` or `main`, preserve them
  on a task branch and report the situation. Do not push them to the shared
  branch, reset shared history or force-push to repair it. If already
  published, prepare a reviewed correction/revert PR.
- A successful push is not evidence of policy compliance or branch protection.
  Missing protection never permits skipping PR, CI or human review.

## Start a ticket: create the branch

When the user invokes this skill with a ticket, read the ticket title and
requirements already supplied in the conversation or available locally. Use
them to pick the branch type, ticket ID and a short kebab-case description.
Do not ask for requirements, acceptance criteria, account details or GitHub
connectivity before creating the branch.

Creating the local branch is the default outcome of starting a ticket. Do not
implement code, update issues, commit, push or open a PR unless the user
separately requests it.

1. Choose the type from the ticket: new behavior → `feature`, defect → `fix`,
   production emergency → `hotfix`, restructuring → `refactor`, admin or
   tooling → `chore`, documentation → `docs`, tests only → `test`. If only an
   ID is available, use `chore/<TICKET-ID>.task`. If no ID can be established,
   ask for it before creating a branch.
   Build `<TICKET-ID>` as `<PREFIX>-<number>` using the project prefix from
   the `create-github-issue` config (see **Branch naming**), e.g. ticket `99`
   in DeeCo → `feature/DC-99.parking`.
2. Inspect `git status` and refs, then `git fetch origin` when available.
3. Pick the base from the table:
   - `feature`, `fix`, `refactor`, `chore`, `docs`, `test` → `origin/develop`.
     If fetching is unavailable, use existing `origin/develop` or local
     `develop` and disclose that freshness was not verified. Never silently
     fall back to `main`; report the missing base.
   - `hotfix` → the actual deployed PROD tag (e.g. `v1.4.0`). Confirm it from
     deployment records or the user; do not assume latest `main` or latest tag.
     If it cannot be verified, ask before creating the branch.
   - `release` → the QA-accepted `develop` commit SHA. Confirm the SHA with
     the user/QA record; do not use the moving tip of `develop` unless it is
     confirmed as the accepted commit.
4. Create the branch, e.g.
   `git switch -c feature/H10P-765.amount-per-visit origin/develop`.
5. Preserve unrelated changes. If switching would overwrite them, create the
   branch ref without switching (`git branch <name> <base>`); do not stash,
   reset or discard user work.
6. If the branch already exists, reuse it without resetting it. Report the
   branch name, base (ref and SHA), and whether it is checked out. Report
   actual Git errors rather than replacing the action with an interview.

## Implementation and PR (when requested)

1. Inspect repo, current branch, worktree, CI and rulesets; never overwrite
   uncommitted work.
2. Implement on the task branch. Prefix every commit subject with
   `[<TICKET-ID>]` followed by a Conventional Commit subject, e.g.
   `[H10P-765] feat: support amount per visit`. PR titles use the same prefix.
3. Before the PR, run configured lint, build, unit tests and relevant
   integration/security checks. Never claim passing checks without evidence.
   Scan the diff for credentials.
4. Open a **draft PR to `develop`** with issue, summary, test evidence,
   rollout risk and rollback; request human reviewers. Don't self-approve or
   treat AI review as approval.
5. Merge only when required checks pass, threads are resolved, and human
   approval is confirmed; obtain explicit authorization. Use **Squash and
   merge** into `develop`. Verify the squash commit subject is the PR title
   with the ticket prefix, e.g. `[H10P-765] feat: support amount per visit (#42)`.
6. Confirm DEV deployment and QA/UAT acceptance before release. Never claim
   DEV is deployed without deployment evidence.

## Release to PROD (when requested)

1. Get the QA-accepted `develop` commit SHA. Fetch `origin` and verify the
   SHA exists on `origin/develop`.
2. Create `release/vX.Y.Z` from that SHA:
   `git switch -c release/v1.4.0 <QA_ACCEPTED_SHA>`. If it already exists,
   inspect its base and reuse it without resetting.
3. Only release-stabilization fixes go on the release branch, each via a
   reviewed PR into `release/vX.Y.Z`. Do not add new features.
4. List the tickets included (`git log <PROD_TAG>..release/vX.Y.Z --oneline`)
   and record them, the base SHA, tests and the rollback tag in the release PR.
5. Open a PR from `release/vX.Y.Z` to `main` and merge with **Create a merge
   commit** to preserve ancestry. Never squash or rebase a release.
6. After approval, tag the merged `main` commit `vX.Y.Z` and deploy **that
   exact tag** with authorized approval; smoke test and record the rollback
   target. Do not create tags or deploy on your own authority.
7. If the release branch received fixes, bring them back to `develop` via a
   reviewed PR (merge `main` or the release branch into a sync branch, then PR
   to `develop`).

## Hotfix (when requested)

1. Verify the actual deployed PROD tag; branch from it:
   `git switch -c hotfix/H10P-800.critical-error v1.4.0`.
2. Fix, test, and open an expedited PR to `main` with CI and reviewer
   approval. Prefer **Create a merge commit**.
3. Before merging, check whether `main` has commits not in the deployed tag;
   resolve scope so no unreleased changes ship by accident.
4. After approval, tag a PATCH version (e.g. `v1.4.1`) and deploy with approval.
5. Propagate the fix to `develop` via a reviewed PR (e.g. a
   `chore/H10P-800.backport-hotfix` branch from `origin/develop` with the fix
   merged or cherry-picked with `-x`).

## Suggested checks and review gates (must be confirmed by team)

- `develop` and `main`: no direct commits/pushes; proposed required checks
  `lint`, `unit-tests`, `build`, `security-scan`, resolved conversations, at
  least 1 non-author human approval.
- Sensitive paths/production promotions: at least 2 human approvals with code
  owner(s) as defined by actual repository policy.
- PROD deployments: GitHub environment `production` manual approval and
  release-tag pinning.
- `integration-tests` required where supported; never enforce a nonexistent job.

## Safe agent behavior

- Explain the Git actions before executing; prefer suggesting commands and
  preparing PR drafts.
- No force pushes to shared branches; no bypass of branch protections; no
  auto-merge, tags or deploy without explicit permission.
- If team policies conflict, ask a maintainer to decide before irreversible
  changes.

## Walkthrough

```bash
git fetch origin
git switch -c feature/H10P-765.amount-per-visit origin/develop
# implement and run tests
git branch --show-current   # must be the task branch, never develop/main
git status --short
git add <reviewed-files>
git commit -m "[H10P-765] feat: support amount per visit"
git push -u origin HEAD:refs/heads/feature/H10P-765.amount-per-visit
gh pr create --base develop --draft --title "[H10P-765] feat: support amount per visit"
# after approval: Squash and merge into develop
```
