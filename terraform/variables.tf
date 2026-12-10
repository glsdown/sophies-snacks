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

variable "budget_alert_email" {
  description = "Email address that receives the cost budget alerts"
  type        = string
}
