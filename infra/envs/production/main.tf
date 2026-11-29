# Production environment root: one resource group, tagged, that the modules
# (network, database, identity, keyvault, registry, ...) are added to in later tasks.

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
