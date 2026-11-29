# Plans the app-environment module with a mocked provider (no Azure sign-in).
#   cd infra/modules/app-environment && terraform init && terraform test

mock_provider "azurerm" {}

variables {
  name_suffix                = "office-space-mng-sea-stg"
  location                   = "southeastasia"
  resource_group_name        = "rg-office-space-mng-sea-stg"
  infrastructure_subnet_id   = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Network/virtualNetworks/vnet/subnets/snet-app"
  log_analytics_workspace_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.OperationalInsights/workspaces/log"
  tags                       = { product = "office-space-mng" }
}

run "environment_settings" {
  command = plan

  assert {
    condition     = azurerm_container_app_environment.main.name == "cae-office-space-mng-sea-stg"
    error_message = "Environment name does not follow the naming rule."
  }

  assert {
    condition     = azurerm_container_app_environment.main.infrastructure_subnet_id == var.infrastructure_subnet_id
    error_message = "The environment must run in the app subnet."
  }

  assert {
    condition     = azurerm_container_app_environment.main.logs_destination == "log-analytics"
    error_message = "Container logs must go to Log Analytics."
  }

  assert {
    condition     = one([for p in azurerm_container_app_environment.main.workload_profile : p.workload_profile_type]) == "Consumption"
    error_message = "The environment must use the Consumption workload profile."
  }
}
