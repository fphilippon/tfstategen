import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, quote, urlsplit


ROOT = Path("/repo")
ASSETS = Path("/assets")
AWS_BUCKET = "tfstategen-aws-fixture"
GCP_BUCKET = "tfstategen-gcp-fixture"
PROJECT = "tfstategen-fixture-project"
PROJECT_NUMBER = "123456789012"
SUBSCRIPTION = "11111111-1111-4111-8111-111111111111"
TENANT = "22222222-2222-4222-8222-222222222222"
CLIENT_ID = "33333333-3333-4333-8333-333333333333"
GROUP = "tfstategen-azure-fixture"
GROUPS_PATH = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/"
LOCK_NAME = "protect-existing-group"
LOCK_ID = f"{GROUPS_PATH}{GROUP}/providers/Microsoft.Authorization/locks/{LOCK_NAME}"
MODULE_KEY = 'fleet["west"].module.example[9]'
ROLE = "tfstategen-fixture-role"
ROLE_ID = "AROA12345678901234567"
GCP_NETWORK = "tfstategen-fixture-network"
AZURE_NETWORK = f"{GROUP}-network"
AZURE_NETWORK_ID = f"{GROUPS_PATH}{GROUP}/providers/Microsoft.Network/virtualNetworks/{AZURE_NETWORK}"
ROLE_POLICY = json.dumps({
    "Version": "2012-10-17",
    "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"},
                   "Action": "sts:AssumeRole"}],
})


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, status, body="", content_type="application/xml", **headers):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", content_type)
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def respond_json(self, body):
        self.respond(200, json.dumps(body), "application/json")

    def do_GET(self):
        request = urlsplit(self.path)
        route, query = request.path, request.query
        self.server.requests.append((self.command, self.path))
        if self.server.cloud == "aws":
            return self.aws(route, query)
        if self.server.cloud == "gcp":
            return self.gcp(route)
        return self.azure(route)

    do_HEAD = do_GET

    def do_POST(self):
        self.server.requests.append((self.command, self.path))
        if self.server.cloud == "aws":
            body = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
            action = body.get("Action", [""])[0]
            if body.get("RoleName") != [ROLE]:
                return self.respond(400)
            if action == "GetRole":
                role = (
                    f"<Role><Path>/</Path><RoleName>{ROLE}</RoleName><RoleId>{ROLE_ID}</RoleId>"
                    f"<Arn>arn:aws:iam::123456789012:role/{ROLE}</Arn>"
                    f"<AssumeRolePolicyDocument>{quote(ROLE_POLICY)}</AssumeRolePolicyDocument>"
                    "<CreateDate>2024-01-01T00:00:00Z</CreateDate><MaxSessionDuration>3600</MaxSessionDuration>"
                    "</Role>"
                )
                return self.respond(200, f"<GetRoleResponse><GetRoleResult>{role}</GetRoleResult></GetRoleResponse>")
            lists = {"ListRolePolicies": "PolicyNames", "ListAttachedRolePolicies": "AttachedPolicies",
                     "ListRoleTags": "Tags", "ListInstanceProfilesForRole": "InstanceProfiles"}
            if action in lists:
                body = f"<{lists[action]}/><IsTruncated>false</IsTruncated>"
                return self.respond(200, f"<{action}Response><{action}Result>{body}</{action}Result></{action}Response>")
            return self.respond(400)
        if self.server.cloud != "azure" or not urlsplit(self.path).path.endswith(("/oauth2/v2.0/token", "/oauth2/token")):
            return self.respond(405)
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        claims = base64.urlsafe_b64encode(json.dumps({
            "tid": TENANT, "oid": CLIENT_ID, "appid": CLIENT_ID,
        }).encode()).decode().rstrip("=")
        self.respond_json({
            "token_type": "Bearer", "access_token": f"e30.{claims}.mock",
            "expires_in": 3600, "expires_on": "2000000000",
        })

    def aws(self, route, query):
        if route.strip("/") not in self.server.resource_names:
            return self.respond(404, "<Error><Code>NoSuchBucket</Code></Error>")
        if self.command == "HEAD":
            return self.respond(200, x_amz_bucket_region="eu-west-1")
        key = query.partition("=")[0]
        versioning = "<Status>Enabled</Status>" if self.server.versioning_enabled else ""
        available = {
            "location": "<LocationConstraint>eu-west-1</LocationConstraint>",
            "versioning": f"<VersioningConfiguration>{versioning}</VersioningConfiguration>",
            "accelerate": "<AccelerateConfiguration/>",
            "requestPayment": "<RequestPaymentConfiguration><Payer>BucketOwner</Payer></RequestPaymentConfiguration>",
            "logging": "<BucketLoggingStatus/>",
            "acl": "<AccessControlPolicy><Owner><ID>fixture-owner</ID></Owner><AccessControlList/></AccessControlPolicy>",
        }
        missing = {
            "policy": "NoSuchBucketPolicy",
            "cors": "NoSuchCORSConfiguration",
            "website": "NoSuchWebsiteConfiguration",
            "lifecycle": "NoSuchLifecycleConfiguration",
            "replication": "ReplicationConfigurationNotFoundError",
            "encryption": "ServerSideEncryptionConfigurationNotFoundError",
            "object-lock": "ObjectLockConfigurationNotFoundError",
            "tagging": "NoSuchTagSet",
        }
        if key in available:
            return self.respond(200, available[key])
        if key in missing:
            return self.respond(404, f"<Error><Code>{missing[key]}</Code></Error>")
        self.respond(400, "<Error><Code>UnknownMockOperation</Code></Error>")

    def gcp(self, route):
        if route == "/v1/userinfo":
            return self.respond_json({"email": "fixture@example.invalid"})
        bucket = route.removeprefix("/storage/v1/b/")
        if route.startswith("/storage/v1/b/") and bucket in self.server.resource_names:
            return self.respond_json({
                "kind": "storage#bucket", "id": bucket, "name": bucket,
                "location": "EU", "storageClass": "STANDARD",
                "projectNumber": self.server.bucket_project_number,
                "selfLink": f"https://storage.googleapis.com/storage/v1/b/{bucket}",
            })
        if route == f"/v1/projects/{PROJECT}/billingInfo":
            return self.respond_json({"projectId": PROJECT, "billingEnabled": False})
        if route == f"/compute/v1/projects/{PROJECT}/global/networks/{GCP_NETWORK}":
            return self.respond_json({
                "name": GCP_NETWORK, "id": "4567890123", "autoCreateSubnetworks": False,
                "routingConfig": {"routingMode": "REGIONAL"}, "mtu": 1460,
                "networkFirewallPolicyEnforcementOrder": "AFTER_CLASSIC_FIREWALL",
                "selfLink": f"https://www.googleapis.com{route}",
            })
        if route.endswith((f"/projects/{PROJECT}", f"/projects/{PROJECT_NUMBER}")):
            return self.respond_json({
                "projectId": PROJECT, "projectNumber": PROJECT_NUMBER, "name": PROJECT,
                "lifecycleState": "ACTIVE", "state": "ACTIVE",
            })
        self.respond(404)

    def azure(self, route):
        endpoint = f"https://127.0.0.1:{self.server.server_port}"
        if route == "/metadata/endpoints":
            return self.respond_json({
                "name": "AzureCloud", "resourceManager": endpoint,
                "microsoftGraphResourceId": endpoint,
                "suffixes": {
                    "storage": "core.windows.net", "keyVaultDns": "vault.azure.net",
                    "mhsmDns": "managedhsm.azure.net",
                },
                "authentication": {
                    "loginEndpoint": endpoint, "audiences": [endpoint],
                    "tenant": "common", "identityProvider": "AAD",
                },
            })
        if route.lower() == LOCK_ID.lower():
            return self.respond_json({
                "id": LOCK_ID, "name": LOCK_NAME, "type": "Microsoft.Authorization/locks",
                "properties": {"level": "CanNotDelete"},
            })
        if route.lower() == (GROUPS_PATH + GROUP + "/resources").lower():
            return self.respond_json({"value": [{
                "id": AZURE_NETWORK_ID, "name": AZURE_NETWORK,
                "type": "Microsoft.Network/virtualNetworks", "location": "westeurope",
            }]})
        if route.lower() == AZURE_NETWORK_ID.lower():
            return self.respond_json({
                "id": AZURE_NETWORK_ID, "name": AZURE_NETWORK,
                "type": "Microsoft.Network/virtualNetworks", "location": "westeurope",
                "properties": {"addressSpace": {"addressPrefixes": ["10.40.0.0/16"]},
                               "privateEndpointVNetPolicies": "Disabled",
                               "provisioningState": "Succeeded"},
            })
        group = route.rsplit("/", 1)[-1]
        if route.lower().startswith(GROUPS_PATH.lower()) and group in self.server.resource_names:
            return self.respond_json({
                "id": GROUPS_PATH + group, "name": group, "location": "westeurope",
                "properties": {"provisioningState": "Succeeded"},
            })
        if route.lower() == f"/subscriptions/{SUBSCRIPTION}":
            return self.respond_json({
                "id": route, "subscriptionId": SUBSCRIPTION, "tenantId": TENANT,
                "displayName": "fixture subscription", "state": "Enabled",
            })
        if route.lower() == f"/subscriptions/{SUBSCRIPTION}/providers":
            return self.respond_json({"value": []})
        self.respond(404)


def provider_settings(cloud, server):
    host = f"127.0.0.1:{server.server_port}"
    if cloud == "aws":
        return "aws", {
            "access_key": "test-key", "secret_key": "test-secret",
            "skip_credentials_validation": True, "skip_requesting_account_id": True,
            "skip_metadata_api_check": True, "s3_use_path_style": True,
            "endpoints": {"s3": f"http://{host}", "iam": f"http://{host}"},
        }, {"bucket_name": AWS_BUCKET, "region": "eu-west-1"}
    if cloud == "gcp":
        return "google", {
            "access_token": "fixture", "storage_custom_endpoint": f"http://{host}/storage/v1/",
            "resource_manager_custom_endpoint": f"http://{host}/",
            "resource_manager_v3_custom_endpoint": f"http://{host}/",
            "compute_custom_endpoint": f"http://{host}/compute/v1/",
            "cloud_billing_custom_endpoint": f"http://{host}/",
        }, {"bucket_name": GCP_BUCKET, "bucket_location": "EU", "project_id": PROJECT}
    return "azurerm", {
        "metadata_host": host, "tenant_id": TENANT, "client_id": CLIENT_ID,
        "client_secret": "fixture", "use_cli": False,
    }, {"subscription_id": SUBSCRIPTION, "resource_group_name": GROUP, "location": "westeurope"}


def run(command, cwd, environment, *, timeout=120):
    return subprocess.run(command, cwd=cwd, env=environment, capture_output=True, text=True, timeout=timeout)


def check(command, cwd, environment, *, timeout=120):
    result = run(command, cwd, environment, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{' '.join(map(str, command))} returned {result.returncode}\n{result.stdout}{result.stderr}")
    return result.stdout


@contextmanager
def api_server(cloud, port=0, tls=False, requests=None):
    with ThreadingHTTPServer(("127.0.0.1", port), FixtureHandler) as server:
        server.cloud = cloud
        server.requests = [] if requests is None else requests
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(ASSETS / "mock.crt", ASSETS / "mock.key")
            server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def write_module_fixture(config, cloud, provider, settings, variables, resource_type, base_name):
    aliased = cloud != "gcp"
    provider_arguments, resource_arguments, name_key = {
        "aws": ({"region": variables.get("region")}, {}, "bucket"),
        "gcp": (
            {"project": variables.get("project_id")},
            {"location": variables.get("bucket_location")}, "name",
        ),
        "azure": (
            {"subscription_id": variables.get("subscription_id"), "features": {},
             "resource_provider_registrations": "none"},
            {"location": variables.get("location")}, "name",
        ),
    }[cloud]
    root_provider = {**provider_arguments, **settings}
    tenants = {MODULE_KEY: base_name, "archive": f"{base_name}-archive"}
    root_call = {"source": "./tenant", "for_each": tenants, "stem": "${each.value}"}
    shard_call = {"source": "../shard", "count": 2, "stem": "${var.stem}-${count.index}"}
    if aliased:
        root_provider["alias"] = "mock"
        root_call["providers"] = {f"{provider}.forwarded": f"{provider}.mock"}
        shard_call["providers"] = {f"{provider}.leaf": f"{provider}.forwarded"}
        resource_arguments["provider"] = f"{provider}.leaf"

    def write(directory, body, alias=None):
        requirement = {"source": f"hashicorp/{provider}"}
        if alias:
            requirement["configuration_aliases"] = [f"{provider}.{alias}"]
        (directory / "main.tf.json").write_text(json.dumps({
            "terraform": {"required_providers": {provider: requirement}}, **body,
        }))

    (config / "main.tf").unlink()
    write(config, {"provider": {provider: root_provider}, "module": {"tenant": root_call}})
    tenant = config / "tenant"
    tenant.mkdir()
    write(tenant, {"variable": {"stem": {}}, "module": {"shard": shard_call}},
          alias="forwarded" if aliased else None)
    shard = config / "shard"
    shard.mkdir()
    write(shard, {
        "variable": {"stem": {}},
        "resource": {resource_type: {
            "counted": {**resource_arguments, "count": 2, name_key: "${var.stem}-count-${count.index}"},
            "keyed": {**resource_arguments, "for_each": "${toset([\"east\", \"west\"])}",
                      name_key: "${var.stem}-key-${each.key}"},
        }},
    }, alias="leaf" if aliased else None)

    expected = {}
    for tenant_key, stem in tenants.items():
        for index in range(2):
            module = f"module.tenant[{json.dumps(tenant_key)}].module.shard[{index}]"
            for item in range(2):
                expected[f"{module}.{resource_type}.counted[{item}]"] = f"{stem}-{index}-count-{item}"
            for label in ("east", "west"):
                expected[f'{module}.{resource_type}.keyed["{label}"]'] = f"{stem}-{index}-key-{label}"
    return expected


def managed_values(module):
    for resource in module.get("resources", []):
        if resource["mode"] == "managed":
            yield resource["address"], resource["values"]
    for child in module.get("child_modules", []):
        yield from managed_values(child)


def write_mixed_fixture(config, cloud, resource_type, base_name, override):
    resources = {}
    manual = {}
    if cloud == "aws":
        resources["aws_s3_bucket_versioning"] = {"manual": {
            "bucket": base_name, "versioning_configuration": {"status": "Enabled"},
        }}
        resources[resource_type] = {"explicit": {"bucket": f"{base_name}-manual"}}
        manual["aws_s3_bucket_versioning.manual"] = (base_name, base_name)
        manual[f"{resource_type}.explicit"] = (f"{base_name}-manual", f"{base_name}-manual")
        key, value, name = "bucket", "${aws_s3_bucket_versioning.manual.id}", base_name
    elif cloud == "gcp":
        resources["google_project"] = {"manual": {"name": PROJECT, "project_id": PROJECT}}
        manual["google_project.manual"] = (PROJECT, f"projects/{PROJECT}")
        key, value, name = (
            "name", f"{base_name}-${{google_project.manual.number}}", f"{base_name}-{PROJECT_NUMBER}"
        )
    else:
        resources["azurerm_management_lock"] = {"manual": {
            "name": LOCK_NAME, "scope": GROUPS_PATH + base_name, "lock_level": "CanNotDelete",
        }}
        manual["azurerm_management_lock.manual"] = (LOCK_ID, LOCK_ID)
        key, value, name = "name", '${split("/", azurerm_management_lock.manual.id)[4]}', base_name
    (config / "manual.tf.json").write_text(json.dumps({"resource": resources}))
    override["resource"] = {resource_type: {"existing": {key: value}}}
    return {f"{resource_type}.existing": name}, manual


def write_coverage_fixture(config, cloud):
    manual = {}
    if cloud == "aws":
        resources = {
            "aws_iam_role": {"existing": {"name": ROLE, "assume_role_policy": ROLE_POLICY}},
            "aws_s3_bucket_versioning": {"dependent": {
                "for_each": "${toset([aws_s3_bucket.existing.id])}", "bucket": "${each.key}",
                "versioning_configuration": {"status": "Enabled"},
            }},
        }
        manual[f'aws_s3_bucket_versioning.dependent["{AWS_BUCKET}"]'] = (AWS_BUCKET, AWS_BUCKET)
        automatic = {"aws_iam_role.existing": (ROLE, ROLE)}
    elif cloud == "gcp":
        resources = {"google_compute_network": {"existing": {
            "name": GCP_NETWORK, "project": "${var.project_id}", "auto_create_subnetworks": False,
        }}}
        network_id = f"projects/{PROJECT}/global/networks/{GCP_NETWORK}"
        automatic = {"google_compute_network.existing": (network_id, network_id)}
    else:
        resources = {"azurerm_virtual_network": {"dependent": {
            "name": '${split("/", azurerm_resource_group.existing.id)[4]}-network',
            "resource_group_name": "${azurerm_resource_group.existing.name}",
            "location": "westeurope", "address_space": ["10.40.0.0/16"],
        }}}
        automatic = {"azurerm_virtual_network.dependent": (AZURE_NETWORK_ID, AZURE_NETWORK_ID)}
    (config / "coverage.tf.json").write_text(json.dumps({"resource": resources}))
    return automatic, manual


def assert_catalog(provider, config, environment):
    sys.path.insert(0, str(ROOT))
    from tfstategen.catalog import LOOKUPS
    from tfstategen.recovery import uses_aws_arn

    schemas = json.loads(check(["terraform", "providers", "schema", "-json"], config, environment))
    schema = schemas["provider_schemas"][f"registry.terraform.io/hashicorp/{provider}"]
    count = 0
    for resource, rule in LOOKUPS.items():
        if not resource.startswith(f"{provider}_"):
            continue
        data = schema["data_source_schemas"][rule.data_type or resource]["block"]["attributes"]
        attributes = schema["resource_schemas"][resource]["block"]["attributes"]
        fields = rule.required | rule.optional
        outputs = set(re.findall(r"\{ref\}\.([a-zA-Z0-9_]+)", rule.identity))
        if uses_aws_arn(resource):
            outputs.add("arn")
        inputs = set(fields) | set(rule.arguments)
        assert set(fields.values()) <= set(attributes), resource
        assert inputs | outputs <= set(data), resource
        assert {name for name, spec in data.items() if spec.get("required")} <= inputs, resource
        count += 1
    print(f"PASS {provider}: {count} lookup rules match the pinned provider schema", flush=True)


def assert_report(command, config, environment, state, cloud, resource_type, base_name):
    address = f"{resource_type}.existing"
    import_id = {"aws": base_name, "gcp": f"{PROJECT}/{base_name}",
                 "azure": GROUPS_PATH + base_name}[cloud]
    checkpoint = config / "recovery-report.json"
    blocker = config / "blocker.tf.json"
    blocker.write_text(json.dumps({"resource": {"terraform_data": {"unresolved": {}}}}))
    result = run([*command, "--recovery-report", str(checkpoint)], ROOT, environment, timeout=600)
    assert result.returncode == 1, result.stdout + result.stderr
    report = json.loads(checkpoint.read_text())
    assert report["status"] == "blocked" and report["drift"] is None, report
    source = "derived" if cloud == "aws" else "discovered"
    assert report["resources"][address] == {
        "import_id": import_id, "source": source, "status": "imported",
    }, report
    assert report["resources"]["terraform_data.unresolved"]["status"] == "unresolved", report
    assert not state.exists()

    manifest = config / "imports.local.json"
    manifest.write_text(json.dumps([{"address": "terraform_data.unresolved", "id": "reviewed-id"}]))
    resumed = [*command, "--resume", str(checkpoint), "--imports", str(manifest)]
    recovery = check(resumed, ROOT, environment, timeout=600)
    assert f" {address} ->" not in recovery, recovery
    report = json.loads(checkpoint.read_text())
    assert report["status"] == "complete" and report["drift"] == [], report
    assert report["resources"][address]["source"] == source, report
    assert report["resources"]["terraform_data.unresolved"] == {
        "import_id": "reviewed-id", "source": "manual", "status": "imported",
    }, report
    assert state.exists()

    override_path = config / "mock_override.tf.json"
    override = json.loads(override_path.read_text())
    attribute = "labels" if cloud == "gcp" else "tags"
    override["resource"] = {resource_type: {"existing": {attribute: {"environment": "drift-fixture"}}}}
    override_path.write_text(json.dumps(override))
    drift_state = config / "drift.tfstate"
    result = run([*resumed, "--output", str(drift_state)], ROOT, environment, timeout=600)
    assert result.returncode == 2, result.stdout + result.stderr
    report = json.loads(checkpoint.read_text())
    assert report["status"] == "drift" and drift_state.exists(), report
    assert any(row["address"] == address and row["actions"] == ["update"]
               and attribute in row["changed_attributes"] for row in report["drift"]), report
    assert "drift-fixture" not in checkpoint.read_text()
    print(f"PASS {cloud} report: blocked recovery, resumed no-change state, and recorded drift", flush=True)


def test_cloud(parent, cloud, scenario):
    resource_type, base_name, attributes = {
        "aws": ("aws_s3_bucket", AWS_BUCKET, {"region": "eu-west-1"}),
        "gcp": ("google_storage_bucket", GCP_BUCKET, {"location": "EU", "project": PROJECT}),
        "azure": ("azurerm_resource_group", GROUP, {"location": "westeurope"}),
    }[cloud]
    mismatched_project = scenario == "wrong-project"
    with ExitStack() as servers:
        server = servers.enter_context(api_server(cloud, tls=cloud == "azure"))
        server.versioning_enabled = scenario in {"mixed", "coverage"}
        server.bucket_project_number = "987654321098" if mismatched_project else PROJECT_NUMBER
        if cloud == "gcp":
            servers.enter_context(api_server(cloud, port=443, tls=True, requests=server.requests))
        try:
            config = parent / f"{cloud}-{scenario}"
            shutil.copytree(
                ROOT / "examples" / cloud, config,
                ignore=shutil.ignore_patterns(".terraform", "*.tfstate*", "imports*.json"),
            )
            provider, settings, variables = provider_settings(cloud, server)
            manual = {}
            additional = {}
            if scenario == "modules":
                expected = write_module_fixture(config, cloud, provider, settings, variables,
                                                resource_type, base_name)
            else:
                expected = {f"{resource_type}.existing": base_name}
                override = {"provider": {provider: settings}}
                if scenario == "mixed":
                    expected, manual = write_mixed_fixture(config, cloud, resource_type, base_name, override)
                elif scenario == "coverage":
                    additional, manual = write_coverage_fixture(config, cloud)
                    if cloud == "azure":
                        settings["subscription_id"] = SUBSCRIPTION
                elif scenario == "duplicate":
                    settings_by_cloud = {
                        "aws": ({"bucket": base_name}, base_name, base_name),
                        "gcp": ({"name": base_name, "location": "EU"}, f"{PROJECT}/{base_name}", base_name),
                        "azure": ({"name": base_name, "location": "westeurope"},
                                  GROUPS_PATH + base_name, GROUPS_PATH + base_name),
                    }
                    arguments, import_id, state_id = settings_by_cloud[cloud]
                    (config / "manual.tf.json").write_text(json.dumps({
                        "resource": {resource_type: {"explicit": arguments}},
                    }))
                    manual[f"{resource_type}.explicit"] = (import_id, state_id)
                (config / "mock_override.tf.json").write_text(json.dumps(override))
            server.resource_names = set(expected.values())
            if cloud == "aws":
                server.resource_names.update(state_id for _, state_id in manual.values())
            state = config / "recovered.tfstate"
            environment = {
                "PATH": f"{ASSETS}:/usr/local/bin:/usr/bin:/bin",
                "HOME": str(parent),
                "SSL_CERT_FILE": str(ASSETS / "mock.crt"),
                "TF_CLI_CONFIG_FILE": str(parent / "terraform.rc"),
                "TF_IN_AUTOMATION": "1",
                "CHECKPOINT_DISABLE": "1",
                "AWS_EC2_METADATA_DISABLED": "true",
                "PYTHONDONTWRITEBYTECODE": "1",
                **{f"TF_VAR_{name}": value for name, value in variables.items()},
            }
            command = [sys.executable, "-m", "tfstategen", "recover", "--config-dir", str(config)]
            if manual:
                manifest = config / "imports.local.json"
                manifest.write_text(json.dumps([
                    {"address": address, "id": import_id} for address, (import_id, _) in manual.items()
                ]))
                command.extend(["--imports", str(manifest), "--discover"])
            assert not state.exists()
            if scenario == "report":
                assert_report(command, config, environment, state, cloud, resource_type, base_name)
                return
            if scenario == "duplicate":
                checkpoint = config / "recovery-report.json"
                command.extend(["--recovery-report", str(checkpoint)])
            if mismatched_project or scenario == "duplicate":
                result = run(command, ROOT, environment, timeout=600)
                assert result.returncode == 1, result.stdout + result.stderr
                reason = "does not belong to the configured project" if mismatched_project else "match the same object"
                assert reason in result.stderr, result.stderr
                assert not state.exists()
                if scenario == "duplicate":
                    report = json.loads(checkpoint.read_text())
                    assert report["status"] == "blocked", report
                    assert len(report["resources"]) == 2, report
                    assert all(row["status"] == "ambiguous" and row["candidate_ids"]
                               and row["related_addresses"] for row in report["resources"].values()), report
                print(f"PASS {cloud} {scenario}: {reason} check rejected recovery before publication", flush=True)
                return
            recovery = check(command, ROOT, environment, timeout=600)
            state_ids = {address: GROUPS_PATH + name if cloud == "azure" else name
                         for address, name in expected.items()}
            derived_base = cloud == "aws" or (cloud == "azure" and scenario in {"coverage", "modules"})
            source = "Derived" if derived_base else "Discovered"
            for address, state_id in state_ids.items():
                import_id = f"{PROJECT}/{state_id}" if cloud == "gcp" else state_id
                assert f"{source} {address} -> {import_id}" in recovery.splitlines(), recovery
            for address, (import_id, state_id) in additional.items():
                assert f"Derived {address} -> {import_id}" in recovery.splitlines(), recovery
                state_ids[address] = state_id
            for address, (_, state_id) in manual.items():
                assert not any(f"{source} {address} ->" in recovery for source in ("Derived", "Discovered")), recovery
                state_ids[address] = state_id
            check(["terraform", "init", "-input=false", "-no-color"], config, environment)
            if scenario == "coverage":
                assert_catalog(provider, config, environment)
            listed = check(["terraform", "state", "list", f"-state={state}"], config, environment)
            assert sorted(listed.splitlines()) == sorted(state_ids), listed
            shown = json.loads(check(["terraform", "show", "-json", str(state)], config, environment))
            values = dict(managed_values(shown["values"]["root_module"]))
            assert {address: value["id"] for address, value in values.items()} == state_ids, values
            for address in expected:
                for name, value in attributes.items():
                    assert values[address][name] == value, values[address]
            check(["terraform", "plan", "-detailed-exitcode", "-no-color", f"-state={state}"], config, environment)
            print(f"PASS {cloud} {scenario}: {len(state_ids)} resources imported, validated and planned with no changes",
                  flush=True)
        except Exception:
            print(f"{cloud} API requests: {server.requests}", flush=True)
            raise


def main():
    with tempfile.TemporaryDirectory() as directory:
        parent = Path(directory)
        (parent / "terraform.rc").write_text(f'provider_installation {{\n filesystem_mirror {{ path = "{ASSETS / "mirror"}" }}\n}}\n')
        failures = []
        scenarios = [(cloud, scenario) for scenario in ("report", "duplicate", "coverage", "mixed", "root", "modules")
                     for cloud in ("aws", "gcp", "azure")]
        scenarios.append(("gcp", "wrong-project"))
        for cloud, scenario in scenarios:
            try:
                test_cloud(parent, cloud, scenario)
            except Exception as error:
                failures.append(cloud)
                print(f"FAIL {cloud} {scenario}: {error}", file=sys.stderr, flush=True)
        return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
