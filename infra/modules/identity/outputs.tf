output "app_identity_id" {
  description = "Resource id of the app identity, assigned to the API and worker container apps."
  value       = azurerm_user_assigned_identity.app.id
}

output "app_identity_client_id" {
  description = "Client id of the app identity, used by azure-identity inside the containers."
  value       = azurerm_user_assigned_identity.app.client_id
}

output "app_identity_principal_id" {
  description = "Object id of the app identity, for further role assignments (e.g. #67)."
  value       = azurerm_user_assigned_identity.app.principal_id
}
