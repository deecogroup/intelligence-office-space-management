# Plans the observability module with a mocked provider (no Azure sign-in) and checks the
# alert rules and the budget thresholds.
#   cd infra/modules/observability && terraform init && terraform test

mock_provider "azurerm" {}

variables {
  name_suffix             = "office-space-mng-sea-stg"
  location                = "southeastasia"
  resource_group_name     = "rg-office-space-mng-sea-stg"
  resource_group_id       = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-office-space-mng-sea-stg"
  postgres_server_id      = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.DBforPostgreSQL/flexibleServers/psql"
  action_group_short_name = "osm-stg"
  alert_emails            = ["alerts@example.com"]
  budget_amount           = 60
  tags                    = { product = "office-space-mng" }
}

run "alerts_and_budget" {
  command = plan

  assert {
    condition     = azurerm_application_insights.main.application_type == "web"
    error_message = "Application Insights must be a web application linked to the workspace."
  }

  assert {
    condition     = azurerm_monitor_metric_alert.database_cpu.criteria[0].metric_name == "cpu_percent"
    error_message = "Database CPU alert must watch cpu_percent."
  }

  assert {
    condition     = azurerm_monitor_metric_alert.database_storage.criteria[0].metric_name == "storage_percent"
    error_message = "Database storage alert must watch storage_percent."
  }

  assert {
    condition     = strcontains(azurerm_monitor_scheduled_query_rules_alert_v2.api_5xx_rate.criteria[0].query, ">= 500")
    error_message = "The API alert must count 5xx responses."
  }

  assert {
    condition     = toset([for n in azurerm_consumption_budget_resource_group.main.notification : n.threshold]) == toset([50, 80, 100])
    error_message = "The budget must notify at 50, 80 and 100 percent."
  }

  assert {
    condition     = length(azurerm_monitor_action_group.main.email_receiver) == 1
    error_message = "Every alert email must be an action group receiver."
  }
}

run "short_name_too_long" {
  command = plan

  variables {
    action_group_short_name = "office-space-stg"
  }

  expect_failures = [var.action_group_short_name]
}
