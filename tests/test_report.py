import json
from pathlib import Path
import tempfile
import unittest

from tfstategen.report import RecoveryReport


class RecoveryReportTests(unittest.TestCase):
    def test_checkpoint_replays_proposals_and_excludes_ambiguous_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            path = config / "recovery-report.json"
            report = RecoveryReport(path, config, "test", resume=False, discover=True)
            report.propose("a.example", "found-id", "discovered")
            report.propose("a.other", "unconfirmed-id", "derived")
            report.issues([{"address": "a.other", "reason": "Ambiguous match",
                            "status": "ambiguous", "candidate_ids": ["one", "two"]}])
            report.finish("blocked")
            with self.assertRaises(FileExistsError):
                RecoveryReport(path, config, "test", resume=False, discover=True)
            with self.assertRaisesRegex(ValueError, "workspace"):
                RecoveryReport(path, config, "other", resume=True, discover=False)
            resumed = RecoveryReport(path, config, "test", resume=True, discover=False)
            self.assertEqual(resumed.imports, {"a.example": "found-id"})
            self.assertTrue(resumed.data["discover"])
            self.assertEqual(resumed.resources["a.other"]["candidate_ids"], ["one", "two"])
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_reports_external_and_planned_drift_without_values(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory)
            path = config / "recovery-report.json"
            report = RecoveryReport(path, config, "test", resume=False, discover=True)
            change = {"actions": ["update"], "before": {"secret": "old-value"},
                      "after": {"secret": "new-value"}, "after_unknown": True}
            row = {"mode": "managed", "address": "provider_resource.example", "change": change}
            report.record_drift({"resource_drift": [row], "output_changes": {
                "regular_output": {"actions": ["create"], "after": "private-output"},
            }}, refresh_only=True)
            report.record_drift({"resource_changes": [row]})
            report.finish("drift")
            saved = path.read_text()
            self.assertNotIn("old-value", saved)
            self.assertNotIn("new-value", saved)
            self.assertNotIn("private-output", saved)
            self.assertEqual(json.loads(saved)["drift"], [
                {"address": row["address"], "kind": kind, "actions": ["update"],
                 "changed_attributes": ["secret"]} for kind in ("external", "managed")
            ])
