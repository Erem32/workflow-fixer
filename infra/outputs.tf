output "website" {
  description = "The website's address."
  value       = "https://${azurerm_container_app.website.ingress[0].fqdn}"
}

output "registry" {
  description = "Where images are pushed to."
  value       = azurerm_container_registry.main.login_server
}

output "environment_mode" {
  description = "Must be WorkloadProfiles, never Express."
  value       = azapi_resource.environment.output.properties.environmentMode
}

output "deploy_client_id" {
  description = "The name GitHub signs in with. Not a password. It belongs into the GitHub variable AZURE_CLIENT_ID."
  value       = azurerm_user_assigned_identity.deploy.client_id
}
