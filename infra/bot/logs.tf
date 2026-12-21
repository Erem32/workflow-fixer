# Azure forgets what a container printed as soon as it ends. So the logs are kept here for 30 days.
# 5 GB a month are free. With this cap it can't become more than about 3.

# With azapi, because azurerm would write the storage's own key into Terraform's notes.
resource "azapi_resource" "logs" {
  type      = "Microsoft.OperationalInsights/workspaces@2023-09-01"
  name      = "${var.name}-logs"
  parent_id = var.group.id
  location  = var.group.location
  tags      = var.tags

  body = {
    properties = {
      sku              = { name = "PerGB2018" }
      retentionInDays  = 30
      workspaceCapping = { dailyQuotaGb = 0.1 }
    }
  }
}

resource "azurerm_monitor_diagnostic_setting" "environment" {
  name                       = "keep-logs"
  target_resource_id         = var.environment_id
  log_analytics_workspace_id = azapi_resource.logs.id

  enabled_log {
    category = "ContainerAppConsoleLogs"
  }
  enabled_log {
    category = "ContainerAppSystemLogs"
  }
}
