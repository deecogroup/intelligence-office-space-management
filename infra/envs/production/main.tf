# Production environment root: one resource group, tagged, that the modules
# (network, database, identity, keyvault, registry, ...) are added to.

locals {
  # Short region code in every resource name, e.g. rg-office-space-mng-sea-stg.
  region_codes = {
    southeastasia = "sea"
    malaysiawest  = "myw"
  }
  name_suffix = "office-space-mng-${local.region_codes[var.location]}-${var.environment}"

  # Key Vault names are limited to 24 characters, so the vault uses a short form.
  key_vault_name = "kv-ofcspcmng-${local.region_codes[var.location]}-${var.environment}"

  # Storage account names allow 24 lowercase letters and digits: no hyphens.
  backup_storage_name = "stofficespacemngbk${local.region_codes[var.location]}${var.environment}"

  tags = {
    product     = "office-space-mng"
    environment = var.environment
    owner       = var.owner
  }
}

resource "azurerm_resource_group" "main" {
  name     = "rg-${local.name_suffix}"
  location = var.location
  tags     = local.tags
}

module "network" {
  source = "../../modules/network"

  name_suffix            = local.name_suffix
  location               = var.location
  resource_group_name    = azurerm_resource_group.main.name
  address_space          = var.address_space
  app_subnet_prefix      = var.app_subnet_prefix
  database_subnet_prefix = var.database_subnet_prefix
  tags                   = local.tags
}

# The administrator password lives in state (state access is limited, spec #18 decision 4)
# and in Key Vault (database-admin-password); it never appears in code or output.
# #67 removes it once the app signs in with Azure AD tokens.
# Letters and digits only, so it can go into a database URL without escaping.
resource "random_password" "database_admin" {
  length  = 40
  special = false
}

module "database" {
  source = "../../modules/database"

  name_suffix                  = local.name_suffix
  location                     = var.location
  resource_group_name          = azurerm_resource_group.main.name
  vnet_id                      = module.network.vnet_id
  delegated_subnet_id          = module.network.database_subnet_id
  sku_name                     = var.database.sku_name
  storage_mb                   = var.database.storage_mb
  zone                         = var.database.zone
  high_availability_enabled    = var.database.high_availability_enabled
  geo_redundant_backup_enabled = var.database.geo_redundant_backup_enabled
  administrator_password       = random_password.database_admin.result
  database_name                = var.database_name
  tags                         = local.tags
}

module "registry" {
  source = "../../modules/registry"

  name_suffix         = local.name_suffix
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = var.registry_sku
  tags                = local.tags
}

module "keyvault" {
  source = "../../modules/keyvault"

  name                = local.key_vault_name
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  allowed_subnet_ids  = [module.network.app_subnet_id]
  allowed_ip_ranges   = var.terraform_runner_ip_ranges

  diagnostics_enabled        = true
  log_analytics_workspace_id = module.observability.log_analytics_workspace_id

  tags = local.tags
}

module "identity" {
  source = "../../modules/identity"

  name_suffix         = local.name_suffix
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  registry_id         = module.registry.id
  key_vault_id        = module.keyvault.id
  tags                = local.tags
}

# Accepted scanner finding AZU-0017 (no expiry date): an expiry would not rotate the password,
# only mark it; #67 removes the secret when the app signs in with Azure AD tokens.
#trivy:ignore:AZU-0017
resource "azurerm_key_vault_secret" "database_admin_password" {
  name         = "database-admin-password"
  value        = random_password.database_admin.result
  key_vault_id = module.keyvault.id
  content_type = "text/plain"
  tags         = local.tags

  # Waits for Terraform's own Key Vault Secrets Officer role to apply.
  depends_on = [module.keyvault]

  lifecycle {
    # #67 removes this secret on purpose by deleting the block; until then, keep it.
    prevent_destroy = true
  }
}

module "observability" {
  source = "../../modules/observability"

  name_suffix             = local.name_suffix
  location                = var.location
  resource_group_name     = azurerm_resource_group.main.name
  resource_group_id       = azurerm_resource_group.main.id
  postgres_server_id      = module.database.server_id
  log_retention_days      = var.log_retention_days
  log_daily_quota_gb      = var.log_daily_quota_gb
  action_group_short_name = "osm-${var.environment}"
  alert_emails            = var.alert_emails
  alert_phones            = var.alert_phones
  budget_amount           = var.budget_amount
  tags                    = local.tags
}

module "app_environment" {
  source = "../../modules/app-environment"

  name_suffix                = local.name_suffix
  location                   = var.location
  resource_group_name        = azurerm_resource_group.main.name
  infrastructure_subnet_id   = module.network.app_subnet_id
  log_analytics_workspace_id = module.observability.log_analytics_workspace_id
  zone_redundancy_enabled    = var.app_zone_redundancy_enabled
  tags                       = local.tags
}

module "backup_storage" {
  source = "../../modules/backup-storage"

  name                = local.backup_storage_name
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  allowed_subnet_ids  = [module.network.app_subnet_id]
  # The storage firewall takes plain addresses, not /32.
  allowed_ip_ranges          = [for r in var.terraform_runner_ip_ranges : trimsuffix(r, "/32")]
  log_analytics_workspace_id = module.observability.log_analytics_workspace_id
  tags                       = local.tags
}
