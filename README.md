# tfstategen

Rebuild lost Terraform state from your configuration and existing cloud resources. tfstategen writes a local candidate state file, even when the original backend is unavailable.

## Quick start

Use Python 3.10+ and Terraform 1.4+ on your PATH. Have the deployment's Terraform configuration, variables, and provider credentials ready. Use credentials scoped to the required reads and keep the original provider lock file if you have it.

Run this from the tfstategen checkout with the path to your Terraform root module.

```sh
python3 -m tfstategen recover --config-dir /path/to/infra --verify
```

The command writes `/path/to/infra/recovered.tfstate` and refuses to overwrite an existing file. With `--verify`, it reconstructs root outputs and runs a normal refreshed plan in the isolated local backend. Exit 0 means no changes. Exit 2 means the candidate was saved and the plan proposed changes. A verification error exits 1 before publication. Omit `--verify` to export the imports without running a final plan.

Automatic discovery covers 77 AWS, Google Cloud, and Azure resource types in root and nested modules, including `count` and `for_each`. Coverage includes networking, IAM, storage, databases, and selected compute services. [Lookup catalog](tfstategen/catalog.py) · [Cloud examples](examples/README.md#cloud-examples) · [Try it without cloud credentials](examples/README.md#local-state-loss)

To install the `tfstategen` command, run `python -m pip install .` in a virtual environment.

## Add manual import IDs

Save addresses and provider import IDs for resources that need an explicit match in `imports.local.json`. Use the full instance address for indexed resources. [Terraform import reference](https://developer.hashicorp.com/terraform/cli/commands/import)

```json
[
  {"address": "aws_s3_bucket_versioning.logs", "id": "existing-logs-bucket"}
]
```

```sh
python3 -m tfstategen recover --config-dir /path/to/infra \
  --imports imports.local.json --discover --verify
```

Explicit IDs take precedence. tfstategen retries imports when their prerequisites become available, so a resource listed in the manifest can depend on an automatically discovered resource. Terraform 1.5+ enables targeted import plans for dependencies that block `count` or `for_each` expansion. Omit `--discover` to recover just the manifest entries.

## Reconcile unresolved resources

Add `--reconciliation-report unresolved.json` to a recovery command to save unresolved addresses and matching hints. Then supply an inventory with confirmed import IDs. The inventory can use a `resources` array with `terraform_type`, `name`, and `import_id` fields, including records from TerraMig. [TerraMig](https://github.com/fphilippon/TerraMig)

```sh
python3 -m tfstategen reconcile --report unresolved.json \
  --inventory inventory.json --output suggested-imports.json
```

Reconciliation drafts import entries from exact inventory matches. To ask an authenticated AI CLI to review shortlisted candidates, add `--ai-command 'codex exec --ephemeral --sandbox read-only --skip-git-repo-check -'`. The command receives resource addresses and names, and can select only supplied candidates. Review the draft, merge it into your manifest, and rerun recovery.

## Common options

| Option | When to use it |
|---|---|
| `--project-dir DIR` | Relative module or file paths leave the root module. Choose a directory that contains both. |
| `--var-file FILE` | The deployment uses explicit variable files. Repeat the flag as needed. |
| `--workspace NAME` | The deployment uses a named workspace. Defaults to `TF_WORKSPACE` if set, otherwise `default`. |
| `--output FILE` | Write the candidate to a different path. |

Terraform also loads automatic variable files and `TF_VAR_*` environment variables. CLI paths are relative to the directory you run the command from.

## Restore the candidate state

List the recovered addresses before handing the candidate back to the deployment.

```sh
terraform state list -state=/path/to/infra/recovered.tfstate
```

Review any proposed changes with the deployment's configuration, workspace, and inputs. Keep the candidate private because Terraform state can contain secrets.

Pause Terraform jobs while restoring. For a local backend, place the verified candidate at the selected workspace's missing state path. For a remote backend, wait until the backend is available, initialize it, confirm the destination workspace and state key, and follow its recovery procedure. For a confirmed empty destination, Terraform can push the candidate with `terraform state push /path/to/infra/recovered.tfstate`. Stop to investigate if Terraform reports a lineage or serial conflict. [Terraform state push reference](https://developer.hashicorp.com/terraform/cli/commands/state/push)

## Remaining gaps

- **Discovery coverage.** Each rule requires a unique match through the configured provider. Supply explicit IDs for types outside the catalog, ambiguous identities, or unsupported legacy child provider configurations. For cross-account S3 access, verify the bucket with the known owner using `aws s3api head-bucket --bucket BUCKET --expected-bucket-owner ACCOUNT_ID`. [AWS HeadBucket reference](https://docs.aws.amazon.com/cli/latest/reference/s3api/head-bucket.html)
- **Import ordering.** When Terraform cannot expand instance keys, the reconciliation report can identify ready prerequisites that need manual IDs. Identities Terraform cannot evaluate from recovered prerequisites and deployment inputs still need operator input.
- **State history.** Imports reconstruct what the providers return. Historical lineage, serial history, and write-only values depend on the original state or deployment records.

## Tests

```sh
python3 -m unittest discover -s tests -v
sh tests/test_cloud_examples.sh
```

The first command needs no cloud credentials or provider downloads. The cloud suite uses Podman and pinned provider binaries. The catalog matrix starts with an empty state for each of the 77 rules, checks the discovered import ID and resulting state, and requires a refreshed no-change plan. The suite also runs the root, nested, and mixed scenarios. Both suites run in GitHub Actions.

To run part of the catalog matrix, pass `--cloud aws`, `--cloud gcp`, `--cloud azure`, or specific Terraform resource types to the script. The Lambda, DB instance, and Secrets Manager fixtures use narrowly scoped lifecycle rules for deployment settings their provider read APIs cannot recover.

For a live read-only smoke test, prepare one of the cloud examples and run `sh tests/test_live_examples.sh aws`, `gcp`, or `azure` with that example's inputs and credentials. CI uses the mocks. [Example guide](examples/README.md#cloud-examples)
