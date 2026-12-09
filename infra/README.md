# infra

Terraform for the Azure environments (staging and production). #18 writes and validates the
code; #19 applies it. Nothing is created by hand in the portal.

Region: one variable, `location`, in each environment's `terraform.tfvars`. Both environments
use **Malaysia West** (`malaysiawest`, short code `myw`).

- The staging subscription cannot create PostgreSQL Flexible Server in Southeast Asia: B1ms
  fails with `SkuNotAvailable` in any zone although `check-region.sh` and `list-skus` show it as
  offered (29 Nov 2026). A test server in Malaysia West worked, so staging moved, and production
  follows so both run in the same region.
- `check-region.sh` cannot see a subscription restriction like that one: before the first
  production apply, also create and delete a test server of the production size there.
- Malaysia West has no geo-redundant database backup; the off-region copy is the nightly dump
  (#21). Zone-redundant high availability is offered there (production uses it).
- The staging Terraform state stays in Southeast Asia (`stofficespacemngtfseastg`, created before
  the move); the state location does not have to match the resources. Production state goes
  in Malaysia West (`stofficespacemngtfmywprd`).

## Naming

Resources are named `<type>-office-space-mng-<region>-<env>`, for example
`rg-office-space-mng-myw-stg` (staging) and `rg-office-space-mng-myw-prd` (production). The region
code comes from `location`, so a region change renames (and recreates) every resource. Storage
accounts allow only 3 to 24 lowercase letters and digits, so they drop the hyphens:
`stofficespacemngtfseastg` holds the staging Terraform state. Key Vault names are limited to 24
characters, so the vault uses the short form `kv-ofcspcmng-<region>-<env>`, for example
`kv-ofcspcmng-myw-stg`. Every resource is tagged
`product = office-space-mng`, `environment` and `owner`.

## Layout

```text
infra/
  bootstrap/bootstrap-state.sh   one-time: state storage account and container per environment
  scripts/check-region.sh        region checks to run before the first apply
  modules/
    network/                     VNet, app and database subnets, database NSG
    database/                    PostgreSQL 16 Flexible Server, private DNS zone, app database
    registry/                    Container Registry, admin user off
    keyvault/                    Key Vault (RBAC, purge protection, firewall)
    identity/                    app managed identity with AcrPull and Key Vault Secrets User
    observability/               Log Analytics, Application Insights, action group, alerts, budget
    app-environment/             Container Apps environment (no apps; those are #19)
    backup-storage/              storage for the nightly database dump, 35-day lifecycle
  envs/
    staging/                     root for the staging subscription
    production/                  root for the production subscription (not named yet)
```

Each environment root has `versions.tf` (Terraform and provider pins), `backend.tf` and
`backend.hcl` (remote state), `providers.tf`, `variables.tf`, `main.tf`, `outputs.tf`,
`terraform.tfvars` (no secrets) and the committed `.terraform.lock.hcl`.

## Address plan

Reviewed before the first apply: neither subnet can be resized or swapped once the Container
Apps environment or the database is created in it. Staging and production do not overlap, so
the VNets can be peered later if needed.

| Range | Staging | Production | Use |
| --- | --- | --- | --- |
| VNet | `10.20.0.0/16` | `10.30.0.0/16` | |
| `snet-app` | `10.20.0.0/23` | `10.30.0.0/23` | Container Apps environment, delegated to `Microsoft.App/environments` |
| `snet-db` | `10.20.2.0/26` | `10.30.2.0/26` | PostgreSQL Flexible Server, delegated to `Microsoft.DBforPostgreSQL/flexibleServers` |
| free | `10.20.2.64` to `10.20.255.255` | `10.30.2.64` to `10.30.255.255` | Reserved, e.g. a private endpoint subnet |

The app subnet is /23 rather than the /26 minimum: address space is free, and /23 also fits a
consumption-only Container Apps environment if the workload-profile type cannot be used.

The NSG on `snet-db` allows 5432/TCP from `snet-app`, all traffic inside `snet-db` (the
high-availability standby replicates from the primary) and denies everything else from the VNet.
Internet inbound is denied by the Azure default rule. The database has no public endpoint.

## Database

| Setting | Staging | Production |
| --- | --- | --- |
| Server | `psql-office-space-mng-myw-stg` | `psql-office-space-mng-myw-prd` |
| Size | Burstable `B_Standard_B1ms` | General Purpose `GP_Standard_D2ds_v5` |
| Storage | 32 GB, grows automatically | 64 GB, grows automatically |
| High availability | None | Zone-redundant (primary in zone 1) |
| Backups | 14 days | 14 days; geo-redundant copy to East Asia decided in #21 |

Both: PostgreSQL 16, private access only, TLS required, database `office_space_mng`,
`btree_gist` allow-listed (the parking migration needs it), maintenance on Sunday 19:00 UTC
(Monday 02:00 in Vietnam). The administrator password is generated by Terraform (40 letters and
digits) and stored in Key Vault as `database-admin-password`; it is also in the state file, so
access to the state is limited (see "Access you need").

**Sign-in:** password and Azure AD are both on. The plan is to drop passwords: once the app and
the migrations sign in with their managed identity (an Azure AD token instead of a password),
set `password_auth_enabled = false` in the database module. That is an in-place change, not a
rebuild.

**Delete protection, in both environments** (staging holds customer test data too):

- `prevent_destroy` on the server and the database: any plan that would delete or replace
  them fails. Settings that force a replacement (for example the subnet) are therefore refused.
- An Azure `CanNotDelete` lock on the server (`lock-cannot-delete`): deletion from the portal or
  the CLI is refused as well.

To really delete a database (only with the owner's approval): remove the lock in the portal or
with `az lock delete`, take out `prevent_destroy` in a reviewed pull request, then apply.

## Identity, Key Vault and registry

| Resource | Staging | Production |
| --- | --- | --- |
| App identity (API and worker) | `id-app-office-space-mng-myw-stg` | `id-app-office-space-mng-myw-prd` |
| Key Vault | `kv-ofcspcmng-myw-stg` | `kv-ofcspcmng-myw-prd` |
| Container Registry | `crofficespacemngmywstg`, Basic | `crofficespacemngmywprd`, Standard |

- **App identity:** one user-assigned managed identity for both container apps, with exactly two
  roles: `AcrPull` on the registry and `Key Vault Secrets User` on the vault. The CI identity
  (`AcrPush`) and GitHub sign-in are #19; Azure AD sign-in to the database is #67.
- **Key Vault:** RBAC mode, soft delete for 90 days, purge protection on (a deleted vault cannot
  be purged early, so its name stays taken for 90 days). The firewall refuses every request
  except from the app subnet (service endpoint), trusted Azure services and the addresses in
  `terraform_runner_ip_ranges`. Terraform writes one secret, `database-admin-password`, and
  gives whoever runs it the `Key Vault Secrets Officer` role for that. The application secrets
  (`database-url`, `gmail-client-id`, `gmail-client-secret`, `gmail-refresh-token`,
  `anthropic-api-key`; later `auth-google`, `auth-entra`) are set by hand, never by Terraform
  (see "Application secrets" below).
- **Registry:** admin user and anonymous pull off; images are pulled with the app identity.
  Basic and Standard cannot limit network access (Premium only), so the registry accepts Azure
  AD sign-in from anywhere.

## Monitoring, cost and the Container Apps environment

| Setting | Staging | Production |
| --- | --- | --- |
| Log Analytics | `log-office-space-mng-myw-stg`, 30 days, capped at 1 GB a day | `log-office-space-mng-myw-prd`, 90 days, no cap |
| Application Insights | `appi-office-space-mng-myw-stg` | `appi-office-space-mng-myw-prd` |
| Monthly budget | 60 | 200 |
| Container Apps environment | `cae-office-space-mng-myw-stg`, scale to zero | `cae-office-space-mng-myw-prd`, zone-redundant |

- **Alerts** go to one action group (`ag-office-space-mng-<region>-<env>`): database CPU above 80
  percent for 15 minutes, database storage above 80 percent, and more than 5 percent of API
  requests answered with a 5xx status in 15 minutes (at least 20 requests). The container
  restart alert needs the container apps, so #19 adds it to the same action group.
- **Budget** on the environment resource group, in the billing currency of the subscription:
  notices at 50, 80 and 100 percent of actual cost. Amounts follow the architecture estimate
  (staging $30-50, production $115-170 a month) with headroom; set the final amounts in
  `terraform.tfvars` (spec open item 6).
- **Recipients** are `alert_emails` and `alert_phones` in `terraform.tfvars` (spec open item 5).
  They are empty until named; budget notices also go to the subscription owners, so they are
  never lost.
- **Key Vault** sends its audit log and metrics to the workspace.
- **Container Apps environment:** workload-profiles type with the Consumption profile (needed for
  the delegated subnet, still pay-per-use), public HTTPS ingress, logs to Log Analytics. Azure
  keeps its own infrastructure in `rg-office-space-mng-<region>-<env>-cae-infra`. Zone redundancy
  can only be chosen when the environment is created.

## Container apps

Staging only for now (`envs/staging/apps.tf`, #19); production gets the same when it is set up.
One image, two apps, both running as the app identity:

| App | Name | What it runs |
| --- | --- | --- |
| API | `ca-api-office-space-mng-myw-stg` | `uvicorn` on port 8000: staff app at `/`, API at `/api/v1`. Public HTTPS only; with `api_allowed_ip_ranges` set, only listed addresses (403 for others). The variable seeds the list; testers are then added in the portal (Ingress > IP Security Restrictions), which Terraform ignores. `staging_test_user = true` (needs the list) answers requests without a session as a fixed tester until sign-in works. `api_min_replicas = 0` scales to zero when idle (a cold start of about 30 s on the first request; 1 keeps one replica warm); at most `api_max_replicas` |
| Worker | `ca-wrk-office-space-mng-myw-stg` | `deeco-worker` (mailbox polling, reminders, parking pass). No ingress; `worker_min_replicas = 1` keeps it running, `0` turns it off |

- **Staging URL:** `terraform output api_url`.
- **Images:** Terraform creates the apps from `deeco:initial` and then ignores the image and the
  revision suffix; `deploy-staging.yml` rolls out each commit as a new revision. Revision mode
  is Single: a new revision gets traffic only when `/health/ready` answers, so a failing one
  leaves the previous revision serving. Liveness uses `/health`.
- **Secrets:** Key Vault references (versionless, read with the app identity), passed to both
  apps as environment variables (`secret_env_vars` in `apps.tf`); the migration job gets
  `database-url` only. Terraform never sets their values.

  | Key Vault secret | Environment variable |
  | --- | --- |
  | `database-url` | `DATABASE_URL` |
  | `gmail-client-id` | `GMAIL_CLIENT_ID` |
  | `gmail-client-secret` | `GMAIL_CLIENT_SECRET` |
  | `gmail-refresh-token` | `GMAIL_REFRESH_TOKEN` |
  | `anthropic-api-key` | `ANTHROPIC_API_KEY` |

- **Settings:** `gmail_mailbox` (`GMAIL_MAILBOX`; null turns mailbox polling off),
  `channel_poll_start_at` (`CHANNEL_POLL_START_AT`) and `mock_llm` (`MOCK_LLM`) are variables.
  Pass a person's test mailbox at plan time (`TF_VAR_gmail_mailbox`), never in `terraform.tfvars`.
- **Alerts:** one per app (Azure has no multi-resource metric alerts for container apps): more
  than two restarts in 15 minutes goes to the action group.

Before the first apply that creates the apps, once:

1. Set `database-url` in Key Vault (`postgresql+psycopg://...` with the admin user and the
   `database-admin-password` secret, host `terraform output -raw database_fqdn`,
   `?sslmode=require`). Do not paste it into a shell history that is shared or logged.
2. Build and push the first image, from the repository root:

   ```bash
   registry=$(terraform -chdir=infra/envs/staging output -raw registry_login_server)
   az acr login --name "${registry%%.*}"
   docker build -t "$registry/deeco:initial" .
   docker push "$registry/deeco:initial"
   ```

### Application secrets (Gmail and the AI key)

Every secret in `secret_env_vars` must exist in Key Vault before an apply: an app that refers
to a missing secret does not start. The vault firewall lets only listed addresses in, so add
yours while you set them, then take it out again:

```bash
az keyvault network-rule add --name kv-ofcspcmng-myw-stg --ip-address "$(curl -s https://api.ipify.org)/32"
az keyvault secret set --vault-name kv-ofcspcmng-myw-stg --name gmail-client-id --value "..."
# gmail-client-secret, gmail-refresh-token (docs/gmail-setup.md, step 3 with --print),
# anthropic-api-key the same way
az keyvault network-rule remove --name kv-ofcspcmng-myw-stg --ip-address "<the same address>/32"
```

Setting secrets needs the `Key Vault Secrets Officer` role on the vault.

Then plan and apply with the mailbox (see "Plan for staging"):

```bash
export TF_VAR_gmail_mailbox='parking@example.com'
export TF_VAR_channel_poll_start_at='2026-11-30T00:00:00+07:00'   # mail before this is never read
terraform plan -out=staging.tfplan && terraform apply staging.tfplan
```

The worker reads only mailboxes that are channel accounts in the database. Add the mailbox once,
inside the worker (it uses the app's own `DATABASE_URL` and `GMAIL_MAILBOX`):

```bash
az containerapp exec --name ca-wrk-office-space-mng-myw-stg \
  --resource-group rg-office-space-mng-myw-stg \
  --command "python -m deeco.modules.channels.register_mailbox"
```

Running it again changes nothing. The worker log then shows `mailbox polling=True` and one
`poll account=...` line per pass (Log Analytics, `ContainerAppConsoleLogs_CL`).

## Custom domain

The API container app (staff app and API) gets a `deeco.ai` hostname with a free Azure-managed
TLS certificate (#69):

| Environment | Hostname | Status |
| --- | --- | --- |
| Staging | `bebee-staging.deeco.ai` | set `api_custom_domain` in `envs/staging/terraform.tfvars` |
| Production | `bebee.deeco.ai` | once the production container apps exist |

With `api_custom_domain` set, `APP_BASE_URL` (links in billing and request emails, in both apps)
and `terraform output api_url` use it; unset (`null`), nothing is created and the default Azure
name stays in use. The default name keeps working after the bind; `deploy-staging.yml` checks
health on it.

The provider cannot manage a managed certificate, so Terraform adds the hostname and a one-time
`az` command issues and binds the certificate. Steps, in this order (staging shown):

1. DNS records for `deeco.ai`. The domain is registered at Namecheap, but its name servers are
   Cloudflare's, so the records go in the Cloudflare dashboard (records added in Namecheap have
   no effect). Set the CNAME to **DNS only** (grey cloud): a proxied record hides the CNAME from
   Azure, and the certificate is not issued. Values from `terraform output -raw api_default_fqdn`
   and `terraform output -raw custom_domain_verification_id`:

   | Type | Name | Value |
   | --- | --- | --- |
   | CNAME | `bebee-staging` | the API's default name, `ca-api-office-space-mng-myw-stg.<env>.malaysiawest.azurecontainerapps.io` |
   | TXT | `asuid.bebee-staging` | the verification id |

   If the zone has CAA records, one must allow `digicert.com` (Azure's managed certificates come
   from DigiCert). Check both records resolve: `nslookup -type=CNAME bebee-staging.deeco.ai` and
   `nslookup -type=TXT asuid.bebee-staging.deeco.ai`.
2. Set `api_custom_domain = "bebee-staging.deeco.ai"` in `terraform.tfvars` (in a PR), plan and
   apply: Terraform adds the hostname without a certificate and changes `APP_BASE_URL`, which
   rolls out a new revision of both apps with the image they already run. Azure rejects the
   hostname if the TXT record is missing.
3. Issue and bind the certificate, once (takes a few minutes):

   ```bash
   az containerapp hostname bind -g rg-office-space-mng-myw-stg -n ca-api-office-space-mng-myw-stg \
     --environment cae-office-space-mng-myw-stg --hostname bebee-staging.deeco.ai --validation-method CNAME
   ```

   If the command times out, the certificate request usually still goes on in Azure. Wait until
   `az containerapp env certificate list -g <rg> -n <environment> --managed-certificates-only -o table`
   shows it `Succeeded`, then bind it by name: the same command with
   `--certificate <certificate name>` instead of `--validation-method CNAME`.

4. Check: `curl -sI https://bebee-staging.deeco.ai/health/ready` answers 200 with a valid
   certificate, `http://` gets a redirect to `https://` (insecure connections are off), and
   `terraform plan` shows no changes (the binding fields set by the bind are ignored).
5. Add `https://bebee-staging.deeco.ai` to the Google and Entra redirect URLs for staging.

**Renewal.** Azure renews the managed certificate before it expires, as long as the CNAME still
points at the app. Do not remove or repoint the CNAME while the hostname is in use.

**Removing the hostname.** Set `api_custom_domain` back to `null` and apply; then delete the
managed certificate left in the environment (`az containerapp env certificate list` and
`az containerapp env certificate delete`) and the DNS records.

## Deploys and operations (staging)

**Staging URL:** https://ca-api-office-space-mng-myw-stg.delightfulriver-af6a52fc.malaysiawest.azurecontainerapps.io
(`terraform output api_url`). The API scales to zero, so the first request after a quiet spell
takes about 30 seconds.

**GitHub sign-in to Azure (OIDC, spec #19 section 5.2).** No Azure password is stored anywhere.
`scripts/setup-github-oidc.sh` creates the app registration `github-deploy-office-space-mng-myw-stg`
with a federated credential that trusts only jobs in the GitHub Environment `staging`, and gives
it Contributor on `rg-office-space-mng-myw-stg` and AcrPush on the registry. It is not in the
Terraform state, so CI cannot change its own rights. The Environment `staging` holds
`AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_SUBSCRIPTION_ID` as variables (no secrets).
`.github/workflows/azure-login-check.yml` signs in and prints the subscription id.

**Deploy on merge.** `.github/workflows/deploy-staging.yml` runs on every push to `develop`:
build and push `deeco:<commit SHA>`, run `alembic upgrade head` in the job
`caj-mig-office-space-mng-myw-stg` (inside the VNet), give the API and worker a new revision,
then wait until `/health/ready` reports the commit SHA. One deploy at a time; a later merge waits.

**Deploy by hand.** Re-run the latest "Deploy staging" run in GitHub Actions. Once the workflow
file is on the default branch (`main`), `gh workflow run deploy-staging.yml --ref develop` also
works.

**Roll back.** Revision mode is Single, so a revision that fails its health check never gets
traffic and the previous one keeps serving. To go back to an earlier build on purpose, deploy
its image again (tags are commit SHAs):

```bash
rg=rg-office-space-mng-myw-stg
az acr repository show-tags --name crofficespacemngmywstg --repository deeco --orderby time_desc -o tsv
image=crofficespacemngmywstg.azurecr.io/deeco:<previous-sha>
az containerapp update -g $rg -n ca-api-office-space-mng-myw-stg --image $image --revision-suffix rollback-$(date +%s)
az containerapp update -g $rg -n ca-wrk-office-space-mng-myw-stg --image $image --revision-suffix rollback-$(date +%s)
```

Migrations are not rolled back by this; a migration that must be undone needs its own
`alembic downgrade` run (reviewed first).

**Database session (through the VNet).** The database has no public endpoint. Start a temporary
container app with `psql` in the same environment, open a shell in it, and delete it afterwards:

```bash
rg=rg-office-space-mng-myw-stg
az containerapp create -g $rg -n ca-psql-tmp --environment cae-office-space-mng-myw-stg \
  --image docker.io/library/postgres:16 --command sleep --args infinity \
  --min-replicas 1 --max-replicas 1 --cpu 0.25 --memory 0.5Gi
az containerapp exec -g $rg -n ca-psql-tmp --command \
  "psql host=psql-office-space-mng-myw-stg.postgres.database.azure.com user=psqladmin dbname=office_space_mng sslmode=require"
# password: database-admin-password in Key Vault (the vault firewall admits only listed addresses)
az containerapp delete -g $rg -n ca-psql-tmp --yes
```

Staging holds synthetic data only (spec #19 decision 9).

## Staff sign-in (staging)

Staff sign in with Google (Microsoft Entra follows). The backend issues its own session cookie
(`__Host-deeco_session`, HttpOnly, Secure, SameSite=Lax, 8 hours); provider tokens are used
once and dropped. Only emails on the allowed list (`staff_users`) can sign in. Code:
`backend/src/deeco/modules/platform/` (its `CLAUDE.md` describes it).

Turn it on, once:

1. **Session key.** A random value of at least 32 characters in Key Vault, never on screen:

   ```bash
   az keyvault secret set --vault-name kv-ofcspcmng-myw-stg --name auth-session-key      --value "$(openssl rand -base64 48)" --content-type text/plain -o none
   ```

   `auth_staff_tenant_id` in `envs/staging/terraform.tfvars` turns sign-in on and references
   this secret, so set the secret before that apply.
2. **Google OAuth client** (Google Cloud console, project of the Dee & Co account): OAuth
   consent screen, then Credentials, OAuth client ID, type "Web application", authorised
   redirect URI `https://bebee-staging.deeco.ai/api/v1/auth/callback/google` (the redirect URI is
   built from `APP_BASE_URL`, the custom domain since #69).
   Put the client secret in Key Vault as `auth-google` (as above, `--value` read from a file
   or prompt, not typed into a shared shell), and the client id in `terraform.tfvars` as
   `auth_google_client_id`. Plan and apply.
3. **Allowed list.** Add each staff user by email, in the worker container (it reaches the
   database through the VNet):

   ```bash
   az containerapp exec -g rg-office-space-mng-myw-stg -n ca-wrk-office-space-mng-myw-stg      --command "python -m deeco.modules.platform.staff_admin add an@example.com 'An Nguyen'"
   ```

   `list`, `deactivate EMAIL` and `activate EMAIL` work the same way. A deactivated user
   loses the session at the next request.

Sign-in starts at `/api/v1/auth/login/google`. A refused sign-in lands on
`/?sign_in_error=<reason>` (`not_allowed`, `email_unverified`, `state_mismatch`,
`invalid_token`, `provider_error`, `provider_unavailable`); the login screen comes with #30.

Rotating the session key: the backend accepts `AUTH_SESSION_PREVIOUS_KEY`, so old cookies stay
valid while a new key signs. `apps.tf` does not wire that second secret yet; until it does, a
new `auth-session-key` signs everyone out (they sign in again).

## Backup storage

`stofficespacemngbkmywstg` (staging) and `stofficespacemngbkmywprd` (production): the Azure-side
staging area for the nightly encrypted database dump. The dump job (#21) writes to the private
container `db-dumps`; a lifecycle rule deletes dumps after 35 days. Zone-redundant, TLS 1.2,
no public blob access, no storage keys (Azure AD only), 7-day soft delete. The firewall admits
the app subnet (service endpoint), trusted Azure services and `terraform_runner_ip_ranges`.

Not in Terraform yet: the off-region copy, whose target depends on the Decree 53 answer (spec
open item 1), and the write role for the dump job, which #21 grants to the identity that runs it.

## Tags

Every resource that takes tags has `product = office-space-mng`, `environment` (`stg` or
`prd`) and `owner`, set once in `local.tags` of each environment root.

## Tools

- Terraform 1.17 (`winget install Hashicorp.Terraform`, or `brew install terraform`).
- Azure CLI (`winget install Microsoft.AzureCLI`, or `brew install azure-cli`).
- Bash for the scripts and the commands below (Git Bash on Windows).
- Optional, for the same checks as CI: tflint 0.66 and trivy 0.76 (versions pinned in
  `.github/workflows/ci.yml`).

## Check the code without Azure

CI runs these on every pull request that changes `infra/` (job `infra-checks`). To run them
locally, from `infra/`:

```bash
terraform fmt -check -recursive

for dir in modules/* envs/*; do
  terraform -chdir="$dir" init -backend=false -lockfile=readonly
  terraform -chdir="$dir" validate
  terraform -chdir="$dir" test      # plans with mocked providers: no Azure sign-in
done

tflint --init --config "$PWD/.tflint.hcl"
tflint --recursive --config "$PWD/.tflint.hcl"
trivy config --exit-code 1 --skip-dirs "**/.terraform" .
```

The tests in each `tests/` folder check the names, the subnet delegations, that the NSG lets
only 5432/TCP in from the app subnet, that the database has no public access and requires TLS,
the database and storage settings, the app identity roles, the Key Vault settings, the alert
rules and budget thresholds, and that production refuses the placeholder subscription.

The security scan (trivy) fails the build on any finding. A finding that is accepted on purpose
gets a `#trivy:ignore:<ID>` comment right above the resource, with the reason in the comment
above it; the reviewer checks the reason. Accepted today: backup storage geo-redundancy,
customer-managed keys and classic logging (`modules/backup-storage/main.tf`), and the expiry
date of `database-admin-password` (`envs/*/main.tf`).

## Access you need

| To | Role | Scope |
| --- | --- | --- |
| Run `plan` | `Reader` | Staging subscription |
| Read and write the state | `Storage Blob Data Contributor` | Container `tfstate` in `stofficespacemngtfseastg` |
| Read the password secret during `plan` | `Key Vault Secrets User` | `kv-ofcspcmng-myw-stg` (once it exists) |
| Run `apply` (first time, bootstrap) | `Owner` (creates role assignments and locks) | Staging subscription |

The bootstrap script gives the state role only to the person who runs it. The state holds the
database administrator password, so the owner of #18 and #19 (Di) grants the state role to
another developer only when they need to run `plan`:

```bash
container_id=$(az storage container-rm show --name tfstate \
  --storage-account stofficespacemngtfseastg \
  --resource-group rg-office-space-mng-tfstate-sea-stg --query id -o tsv)

az role assignment create --assignee <their-email> \
  --role "Storage Blob Data Contributor" --scope "$container_id"
```

## Before the first apply (once per subscription)

1. Run the region checks and paste the output into the pull request:

   ```bash
   az login
   infra/scripts/check-region.sh <subscription-id> malaysiawest
   # add --with-environment to also create and delete a throwaway Container Apps environment
   ```

   If a check fails, the region cannot host the platform as designed: raise it before applying.

2. Create the remote state (resource group `rg-office-space-mng-tfstate-<region>-<env>`, storage
   account `stofficespacemngtf<region><env>`, container `tfstate`). Azure AD sign-in only: shared
   keys are off, blob versioning and soft delete are on, and only the user who runs the script
   gets access.

   ```bash
   infra/bootstrap/bootstrap-state.sh stg 7fd5d808-1c1d-4f07-9ad1-ab368158a5bd   # done; state in southeastasia
   infra/bootstrap/bootstrap-state.sh prd <production-subscription-id> malaysiawest
   ```

## Plan for staging

```bash
az login
az account set --subscription 7fd5d808-1c1d-4f07-9ad1-ab368158a5bd

cd infra/envs/staging
terraform init -backend-config=backend.hcl

# Terraform reads and writes a Key Vault secret and reads backup storage settings, so let your
# public address through both firewalls for this run (not committed):
export TF_VAR_terraform_runner_ip_ranges="[\"$(curl -s https://api.ipify.org)/32\"]"

terraform plan -out=staging.tfplan
```

Read the plan before applying: it must create only what this README lists, and must never
show a delete or replace of the database, Key Vault or backup storage (those are protected and
the plan would stop anyway). Applying staging is #19.

A runner in GitHub Actions (#19) has a different address on every run: it must add its address
to the Key Vault and storage firewalls for the run (or run inside the VNet), otherwise `plan`
cannot read the secret.

Plan files (`*.tfplan`) and local state are git-ignored. Production plans stop at the
`subscription_id` check until the production subscription is named.

## Provider upgrades

Change the version in every `versions.tf` (both environments and every module; all stay on
azurerm 4.x until a planned upgrade to 5.x), then refresh the lock file in each folder for every
platform the team and CI use:

```bash
terraform init -backend=false -upgrade
terraform providers lock -platform=linux_amd64 -platform=windows_amd64 \
  -platform=darwin_arm64 -platform=darwin_amd64
```
