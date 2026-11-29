# Observability: Log Analytics workspace (logs of every service), workspace-based Application
# Insights (API requests and errors), one action group that receives every alert, alert rules
# and a monthly budget on the environment resource group.
#
# Alerts here: database CPU, database storage, API 5xx rate. The container restart alert needs
# the container apps, which #19 creates, so it is added there.

resource "azurerm_log_analytics_workspace" "main" {
  name                = "log-${var.name_suffix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  sku                 = "PerGB2018"
  retention_in_days   = var.log_retention_days
  daily_quota_gb      = var.log_daily_quota_gb
  tags                = var.tags
}

resource "azurerm_application_insights" "main" {
  name                = "appi-${var.name_suffix}"
  location            = var.location
  resource_group_name = var.resource_group_name
  workspace_id        = azurerm_log_analytics_workspace.main.id
  application_type    = "web"
  tags                = var.tags
}

resource "azurerm_monitor_action_group" "main" {
  name                = "ag-${var.name_suffix}"
  resource_group_name = var.resource_group_name
  # Shown in SMS and email; at most 12 characters.
  short_name = var.action_group_short_name
  tags       = var.tags

  dynamic "email_receiver" {
    for_each = var.alert_emails

    content {
      name                    = "email-${email_receiver.key}"
      email_address           = email_receiver.value
      use_common_alert_schema = true
    }
  }

  dynamic "sms_receiver" {
    for_each = var.alert_phones

    content {
      name         = "sms-${sms_receiver.key}"
      country_code = sms_receiver.value.country_code
      phone_number = sms_receiver.value.phone_number
    }
  }
}

resource "azurerm_monitor_metric_alert" "database_cpu" {
  name                = "alert-db-cpu-${var.name_suffix}"
  resource_group_name = var.resource_group_name
  scopes              = [var.postgres_server_id]
  description         = "Database CPU above 80 percent for 15 minutes."
  severity            = 2
  frequency           = "PT5M"
  window_size         = "PT15M"
  tags                = var.tags

  criteria {
    metric_namespace = "Microsoft.DBforPostgreSQL/flexibleServers"
    metric_name      = "cpu_percent"
    aggregation      = "Average"
    operator         = "GreaterThan"
    threshold        = 80
  }

  action {
    action_group_id = azurerm_monitor_action_group.main.id
  }
}

resource "azurerm_monitor_metric_alert" "database_storage" {
  name                = "alert-db-storage-${var.name_suffix}"
  resource_group_name = var.resource_group_name
  scopes              = [var.postgres_server_id]
  description         = "Database storage above 80 percent (it grows automatically; check the cost)."
  severity            = 1
  frequency           = "PT15M"
  window_size         = "PT1H"
  tags                = var.tags

  criteria {
    metric_namespace = "Microsoft.DBforPostgreSQL/flexibleServers"
    metric_name      = "storage_percent"
    aggregation      = "Maximum"
    operator         = "GreaterThan"
    threshold        = 80
  }

  action {
    action_group_id = azurerm_monitor_action_group.main.id
  }
}

resource "azurerm_monitor_scheduled_query_rules_alert_v2" "api_5xx_rate" {
  name                 = "alert-api-5xx-${var.name_suffix}"
  location             = var.location
  resource_group_name  = var.resource_group_name
  scopes               = [azurerm_application_insights.main.id]
  description          = "More than 5 percent of API requests failed with a 5xx status in 15 minutes (at least 20 requests)."
  severity             = 1
  evaluation_frequency = "PT5M"
  window_duration      = "PT15M"
  tags                 = var.tags

  criteria {
    query                   = <<-KQL
      requests
      | summarize total = count(), failed = countif(toint(resultCode) >= 500)
      | where total >= 20
      | extend failed_percent = 100.0 * failed / total
    KQL
    metric_measure_column   = "failed_percent"
    time_aggregation_method = "Maximum"
    operator                = "GreaterThan"
    threshold               = 5

    failing_periods {
      minimum_failing_periods_to_trigger_alert = 1
      number_of_evaluation_periods             = 1
    }
  }

  action {
    action_groups = [azurerm_monitor_action_group.main.id]
  }
}

# Monthly budget on the environment resource group: notifies at 50, 80 and 100 percent of
# actual cost (80 percent matches the runbook row "Cost"). Subscription owners are always
# notified, so the budget works before alert_emails is filled in.
resource "azurerm_consumption_budget_resource_group" "main" {
  name              = "budget-${var.name_suffix}"
  resource_group_id = var.resource_group_id
  amount            = var.budget_amount
  time_grain        = "Monthly"

  time_period {
    # Budgets start on the first day of a month; taken from the first plan, then left alone.
    start_date = formatdate("YYYY-MM-01'T'00:00:00Z", plantimestamp())
  }

  dynamic "notification" {
    for_each = toset([50, 80, 100])

    content {
      enabled        = true
      threshold      = notification.value
      operator       = "GreaterThanOrEqualTo"
      threshold_type = "Actual"
      contact_groups = [azurerm_monitor_action_group.main.id]
      contact_emails = var.alert_emails
      contact_roles  = ["Owner"]
    }
  }

  lifecycle {
    ignore_changes = [time_period]
  }
}
