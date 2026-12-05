# One role per Kubernetes service account, trusted only for that exact subject.
variable "name" { type = string }
variable "oidc_provider_arn" { type = string }
variable "oidc_issuer" {
  type        = string
  description = "Issuer host/path without https://"
}
variable "namespace" { type = string }
variable "service_account" { type = string }
variable "policy_json" {
  type        = string
  description = "Least-privilege policy; no wildcard actions or resources."
}

data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [var.oidc_provider_arn]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_issuer}:sub"
      values   = ["system:serviceaccount:${var.namespace}:${var.service_account}"]
    }
    condition {
      test     = "StringEquals"
      variable = "${var.oidc_issuer}:aud"
      values   = ["sts.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = var.name
  assume_role_policy = data.aws_iam_policy_document.trust.json
}

resource "aws_iam_role_policy" "this" {
  name   = var.name
  role   = aws_iam_role.this.id
  policy = var.policy_json
}

output "role_arn" { value = aws_iam_role.this.arn }
