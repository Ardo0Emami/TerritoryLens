variable "name" { type = string }
variable "kms_key_arn" { type = string }

resource "aws_sqs_queue" "dlq" {
  name                      = "${var.name}-import-dlq"
  message_retention_seconds = 1209600 # 14 days
  kms_master_key_id         = var.kms_key_arn
}

resource "aws_sqs_queue" "import" {
  name                       = "${var.name}-import"
  visibility_timeout_seconds = 300 # tl_worker.importer.VISIBILITY_S
  kms_master_key_id          = var.kms_key_arn
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = 5 # tl_worker.importer.MAX_RECEIVES
  })
}

output "import_url" { value = aws_sqs_queue.import.url }
output "import_arn" { value = aws_sqs_queue.import.arn }
output "dlq_url" { value = aws_sqs_queue.dlq.url }
output "dlq_arn" { value = aws_sqs_queue.dlq.arn }
