# A job is a container that starts, works and ends. It costs something only while it runs.

locals {
  # The very first image. After that, the deploys choose it.
  first_image = "${var.registry.login_server}/${var.name}:first"
}

# Creates the tables and the database's users. Only the deploys start it.
resource "azurerm_container_app_job" "setup" {
  name                         = "${var.name}-setup"
  resource_group_name          = var.group.name
  location                     = var.group.location
  container_app_environment_id = var.environment_id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 600
  replica_retry_limit          = 0
  tags                         = var.tags

  manual_trigger_config {}

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.job["setup"].id]
  }

  registry {
    server   = var.registry.login_server
    identity = azurerm_user_assigned_identity.job["setup"].id
  }

  dynamic "secret" {
    for_each = local.readers.setup
    content {
      name                = secret.value
      key_vault_secret_id = local.secret_ids[secret.value].versionless_id
      identity            = azurerm_user_assigned_identity.job["setup"].id
    }
  }

  template {
    container {
      name    = "setup"
      image   = local.first_image
      cpu     = 0.25
      memory  = "0.5Gi"
      command = ["python", "-m", "workflow_fixer.bot.database"]

      dynamic "env" {
        for_each = {
          DATABASE_URL           = "database-${local.admin}"
          WEBSITE_DATABASE_URL   = "database-website"
          LOOKOUT_DATABASE_URL   = "database-lookout"
          WORKER_DATABASE_URL    = "database-worker"
          KEDA_DATABASE_PASSWORD = "database-keda"
        }
        content {
          name        = env.key
          secret_name = env.value
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.may_read_secret, azurerm_role_assignment.job_may_fetch_images]
}

# Does the jobs, then stops. KEDA asks the database every 30 seconds whether there is work.
resource "azurerm_container_app_job" "worker" {
  name                         = "${var.name}-worker"
  resource_group_name          = var.group.name
  location                     = var.group.location
  container_app_environment_id = var.environment_id
  workload_profile_name        = "Consumption"
  # One job may take 240 seconds, and one start can do many of them.
  replica_timeout_in_seconds = 1800
  replica_retry_limit        = 0 # the database decides what is tried again
  tags                       = var.tags

  event_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
    scale {
      min_executions              = 0
      max_executions              = 1
      polling_interval_in_seconds = 30
      rules {
        name             = "due-jobs"
        custom_rule_type = "postgresql"
        metadata = {
          host             = local.host
          port             = "5432"
          dbName           = local.database
          userName         = "keda"
          sslmode          = "require"
          query            = join(" ", split("\n", trimspace(replace(file("${path.module}/due_jobs.sql"), "\r", ""))))
          targetQueryValue = "1"
        }
        authentication {
          secret_name       = "database-keda"
          trigger_parameter = "password"
        }
      }
    }
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.job["worker"].id]
  }

  registry {
    server   = var.registry.login_server
    identity = azurerm_user_assigned_identity.job["worker"].id
  }

  dynamic "secret" {
    for_each = local.readers.worker
    content {
      name                = secret.value
      key_vault_secret_id = local.secret_ids[secret.value].versionless_id
      identity            = azurerm_user_assigned_identity.job["worker"].id
    }
  }

  template {
    container {
      name    = "worker"
      image   = local.first_image
      cpu     = 0.25
      memory  = "0.5Gi"
      command = ["python", "-m", "workflow_fixer.bot.worker", "--drain"]

      env {
        name        = "DATABASE_URL"
        secret_name = "database-worker"
      }
      env {
        name  = "WORKFLOW_FIXER_APP_ID"
        value = var.github_app_id
      }
      env {
        name  = "WORKFLOW_FIXER_APP_KEY_FILE"
        value = "/secrets/app-key"
      }
      env {
        name  = "REPAIR_PROJECTS"
        value = var.repair_projects
      }
      env {
        name  = "GEMINI_KEY_FILE"
        value = "/secrets/gemini-key"
      }
      volume_mounts {
        name     = "secrets"
        path     = "/secrets/app-key"
        sub_path = "app-key" # only this one, not the passwords
      }
      volume_mounts {
        name     = "secrets"
        path     = "/secrets/gemini-key"
        sub_path = "gemini-key"
      }
    }

    volume {
      name         = "secrets"
      storage_type = "Secret"
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.may_read_secret, azurerm_role_assignment.job_may_fetch_images]
}

# Catches pushes whose message got lost.
resource "azurerm_container_app_job" "lookout" {
  name                         = "${var.name}-lookout"
  resource_group_name          = var.group.name
  location                     = var.group.location
  container_app_environment_id = var.environment_id
  workload_profile_name        = "Consumption"
  replica_timeout_in_seconds   = 120
  replica_retry_limit          = 0 # it comes back in 5 minutes anyway
  tags                         = var.tags

  schedule_trigger_config {
    cron_expression          = "*/5 * * * *"
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.job["lookout"].id]
  }

  registry {
    server   = var.registry.login_server
    identity = azurerm_user_assigned_identity.job["lookout"].id
  }

  dynamic "secret" {
    for_each = local.readers.lookout
    content {
      name                = secret.value
      key_vault_secret_id = local.secret_ids[secret.value].versionless_id
      identity            = azurerm_user_assigned_identity.job["lookout"].id
    }
  }

  template {
    container {
      name    = "lookout"
      image   = local.first_image
      cpu     = 0.25
      memory  = "0.5Gi"
      command = ["python", "-m", "workflow_fixer.bot.lookout"]

      env {
        name        = "DATABASE_URL"
        secret_name = "database-lookout"
      }
      env {
        name  = "ALLOWED_PROJECTS"
        value = var.allowed_projects
      }
      env {
        name  = "WORKFLOW_FIXER_APP_ID"
        value = var.github_app_id
      }
      env {
        name  = "WORKFLOW_FIXER_APP_KEY_FILE"
        value = "/secrets/app-key"
      }
      volume_mounts {
        name     = "secrets"
        path     = "/secrets/app-key"
        sub_path = "app-key"
      }
    }

    volume {
      name         = "secrets"
      storage_type = "Secret"
    }
  }

  lifecycle {
    ignore_changes = [template[0].container[0].image]
  }

  depends_on = [azurerm_role_assignment.may_read_secret, azurerm_role_assignment.job_may_fetch_images]
}

# The deploys may change these three jobs and start them. Whoever may do that can also make a job
# print its secrets. That can't be avoided, so it matters that only main of our repository can sign in.

locals {
  jobs = {
    setup   = azurerm_container_app_job.setup.id
    worker  = azurerm_container_app_job.worker.id
    lookout = azurerm_container_app_job.lookout.id
  }
}

resource "azurerm_role_definition" "deploy_jobs" {
  name        = "${var.name}-deploy-jobs"
  scope       = var.group.id
  description = "May change the version of the bot's jobs, start them and see how a run ended."

  permissions {
    actions = [
      "Microsoft.App/jobs/read",
      "Microsoft.App/jobs/write",
      "Microsoft.App/jobs/start/action",
      "Microsoft.App/jobs/executions/read",
    ]
  }
}

resource "azurerm_role_assignment" "deploy_may_change_job" {
  for_each           = local.jobs
  scope              = each.value
  role_definition_id = azurerm_role_definition.deploy_jobs.role_definition_resource_id
  principal_id       = var.deploy_identity
  principal_type     = "ServicePrincipal"
}
