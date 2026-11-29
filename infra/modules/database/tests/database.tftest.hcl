# Plans the database module with a mocked provider (no Azure sign-in) and checks private
# access, TLS, backups, extensions and the high-availability switch.
#   cd infra/modules/database && terraform init && terraform test

mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000001"
    }
  }
}

variables {
  name_suffix            = "office-space-mng-sea-stg"
  location               = "southeastasia"
  resource_group_name    = "rg-office-space-mng-sea-stg"
  vnet_id                = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet"
  delegated_subnet_id    = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet/subnets/snet-db"
  sku_name               = "B_Standard_B1ms"
  administrator_password = "test-only-not-a-secret"
  database_name          = "office_space_mng"
  tags                   = { product = "office-space-mng" }
}

run "staging_settings" {
  command = plan

  assert {
    condition     = azurerm_postgresql_flexible_server.main.name == "psql-office-space-mng-sea-stg"
    error_message = "Server name does not follow the naming rule."
  }

  assert {
    condition     = azurerm_postgresql_flexible_server.main.public_network_access_enabled == false
    error_message = "The database must have no public network access."
  }

  assert {
    condition     = azurerm_postgresql_flexible_server.main.delegated_subnet_id == var.delegated_subnet_id
    error_message = "The server must be in the delegated database subnet."
  }

  assert {
    condition     = endswith(azurerm_private_dns_zone.postgres.name, ".postgres.database.azure.com")
    error_message = "Private access needs a DNS zone ending in .postgres.database.azure.com."
  }

  assert {
    condition     = azurerm_postgresql_flexible_server.main.version == "16"
    error_message = "PostgreSQL must be version 16."
  }

  assert {
    condition     = azurerm_postgresql_flexible_server.main.backup_retention_days == 14
    error_message = "Backup retention must be 14 days."
  }

  assert {
    condition     = azurerm_postgresql_flexible_server_configuration.require_secure_transport.value == "on"
    error_message = "TLS must be required."
  }

  assert {
    condition = alltrue([
      azurerm_postgresql_flexible_server_configuration.log_connections.value == "on",
      azurerm_postgresql_flexible_server_configuration.log_checkpoints.value == "on",
      azurerm_postgresql_flexible_server_configuration.connection_throttling.value == "on",
    ])
    error_message = "Connection logging, checkpoint logging and connection throttling must be on."
  }

  assert {
    condition     = contains(split(",", azurerm_postgresql_flexible_server_configuration.extensions[0].value), "BTREE_GIST")
    error_message = "btree_gist must be allow-listed for the parking migration."
  }

  assert {
    condition     = length(azurerm_postgresql_flexible_server.main.high_availability) == 0
    error_message = "Staging has no high availability."
  }

  assert {
    condition     = azurerm_management_lock.server.lock_level == "CanNotDelete"
    error_message = "The server must have a delete lock."
  }

  assert {
    condition     = azurerm_postgresql_flexible_server.main.authentication[0].active_directory_auth_enabled == true
    error_message = "Azure AD sign-in must be on."
  }
}

run "production_high_availability" {
  command = plan

  variables {
    sku_name                  = "GP_Standard_D2ds_v5"
    zone                      = "1"
    high_availability_enabled = true
  }

  assert {
    condition     = azurerm_postgresql_flexible_server.main.high_availability[0].mode == "ZoneRedundant"
    error_message = "Production uses zone-redundant high availability."
  }
}
