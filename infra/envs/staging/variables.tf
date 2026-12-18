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
  description = "Azure region (staging uses malaysiawest, see terraform.tfvars); its short code goes into every resource name."
  type        = string
  default     = "malaysiawest"

  validation {
    condition     = contains(["southeastasia", "malaysiawest"], var.location)
    error_message = "location must be southeastasia or malaysiawest (add its short code to local.region_codes first)."
  }
}

variable "owner" {
  description = "Owner tag on every resource."
  type        = string
}

variable "address_space" {
  description = "VNet address space. Staging and production must not overlap (see infra/README.md)."
  type        = string
}

variable "app_subnet_prefix" {
  description = "App subnet for the Container Apps environment."
  type        = string
}

variable "database_subnet_prefix" {
  description = "Database subnet for PostgreSQL Flexible Server."
  type        = string
}

variable "database" {
  description = "PostgreSQL settings that differ between staging and production."
  type = object({
    sku_name                     = string
    storage_mb                   = number
    zone                         = optional(string)
    high_availability_enabled    = bool
    geo_redundant_backup_enabled = bool
  })
}

variable "database_name" {
  description = "Application database."
  type        = string
  default     = "office_space_mng"
}

variable "registry_sku" {
  description = "Container Registry tier: Basic for staging, Standard for production."
  type        = string
}

variable "terraform_runner_ip_ranges" {
  description = <<-EOT
    Public addresses of whoever runs Terraform, as CIDR (e.g. 203.0.113.7/32), let through the
    Key Vault and backup storage firewalls: Terraform reads and writes a secret and may read
    storage settings. Pass it at plan time instead of committing it:
    TF_VAR_terraform_runner_ip_ranges='["203.0.113.7/32"]'.
  EOT
  type        = list(string)
  default     = []
}

variable "log_retention_days" {
  description = "Days Log Analytics keeps logs."
  type        = number
}

variable "log_daily_quota_gb" {
  description = "Daily Log Analytics ingestion cap in GB; -1 for no cap."
  type        = number
}

variable "alert_emails" {
  description = "Email addresses for alerts and budget notices (spec #18 open item 5)."
  type        = list(string)
  default     = []
}

variable "alert_phones" {
  description = "Phones for alert SMS, e.g. the on-call phone (spec #18 open item 5)."
  type = list(object({
    country_code = string
    phone_number = string
  }))
  default = []
}

variable "budget_amount" {
  description = "Monthly budget for the environment in the billing currency (spec #18 open item 6)."
  type        = number
}

variable "app_zone_redundancy_enabled" {
  description = "Spread container app replicas over availability zones. Only at creation."
  type        = bool
}

variable "api_min_replicas" {
  description = "Replicas of the API container app kept running: 0 scales to zero when idle (cold start about 30 s), 1 keeps one warm."
  type        = number

  validation {
    condition     = var.api_min_replicas >= 0 && var.api_min_replicas <= var.api_max_replicas
    error_message = "api_min_replicas must be between 0 and api_max_replicas."
  }
}

variable "api_max_replicas" {
  description = "Most replicas of the API container app (it scales to zero when idle)."
  type        = number

  validation {
    condition     = var.api_max_replicas >= 1 && var.api_max_replicas <= 10
    error_message = "api_max_replicas must be between 1 and 10."
  }
}

variable "worker_min_replicas" {
  description = "Replicas of the worker container app: 1 keeps it running, 0 turns it off (no ingress wakes it)."
  type        = number

  validation {
    condition     = contains([0, 1], var.worker_min_replicas)
    error_message = "worker_min_replicas must be 0 (off) or 1 (on); the worker runs as a single replica."
  }
}

variable "gmail_mailbox" {
  description = <<-EOT
    The parking mailbox the worker polls (docs/gmail-setup.md); null turns polling off. While it
    is a person's own test mailbox, pass it at plan time instead of committing it:
    TF_VAR_gmail_mailbox='someone@example.com'. The mailbox also needs a channel account in the
    database (infra/README.md, "Application secrets").
  EOT
  type        = string
  default     = null
}

variable "channel_poll_start_at" {
  description = <<-EOT
    Mail received before this time is never read, ISO 8601 with a time zone, e.g.
    2026-11-30T00:00:00+07:00. null: from when the worker first polls.
  EOT
  type        = string
  default     = null
}

variable "mock_llm" {
  description = "Rule-based answers instead of Claude, so no email text goes to the AI."
  type        = bool
  default     = false
}

variable "api_custom_domain" {
  description = <<-EOT
    Custom hostname of the API container app (staff app and API), e.g. bebee-staging.deeco.ai;
    null keeps the default Azure name. Set it only after the CNAME and asuid TXT records exist
    (infra/README.md, "Custom domain"), or Azure rejects the domain.
  EOT
  type        = string
  default     = null

  validation {
    condition     = var.api_custom_domain == null || can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?[.])+[a-z]{2,}$", var.api_custom_domain))
    error_message = "api_custom_domain must be a lowercase hostname without scheme or path, e.g. bebee-staging.deeco.ai."
  }
}

variable "api_allowed_ip_ranges" {
  description = "Addresses (CIDR) that may reach the staging API and staff app. Empty: open to the internet. Seeds the list on the first apply only; later changes are made in the portal."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for r in var.api_allowed_ip_ranges : can(cidrhost(r, 0))])
    error_message = "api_allowed_ip_ranges must be CIDR ranges, for example 203.0.113.7/32."
  }
}

variable "staging_test_user" {
  description = "Requests without a session act as a fixed staging tester (testing before sign-in). Needs api_allowed_ip_ranges."
  type        = bool
  default     = false

  validation {
    condition     = !var.staging_test_user || length(var.api_allowed_ip_ranges) > 0
    error_message = "staging_test_user needs api_allowed_ip_ranges, so staging is not open to the internet without sign-in."
  }
}

variable "auth_staff_tenant_id" {
  description = "Tenant whose staff users may sign in (until #20). Null keeps sign-in off. Needs the Key Vault secret auth-session-key."
  type        = string
  default     = null

  validation {
    condition     = var.auth_staff_tenant_id == null || can(regex("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", var.auth_staff_tenant_id))
    error_message = "auth_staff_tenant_id must be a lower-case UUID."
  }
}

variable "auth_google_client_id" {
  description = "Google OAuth client id (web application) for staff sign-in. Null keeps Google sign-in off. Needs the Key Vault secret auth-google (the client secret)."
  type        = string
  default     = null
}

variable "llm_model_detect_rooms" {
  description = "Claude model that finds the rooms on a floor plan (DC-76, LLM_MODEL_DETECT_ROOMS); null keeps the app default, claude-opus-5-5."
  type        = string
  default     = null
}

variable "llm_model_analyze_request" {
  description = "Claude model that reads a customer's email: type, vehicles, dates (DC-41, LLM_MODEL_ANALYZE_REQUEST); null keeps the app default, LLM_MODEL (claude-haiku-5-5)."
  type        = string
  default     = null
}

variable "llm_model_draft_reply" {
  description = "Claude model that writes the reply to a customer (DC-41, LLM_MODEL_DRAFT_REPLY); null keeps the app default, LLM_MODEL (claude-haiku-5-5)."
  type        = string
  default     = null
}

variable "llm_timeout_seconds" {
  description = "Seconds one Claude call for a request may take (DC-41, LLM_TIMEOUT_SECONDS); null keeps the app default, 30. Opus needs more than Haiku."
  type        = number
  default     = null

  validation {
    condition     = var.llm_timeout_seconds == null || (var.llm_timeout_seconds >= 10 && var.llm_timeout_seconds <= 300)
    error_message = "llm_timeout_seconds must be between 10 and 300."
  }
}

variable "offices_m2_per_seat" {
  description = "Floor area per seat, to suggest a room's max seats from its area (DC-76, OFFICES_M2_PER_SEAT); null keeps the app default, 2. Staff always confirm the number."
  type        = number
  default     = null

  validation {
    condition     = var.offices_m2_per_seat == null || (coalesce(var.offices_m2_per_seat, 1) > 0 && coalesce(var.offices_m2_per_seat, 1) <= 100)
    error_message = "offices_m2_per_seat must be more than 0 and at most 100."
  }
}
