#!/usr/bin/env bash
# GitHub Actions sign-in to Azure without a stored password (spec #19 section 5.2, decision 2).
#
# Creates, or completes if they already exist:
#   - an app registration and service principal  github-deploy-office-space-mng-<region>-<env>
#   - a federated credential that trusts only jobs running in the GitHub Environment <environment>
#     of deecogroup/intelligence-office-space-management (subject ...:environment:<environment>)
#   - Contributor on the environment resource group and AcrPush on its registry (decision 3)
#
# The identity is kept out of the Terraform state on purpose, so CI never holds the rights to
# change its own permissions. Run it once per environment, as someone who can create app
# registrations and assign roles (subscription Owner):
#
#   az login
#   infra/scripts/setup-github-oidc.sh stg <subscription-id> [location]
#
# Then set the printed values as variables (not secrets) on the GitHub Environment.

set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash would rewrite /subscriptions/... ids

if [ $# -lt 2 ]; then
  echo "Usage: $0 <stg|prd> <subscription-id> [location]" >&2
  exit 2
fi

env="$1"
subscription="$2"
location="${3:-malaysiawest}"
repo="deecogroup/intelligence-office-space-management"

case "$env" in
  stg) github_environment=staging ;;
  prd) github_environment=production ;;
  *) echo "Environment must be stg or prd, got: $env" >&2; exit 2 ;;
esac

case "$location" in
  malaysiawest) region=myw ;;
  southeastasia) region=sea ;;
  *) echo "Location must be malaysiawest or southeastasia, got: $location" >&2; exit 2 ;;
esac

suffix="office-space-mng-${region}-${env}"
name="github-deploy-${suffix}"
resource_group="rg-${suffix}"
registry="crofficespacemng${region}${env}"

az account set --subscription "$subscription"
tenant=$(az account show --query tenantId -o tsv | tr -d '\r')
group_id=$(az group show --name "$resource_group" --query id -o tsv | tr -d '\r')
registry_id=$(az acr show --name "$registry" --query id -o tsv | tr -d '\r')

app_id=$(az ad app list --display-name "$name" --query "[0].appId" -o tsv | tr -d '\r')
if [ -z "$app_id" ]; then
  app_id=$(az ad app create --display-name "$name" --sign-in-audience AzureADMyOrg \
    --query appId -o tsv | tr -d '\r')
  echo "Created app registration $name"
else
  echo "App registration $name exists"
fi

principal_id=$(az ad sp list --filter "appId eq '$app_id'" --query "[0].id" -o tsv | tr -d '\r')
if [ -z "$principal_id" ]; then
  principal_id=$(az ad sp create --id "$app_id" --query id -o tsv | tr -d '\r')
  echo "Created service principal"
fi

# GitHub puts the immutable owner and repository ids into the subject for this organisation
# (repo:<owner>@<owner-id>/<repo>@<repo-id>:environment:<name>), so a renamed or re-created
# repository cannot take over the trust. The ids come from the GitHub API (needs `gh auth login`).
owner_id=$(gh api "repos/$repo" --jq .owner.id)
repo_id=$(gh api "repos/$repo" --jq .id)
subject="repo:${repo%%/*}@${owner_id}/${repo#*/}@${repo_id}:environment:${github_environment}"

credential="github-environment-${github_environment}"
parameters="{
  \"name\": \"$credential\",
  \"issuer\": \"https://token.actions.githubusercontent.com\",
  \"subject\": \"$subject\",
  \"audiences\": [\"api://AzureADTokenExchange\"]
}"
existing=$(az ad app federated-credential list --id "$app_id" \
  --query "[?name=='$credential'].subject" -o tsv | tr -d '\r')
if [ -z "$existing" ]; then
  az ad app federated-credential create --id "$app_id" --parameters "$parameters" -o none
  echo "Created federated credential for $subject"
elif [ "$existing" != "$subject" ]; then
  az ad app federated-credential update --id "$app_id" --federated-credential-id "$credential" \
    --parameters "$parameters" -o none
  echo "Updated federated credential from $existing to $subject"
else
  echo "Federated credential for $subject exists"
fi

assign() {
  # $1 role, $2 scope
  if [ -n "$(az role assignment list --assignee "$principal_id" --role "$1" --scope "$2" \
    --query "[0].id" -o tsv | tr -d '\r')" ]; then
    echo "Role $1 exists"
    return
  fi
  # A new service principal can take a minute to be visible to role assignments.
  for attempt in 1 2 3 4 5; do
    if az role assignment create --assignee-object-id "$principal_id" \
      --assignee-principal-type ServicePrincipal --role "$1" --scope "$2" -o none; then
      echo "Assigned $1"
      return
    fi
    echo "Retrying role assignment $1 ($attempt)"
    sleep 15
  done
  echo "Could not assign $1" >&2
  exit 1
}

assign "Contributor" "$group_id"
assign "AcrPush" "$registry_id"

cat <<EOF

Set these as variables (not secrets) on the GitHub Environment '$github_environment':
  AZURE_CLIENT_ID=$app_id
  AZURE_TENANT_ID=$tenant
  AZURE_SUBSCRIPTION_ID=$subscription
EOF
