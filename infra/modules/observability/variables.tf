variable "name_suffix" {
  description = "Shared name part, e.g. office-space-mng-sea-stg."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the monitoring resources."
  type        = string
}

variable "resource_group_id" {
  description = "Resource group the budget watches (the main group of the environment)."
  type        = string
}

variable "postgres_server_id" {
  description = "PostgreSQL server watched by the CPU and storage alerts."
  type        = string
}

variable "log_retention_days" {
  description = "Days Log Analytics keeps logs (30 to 730)."
  type        = number
  default     = 30

  validation {
    condition     = var.log_retention_days >= 30 && var.log_retention_days <= 730
    error_message = "log_retention_days must be between 30 and 730."
  }
}

variable "log_daily_quota_gb" {
  description = "Daily ingestion cap in GB to keep cost bounded; -1 for no cap."
  type        = number
  default     = -1
}

variable "action_group_short_name" {
  description = "Short name shown in alert SMS and email, at most 12 characters."
  type        = string

  validation {
    condition     = length(var.action_group_short_name) >= 1 && length(var.action_group_short_name) <= 12
    error_message = "action_group_short_name must be 1 to 12 characters."
  }
}

variable "alert_emails" {
  description = "Email addresses that receive alerts and budget notices (spec #18 open item 5)."
  type        = list(string)
  default     = []
}

variable "alert_phones" {
  description = "Phones that receive alerts by SMS, e.g. the on-call phone (spec #18 open item 5)."
  type = list(object({
    country_code = string
    phone_number = string
  }))
  default = []
}

variable "budget_amount" {
  description = "Monthly budget for the environment, in the billing currency of the subscription."
  type        = number

  validation {
    condition     = var.budget_amount > 0
    error_message = "budget_amount must be greater than zero."
  }
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
}
