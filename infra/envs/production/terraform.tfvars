# Production values. No secrets here: secrets live in Key Vault.
# The production subscription is not named yet (spec #18, open item 2). Until it is, plan
# and apply for production stop at the subscription_id validation in variables.tf.
subscription_id = "00000000-0000-0000-0000-000000000000"
environment     = "prd"
# Malaysia West, same as staging (README "Region").
location = "malaysiawest"
owner    = "di.truong"

# Address plan (infra/README.md). Subnets cannot be resized after first apply.
address_space          = "10.30.0.0/16"
app_subnet_prefix      = "10.30.0.0/23"
database_subnet_prefix = "10.30.2.0/26"

# General Purpose with zone-redundant high availability (spec #18 section 4.3).
# Malaysia West offers no geo-redundant database backup; the off-region copy is the nightly
# dump (#21).
database = {
  sku_name                     = "GP_Standard_D2ds_v5"
  storage_mb                   = 65536
  zone                         = "1"
  high_availability_enabled    = true
  geo_redundant_backup_enabled = false
}

# Standard registry (spec #18 section 4.3).
registry_sku = "Standard"

# Monitoring and cost (spec #18 section 4.3). The budget follows the architecture estimate for
# production ($115-170 a month) with headroom; set it after the pricing-calculator step
# (spec #18 open item 6).
log_retention_days = 90
log_daily_quota_gb = -1
budget_amount      = 200

# Alert recipients (spec #18 open item 5). Until set, budget notices go to subscription owners.
alert_emails = []
alert_phones = []

# Replicas spread over availability zones; can only be set when the environment is created.
app_zone_redundancy_enabled = true
