variable "name" {
  description = "Storage account name, 3 to 24 lowercase letters and digits, e.g. stofficespacemngbkseastg."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9]{3,24}$", var.name))
    error_message = "name must be 3 to 24 lowercase letters and digits."
  }
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the storage account."
  type        = string
}

variable "replication_type" {
  description = "Storage redundancy: ZRS keeps three copies in different availability zones."
  type        = string
  default     = "ZRS"

  validation {
    condition     = contains(["LRS", "ZRS", "GRS", "GZRS"], var.replication_type)
    error_message = "replication_type must be LRS, ZRS, GRS or GZRS."
  }
}

variable "retention_days" {
  description = "Days a dump is kept before the lifecycle rule deletes it."
  type        = number
  default     = 35
}

variable "allowed_subnet_ids" {
  description = "Subnets allowed through the storage firewall (they need the Microsoft.Storage service endpoint)."
  type        = list(string)
  default     = []
}

variable "allowed_ip_ranges" {
  description = "Public addresses allowed through the storage firewall, e.g. whoever runs Terraform. Storage takes plain addresses or ranges, not /32."
  type        = list(string)
  default     = []
}

variable "log_analytics_workspace_id" {
  description = "Workspace that receives the blob read, write and delete logs."
  type        = string
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
}
