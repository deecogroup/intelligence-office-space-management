# Backend settings for staging. Must match the names used by infra/bootstrap/bootstrap-state.sh.
resource_group_name  = "rg-office-space-mng-tfstate-sea-stg"
storage_account_name = "stofficespacemngtfseastg"
container_name       = "tfstate"
key                  = "staging.tfstate"
use_azuread_auth     = true
