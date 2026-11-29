output "id" {
  description = "Vault id, the scope of the Key Vault Secrets User role."
  value       = azurerm_key_vault.main.id
}

output "name" {
  description = "Vault name."
  value       = azurerm_key_vault.main.name
}

output "vault_uri" {
  description = "Vault address for Key Vault references in Container Apps."
  value       = azurerm_key_vault.main.vault_uri
}
