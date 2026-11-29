variable "name_suffix" {
  description = "Shared name part, e.g. office-space-mng-sea-stg."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the database."
  type        = string
}

variable "vnet_id" {
  description = "VNet the private DNS zone is linked to."
  type        = string
}

variable "delegated_subnet_id" {
  description = "Subnet delegated to Microsoft.DBforPostgreSQL/flexibleServers."
  type        = string
}

variable "postgres_version" {
  description = "PostgreSQL major version."
  type        = string
  default     = "16"
}

variable "sku_name" {
  description = "Server size, e.g. B_Standard_B1ms (staging) or GP_Standard_D2ds_v5 (production)."
  type        = string
}

variable "storage_mb" {
  description = "Storage size in MB; it grows automatically and cannot shrink."
  type        = number
  default     = 32768
}

variable "zone" {
  description = "Availability zone of the primary server, or null to let Azure choose."
  type        = string
  default     = null
}

variable "high_availability_enabled" {
  description = "Zone-redundant high availability (standby in another zone). Not available on Burstable."
  type        = bool
  default     = false
}

variable "backup_retention_days" {
  description = "Days of point-in-time restore."
  type        = number
  default     = 14
}

variable "geo_redundant_backup_enabled" {
  description = "Copy backups to the paired region. Can only be set when the server is created."
  type        = bool
  default     = false
}

variable "maintenance_window" {
  description = "Weekly maintenance in UTC (day_of_week 0 = Sunday). Default: Sunday 19:00 UTC = Monday 02:00 in Vietnam."
  type = object({
    day_of_week = number
    start_hour  = number
  })
  default = {
    day_of_week = 0
    start_hour  = 19
  }
}

variable "password_auth_enabled" {
  description = "Password sign-in. Turn off once the app and migrations sign in with Azure AD tokens."
  type        = bool
  default     = true
}

variable "administrator_login" {
  description = "Server administrator name."
  type        = string
  default     = "psqladmin"
}

variable "administrator_password" {
  description = "Server administrator password. Generated in the environment root and kept in Key Vault."
  type        = string
  sensitive   = true
}

variable "database_name" {
  description = "Application database."
  type        = string
}

variable "extensions" {
  description = "Extensions allow-listed in azure.extensions. BTREE_GIST is used by the parking migration."
  type        = list(string)
  default     = ["BTREE_GIST"]
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
}
