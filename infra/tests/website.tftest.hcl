# Run with `terraform test`. Azure is replaced by made-up answers, so nothing is built and no
# sign-in is needed.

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
      id     = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.App/managedEnvironments/workflow-fixer"
      output = { properties = { environmentMode = "WorkloadProfiles" } }
    }
  }
}

mock_provider "random" {}

# The website alone. The bot has its own tests in bot.tftest.hcl.
variables {
  registry_name = "madeupregistry"
  bot           = false
}

run "without_a_token" {
  assert {
    condition     = azurerm_resource_group.main.location == "germanywestcentral"
    error_message = "The wrong region."
  }
  assert {
    condition     = azapi_resource.environment.body.properties.environmentMode == "WorkloadProfiles"
    error_message = "The environment must be asked for as a standard one."
  }
  assert {
    condition = (
      azurerm_container_app.website.template[0].min_replicas == 0 &&
      azurerm_container_app.website.template[0].max_replicas == 1
    )
    error_message = "There must be 0 to 1 copies."
  }
  assert {
    condition     = length(azurerm_container_app.website.secret) == 0
    error_message = "Without a token there must be no secret."
  }
  assert {
    condition = {
      for env in azurerm_container_app.website.template[0].container[0].env : env.name => env.value
    } == { WORKFLOW_FIXER_BEHIND_PROXY = "1" }
    error_message = "The website must know that it is behind Azure's proxy, and nothing of the bot."
  }
  assert {
    condition     = length(module.bot) == 0
    error_message = "With bot = false, nothing of the bot may be built."
  }
  assert {
    condition = (
      !azurerm_container_registry.main.admin_enabled &&
      one(azurerm_container_app.website.registry[*].identity) == azurerm_user_assigned_identity.website.id &&
      azurerm_role_assignment.website_may_fetch_images.role_definition_name == "AcrPull"
    )
    error_message = "The image must be fetched without a password, with the right to read only."
  }
  assert {
    condition     = !azurerm_container_app.website.ingress[0].allow_insecure_connections
    error_message = "Only https."
  }
}

run "only_the_main_branch_may_deploy_and_only_this_app" {
  assert {
    condition = (
      azurerm_federated_identity_credential.main_branch.subject ==
      "repo:Erem32@132610144/workflow-fixer@1502729193:ref:refs/heads/main"
    )
    error_message = "Azure must trust exactly the main branch of exactly this repository."
  }
  assert {
    condition = (
      azurerm_role_assignment.deploy_may_push_images.scope == azurerm_container_registry.main.id &&
      azurerm_role_assignment.deploy_may_push_images.role_definition_name == "AcrPush" &&
      azurerm_role_assignment.deploy_may_change_the_website.scope == azurerm_container_app.website.id
    )
    error_message = "The deploys may only reach the registry and this one app."
  }
  assert {
    # The whole list, so that every new right has to be a decision.
    condition = toset(concat(
      tolist(azurerm_role_definition.deploy.permissions[0].actions),
      tolist(azurerm_role_definition.deploy.permissions[0].data_actions),
      )) == toset([
      "Microsoft.App/containerApps/read",
      "Microsoft.App/containerApps/write",
      "Microsoft.App/containerApps/getAuthToken/action",
      "Microsoft.App/containerApps/revisions/read",
      "Microsoft.App/containerApps/revisions/activate/action",
      "Microsoft.App/containerApps/revisions/deactivate/action",
      "Microsoft.App/containerApps/revisions/replicas/read",
      "Microsoft.App/containerApps/logstream/action",
    ])
    error_message = "The deploys must not delete, read secrets, run commands or give rights."
  }
  assert {
    condition     = azurerm_container_app.website.revision_mode == "Multiple"
    error_message = "A new version can only be tested next to the old one in the mode Multiple."
  }
}

run "a_repository_without_its_numbers_is_refused" {
  command = plan
  variables {
    github_repository = "Erem32/workflow-fixer"
  }
  expect_failures = [var.github_repository]
}

run "with_a_token" {
  variables {
    github_token = "not_a_real_token"
  }
  assert {
    condition = one([
      for env in azurerm_container_app.website.template[0].container[0].env : env
      if env.name == "WORKFLOW_FIXER_GITHUB_TOKEN"
    ]).secret_name == "github-token"
    error_message = "The token must come from the secret."
  }
  assert {
    condition = alltrue([
      for env in azurerm_container_app.website.template[0].container[0].env :
      env.value != "not_a_real_token"
    ])
    error_message = "The token must not be a normal setting, which everybody in the account can read."
  }
}

run "an_expensive_registry_is_refused" {
  command = plan
  variables {
    registry_size = "Premium"
  }
  expect_failures = [var.registry_size]
}

run "another_kind_of_environment_is_noticed" {
  # A new state, because the mocked environment of the runs above already exists.
  state_key = "express"
  override_resource {
    target = azapi_resource.environment
    values = {
      id     = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.App/managedEnvironments/workflow-fixer"
      output = { properties = { environmentMode = "Express" } }
    }
  }
  expect_failures = [azapi_resource.environment]
}

run "with_the_bot_the_website_gets_three_settings" {
  state_key = "with-the-bot"
  override_resource {
    target = module.bot[0].azapi_resource.logs
    values = {
      id = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/workflow-fixer/providers/Microsoft.OperationalInsights/workspaces/workflow-fixer-logs"
    }
  }
  variables {
    bot           = true
    github_app_id = "12345"
  }
  assert {
    condition = {
      for env in azurerm_container_app.website.template[0].container[0].env : env.name => env.value
      if env.secret_name == null || env.secret_name == ""
    } == { WORKFLOW_FIXER_BEHIND_PROXY = "1", ALLOWED_PROJECTS = "Erem32/workflow-fixer-demo" }
    error_message = "The website must not get the App's ID, or anything else in plain text."
  }
  assert {
    condition = {
      for env in azurerm_container_app.website.template[0].container[0].env : env.name => env.secret_name
      if env.secret_name != null && env.secret_name != ""
      } == {
      DATABASE_URL                  = "database-website"
      WORKFLOW_FIXER_WEBHOOK_SECRET = "webhook-secret"
    }
    error_message = "The website gets exactly two secrets, and never the App's key."
  }
  assert {
    condition = alltrue([
      for secret in azurerm_container_app.website.secret :
      secret.key_vault_secret_id != null && (secret.value == null || secret.value == "")
    ])
    error_message = "A secret's value would stand in Terraform's notes. Only say where it lies."
  }
  assert {
    condition     = azapi_resource.environment.body.properties.appLogsConfiguration.destination == "azure-monitor"
    error_message = "Without it, nobody can see why a job failed."
  }
}

run "the_bot_needs_the_apps_number" {
  command = plan
  variables {
    bot           = true
    github_app_id = "not a number"
  }
  expect_failures = [var.github_app_id]
}
