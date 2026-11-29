# infra

Terraform for the Azure environments (staging and production). #18 writes and validates the
code; #19 applies it. Nothing is created by hand in the portal.

Region: **Southeast Asia, Singapore** (`southeastasia`, short code `sea`). It is one variable,
`location`, in each environment's `terraform.tfvars`. The spec chose Malaysia West
(`malaysiawest`, code `myw`); the code still accepts it.

## Naming

Resources are named `<type>-office-space-mng-<region>-<env>`, for example
`rg-office-space-mng-sea-stg` (staging) and `rg-office-space-mng-sea-prd` (production). The region
code comes from `location`, so a region change renames (and recreates) every resource. Storage
accounts allow only 3 to 24 lowercase letters and digits, so they drop the hyphens:
`stofficespacemngtfseastg` holds the staging Terraform state. Key Vault names are limited to 24
characters, so the vault uses the short form `kv-ofcspcmng-<region>-<env>`, for example
`kv-ofcspcmng-sea-stg`. Every resource is tagged
`product = office-space-mng`, `environment` and `owner`.

## Layout

```text
infra/
  bootstrap/bootstrap-state.sh   one-time: state storage account and container per environment
  scripts/check-region.sh        region checks to run before the first apply
  modules/                       one module per concern (added in #18 tasks 2 to 5)
  envs/
    staging/                     root for the staging subscription
    production/                  root for the production subscription (not named yet)
```

Each environment root has `versions.tf` (Terraform and provider pins), `backend.tf` and
`backend.hcl` (remote state), `providers.tf`, `variables.tf`, `main.tf`, `outputs.tf`,
`terraform.tfvars` (no secrets) and the committed `.terraform.lock.hcl`.

## Tools

- Terraform 1.17 (`winget install Hashicorp.Terraform`, or `brew install terraform`).
- Azure CLI (`winget install Microsoft.AzureCLI`), signed in with `az login`.
- Bash for the scripts (Git Bash on Windows).

## Check the code without Azure

```bash
cd infra/envs/staging            # or envs/production
terraform init -backend=false
terraform validate
terraform fmt -check -recursive ../..
```

## Before the first apply (once per subscription)

1. Run the region checks and paste the output into the pull request:

   ```bash
   infra/scripts/check-region.sh 7fd5d808-1c1d-4f07-9ad1-ab368158a5bd
   # add --with-environment to also create and delete a throwaway Container Apps environment
   ```

   If a check fails, the region cannot host the platform as designed: raise it before applying.

2. Create the remote state (resource group `rg-office-space-mng-tfstate-sea-<env>`, storage
   account `stofficespacemngtfsea<env>`, container `tfstate`). Azure AD sign-in only: shared keys are off, blob
   versioning and soft delete are on, and only the user who runs the script gets access.

   ```bash
   infra/bootstrap/bootstrap-state.sh stg 7fd5d808-1c1d-4f07-9ad1-ab368158a5bd
   ```

## Plan for staging

```bash
cd infra/envs/staging
terraform init -backend-config=backend.hcl
terraform plan -out=staging.tfplan
```

Plan files (`*.tfplan`) and local state are git-ignored. Production plans stop at the
`subscription_id` check until the production subscription is named.

## Provider upgrades

Change the version in both `versions.tf` files, then refresh the lock file for every platform
the team and CI use:

```bash
terraform init -backend=false -upgrade
terraform providers lock -platform=linux_amd64 -platform=windows_amd64 \
  -platform=darwin_arm64 -platform=darwin_amd64
```
