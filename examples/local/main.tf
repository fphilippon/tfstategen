terraform {
  required_version = ">= 1.4"
}

variable "labels" {
  type = set(string)
}

resource "terraform_data" "root" {}

module "marker" {
  source   = "./modules/marker"
  for_each = var.labels
}
