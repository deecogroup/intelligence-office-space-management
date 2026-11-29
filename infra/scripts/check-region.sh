#!/usr/bin/env bash
# Region checks to run before the first apply (spec #18 section 4.5). Paste the output into the
# pull request. Default region: Southeast Asia (southeastasia); pass malaysiawest to check that one.
#
# Read-only checks:
#   1. Container Apps managed environments are offered in the region.
#   2. PostgreSQL Flexible Server is offered in the region.
#   3. Key Vault and Container Registry are offered in the region.
#   4. PostgreSQL SKUs: Burstable B1ms (staging) and a General Purpose size with
#      zone-redundant high availability (production).
#
# Optional check 5 (--with-environment) CREATES a throwaway resource group, VNet, /26 subnet
# (the smallest app subnet allowed by spec #18) delegated to Microsoft.App/environments and a Container Apps environment, then deletes the
# resource group. It costs a few cents and takes about 10 minutes.
#
# If a check fails, the region cannot host the platform as designed: raise it before applying.
#
# Usage:  az login
#         infra/scripts/check-region.sh <subscription-id> [location] [--with-environment]
set -uo pipefail

if [ $# -lt 1 ]; then
  echo "Usage: $0 <subscription-id> [location] [--with-environment]" >&2
  exit 2
fi

subscription="$1"
location="southeastasia"
with_environment=false
shift
for arg in "$@"; do
  case "$arg" in
    --with-environment) with_environment=true ;;
    *) location="$arg" ;;
  esac
done

az account set --subscription "$subscription" || exit 1
display_name=$(az account list-locations --query "[?name=='$location'].displayName" -o tsv)
if [ -z "$display_name" ]; then
  echo "Unknown location: $location" >&2
  exit 2
fi

failures=0
pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1"; failures=$((failures + 1)); }

echo "Region checks for $display_name ($location), subscription $subscription"
echo "Run at $(date -u '+%Y-%m-%d %H:%M UTC') with az $(az version --query '"azure-cli"' -o tsv)"
echo

offered() {
  # $1 provider namespace, $2 resource type
  az provider show --namespace "$1" \
    --query "resourceTypes[?resourceType=='$2'].locations[]" -o tsv |
    tr -d '\r' | grep -qix "$display_name"
}

check_offered() {
  if offered "$1" "$2"; then pass "$1/$2 offered"; else fail "$1/$2 not offered"; fi
}

check_offered Microsoft.App managedEnvironments
check_offered Microsoft.DBforPostgreSQL flexibleServers
check_offered Microsoft.KeyVault vaults
check_offered Microsoft.ContainerRegistry registries

skus=$(az postgres flexible-server list-skus --location "$location" -o json 2>/dev/null)
if [ -z "$skus" ]; then
  fail "PostgreSQL SKU list could not be read"
else
  if echo "$skus" | grep -q '"Standard_B1ms"'; then
    pass "PostgreSQL Burstable Standard_B1ms offered (staging)"
  else
    fail "PostgreSQL Burstable Standard_B1ms not offered (staging)"
  fi
  if echo "$skus" | grep -q '"Standard_D2ds_v5"'; then
    pass "PostgreSQL General Purpose Standard_D2ds_v5 offered (production)"
  else
    fail "PostgreSQL General Purpose Standard_D2ds_v5 not offered (production)"
  fi
  if echo "$skus" | grep -q '"ZoneRedundant"'; then
    pass "PostgreSQL zone-redundant high availability offered (production)"
  else
    fail "PostgreSQL zone-redundant high availability not offered (production)"
  fi
fi

if [ "$with_environment" = true ]; then
  group="rg-office-space-mng-regioncheck-$(date +%s)"
  echo
  echo "Creating throwaway Container Apps environment in $group (deleted at the end)"
  trap 'echo "Deleting $group"; az group delete --name "$group" --yes --no-wait' EXIT
  if az group create --name "$group" --location "$location" --tags purpose=region-check -o none &&
    az network vnet create --resource-group "$group" --name vnet-check \
      --address-prefixes 10.99.0.0/16 --subnet-name snet-app --subnet-prefixes 10.99.0.0/26 -o none &&
    az network vnet subnet update --resource-group "$group" --vnet-name vnet-check --name snet-app \
      --delegations Microsoft.App/environments -o none &&
    az containerapp env create --resource-group "$group" --name cae-check --location "$location" \
      --infrastructure-subnet-resource-id "$(az network vnet subnet show --resource-group "$group" \
        --vnet-name vnet-check --name snet-app --query id -o tsv)" \
      --enable-workload-profiles --logs-destination none -o none; then
    pass "Container Apps environment (workload profiles) created in a /26 VNet subnet"
  else
    fail "Container Apps environment in a VNet subnet could not be created"
  fi
else
  echo
  echo "SKIP  Container Apps environment in a VNet (run with --with-environment)"
fi

echo
if [ "$failures" -eq 0 ]; then
  echo "Result: all checks passed for $location"
else
  echo "Result: $failures check(s) failed for $location"
fi
exit "$failures"
