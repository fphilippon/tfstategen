import argparse
import os
from pathlib import Path
import sys

from . import __version__
from .reconcile import reconcile, write_json
from .recovery import RecoveryBlocked, RecoveryError, VerificationChanges, load_imports, recover


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tfstategen", description="Recover Terraform state for existing infrastructure."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    recovery = commands.add_parser("recover", help="Import existing resources into a new state file")
    recovery.add_argument("--config-dir", type=Path, default=Path("."),
                          help="Terraform root module (default: current directory)")
    recovery.add_argument("--project-dir", type=Path,
                          help="Directory containing the root module and its relative dependencies")
    recovery.add_argument("--imports", type=Path, metavar="FILE",
                          help="Import the resource IDs supplied in a JSON manifest")
    recovery.add_argument("--discover", action="store_true",
                          help="Derive or look up import IDs for resources outside the manifest")
    recovery.add_argument("--output", type=Path, metavar="FILE",
                          help="New state file (default: recovered.tfstate in the root module)")
    recovery.add_argument("--var-file", type=Path, action="append", default=[], metavar="FILE",
                          help="Terraform variable file, repeatable")
    recovery.add_argument("--workspace", default=os.environ.get("TF_WORKSPACE") or "default",
                          help="Workspace available to Terraform expressions (default: TF_WORKSPACE or default)")
    recovery.add_argument("--reconciliation-report", type=Path, metavar="FILE",
                          help="Write unresolved discovery targets to a new JSON file")
    recovery.add_argument("--verify", action="store_true",
                          help="Recover root outputs and check a refreshed plan for changes")
    reconcile_parser = commands.add_parser("reconcile", help="Draft import IDs from a supplied inventory")
    reconcile_parser.add_argument("--report", type=Path, required=True, metavar="FILE")
    reconcile_parser.add_argument("--inventory", type=Path, required=True, metavar="FILE")
    reconcile_parser.add_argument("--output", type=Path, required=True, metavar="FILE")
    reconcile_parser.add_argument("--ai-command", metavar="COMMAND",
                                  help="Optional trusted command that reads and returns JSON")
    args = parser.parse_args(argv)

    if args.command == "reconcile":
        try:
            manifest, unresolved = reconcile(args.report, args.inventory, args.ai_command)
            if manifest:
                write_json(args.output, manifest)
                print(f"Wrote {len(manifest)} draft import entries to {args.output}")
            print(f"{unresolved} unresolved addresses")
            return 0
        except (RecoveryError, OSError) as error:
            print(f"tfstategen: {error}", file=sys.stderr)
            return 1

    config = args.config_dir.resolve()
    project = args.project_dir.resolve() if args.project_dir else config
    # Resolve the parent while preserving a possible symlink at the output.
    output = args.output or config / "recovered.tfstate"
    output = output.parent.resolve() / output.name

    automatic = []
    try:
        imports = load_imports(args.imports) if args.imports else None
        var_files = [path.resolve(strict=True) for path in args.var_file]
        recover(config, project, imports, output, var_files, args.workspace,
                discover=args.discover, verify=args.verify, on_automatic_import=automatic.append)
    except VerificationChanges as error:
        print(f"tfstategen: {error}", file=sys.stderr)
        return 2
    except RecoveryBlocked as error:
        print(f"tfstategen: {error}", file=sys.stderr)
        if args.reconciliation_report:
            issues = [issue for issue in error.issues if issue["address"]]
            try:
                if issues:
                    write_json(args.reconciliation_report, {"unresolved": issues})
                    print(f"Reconciliation report written to {args.reconciliation_report}", file=sys.stderr)
            except OSError as report_error:
                print(f"tfstategen: {report_error}", file=sys.stderr)
        return 1
    except (RecoveryError, OSError) as error:
        print(f"tfstategen: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("tfstategen: interrupted", file=sys.stderr)
        return 130
    for entry in automatic:
        source = "Derived" if entry.derived else "Discovered"
        print(f"{source} {entry.address} -> {entry.import_id}")
    if args.verify:
        print("Verified refreshed Terraform plan has no changes")
    print(f"Recovered state written to {output}")
    return 0
