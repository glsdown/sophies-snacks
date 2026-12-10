#!/usr/bin/env bash
# Syncs site/ to S3 and invalidates the CloudFront cache.
# Bucket and distribution come from the Terraform outputs, or from the
# BUCKET and DISTRIBUTION_ID environment variables if set.
set -euo pipefail
cd "$(dirname "$0")"

BUCKET="${BUCKET:-$(terraform -chdir=terraform output -raw bucket_name)}"
DISTRIBUTION_ID="${DISTRIBUTION_ID:-$(terraform -chdir=terraform output -raw distribution_id)}"

aws s3 sync site/ "s3://${BUCKET}/" --delete --exclude ".DS_Store" --exclude "*.zip"
aws cloudfront create-invalidation \
  --distribution-id "${DISTRIBUTION_ID}" \
  --paths /index.html /products.json
