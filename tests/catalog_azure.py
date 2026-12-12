"""ARM responses and matching Terraform inputs for each Azure lookup."""

from catalog_case import Case
from cloud_import_smoke import (
    AZURE_NETWORK, AZURE_NETWORK_ID, CLIENT_ID, GROUP, GROUPS_PATH, SUBSCRIPTION, TENANT,
)


ROOT = GROUPS_PATH + GROUP
SUBNET_ID = f"{AZURE_NETWORK_ID}/subnets/fixture-subnet"
PIP_ID = f"{ROOT}/providers/Microsoft.Network/publicIPAddresses/fixture-ip"
STORAGE_SERVICE_PROPERTIES = """<?xml version="1.0"?>
<StorageServiceProperties>
  <Logging><Version>1.0</Version><Delete>false</Delete><Read>false</Read><Write>false</Write>
    <RetentionPolicy><Enabled>false</Enabled></RetentionPolicy></Logging>
  <HourMetrics><Version>1.0</Version><Enabled>false</Enabled>
    <RetentionPolicy><Enabled>false</Enabled></RetentionPolicy></HourMetrics>
  <MinuteMetrics><Version>1.0</Version><Enabled>false</Enabled>
    <RetentionPolicy><Enabled>false</Enabled></RetentionPolicy></MinuteMetrics>
  <StaticWebsite><Enabled>false</Enabled></StaticWebsite>
</StorageServiceProperties>"""


def azure_cases(endpoint):
    cases = {}
    resources = {}
    responses = {}

    def add(kind, arm_type, name, args=None, props=None, *, extra=None, located=True):
        resource_id = f"{ROOT}/providers/{arm_type}/{name}"
        config = {"name": name, "resource_group_name": GROUP, **(args or {})}
        payload = {"id": resource_id, "name": name, "type": arm_type,
                   "properties": {"provisioningState": "Succeeded", **(props or {})}, **(extra or {})}
        if located:
            config.setdefault("location", payload.get("location", "westeurope"))
            payload.setdefault("location", config["location"])
            payload.setdefault("tags", {})
        cases[f"azurerm_{kind}"] = Case(config, resource_id)
        resources[resource_id.lower()] = payload
        return resource_id

    def response(verb, path, body):
        responses[verb, path.lower()] = body

    cases["azurerm_resource_group"] = Case({"name": GROUP, "location": "westeurope"}, ROOT)
    cases["azurerm_subnet"] = Case({
        "name": "fixture-subnet", "resource_group_name": GROUP, "virtual_network_name": AZURE_NETWORK,
        "address_prefixes": ["10.40.1.0/24"],
    }, SUBNET_ID)
    resources[SUBNET_ID.lower()] = {
        "id": SUBNET_ID, "name": "fixture-subnet", "type": "Microsoft.Network/virtualNetworks/subnets",
        "properties": {"addressPrefix": "10.40.1.0/24", "privateEndpointNetworkPolicies": "Disabled",
                       "privateLinkServiceNetworkPolicies": "Enabled", "defaultOutboundAccess": True},
    }
    add("virtual_network", "Microsoft.Network/virtualNetworks", AZURE_NETWORK,
        {"address_space": ["10.40.0.0/16"]},
        {"addressSpace": {"addressPrefixes": ["10.40.0.0/16"]},
         "privateEndpointVNetPolicies": "Disabled"})
    add("application_security_group", "Microsoft.Network/applicationSecurityGroups", "fixture-asg")
    add("network_security_group", "Microsoft.Network/networkSecurityGroups", "fixture-nsg",
        props={"securityRules": []})
    add("route_table", "Microsoft.Network/routeTables", "fixture-routes",
        props={"disableBgpRoutePropagation": False, "routes": []})
    add("public_ip", "Microsoft.Network/publicIPAddresses", "fixture-ip", {"allocation_method": "Static"},
        {"publicIPAllocationMethod": "Static", "publicIPAddressVersion": "IPv4", "idleTimeoutInMinutes": 4,
         "ipAddress": "192.0.2.31"}, extra={"sku": {"name": "Standard", "tier": "Regional"}})
    nic = add("network_interface", "Microsoft.Network/networkInterfaces", "fixture-nic",
              {"ip_configuration": {"name": "primary", "subnet_id": SUBNET_ID,
                                    "private_ip_address_allocation": "Dynamic"}},
              {"enableIPForwarding": False, "enableAcceleratedNetworking": False})
    resources[nic.lower()]["properties"]["ipConfigurations"] = [{
        "name": "primary", "id": f"{nic}/ipConfigurations/primary",
        "properties": {"subnet": {"id": SUBNET_ID}, "privateIPAllocationMethod": "Dynamic",
                       "privateIPAddress": "10.40.1.4", "privateIPAddressVersion": "IPv4", "primary": True},
    }]
    add("network_watcher", "Microsoft.Network/networkWatchers", "fixture-watcher")
    add("nat_gateway", "Microsoft.Network/natGateways", "fixture-nat",
        props={"idleTimeoutInMinutes": 4}, extra={"sku": {"name": "Standard"}})
    add("firewall", "Microsoft.Network/azureFirewalls", "fixture-firewall",
        {"sku_name": "AZFW_VNet", "sku_tier": "Standard"},
        {"sku": {"name": "AZFW_VNet", "tier": "Standard"}, "threatIntelMode": "Alert",
         "additionalProperties": {}})
    lb = add("lb", "Microsoft.Network/loadBalancers", "fixture-lb",
             {"sku": "Standard", "frontend_ip_configuration": {"name": "public", "public_ip_address_id": PIP_ID}},
             extra={"sku": {"name": "Standard", "tier": "Regional"}})
    resources[lb.lower()]["properties"]["frontendIPConfigurations"] = [{
        "name": "public", "id": f"{lb}/frontendIPConfigurations/public",
        "properties": {"publicIPAddress": {"id": PIP_ID}, "privateIPAllocationMethod": "Dynamic",
                       "privateIPAddressVersion": "IPv4"},
    }]
    bastion_subnet = f"{AZURE_NETWORK_ID}/subnets/AzureBastionSubnet"
    bastion = add("bastion_host", "Microsoft.Network/bastionHosts", "fixture-bastion",
                  {"ip_configuration": {"name": "primary", "subnet_id": bastion_subnet,
                                        "public_ip_address_id": PIP_ID}},
                  {"scaleUnits": 2}, extra={"sku": {"name": "Basic"}})
    resources[bastion.lower()]["properties"]["ipConfigurations"] = [{
        "name": "primary", "id": f"{bastion}/bastionHostIpConfigurations/primary",
        "properties": {"subnet": {"id": bastion_subnet}, "publicIPAddress": {"id": PIP_ID},
                       "privateIPAllocationMethod": "Dynamic"},
    }]
    gateway = add("application_gateway", "Microsoft.Network/applicationGateways", "fixture-gateway",
                  {"sku": {"name": "Standard_v2", "tier": "Standard_v2", "capacity": 1},
                   "gateway_ip_configuration": {"name": "gateway", "subnet_id": SUBNET_ID},
                   "frontend_port": {"name": "http", "port": 80},
                   "frontend_ip_configuration": {"name": "public", "public_ip_address_id": PIP_ID},
                   "backend_address_pool": {"name": "backend"},
                   "backend_http_settings": {"name": "http", "cookie_based_affinity": "Disabled",
                                             "port": 80, "protocol": "Http", "request_timeout": 30},
                   "http_listener": {"name": "http", "frontend_ip_configuration_name": "public",
                                     "frontend_port_name": "http", "protocol": "Http"},
                   "request_routing_rule": {"name": "basic", "priority": 100, "rule_type": "Basic",
                                            "http_listener_name": "http", "backend_address_pool_name": "backend",
                                            "backend_http_settings_name": "http"}},
                  {"sku": {"name": "Standard_v2", "tier": "Standard_v2", "capacity": 1}, "enableHttp2": False})
    def gateway_ref(collection, name):
        return {"id": f"{gateway}/{collection}/{name}"}

    gateway_blocks = {
        "gatewayIPConfigurations": ("gateway", {"subnet": {"id": SUBNET_ID}}),
        "frontendPorts": ("http", {"port": 80}),
        "frontendIPConfigurations": ("public", {"publicIPAddress": {"id": PIP_ID},
                                               "privateIPAllocationMethod": "Dynamic"}),
        "backendAddressPools": ("backend", {"backendAddresses": []}),
        "backendHttpSettingsCollection": ("http", {"cookieBasedAffinity": "Disabled", "port": 80,
                                                   "protocol": "Http", "requestTimeout": 30}),
        "httpListeners": ("http", {"protocol": "Http", "frontendPort": gateway_ref("frontendPorts", "http"),
                                     "frontendIPConfiguration": gateway_ref("frontendIPConfigurations", "public")}),
        "requestRoutingRules": ("basic", {"ruleType": "Basic", "priority": 100,
                                          "httpListener": gateway_ref("httpListeners", "http"),
                                          "backendAddressPool": gateway_ref("backendAddressPools", "backend"),
                                          "backendHttpSettings": gateway_ref("backendHttpSettingsCollection", "http")}),
    }
    for collection, (name, props) in gateway_blocks.items():
        resources[gateway.lower()]["properties"][collection] = [{
            "name": name, **gateway_ref(collection, name), "properties": props,
        }]

    add("availability_set", "Microsoft.Compute/availabilitySets", "fixture-availability",
        props={"platformFaultDomainCount": 3, "platformUpdateDomainCount": 5},
        extra={"sku": {"name": "Aligned"}})
    add("managed_disk", "Microsoft.Compute/disks", "fixture-disk",
        {"storage_account_type": "Standard_LRS", "create_option": "Empty", "disk_size_gb": 16},
        {"diskSizeGB": 16, "creationData": {"createOption": "Empty"}, "networkAccessPolicy": "AllowAll",
         "publicNetworkAccess": "Enabled", "diskState": "Unattached"}, extra={"sku": {"name": "Standard_LRS"}})
    add("user_assigned_identity", "Microsoft.ManagedIdentity/userAssignedIdentities", "fixture-identity",
        props={"clientId": CLIENT_ID, "principalId": CLIENT_ID, "tenantId": TENANT})
    dns = add("dns_zone", "Microsoft.Network/dnsZones", "fixture.example", located=False,
              props={"zoneType": "Public", "nameServers": ["ns1.example.invalid"]}, extra={"location": "global"})
    private_dns = add("private_dns_zone", "Microsoft.Network/privateDnsZones", "private.example", located=False,
                      extra={"location": "global"})
    for zone in (dns, private_dns):
        response("GET", f"{zone}/SOA/@", {"properties": {
            "ttl": 3600, "SOARecord": {"host": "ns1.example.invalid", "email": "dns.example.invalid",
                                      "serialNumber": 1, "refreshTime": 3600, "retryTime": 300,
                                      "expireTime": 2419200, "minimumTTL": 300},
        }})

    registry = add("container_registry", "Microsoft.ContainerRegistry/registries", "fixturecatalog",
                  {"sku": "Standard"}, {"adminUserEnabled": False, "publicNetworkAccess": "Enabled",
                                       "zoneRedundancy": "Disabled", "networkRuleBypassOptions": "AzureServices",
                                       "policies": {"exportPolicy": {"status": "enabled"},
                                                    "trustPolicy": {"status": "disabled"}},
                                       "loginServer": "fixturecatalog.azurecr.io"},
                  extra={"sku": {"name": "Standard", "tier": "Standard"}})
    response("POST", f"{registry}/listCredentials", {"username": "fixture", "passwords": []})
    response("GET", f"{registry}/replications", {"value": []})
    add("key_vault", "Microsoft.KeyVault/vaults", "fixture-vault", {"tenant_id": TENANT, "sku_name": "standard"},
        {"tenantId": TENANT, "sku": {"name": "standard", "family": "A"}, "accessPolicies": [],
         "enableSoftDelete": True, "softDeleteRetentionInDays": 90, "enablePurgeProtection": False,
         "enableRbacAuthorization": False, "publicNetworkAccess": "Enabled", "vaultUri": endpoint + "/"})
    response("GET", "/certificates/contacts", {"contacts": []})
    response("GET", "/certificates/contacts/", {"contacts": []})
    workspace = add("log_analytics_workspace", "Microsoft.OperationalInsights/workspaces", "fixture-logs",
                    props={"customerId": CLIENT_ID, "retentionInDays": 30, "sku": {"name": "PerGB2018"},
                           "publicNetworkAccessForIngestion": "Enabled", "publicNetworkAccessForQuery": "Enabled",
                           "features": {"enableLogAccessUsingOnlyResourcePermissions": True}})
    response("POST", f"{workspace}/sharedKeys", {"primarySharedKey": "fixture", "secondarySharedKey": "fixture"})
    insights = add("application_insights", "Microsoft.Insights/components", "fixture-insights", {"application_type": "web"},
                   {"Application_Type": "web", "RetentionInDays": 90, "SamplingPercentage": 100,
                    "publicNetworkAccessForIngestion": "Enabled", "publicNetworkAccessForQuery": "Enabled",
                    "IngestionMode": "ApplicationInsights"}, extra={"kind": "web"})
    response("GET", f"{insights}/currentbillingfeatures", {"CurrentBillingFeatures": [], "DataVolumeCap": {
        "Cap": 100, "WarningThreshold": 90, "StopSendNotificationWhenHitCap": False,
    }})
    add("monitor_action_group", "Microsoft.Insights/actionGroups", "fixture-action",
        {"short_name": "fixture"}, {"groupShortName": "fixture", "enabled": True,
                                    "emailReceivers": [], "smsReceivers": []}, extra={"location": "global"})
    add("service_plan", "Microsoft.Web/serverFarms", "fixture-plan", {"os_type": "Linux", "sku_name": "B1"},
        {"reserved": True, "perSiteScaling": False, "zoneRedundant": False},
        extra={"kind": "linux", "sku": {"name": "B1", "tier": "Basic", "size": "B1", "family": "B", "capacity": 1}})
    apim = add("api_management", "Microsoft.ApiManagement/service", "fixture-api",
               {"publisher_name": "Fixture", "publisher_email": "fixture@example.invalid", "sku_name": "Consumption_0"},
               {"publisherName": "Fixture", "publisherEmail": "fixture@example.invalid",
                "virtualNetworkType": "None", "publicNetworkAccess": "Enabled", "hostnameConfigurations": [],
                "customProperties": {}, "notificationSenderEmail": "apimgmt-noreply@mail.windowsazure.com"},
               extra={"sku": {"name": "Consumption", "capacity": 0}})
    response("GET", f"{apim}/policies", {"value": []})
    cognitive = add("cognitive_account", "Microsoft.CognitiveServices/accounts", "fixture-cognitive",
                    {"kind": "TextAnalytics", "sku_name": "S"},
                    {"publicNetworkAccess": "Enabled", "disableLocalAuth": False,
                     "endpoint": "https://fixture.example.invalid/"},
                    extra={"kind": "TextAnalytics", "sku": {"name": "S"}})
    response("POST", f"{cognitive}/listKeys", {"key1": "fixture", "key2": "fixture"})
    cosmos = add("cosmosdb_account", "Microsoft.DocumentDB/databaseAccounts", "fixture-cosmos",
                 {"offer_type": "Standard", "kind": "GlobalDocumentDB",
                  "consistency_policy": {"consistency_level": "Session"},
                  "geo_location": {"location": "westeurope", "failover_priority": 0}},
                 {"databaseAccountOfferType": "Standard", "capabilities": [],
                  "disableKeyBasedMetadataWriteAccess": False, "disableLocalAuth": False,
                  "enableAutomaticFailover": False, "enableMultipleWriteLocations": False,
                  "isVirtualNetworkFilterEnabled": False, "minimalTlsVersion": "Tls12",
                  "defaultIdentity": "FirstPartyIdentity",
                  "consistencyPolicy": {"defaultConsistencyLevel": "Session"},
                  "failoverPolicies": [{"id": "fixture-cosmos-westeurope", "locationName": "westeurope",
                                        "failoverPriority": 0}],
                  "locations": [{"id": "fixture-cosmos-westeurope", "locationName": "westeurope",
                                 "failoverPriority": 0, "isZoneRedundant": False}],
                  "publicNetworkAccess": "Enabled"}, extra={"kind": "GlobalDocumentDB"})
    response("POST", f"{cosmos}/listKeys", {"primaryMasterKey": "fixture", "secondaryMasterKey": "fixture",
                                           "primaryReadonlyMasterKey": "fixture", "secondaryReadonlyMasterKey": "fixture"})
    response("POST", f"{cosmos}/readonlykeys", {"primaryReadonlyMasterKey": "fixture",
                                                "secondaryReadonlyMasterKey": "fixture"})
    response("POST", f"{cosmos}/listConnectionStrings", {"connectionStrings": []})

    for kind, arm_type in (("eventhub", "Microsoft.EventHub"), ("servicebus", "Microsoft.ServiceBus")):
        namespace = add(f"{kind}_namespace", f"{arm_type}/namespaces", f"fixture-{kind}", {"sku": "Standard"},
                        {"publicNetworkAccess": "Enabled", "disableLocalAuth": False, "minimumTlsVersion": "1.2",
                         "maximumThroughputUnits": 0, "isAutoInflateEnabled": False},
                        extra={"sku": {"name": "Standard", "tier": "Standard", "capacity": 1 if kind == "eventhub" else 0}})
        response("POST", f"{namespace}/authorizationRules/RootManageSharedAccessKey/listKeys",
                 {"primaryKey": "fixture", "secondaryKey": "fixture",
                  "primaryConnectionString": "fixture", "secondaryConnectionString": "fixture"})
        response("GET", f"{namespace}/networkRuleSets/default",
                 {"properties": {"defaultAction": "Allow", "publicNetworkAccess": "Enabled",
                                 "virtualNetworkRules": [], "ipRules": []}})

    sql_admin = {"administratorType": "ActiveDirectory", "login": "fixture-admin",
                 "sid": CLIENT_ID, "tenantId": TENANT, "azureADOnlyAuthentication": True}
    sql = add("mssql_server", "Microsoft.Sql/servers", "fixture-sql",
              {"version": "12.0", "azuread_administrator": {"login_username": "fixture-admin",
                    "object_id": CLIENT_ID, "tenant_id": TENANT, "azuread_authentication_only": True}},
              {"version": "12.0", "minimalTlsVersion": "1.2", "publicNetworkAccess": "Enabled",
               "administrators": sql_admin})
    response("GET", f"{sql}/administrators/ActiveDirectory", {"properties": sql_admin})
    response("GET", f"{sql}/azureADOnlyAuthentications/Default",
             {"properties": {"azureADOnlyAuthentication": True}})
    response("GET", f"{sql}/connectionPolicies/default", {"properties": {"connectionType": "Default"}})
    response("GET", f"{sql}/restorableDroppedDatabases", {"value": []})
    response("GET", f"{sql}/sqlVulnerabilityAssessments/default", {"properties": {"state": "Disabled"}})
    add("postgresql_flexible_server", "Microsoft.DBforPostgreSQL/flexibleServers", "fixture-postgres",
        {"version": "16", "sku_name": "B_Standard_B1ms", "storage_mb": 32768,
         "authentication": {"active_directory_auth_enabled": True, "password_auth_enabled": False, "tenant_id": TENANT}},
        {"version": "16", "storage": {"storageSizeGB": 32, "autoGrow": "Disabled"},
         "backup": {"backupRetentionDays": 7, "geoRedundantBackup": "Disabled"},
         "authConfig": {"activeDirectoryAuth": "Enabled", "passwordAuth": "Disabled", "tenantId": TENANT},
         "highAvailability": {"mode": "Disabled"}, "network": {"publicNetworkAccess": "Enabled"}},
        extra={"sku": {"name": "Standard_B1ms", "tier": "Burstable"}})

    storage = add("storage_account", "Microsoft.Storage/storageAccounts", "fixturecatalogstorage",
                  {"account_tier": "Standard", "account_replication_type": "LRS",
                   "allow_nested_items_to_be_public": False},
                  {"accessTier": "Hot", "supportsHttpsTrafficOnly": True, "allowBlobPublicAccess": False,
                   "minimumTlsVersion": "TLS1_2", "allowSharedKeyAccess": True, "publicNetworkAccess": "Enabled",
                   "isHnsEnabled": False, "allowCrossTenantReplication": False,
                   "networkAcls": {"bypass": "AzureServices", "defaultAction": "Allow", "ipRules": [], "virtualNetworkRules": []},
                   "primaryEndpoints": {"blob": endpoint + "/storage/blob", "queue": endpoint + "/storage/queue",
                                        "file": endpoint + "/storage/file", "table": endpoint + "/storage/table"}},
                  extra={"sku": {"name": "Standard_LRS", "tier": "Standard"}, "kind": "StorageV2"})
    response("POST", f"{storage}/listKeys", {"keys": [
        {"keyName": "key1", "value": "Zml4dHVyZQ==", "permissions": "FULL"},
        {"keyName": "key2", "value": "Zml4dHVyZQ==", "permissions": "FULL"},
    ]})
    response("GET", f"{storage}/blobServices/default", {"properties": {}})
    response("GET", f"{storage}/queueServices/default", {"properties": {}})
    response("GET", f"{storage}/fileServices/default", {"properties": {}})
    response("GET", f"{storage}/staticWebsite", {"properties": {"enabled": False}})
    vault = add("recovery_services_vault", "Microsoft.RecoveryServices/vaults", "fixture-backup",
                {"sku": "Standard"}, {"publicNetworkAccess": "Enabled",
                    "redundancySettings": {"standardTierStorageRedundancy": "GeoRedundant",
                                           "crossRegionRestore": "Disabled"},
                    "securitySettings": {"softDeleteSettings": {"softDeleteState": "Enabled"}}},
                extra={"sku": {"name": "Standard"}})
    response("GET", f"{vault}/backupstorageconfig/vaultstorageconfig",
             {"properties": {"storageModelType": "GeoRedundant"}})
    response("GET", f"{vault}/backupconfig/vaultconfig",
             {"properties": {"softDeleteFeatureState": "Enabled"}})
    response("GET", f"{vault}/replicationVaultSettings/default", {"properties": {}})
    aks = add("kubernetes_cluster", "Microsoft.ContainerService/managedClusters", "fixture-cluster",
              {"dns_prefix": "fixture-cluster", "kubernetes_version": "1.31.0",
               "default_node_pool": {"name": "default", "vm_size": "Standard_D2s_v3", "node_count": 1},
               "identity": {"type": "SystemAssigned"}, "local_account_disabled": True},
              {"dnsPrefix": "fixture-cluster", "kubernetesVersion": "1.31.0", "disableLocalAccounts": True,
               "supportPlan": "KubernetesOfficial", "autoUpgradeProfile": {"nodeOSUpgradeChannel": "NodeImage"},
               "agentPoolProfiles": [{"name": "default", "vmSize": "Standard_D2s_v3", "count": 1,
                                       "mode": "System", "type": "VirtualMachineScaleSets", "osType": "Linux",
                                       "osSKU": "Ubuntu", "osDiskType": "Managed",
                                       "enableNodePublicIP": False, "enableAutoScaling": False}],
               "networkProfile": {"networkPlugin": "kubenet", "loadBalancerSku": "standard",
                                  "outboundType": "loadBalancer", "serviceCidr": "10.0.0.0/16",
                                  "dnsServiceIP": "10.0.0.10", "podCidr": "10.244.0.0/16"}},
              extra={"sku": {"name": "Base", "tier": "Free"},
                     "identity": {"type": "SystemAssigned", "principalId": CLIENT_ID, "tenantId": TENANT}})
    response("POST", f"{aks}/listClusterUserCredential", {"kubeconfigs": []})
    return cases, resources, responses
