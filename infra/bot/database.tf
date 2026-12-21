# The admin's password comes back out of the vault, so server and vault can't disagree, even if an
# earlier run stopped halfway.
ephemeral "azurerm_key_vault_secret" "admin" {
  name         = azurerm_key_vault_secret.database[local.admin].name
  key_vault_id = azurerm_key_vault.main.id
}

resource "azurerm_postgresql_flexible_server" "main" {
  name                = local.server
  resource_group_name = var.group.name
  location            = var.database_region
  version             = "17"
  tags                = var.tags

  # Exactly what the student offer has for free for 12 months.
  sku_name                     = "B_Standard_B1ms"
  storage_mb                   = 32768
  auto_grow_enabled            = false
  backup_retention_days        = 7
  geo_redundant_backup_enabled = false

  administrator_login               = local.admin
  administrator_password_wo         = regex("^[^:]+://[^:]+:([^@]+)@", ephemeral.azurerm_key_vault_secret.admin.value)[0]
  administrator_password_wo_version = var.passwords_version

  public_network_access_enabled = true

  lifecycle {
    ignore_changes = [zone] # Azure picks one
  }
}

resource "azurerm_postgresql_flexible_server_database" "main" {
  name      = local.database
  server_id = azurerm_postgresql_flexible_server.main.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

# This means "every service in Azure", also those of other customers. KEDA needs it, because it has
# no address of its own. So the long passwords are the real protection, and each user's few rights.
resource "azurerm_postgresql_flexible_server_firewall_rule" "azure" {
  name             = "azure-services"
  server_id        = azurerm_postgresql_flexible_server.main.id
  start_ip_address = "0.0.0.0"
  end_ip_address   = "0.0.0.0"
}
