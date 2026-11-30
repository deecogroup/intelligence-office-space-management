# Plans the staging root with its terraform.tfvars and mocked providers (no Azure sign-in),
# so the values pass every variable check and the names follow the naming rule.
#   cd infra/envs/staging && terraform init -backend=false && terraform test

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

run "staging_plan" {
  command = plan

  assert {
    condition     = azurerm_resource_group.main.name == "rg-office-space-mng-myw-stg"
    error_message = "Resource group name does not follow <type>-office-space-mng-<region>-<env>."
  }

  assert {
    condition     = output.database_name == "office_space_mng"
    error_message = "Unexpected application database name."
  }

  assert {
    condition     = module.keyvault.name == "kv-ofcspcmng-myw-stg"
    error_message = "Key Vault name does not follow kv-ofcspcmng-<region>-<env>."
  }

  assert {
    condition     = azurerm_key_vault_secret.database_admin_password.name == "database-admin-password"
    error_message = "The database administrator password must be stored in Key Vault."
  }

  assert {
    condition     = var.log_daily_quota_gb > 0 && var.budget_amount > 0 && var.app_zone_redundancy_enabled == false
    error_message = "Staging must cap log ingestion, have a budget and skip zone redundancy (cost)."
  }

  assert {
    condition     = local.backup_storage_name == "stofficespacemngbkmywstg" && length(local.backup_storage_name) <= 24
    error_message = "Backup storage name does not follow the naming rule or is too long."
  }

  assert {
    condition     = random_password.database_admin.special == false && random_password.database_admin.length >= 32
    error_message = "The admin password must be long and URL-safe."
  }

  assert {
    condition     = length(azurerm_container_app.api.name) <= 32 && length(azurerm_container_app.worker.name) <= 32
    error_message = "Container app names are limited to 32 characters."
  }

  assert {
    condition     = azurerm_container_app.api.template[0].min_replicas == 0
    error_message = "The staging API must scale to zero (spec #19 criterion 12)."
  }

  assert {
    condition     = azurerm_container_app.api.ingress[0].allow_insecure_connections == false && azurerm_container_app.api.ingress[0].target_port == 8000
    error_message = "The API must be HTTPS only and reach the app on port 8000."
  }

  assert {
    condition     = length(azurerm_container_app.worker.ingress) == 0 && azurerm_container_app.worker.template[0].container[0].command == tolist(["deeco-worker"])
    error_message = "The worker must have no ingress and run deeco-worker."
  }

  assert {
    condition     = alltrue([for s in azurerm_container_app.api.secret : s.key_vault_secret_id != null && s.value == null])
    error_message = "Container app secrets must be Key Vault references, never values in Terraform."
  }

  assert {
    condition     = azurerm_container_app_job.migrate.template[0].container[0].command == tolist(["alembic", "upgrade", "head"]) && length(azurerm_container_app_job.migrate.name) <= 32
    error_message = "The migration job must run alembic upgrade head and have a name of at most 32 characters."
  }

  assert {
    condition     = contains([for e in azurerm_container_app.api.template[0].container[0].env : e.name], "AUTH_STAFF_TENANT_ID") && contains([for e in azurerm_container_app.api.template[0].container[0].env : e.name], "AUTH_SESSION_KEY")
    error_message = "With a staff tenant set, the API must get the staff tenant and the session key."
  }

  assert {
    condition     = !contains([for e in azurerm_container_app.api.template[0].container[0].env : e.name], "AUTH_GOOGLE_CLIENT_SECRET") && !contains([for s in azurerm_container_app.api.secret : s.name], "auth-google")
    error_message = "Without a Google client id, the API must not reference the auth-google secret (it may not exist yet)."
  }

  assert {
    condition     = !contains([for e in azurerm_container_app.worker.template[0].container[0].env : e.name], "AUTH_SESSION_KEY")
    error_message = "Only the API gets the sign-in settings."
  }
}

run "staging_plan_with_google_sign_in" {
  command = plan

  variables {
    auth_google_client_id = "client-123.apps.googleusercontent.com"
  }

  assert {
    condition     = contains([for e in azurerm_container_app.api.template[0].container[0].env : e.name], "AUTH_GOOGLE_CLIENT_ID") && contains([for s in azurerm_container_app.api.secret : s.name], "auth-google")
    error_message = "With a Google client id, the API gets the client id and the auth-google secret."
  }

  assert {
    condition     = alltrue([for e in azurerm_container_app.api.template[0].container[0].env : e.name != "AUTH_GOOGLE_CLIENT_SECRET" || e.secret_name == "auth-google"])
    error_message = "The Google client secret must come from Key Vault, never a value."
  }
}
