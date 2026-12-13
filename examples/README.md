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

## Large AWS stack with Moto

```sh
sh tests/test_cloud_examples.sh --aws-stack
```

The [stack's main.tf](aws-stack/main.tf) configures private subnets, EC2 workers with encrypted volumes and IMDSv2, IAM policies and instance profiles, S3 bucket settings, SQS dead-letter routing, DynamoDB indexes and TTL, and log groups with retention. It uses resource references, dynamic blocks, `count`, and `for_each`.

The [test](../tests/aws_stack_recovery.py) seeds existing objects with boto3 and runs `recover --verify` without a state file or import manifest. Recovery derives 12 IDs, including the S3 bucket settings and IAM role policy attachment. It discovers the other 10 through Moto, including the VPC, EC2 instances, and SQS queues. The test checks every recovered address and ID, the root outputs, and a refreshed plan that exits 0. It then changes the queue visibility timeout in Moto and checks that a refreshed plan exits 2, proposes only that update, and preserves both the candidate and the queue's current setting.

To adapt the test for your own configuration, copy your Terraform root and provider lock file to a test fixture. Seed Moto independently with the names, attributes, and relationships described by your Terraform inputs. Pass fixture-generated inputs, such as the AMI ID, and supply explicit import IDs for types outside the discovery catalog. Route each AWS service to Moto using the test provider override. This runner uses fake credentials and a container with external networking disabled during recovery. If a provider read is missing from Moto, extend the mock response for that API so the refreshed plan can check the corresponding configuration.

## Cloud examples

Use an existing resource and authenticate for the account, project, or subscription that owns it. Set the same Terraform variables as the existing deployment. tfstategen derives the import ID from the configuration when it can and looks it up through the provider otherwise. These samples pin provider versions for reproducibility.

### AWS S3 bucket

Select an AWS profile or use your normal AWS provider credentials. Set the bucket's actual region and name.

```sh
export AWS_PROFILE=my-profile
export TF_VAR_region=eu-west-1
export TF_VAR_bucket_name=my-existing-bucket
```

The expected address is `aws_s3_bucket.existing` and the import ID is the bucket name. Separate Terraform resources such as bucket policies need explicit import entries. [AWS S3 bucket import](https://registry.terraform.io/providers/hashicorp/aws/latest/docs/resources/s3_bucket)

For cross-account access, verify the bucket against the known owner with `aws s3api head-bucket --bucket BUCKET --expected-bucket-owner ACCOUNT_ID`. [AWS HeadBucket reference](https://docs.aws.amazon.com/cli/latest/reference/s3api/head-bucket.html)

### Google Cloud Storage bucket

Provide Application Default Credentials through your usual setup. For an interactive run you can use `gcloud auth application-default login`. Set the project ID, bucket name, and actual bucket location.

```sh
export TF_VAR_project_id=my-project-id
export TF_VAR_bucket_name=my-existing-bucket
export TF_VAR_bucket_location=EU
```

The expected address is `google_storage_bucket.existing` and its import ID is `my-project-id/my-existing-bucket`. [Google Cloud import guide](https://docs.cloud.google.com/docs/terraform/resource-management/import)

Recovery checks the bucket's owning project through the provider. For resources such as Compute Engine networks, it can derive the full import ID from an evaluated resource project or a literal provider project.

### Azure resource group

Authenticate using Azure CLI or your usual AzureRM credentials. Set the owning subscription ID and the resource group's existing name and location. The sample config disables resource provider auto-registration.

```sh
az login
export TF_VAR_subscription_id=00000000-0000-0000-0000-000000000000
export TF_VAR_resource_group_name=existing-rg
export TF_VAR_location=westeurope
```

The expected address is `azurerm_resource_group.existing`. Azure returns the full `/subscriptions/<subscription-id>/resourceGroups/<group-name>` ID. [AzureRM resource group import](https://registry.terraform.io/providers/hashicorp/azurerm/latest/docs/resources/resource_group)

Recovery can construct an ARM import ID when the resource names are known and the bound provider declares a literal `subscription_id`. With a provider subscription supplied through a variable or credentials, recovery uses the lookup through that provider.

### Run the cloud recovery

Set `cloud` to the example you prepared. The smoke test copies the example to a temporary directory, discovers the existing resource, verifies the candidate with a refreshed plan, and checks its address. Pass `--var-file FILE` if you keep the example inputs in a file.

```sh
cloud=aws
sh tests/test_live_examples.sh "$cloud"
```

To keep and inspect the candidate, run `python3 -m tfstategen recover --config-dir "examples/$cloud" --verify`. It exits 0 for no changes, 2 for proposed changes, or 1 for an error.

The same recovery command discovers supported resources inside nested modules, including indexed addresses such as `module.tenant["west"].module.shard[0].aws_s3_bucket.keyed["logs"]`. Configure providers in the root module and let child modules inherit them or pass aliases through the module's `providers` map. Legacy modules that declare their own provider configurations may need explicit IDs.

For a mixed stack, add `--imports path/to/imports.local.json --discover` to the recovery command. Use the manifest for resources such as an Azure management lock or when a matching ID needs an explicit override. Recovery can derive an S3 versioning import ID from the bucket name and retries dependent imports after recovering their prerequisites.

Run `sh tests/test_cloud_examples.sh` for the pinned provider schema checks and mocked recoveries. The suite covers all catalog rules and stacks with dependencies such as an Azure virtual network that needs its resource group.

Use `--cloud aws`, `--cloud gcp`, `--cloud azure`, or specific Terraform resource types to narrow the catalog matrix. CI splits the AWS catalog into three groups. Run `sh tests/test_cloud_examples.sh --cloud aws --shard 1 3` for the first group or `sh tests/test_cloud_examples.sh --smoke` for the cross-cloud smoke tests. The Lambda, DB instance, and Secrets Manager fixtures use narrowly scoped lifecycle rules for deployment settings their provider read APIs cannot recover.

## Reconcile unresolved resources

1. Add `--reconciliation-report unresolved.json` to your recovery command. If recovery is blocked, the report lists unresolved addresses and matching hints, including prerequisites Terraform can identify when instance keys are unknown.
2. Prepare `inventory.json` with confirmed IDs. Use a `resources` array with `terraform_type`, `name`, and `import_id` fields. The same format can hold records from [TerraMig](https://github.com/fphilippon/TerraMig).
3. Generate a draft, review the entries, and merge the confirmed matches into your import manifest.

```sh
tfstategen reconcile --report unresolved.json \
  --inventory inventory.json --output suggested-imports.json
```

By default, reconciliation drafts entries from exact inventory matches. To have an authenticated AI CLI review shortlisted candidates, add `--ai-command 'codex exec --ephemeral --sandbox read-only --skip-git-repo-check -'`. The command receives resource addresses and names and can select only supplied candidates. Review its draft before using it.
