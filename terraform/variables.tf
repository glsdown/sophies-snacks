variable "domain_name" {
  description = "Fully qualified domain the site is served from, e.g. snacks.example.com"
  type        = string
}

variable "hosted_zone_name" {
  description = "Name of the existing Route 53 hosted zone that contains domain_name, e.g. example.com"
  type        = string
}

variable "bucket_name" {
  description = "S3 bucket name for the site files. Defaults to domain_name."
  type        = string
  default     = null
}

variable "region" {
  description = "AWS region for the S3 bucket"
  type        = string
  default     = "eu-west-2"
}

variable "github_repository" {
  description = "GitHub repository (owner/name) whose main branch may deploy the site"
  type        = string
  default     = "glsdown/sophies-snacks"
}

variable "github_subject_prefix" {
  description = "The repository's OIDC subject prefix when it uses immutable subject claims. See: gh api repos/OWNER/NAME/actions/oidc/customization/sub"
  type        = string
  default     = "repo:glsdown@52132406/sophies-snacks@1492106869"
}

variable "create_github_oidc_provider" {
  description = "Create the account's GitHub OIDC provider. Set to false if the account already has one."
  type        = bool
  default     = true
}

variable "budget_alert_email" {
  description = "Email address that receives the cost budget alerts"
  type        = string
}
