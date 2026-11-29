output "resource_group_name" {
  description = "Resource group that holds the environment."
  value       = azurerm_resource_group.main.name
}

output "location" {
  description = "Region the environment is deployed to."
  value       = azurerm_resource_group.main.location
}

output "database_fqdn" {
  description = "Private host name of the PostgreSQL server (resolves inside the VNet only)."
  value       = module.database.fqdn
}

output "database_name" {
  description = "Application database."
  value       = module.database.database_name
}

output "registry_login_server" {
  description = "Registry host name for image references."
  value       = module.registry.login_server
}

output "key_vault_uri" {
  description = "Key Vault address for secret references."
  value       = module.keyvault.vault_uri
}

output "app_identity_id" {
  description = "Managed identity for the API and worker container apps."
  value       = module.identity.app_identity_id
}

output "app_identity_client_id" {
  description = "Client id of the app identity (AZURE_CLIENT_ID inside the containers)."
  value       = module.identity.app_identity_client_id
}
