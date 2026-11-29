# Azure provider for the production subscription.
# Only the core resource providers plus the ones this platform uses are registered,
# so the signed-in account does not need rights to register every provider.

provider "azurerm" {
  subscription_id = var.subscription_id

  # Storage is reached with Azure AD only; the backup storage refuses storage keys.
  storage_use_azuread = true

  resource_provider_registrations = "core"
  resource_providers_to_register = [
    "Microsoft.App",
    "Microsoft.ContainerRegistry",
    "Microsoft.DBforPostgreSQL",
    "Microsoft.Insights",
    "Microsoft.KeyVault",
    "Microsoft.OperationalInsights",
    "Microsoft.Storage",
  ]

  features {
    key_vault {
      # Never purge a deleted vault or secret on destroy (purge protection forbids it anyway);
      # recover a soft-deleted vault or secret with the same name instead of failing.
      purge_soft_delete_on_destroy          = false
      purge_soft_deleted_secrets_on_destroy = false
      recover_soft_deleted_key_vaults       = true
      recover_soft_deleted_secrets          = true
    }
  }
}
