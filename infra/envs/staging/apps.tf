# API and worker container apps (#19, spec decision 4): one image, two apps. The API serves the
# staff app at / and the API under /api/v1; the worker runs the same image with `deeco-worker`.
#
# Terraform creates the apps once; deploy-staging.yml owns the image and revision suffix after
# that (new revision per commit), so those are ignored here. The first image must exist before
# the apps are created: push it once as `deeco:initial` (infra/README.md, "Container apps").
#
# Secrets are Key Vault references read with the app identity; Terraform never sets their values.
# Set `database-url` in Key Vault before the first apply of this file, or the revision fails.

locals {
  # Container app names are limited to 32 characters.
  api_app_name    = "ca-api-${local.name_suffix}"
  worker_app_name = "ca-wrk-${local.name_suffix}"

  initial_image = "${module.registry.login_server}/deeco:initial"
  api_port      = 8000

  # Host staff use: the custom domain when set (#69), else the default Azure name. Built from the
  # app name, not the app's own output, to avoid a cycle.
  api_host = coalesce(var.api_custom_domain, "${local.api_app_name}.${module.app_environment.default_domain}")

  # Versionless secret ids, so a new secret version is picked up without a Terraform change.
  # Every secret here must exist in Key Vault before an apply, or the new revision fails to
  # start (infra/README.md, "Application secrets").
  key_vault_secret_ids = {
    for name in keys(local.secret_env_vars) : name => "${module.keyvault.vault_uri}secrets/${name}"
  }

  # Key Vault secret => environment variable, for both apps (backend/src/deeco/core/config.py).
  # The worker polls Gmail only when the three Gmail secrets and GMAIL_MAILBOX are all set
  # (docs/gmail-setup.md); the AI runs with the Anthropic key unless MOCK_LLM is on.
  secret_env_vars = {
    database-url        = "DATABASE_URL"
    gmail-client-id     = "GMAIL_CLIENT_ID"
    gmail-client-secret = "GMAIL_CLIENT_SECRET"
    gmail-refresh-token = "GMAIL_REFRESH_TOKEN"
    anthropic-api-key   = "ANTHROPIC_API_KEY"
  }

  # Settings shared by both apps (backend/src/deeco/core/config.py).
  base_env_vars = {
    APP_ENV         = "staging"
    AZURE_CLIENT_ID = module.identity.app_identity_client_id
    # Links in billing and request emails.
    APP_BASE_URL = "https://${local.api_host}"
    # Rule-based answers instead of Claude: no email text leaves the app.
    MOCK_LLM = var.mock_llm ? "1" : "0"
  }

  # Optional settings; unset ones are left out, so the app's own default applies.
  optional_env_vars = {
    GMAIL_MAILBOX         = var.gmail_mailbox
    CHANNEL_POLL_START_AT = var.channel_poll_start_at
    # Office spaces (DC-76): the model that reads floor plans, and the m² per seat used to
    # suggest max seats. Set in terraform.tfvars to change them without a new image.
    LLM_MODEL_DETECT_ROOMS = var.llm_model_detect_rooms
    OFFICES_M2_PER_SEAT    = var.offices_m2_per_seat == null ? null : tostring(var.offices_m2_per_seat)
    # Requests (DC-41): the models that read a customer's email and write the reply.
    LLM_MODEL_ANALYZE_REQUEST = var.llm_model_analyze_request
    LLM_MODEL_DRAFT_REPLY     = var.llm_model_draft_reply
    LLM_TIMEOUT_SECONDS       = var.llm_timeout_seconds == null ? null : tostring(var.llm_timeout_seconds)
  }

  app_env_vars = merge(
    local.base_env_vars,
    { for name, value in local.optional_env_vars : name => value if value != null },
  )

  # Staff sign-in (#19), API only. On when the staff tenant is set: then `auth-session-key` must
  # exist in Key Vault. Google on when its client id is set: then `auth-google` (the client
  # secret) must exist too. Set the secrets before the apply that turns each on.
  sign_in_enabled = var.auth_staff_tenant_id != null
  google_enabled  = local.sign_in_enabled && var.auth_google_client_id != null

  api_secret_ids = merge(
    local.key_vault_secret_ids,
    local.sign_in_enabled ? { auth-session-key = "${module.keyvault.vault_uri}secrets/auth-session-key" } : {},
    local.google_enabled ? { auth-google = "${module.keyvault.vault_uri}secrets/auth-google" } : {},
  )
  api_env_vars = merge(
    local.app_env_vars,
    local.sign_in_enabled ? { AUTH_STAFF_TENANT_ID = var.auth_staff_tenant_id } : {},
    local.google_enabled ? { AUTH_GOOGLE_CLIENT_ID = var.auth_google_client_id } : {},
    var.staging_test_user ? { STAGING_TEST_USER = "true" } : {},
  )
  # Environment variable => Key Vault secret name: the shared secrets, then sign-in's.
  api_secret_env = merge(
    { for name, env in local.secret_env_vars : env => name },
    local.sign_in_enabled ? { AUTH_SESSION_KEY = "auth-session-key" } : {},
    local.google_enabled ? { AUTH_GOOGLE_CLIENT_SECRET = "auth-google" } : {},
  )
}

resource "azurerm_container_app" "api" {
  name                         = local.api_app_name
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = module.app_environment.id
  # Single: a new revision gets traffic only once it is ready; a failing one leaves the
  # previous revision serving (spec decision 5).
  revision_mode         = "Single"
  workload_profile_name = "Consumption"
  tags                  = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [module.identity.app_identity_id]
  }

  registry {
    server   = module.registry.login_server
    identity = module.identity.app_identity_id
  }

  dynamic "secret" {
    for_each = local.api_secret_ids

    content {
      name                = secret.key
      key_vault_secret_id = secret.value
      identity            = module.identity.app_identity_id
    }
  }

  ingress {
    external_enabled           = true
    target_port                = local.api_port
    transport                  = "auto"
    allow_insecure_connections = false

    # Empty: open to the internet. Listed: only these addresses (any other gets 403). The
    # deploy workflow adds its runner's address for its health check and removes it after.
    # Only the first apply sets the list; after that it is kept in the portal (see lifecycle).
    dynamic "ip_security_restriction" {
      for_each = var.api_allowed_ip_ranges

      content {
        name             = "allow-${ip_security_restriction.key}"
        description      = "Staging testers"
        action           = "Allow"
        ip_address_range = ip_security_restriction.value
      }
    }

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    # 0 scales to zero when idle (spec #19 criterion 12) and HTTP requests wake it, after a
    # cold start of about 30 seconds; 1 keeps one replica running so the staff app answers at once.
    min_replicas = var.api_min_replicas
    max_replicas = var.api_max_replicas

    http_scale_rule {
      name                = "http"
      concurrent_requests = "50"
    }

    container {
      name   = "api"
      image  = local.initial_image
      cpu    = 0.5
      memory = "1Gi"

      dynamic "env" {
        for_each = local.api_env_vars

        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = local.api_secret_env

        content {
          name        = env.key
          secret_name = env.value
        }
      }

      liveness_probe {
        transport        = "HTTP"
        port             = local.api_port
        path             = "/health"
        initial_delay    = 5
        interval_seconds = 30
      }

      readiness_probe {
        transport        = "HTTP"
        port             = local.api_port
        path             = "/health/ready"
        interval_seconds = 10
      }
    }
  }

  lifecycle {
    # deploy-staging.yml sets the image (tagged with the commit SHA) and the revision suffix.
    # The IP allow list is kept in the portal after the first apply (Ingress > IP Security
    # Restrictions), so testers can be added without a Terraform run.
    ignore_changes = [
      template[0].container[0].image,
      template[0].revision_suffix,
      ingress[0].ip_security_restriction,
    ]
  }
}

# Custom hostname for the API (#69). Azure checks the CNAME to the app's default name and the
# TXT asuid.<host> = custom_domain_verification_id before it accepts the domain, so create both
# records first. Terraform adds the hostname unbound; the one-time
# `az containerapp hostname bind --validation-method CNAME` (infra/README.md, "Custom domain")
# issues a free managed certificate and binds it, and Azure renews it. The provider cannot manage
# a managed certificate, so the binding fields that the bind sets are ignored.
resource "azurerm_container_app_custom_domain" "api" {
  count = var.api_custom_domain == null ? 0 : 1

  name             = var.api_custom_domain
  container_app_id = azurerm_container_app.api.id

  lifecycle {
    ignore_changes = [
      certificate_binding_type,
      container_app_environment_certificate_id,
    ]
  }
}

resource "azurerm_container_app" "worker" {
  name                         = local.worker_app_name
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = module.app_environment.id
  revision_mode                = "Single"
  workload_profile_name        = "Consumption"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [module.identity.app_identity_id]
  }

  registry {
    server   = module.registry.login_server
    identity = module.identity.app_identity_id
  }

  dynamic "secret" {
    for_each = local.key_vault_secret_ids

    content {
      name                = secret.key
      key_vault_secret_id = secret.value
      identity            = module.identity.app_identity_id
    }
  }

  # No ingress: the worker polls (mailbox, reminders, parking pass) and serves no HTTP.
  template {
    # Without ingress nothing wakes a worker at zero replicas: 0 turns the worker off.
    min_replicas = var.worker_min_replicas
    max_replicas = 1

    container {
      name    = "worker"
      image   = local.initial_image
      command = ["deeco-worker"]
      cpu     = 0.25
      memory  = "0.5Gi"

      dynamic "env" {
        for_each = local.app_env_vars

        content {
          name  = env.key
          value = env.value
        }
      }

      dynamic "env" {
        for_each = local.secret_env_vars

        content {
          name        = env.value
          secret_name = env.key
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      template[0].container[0].image,
      template[0].revision_suffix,
    ]
  }
}

# Database migrations (spec #19 section 5.3): a manually triggered job in the same environment,
# so it reaches the database through the VNet. deploy-staging.yml sets the image and starts it
# before the apps get the new image; a failed migration stops the deploy. Same identity and
# database-url as the apps until #67 gives migrations their own sign-in.
resource "azurerm_container_app_job" "migrate" {
  name                         = "caj-mig-${local.name_suffix}"
  location                     = var.location
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = module.app_environment.id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 600
  replica_retry_limit          = 0
  tags                         = local.tags

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [module.identity.app_identity_id]
  }

  registry {
    server   = module.registry.login_server
    identity = module.identity.app_identity_id
  }

  # Migrations need the database only.
  dynamic "secret" {
    for_each = { database-url = local.key_vault_secret_ids["database-url"] }

    content {
      name                = secret.key
      key_vault_secret_id = secret.value
      identity            = module.identity.app_identity_id
    }
  }

  template {
    container {
      name    = "migrate"
      image   = local.initial_image
      command = ["alembic", "upgrade", "head"]
      cpu     = 0.25
      memory  = "0.5Gi"

      env {
        name  = "APP_ENV"
        value = "staging"
      }

      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
    }
  }

  lifecycle {
    # deploy-staging.yml sets the image of each run (tagged with the commit SHA).
    ignore_changes = [template[0].container[0].image]
  }
}

# Container restarts (spec #18 section 4.2): the one alert the observability module leaves to #19.
# One alert per app: Azure does not support multi-resource metric alerts for container apps.
resource "azurerm_monitor_metric_alert" "container_restarts" {
  for_each = {
    api    = azurerm_container_app.api.id
    worker = azurerm_container_app.worker.id
  }

  name                = "alert-ca-restarts-${each.key}-${local.name_suffix}"
  resource_group_name = azurerm_resource_group.main.name
  scopes              = [each.value]
  description         = "The ${each.key} container app restarted more than twice in 15 minutes (crash loop or failing liveness probe)."
  severity            = 2
  frequency           = "PT5M"
  window_size         = "PT15M"
  tags                = local.tags

  criteria {
    metric_namespace = "Microsoft.App/containerApps"
    metric_name      = "RestartCount"
    aggregation      = "Total"
    operator         = "GreaterThan"
    threshold        = 2
  }

  action {
    action_group_id = module.observability.action_group_id
  }
}
