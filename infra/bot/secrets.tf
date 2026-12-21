# The vault keeps every password and key of the bot. The programs' settings only say where a secret
# lies. So Terraform's notes, its plan files and the settings never contain one.

terraform {
  required_providers {
    azurerm = { source = "hashicorp/azurerm" }
    azapi   = { source = "Azure/azapi" }
    random  = { source = "hashicorp/random" }
  }
}

data "azurerm_client_config" "me" {}

resource "azurerm_key_vault" "main" {
  name                       = var.unique
  resource_group_name        = var.group.name
  location                   = var.group.location
  tenant_id                  = data.azurerm_client_config.me.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  soft_delete_retention_days = 7
  purge_protection_enabled   = false # otherwise its name stays blocked after removing the bot
  tags                       = var.tags
}

# Even the owner of the account may not read or write secrets without this.
resource "azurerm_role_assignment" "owner_may_write_secrets" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.me.object_id
}

locals {
  server   = "${var.unique}-db"
  host     = "${local.server}.postgres.database.azure.com"
  database = "fixer"
  admin    = "setup"

  # verify-full: encrypted, and only with a server that can prove its name.
  ending = "@${local.host}:5432/${local.database}?sslmode=verify-full&sslrootcert=/etc/ssl/certs/ca-certificates.crt"

  users = toset([local.admin, "website", "lookout", "worker", "keda"])
}

# "ephemeral": exists only while Terraform runs, and is never written down.
ephemeral "random_password" "database" {
  for_each = local.users
  length   = 48
  special  = false # no character that means something in an address
}

ephemeral "random_password" "stand_in" {
  length  = 48
  special = false
}

# "_wo" means write-only: Terraform hands the value over and forgets it. It only does that again when
# the version changes.
resource "azurerm_key_vault_secret" "database" {
  for_each     = local.users
  name         = "database-${each.key}"
  key_vault_id = azurerm_key_vault.main.id
  value_wo = (
    each.key == "keda" # it wants the password alone
    ? ephemeral.random_password.database[each.key].result
    : "postgresql+psycopg://${each.key}:${ephemeral.random_password.database[each.key].result}${local.ending}"
  )
  value_wo_version = var.passwords_version
  depends_on       = [azurerm_role_assignment.owner_may_write_secrets]
}

# These come from tools/bot_secrets.py, started by hand. Until then a random text stands in, so
# nobody can guess it. A wrong Gemini key only means: no AI repairs.
resource "azurerm_key_vault_secret" "by_hand" {
  for_each         = toset(["app-key", "webhook-secret", "gemini-key"])
  name             = each.key
  key_vault_id     = azurerm_key_vault.main.id
  value_wo         = ephemeral.random_password.stand_in.result
  value_wo_version = 1
  depends_on       = [azurerm_role_assignment.owner_may_write_secrets]

  lifecycle {
    ignore_changes = [tags, content_type] # `az` adds a note about the file
  }
}

# Each program signs in to Azure as itself, and may read only its own secrets.

resource "azurerm_user_assigned_identity" "job" {
  for_each            = toset(["setup", "worker", "lookout"])
  name                = "${var.name}-${each.key}"
  resource_group_name = var.group.name
  location            = var.group.location
  tags                = var.tags
}

locals {
  secret_ids = merge(
    { for user, secret in azurerm_key_vault_secret.database : "database-${user}" => secret },
    azurerm_key_vault_secret.by_hand,
  )

  # The worker gets keda's password because KEDA starts it, and it is the only one that asks Gemini.
  readers = {
    setup   = [for user in local.users : "database-${user}"]
    worker  = ["database-worker", "database-keda", "app-key", "gemini-key"]
    lookout = ["database-lookout", "app-key"]
    website = ["database-website", "webhook-secret"]
  }

  principals = merge(
    { for name, identity in azurerm_user_assigned_identity.job : name => identity.principal_id },
    { website = var.website_identity },
  )
}

resource "azurerm_role_assignment" "may_read_secret" {
  for_each = {
    for pair in flatten([
      for who, secrets in local.readers : [for secret in secrets : { who = who, secret = secret }]
    ]) : "${pair.who} ${pair.secret}" => pair
  }
  scope                = local.secret_ids[each.value.secret].resource_versionless_id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = local.principals[each.value.who]
  principal_type       = "ServicePrincipal"
}

resource "azurerm_role_assignment" "job_may_fetch_images" {
  for_each             = azurerm_user_assigned_identity.job
  scope                = var.registry.id
  role_definition_name = "AcrPull"
  principal_id         = each.value.principal_id
  principal_type       = "ServicePrincipal"
}
