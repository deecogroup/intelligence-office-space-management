# Backend settings for production. Must match the names used by infra/bootstrap/bootstrap-state.sh
# when it is run against the production subscription.
resource_group_name  = "rg-office-space-mng-tfstate-sea-prd"
storage_account_name = "stofficespacemngtfseaprd"
container_name       = "tfstate"
key                  = "production.tfstate"
use_azuread_auth     = true
