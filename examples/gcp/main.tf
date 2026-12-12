terraform {
  required_version = ">= 1.4"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "6.46.0"
    }
  }
}

variable "project_id" {
  type = string
}

variable "bucket_name" {
  type = string
}

variable "bucket_location" {
  type = string
}

provider "google" {
  project = var.project_id
}

resource "google_storage_bucket" "existing" {
  name     = var.bucket_name
  location = var.bucket_location
}
