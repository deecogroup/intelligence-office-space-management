# Plans the identity module with a mocked provider (no Azure sign-in) and checks that the app
# identity gets only AcrPull and Key Vault Secrets User (#18 acceptance).
#   cd infra/modules/identity && terraform init && terraform test

mock_provider "azurerm" {}

variables {
  name_suffix         = "office-space-mng-sea-stg"
  location            = "southeastasia"
  resource_group_name = "rg-office-space-mng-sea-stg"
  registry_id         = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.ContainerRegistry/registries/crofficespacemngseastg"
  key_vault_id        = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/kv-ofcspcmng-sea-stg"
  tags                = { product = "office-space-mng" }
}

run "app_identity_roles" {
  command = plan

  assert {
    condition     = azurerm_user_assigned_identity.app.name == "id-app-office-space-mng-sea-stg"
    error_message = "Identity name does not follow the naming rule."
  }

  assert {
    condition = (
      azurerm_role_assignment.app_acr_pull.role_definition_name == "AcrPull" &&
      azurerm_role_assignment.app_acr_pull.scope == var.registry_id
    )
    error_message = "The app identity needs AcrPull on the registry only."
  }

  assert {
    condition = (
      azurerm_role_assignment.app_key_vault_secrets_user.role_definition_name == "Key Vault Secrets User" &&
      azurerm_role_assignment.app_key_vault_secrets_user.scope == var.key_vault_id
    )
    error_message = "The app identity needs Key Vault Secrets User on the vault only."
  }
}
