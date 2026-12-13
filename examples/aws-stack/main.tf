terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "5.100.0"
    }
  }
}

variable "ami_id" {
  type = string
}

provider "aws" {
  region = "eu-west-1"
}

locals {
  stack = "tfstategen-stack"
  tags  = { Environment = "test", Stack = local.stack }
  subnets = {
    app_a = { cidr = "10.52.10.0/24", zone = "eu-west-1a" }
    app_b = { cidr = "10.52.20.0/24", zone = "eu-west-1b" }
    data  = { cidr = "10.52.30.0/24", zone = "eu-west-1c" }
  }
  workers = toset(["app_a", "app_b"])
}

resource "aws_vpc" "main" {
  cidr_block           = "10.52.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(local.tags, { Name = local.stack })
}

resource "aws_subnet" "private" {
  for_each = local.subnets

  vpc_id                  = aws_vpc.main.id
  cidr_block              = each.value.cidr
  availability_zone       = each.value.zone
  map_public_ip_on_launch = false
  tags                    = merge(local.tags, { Name = "${local.stack}-${each.key}" })
}

resource "aws_security_group" "workers" {
  name        = "${local.stack}-workers"
  description = "Private workers"
  vpc_id      = aws_vpc.main.id
  tags        = local.tags

  dynamic "ingress" {
    for_each = { api = 8443, metrics = 9100 }
    content {
      description = ingress.key
      protocol    = "tcp"
      from_port   = ingress.value
      to_port     = ingress.value
      cidr_blocks = [aws_vpc.main.cidr_block]
    }
  }

  egress {
    protocol    = "-1"
    from_port   = 0
    to_port     = 0
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_instance" "worker" {
  for_each = local.workers

  ami                         = var.ami_id
  instance_type               = "t3.micro"
  subnet_id                   = aws_subnet.private[each.key].id
  associate_public_ip_address = false
  vpc_security_group_ids      = [aws_security_group.workers.id]
  iam_instance_profile        = aws_iam_instance_profile.worker.name
  tags                        = merge(local.tags, { Name = "${local.stack}-worker-${each.key}" })

  root_block_device {
    volume_type           = "gp3"
    volume_size           = 16
    encrypted             = true
    delete_on_termination = true
  }

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required"
  }
}

resource "aws_iam_role" "worker" {
  name                 = "${local.stack}-worker"
  max_session_duration = 7200
  tags                 = local.tags
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ec2.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_instance_profile" "worker" {
  name = "${local.stack}-worker"
  role = aws_iam_role.worker.name
  tags = local.tags
}

resource "aws_iam_policy" "artifact_read" {
  name        = "${local.stack}-artifact-read"
  description = "Read objects from the worker artifacts bucket"
  tags        = local.tags
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "s3:GetObject"
      Resource = "${aws_s3_bucket.artifacts.arn}/*"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "artifact_read" {
  role       = aws_iam_role.worker.name
  policy_arn = aws_iam_policy.artifact_read.arn
}

resource "aws_s3_bucket" "artifacts" {
  bucket = "${local.stack}-artifacts"
  tags   = local.tags
}

resource "aws_s3_bucket_versioning" "artifacts" {
  for_each = toset([aws_s3_bucket.artifacts.id])
  bucket   = each.key

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_sqs_queue" "dead_letter" {
  name                      = "${local.stack}-dead-letter"
  message_retention_seconds = 604800
  tags                      = local.tags
}

resource "aws_sqs_queue" "jobs" {
  name                       = "${local.stack}-jobs"
  visibility_timeout_seconds = 120
  receive_wait_time_seconds  = 10
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dead_letter.arn
    maxReceiveCount     = 4
  })
  tags = local.tags
}

resource "aws_dynamodb_table" "jobs" {
  name             = "${local.stack}-jobs"
  billing_mode     = "PAY_PER_REQUEST"
  hash_key         = "tenant_id"
  range_key        = "job_id"
  stream_enabled   = true
  stream_view_type = "NEW_AND_OLD_IMAGES"
  tags             = local.tags

  attribute {
    name = "tenant_id"
    type = "S"
  }
  attribute {
    name = "job_id"
    type = "S"
  }
  attribute {
    name = "status"
    type = "S"
  }
  global_secondary_index {
    name               = "by-status"
    hash_key           = "status"
    range_key          = "job_id"
    projection_type    = "INCLUDE"
    non_key_attributes = ["payload"]
  }
  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

resource "aws_cloudwatch_log_group" "worker" {
  count = 3

  name              = "/${local.stack}/worker-${count.index}"
  retention_in_days = 30
  tags              = local.tags
}

output "worker_ids" {
  value = { for name, worker in aws_instance.worker : name => worker.id }
}

output "job_queue_url" {
  value = aws_sqs_queue.jobs.url
}
