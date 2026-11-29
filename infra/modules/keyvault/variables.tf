variable "name" {
  description = "Vault name, at most 24 characters, e.g. kv-ofcspcmng-sea-stg."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,22}[a-z0-9]$", var.name))
    error_message = "name must be 3 to 24 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the vault."
  type        = string
}

variable "allowed_subnet_ids" {
  description = "Subnets allowed through the vault firewall (they need the Microsoft.KeyVault service endpoint)."
  type        = list(string)
  default     = []
}

variable "allowed_ip_ranges" {
  description = "Public addresses allowed through the vault firewall, e.g. the address of whoever runs Terraform."
  type        = list(string)
  default     = []
}

variable "diagnostics_enabled" {
  description = "Send audit logs and metrics to Log Analytics (set with log_analytics_workspace_id)."
  type        = bool
  default     = false
}

variable "log_analytics_workspace_id" {
  description = "Log Analytics workspace for the audit logs; required when diagnostics_enabled is true."
  type        = string
  default     = null
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
}
