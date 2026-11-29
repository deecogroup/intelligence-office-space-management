# Database: PostgreSQL 16 Flexible Server with private access only (delegated subnet and a
# private DNS zone linked to the VNet), one application database, the extensions the
# migrations need, and TLS required. No public endpoint and no firewall rules.
#
# Protected from deletion in every environment (staging holds customer test data too):
# prevent_destroy stops Terraform from deleting or replacing the server or the database, and
# an Azure CanNotDelete lock stops deletion from the portal and the CLI.

data "azurerm_client_config" "current" {}

resource "azurerm_private_dns_zone" "postgres" {
  # Private access needs a zone ending in .postgres.database.azure.com.
  name                = "${var.name_suffix}.private.postgres.database.azure.com"
  resource_group_name = var.resource_group_name
  tags                = var.tags
}

resource "azurerm_private_dns_zone_virtual_network_link" "postgres" {
  name                  = "vnet-link"
  resource_group_name   = var.resource_group_name
  private_dns_zone_name = azurerm_private_dns_zone.postgres.name
  virtual_network_id    = var.vnet_id
  registration_enabled  = false
  tags                  = var.tags
}

resource "azurerm_postgresql_flexible_server" "main" {
  name                = "psql-${var.name_suffix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  version             = var.postgres_version
  sku_name            = var.sku_name
  storage_mb          = var.storage_mb
  auto_grow_enabled   = true
  zone                = var.zone

  delegated_subnet_id           = var.delegated_subnet_id
  private_dns_zone_id           = azurerm_private_dns_zone.postgres.id
  public_network_access_enabled = false

  administrator_login    = var.administrator_login
  administrator_password = var.administrator_password

  # Azure AD sign-in is on next to the password, so the app can move to its managed identity
  # (token instead of password). Password sign-in is turned off once the backend uses tokens.
  authentication {
    password_auth_enabled         = var.password_auth_enabled
    active_directory_auth_enabled = true
    tenant_id                     = data.azurerm_client_config.current.tenant_id
  }

  backup_retention_days        = var.backup_retention_days
  geo_redundant_backup_enabled = var.geo_redundant_backup_enabled

  dynamic "high_availability" {
    for_each = var.high_availability_enabled ? [1] : []

    content {
      mode = "ZoneRedundant"
    }
  }

  maintenance_window {
    day_of_week  = var.maintenance_window.day_of_week
    start_hour   = var.maintenance_window.start_hour
    start_minute = 0
  }

  tags = var.tags

  # The server can only join the subnet once the DNS zone is linked to the VNet.
  depends_on = [azurerm_private_dns_zone_virtual_network_link.postgres]

  lifecycle {
    prevent_destroy = true

    # Azure swaps the zones after a high-availability failover; do not move the server back.
    ignore_changes = [
      zone,
      high_availability[0].standby_availability_zone,
    ]
  }
}

resource "azurerm_management_lock" "server" {
  name       = "lock-cannot-delete"
  scope      = azurerm_postgresql_flexible_server.main.id
  lock_level = "CanNotDelete"
  notes      = "Holds customer data (staging: customer test data). Remove only with the owner's approval."
}

# TLS required; connections and checkpoints logged; repeated failed logins throttled.
resource "azurerm_postgresql_flexible_server_configuration" "require_secure_transport" {
  name      = "require_secure_transport"
  server_id = azurerm_postgresql_flexible_server.main.id
  value     = "on"
}

resource "azurerm_postgresql_flexible_server_configuration" "log_connections" {
  name      = "log_connections"
  server_id = azurerm_postgresql_flexible_server.main.id
  value     = "on"
}

resource "azurerm_postgresql_flexible_server_configuration" "log_checkpoints" {
  name      = "log_checkpoints"
  server_id = azurerm_postgresql_flexible_server.main.id
  value     = "on"
}

resource "azurerm_postgresql_flexible_server_configuration" "connection_throttling" {
  name      = "connection_throttle.enable"
  server_id = azurerm_postgresql_flexible_server.main.id
  value     = "on"
}

# Extensions must be allow-listed before a migration can CREATE EXTENSION them.
resource "azurerm_postgresql_flexible_server_configuration" "extensions" {
  count = length(var.extensions) > 0 ? 1 : 0

  name      = "azure.extensions"
  server_id = azurerm_postgresql_flexible_server.main.id
  value     = join(",", var.extensions)
}

resource "azurerm_postgresql_flexible_server_database" "app" {
  name      = var.database_name
  server_id = azurerm_postgresql_flexible_server.main.id
  charset   = "UTF8"
  collation = "en_US.utf8"

  lifecycle {
    # Never drop the application database by accident.
    prevent_destroy = true
  }
}
