# Plans the backup-storage module with a mocked provider (no Azure sign-in) and checks the
# security settings and the 35-day lifecycle rule.
#   cd infra/modules/backup-storage && terraform init && terraform test

mock_provider "azurerm" {}

variables {
  name                = "stofficespacemngbkseastg"
  location            = "southeastasia"
  resource_group_name = "rg-office-space-mng-sea-stg"
  allowed_subnet_ids  = ["/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet/subnets/snet-app"]
  tags                = { product = "office-space-mng" }

  log_analytics_workspace_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.OperationalInsights/workspaces/log"
}

run "storage_settings" {
  command = plan

  assert {
    condition     = azurerm_storage_account.main.account_replication_type == "ZRS"
    error_message = "Backup storage must be zone-redundant."
  }

  assert {
    condition     = azurerm_storage_account.main.min_tls_version == "TLS1_2"
    error_message = "Backup storage must require TLS 1.2."
  }

  assert {
    condition     = azurerm_storage_account.main.allow_nested_items_to_be_public == false
    error_message = "Backup storage must not allow public blob access."
  }

  assert {
    condition     = azurerm_storage_account.main.shared_access_key_enabled == false
    error_message = "Backup storage must refuse storage keys (Azure AD only)."
  }

  assert {
    condition     = azurerm_storage_account.main.network_rules[0].default_action == "Deny"
    error_message = "The storage firewall must refuse requests by default."
  }

  assert {
    condition     = azurerm_storage_container.db_dumps.container_access_type == "private"
    error_message = "The db-dumps container must be private."
  }

  assert {
    condition     = azurerm_storage_management_policy.main.rule[0].actions[0].base_blob[0].delete_after_days_since_creation_greater_than == 35
    error_message = "Dumps must be deleted after 35 days."
  }
}

run "name_with_hyphens_refused" {
  command = plan

  variables {
    name = "st-office-space-mng-bk"
  }

  expect_failures = [var.name]
}
