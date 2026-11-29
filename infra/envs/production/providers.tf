# Azure provider for the production subscription.
# Only the core resource providers plus the ones this platform uses are registered,
# so the signed-in account does not need rights to register every provider.

provider "azurerm" {
  subscription_id = var.subscription_id

  resource_provider_registrations = "core"
  resource_providers_to_register = [
    "Microsoft.App",
    "Microsoft.ContainerRegistry",
    "Microsoft.DBforPostgreSQL",
    "Microsoft.Insights",
    "Microsoft.KeyVault",
    "Microsoft.OperationalInsights",
  ]

  features {}
}
