"""HTTP responses and matching Terraform inputs for each Google lookup."""

from catalog_case import Case
from cloud_import_smoke import GCP_BUCKET, GCP_NETWORK, PROJECT, PROJECT_NUMBER


REGION = "europe-west1"
ZONE = REGION + "-b"
PROJECT_PATH = f"projects/{PROJECT}"
COMPUTE_HOST = "https://www.googleapis.com/compute/v1/"
NETWORK = f"{PROJECT_PATH}/global/networks/{GCP_NETWORK}"
SUBNET = f"{PROJECT_PATH}/regions/{REGION}/subnetworks/fixture-subnet"
DISK = f"{PROJECT_PATH}/zones/{ZONE}/disks/fixture-disk"
ACCOUNT = f"fixture-sa@{PROJECT}.iam.gserviceaccount.com"
KEY_RING = f"{PROJECT_PATH}/locations/global/keyRings/fixture-ring"
KMS_KEY = f"{KEY_RING}/cryptoKeys/fixture-key"


def google_cases():
    cases = {}
    responses = {}

    def add(kind, config, import_id, state_id=None):
        cases[f"google_{kind}"] = Case(config, import_id, state_id)

    def compute(path, **props):
        responses["/compute/v1/" + path] = {
            "id": "4567890123", "name": path.rsplit("/", 1)[-1],
            "selfLink": COMPUTE_HOST + path, **props,
        }

    add("storage_bucket", {"name": GCP_BUCKET, "location": "EU"},
        f"{PROJECT}/{GCP_BUCKET}", GCP_BUCKET)
    add("project", {"name": PROJECT, "project_id": PROJECT}, PROJECT_PATH)
    add("compute_network", {"name": GCP_NETWORK, "auto_create_subnetworks": False}, NETWORK)
    add("compute_subnetwork", {"name": "fixture-subnet", "region": REGION, "network": NETWORK,
                               "ip_cidr_range": "10.40.1.0/24"}, SUBNET)
    compute(SUBNET, network=COMPUTE_HOST + NETWORK, region=COMPUTE_HOST + f"{PROJECT_PATH}/regions/{REGION}",
            ipCidrRange="10.40.1.0/24", privateIpGoogleAccess=False, purpose="PRIVATE", stackType="IPV4_ONLY")

    add("compute_disk", {"name": "fixture-disk", "zone": ZONE, "size": 20, "type": "pd-standard"}, DISK)
    machine_type = f"{PROJECT_PATH}/zones/{ZONE}/machineTypes/e2-micro"
    compute(DISK, sizeGb="20", type=COMPUTE_HOST + f"{PROJECT_PATH}/zones/{ZONE}/diskTypes/pd-standard",
            zone=COMPUTE_HOST + f"{PROJECT_PATH}/zones/{ZONE}", status="READY",
            physicalBlockSizeBytes="4096")
    instance = f"{PROJECT_PATH}/zones/{ZONE}/instances/fixture-vm"
    add("compute_instance", {"name": "fixture-vm", "zone": ZONE, "machine_type": "e2-micro",
                             "boot_disk": {"source": DISK, "auto_delete": True},
                             "network_interface": [{"network": NETWORK, "subnetwork": SUBNET}]}, instance)
    compute(instance, zone=COMPUTE_HOST + f"{PROJECT_PATH}/zones/{ZONE}",
            machineType=COMPUTE_HOST + machine_type, status="RUNNING",
            metadata={"fingerprint": "Zml4dHVyZQ==", "items": []},
            tags={"fingerprint": "Zml4dHVyZQ==", "items": []},
            disks=[{"autoDelete": True, "boot": True, "deviceName": "fixture-disk",
                    "mode": "READ_WRITE", "source": COMPUTE_HOST + DISK, "type": "PERSISTENT"}],
            networkInterfaces=[{"name": "nic0", "network": COMPUTE_HOST + NETWORK,
                                "subnetwork": COMPUTE_HOST + SUBNET, "networkIP": "10.40.1.4",
                                "stackType": "IPV4_ONLY"}],
            scheduling={"automaticRestart": True, "onHostMaintenance": "MIGRATE",
                        "preemptible": False, "provisioningModel": "STANDARD"})

    address = f"{PROJECT_PATH}/regions/{REGION}/addresses/fixture-address"
    add("compute_address", {"name": "fixture-address", "region": REGION}, address)
    compute(address, region=COMPUTE_HOST + f"{PROJECT_PATH}/regions/{REGION}", address="192.0.2.10",
            addressType="EXTERNAL", networkTier="PREMIUM", status="RESERVED")
    global_address = f"{PROJECT_PATH}/global/addresses/fixture-global-address"
    add("compute_global_address", {"name": "fixture-global-address"}, global_address)
    compute(global_address, address="192.0.2.11", addressType="EXTERNAL", ipVersion="IPV4",
            status="RESERVED")

    sa = f"{PROJECT_PATH}/serviceAccounts/{ACCOUNT}"
    add("service_account", {"account_id": "fixture-sa", "display_name": "Fixture account"}, sa)
    responses[f"/v1/{sa}"] = {"name": sa, "projectId": PROJECT, "email": ACCOUNT,
                              "uniqueId": "123456789012345678901", "displayName": "Fixture account"}
    responses[f"/v1/projects/-/serviceAccounts/{ACCOUNT}"] = responses[f"/v1/{sa}"]

    secret = f"{PROJECT_PATH}/secrets/fixture-secret"
    add("secret_manager_secret", {"secret_id": "fixture-secret", "replication": {"auto": {}}}, secret)
    responses[f"/v1/{secret}"] = {"name": secret, "replication": {"automatic": {}},
                                 "createTime": "2025-01-01T00:00:00Z"}

    add("kms_key_ring", {"name": "fixture-ring", "location": "global"}, KEY_RING)
    responses[f"/v1/{KEY_RING}"] = {"name": KEY_RING, "createTime": "2025-01-01T00:00:00Z"}
    add("kms_crypto_key", {"name": "fixture-key", "key_ring": KEY_RING}, KMS_KEY)
    responses[f"/v1/{KMS_KEY}"] = {
        "name": KMS_KEY, "purpose": "ENCRYPT_DECRYPT",
        "versionTemplate": {"algorithm": "GOOGLE_SYMMETRIC_ENCRYPTION", "protectionLevel": "SOFTWARE"},
        "createTime": "2025-01-01T00:00:00Z", "destroyScheduledDuration": "86400s",
    }

    topic = f"{PROJECT_PATH}/topics/fixture-topic"
    add("pubsub_topic", {"name": "fixture-topic"}, topic)
    responses[f"/v1/{topic}"] = {"name": topic}
    subscription = f"{PROJECT_PATH}/subscriptions/fixture-subscription"
    add("pubsub_subscription", {"name": "fixture-subscription", "topic": topic}, subscription)
    responses[f"/v1/{subscription}"] = {"name": subscription, "topic": topic, "ackDeadlineSeconds": 10,
                                       "messageRetentionDuration": "604800s",
                                       "expirationPolicy": {"ttl": "2678400s"}}

    dataset = f"{PROJECT_PATH}/datasets/fixture_dataset"
    add("bigquery_dataset", {"dataset_id": "fixture_dataset", "location": "EU"}, dataset)
    data = {"id": f"{PROJECT}:fixture_dataset",
            "datasetReference": {"projectId": PROJECT, "datasetId": "fixture_dataset"},
            "location": "EU", "selfLink": f"https://bigquery.googleapis.com/bigquery/v2/{dataset}"}
    responses[f"/bigquery/v2/{dataset}"] = data
    responses[f"/{dataset}"] = data

    sql = f"{PROJECT_PATH}/instances/fixture-sql"
    add("sql_database_instance", {"name": "fixture-sql", "region": REGION,
                                   "database_version": "POSTGRES_15",
                                   "settings": {"tier": "db-custom-1-3840"}}, sql, "fixture-sql")
    data = {"name": "fixture-sql", "project": PROJECT, "region": REGION,
            "databaseVersion": "POSTGRES_15", "state": "RUNNABLE",
            "connectionName": f"{PROJECT}:{REGION}:fixture-sql",
            "selfLink": f"https://sqladmin.googleapis.com/sql/v1beta4/{sql}",
            "settings": {"tier": "db-custom-1-3840", "dataDiskType": "PD_SSD", "dataDiskSizeGb": "10",
                         "availabilityType": "ZONAL", "pricingPlan": "PER_USE",
                         "storageAutoResize": True, "activationPolicy": "ALWAYS",
                         "ipConfiguration": {"ipv4Enabled": True}}}
    for prefix in ("", "sql/v1beta4/", "v1beta4/"):
        responses[f"/{prefix}{sql}"] = data
    for path, data in tuple(responses.items()):
        if path.startswith("/v1/"):
            responses.setdefault(path.removeprefix("/v1"), data)
            responses.setdefault("/v1" + path, data)
    return cases, responses
