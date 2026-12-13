"""Provider-backed lookup rules, with import IDs distinct from lookup arguments."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Lookup:
    required: dict[str, str]
    optional: dict[str, str] = field(default_factory=dict)
    identity: str = "{ref}.id"
    data_type: str | None = None
    arguments: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ImportID:
    required: tuple[str, ...]
    separator: str = "/"
    optional: tuple[str, ...] = ()

    def derive(self, values: dict, unknown: dict) -> str | None:
        if any(unknown.get(name) for name in (*self.required, *self.optional)):
            return None
        parts = [values.get(name) for name in self.required]
        parts.extend(values[name] for name in self.optional if values.get(name) not in (None, ""))
        if all(isinstance(part, str) and part.strip() and "\0" not in part for part in parts):
            return self.separator.join(parts)
        return None


S3_BUCKET_IMPORTS = {
    "aws_s3_bucket", "aws_s3_bucket_ownership_controls", "aws_s3_bucket_public_access_block",
    "aws_s3_bucket_server_side_encryption_configuration", "aws_s3_bucket_versioning",
}

# Terraform import IDs that can be formed from evaluated configuration values
# alone. Leave provider-assigned IDs and IDs that need a scope lookup to LOOKUPS.
IMPORT_IDS = {
    **{kind: ImportID(("bucket",)) for kind in S3_BUCKET_IMPORTS},
    "aws_s3_bucket_server_side_encryption_configuration": ImportID(("bucket",), ",", ("expected_bucket_owner",)),
    "aws_s3_bucket_versioning": ImportID(("bucket",), ",", ("expected_bucket_owner",)),
    "aws_cloudwatch_log_group": ImportID(("name",)),
    "aws_db_instance": ImportID(("identifier",)),
    "aws_dynamodb_table": ImportID(("name",)),
    "aws_ecr_repository": ImportID(("name",)),
    "aws_ecs_cluster": ImportID(("name",)),
    "aws_eks_cluster": ImportID(("name",)),
    "aws_iam_group": ImportID(("name",)),
    "aws_iam_instance_profile": ImportID(("name",)),
    "aws_iam_role": ImportID(("name",)),
    "aws_iam_role_policy_attachment": ImportID(("role", "policy_arn")),
    "aws_iam_user": ImportID(("name",)),
    "aws_kms_alias": ImportID(("name",)),
    "aws_lambda_function": ImportID(("function_name",)),
    "aws_rds_cluster": ImportID(("cluster_identifier",)),
}


def named(field_name: str = "name", identity: str = "{ref}.id") -> Lookup:
    return Lookup({field_name: field_name}, identity=identity)


def google(fields: tuple[str, ...], identity: str) -> Lookup:
    optional = {"project": "project", **{key: key for key in fields if key in {"zone", "region"}}}
    return Lookup({key: key for key in fields if key not in optional}, optional, identity)


def regional_google(collection: str, scope: str) -> Lookup:
    return google(
        ("name", scope),
        f'format("projects/%s/{scope}s/%s/{collection}/%s", '
        f'{{ref}}.project, basename({{ref}}.{scope}), {{ref}}.name)',
    )


def azure_resource(arm_type: str) -> Lookup:
    return Lookup(
        {"name": "name", "resource_group_name": "resource_group_name"},
        identity="try(one({ref}.resources).id, null)",
        data_type="azurerm_resources",
        arguments={"type": arm_type},
    )


LOOKUPS = {
    "aws_s3_bucket": named("bucket"),
    "aws_vpc": Lookup({"cidr_block": "cidr_block"}, {"tags": "tags"}),
    "aws_subnet": Lookup({"vpc_id": "vpc_id", "cidr_block": "cidr_block"}, {"tags": "tags"}),
    "aws_security_group": Lookup({"name": "name", "vpc_id": "vpc_id"}),
    "aws_instance": Lookup({"instance_tags": "tags"}),
    "aws_eip": Lookup({"tags": "tags"}),
    "aws_iam_role": named(identity="{ref}.name"),
    "aws_iam_user": Lookup({"user_name": "name"}, identity="{ref}.user_name"),
    "aws_iam_group": Lookup({"group_name": "name"}, identity="{ref}.group_name"),
    "aws_iam_policy": named(identity="{ref}.arn"),
    "aws_iam_instance_profile": named(identity="{ref}.name"),
    "aws_kms_alias": named(identity="{ref}.name"),
    "aws_cloudwatch_log_group": named(identity="{ref}.name"),
    "aws_sqs_queue": named(identity="{ref}.url"),
    "aws_sns_topic": named(identity="{ref}.arn"),
    "aws_secretsmanager_secret": named(identity="{ref}.arn"),
    "aws_dynamodb_table": named(identity="{ref}.name"),
    "aws_lambda_function": named("function_name", "{ref}.function_name"),
    "aws_ecr_repository": named(identity="{ref}.name"),
    "aws_ecs_cluster": Lookup({"cluster_name": "name"}, identity="{ref}.cluster_name"),
    "aws_lb": named(identity="{ref}.arn"),
    "aws_lb_target_group": named(identity="{ref}.arn"),
    "aws_efs_file_system": named("creation_token", "{ref}.file_system_id"),
    "aws_eks_cluster": named(identity="{ref}.name"),
    "aws_rds_cluster": named("cluster_identifier", "{ref}.cluster_identifier"),
    "aws_db_instance": Lookup({"db_instance_identifier": "identifier"},
                              identity="{ref}.db_instance_identifier"),
    "google_storage_bucket": google(("name",), "{ref}.id"),
    "google_project": named("project_id"),
    "google_compute_network": google(
        ("name",), 'format("projects/%s/global/networks/%s", {ref}.project, {ref}.name)'
    ),
    "google_compute_subnetwork": regional_google("subnetworks", "region"),
    "google_compute_instance": regional_google("instances", "zone"),
    "google_compute_disk": regional_google("disks", "zone"),
    "google_compute_address": regional_google("addresses", "region"),
    "google_compute_global_address": google(
        ("name",), 'format("projects/%s/global/addresses/%s", {ref}.project, {ref}.name)'
    ),
    "google_service_account": google(("account_id",), "{ref}.name"),
    "google_secret_manager_secret": google(("secret_id",), "{ref}.name"),
    "google_kms_key_ring": google(
        ("name", "location"), 'format("projects/%s/locations/%s/keyRings/%s", '
        '{ref}.project, {ref}.location, {ref}.name)'
    ),
    "google_kms_crypto_key": Lookup(
        {"name": "name", "key_ring": "key_ring"},
        identity='format("%s/cryptoKeys/%s", {ref}.key_ring, {ref}.name)',
    ),
    "google_pubsub_topic": google(
        ("name",), 'format("projects/%s/topics/%s", {ref}.project, {ref}.name)'
    ),
    "google_pubsub_subscription": google(
        ("name",), 'format("projects/%s/subscriptions/%s", {ref}.project, {ref}.name)'
    ),
    "google_bigquery_dataset": google(
        ("dataset_id",), 'format("projects/%s/datasets/%s", {ref}.project, {ref}.dataset_id)'
    ),
    "google_sql_database_instance": google(
        ("name",), 'format("projects/%s/instances/%s", {ref}.project, {ref}.name)'
    ),
    "azurerm_resource_group": named(),
    "azurerm_subnet": Lookup({
        "name": "name", "resource_group_name": "resource_group_name",
        "virtual_network_name": "virtual_network_name",
    }),
    **{
        f"azurerm_{resource}": azure_resource(arm_type)
        for resource, arm_type in {
            "application_security_group": "Microsoft.Network/applicationSecurityGroups",
            "api_management": "Microsoft.ApiManagement/service",
            "application_gateway": "Microsoft.Network/applicationGateways",
            "application_insights": "Microsoft.Insights/components",
            "availability_set": "Microsoft.Compute/availabilitySets",
            "bastion_host": "Microsoft.Network/bastionHosts",
            "cognitive_account": "Microsoft.CognitiveServices/accounts",
            "container_registry": "Microsoft.ContainerRegistry/registries",
            "cosmosdb_account": "Microsoft.DocumentDB/databaseAccounts",
            "dns_zone": "Microsoft.Network/dnsZones",
            "eventhub_namespace": "Microsoft.EventHub/namespaces",
            "firewall": "Microsoft.Network/azureFirewalls",
            "key_vault": "Microsoft.KeyVault/vaults",
            "kubernetes_cluster": "Microsoft.ContainerService/managedClusters",
            "lb": "Microsoft.Network/loadBalancers",
            "log_analytics_workspace": "Microsoft.OperationalInsights/workspaces",
            "managed_disk": "Microsoft.Compute/disks",
            "monitor_action_group": "Microsoft.Insights/actionGroups",
            "mssql_server": "Microsoft.Sql/servers",
            "nat_gateway": "Microsoft.Network/natGateways",
            "network_interface": "Microsoft.Network/networkInterfaces",
            "network_security_group": "Microsoft.Network/networkSecurityGroups",
            "network_watcher": "Microsoft.Network/networkWatchers",
            "postgresql_flexible_server": "Microsoft.DBforPostgreSQL/flexibleServers",
            "private_dns_zone": "Microsoft.Network/privateDnsZones",
            "public_ip": "Microsoft.Network/publicIPAddresses",
            "recovery_services_vault": "Microsoft.RecoveryServices/vaults",
            "route_table": "Microsoft.Network/routeTables",
            "servicebus_namespace": "Microsoft.ServiceBus/namespaces",
            "service_plan": "Microsoft.Web/serverFarms",
            "storage_account": "Microsoft.Storage/storageAccounts",
            "user_assigned_identity": "Microsoft.ManagedIdentity/userAssignedIdentities",
            "virtual_network": "Microsoft.Network/virtualNetworks",
        }.items()
    },
}
