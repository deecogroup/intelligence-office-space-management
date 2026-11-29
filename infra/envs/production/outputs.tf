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
