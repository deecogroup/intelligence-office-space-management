variable "name_suffix" {
  description = "Shared name part, e.g. office-space-mng-sea-stg."
  type        = string
}

variable "location" {
  description = "Azure region."
  type        = string
}

variable "resource_group_name" {
  description = "Resource group that holds the identity."
  type        = string
}

variable "registry_id" {
  description = "Container Registry the app pulls its image from."
  type        = string
}

variable "key_vault_id" {
  description = "Key Vault the app reads its secrets from."
  type        = string
}

variable "tags" {
  description = "Tags for every resource."
  type        = map(string)
}
