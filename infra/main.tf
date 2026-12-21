# Everything the website needs in Azure. Nothing here holds a password, a subscription or a tenant:
# `az login` and the variable ARM_SUBSCRIPTION_ID say who we are and where to build.

terraform {
  required_version = ">= 1.9"

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.16"
    }
    azapi = {
      source  = "Azure/azapi"
      version = "~> 2.14"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # Terraform's notes about what it built (the "state"). Its storage account is made once by hand,
  # and its name is given at `terraform init`, because it must exist before everything here.
  backend "azurerm" {
    key              = "website.tfstate"
    use_azuread_auth = true # our own sign-in instead of the account's password
  }
}

provider "azurerm" {
  # Switching on new kinds of services is a decision, so Terraform doesn't do it by itself.
  resource_provider_registrations = "none"
  features {}
}

provider "azapi" {}

locals {
  name = "workflow-fixer"
  tags = { project = local.name }
}

resource "azurerm_resource_group" "main" {
  name     = local.name
  location = var.region
  tags     = local.tags
}

# The registry stores our images. The website may fetch them, and needs no password for it.

resource "azurerm_container_registry" "main" {
  name                = var.registry_name
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  sku                 = var.registry_size
  admin_enabled       = false
  tags                = local.tags
}

resource "azurerm_user_assigned_identity" "website" {
  name                = "${local.name}-website"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  tags                = local.tags
}

resource "azurerm_role_assignment" "website_may_fetch_images" {
  scope                = azurerm_container_registry.main.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.website.principal_id
  principal_type       = "ServicePrincipal"
}

# The environment is the space the website runs in. It is written with azapi, because azurerm can't
# say which kind we want. Azure's command line made an "Express" one by default, and that kind can't
# run jobs or show two versions side by side, as the deploys do.

resource "azapi_resource" "environment" {
  type      = "Microsoft.App/managedEnvironments@2026-07-01"
  name      = local.name
  parent_id = azurerm_resource_group.main.id
  location  = azurerm_resource_group.main.location
  tags      = local.tags

  body = {
    properties = merge(
      {
        environmentMode = "WorkloadProfiles"
        # "Consumption": we pay per second of work, not for a machine that is always there.
        workloadProfiles = [{ name = "Consumption", workloadProfileType = "Consumption" }]
      },
      # Only says that logs may be kept. Where they go is in bot/logs.tf.
      var.bot ? { appLogsConfiguration = { destination = "azure-monitor" } } : {},
    )
  }

  response_export_values = ["properties.environmentMode"]

  lifecycle {
    # Everything runs in here, and the website's address belongs to it. Deleting it takes half an hour.
    prevent_destroy = true

    postcondition {
      condition     = self.output.properties.environmentMode == "WorkloadProfiles"
      error_message = "Azure made another kind of environment. The jobs and the deploys need a standard one."
    }
  }
}

resource "azurerm_container_app" "website" {
  name                         = local.name
  resource_group_name          = azurerm_resource_group.main.name
  container_app_environment_id = azapi_resource.environment.id
  workload_profile_name        = "Consumption"
  revision_mode                = "Multiple" # so a new version can be tested next to the old one
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.website.id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = azurerm_user_assigned_identity.website.id
  }

  dynamic "secret" {
    for_each = local.has_github_token ? ["github-token"] : []
    content {
      name  = secret.value
      value = var.github_token
    }
  }

  dynamic "secret" {
    for_each = local.bot_secrets
    content {
      name                = secret.value.name
      key_vault_secret_id = secret.value.key_vault_id
      identity            = azurerm_user_assigned_identity.website.id
    }
  }

  ingress {
    external_enabled           = true
    allow_insecure_connections = false
    target_port                = 8000

    # Only for the very first version. After building the website, give the 100% to that version by
    # its name, see docs/deployment.md. The deploys refuse to work before that.
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    # 0: costs nothing while nobody visits. 1: can never multiply, and the limits per visitor are
    # counted in one place.
    min_replicas = 0
    max_replicas = 1

    container {
      name   = "website"
      image  = "${azurerm_container_registry.main.login_server}/${local.name}:first"
      cpu    = var.cpu
      memory = "${var.cpu * 2}Gi" # Azure only allows this pair

      env {
        name  = "WORKFLOW_FIXER_BEHIND_PROXY"
        value = "1"
      }

      dynamic "env" {
        for_each = local.has_github_token ? ["github-token"] : []
        content {
          name        = "WORKFLOW_FIXER_GITHUB_TOKEN"
          secret_name = env.value
        }
      }

      # The bot listens only with these three. Without them, its address answers 404.
      dynamic "env" {
        for_each = local.bot_secrets
        content {
          name        = env.key
          secret_name = env.value.name
        }
      }

      dynamic "env" {
        for_each = var.bot ? [var.allowed_projects] : []
        content {
          name  = "ALLOWED_PROJECTS"
          value = env.value
        }
      }

      startup_probe {
        transport               = "HTTP"
        path                    = "/health"
        port                    = 8000
        interval_seconds        = 2
        timeout                 = 2
        failure_count_threshold = 30
      }

      # A big scan slows the answer down, so this is patient before it starts the website again.
      liveness_probe {
        transport               = "HTTP"
        path                    = "/health"
        port                    = 8000
        interval_seconds        = 30
        timeout                 = 10
        failure_count_threshold = 3
      }
    }
  }

  lifecycle {
    # Terraform only names the first image. After that, the automatic deploys choose the image and
    # who gets which version. Otherwise Terraform would undo every deploy.
    ignore_changes = [template[0].container[0].image, ingress[0].traffic_weight]
  }

  depends_on = [azurerm_role_assignment.website_may_fetch_images, module.bot]
}

# The bot: database, worker, lookout, secrets and logs. With bot = false all of it goes away, and
# the website stays.
module "bot" {
  source = "./bot"
  count  = var.bot ? 1 : 0

  name             = local.name
  tags             = local.tags
  group            = azurerm_resource_group.main
  environment_id   = azapi_resource.environment.id
  registry         = azurerm_container_registry.main
  website_identity = azurerm_user_assigned_identity.website.principal_id
  deploy_identity  = azurerm_user_assigned_identity.deploy.principal_id

  database_region   = var.database_region
  unique            = var.registry_name
  passwords_version = var.passwords_version
  github_app_id     = var.github_app_id
  allowed_projects  = var.allowed_projects
  repair_projects   = var.repair_projects
}

# The automatic deploys. GitHub signs in as this identity, and there is no password: Azure trusts
# GitHub's signed note that the run belongs to the main branch of exactly this repository.

resource "azurerm_user_assigned_identity" "deploy" {
  name                = "${local.name}-deploy"
  resource_group_name = azurerm_resource_group.main.name
  location            = azurerm_resource_group.main.location
  tags                = local.tags
}

resource "azurerm_federated_identity_credential" "main_branch" {
  name                      = "github-main-branch"
  user_assigned_identity_id = azurerm_user_assigned_identity.deploy.id
  issuer                    = "https://token.actions.githubusercontent.com"
  audience                  = ["api://AzureADTokenExchange"]
  subject                   = "repo:${var.github_repository}:ref:refs/heads/main"
}

resource "azurerm_role_assignment" "deploy_may_push_images" {
  scope                = azurerm_container_registry.main.id
  role_definition_name = "AcrPush"
  principal_id         = azurerm_user_assigned_identity.deploy.principal_id
  principal_type       = "ServicePrincipal"
}

# Our own role, because Azure's ready-made one could also delete the app, read its secrets and run
# commands inside it.
resource "azurerm_role_definition" "deploy" {
  name        = "${local.name}-deploy"
  scope       = azurerm_resource_group.main.id
  description = "May change the website's version and read its log."

  permissions {
    actions = [
      "Microsoft.App/containerApps/read",
      "Microsoft.App/containerApps/write",
      "Microsoft.App/containerApps/getAuthToken/action", # to read the log
      "Microsoft.App/containerApps/revisions/read",
      "Microsoft.App/containerApps/revisions/activate/action",
      "Microsoft.App/containerApps/revisions/deactivate/action",
      "Microsoft.App/containerApps/revisions/replicas/read",
    ]
    data_actions = ["Microsoft.App/containerApps/logstream/action"]
  }
}

resource "azurerm_role_assignment" "deploy_may_change_the_website" {
  scope              = azurerm_container_app.website.id
  role_definition_id = azurerm_role_definition.deploy.role_definition_resource_id
  principal_id       = azurerm_user_assigned_identity.deploy.principal_id
  principal_type     = "ServicePrincipal"
}

locals {
  # Whether there is a token isn't a secret, only the token is.
  has_github_token = nonsensitive(var.github_token != "")

  # Name of the website's setting -> where its value lies. The values themselves are never here.
  bot_secrets = var.bot ? module.bot[0].website_secrets : {}
}
