# Managed identity for the app: one user-assigned identity shared by the API and the worker
# container apps. It gets exactly two roles (#18 acceptance): AcrPull on the registry and
# Key Vault Secrets User on the vault. The CI identity (AcrPush), the migration identity and
# GitHub OIDC are #19; the database role for Azure AD sign-in is #67.

resource "azurerm_user_assigned_identity" "app" {
  name                = "id-app-${var.name_suffix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = var.tags
}

resource "azurerm_role_assignment" "app_acr_pull" {
  scope                = var.registry_id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "app_key_vault_secrets_user" {
  scope                = var.key_vault_id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
  principal_type       = "ServicePrincipal"
}
