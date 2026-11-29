# Production environment root: one resource group, tagged, that the modules
# (network, database, identity, keyvault, registry, ...) are added to.

locals {
  # Short region code in every resource name, e.g. rg-office-space-mng-sea-stg.
  region_codes = {
    southeastasia = "sea"
    malaysiawest  = "myw"
  }
  name_suffix = "office-space-mng-${local.region_codes[var.location]}-${var.environment}"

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
# and is written to Key Vault by the keyvault module (#18 task 3); it never appears in code or output.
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
