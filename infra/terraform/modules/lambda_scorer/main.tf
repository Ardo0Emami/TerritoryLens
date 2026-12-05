variable "name" { type = string }
variable "zip_path" {
  type        = string
  description = "Output of scripts/build_lambda.py (stdlib + tl_decision only)."
}
variable "reserved_concurrency" {
  type        = number
  default     = 20
  description = "Doc 11: 20. New accounts have a low concurrency quota: lower it, or -1 to disable."
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "this" {
  name               = "${var.name}-lambda"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "logs" {
  role       = aws_iam_role.this.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_cloudwatch_log_group" "this" {
  name              = "/aws/lambda/${var.name}"
  retention_in_days = 14
}

# No VPC, no environment variables, no secrets: the handler is pure compute.
resource "aws_lambda_function" "this" {
  function_name                  = var.name
  role                           = aws_iam_role.this.arn
  runtime                        = "python3.12"
  handler                        = "tl_scoring_lambda.handler.lambda_handler"
  filename                       = var.zip_path
  source_code_hash               = filebase64sha256(var.zip_path)
  timeout                        = 3
  memory_size                    = 512
  publish                        = true
  reserved_concurrent_executions = var.reserved_concurrency
  depends_on                     = [aws_cloudwatch_log_group.this, aws_iam_role_policy_attachment.logs]
}

# Created at the first version; afterwards scripts/release_lambda.py owns the alias target.
resource "aws_lambda_alias" "live" {
  name             = "live"
  function_name    = aws_lambda_function.this.function_name
  function_version = aws_lambda_function.this.version
  lifecycle { ignore_changes = [function_version, description] }
}

output "function_name" { value = aws_lambda_function.this.function_name }
output "function_arn" { value = aws_lambda_function.this.arn }
output "alias_arn" { value = aws_lambda_alias.live.arn }
