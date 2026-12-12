terraform {
  required_version = ">= 1.4"

  backend "http" {
    address = "http://127.0.0.1:1/unreachable-state"
  }
}

variable "labels" {
  type = set(string)
}

resource "terraform_data" "marker" {
  for_each = terraform.workspace == "production" ? var.labels : toset([])
}
