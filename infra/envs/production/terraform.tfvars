# Production values. No secrets here: secrets live in Key Vault.
# The production subscription is not named yet (spec #18, open item 2). Until it is, plan
# and apply for production stop at the subscription_id validation in variables.tf.
subscription_id = "00000000-0000-0000-0000-000000000000"
environment     = "prd"
location        = "southeastasia"
owner           = "di.truong"

# Address plan (infra/README.md). Subnets cannot be resized after first apply.
address_space          = "10.30.0.0/16"
app_subnet_prefix      = "10.30.0.0/23"
database_subnet_prefix = "10.30.2.0/26"

# General Purpose with zone-redundant high availability (spec #18 section 4.3).
# Geo-redundant backup to the paired region (East Asia) is decided with #21 and can only be
# set when the server is created.
database = {
  sku_name                     = "GP_Standard_D2ds_v5"
  storage_mb                   = 65536
  zone                         = "1"
  high_availability_enabled    = true
  geo_redundant_backup_enabled = false
}

# Standard registry (spec #18 section 4.3).
registry_sku = "Standard"
