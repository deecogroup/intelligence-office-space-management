#!/usr/bin/env bash
# One-time setup of the Terraform remote state for one environment (spec #18, decision 3).
#
# Creates, in the given subscription:
#   - resource group     rg-office-space-mng-tfstate-<region>-<env>
#   - storage account    stofficespacemngtf<region><env>  (TLS 1.2, no public blob access, no shared keys,
#                                                    blob versioning, soft delete for blobs and containers)
#   - private container  tfstate
#   - role "Storage Blob Data Contributor" on the container for the signed-in user only
#
# Safe to run again: existing resources are left as they are and only the settings are re-applied.
# The names must match infra/envs/<environment>/backend.hcl.
#
# <region> is the short code of the location: sea for southeastasia, myw for malaysiawest.
#
# Usage:  az login
#         infra/bootstrap/bootstrap-state.sh <stg|prd> <subscription-id> [location]
set -euo pipefail

# Git Bash on Windows rewrites arguments that start with / (Azure resource ids) into Windows
# paths; turn that off. No effect on Linux or macOS.
export MSYS_NO_PATHCONV=1

if [ $# -lt 2 ]; then
  echo "Usage: $0 <stg|prd> <subscription-id> [location]" >&2
  exit 2
fi

env="$1"
subscription="$2"
location="${3:-southeastasia}"

case "$env" in
  stg | prd) ;;
  *) echo "Environment must be stg or prd, got: $env" >&2; exit 2 ;;
esac

case "$location" in
  southeastasia) region=sea ;;
  malaysiawest) region=myw ;;
  *) echo "Location must be southeastasia or malaysiawest, got: $location" >&2; exit 2 ;;
esac

resource_group="rg-office-space-mng-tfstate-${region}-${env}"
account="stofficespacemngtf${region}${env}"
container="tfstate"

az account set --subscription "$subscription"
echo "Subscription: $(az account show --query '{name:name, id:id}' -o tsv)"

# A new subscription has most resource providers unregistered; Azure then answers
# "SubscriptionNotFound" when a resource is created. Register the ones the platform uses
# (free, once per subscription). Matches resource_providers_to_register in envs/*/providers.tf.
for namespace in Microsoft.Storage Microsoft.Network Microsoft.App Microsoft.DBforPostgreSQL \
  Microsoft.KeyVault Microsoft.ContainerRegistry Microsoft.OperationalInsights Microsoft.Insights \
  Microsoft.ManagedIdentity Microsoft.Consumption; do
  if [ "$(az provider show --namespace "$namespace" --query registrationState -o tsv)" != "Registered" ]; then
    echo "Registering resource provider $namespace (can take a few minutes)"
    az provider register --namespace "$namespace" --wait -o none
  fi
done

if [ "$(az group exists --name "$resource_group")" != "true" ]; then
  echo "Creating resource group $resource_group in $location"
  az group create --name "$resource_group" --location "$location" \
    --tags product=office-space-mng environment="$env" purpose=terraform-state -o none
fi

if ! az storage account show --name "$account" --resource-group "$resource_group" -o none 2>/dev/null; then
  available=$(az storage account check-name --name "$account" --query nameAvailable -o tsv)
  if [ "$available" != "true" ]; then
    echo "Storage account name $account is taken in another subscription." >&2
    echo "Pick another name here and in infra/envs/*/backend.hcl." >&2
    exit 1
  fi
  echo "Creating storage account $account"
  az storage account create --name "$account" --resource-group "$resource_group" \
    --location "$location" --sku Standard_ZRS --kind StorageV2 \
    --tags product=office-space-mng environment="$env" purpose=terraform-state -o none
fi

echo "Applying security settings to $account"
az storage account update --name "$account" --resource-group "$resource_group" \
  --min-tls-version TLS1_2 --https-only true \
  --allow-blob-public-access false --allow-shared-key-access false -o none

az storage account blob-service-properties update --account-name "$account" \
  --resource-group "$resource_group" \
  --enable-versioning true \
  --enable-delete-retention true --delete-retention-days 30 \
  --enable-container-delete-retention true --container-delete-retention-days 30 -o none

# Created through the management plane, so no data-plane role or storage key is needed yet.
if [ "$(az storage container-rm exists --name "$container" --storage-account "$account" \
  --resource-group "$resource_group" --query exists -o tsv)" != "true" ]; then
  echo "Creating private container $container"
  az storage container-rm create --name "$container" --storage-account "$account" \
    --resource-group "$resource_group" --public-access off -o none
fi

container_id=$(az storage container-rm show --name "$container" --storage-account "$account" \
  --resource-group "$resource_group" --query id -o tsv)
user_id=$(az ad signed-in-user show --query id -o tsv)

# Only the signed-in user gets access to the state (spec #18, decision 4).
# The #19 CI identity is added there, not here.
echo "Granting Storage Blob Data Contributor on $container to the signed-in user"
az role assignment create --assignee-object-id "$user_id" --assignee-principal-type User \
  --role "Storage Blob Data Contributor" --scope "$container_id" -o none

echo "Done. Role assignments can take a few minutes to apply. Next:"
echo "  cd infra/envs/<environment> && terraform init -backend-config=backend.hcl"
