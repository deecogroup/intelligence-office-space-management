# Backup storage: the Azure-side staging area for the nightly database dump (spec #18 decision
# 7). The dump is encrypted by the job itself (key in Key Vault, built in #21) and shipped from
# here to the off-region copy, whose target waits on the Decree 53 answer (spec open item 1).
#
# Zone-redundant, TLS 1.2, no public blob access, no shared keys (Azure AD only), firewall that
# admits only the app subnet (where the dump job runs), trusted Azure services and the addresses
# in allowed_ip_ranges. Dumps are deleted after retention_days.
#
# Write access for the dump job is granted in #21, with the identity that runs it.

resource "azurerm_storage_account" "main" {
  # Storage account names allow lowercase letters and digits only, at most 24.
  name                = var.name
  location            = var.location
  resource_group_name = var.resource_group_name

  account_kind             = "StorageV2"
  account_tier             = "Standard"
  account_replication_type = var.replication_type
  access_tier              = "Cool"

  min_tls_version                   = "TLS1_2"
  https_traffic_only_enabled        = true
  allow_nested_items_to_be_public   = false
  shared_access_key_enabled         = false
  default_to_oauth_authentication   = true
  infrastructure_encryption_enabled = true
  cross_tenant_replication_enabled  = false

  blob_properties {
    delete_retention_policy {
      days = 7
    }

    container_delete_retention_policy {
      days = 7
    }
  }

  network_rules {
    default_action             = "Deny"
    bypass                     = ["AzureServices"]
    ip_rules                   = var.allowed_ip_ranges
    virtual_network_subnet_ids = var.allowed_subnet_ids
  }

  tags = var.tags
}

# Created through the management API (storage_account_id), so no storage key is needed.
resource "azurerm_storage_container" "db_dumps" {
  name                  = "db-dumps"
  storage_account_id    = azurerm_storage_account.main.id
  container_access_type = "private"
}

resource "azurerm_storage_management_policy" "main" {
  storage_account_id = azurerm_storage_account.main.id

  rule {
    name    = "delete-old-db-dumps"
    enabled = true

    filters {
      blob_types   = ["blockBlob"]
      prefix_match = ["${azurerm_storage_container.db_dumps.name}/"]
    }

    actions {
      base_blob {
        delete_after_days_since_creation_greater_than = var.retention_days
      }
    }
  }
}
