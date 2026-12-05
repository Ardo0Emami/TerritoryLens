variable "region" {
  type    = string
  default = "us-east-1"
}
variable "env_name" {
  type        = string
  description = "Short unique name; also the Terraform workspace and TL_DESTROY_APPROVED value."
}
variable "owner" {
  type        = string
  description = "Person responsible for this environment (tag tl:owner)."
}
variable "expiry" {
  type        = string
  description = "YYYY-MM-DD after which the environment must be destroyed (tag tl:expiry)."
}
variable "scorer_zip_path" {
  type        = string
  default     = "../../../../dist/scoring_lambda.zip"
  description = "Output of `make build-lambda`."
}
variable "eks_public_access_cidrs" {
  type        = list(string)
  description = "CIDRs allowed to reach the EKS public endpoint (no default: choose explicitly)."
}
variable "lambda_reserved_concurrency" {
  type    = number
  default = 20
}
variable "namespace" {
  type    = string
  default = "territorylens"
}
