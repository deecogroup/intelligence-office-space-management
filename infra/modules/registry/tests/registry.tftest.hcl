# Plans the registry module with a mocked provider (no Azure sign-in).
#   cd infra/modules/registry && terraform init && terraform test

mock_provider "azurerm" {}

variables {
  name_suffix         = "office-space-mng-sea-stg"
  location            = "southeastasia"
  resource_group_name = "rg-office-space-mng-sea-stg"
  sku                 = "Basic"
  tags                = { product = "office-space-mng" }
}

run "registry_settings" {
  command = plan

  assert {
    condition     = azurerm_container_registry.main.name == "crofficespacemngseastg"
    error_message = "Registry name does not follow the naming rule."
  }

  assert {
    condition     = azurerm_container_registry.main.admin_enabled == false
    error_message = "The registry admin user must be off."
  }

  assert {
    condition     = azurerm_container_registry.main.anonymous_pull_enabled == false
    error_message = "Anonymous pull must be off."
  }
}
