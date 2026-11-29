# Plans the network module with a mocked provider (no Azure sign-in) and checks the subnet
# delegations and the database NSG (#18 acceptance: 5432 from the app subnet and nothing else).
#   cd infra/modules/network && terraform init && terraform test

mock_provider "azurerm" {}

variables {
  name_suffix            = "office-space-mng-sea-stg"
  location               = "southeastasia"
  resource_group_name    = "rg-office-space-mng-sea-stg"
  address_space          = "10.20.0.0/16"
  app_subnet_prefix      = "10.20.0.0/23"
  database_subnet_prefix = "10.20.2.0/26"
  tags                   = { product = "office-space-mng" }
}

run "subnets_and_nsg" {
  command = plan

  assert {
    condition     = azurerm_virtual_network.main.name == "vnet-office-space-mng-sea-stg"
    error_message = "VNet name does not follow the naming rule."
  }

  assert {
    condition     = azurerm_subnet.app.delegation[0].service_delegation[0].name == "Microsoft.App/environments"
    error_message = "App subnet must be delegated to Microsoft.App/environments."
  }

  assert {
    condition     = alltrue([for e in ["Microsoft.KeyVault", "Microsoft.Storage"] : contains(azurerm_subnet.app.service_endpoints, e)])
    error_message = "App subnet needs the Key Vault and Storage service endpoints for their firewalls."
  }

  assert {
    condition     = azurerm_subnet.database.delegation[0].service_delegation[0].name == "Microsoft.DBforPostgreSQL/flexibleServers"
    error_message = "Database subnet must be delegated to PostgreSQL Flexible Server."
  }

  # The only Allow rule that reaches the database from outside its own subnet is 5432/TCP
  # from the app subnet.
  assert {
    condition = alltrue([
      for rule in azurerm_network_security_group.database.security_rule :
      rule.access == "Deny" || rule.source_address_prefix == var.database_subnet_prefix || (
        rule.source_address_prefix == var.app_subnet_prefix &&
        rule.destination_port_range == "5432" &&
        rule.protocol == "Tcp"
      )
      if rule.direction == "Inbound"
    ])
    error_message = "The database NSG allows inbound traffic other than 5432/TCP from the app subnet."
  }

  assert {
    condition = length([
      for rule in azurerm_network_security_group.database.security_rule : rule
      if rule.access == "Deny" && rule.source_address_prefix == "VirtualNetwork"
    ]) == 1
    error_message = "The database NSG must deny other inbound traffic from the VNet."
  }
}

run "app_subnet_too_small" {
  command = plan

  variables {
    app_subnet_prefix = "10.20.0.0/27"
  }

  expect_failures = [var.app_subnet_prefix]
}
