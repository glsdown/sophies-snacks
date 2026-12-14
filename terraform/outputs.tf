output "bucket_name" {
  description = "S3 bucket that deploy.sh syncs site/ to"
  value       = aws_s3_bucket.site.id
}

output "distribution_id" {
  description = "CloudFront distribution that deploy.sh invalidates"
  value       = aws_cloudfront_distribution.site.id
}

output "github_deploy_role_arn" {
  description = "IAM role the GitHub Actions deploy workflow assumes"
  value       = aws_iam_role.github_deploy.arn
}

output "site_url" {
  value = "https://${var.domain_name}"
}
