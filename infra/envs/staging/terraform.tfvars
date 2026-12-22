# Staging values. No secrets here: secrets live in Key Vault.
subscription_id = "7fd5d808-1c1d-4f07-9ad1-ab368158a5bd"
environment     = "stg"
# Malaysia West: this subscription cannot create PostgreSQL Flexible Server in Southeast Asia
# (SkuNotAvailable for B1ms on 29 Nov 2026, any zone; a test server in Malaysia West worked).
location = "malaysiawest"
owner    = "di.truong"

# Address plan (infra/README.md). Subnets cannot be resized after first apply.
address_space          = "10.20.0.0/16"
app_subnet_prefix      = "10.20.0.0/23"
database_subnet_prefix = "10.20.2.0/26"

# Burstable B1ms, single zone, no high availability (spec #18 section 4.3).
database = {
  sku_name                     = "B_Standard_B1ms"
  storage_mb                   = 32768
  high_availability_enabled    = false
  geo_redundant_backup_enabled = false
}

# Basic registry (spec #18 section 4.3).
registry_sku = "Basic"

# Monitoring and cost (spec #18 section 4.3). The budget follows the architecture estimate for
# staging ($30-50 a month) with headroom; set the final amount (spec #18 open item 6).
log_retention_days = 30
log_daily_quota_gb = 1
budget_amount      = 60

# Alert recipients (spec #18 open item 5). Until set, budget notices go to subscription owners.
alert_emails = []
alert_phones = []

# Scale to zero; no zone redundancy (spec #18 section 4.3).
app_zone_redundancy_enabled = false

# Container apps (#19). One API replica stays running: scaling to zero (0, spec #19 criterion
# 12) made the first page after a quiet spell wait about 30 seconds. The worker polls the test
# mailbox and sends reminders, so it stays on (0 turns it off and saves its share of the cost).
api_min_replicas    = 1
api_max_replicas    = 2
worker_min_replicas = 1

# Custom hostname of the API (#69). The CNAME and asuid TXT records are in Cloudflare (deeco.ai
# name servers); the certificate is bound once with az (infra/README.md, "Custom domain").
api_custom_domain = "bebee-staging.deeco.ai"

# Staff sign-in (#19), API only. The staff tenant is BeBee's seed tenant until #20 brings
# tenant context (needs the Key Vault secret auth-session-key). Set the Google OAuth client id
# once the client exists (needs the Key Vault secret auth-google, the client secret).
auth_staff_tenant_id  = "b7ac05db-664e-5fad-af7b-6e3812e93557" # gitleaks:allow (public seed tenant id, not a secret)
auth_google_client_id = null

# Testing before sign-in works (#19): only listed addresses reach staging, and requests without
# a session act as a fixed staging tester. This list only seeds the first rule: add and remove
# testers in the portal (API container app > Ingress > IP Security Restrictions, /32 each);
# Terraform ignores later changes there. Turn the tester off once Google sign-in works.
api_allowed_ip_ranges = [
  "42.116.76.180/32",
]
staging_test_user = true

# Office spaces (DC-76). Uncomment to change the app defaults without a new image, then apply.
# m² per seat for suggesting a room's max seats from its area (app default 2, BeBee's figure).
# Staff always confirm the number.
# offices_m2_per_seat = 2
# The Claude model that reads floor plans (app default claude-opus-5-5).
# llm_model_detect_rooms = "claude-opus-5-5"

# Requests (DC-41): Sonnet reads the customer's email and writes the reply (app default
# claude-haiku-5-5). Slower and dearer per email than Haiku; remove to go back.
llm_model_analyze_request = "claude-sonnet-5-5"
llm_model_draft_reply     = "claude-sonnet-5-5"
# Seconds per Claude call (app default 30): Sonnet writes more slowly than Haiku.
llm_timeout_seconds = 90
