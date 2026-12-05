terraform {
  required_version = ">= 1.9"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.90"
    }
  }
}

# Mandatory tags (tl:disposable=true, tl:owner, tl:expiry) reach every resource via default_tags.
module "guard" {
  source   = "../../modules/guard"
  env_name = var.env_name
  owner    = var.owner
  expiry   = var.expiry
}

provider "aws" {
  region = var.region
  default_tags {
    tags = module.guard.tags
  }
}

data "aws_availability_zones" "this" {
  state = "available"
}
data "aws_caller_identity" "this" {}

locals {
  name = "tl-${var.env_name}"
  azs  = slice(data.aws_availability_zones.this.names, 0, 2)
}

resource "aws_kms_key" "this" {
  description             = "${local.name} data key"
  enable_key_rotation     = true
  deletion_window_in_days = 7
}

module "network" {
  source = "../../modules/network"
  name   = local.name
  azs    = local.azs
}

module "eks" {
  source              = "../../modules/eks"
  name                = local.name
  subnet_ids          = module.network.private_subnet_ids
  public_access_cidrs = var.eks_public_access_cidrs
}

module "ecr" {
  source       = "../../modules/ecr"
  force_delete = true
}

module "rds" {
  source                   = "../../modules/rds"
  name                     = local.name
  vpc_id                   = module.network.vpc_id
  subnet_ids               = module.network.private_subnet_ids
  client_security_group_id = module.eks.cluster_security_group_id
  kms_key_arn              = aws_kms_key.this.arn
  deletion_protection      = false # disposable only
}

module "queues" {
  source      = "../../modules/queues"
  name        = local.name
  kms_key_arn = aws_kms_key.this.arn
}

module "artifacts" {
  source        = "../../modules/artifact_bucket"
  name          = "${local.name}-artifacts-${data.aws_caller_identity.this.account_id}"
  kms_key_arn   = aws_kms_key.this.arn
  force_destroy = true
}

module "scorer" {
  source               = "../../modules/lambda_scorer"
  name                 = "${local.name}-scorer"
  zip_path             = var.scorer_zip_path
  reserved_concurrency = var.lambda_reserved_concurrency
}

# Least privilege, no wildcard actions; resources are exact ARNs or prefixes inside one bucket.
data "aws_iam_policy_document" "api" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [module.scorer.alias_arn]
  }
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [module.rds.master_secret_arn]
  }
  statement {
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.this.arn]
  }
}

data "aws_iam_policy_document" "worker" {
  statement {
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:SendMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [module.queues.import_arn, module.queues.dlq_arn]
  }
  statement {
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${module.artifacts.arn}/staging/*"]
  }
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [module.rds.master_secret_arn]
  }
  statement {
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.this.arn]
  }
}

data "aws_iam_policy_document" "batch" {
  statement {
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${module.artifacts.arn}/tenant=*", "${module.artifacts.arn}/staging/*"]
  }
  statement {
    actions   = ["s3:ListBucket"]
    resources = [module.artifacts.arn]
  }
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [module.rds.master_secret_arn]
  }
  statement {
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.this.arn]
  }
}

module "irsa" {
  source            = "../../modules/iam_irsa"
  for_each          = { "tl-api" = data.aws_iam_policy_document.api.json, "tl-worker" = data.aws_iam_policy_document.worker.json, "tl-batch" = data.aws_iam_policy_document.batch.json }
  name              = "${local.name}-${each.key}"
  oidc_provider_arn = module.eks.oidc_provider_arn
  oidc_issuer       = module.eks.oidc_issuer
  namespace         = var.namespace
  service_account   = each.key
  policy_json       = each.value
}

output "irsa_role_arns" { value = { for k, m in module.irsa : k => m.role_arn } }
output "ecr_repository_urls" { value = module.ecr.repository_urls }
output "scorer_alias_arn" { value = module.scorer.alias_arn }
output "scorer_function_name" { value = module.scorer.function_name }
output "queue_urls" { value = { import = module.queues.import_url, dlq = module.queues.dlq_url } }
output "artifact_bucket" { value = module.artifacts.name }
output "rds_endpoint" { value = module.rds.endpoint }
output "rds_secret_arn" { value = module.rds.master_secret_arn }
output "cluster_name" { value = module.eks.cluster_name }
