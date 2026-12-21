variable "name" {
  type = string
}

variable "tags" {
  type = map(string)
}

variable "group" {
  type = object({ id = string, name = string, location = string })
}

variable "environment_id" {
  type = string
}

variable "registry" {
  type = object({ id = string, login_server = string })
}

variable "website_identity" {
  type = string
}

variable "deploy_identity" {
  type = string
}

variable "unique" {
  description = "The names of the database server and the vault must be unique in the whole world."
  type        = string
}

variable "database_region" {
  type = string
}

variable "passwords_version" {
  type = number
}

variable "github_app_id" {
  type = string
}

variable "allowed_projects" {
  type = string
}

variable "repair_projects" {
  type = string
}
