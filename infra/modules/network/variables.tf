variable "name_suffix" {
  description = "Shared name part, e.g. office-space-mng-sea-stg."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the network."
  type        = string
}

variable "address_space" {
  description = "VNet address space, e.g. 10.20.0.0/16. Must not overlap another environment."
  type        = string

  validation {
    condition     = can(cidrhost(var.address_space, 0))
    error_message = "address_space must be a CIDR block."
  }
}

variable "app_subnet_prefix" {
  description = "App subnet for the Container Apps environment; /26 or larger (spec #18)."
  type        = string

  validation {
    condition     = can(cidrhost(var.app_subnet_prefix, 0)) && tonumber(split("/", var.app_subnet_prefix)[1]) <= 26
    error_message = "app_subnet_prefix must be a CIDR block of /26 or larger."
  }
}

variable "database_subnet_prefix" {
  description = "Database subnet for PostgreSQL Flexible Server, e.g. a /26."
  type        = string

  validation {
    condition     = can(cidrhost(var.database_subnet_prefix, 0)) && tonumber(split("/", var.database_subnet_prefix)[1]) <= 28
    error_message = "database_subnet_prefix must be a CIDR block of /28 or larger."
  }
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
}
