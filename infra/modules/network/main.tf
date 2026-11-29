# Network: one VNet with an app subnet for the Container Apps environment and a database
# subnet for PostgreSQL Flexible Server, plus the NSG that guards the database subnet.
# Neither subnet can be resized or swapped after the services are created in them, so the
# address plan in infra/README.md is reviewed before the first apply.

resource "azurerm_virtual_network" "main" {
  name                = "vnet-${var.name_suffix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  address_space       = [var.address_space]
  tags                = var.tags
}

resource "azurerm_subnet" "app" {
  name                 = "snet-app"
  resource_group_name  = var.resource_group_name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = [var.app_subnet_prefix]

  # Lets the Key Vault and backup storage firewalls admit traffic from this subnet.
  service_endpoints = ["Microsoft.KeyVault", "Microsoft.Storage"]

  delegation {
    name = "container-apps"

    service_delegation {
      name    = "Microsoft.App/environments"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

resource "azurerm_subnet" "database" {
  name                 = "snet-db"
  resource_group_name  = var.resource_group_name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = [var.database_subnet_prefix]

  # Azure adds this endpoint when it creates the server (backups and write-ahead log go to
  # Azure Storage); declared so Terraform does not try to remove it.
  service_endpoints = ["Microsoft.Storage"]

  delegation {
    name = "postgresql-flexible-server"

    service_delegation {
      name    = "Microsoft.DBforPostgreSQL/flexibleServers"
      actions = ["Microsoft.Network/virtualNetworks/subnets/join/action"]
    }
  }
}

# Inbound to the database subnet: PostgreSQL from the app subnet, and traffic inside the
# database subnet (the standby server in high availability replicates from the primary).
# Everything else from the VNet is denied; internet inbound is already denied by the default
# DenyAllInBound rule. Outbound is left at the defaults: the server needs Azure Storage for
# its backups and write-ahead log.
resource "azurerm_network_security_group" "database" {
  name                = "nsg-db-${var.name_suffix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  tags                = var.tags

  security_rule {
    name                       = "allow-postgres-from-app-subnet"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_address_prefix      = var.app_subnet_prefix
    source_port_range          = "*"
    destination_address_prefix = var.database_subnet_prefix
    destination_port_range     = "5432"
  }

  security_rule {
    name                       = "allow-within-database-subnet"
    priority                   = 110
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "*"
    source_address_prefix      = var.database_subnet_prefix
    source_port_range          = "*"
    destination_address_prefix = var.database_subnet_prefix
    destination_port_range     = "*"
  }

  security_rule {
    name                       = "deny-other-vnet-inbound"
    priority                   = 4000
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_address_prefix      = "VirtualNetwork"
    source_port_range          = "*"
    destination_address_prefix = "*"
    destination_port_range     = "*"
  }
}

resource "azurerm_subnet_network_security_group_association" "database" {
  subnet_id                 = azurerm_subnet.database.id
  network_security_group_id = azurerm_network_security_group.database.id
}
