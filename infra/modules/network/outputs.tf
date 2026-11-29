output "vnet_id" {
  description = "VNet id, used to link the PostgreSQL private DNS zone."
  value       = azurerm_virtual_network.main.id
}

output "app_subnet_id" {
  description = "App subnet id, for the Container Apps environment."
  value       = azurerm_subnet.app.id
}

output "database_subnet_id" {
  description = "Database subnet id, for PostgreSQL Flexible Server."
  # Depends on the NSG association, so the server is only created once the NSG is in place.
  value = azurerm_subnet_network_security_group_association.database.subnet_id
}
