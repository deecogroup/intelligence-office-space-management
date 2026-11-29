output "id" {
  description = "Container Apps environment id, used by #19 to deploy the API and worker."
  value       = azurerm_container_app_environment.main.id
}

output "default_domain" {
  description = "Default domain of the environment; the staff app URL is <app>.<default_domain>."
  value       = azurerm_container_app_environment.main.default_domain
}

output "static_ip_address" {
  description = "Outbound and inbound address of the environment."
  value       = azurerm_container_app_environment.main.static_ip_address
}
