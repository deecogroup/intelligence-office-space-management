output "storage_account_id" {
  description = "Storage account id, the scope for the dump job role in #21."
  value       = azurerm_storage_account.main.id
}

output "container_name" {
  description = "Private container that holds the encrypted dumps."
  value       = azurerm_storage_container.db_dumps.name
}

output "blob_endpoint" {
  description = "Blob endpoint the dump job writes to."
  value       = azurerm_storage_account.main.primary_blob_endpoint
}
