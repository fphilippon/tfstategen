from collections.abc import Callable, Iterator
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from .catalog import IMPORT_IDS, LOOKUPS, S3_BUCKET_IMPORTS, ImportID
from .report import RecoveryReport

INSTANCE_KEY = re.compile(r'\[(?:[0-9]+|"(?:[^"\\]|\\.)*")\]')
GRAPH_EDGE = re.compile(r'^\s*("(?:[^"\\]|\\.)*") -> ("(?:[^"\\]|\\.)*")')
GRAPH_RESOURCE = re.compile(r'^\s*("(?:[^"\\]|\\.)*") \[.*shape = "box"\]')


class RecoveryError(Exception):
    """The recovery could not produce a state file."""


class TerraformFailure(RecoveryError):
    @property
    def blocked_by_graph(self) -> bool:
        return bool(re.search(r"Error: (Invalid (?:for_each|count) argument|Invalid index)", str(self))
                    or "depends on values that cannot be determined until apply" in str(self))


class RecoveryBlocked(RecoveryError):
    def __init__(self, issues: list[dict]):
        self.issues = issues
        messages = [issue["reason"] for issue in issues]
        if len(messages) > 8:
            messages = [*messages[:8], f"{len(messages) - 8} more unresolved items."]
        super().__init__("\n".join(messages))


class VerificationChanges(RecoveryError):
    """Terraform proposed changes and the candidate was saved for review."""


class AmbiguousBinding(RecoveryError):
    def __init__(self, first, second, import_id):
        self.addresses = (first, second)
        self.import_id = import_id
        super().__init__(f"Multiple Terraform addresses match the same object at {first} and {second}.")


@dataclass(frozen=True)
class AutomaticImport:
    address: str
    import_id: str
    derived: bool = False


def load_imports(path: Path) -> list[tuple[str, str]]:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise RecoveryError(f"Invalid JSON in {path}: {error}") from error

    if not isinstance(manifest, list) or not manifest:
        raise RecoveryError("The import manifest must be a non-empty JSON array.")

    imports = {}
    for index, entry in enumerate(manifest, start=1):
        if not isinstance(entry, dict) or set(entry) != {"address", "id"}:
            raise RecoveryError(f"Manifest entry {index} must have address and id fields.")
        address, import_id = entry["address"], entry["id"]
        if any(
            not isinstance(value, str) or not value.strip() or "\0" in value
            for value in (address, import_id)
        ):
            raise RecoveryError(f"Manifest entry {index} needs a non-empty address and id.")
        if address in imports:
            raise RecoveryError(f"Duplicate Terraform address in manifest: {address}")
        imports[address] = import_id
    return list(imports.items())


def copy_project(project: Path, config: Path, scratch: Path) -> Path:
    def ignore(directory: str, names: list[str]) -> set[str]:
        return {
            name for name in names
            if name in {".git", ".terraform", "terraform.tfstate.d", ".venv", "__pycache__"}
            or name.endswith((".tfstate", ".tfplan"))
            or ".tfstate." in name
            or name.startswith(".tfstategen-")
            or Path(directory, name) == scratch
        }

    snapshot = scratch / "project"
    shutil.copytree(project, snapshot, ignore=ignore, symlinks=True)
    root = snapshot / config.relative_to(project)
    lockfile = root / ".terraform.lock.hcl"
    if lockfile.is_symlink():
        # Terraform may rewrite this file during init.
        lockfile.unlink()
        shutil.copyfile(config / lockfile.name, lockfile)
    return root


def set_local_backend(root: Path, state: Path, workspaces: Path) -> None:
    # Terraform merges overrides in lexical order. This suffix sorts after
    # every existing override, including ones that change the backend.
    overrides = [
        path.name for path in root.iterdir()
        if not path.name.startswith(".") and (
            path.name in {"override.tf", "override.tf.json"}
            or path.name.endswith(("_override.tf", "_override.tf.json"))
        )
    ]
    prefix = max(overrides, default="tfstategen")
    override = {"terraform": {"backend": {"local": {
        "path": str(state), "workspace_dir": str(workspaces),
    }}}}
    with (root / f"{prefix}_override.tf.json").open("x", encoding="utf-8") as file:
        json.dump(override, file)


def terraform_process(
    executable: str, root: Path, environment: dict[str, str], args: list[str], step: str,
    ok: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [executable, *args], cwd=root, env=environment, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode not in ok:
        diagnostics = result.stderr.strip() or result.stdout.strip()
        raise TerraformFailure(f"{step} failed (exit {result.returncode}).\n{diagnostics}".rstrip())
    return result


def run_terraform(
    executable: str, root: Path, environment: dict[str, str], args: list[str], step: str,
) -> str:
    return terraform_process(executable, root, environment, args, step).stdout


def publish_state(state: Path, output: Path) -> None:
    # A same-directory hard link publishes the complete file without replacing
    # a state file or symlink created by another process during recovery.
    with tempfile.NamedTemporaryFile(prefix=".tfstategen-", dir=output.parent) as staged:
        with state.open("rb") as source:
            shutil.copyfileobj(source, staged)
        staged.flush()
        os.fsync(staged.fileno())
        try:
            os.link(staged.name, output)
        except FileExistsError as error:
            raise RecoveryError(f"Output already exists: {output}") from error


def managed_declarations(module: dict, prefix: str = "") -> Iterator[tuple[str, dict]]:
    for entry in module.get("resources", []):
        if entry["mode"] == "managed":
            yield f"{prefix}{entry['type']}.{entry['name']}", entry
    for name, call in module.get("module_calls", {}).items():
        yield from managed_declarations(call.get("module", {}), f"{prefix}module.{name}.")


def discovery_provider(providers: dict, key: str, address: str) -> str:
    config = providers.get(key)
    if config is None:
        raise RecoveryError(f"Terraform could not identify the provider configuration for {address}.")
    name = config["name"]
    alias = config.get("alias")
    if config.get("module_address"):
        # Terraform can report an implicit default as a child configuration
        # when only the child declares the provider. The same empty default
        # can be used from the root if there is no competing root configuration.
        default_name = config["full_name"].rsplit("/", 1)[-1]
        has_config = alias or config.get("expressions") or "." in name
        has_root_default = any(
            not candidate.get("module_address") and not candidate.get("alias")
            and (candidate["name"] == default_name or candidate["full_name"] == config["full_name"])
            for candidate in providers.values()
        )
        if has_config or has_root_default:
            raise RecoveryError(
                f"Discovery cannot use the child module's provider configuration for {address}. "
                "Pass a provider from the root module or supply an import manifest."
            )
        return default_name
    return f"{name}.{alias}" if alias else name


def managed_state_resources(module: dict) -> Iterator[dict]:
    for entry in module.get("resources", []):
        if entry["mode"] == "managed":
            yield entry
    for child in module.get("child_modules", []):
        yield from managed_state_resources(child)


def discovery_identity(resource_type: str, import_id: str, scope: str = "") -> tuple[str, str, str]:
    if resource_type == "google_storage_bucket":
        # The provider stores just the bucket name even when the import ID
        # includes a project prefix. Bucket names are globally unique.
        import_id = import_id.rsplit("/", 1)[-1]
    if resource_type.startswith("azurerm_"):
        import_id = import_id.lower()
    if resource_type in S3_BUCKET_IMPORTS:
        import_id = import_id.split(",", 1)[0]
    if not resource_type.startswith("aws_") or resource_type in S3_BUCKET_IMPORTS or import_id.startswith("arn:"):
        scope = ""
    return resource_type, import_id, scope


def register_identity(identities: dict, identity: tuple[str, str, str], address: str) -> None:
    other = identities.setdefault(identity, address)
    if other != address:
        raise AmbiguousBinding(other, address, identity[1])


def uses_aws_arn(resource_type: str) -> bool:
    return resource_type.startswith("aws_") and resource_type not in {"aws_s3_bucket", "aws_db_instance"}


def inspect_state(terraform: str, root: Path, environment: dict[str, str], state: Path) -> dict:
    if not state.exists():
        return {}
    shown = json.loads(run_terraform(
        terraform, root, environment, ["show", "-json", str(state)], "State inspection"
    ))
    return {entry["address"]: entry for entry in managed_state_resources(
        shown.get("values", {}).get("root_module", {})
    )}


def plan_state(
    terraform: str, root: Path, state: Path, environment: dict[str, str], variables: list[str],
    path: Path, targets: list[str] | None = None,
) -> dict:
    run_terraform(terraform, root, environment, [
        "plan", "-input=false", "-no-color", "-refresh=false",
        f"-state={state}", f"-out={path}", *variables, *(f"-target={target}" for target in targets or []),
    ], path.stem)
    return json.loads(run_terraform(
        terraform, root, environment, ["show", "-json", str(path)], f"{path.stem} inspection"
    ))


def discovery_frontier(dot: str, imported: dict) -> list[str]:
    addresses = {}
    edges = {}
    for line in dot.splitlines():
        edge = GRAPH_EDGE.match(line)
        node = GRAPH_RESOURCE.match(line)
        if edge:
            subject, dependency = map(json.loads, edge.groups())
            edges.setdefault(subject, []).append(dependency)
        elif node:
            key = json.loads(node[1])
            address = key.removeprefix("[root] ").removesuffix(" (expand)")
            local = address.split(".")[-3:]
            if len(local) == 2 or (len(local) == 3 and local[0] not in {"data", "ephemeral", "action"}):
                addresses[key] = address

    completed = {INSTANCE_KEY.sub("", address) for address in imported}
    frontier = []
    for node, address in addresses.items():
        remaining = list(edges.get(node, ()))
        visited = {node}
        while remaining:
            dependency = remaining.pop()
            if dependency in visited:
                continue
            visited.add(dependency)
            if dependency in addresses and addresses[dependency] not in completed:
                break
            remaining.extend(edges.get(dependency, ()))
        else:
            frontier.append(address)
    return sorted(set(frontier))


def record_issue(address: str, resource_type: str, reason: str, name: str | None = None) -> dict:
    issue = {"address": address, "terraform_type": resource_type, "reason": reason}
    if name:
        issue["name"] = name
    return issue


def literal(value):
    if isinstance(value, str):
        return value.replace("${", "$${").replace("%{", "%%{")
    if isinstance(value, dict):
        return {literal(key): literal(item) for key, item in value.items()}
    return value


def derive_import_id(rule: ImportID, values: dict, unknown: dict, declaration: dict,
                     provider_config: dict) -> str | None:
    scope = rule.provider_scope
    if scope and scope not in declaration.get("expressions", {}) and (not values.get(scope) or unknown.get(scope)):
        # A provider expression's references alone do not describe the expression.
        # Only Terraform-reported constants can substitute for unavailable values.
        expression = provider_config.get("expressions", {}).get(scope, {})
        if "constant_value" in expression:
            values = {**values, scope: expression["constant_value"]}
            unknown = {**unknown, scope: False}
    return rule.derive(values, unknown)


def discover_imports(
    terraform: str, root: Path, state: Path, environment: dict[str, str], variables: list[str],
    imported: dict, reserved: set[str], report: RecoveryReport | None = None,
) -> tuple[list[AutomaticImport], list[dict]]:
    def plan(label: str, targets: list[str] | None = None) -> dict:
        return plan_state(terraform, root, state, environment, variables,
                          state.parent / f"{label}.tfplan", targets)

    issues = []
    try:
        desired = plan("configuration")
    except TerraformFailure as error:
        if not error.blocked_by_graph:
            raise
        dot = run_terraform(terraform, root, environment, ["graph", "-type=plan"], "Dependency graph")
        frontier = discovery_frontier(dot, imported)
        if not frontier:
            return [], [record_issue("", "", str(error))]
        try:
            desired = plan("prerequisites", frontier)
        except TerraformFailure as deferred:
            if not deferred.blocked_by_graph:
                raise
            desired = {}
            changes = {}
            for target in frontier:
                try:
                    partial = plan("prerequisite", [target])
                except TerraformFailure as blocked:
                    if not blocked.blocked_by_graph:
                        raise
                    continue
                desired = partial
                changes.update((change["address"], change) for change in partial.get("resource_changes", []))
            if not desired:
                return [], [record_issue("", "", str(error))]
            desired["resource_changes"] = list(changes.values())
        issues.append(record_issue("", "", "Terraform could only plan the ready prerequisites."))
    if not issues and desired.get("complete") is False:
        raise RecoveryError("Terraform could not produce a complete configuration plan.")
    configuration = desired["configuration"]
    declarations = dict(managed_declarations(configuration["root_module"]))
    providers = configuration.get("provider_config", {})
    identities = {}
    for address, resource in imported.items():
        resource_type = resource["type"]
        values = resource["values"]
        import_id = values.get("id")
        rule = IMPORT_IDS.get(resource_type)
        if (resource_type in LOOKUPS or rule) and isinstance(import_id, str) and import_id:
            scope = declarations.get(INSTANCE_KEY.sub("", address), {}).get("provider_config_key", "")
            remote_id = (values.get("arn") or import_id) if uses_aws_arn(resource_type) else import_id
            register_identity(identities, discovery_identity(resource_type, remote_id, scope), address)
            if rule and (derived_id := rule.derive(values, {})):
                register_identity(identities, discovery_identity(resource_type, derived_id, scope), address)
    prefix = f"tfstategen_{uuid4().hex}"
    targets = []
    imports = []

    for change in desired.get("resource_changes", []):
        if change["mode"] != "managed" or change["address"] in imported or change["address"] in reserved:
            continue
        address = change["address"]
        resource_type = change["type"]
        values = change["change"]["after"]
        lookup = LOOKUPS.get(resource_type)
        rule = IMPORT_IDS.get(resource_type)
        if (lookup is None and rule is None) or values is None:
            hint = next((values.get(key) for key in ("name", "bucket", "identifier")
                         if values and isinstance(values.get(key), str)), None)
            issues.append(record_issue(address, resource_type,
                          f"Discovery does not support {address}. Supply its import ID with --imports.", hint))
            continue
        provider = resource_type.split("_", 1)[0]
        if change["provider_name"] != f"registry.terraform.io/hashicorp/{provider}":
            issues.append(record_issue(address, resource_type,
                          f"Unsupported discovery provider for {address}. Supply an import manifest."))
            continue
        # Match the static declaration, but retain the exact plan address
        # (including all module and resource keys) for import and verification.
        module_path = INSTANCE_KEY.sub("", change.get("module_address", ""))
        declaration_address = ".".join(filter(None, (module_path, resource_type, change["name"])))
        declaration = declarations.get(declaration_address)
        if declaration is None:
            raise RecoveryError(f"Terraform could not identify the resource declaration for {address}.")
        provider_key = declaration["provider_config_key"]
        if rule is not None:
            unknown = change["change"].get("after_unknown", {})
            import_id = (derive_import_id(rule, values, unknown, declaration, providers.get(provider_key, {}))
                         if isinstance(unknown, dict) else None)
            if import_id:
                if report:
                    report.propose(address, import_id, "derived")
                register_identity(identities, discovery_identity(resource_type, import_id, provider_key), address)
                imports.append(AutomaticImport(address, import_id, derived=True))
                continue
        if lookup is None:
            hint = next((values.get(key) for key in rule.required if isinstance(values.get(key), str)), None)
            issues.append(record_issue(address, resource_type,
                          f"Terraform could not evaluate the import ID fields for {address}. "
                          "Supply its import ID with --imports.", hint))
            continue
        hint = next((values.get(key) for key in lookup.required.values() if isinstance(values.get(key), str)), None)
        try:
            provider_ref = discovery_provider(providers, provider_key, address)
        except RecoveryError as error:
            issues.append(record_issue(address, resource_type, str(error), hint))
            continue
        input_fields = {**lookup.required, **{
            key: field for key, field in lookup.optional.items()
            if values.get(field) is not None or field in declaration.get("expressions", {})
        }}
        missing = [field for field in input_fields.values()
                   if values.get(field) in (None, "") or (field == "tags" and not values[field]
                                                        and field in lookup.required.values())]
        if missing:
            issues.append(record_issue(address, resource_type,
                          f"Discovery needs a known {', '.join(missing)} for {address}.", hint))
            continue
        name = f"{prefix}_{len(targets)}"
        data_type = lookup.data_type or resource_type
        data = {data_type: {
            "provider": provider_ref, **lookup.arguments,
            **{argument: literal(values[field]) for argument, field in input_fields.items()},
        }}
        reference = f"data.{data_type}.{name}"
        result = {
            "id": "${" + lookup.identity.format(ref=reference) + "}",
        }
        if data_type == "azurerm_resources":
            result["candidate_ids"] = f"${{[for item in {reference}.resources : item.id]}}"
        if uses_aws_arn(resource_type):
            result["arn"] = f"${{{reference}.arn}}"
        if resource_type == "google_storage_bucket":
            project_lookup = {"provider": provider_ref}
            if values.get("project"):
                project_lookup["project_id"] = literal(values["project"])
            data["google_project"] = project_lookup
            result.update(
                project_id=f"${{data.google_project.{name}.project_id}}",
                project_number=f"${{data.google_project.{name}.number}}",
                bucket_project_number=f"${{{reference}.project_number}}",
            )
        targets.append((address, resource_type, name, data, result, hint, provider_key))

    lookup_file = root / f"{prefix}.tf.json"
    discovered = {}

    def resolve(batch: list) -> None:
        lookups = {}
        outputs = {}
        for _, _, name, data, result, _, _ in batch:
            for kind, body in data.items():
                lookups.setdefault(kind, {})[name] = body
            outputs[name] = {"value": result}
        lookup_file.write_text(json.dumps({"data": lookups, "output": outputs}, indent=2),
                               encoding="utf-8")
        try:
            found = plan("resource discovery", [
                f"data.{kind}.{name}" for kind, sources in lookups.items() for name in sources
            ])
            discovered.update(found["planned_values"].get("outputs", {}))
        except TerraformFailure as error:
            if len(batch) == 1:
                address, resource_type, _, _, _, hint, _ = batch[0]
                summary = re.search(r"(?m)Error:\s*([^\n]+)", str(error))
                reason = summary[1] if summary else "provider lookup failed"
                issue = record_issue(address, resource_type, f"Discovery for {address}: {reason}", hint)
                issue["report_reason"] = "Provider lookup failed."
                if re.search(r"multiple|more than one|ambiguous", reason, re.IGNORECASE):
                    issue.update(status="ambiguous", report_reason="Provider lookup found multiple matches.")
                issues.append(issue)
            else:
                middle = len(batch) // 2
                resolve(batch[:middle])
                resolve(batch[middle:])

    if targets:
        try:
            resolve(targets)
        finally:
            lookup_file.unlink()
    failed = {issue["address"] for issue in issues}
    for address, resource_type, name, _, _, hint, provider_key in targets:
        if address in failed:
            continue
        resource = discovered.get(name, {}).get("value") or {}
        import_id = resource.get("id")
        if resource_type == "google_storage_bucket":
            project_number = str(resource.get("project_number") or "")
            if project_number in {"", "0"} or project_number != str(resource.get("bucket_project_number")):
                raise RecoveryError(f"The bucket for {address} does not belong to the configured project.")
            if import_id and resource.get("project_id"):
                import_id = f"{resource['project_id']}/{import_id}"
            else:
                import_id = None
        if not isinstance(import_id, str) or not import_id:
            issue = record_issue(address, resource_type,
                                 f"The provider did not return exactly one import ID for {address}.", hint)
            if len(candidates := resource.get("candidate_ids", [])) > 1:
                issue.update(status="ambiguous", candidate_ids=sorted(candidates))
            issues.append(issue)
            continue
        if report:
            report.propose(address, import_id, "discovered")
        identity = discovery_identity(resource_type, resource.get("arn") or import_id, provider_key)
        register_identity(identities, identity, address)
        imports.append(AutomaticImport(address, import_id))
    return imports, issues


def import_prerequisite(
    terraform: str, root: Path, state: Path, environment: dict[str, str], variables: list[str],
    address: str, import_id: str,
) -> None:
    """Recover a prerequisite when unrelated instance keys block CLI import."""
    plan_path = state.parent / "import prerequisite.tfplan"
    candidate = state.parent / "prerequisite.tfstate"
    override = root / f"tfstategen_{uuid4().hex}.tf.json"
    baseline = inspect_state(terraform, root, environment, state)
    override.write_text(json.dumps({"import": [{"to": address, "id": literal(import_id)}]}),
                        encoding="utf-8")
    try:
        plan = plan_state(terraform, root, state, environment, variables, plan_path, [address])
        importing = {item["address"]: item["change"]["importing"].get("id")
                     for item in plan["resource_changes"] if item["change"].get("importing")}
        if importing != {address: import_id}:
            raise RecoveryError(f"Terraform could not isolate the prerequisite import of {address}.")
        # A saved local plan carries Terraform's state snapshot after the
        # provider import read, before any planned infrastructure changes.
        with ZipFile(plan_path) as archive:
            candidate.write_bytes(archive.read("tfstate"))
        confirmed = inspect_state(terraform, root, environment, candidate)
        if (set(confirmed) != set(baseline) | {address}
                or any(confirmed[key]["values"] != value["values"] for key, value in baseline.items())):
            raise RecoveryError(f"Terraform did not preserve the existing bindings while importing {address}.")
        candidate.replace(state)
    except (BadZipFile, KeyError) as error:
        raise RecoveryError("Unable to read Terraform's prerequisite import snapshot.") from error
    finally:
        override.unlink()
        candidate.unlink(missing_ok=True)
        plan_path.unlink(missing_ok=True)


def verify_candidate(
    terraform: str, root: Path, state: Path, environment: dict[str, str], variables: list[str],
    report: RecoveryReport | None = None,
) -> bool:
    bindings = inspect_state(terraform, root, environment, state)
    refresh_path = state.parent / "refresh-only.tfplan"
    plan_args = ["plan", "-input=false", "-no-color", "-detailed-exitcode", f"-state={state}", *variables]
    refresh = terraform_process(
        terraform, root, environment, [*plan_args, "-refresh-only", f"-out={refresh_path}"],
        "State refresh plan", ok=(0, 2),
    )
    if refresh.returncode == 2:
        if report is not None:
            report.record_drift(json.loads(run_terraform(
                terraform, root, environment, ["show", "-json", str(refresh_path)], "Refresh inspection"
            )), refresh_only=True)
            report.save()
        # A saved refresh-only plan updates the isolated local state, including outputs.
        run_terraform(terraform, root, environment, [
            "apply", "-input=false", "-no-color", f"-state={state}", str(refresh_path),
        ], "State-only refresh")
        refreshed = inspect_state(terraform, root, environment, state)
        if bindings.keys() != refreshed.keys() or any(
            item["values"].get("id") != refreshed[address]["values"].get("id")
            for address, item in bindings.items()
        ):
            raise RecoveryError("Refreshing the candidate changed the imported resource bindings.")
    verification_path = state.parent / "verification.tfplan"
    if report is not None:
        plan_args.append(f"-out={verification_path}")
    verification = terraform_process(terraform, root, environment, plan_args,
                                     "Refreshed verification plan", ok=(0, 2))
    if report is not None:
        report.record_drift(json.loads(run_terraform(
            terraform, root, environment, ["show", "-json", str(verification_path)], "Verification inspection"
        )))
    return verification.returncode == 0


def check_output(output: Path) -> None:
    if output.exists() or output.is_symlink():
        raise RecoveryError(f"Output already exists: {output}")
    if not output.parent.is_dir():
        raise RecoveryError(f"Output directory does not exist: {output.parent}")


def recover(
    config: Path,
    project: Path,
    imports: list[tuple[str, str]] | None,
    output: Path,
    var_files: list[Path],
    workspace: str,
    *,
    discover: bool = False,
    verify: bool = False,
    on_automatic_import: Callable[[AutomaticImport], None] | None = None,
    report: RecoveryReport | None = None,
) -> list[tuple[str, str]]:
    if not config.is_dir() or not config.is_relative_to(project):
        raise RecoveryError("The Terraform configuration must be a directory inside the project.")
    check_output(output)
    if not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", workspace):
        raise RecoveryError(f"Invalid Terraform workspace name: {workspace!r}")

    terraform = shutil.which("terraform")
    if terraform is None:
        raise RecoveryError("Terraform was not found on PATH.")
    terraform = os.path.abspath(terraform)

    manual = imports or []
    pending = {**(report.imports if report else {}), **dict(manual)}
    replayed = list(pending.items())
    if report:
        for address, import_id in manual:
            report.propose(address, import_id, "manual")
        report.save()

    with tempfile.TemporaryDirectory(prefix="tfstategen-") as directory:
        scratch = Path(directory).resolve()
        root = copy_project(project, config, scratch)
        state = scratch / "recovery.tfstate"
        workspaces = scratch / "workspaces"
        set_local_backend(root, state, workspaces)

        # These settings belong to the recovery run. Provider authentication,
        # plugin installation settings and TF_VAR_* inputs are inherited.
        environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("TF_CLI_ARGS", "TF_LOG"))
            and key != "TF_REATTACH_PROVIDERS"
        }
        for key in ("TF_CLI_CONFIG_FILE", "TF_PLUGIN_CACHE_DIR"):
            if environment.get(key):
                environment[key] = str(Path(environment[key]).resolve())
        environment.update(
            TF_DATA_DIR=str(scratch / "data"), TF_WORKSPACE=workspace,
            TF_IN_AUTOMATION="1", TF_INPUT="0", CHECKPOINT_DISABLE="1",
        )

        run_terraform(terraform, root, environment, [
            "init", "-reconfigure", "-input=false", "-no-color",
            f"-backend-config=path={state}", f"-backend-config=workspace_dir={workspaces}",
        ], "Terraform initialization")
        variables = [f"-var-file={path}" for path in var_files]

        def import_entry(address: str, import_id: str) -> str | None:
            try:
                run_terraform(terraform, root, environment, [
                    "import", "-input=false", "-no-color", f"-state={state}",
                    *variables, "--", address, import_id,
                ], f"Import of {address}")
            except TerraformFailure as error:
                if not error.blocked_by_graph:
                    raise
                try:
                    import_prerequisite(terraform, root, state, environment, variables, address, import_id)
                except TerraformFailure as deferred:
                    if deferred.blocked_by_graph:
                        return f"Import of {address} is waiting for its dependencies."
                    if "Unsupported block type" in str(deferred):
                        return f"Recovering the prerequisite {address} may require Terraform 1.5 or later."
                    raise
            return None

        automatic = []
        while True:
            progressed = False
            issues = []
            for address, import_id in list(pending.items()):
                blocked = import_entry(address, import_id)
                if blocked:
                    resource_type = INSTANCE_KEY.sub("", address).split(".")[-2]
                    issues.append(record_issue(address, resource_type, blocked))
                else:
                    del pending[address]
                    progressed = True
                    if report:
                        report.resources[address]["status"] = "imported"
                        report.save()
            if discover or imports is None:
                imported = inspect_state(terraform, root, environment, state)
                ready, discovery_issues = discover_imports(
                    terraform, root, state, environment, variables, imported, set(pending), report
                )
                issues.extend(discovery_issues)
                if report:
                    report.issues(discovery_issues)
                for entry in ready:
                    address = entry.address
                    blocked = import_entry(address, entry.import_id)
                    if blocked:
                        resource_type = INSTANCE_KEY.sub("", address).split(".")[-2]
                        issues.append(record_issue(address, resource_type, blocked))
                    else:
                        automatic.append(entry)
                        progressed = True
                        if report:
                            report.resources[address]["status"] = "imported"
                            report.save()
                if not imported and not progressed and not issues:
                    raise RecoveryError("No managed resource instances were found for discovery.")
            if not pending and not issues:
                break
            if not progressed:
                if report:
                    report.issues(issues)
                raise RecoveryBlocked(issues)
        recovered = replayed + [(entry.address, entry.import_id) for entry in automatic]

        if any(entry.derived for entry in automatic):
            # Provider ARNs can reveal duplicate bindings through different aliases
            # once Terraform has read the objects addressed by derived names.
            identities = {}
            for address, resource in inspect_state(terraform, root, environment, state).items():
                values = resource["values"]
                arn = values.get("arn")
                if resource["type"] in IMPORT_IDS and arn:
                    register_identity(identities, discovery_identity(resource["type"], arn), address)

        listed = run_terraform(terraform, root, environment,
                               ["state", "list", f"-state={state}"], "State verification")
        missing = {address for address, _ in recovered} - set(listed.splitlines())
        if missing:
            raise RecoveryError("Addresses missing from generated state: " + ", ".join(sorted(missing)))
        clean = not verify or verify_candidate(terraform, root, state, environment, variables, report)
        publish_state(state, output)
        if not clean:
            raise VerificationChanges(f"Refreshed plan proposes changes. Candidate saved for review at {output}")
    if on_automatic_import is not None:
        for entry in automatic:
            on_automatic_import(entry)
    return recovered
