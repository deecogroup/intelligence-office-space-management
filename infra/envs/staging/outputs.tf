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

output "container_app_environment_id" {
  description = "Container Apps environment for the API and worker (#19)."
  value       = module.app_environment.id
}

output "container_app_environment_domain" {
  description = "Default domain; the staff app URL is <app>.<domain>."
  value       = module.app_environment.default_domain
}

output "log_analytics_workspace_id" {
  description = "Log Analytics workspace."
  value       = module.observability.log_analytics_workspace_id
}

output "action_group_id" {
  description = "Action group for alerts added by #19 (container restarts)."
  value       = module.observability.action_group_id
}

output "backup_storage_blob_endpoint" {
  description = "Blob endpoint for the nightly database dump (#21)."
  value       = module.backup_storage.blob_endpoint
}

output "api_url" {
  description = "Staging URL of the staff app and API (the custom domain when api_custom_domain is set)."
  value       = var.api_custom_domain == null ? "https://${azurerm_container_app.api.ingress[0].fqdn}" : "https://${azurerm_container_app_custom_domain.api[0].name}"
}

output "api_default_fqdn" {
  description = "Default Azure name of the API; the CNAME for the custom domain points here."
  value       = azurerm_container_app.api.ingress[0].fqdn
}

output "custom_domain_verification_id" {
  description = "Value of the TXT record asuid.<custom domain> that Azure checks before it accepts the domain."
  value       = azurerm_container_app.api.custom_domain_verification_id
  # Marked sensitive by the provider; not a secret (it is published in DNS). Read it with
  # terraform output -raw custom_domain_verification_id.
  sensitive = true
}

output "api_app_name" {
  description = "API container app, for deploy-staging.yml and manual rollbacks."
  value       = azurerm_container_app.api.name
}

output "worker_app_name" {
  description = "Worker container app, for deploy-staging.yml."
  value       = azurerm_container_app.worker.name
}

output "migrate_job_name" {
  description = "Container Apps job that runs alembic upgrade head, for deploy-staging.yml."
  value       = azurerm_container_app_job.migrate.name
}
