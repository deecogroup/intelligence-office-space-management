variable "name_suffix" {
  description = "Shared name part, e.g. office-space-mng-sea-stg."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the environment."
  type        = string
}

variable "infrastructure_subnet_id" {
  description = "App subnet, delegated to Microsoft.App/environments."
  type        = string
}

variable "log_analytics_workspace_id" {
  description = "Workspace that receives the console and system logs of the container apps."
  type        = string
}

variable "zone_redundancy_enabled" {
  description = "Spread replicas over availability zones (production). Can only be set at creation."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
}
