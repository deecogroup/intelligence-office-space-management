# Key Vault in RBAC mode with soft delete and purge protection. Terraform creates the vault and
# who may read it, never the application secret values (database-url, anthropic-api-key,
# gmail-oauth, auth-google, auth-entra are set by hand or by #19). The one exception is the
# database administrator password generated in the environment root.
#
# Network: public endpoint on, but every request is refused unless it comes from the app subnet
# (service endpoint), a trusted Azure service, or an address in allowed_ip_ranges (the person
# or runner running Terraform, which reads and writes secrets).

data "azurerm_client_config" "current" {}

resource "azurerm_key_vault" "main" {
  name                = var.name
  location            = var.location
  resource_group_name = var.resource_group_name
  tenant_id           = data.azurerm_client_config.current.tenant_id
  sku_name            = "standard"

  rbac_authorization_enabled = true
  soft_delete_retention_days = 90
  purge_protection_enabled   = true

  public_network_access_enabled = true

  network_acls {
    default_action             = "Deny"
    bypass                     = "AzureServices"
    ip_rules                   = var.allowed_ip_ranges
    virtual_network_subnet_ids = var.allowed_subnet_ids
  }

  tags = var.tags

  lifecycle {
    # Holds the secrets of the environment; never delete it by accident.
    prevent_destroy = true
  }
}

# Whoever runs Terraform manages the secrets Terraform writes (the database administrator
# password). RBAC mode gives the creator no data access by default.
resource "azurerm_role_assignment" "terraform_secrets_officer" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

# Role assignments take a short while to apply; wait before Terraform writes a secret.
resource "time_sleep" "role_propagation" {
  create_duration = "60s"

  depends_on = [azurerm_role_assignment.terraform_secrets_officer]
}

resource "azurerm_monitor_diagnostic_setting" "main" {
  count = var.diagnostics_enabled ? 1 : 0

  name                       = "to-log-analytics"
  target_resource_id         = azurerm_key_vault.main.id
  log_analytics_workspace_id = var.log_analytics_workspace_id

  enabled_log {
    category_group = "audit"
  }

  enabled_metric {
    category = "AllMetrics"
  }
}
