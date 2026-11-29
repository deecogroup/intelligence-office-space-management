# Plans the keyvault module with a mocked provider (no Azure sign-in) and checks the
# #18 acceptance settings: RBAC mode, soft delete, purge protection, firewall.
#   cd infra/modules/keyvault && terraform init && terraform test

mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000001"
      object_id = "00000000-0000-0000-0000-000000000002"
    }
  }
}
mock_provider "time" {}

variables {
  name                = "kv-ofcspcmng-sea-stg"
  location            = "southeastasia"
  resource_group_name = "rg-office-space-mng-sea-stg"
  allowed_subnet_ids  = ["/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet/subnets/snet-app"]
  tags                = { product = "office-space-mng" }
}

run "vault_settings" {
  command = plan

  assert {
    condition     = azurerm_key_vault.main.rbac_authorization_enabled == true
    error_message = "Key Vault must use RBAC authorisation."
  }

  assert {
    condition     = azurerm_key_vault.main.purge_protection_enabled == true
    error_message = "Key Vault must have purge protection on."
  }

  assert {
    condition     = azurerm_key_vault.main.soft_delete_retention_days == 90
    error_message = "Key Vault soft delete must keep deleted items 90 days."
  }

  assert {
    condition     = azurerm_key_vault.main.network_acls[0].default_action == "Deny"
    error_message = "The vault firewall must refuse requests by default."
  }

  assert {
    condition     = azurerm_role_assignment.terraform_secrets_officer.role_definition_name == "Key Vault Secrets Officer"
    error_message = "Terraform's own identity needs Key Vault Secrets Officer to write the database password."
  }

  assert {
    condition     = length(azurerm_monitor_diagnostic_setting.main) == 0
    error_message = "Diagnostics stay off until the Log Analytics workspace exists."
  }
}

run "name_too_long" {
  command = plan

  variables {
    name = "kv-office-space-mng-sea-stg"
  }

  expect_failures = [var.name]
}
