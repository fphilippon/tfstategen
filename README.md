# tfstategen

[![Tests on main](https://github.com/fphilippon/tfstategen/actions/workflows/tests.yml/badge.svg?branch=main&event=push)](https://github.com/fphilippon/tfstategen/actions/workflows/tests.yml?query=branch%3Amain+event%3Apush)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)

Rebuild lost Terraform state from your configuration and the infrastructure that already exists. tfstategen discovers or imports resource IDs into a local candidate state file, even when the original backend is unavailable.

## Quick start

### 1. Install

You need Python 3.10+ and Terraform 1.4+ on your `PATH`.

```sh
git clone https://github.com/fphilippon/tfstategen.git
cd tfstategen
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

### 2. Try recovery without cloud credentials

The demo uses Terraform's built-in `terraform_data` resource and includes import IDs for one root resource and two module instances.

```sh
demo="$(mktemp -d)"
cp -R examples/local/. "$demo/"
tfstategen recover --config-dir "$demo" \
  --imports "$demo/imports.json" \
  --var-file "$demo/labels.tfvars.example" \
  --verify
terraform -chdir="$demo" state list -state=recovered.tfstate
```

Expected output from `terraform state list`

```text
terraform_data.root
module.marker["blue"].terraform_data.this
module.marker["green"].terraform_data.this
```

### 3. Recover your own stack

Use the Terraform root module, variable values, workspace, and provider credentials for the existing deployment. Keep its `.terraform.lock.hcl` when available.

```sh
tfstategen recover --config-dir /path/to/infra --verify
```

`--verify` reconstructs root outputs and runs a refreshed plan. tfstategen writes `/path/to/infra/recovered.tfstate` and protects existing state files from being overwritten.

| Exit code | Result |
| --- | --- |
| `0` | The candidate was saved and the plan proposed no changes. |
| `2` | The candidate was saved. Review the proposed changes before restoring. |
| `1` | Recovery or verification failed before publication. |

## Automatic and manual import IDs

tfstategen can derive import IDs for [69 resource types](tfstategen/catalog.py) across AWS, Google Cloud, and Azure. It can use an S3 bucket's configured name or build a full Google Cloud or Azure ID when the project or subscription is known. Resources such as AWS VPCs still use a provider lookup to find their assigned IDs. The CLI reports these paths as `Derived` and `Discovered`. Terraform reads the existing objects during import in both cases.

The [lookup catalog](tfstategen/catalog.py) covers 77 AWS, Google Cloud, and Azure resource types. Automatic recovery supports nested modules, `count`, and `for_each`. Supply explicit IDs for resources without a supported derivation or a unique lookup match.

Save the full Terraform addresses and provider import IDs in `imports.local.json`.

```json
[
  {"address": "aws_s3_bucket_versioning.logs", "id": "existing-logs-bucket"}
]
```

```sh
tfstategen recover --config-dir /path/to/infra \
  --imports imports.local.json --discover --verify
```

Explicit IDs take precedence. With a manifest, `--discover` enables derivation and lookup for the remaining resources. Omit it to import only the manifest entries. Terraform 1.5+ enables targeted import plans when unknown instance keys block recovery. If resource matching is still unresolved, generate a report and draft import IDs from a supplied inventory. [Reconciliation guide](examples/README.md#reconcile-unresolved-resources)

| Option | Use it when |
| --- | --- |
| `--var-file FILE` | The deployment uses explicit variable files. Repeat as needed. |
| `--workspace NAME` | The deployment uses a named workspace. Defaults to `TF_WORKSPACE` or `default`. |
| `--project-dir DIR` | Local module or file paths extend outside the root module. |
| `--output FILE` | You want to save the candidate at a different path. |

Terraform also loads automatic variable files and `TF_VAR_*` environment variables.

## Save and resume a recovery

1. Start a recovery with a checkpoint. This also enables verification.

   ```sh
   tfstategen recover --config-dir /path/to/infra \
     --recovery-report recovery-report.json
   ```

2. Review the JSON report. Each resource is keyed by its Terraform address and shows its proposed import ID, source (`derived`, `discovered`, or `manual`), and status. Ambiguous entries show candidate IDs when the provider supplies them. The `drift` field lists Terraform plan actions and changed attribute names. It is `null` before verification and empty after verification finds no changes. The report omits before and after values.

3. Supply reviewed IDs for unresolved or ambiguous resources and resume.

   ```sh
   tfstategen recover --config-dir /path/to/infra \
     --resume recovery-report.json --imports imports.local.json
   ```

Use the same workspace, variables, and provider accounts when resuming. tfstategen replays saved proposals and successful IDs into a fresh temporary state. It then retries automatic matching if discovery was enabled in the original run or you pass `--discover`. Manifest IDs override saved proposals. Use a fresh `--output` path if a previous attempt published a candidate. Keep the report private because it contains infrastructure identifiers.

## Review and restore

Inspect the addresses with `terraform state list -state=/path/to/infra/recovered.tfstate`. If verification reports proposed changes, review a refreshed plan against the candidate in a local-backend copy of the deployment.

Pause Terraform jobs and confirm the destination workspace and state key before restoring. For a local backend, put the verified candidate at the workspace's missing state path. For a remote backend, follow its recovery procedure once it is available. Keep the candidate private because state can contain secrets. [Terraform state push reference](https://developer.hashicorp.com/terraform/cli/commands/state/push)

Imports recover what providers can read. Historical lineage, serial history, and write-only values depend on the original state or deployment records.

## Examples and tests

- [Cloud examples](examples/README.md#cloud-examples) walk through AWS, Google Cloud, and Azure recovery. Their mock smoke tests cover checkpoints, resumed recovery, and drift on all three clouds.
- [Large AWS stack](examples/README.md#large-aws-stack-with-moto) recovers 22 linked resource instances without a manifest, verifies a no-change plan, and detects deliberate drift.

| Run | Command |
| --- | --- |
| Local tests | `python3 -m unittest discover -s tests -v` |
| Full AWS, GCP, and Azure mock suite | `sh tests/test_cloud_examples.sh` |
| Large AWS stack only | `sh tests/test_cloud_examples.sh --aws-stack` |

The cloud suite uses Podman and pinned Terraform providers. It runs in an isolated container with fake credentials and verifies each of the 77 discovery rules with a refreshed plan. [GitHub Actions](https://github.com/fphilippon/tfstategen/actions/workflows/tests.yml)

## License

[Apache License 2.0](LICENSE)
