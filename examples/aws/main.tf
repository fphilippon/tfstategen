terraform {
  required_version = ">= 1.4"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "5.100.0"
    }
  }
}

variable "region" {
  type = string
}

variable "bucket_name" {
  type = string
}

provider "aws" {
  region = var.region
}

resource "aws_s3_bucket" "existing" {
  bucket = var.bucket_name
}
