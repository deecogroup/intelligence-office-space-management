# Backend settings for production. Must match the names used by infra/bootstrap/bootstrap-state.sh
# when it is run against the production subscription with location malaysiawest.
resource_group_name  = "rg-office-space-mng-tfstate-myw-prd"
storage_account_name = "stofficespacemngtfmywprd"
container_name       = "tfstate"
key                  = "production.tfstate"
use_azuread_auth     = true
