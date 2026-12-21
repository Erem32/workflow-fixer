# The bot's part alone, with a made-up Azure: who gets which secret, and what may it cost?

mock_provider "azurerm" {
  mock_resource "azurerm_resource_group" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer"
    }
  }
  mock_resource "azurerm_container_registry" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.ContainerRegistry/registries/madeupregistry"
      login_server = "madeupregistry.azurecr.io"
    }
  }
  mock_resource "azurerm_user_assigned_identity" {
    defaults = {
      id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.ManagedIdentity/userAssignedIdentities/website"
      principal_id = "00000000-0000-0000-0000-000000000001"
    }
  }
  mock_resource "azurerm_container_app" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.App/containerApps/workflow-fixer"
    }
  }
  mock_data "azurerm_client_config" {
    defaults = {
      tenant_id = "00000000-0000-0000-0000-000000000003"
      object_id = "00000000-0000-0000-0000-000000000004"
    }
  }
  mock_resource "azurerm_key_vault" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.KeyVault/vaults/madeupregistry"
    }
  }
  mock_resource "azurerm_key_vault_secret" {
    defaults = {
      versionless_id          = "https://madeupregistry.vault.azure.net/secrets/made-up"
      resource_versionless_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.KeyVault/vaults/madeupregistry/secrets/made-up"
    }
  }
  mock_ephemeral "azurerm_key_vault_secret" {
    defaults = {
      value = "postgresql+psycopg://setup:made-up-password@host:5432/fixer"
    }
  }
  mock_resource "azurerm_postgresql_flexible_server" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.DBforPostgreSQL/flexibleServers/madeupregistry-db"
    }
  }
  mock_resource "azurerm_container_app_job" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.App/jobs/workflow-fixer-job"
    }
  }
  mock_resource "azurerm_role_definition" {
    defaults = {
      role_definition_resource_id = "/subscriptions/00000000-0000-0000-0000-000000000000/providers/Microsoft.Authorization/roleDefinitions/00000000-0000-0000-0000-000000000002"
    }
  }
}

mock_provider "azapi" {
  mock_resource "azapi_resource" {
    defaults = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.OperationalInsights/workspaces/workflow-fixer-logs"
    }
  }
}

mock_provider "random" {}

variables {
  name = "workflow-fixer"
  tags = {}
  group = {
    id       = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer"
    name     = "workflow-fixer"
    location = "germanywestcentral"
  }
  environment_id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.App/managedEnvironments/workflow-fixer"
  registry = {
    id           = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.ContainerRegistry/registries/madeupregistry"
    login_server = "madeupregistry.azurecr.io"
  }
  website_identity  = "00000000-0000-0000-0000-000000000005"
  deploy_identity   = "00000000-0000-0000-0000-000000000006"
  unique            = "madeupregistry"
  database_region   = "denmarkeast"
  passwords_version = 1
  github_app_id     = "12345"
  allowed_projects  = "octo/app"
  repair_projects   = "octo/app"
}

run "the_bot" {
  module {
    source = "./bot"
  }

  # Costs

  assert {
    condition = (
      azurerm_postgresql_flexible_server.main.sku_name == "B_Standard_B1ms" &&
      azurerm_postgresql_flexible_server.main.storage_mb == 32768 &&
      !azurerm_postgresql_flexible_server.main.auto_grow_enabled &&
      !azurerm_postgresql_flexible_server.main.geo_redundant_backup_enabled &&
      length(azurerm_postgresql_flexible_server.main.high_availability) == 0
    )
    error_message = "Only exactly this database is in the free offer."
  }
  assert {
    condition     = azapi_resource.logs.body.properties.workspaceCapping.dailyQuotaGb <= 0.15
    error_message = "31 days with more than this would cost something."
  }
  assert {
    condition = alltrue([
      for job in [azurerm_container_app_job.setup, azurerm_container_app_job.worker, azurerm_container_app_job.lookout] :
      job.replica_retry_limit == 0 && job.template[0].container[0].cpu == 0.25
    ])
    error_message = "A job that fails must not be started again at once, and 0.25 cores are planned."
  }

  # When the worker starts

  assert {
    condition = (
      azurerm_container_app_job.worker.event_trigger_config[0].scale[0].max_executions == 1 &&
      azurerm_container_app_job.worker.event_trigger_config[0].scale[0].min_executions == 0 &&
      azurerm_container_app_job.worker.event_trigger_config[0].scale[0].polling_interval_in_seconds == 30 &&
      azurerm_container_app_job.worker.replica_timeout_in_seconds >= 1200
    )
    error_message = "At most one worker, none without work, and time for several jobs of 240 seconds."
  }
  assert {
    condition = (
      azurerm_container_app_job.worker.event_trigger_config[0].scale[0].rules[0].metadata.userName == "keda" &&
      azurerm_container_app_job.worker.event_trigger_config[0].scale[0].rules[0].metadata.sslmode == "require" &&
      one(azurerm_container_app_job.worker.event_trigger_config[0].scale[0].rules[0].authentication).secret_name == "database-keda"
    )
    error_message = "KEDA must come as its own user, and encrypted."
  }
  assert {
    condition = (
      !can(regex("[\r\n]", azurerm_container_app_job.worker.event_trigger_config[0].scale[0].rules[0].metadata.query)) &&
      endswith(azurerm_container_app_job.worker.event_trigger_config[0].scale[0].rules[0].metadata.query, "AND ready_at > clock_timestamp() - interval '1 hour';")
    )
    error_message = "The question must arrive in one line and with its brake."
  }

  # Who gets which secret

  assert {
    condition = {
      for who in ["setup", "worker", "lookout", "website"] :
      who => toset([for pair in keys(azurerm_role_assignment.may_read_secret) : split(" ", pair)[1] if split(" ", pair)[0] == who])
      } == {
      setup   = toset(["database-setup", "database-website", "database-lookout", "database-worker", "database-keda"])
      worker  = toset(["database-worker", "database-keda", "app-key", "gemini-key"])
      lookout = toset(["database-lookout", "app-key"])
      website = toset(["database-website", "webhook-secret"])
    }
    error_message = "Each program may only read its own secrets, and the website never the App's key."
  }
  assert {
    condition = (
      toset(azurerm_container_app_job.worker.template[0].container[0].volume_mounts[*].sub_path) == toset(["app-key", "gemini-key"]) &&
      one([for setting in azurerm_container_app_job.worker.template[0].container[0].env : setting.value if setting.name == "GEMINI_KEY_FILE"]) == "/secrets/gemini-key" &&
      alltrue([
        for job in [azurerm_container_app_job.setup, azurerm_container_app_job.lookout] :
        !contains(job.secret[*].name, "gemini-key") && !strcontains(jsonencode(job.template), "gemini")
      ])
    )
    error_message = "Only the worker gets the Gemini key, as a file of its own."
  }
  assert {
    condition = alltrue([
      for assignment in azurerm_role_assignment.may_read_secret :
      assignment.role_definition_name == "Key Vault Secrets User" && can(regex("/secrets/", assignment.scope))
    ])
    error_message = "The right must be for one secret, not for the whole vault, and only for reading."
  }
  assert {
    condition = alltrue(flatten([
      for job in [azurerm_container_app_job.setup, azurerm_container_app_job.worker, azurerm_container_app_job.lookout] : [
        for secret in job.secret : secret.key_vault_secret_id != null && (secret.value == null || secret.value == "")
      ]
    ]))
    error_message = "A secret's value would stand in Terraform's notes. Only say where it lies."
  }
  assert {
    condition = (
      !can(regex("APP_", jsonencode(azurerm_container_app_job.setup.template[0].container[0].env[*].name))) &&
      !contains(azurerm_container_app_job.setup.secret[*].name, "app-key")
    )
    error_message = "The setup doesn't sign in at GitHub, so it doesn't get the App."
  }
  assert {
    condition = (
      one([for setting in azurerm_container_app_job.worker.template[0].container[0].env : setting.value if setting.name == "REPAIR_PROJECTS"]) == "octo/app" &&
      !strcontains(jsonencode(azurerm_container_app_job.lookout.template[0].container[0].env[*].name), "REPAIR_PROJECTS") &&
      !strcontains(jsonencode(azurerm_container_app_job.setup.template[0].container[0].env[*].name), "REPAIR_PROJECTS")
    )
    error_message = "Only the worker opens pull requests, and only where it may."
  }
  assert {
    condition = alltrue([
      for job in [azurerm_container_app_job.worker, azurerm_container_app_job.lookout] :
      job.template[0].container[0].volume_mounts[0].sub_path == "app-key" &&
      alltrue([for mount in job.template[0].container[0].volume_mounts : mount.sub_path != null && mount.sub_path != ""])
    ])
    error_message = "Only the keys may lie there as files, not the passwords too."
  }

  # The database

  assert {
    condition = (
      azurerm_postgresql_flexible_server_firewall_rule.azure.start_ip_address == "0.0.0.0" &&
      azurerm_postgresql_flexible_server_firewall_rule.azure.end_ip_address == "0.0.0.0"
    )
    error_message = "Services in Azure, but nobody on the rest of the internet."
  }
  assert {
    condition     = strcontains(local.ending, "sslmode=verify-full")
    error_message = "Our programs must check that it really is our database."
  }

  # The deploys

  assert {
    condition = toset(azurerm_role_definition.deploy_jobs.permissions[0].actions) == toset([
      "Microsoft.App/jobs/read",
      "Microsoft.App/jobs/write",
      "Microsoft.App/jobs/start/action",
      "Microsoft.App/jobs/executions/read",
    ]) && try(length(azurerm_role_definition.deploy_jobs.permissions[0].data_actions), 0) == 0
    error_message = "The deploys must not delete jobs, list secrets or run commands inside."
  }
  assert {
    condition = (
      toset(keys(azurerm_role_assignment.deploy_may_change_job)) == toset(["setup", "worker", "lookout"]) &&
      alltrue([for right in azurerm_role_assignment.deploy_may_change_job : can(regex("/jobs/", right.scope))])
    )
    error_message = "The deploys may only reach these three jobs."
  }
}
