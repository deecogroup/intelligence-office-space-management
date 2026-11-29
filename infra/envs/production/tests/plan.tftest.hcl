# Plans the production root with mocked providers (no Azure sign-in).
#   cd infra/envs/production && terraform init -backend=false && terraform test

mock_provider "azurerm" {
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000001"
      object_id = "00000000-0000-0000-0000-000000000002"
    }
  }
}
mock_provider "random" {}
mock_provider "time" {}

# Until the production subscription is named, terraform.tfvars holds a placeholder that
# must be refused.
run "placeholder_subscription_refused" {
  command = plan

  expect_failures = [var.subscription_id]
}

run "production_plan" {
  command = plan

  variables {
    subscription_id = "11111111-2222-3333-4444-555555555555"
  }

  assert {
    condition     = azurerm_resource_group.main.name == "rg-office-space-mng-myw-prd"
    error_message = "Resource group name does not follow <type>-office-space-mng-<region>-<env>."
  }
}
