# Plans the staging root with its terraform.tfvars and mocked providers (no Azure sign-in),
# so the values pass every variable check and the names follow the naming rule.
#   cd infra/envs/staging && terraform init -backend=false && terraform test

mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000001"
    }
  }
}
mock_provider "random" {}

run "staging_plan" {
  command = plan

  assert {
    condition     = azurerm_resource_group.main.name == "rg-office-space-mng-sea-stg"
    error_message = "Resource group name does not follow <type>-office-space-mng-<region>-<env>."
  }

  assert {
    condition     = output.database_name == "office_space_mng"
    error_message = "Unexpected application database name."
  }

  assert {
    condition     = random_password.database_admin.special == false && random_password.database_admin.length >= 32
    error_message = "The admin password must be long and URL-safe."
  }
}
