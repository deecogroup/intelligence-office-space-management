---
name: git-branching-workflow
description: Follow the repository's two-environment DEV/PROD Git branch, pull request, CI, promotion, release and hotfix policy. Use when starting a ticket, creating a branch or PR, reviewing, merging, deploying to DEV, preparing a PROD release, or fixing production.
---

# Git branching workflow — DEV and PROD

Read `docs/BRANCHING_STRATEGY.md`, `docs/HOW_TO_USE_SKILL.md`, and `.github/PULL_REQUEST_TEMPLATE.md` before taking action. This skill is an instruction, **not** a GitHub permission enforcement mechanism.

Read `docs/TEAM_WORKFLOW_AGREEMENT.md` for proposed checks and pending team
decisions. Verify real rulesets and CI before claiming enforcement. This
repository uses `dev` for integration. Branch protection for `dev` is unavailable
on the current plan; enforce the branch-and-PR workflow in agent behavior even
when GitHub accepts direct pushes. References to protected branches in supporting
documents describe desired settings, not actual enforcement. For branch names,
commit prefixes, merge method and selective PROD releases, this updated skill
supersedes older examples in those supporting documents. Documentation-only changes need relevant
local checks; report application tests as not applicable when no application exists.

## Branch model

- `dev`: integration branch without server-enforced protection; changes enter only via reviewed, authorized PR merges; successful authorized merges trigger DEV CI/deployment.
- `main`: PROD code branch; verify actual protection settings; tagged releases are eligible for PROD after explicit approval.
- `<FEATURE-ID>.<description>_<type>`: branch from latest `dev`; PR to `dev`. Example: `H10P-755.payment-api_feature`. Use lowercase kebab-case for description and `feature`, `fix`, `refactor`, `chore`, `docs` or `test` for type. Multiple branches for one feature share the same feature ID and use distinct descriptions.
- `release/vX.Y.Z`: branch from the verified currently deployed PROD tag/commit; cherry-pick only selected, QA-approved feature changes from `dev`; PR into `main` using **merge commit**. Never base a selective release on `dev` or merge all of `dev` into it. Release branch names are an explicit exception to the feature naming format.
- `<FEATURE-ID>.<description>_hotfix`: branch from **actual deployed PROD tag/commit**, not blindly latest main; PR to `main`; backport to `dev` via PR.

## Mandatory branch safeguards

- Never create implementation commits directly on `dev` or `main`, including
  documentation, skill, configuration, quick fixes and revert changes. Never
  push a local branch or commit directly to either remote integration/PROD
  branch. Update them through reviewed, authorized PR merges only.
- Before editing task files, inspect the current branch and worktree. If on
  `dev` or `main`, create or switch to the appropriate task branch first.
  For an existing dirty worktree, preserve changes and move them to the task
  branch only when safe; do not reset, discard or automatically stash them.
  If switching is blocked, stop dependent edits/commits and report the blocker.
- Immediately before every commit and push, recheck `git branch --show-current`
  and `git status --short`. Stop if HEAD is detached or the current branch is
  `dev` or `main`. Push the task branch using an explicit same-name refspec,
  e.g. `git push -u origin HEAD:refs/heads/H10P-755.amount-per-visit_feature`;
  never use an implicit push or a refspec targeting `dev` or `main`.
- If task commits already exist locally on `dev` or `main`, preserve them on a
  task branch and report the situation. Do not push them to the shared branch,
  reset shared history or force-push to repair it. If already published,
  prepare a reviewed correction/revert PR.
- A successful push is not evidence of policy compliance or branch protection.
  Missing protection never permits skipping PR, CI or human review. These
  instructions guide the agent; they cannot prevent pushes by other clients.

## Required sequence

### Start a ticket: read requirements and create the branch

When the user invokes this skill with a ticket, read the ticket title and
requirements already supplied in the conversation or available locally. Use
them to identify the shared feature ID, branch type and a short lowercase
kebab-case description.
Do not ask for requirements, acceptance criteria, completion status, account
details or GitHub connectivity before creating the branch. Do not require a
GitHub integration when the user has provided the ticket text.

Create the local branch as the default outcome of starting a ticket. Do not
implement code, perform onboarding, update issues, commit, push or open a PR
unless the user separately requests those actions. The later workflow steps
apply only when that additional work is requested.

- Preserve the feature ID, e.g. `H10P-755`. All related task branches use
  that same ID, even when their individual task IDs differ. Retain task IDs in
  PR details. If only a GitHub issue number is supplied, use that number as the
  feature ID; never invent an H10P ID.
- Use `<FEATURE-ID>.<description>_<type>`, e.g.
  `H10P-755.payment-api_feature` and `H10P-755.payment-ui_feature`.
  Use `chore` for onboarding/administration and `docs` for documentation.
- If only an ID is available, use `<FEATURE-ID>.task_chore`.
  If no feature ID can be established, inspect available ticket context and
  request the missing ID before creating a branch or commit.
- Inspect status and refs, fetch `origin` when available, then branch from
  `origin/dev`. If fetching is unavailable, use an existing `origin/dev` or
  local `dev` and disclose that its freshness was not verified. Do not silently
  use `main` when no integration ref exists; report the missing base.
- Preserve unrelated changes. If switching would overwrite them, create the
  branch ref without switching; do not stash, reset or discard user work.
- If the branch already exists, reuse it without resetting it. Report the
  branch name, base and whether it is checked out. Report actual Git errors
  rather than replacing the requested branch action with a requirements interview.

### Implementation, PR and release (when requested)

1. Inspect repo, current branch, clean/dirty worktree, CI and existing rulesets; never overwrite uncommitted work. Identify ticket and deployment target. Check that `dev` and `main` match the documented model.
2. For normal work, fetch `origin` and create a short-lived ticket branch from `origin/dev` (use the documented offline fallback when needed), then implement the change and tests. Do not implement or commit on local `dev`. Prefix every commit subject with `[<FEATURE-ID>]`, followed by a Conventional Commit subject, e.g. `[H10P-755] feat: add payment API`. This applies to fixes, docs, merges, reverts and release fixes, not just the first commit. PR titles use the same prefix. For multi-feature release merge commits, include every included ID as a leading bracketed prefix; never create an unlabelled release commit.
3. Before PR, run configured lint, build, unit tests and relevant integration/security checks. Never claim passing checks without evidence. Scan diff for credentials.
4. Open **draft PR to `dev`** with issue, summary, test evidence, rollout risk and rollback; request human reviewers. Don't self-approve or treat AI review as approval.
5. Merge only when required checks pass, threads are resolved, and human approval is confirmed; obtain explicit authorization. Use **Create a merge commit** for PRs into `dev`, not squash or rebase. Ensure the merge commit subject starts with the shared feature prefix, e.g. `[H10P-755] merge: payment API (#42)`. Preserve that prefix on every source commit too. Verify the final merge message before merging; do not assume GitHub's default message contains it.
6. Confirm DEV deployment completion and QA/UAT acceptance before release promotion. Never claim DEV is deployed without deployment evidence.
7. Prepare the selective release using the procedure below. Cherry-pick the selected feature PR merge commits from `dev` onto `release/vX.Y.Z`, test the resulting combination, then PR to `main` using **merge commit**. Propagate release-only fixes back to `dev` through a reviewed PR. Never include unrelated features implicitly.
8. After release approval, tag the reviewed `main` commit as `vX.Y.Z`, deploy **that exact tag** via protected PROD environment with authorized approval; perform smoke tests and record rollback target. Do not create tags or deploy on your own authority.
9. For emergency hotfix, branch from deployed PROD tag, get expedited PR + CI + reviewer approval, merge to `main`, tag PATCH and deploy with approval. Follow with a PR bringing the fix to `dev`. Check for unreleased commits in `main` and resolve release scope before deployment.

## Selective release / deploy PROD

1. Identify requested feature IDs and source branch names from the request,
   PRs or local history. Resolve each branch to its shared feature ID; a deleted
   branch is not required. Fetch `origin` and pin the DEV source SHA and the
   actual deployed PROD tag/commit. Do not infer PROD from latest `main`.
2. Find candidate feature PR merges on the DEV first-parent history:

   ```bash
   git log <PINNED_DEV_SHA> --first-parent --merges --reverse --oneline \
     --fixed-strings --grep='[H10P-755]'
   ```

   This finds all related branch PRs using that feature ID. Search the full
   DEV history by the same prefix as a cross-check for legacy squash/rebase
   commits or missing merge labels; inspect PR metadata and diffs to resolve
   gaps. A text match is a candidate, not proof of completeness or readiness.
3. Build an ordered manifest of source PRs/branches, feature IDs and SHAs.
   Include subsequent QA fixes and reverts; inspect dependencies on other
   features. Exclude changes already present in the PROD base or current
   release, using prior release manifests, `-x` provenance and patch comparison;
   ancestry alone is insufficient after cherry-picking. Never silently add an
   unrequested dependent feature: report the dependency and resolve release
   scope before proceeding.
4. Create `release/vX.Y.Z` from the verified PROD base. If it already exists,
   inspect its base, contents and provenance; reuse without resetting it.
   If `main` contains unreleased changes outside the scope, resolve that
   divergence before merging/tagging; never deploy them accidentally.
5. Apply selected PR merge commits oldest first:

   ```bash
   git cherry-pick -m 1 -x <DEV_PR_MERGE_SHA>
   ```

   Verify parent 1 is the DEV state immediately before the PR merge. This
   applies the PR's net change, including merge resolutions. Do not also pick
   its constituent commits. For a legacy non-merge commit, use
   `git cherry-pick -x <SHA>` instead. Preserve feature prefixes. On conflicts,
   inspect and resolve with relevant tests; stop for ambiguous business logic.
   Inspect empty picks before skipping; never discard work automatically.
6. Run relevant checks on the complete release combination and obtain release
   QA acceptance; DEV acceptance alone is insufficient. Record PROD base,
   pinned DEV SHA, ordered source-to-release SHA mapping, feature IDs,
   dependencies, tests and rollback tag in the release PR to `main`.
7. Merge/tag/deploy only with the required human approval and explicit
   authorization. Deploy the exact reviewed tag, not `dev` or a moving branch.
   Keep the manifest in the PR even after source branches are deleted.

## Suggested checks and review gates (must be confirmed by team)

- Both `dev` and `main`: prohibit direct commits/pushes by workflow, even without server enforcement; proposed review gates are required `lint`, `unit-tests`, `build`, `security-scan`, resolved conversations, at least 1 non-author human approval.
- Sensitive paths/production promotions: at least 2 human approvals with code owner(s) as defined by actual repository policy.
- PROD deployments: GitHub environment `production` manual reviewer approval and release-tag pinning.
- `integration-tests` required where supported; never enforce a nonexistent job.

## Safe agent behavior

- Explain the Git actions before executing; prefer suggesting commands and preparing PR drafts.
- No force pushes to shared branches; no bypass of branch protections; no auto-merge, tags or deploy without explicit permission.
- If team policies conflict, ask a maintainer to decide before irreversible changes.
- GitHub CODEOWNERS alone does not guarantee one approval from **each** listed team; validate actual review rules.

## Walkthrough

Feature `H10P-755`, normal feature:

```bash
git fetch origin
git switch -c H10P-755.amount-per-visit_feature origin/dev
# implement and run tests
git branch --show-current # must be the task branch, never dev/main
git status --short
git add <reviewed-files>
git commit -m "[H10P-755] feat: support amount per visit"
git branch --show-current # recheck before push
git status --short
git push -u origin HEAD:refs/heads/H10P-755.amount-per-visit_feature
gh pr create --base dev --draft --title "[H10P-755] feat: support amount per visit"
```

When selected features pass DEV QA, follow **Selective release / deploy PROD**:
create the release branch from the actual PROD base, cherry-pick the reviewed
feature PR merges from `dev`, retest, and open a PR to `main`. Never promote
all of `dev` merely because the user requested a production deployment.
