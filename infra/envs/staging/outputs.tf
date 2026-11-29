output "resource_group_name" {
  description = "Resource group that holds the environment."
  value       = azurerm_resource_group.main.name
}

output "location" {
  description = "Region the environment is deployed to."
  value       = azurerm_resource_group.main.location
}
