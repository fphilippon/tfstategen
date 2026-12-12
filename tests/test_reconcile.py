import json
from pathlib import Path
import shlex
import sys
import tempfile
import unittest

from tfstategen.reconcile import reconcile
from tfstategen.recovery import RecoveryError


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.report = root / "report.json"
        self.report.write_text(json.dumps({"unresolved": [
            {"address": "aws_iam_policy.logs", "terraform_type": "aws_iam_policy", "name": "logs"},
            {"address": "google_compute_firewall.web", "terraform_type": "google_compute_firewall",
             "name": "web"},
        ]}))
        self.inventory = root / "inventory.json"
        self.inventory.write_text(json.dumps({"resources": [
            {"terraform_type": "aws_iam_policy", "import_id": "arn:fixture:logs", "name": "logs"},
            {"terraform_type": "google_compute_firewall", "import_id": "fixture/allow-web",
             "attributes": {"name": "allow-web", "secret": "excluded"}},
            {"terraform_type": "google_compute_firewall", "name": "web",
             "import_id": "", "support_status": "partial"},
        ]}))

    def test_exact_inventory_matches_leave_other_addresses_unresolved(self):
        manifest, unresolved = reconcile(self.report, self.inventory, None)
        self.assertEqual(manifest, [{"address": "aws_iam_policy.logs", "id": "arn:fixture:logs"}])
        self.assertEqual(unresolved, 1)

    def test_ai_can_only_select_shortlisted_inventory_objects(self):
        script = """
import json, sys
prompt = sys.stdin.read()
assert "fixture/allow-web" not in prompt and "excluded" not in prompt
choices = json.loads(prompt)["candidates"]["google_compute_firewall.web"]["choices"]
assert choices == [{"candidate": 0, "name": "allow-web"}]
print(json.dumps({"matches": [{"address": "google_compute_firewall.web", "candidate": 0}]}))
"""
        manifest, unresolved = reconcile(self.report, self.inventory,
                                         shlex.join([sys.executable, "-c", script]))
        self.assertEqual(manifest, [
            {"address": "aws_iam_policy.logs", "id": "arn:fixture:logs"},
            {"address": "google_compute_firewall.web", "id": "fixture/allow-web"},
        ])
        self.assertEqual(unresolved, 0)

    def test_ai_response_with_an_unlisted_candidate_is_rejected(self):
        script = """print('{"matches":[{"address":"google_compute_firewall.web","candidate":99}]}')"""
        with self.assertRaisesRegex(RecoveryError, "unlisted"):
            reconcile(self.report, self.inventory, shlex.join([sys.executable, "-c", script]))
