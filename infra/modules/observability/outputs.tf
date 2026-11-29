output "log_analytics_workspace_id" {
  description = "Workspace for the Container Apps environment and diagnostic settings."
  value       = azurerm_log_analytics_workspace.main.id
}

output "application_insights_connection_string" {
  description = "Connection string the API sends telemetry with; kept out of plan output."
  value       = azurerm_application_insights.main.connection_string
  sensitive   = true
}

output "action_group_id" {
  description = "Action group for alerts added later (e.g. container restarts in #19)."
  value       = azurerm_monitor_action_group.main.id
}
