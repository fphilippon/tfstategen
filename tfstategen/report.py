"""Persist recovery decisions without storing Terraform state or plan values."""

import json
import os
from pathlib import Path
import tempfile


class RecoveryReport:
    def __init__(self, path: Path, config: Path, workspace: str, *, resume: bool, discover: bool):
        self.path = path
        self.data = {"version": 1, "configuration": str(config), "workspace": workspace,
                     "status": "in_progress", "discover": discover, "resources": {}, "drift": None}
        self.resources = self.data["resources"]
        self.imports = {}
        if resume:
            if not path.is_file():
                raise ValueError(f"Recovery report must be a regular file: {path}")
            previous = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(previous, dict) or any(
                previous.get(key) != self.data[key] for key in ("version", "configuration", "workspace")
            ):
                raise ValueError("Recovery report does not match this configuration and workspace.")
            if not isinstance(previous.get("discover"), bool):
                raise ValueError("Invalid recovery report discovery setting.")
            self.data["discover"] = discover or previous["discover"]
            resources = previous.get("resources")
            if not isinstance(resources, dict):
                raise ValueError("Invalid recovery report resources.")
            for address, entry in resources.items():
                if not isinstance(entry, dict):
                    raise ValueError("Invalid recovery report resource entry.")
                if entry.get("status") not in ("proposed", "imported"):
                    self.resources[address] = entry
                    continue
                import_id, source = entry.get("import_id"), entry.get("source")
                if (not all(isinstance(value, str) and value.strip() and "\0" not in value
                            for value in (address, import_id))
                        or source not in ("manual", "derived", "discovered")):
                    raise ValueError("Invalid import entry in recovery report.")
                self.imports[address] = import_id
                self.propose(address, import_id, source)
        self.save(create=not resume)

    def save(self, *, create=False):
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                         prefix=".tfstategen-", delete=False) as file:
            staging = Path(file.name)
            try:
                json.dump(self.data, file, indent=2)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
                file.close()
                if create:
                    os.link(staging, self.path)
                else:
                    staging.replace(self.path)
            finally:
                staging.unlink(missing_ok=True)

    def propose(self, address, import_id, source):
        self.resources[address] = {"import_id": import_id, "source": source, "status": "proposed"}

    def issues(self, issues):
        for issue in issues:
            address = issue["address"]
            if not address:
                continue
            entry = self.resources.setdefault(address, {"import_id": None, "source": None})
            if entry.get("status") == "imported":
                continue
            status = issue.get("status", "unresolved")
            if status != "ambiguous" and entry.get("status") == "proposed":
                continue
            entry["status"] = status
            entry["reason"] = issue.get("report_reason", issue["reason"])
            entry.pop("candidate_ids", None)
            entry.pop("related_addresses", None)
            if "candidate_ids" in issue:
                entry["candidate_ids"] = issue["candidate_ids"]
        self.save()

    def mark_conflict(self, addresses, import_id):
        candidates = sorted({self.resources.get(address, {}).get("import_id") or import_id
                             for address in addresses})
        for address in addresses:
            entry = self.resources.setdefault(address, {"import_id": None, "source": None})
            entry.update(status="ambiguous", reason="Multiple Terraform addresses match the same object.",
                         candidate_ids=candidates,
                         related_addresses=[other for other in addresses if other != address])

    def finish(self, status):
        self.data["status"] = status
        self.save()

    def record_drift(self, plan, *, refresh_only=False):
        changes = list(self.data["drift"] or [])
        groups = (("managed", plan.get("resource_changes", [])),
                  ("external", plan.get("resource_drift", [])),
                  ("output", [{"address": name, "change": change}
                              for name, change in plan.get("output_changes", {}).items()]))
        for kind, entries in groups:
            if refresh_only and kind != "external":
                continue
            for entry in entries:
                if kind != "output" and entry.get("mode") != "managed":
                    continue
                change = entry["change"]
                previous_address = entry.get("previous_address")
                if change["actions"] == ["no-op"] and not previous_address:
                    continue
                before, after = change.get("before"), change.get("after")
                unknown = change.get("after_unknown")
                unknown_fields = unknown if isinstance(unknown, dict) else {}
                fields = []
                if kind != "output" and isinstance(before, dict) and isinstance(after, dict):
                    fields = sorted(key for key in before.keys() | after.keys()
                                    if before.get(key) != after.get(key)
                                    or unknown_fields.get(key))
                row = {"address": entry["address"], "kind": kind,
                       "actions": change["actions"], "changed_attributes": fields}
                if previous_address:
                    row["previous_address"] = previous_address
                if kind == "managed" and change["actions"] == ["create"]:
                    self.resources.setdefault(entry["address"], {
                        "import_id": None, "source": None, "status": "unresolved",
                    })
                if row not in changes:
                    changes.append(row)
        self.data["drift"] = changes
