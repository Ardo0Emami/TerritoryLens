# Partial configuration: bucket/key/region come from `terraform init -backend-config=...` at apply time.
# Validation uses `init -backend=false`, so no state and no credentials are touched.
terraform {
  backend "s3" {}
}
