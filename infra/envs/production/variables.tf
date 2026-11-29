# Inputs for an environment root. Values are in terraform.tfvars (no secrets there).

variable "subscription_id" {
  description = "Azure subscription that holds this environment."
  type        = string

  validation {
    condition = (
      can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.subscription_id))
      && var.subscription_id != "00000000-0000-0000-0000-000000000000"
    )
    error_message = "subscription_id must be a real subscription GUID (production is not named yet)."
  }
}

variable "environment" {
  description = "Short environment name, used in resource names and the environment tag."
  type        = string

  validation {
    condition     = contains(["stg", "prd"], var.environment)
    error_message = "environment must be \"stg\" or \"prd\"."
  }
}

variable "location" {
  description = "Azure region. Southeast Asia (Singapore); its short code goes into every resource name."
  type        = string
  default     = "southeastasia"

  validation {
    condition     = contains(["southeastasia", "malaysiawest"], var.location)
    error_message = "location must be southeastasia or malaysiawest (add its short code to local.region_codes first)."
  }
}

variable "owner" {
  description = "Owner tag on every resource."
  type        = string
}
