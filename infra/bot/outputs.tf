output "website_secrets" {
  description = "Name of the website's setting -> name of its secret and where it lies."
  value = {
    DATABASE_URL = {
      name         = "database-website"
      key_vault_id = azurerm_key_vault_secret.database["website"].versionless_id
    }
    WORKFLOW_FIXER_WEBHOOK_SECRET = {
      name         = "webhook-secret"
      key_vault_id = azurerm_key_vault_secret.by_hand["webhook-secret"].versionless_id
    }
  }
  # So the website only gets them once it may read them.
  depends_on = [azurerm_role_assignment.may_read_secret]
}

output "vault" {
  value = azurerm_key_vault.main.name
}

output "database" {
  value = azurerm_postgresql_flexible_server.main.fqdn
}
