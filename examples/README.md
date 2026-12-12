# Recovery examples

Run these commands from the repository root. They use `python3 -m tfstategen` directly from the checkout.

## Local state loss

This example uses Terraform's built-in `terraform_data` resource at a root address and two keyed module addresses. The manifest contains fixed demo IDs. The integration suite also captures Terraform-generated IDs, deletes the original state, and verifies that the recovered state retains those IDs and produces a no-change plan.

```sh
demo="$(mktemp -d)"
cp -R examples/local/. "$demo/"
python3 -m tfstategen recover \
  --config-dir "$demo" \
  --imports "$demo/imports.json" \
  --var-file "$demo/labels.tfvars.example" \
  --output "$demo/terraform.tfstate" --verify
terraform -chdir="$demo" init -input=false
terraform -chdir="$demo" state list
terraform -chdir="$demo" plan -detailed-exitcode -var-file=labels.tfvars.example
```

Expected addresses are `terraform_data.root`, `module.marker["blue"].terraform_data.this`, and `module.marker["green"].terraform_data.this`. The plan exits with code 0.

## Unavailable backend

The root module points to an unreachable HTTP state endpoint. The recovery command uses the selected workspace and automatically loads `terraform.auto.tfvars` from the configuration.

```sh
demo="$(mktemp -d)"
cp -R examples/offline-backend/. "$demo/"
cp "$demo/terraform.auto.tfvars.example" "$demo/terraform.auto.tfvars"
python3 -m tfstategen recover \
  --config-dir "$demo" \
  --imports "$demo/imports.json" \
  --workspace production --verify
check_dir="$(mktemp -d)"
terraform -chdir="$check_dir" state list -state="$demo/recovered.tfstate"
rmdir "$check_dir"
```

Expected address is `terraform_data.marker["production"]`.

## Cloud examples

Use an existing resource and authenticate for the account, project, or subscription that owns it. Set the same Terraform variables as the existing deployment. tfstategen reads the object through the configured provider and derives its import ID from the lookup. These samples pin provider versions for reproducibility.

### AWS S3 bucket

Select an AWS profile or use your normal AWS provider credentials. Set the bucket's actual region and name.

```sh
export AWS_PROFILE=my-profile
export TF_VAR_region=eu-west-1
export TF_VAR_bucket_name=my-existing-bucket
```

The expected address is `aws_s3_bucket.existing` and the import ID is the bucket name. Separate Terraform resources such as bucket policies need explicit import entries. [AWS S3 bucket import](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/s3_bucket)

### Google Cloud Storage bucket

Provide Application Default Credentials through your usual setup. For an interactive run you can use `gcloud auth application-default login`. Set the project ID, bucket name, and actual bucket location.

```sh
export TF_VAR_project_id=my-project-id
export TF_VAR_bucket_name=my-existing-bucket
export TF_VAR_bucket_location=EU
```

The expected address is `google_storage_bucket.existing` and its import ID is `my-project-id/my-existing-bucket`. [Google Cloud import guide](https://docs.cloud.google.com/docs/terraform/resource-management/import)

### Azure resource group

Authenticate using Azure CLI or your usual AzureRM credentials. Set the owning subscription ID and the resource group's existing name and location. The sample config disables resource provider auto-registration.

```sh
az login
export TF_VAR_subscription_id=00000000-0000-0000-0000-000000000000
export TF_VAR_resource_group_name=existing-rg
export TF_VAR_location=westeurope
```

The expected address is `azurerm_resource_group.existing`. Azure returns the full `/subscriptions/<subscription-id>/resourceGroups/<group-name>` ID. [AzureRM resource group import](https://registry.terraform.io/providers/hashicorp/azurerm/latest/docs/resources/resource_group)

### Run the cloud recovery

Set `cloud` to the example you prepared. The smoke test copies the example to a temporary directory, discovers the existing resource, verifies the candidate with a refreshed plan, and checks its address. Pass `--var-file FILE` if you keep the example inputs in a file.

```sh
cloud=aws
sh tests/test_live_examples.sh "$cloud"
```

To keep and inspect the candidate, run `python3 -m tfstategen recover --config-dir "examples/$cloud" --verify`. It exits 0 for no changes, 2 for proposed changes, or 1 for an error.

The same recovery command discovers supported resources inside nested modules, including indexed addresses such as `module.tenant["west"].module.shard[0].aws_s3_bucket.keyed["logs"]`. Configure providers in the root module and let child modules inherit them or pass aliases through the module's `providers` map.

For a mixed stack, add `--imports path/to/imports.local.json --discover` to the recovery command. Use the manifest for resources such as S3 bucket versioning or an Azure management lock. The recovery retries dependent imports after resolving their prerequisites.

Run `sh tests/test_cloud_examples.sh` for the pinned provider schema checks and mocked recoveries. The suite covers all catalog rules and stacks with dependencies such as an Azure virtual network that needs its resource group.
