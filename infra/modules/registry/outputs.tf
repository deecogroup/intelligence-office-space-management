output "id" {
  description = "Registry id, the scope of the AcrPull and AcrPush roles."
  value       = azurerm_container_registry.main.id
}

output "login_server" {
  description = "Registry host name for image references, e.g. crofficespacemngseastg.azurecr.io."
  value       = azurerm_container_registry.main.login_server
}
