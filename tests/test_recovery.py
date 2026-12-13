import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from tfstategen.catalog import IMPORT_IDS
from tfstategen.recovery import RecoveryError, derive_import_id, load_imports, publish_state


REPOSITORY = Path(__file__).resolve().parents[1]
EXAMPLES = REPOSITORY / "examples"
TERRAFORM = shutil.which("terraform")


class ImportIDTests(unittest.TestCase):
    def test_s3_import_id_respects_the_expected_owner(self):
        rule = IMPORT_IDS["aws_s3_bucket_versioning"]
        bucket = {"bucket": "existing-logs"}
        self.assertEqual(rule.derive(bucket, {}), "existing-logs")
        self.assertEqual(rule.derive({**bucket, "expected_bucket_owner": "123456789012"}, {}),
                         "existing-logs,123456789012")
        self.assertIsNone(rule.derive(bucket, {"expected_bucket_owner": True}))
        self.assertIsNone(rule.derive(bucket, {"bucket": True}))

    def test_iam_attachment_requires_both_identity_fields(self):
        rule = IMPORT_IDS["aws_iam_role_policy_attachment"]
        policy = "arn:aws:iam::123456789012:policy/artifacts"
        self.assertIsNone(rule.derive({"role": "worker"}, {}))
        self.assertEqual(rule.derive({"role": "worker", "policy_arn": policy}, {}), f"worker/{policy}")

    def test_google_project_from_resource_takes_precedence_over_provider(self):
        rule = IMPORT_IDS["google_compute_network"]
        provider = {"expressions": {"project": {"constant_value": "default-project"}}}
        values = {"name": "worker-network", "project": "resource-project"}
        self.assertEqual(derive_import_id(rule, values, {}, {}, provider),
                         "projects/resource-project/global/networks/worker-network")
        declaration = {"expressions": {"project": {"references": ["var.project"]}}}
        self.assertIsNone(derive_import_id(rule, {"name": "worker-network"}, {"project": True},
                                          declaration, provider))

    def test_azure_subscription_requires_a_known_provider_scope(self):
        rule = IMPORT_IDS["azurerm_subnet"]
        subnet = {"resource_group_name": "workers", "virtual_network_name": "private", "name": "backend"}
        subscription = "11111111-1111-4111-8111-111111111111"
        provider = {"expressions": {"subscription_id": {"constant_value": subscription}}}
        self.assertEqual(derive_import_id(rule, subnet, {}, {}, provider),
                         f"/subscriptions/{subscription}/resourceGroups/workers/providers/"
                         "Microsoft.Network/virtualNetworks/private/subnets/backend")
        provider["expressions"]["subscription_id"] = {"references": ["var.subscription"]}
        self.assertIsNone(derive_import_id(rule, subnet, {}, {}, provider))


class ManifestTests(unittest.TestCase):
    def test_requires_valid_entries_and_unique_addresses(self):
        entry = {"address": "terraform_data.marker", "id": "marker"}
        cases = [
            ("{", "Invalid JSON"),
            ("{}", "non-empty JSON array"),
            ("[]", "non-empty JSON array"),
            ('[{"address": "terraform_data.marker"}]', "address and id fields"),
            (json.dumps([{**entry, "id": ""}]), "non-empty address and id"),
            (json.dumps([{**entry, "id": 123}]), "non-empty address and id"),
            (json.dumps([entry, entry]), "Duplicate Terraform address"),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "imports.json"
            for contents, error in cases:
                with self.subTest(contents=contents):
                    path.write_text(contents, encoding="utf-8")
                    with self.assertRaisesRegex(RecoveryError, error):
                        load_imports(path)

    def test_accepts_cloud_examples(self):
        for cloud, address, import_id in [
            ("aws", "aws_s3_bucket.existing", "replace-with-existing-bucket-name"),
            ("gcp", "google_storage_bucket.existing", "project-id/existing-bucket-name"),
            ("azure", "azurerm_resource_group.existing",
             "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/existing-rg"),
        ]:
            with self.subTest(cloud=cloud):
                self.assertEqual(
                    load_imports(EXAMPLES / cloud / "imports.example.json"), [(address, import_id)]
                )

    def test_publication_preserves_output_created_during_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "generated.tfstate").write_bytes(b"recovered")
            (root / "destination.tfstate").write_bytes(b"existing")
            with self.assertRaisesRegex(RecoveryError, "Output already exists"):
                publish_state(root / "generated.tfstate", root / "destination.tfstate")
            self.assertEqual((root / "destination.tfstate").read_bytes(), b"existing")
            self.assertEqual(list(root.glob(".tfstategen-*")), [])


@unittest.skipUnless(TERRAFORM, "Terraform is required for end-to-end recovery tests")
class TerraformRecoveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        cli_config = self.root / "terraform.tfrc"
        cli_config.touch()
        self.environment = {
            key: value for key, value in os.environ.items() if not key.startswith("TF_")
        }
        self.environment.update(
            TF_CLI_CONFIG_FILE=str(cli_config), CHECKPOINT_DISABLE="1", TF_IN_AUTOMATION="1"
        )

    def run_cli(self, command, *args, cwd=REPOSITORY, **environment):
        return subprocess.run(
            [command, *map(str, args)], cwd=cwd, env={**self.environment, **environment},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )

    def recover(self, config, manifest, *args, **environment):
        return self.run_cli(
            sys.executable, "-m", "tfstategen", "recover", "--config-dir", config,
            "--imports", manifest, *args, **environment,
        )

    def terraform(self, config, *args):
        result = self.run_cli(TERRAFORM, *args, cwd=config)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_reconstructs_lost_state_with_original_ids_and_no_plan_changes(self):
        config = self.root / "local"
        shutil.copytree(EXAMPLES / "local", config)
        # Move the module to a sibling directory to exercise the project root.
        shutil.move(config / "modules", self.root / "modules")
        main = config / "main.tf"
        main.write_text(main.read_text().replace("./modules/marker", "../modules/marker") + """
output "root_id" {
  value     = terraform_data.root.id
  sensitive = true
}
""")
        var_file = config / "labels.tfvars.example"
        self.terraform(config, "init", "-input=false")
        self.terraform(config, "apply", "-auto-approve", f"-var-file={var_file}")
        state = config / "terraform.tfstate"

        def ids_by_address():
            values = json.loads(self.terraform(config, "show", "-json"))["values"]["root_module"]
            return {
                resource["address"]: resource["values"]["id"]
                for module in [values, *values["child_modules"]]
                for resource in module["resources"]
            }

        original_ids = ids_by_address()
        self.assertEqual(set(original_ids), set(dict(load_imports(config / "imports.json"))))
        manifest = self.root / "inventory.json"
        manifest.write_text(json.dumps([
            {"address": address, "id": import_id} for address, import_id in original_ids.items()
        ]))
        state.unlink()

        recovered = self.recover(config, manifest, "--project-dir", self.root,
                                 "--var-file", var_file, "--output", state, "--verify")
        self.assertEqual(recovered.returncode, 0, recovered.stderr)
        self.assertIn("has no changes", recovered.stdout)
        self.assertNotIn(original_ids["terraform_data.root"], recovered.stdout)
        self.assertEqual(ids_by_address(), original_ids)
        output = json.loads(self.terraform(config, "output", "-json"))["root_id"]
        self.assertEqual(output["value"], original_ids["terraform_data.root"])
        self.assertTrue(output["sensitive"])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        self.assertIn("No changes.", self.terraform(
            config, "plan", "-detailed-exitcode", "-no-color", f"-var-file={var_file}"
        ))

    def test_recovers_with_unreachable_backend_and_workspace_variables(self):
        config = self.root / "offline"
        shutil.copytree(EXAMPLES / "offline-backend", config)
        (config / "terraform.auto.tfvars.example").rename(config / "terraform.auto.tfvars")
        # A later override can change the backend too. Recovery must supersede it.
        override = config / "zz_override.tf.json"
        override.write_text(json.dumps({
            "terraform": {"backend": {"http": {"address": "http://127.0.0.1:1/override"}}}
        }))
        (config / "output.tf").write_text("output \"recovered_workspace\" { value = terraform.workspace }\n")
        before = {path.name: path.read_bytes() for path in config.iterdir()}
        result = self.recover(
            config, config / "imports.json", "--workspace", "production", "--verify",
            TF_DATA_DIR=str(self.root / "discarded-data-dir"),
            TF_CLI_ARGS_import="-invalid-test-injected-flag",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.root / "discarded-data-dir").exists())
        self.assertEqual(
            {path.name: path.read_bytes() for path in config.iterdir()
             if path.name != "recovered.tfstate"},
            before,
        )
        listed = self.terraform(
            self.root, "state", "list", f"-state={config / 'recovered.tfstate'}"
        )
        self.assertEqual(listed.splitlines(), ['terraform_data.marker["production"]'])
        shown = json.loads(self.terraform(self.root, "show", "-json", config / "recovered.tfstate"))
        self.assertEqual(shown["values"]["outputs"]["recovered_workspace"]["value"], "production")

    def test_verification_reports_changes_without_applying_them(self):
        config = self.root / "drift"
        config.mkdir()
        (config / "main.tf").write_text('resource "terraform_data" "marker" { input = "proposed" }\n')
        imports = self.root / "imports.json"
        imports.write_text('[{"address":"terraform_data.marker","id":"existing-id"}]')
        result = self.recover(config, imports, "--verify")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("Refreshed plan proposes changes", result.stderr)
        shown = json.loads(self.terraform(self.root, "show", "-json", config / "recovered.tfstate"))
        values = shown["values"]["root_module"]["resources"][0]["values"]
        self.assertEqual(values["id"], "existing-id")
        self.assertIsNone(values["input"])

    def test_failed_import_leaves_no_partial_state(self):
        config = EXAMPLES / "local"
        manifest = self.root / "invalid.json"
        manifest.write_text(json.dumps([
            {"address": "terraform_data.root", "id": "valid"},
            {"address": "terraform_data.missing", "id": "unconfigured"},
        ]))
        output = self.root / "recovered.tfstate"
        result = self.recover(config, manifest, "--output", output,
                              "--var-file", config / "labels.tfvars.example")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Import of terraform_data.missing failed", result.stderr)
        self.assertFalse(output.exists())

    def test_recovery_refuses_an_existing_state_file(self):
        config = EXAMPLES / "local"
        output = self.root / "terraform.tfstate"
        output.write_bytes(b"existing state")
        result = self.recover(config, config / "imports.json", "--output", output)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Output already exists", result.stderr)
        self.assertEqual(output.read_bytes(), b"existing state")

    def test_discovery_rejects_an_unsupported_resource_without_publishing(self):
        config = self.root / "unsupported"
        config.mkdir()
        (config / "main.tf").write_text('resource "terraform_data" "marker" {}\n')
        report = self.root / "unresolved.json"
        result = self.run_cli(sys.executable, "-m", "tfstategen", "recover", "--config-dir", config,
                              "--reconciliation-report", report)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Discovery does not support terraform_data.marker", result.stderr)
        self.assertFalse((config / "recovered.tfstate").exists())
        self.assertEqual(json.loads(report.read_text())["unresolved"][0]["address"], "terraform_data.marker")

    def test_reverse_manifest_recovers_dynamic_prerequisites_without_applying_drift(self):
        version = json.loads(self.terraform(self.root, "version", "-json"))["terraform_version"]
        if tuple(map(int, version.split(".")[:2])) < (1, 5):
            self.skipTest("Targeted import plans require Terraform 1.5 or later")
        config = self.root / "ordered"
        config.mkdir()
        (config / "main.tf").write_text("""
resource "terraform_data" "first" {
  input = "deliberately different"
}
resource "terraform_data" "second" {
  for_each = toset([terraform_data.first.id])
}
resource "terraform_data" "third" {
  for_each = toset([terraform_data.second["first"].id])
}
""")
        manifest = self.root / "reverse.json"
        manifest.write_text(json.dumps([
            {"address": 'terraform_data.third["second"]', "id": "third"},
            {"address": 'terraform_data.second["first"]', "id": "second"},
            {"address": "terraform_data.first", "id": "first"},
        ]))
        recovered = self.recover(config, manifest)
        self.assertEqual(recovered.returncode, 0, recovered.stdout + recovered.stderr)
        state = config / "recovered.tfstate"
        self.assertEqual(self.terraform(self.root, "state", "list", f"-state={state}").splitlines(), [
            "terraform_data.first", 'terraform_data.second["first"]', 'terraform_data.third["second"]',
        ])
        shown = json.loads(self.terraform(self.root, "show", "-json", state))
        self.assertIsNone(shown["values"]["root_module"]["resources"][0]["values"]["input"])

    def test_graph_blocked_discovery_reports_ready_manual_prerequisites(self):
        config = self.root / "blocked"
        config.mkdir()
        (config / "main.tf").write_text("""
resource "terraform_data" "prerequisite" {}
resource "terraform_data" "keyed" {
  for_each = toset([terraform_data.prerequisite.id])
}
""")
        report = self.root / "blocked.json"
        result = self.run_cli(sys.executable, "-m", "tfstategen", "recover", "--config-dir", config,
                              "--reconciliation-report", report)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        unresolved = json.loads(report.read_text())["unresolved"]
        self.assertEqual([item["address"] for item in unresolved], ["terraform_data.prerequisite"])
        self.assertFalse((config / "recovered.tfstate").exists())

    def test_combined_recovery_keeps_manual_state_when_nothing_remains_to_discover(self):
        config = self.root / "manual"
        config.mkdir()
        (config / "main.tf").write_text('resource "terraform_data" "marker" {}\n')
        imports = self.root / "imports.json"
        imports.write_text('[{"address":"terraform_data.marker","id":"manual-id"}]')
        result = self.recover(config, imports, "--discover", "--workspace", "restored")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Discovered", result.stdout)
        listed = self.terraform(self.root, "state", "list",
                                f"-state={config / 'recovered.tfstate'}")
        self.assertEqual(listed.splitlines(), ["terraform_data.marker"])

    def test_combined_recovery_does_not_publish_manual_state_if_discovery_fails(self):
        config = self.root / "mixed"
        config.mkdir()
        (config / "main.tf").write_text(
            'resource "terraform_data" "manual" {}\nresource "terraform_data" "unmapped" {}\n'
        )
        imports = self.root / "imports.json"
        imports.write_text('[{"address":"terraform_data.manual","id":"manual-id"}]')
        result = self.recover(config, imports, "--discover")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("Discovery does not support terraform_data.unmapped", result.stderr)
        self.assertFalse((config / "recovered.tfstate").exists())


if __name__ == "__main__":
    unittest.main()
