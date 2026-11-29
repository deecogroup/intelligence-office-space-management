# Container Apps environment in the app subnet, logging to Log Analytics. Only the environment:
# the API and worker container apps are deployed by #19.
#
# A subnet delegated to Microsoft.App/environments needs a workload-profiles environment; the
# built-in Consumption profile keeps it pay-per-use (scale to zero in staging). Ingress stays
# public so staff reach the app over HTTPS (built in, no load balancer).

resource "azurerm_container_app_environment" "main" {
  name                = "cae-${var.name_suffix}"
  location            = var.location
  resource_group_name = var.resource_group_name

  infrastructure_subnet_id           = var.infrastructure_subnet_id
  infrastructure_resource_group_name = "rg-${var.name_suffix}-cae-infra"
  internal_load_balancer_enabled     = false
  zone_redundancy_enabled            = var.zone_redundancy_enabled

  logs_destination           = "log-analytics"
  log_analytics_workspace_id = var.log_analytics_workspace_id

  workload_profile {
    name                  = "Consumption"
    workload_profile_type = "Consumption"
  }

  tags = var.tags

  lifecycle {
    # Azure manages the workload profiles it adds; only the Consumption profile is declared.
    ignore_changes = [workload_profile]
  }
}
