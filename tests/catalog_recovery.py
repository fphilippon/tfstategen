"""Recover a separate state file per lookup with the real provider binaries."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, ExitStack
import json
import logging
import os
from pathlib import Path
import re
import shutil
import ssl
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from catalog_azure import ROOT as ARM_GROUP, STORAGE_SERVICE_PROPERTIES, azure_cases
from catalog_gcp import google_cases
from cloud_import_smoke import (
    ASSETS, GCP_BUCKET, PROJECT_NUMBER, ROOT, FixtureHandler, api_server, check, provider_settings,
)


sys.path.insert(0, str(ROOT))
from tfstategen.catalog import IMPORT_IDS, LOOKUPS
from tfstategen.recovery import derive_import_id


PROVIDERS = {"aws": "aws", "gcp": "google", "azure": "azurerm"}


class CatalogHandler(FixtureHandler):
    def do_GET(self):
        request = urlsplit(self.path)
        route = unquote(request.path).rstrip("/")
        if self.server.cloud == "gcp":
            body = self.server.responses.get(route)
        else:
            path = route.lower()
            if path.startswith("/storage/") and parse_qs(request.query).get("comp") == ["properties"]:
                return self.respond(200, STORAGE_SERVICE_PROPERTIES)
            body = self.server.resources.get(path) or self.server.responses.get(("GET", path))
            if path == f"{ARM_GROUP}/resources".lower():
                expression = parse_qs(request.query).get("$filter", [""])[0]
                constraints = dict(re.findall(r"(name|resourceType) eq '([^']+)'", expression))
                body = {"value": [
                    record for record in self.server.resources.values()
                    if record["type"].count("/") == 1
                    and record["name"].lower() == constraints.get("name", "").lower()
                    and record["type"].lower() == constraints.get("resourceType", "").lower()
                ]}
        if body is not None:
            return self.respond_json(body)
        if route != "/metadata/endpoints" and not route.endswith("/providers"):
            self.server.other_requests.add(("GET", route))
        return super().do_GET()

    def do_POST(self):
        if self.server.cloud == "azure":
            answer = self.server.responses.get(("POST", urlsplit(self.path).path.lower()))
            if answer is not None:
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                return self.respond_json(answer)
            if "/oauth2/" not in self.path:
                self.server.other_requests.add(("POST", urlsplit(self.path).path))
        return super().do_POST()


@contextmanager
def catalog_api(cloud):
    with ThreadingHTTPServer(("127.0.0.1", 0), CatalogHandler) as server:
        server.cloud = cloud
        server.requests = []
        server.other_requests = set()
        if cloud == "azure":
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(ASSETS / "mock.crt", ASSETS / "mock.key")
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            endpoint = f"https://127.0.0.1:{server.server_port}"
            cases, server.resources, server.responses = azure_cases(endpoint)
        else:
            cases, server.responses = google_cases()
        server.bucket_project_number = PROJECT_NUMBER
        server.resource_names = {GCP_BUCKET, "tfstategen-azure-fixture"}
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server, cases
        finally:
            server.shutdown()
            worker.join()


@contextmanager
def aws_api(seed=None):
    from moto.server import DomainDispatcherApplication, create_backend_app
    from werkzeug.serving import make_server
    from catalog_aws import aws_cases, with_rds_write_forwarding, with_sqs_redrive_json

    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    app = with_sqs_redrive_json(with_rds_write_forwarding(DomainDispatcherApplication(create_backend_app)))
    server = make_server("127.0.0.1", 0, app, threaded=True)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}"
        _, settings, _ = provider_settings("aws", server)
        settings["region"] = "eu-west-1"
        settings["skip_requesting_account_id"] = False
        settings["endpoints"] = {key: endpoint for key in (
            "s3", "iam", "ec2", "kms", "logs", "sqs", "sns", "secretsmanager", "dynamodb",
            "lambda", "ecr", "ecs", "elbv2", "efs", "eks", "rds", "cloudwatch", "sts",
        )}
        yield settings, (seed or aws_cases)(endpoint)
    finally:
        server.shutdown()
        worker.join()
        server.server_close()


def environment(work, rc):
    return {
        "PATH": f"{ASSETS}:/usr/local/bin:/usr/bin:/bin",
        "HOME": str(work), "SSL_CERT_FILE": str(ASSETS / "mock.crt"),
        "TF_CLI_CONFIG_FILE": str(rc), "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1",
        "AWS_EC2_METADATA_DISABLED": "true", "PYTHONDONTWRITEBYTECODE": "1",
    }


def init_mirror(work, clouds):
    """Verify packed downloads once, then let fixture init calls link to them."""
    packed = work / "packed.rc"
    packed.write_text(f'provider_installation {{\n filesystem_mirror {{ path = "{ASSETS / "mirror"}" }}\n}}\n')
    mirror = work / "unpacked"
    mirror.mkdir()
    locks = {}
    for cloud in clouds:
        seed = work / f"{cloud}-mirror"
        shutil.copytree(ROOT / "examples" / cloud, seed)
        check(["terraform", "init", "-backend=false", "-input=false", "-no-color"],
              seed, environment(work, packed))
        provider_root = seed / ".terraform" / "providers" / "registry.terraform.io" / "hashicorp"
        destination = mirror / "registry.terraform.io" / "hashicorp"
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copytree(provider_root, destination, dirs_exist_ok=True, symlinks=True, copy_function=os.link)
        locks[cloud] = seed / ".terraform.lock.hcl"
    rc = work / "terraform.rc"
    rc.write_text(f'provider_installation {{\n filesystem_mirror {{ path = "{mirror}" }}\n}}\n')
    return rc, locks


def run_case(work, cloud, resource_type, case, settings, rc, lock):
    config = work / resource_type
    config.mkdir()
    shutil.copyfile(lock, config / ".terraform.lock.hcl")
    provider = PROVIDERS[cloud]
    (config / "main.tf.json").write_text(json.dumps({
        "terraform": {"required_providers": {provider: {"source": f"hashicorp/{provider}"}}},
        "provider": {provider: settings},
        "resource": {resource_type: {"fixture": case.config}},
    }, indent=2))
    for name, content in case.files.items():
        (config / name).write_bytes(content)
    env = environment(work, rc)
    state = config / "recovered.tfstate"
    address = resource_type + ".fixture"
    if rule := IMPORT_IDS.get(resource_type):
        provider_config = {"expressions": {
            key: {"constant_value": settings[key]} for key in ("project", "subscription_id") if key in settings
        }}
        declaration = {"expressions": dict.fromkeys(case.config)}
        assert derive_import_id(rule, case.config, {}, declaration, provider_config) == case.import_id, resource_type
    # Keep exercising each provider data source even where recovery can now
    # derive the import ID directly. The smoke and AWS stack tests cover the normal CLI.
    output = check([
        sys.executable, "-c",
        "from tfstategen.catalog import IMPORT_IDS; IMPORT_IDS.clear(); "
        "from tfstategen.cli import main; raise SystemExit(main())",
        "recover", "--config-dir", str(config), "--verify",
    ], ROOT, env, timeout=300)
    assert f"Discovered {address} -> {case.import_id}" in output.splitlines(), output
    assert "Verified refreshed Terraform plan has no changes" in output.splitlines(), output
    check(["terraform", "init", "-input=false", "-no-color"], config, env)
    shown = json.loads(check(["terraform", "show", "-json", str(state)], config, env))
    resources = [entry for entry in shown["values"]["root_module"]["resources"] if entry["mode"] == "managed"]
    ids = {entry["address"]: entry["values"]["id"] for entry in resources}
    assert ids == {address: case.state_id or case.import_id}, ids
    check(["terraform", "plan", "-detailed-exitcode", "-no-color", "-state=" + str(state)], config, env)
    print(f"PASS {resource_type}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cloud", choices=PROVIDERS, help="Run just one provider's matrix")
    parser.add_argument("--shard", nargs=2, type=int, metavar=("INDEX", "TOTAL"),
                        help="Run one numbered shard of the sorted rules")
    parser.add_argument("types", nargs="*", help="Optional Terraform resource types")
    args = parser.parse_args()
    selected = set(args.types) or set(LOOKUPS)
    if unknown := selected - LOOKUPS.keys():
        parser.error(f"Unknown lookup rules: {', '.join(sorted(unknown))}")
    if args.cloud:
        selected = {name for name in selected if name.startswith(PROVIDERS[args.cloud] + "_")}
    if not selected:
        parser.error("No discovery rules match the requested provider.")
    if args.shard:
        index, total = args.shard
        if not 1 <= index <= total <= len(selected):
            parser.error("--shard requires 1 <= INDEX <= TOTAL <= the number of selected rules.")
        selected = set(sorted(selected)[index - 1::total])
    clouds = [cloud for cloud, provider in PROVIDERS.items()
              if any(resource_type.startswith(provider + "_") for resource_type in selected)]
    # Each recovery repeatedly starts a provider process. Limit the number of cases
    # competing for CPU on hosted runners while retaining parallelism on larger hosts.
    available_cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    workers = min(8, available_cpus, len(selected))
    print(f"Running {len(selected)} discovery rules with {workers} workers", flush=True)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        rc, locks = init_mirror(work, clouds)
        with ExitStack() as servers, ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            http_servers = {}
            for cloud in clouds:
                if cloud == "aws":
                    settings, cases = servers.enter_context(aws_api())
                else:
                    server, cases = servers.enter_context(catalog_api(cloud))
                    http_servers[cloud] = server
                    provider, settings, values = provider_settings(cloud, server)
                    if cloud == "gcp":
                        servers.enter_context(api_server(cloud, port=443, tls=True))
                        settings.update({
                            "project": values["project_id"],
                            **{field: f"http://127.0.0.1:{server.server_port}/" for field in (
                                "iam_custom_endpoint", "secret_manager_custom_endpoint", "kms_custom_endpoint",
                                "pubsub_custom_endpoint", "big_query_custom_endpoint", "sql_custom_endpoint",
                            )},
                        })
                    else:
                        settings.update({
                            "subscription_id": values["subscription_id"], "features": {},
                            "resource_provider_registrations": "none",
                        })
                expected = {key for key in LOOKUPS if key.startswith(PROVIDERS[cloud] + "_")}
                assert cases.keys() == expected, (cloud, "missing", expected - cases.keys(),
                                                   "unregistered", cases.keys() - expected)
                for resource_type in sorted(expected & selected):
                    future = pool.submit(run_case, work, cloud, resource_type, cases[resource_type],
                                         settings, rc, locks[cloud])
                    futures[future] = resource_type
            failures = []
            for future in as_completed(futures):
                try:
                    future.result()
                except Exception as error:
                    failures.append(futures[future])
                    print(f"FAIL {futures[future]}: {error}", file=sys.stderr, flush=True)
            if failures:
                for cloud, server in http_servers.items():
                    if server.other_requests:
                        print(f"{cloud} supplemental API requests: {sorted(server.other_requests)}", file=sys.stderr)
            print(f"{len(futures) - len(failures)}/{len(futures)} discovery rules passed", flush=True)
            return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
