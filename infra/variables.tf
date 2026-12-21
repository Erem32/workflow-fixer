variable "region" {
  description = "Where everything is built. The cheapest of the regions this account may use."
  type        = string
  default     = "germanywestcentral"
}

variable "registry_name" {
  description = "The name of the registry. Nobody else in the world may have the same one."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9]{5,50}$", var.registry_name))
    error_message = "Use 5 to 50 small letters and digits, nothing else."
  }
}

variable "registry_size" {
  description = "Standard is free for 12 months if the student offer works, otherwise Basic is cheaper."
  type        = string
  default     = "Basic"

  validation {
    condition     = contains(["Basic", "Standard"], var.registry_size)
    error_message = "Use Basic or Standard. Premium would cost about 50 dollars a month."
  }
}

variable "github_repository" {
  description = "Whose main branch may deploy. GitHub adds both ID numbers, and Azure doesn't complain about a wrong name."
  type        = string
  default     = "Erem32@132610144/workflow-fixer@1505685634"

  validation {
    condition     = can(regex("^[\\w.-]+@[0-9]+/[\\w.-]+@[0-9]+$", var.github_repository))
    error_message = "Use owner@number/name@number. `gh api repos/OWNER/NAME/actions/oidc/customization/sub` shows it."
  }
}

variable "cpu" {
  description = "Processor cores for the website. It gets twice as many GB of memory."
  type        = number
  default     = 0.5

  validation {
    condition     = contains([0.25, 0.5, 1], var.cpu)
    error_message = "Use 0.25, 0.5 or 1."
  }
}

variable "github_token" {
  description = "Optional. May only read public data. Set it as TF_VAR_github_token, never in a file."
  type        = string
  default     = ""
  sensitive   = true
}

variable "bot" {
  description = "false removes everything of the bot, also its database with all jobs. The website stays."
  type        = bool
  default     = true
}

variable "database_region" {
  description = "The only region where this account gets the small PostgreSQL."
  type        = string
  default     = "denmarkeast"
}

variable "passwords_version" {
  description = "One more than before gives every database user a new password. Then start a deploy."
  type        = number
  default     = 1
}

variable "github_app_id" {
  description = "The GitHub App's ID, a number. Not secret, but only for the programs that sign in as the bot."
  type        = string
  default     = ""

  validation {
    condition     = can(regex("^[0-9]{1,20}$", var.github_app_id)) || !var.bot
    error_message = "Set TF_VAR_github_app_id to the App's ID, a number."
  }
}

variable "allowed_projects" {
  description = "The projects the bot works for, with commas between them."
  type        = string
  default     = "Erem32/workflow-fixer-demo"
}

variable "repair_projects" {
  description = "Where the bot may also open pull requests. Empty switches only them off, the checks go on."
  type        = string
  default     = "Erem32/workflow-fixer-demo"
}
