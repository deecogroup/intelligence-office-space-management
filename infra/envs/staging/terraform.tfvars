# Staging values. No secrets here: secrets live in Key Vault.
subscription_id = "7fd5d808-1c1d-4f07-9ad1-ab368158a5bd"
environment     = "stg"
location        = "southeastasia"
owner           = "di.truong"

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
