output "server_id" {
  description = "PostgreSQL server id, for alerts and diagnostics."
  value       = azurerm_postgresql_flexible_server.main.id
}

output "fqdn" {
  description = "Private host name of the server; resolves only inside the VNet."
  value       = azurerm_postgresql_flexible_server.main.fqdn
}

output "database_name" {
  description = "Application database."
  value       = azurerm_postgresql_flexible_server_database.app.name
}

output "administrator_login" {
  description = "Server administrator name."
  value       = azurerm_postgresql_flexible_server.main.administrator_login
}
