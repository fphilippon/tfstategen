# tfstategen

tfstategen rebuilds a local candidate Terraform state from existing infrastructure when the deployment state is lost or unavailable. The project is a Python 3.10+ CLI for Terraform 1.4+. AWS, Google Cloud, and Azure are the main targets.

## Recovery

- Keep the deployment's Terraform configuration, workspace, input variables, and provider lock file available to recovery. Run Terraform in a temporary project copy with a local backend.
- Derive import IDs only from known values and documented provider formats. Use provider-backed lookups for the remaining resources. Preserve full instance addresses, including module and resource keys. Explicit manifest IDs take precedence.
- Retry dependencies as their identities become available. Terraform 1.5+ can recover prerequisites from targeted import plans when unknown keys block normal imports.
- Treat reconciliation output as a draft for review. Match identities within their provider scope and require explicit input when the evidence is ambiguous.
- Publish a complete candidate atomically and protect an existing destination. `recover --verify` writes root outputs using an isolated refresh-only plan and checks a normal refreshed plan. Exit 2 means the candidate was saved with proposed changes for review.
- Keep state, plans, credentials, and deployment variable files out of source control. Recovery must never apply a normal infrastructure plan or write to a remote state backend.

## Code and tests

- `tfstategen/recovery.py` handles Terraform orchestration, instance discovery, ordering, and verification.
- `tfstategen/catalog.py` holds discovery rules. Each new rule needs a corresponding fixture in `tests/catalog_aws.py`, `tests/catalog_gcp.py`, or `tests/catalog_azure.py`. Assert both the import ID and Terraform's canonical state ID when they differ.
- `tfstategen/reconcile.py` drafts manual imports from supplied inventory. The optional AI command can select shortlisted inventory objects.
- Run `python3 -m unittest discover -s tests -v` and `terraform fmt -check -recursive examples`.
- Run `sh tests/test_cloud_examples.sh` for authentic pinned providers against local cloud mocks. Use `--aws-stack` for the large Moto fixture. Use `--cloud aws`, `--cloud gcp`, `--cloud azure`, or pass specific Terraform resource types to narrow the catalog matrix.
- Run `sh tests/test_live_examples.sh CLOUD` only with a prepared existing test resource and its provider credentials. The examples describe the required inputs.
