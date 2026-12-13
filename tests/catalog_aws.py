"""Seed AWS resources in the Moto HTTP emulator for the catalog tests."""

import io
import json
from xml.etree import ElementTree
from zipfile import ZipFile

import boto3
from botocore.config import Config
from werkzeug.wrappers import Request, Response

from catalog_case import Case
from cloud_import_smoke import ROLE_POLICY


REGION = "eu-west-1"


def with_rds_write_forwarding(app):
    """Make Moto's DescribeDBClusters payload match a provisioned cluster."""
    def handle(environ, start_response):
        if "/rds/aws4_request" not in environ.get("HTTP_AUTHORIZATION", ""):
            return app(environ, start_response)
        request = Request(environ)
        body = request.get_data()
        environ["wsgi.input"] = io.BytesIO(body)
        response = Response.from_app(app, environ)
        if b"Action=DescribeDBClusters" in body and response.status_code == 200:
            root = ElementTree.fromstring(response.get_data())
            for cluster in root.findall(".//{*}DBCluster"):
                namespace = cluster.tag.rsplit("}", 1)[0] + "}" if "}" in cluster.tag else ""
                scaling = cluster.find(f"{namespace}ScalingConfigurationInfo")
                if scaling is not None:
                    cluster.remove(scaling)
                for field in ("GlobalWriteForwardingStatus", "LocalWriteForwardingStatus"):
                    ElementTree.SubElement(cluster, namespace + field).text = "disabled"
            response.set_data(ElementTree.tostring(root, encoding="utf-8"))
        return response(environ, start_response)
    return handle


def with_sqs_redrive_json(app):
    """Return compact SQS redrive policy strings for the AWS provider."""
    def handle(environ, start_response):
        if environ.get("HTTP_X_AMZ_TARGET") != "AmazonSQS.GetQueueAttributes":
            return app(environ, start_response)
        response = Response.from_app(app, environ)
        if response.status_code == 200:
            data = response.get_json(force=True)
            attributes = data.get("Attributes", {})
            if policy := attributes.get("RedrivePolicy"):
                attributes["RedrivePolicy"] = json.dumps(json.loads(policy), separators=(",", ":"), sort_keys=True)
                response.set_data(json.dumps(data))
        return response(environ, start_response)
    return handle


def aws_client(endpoint, service):
    return boto3.client(service, endpoint_url=endpoint, region_name=REGION,
                        aws_access_key_id="fixture", aws_secret_access_key="fixture",
                        config=Config(connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 2}))


def aws_cases(endpoint):
    def api(service):
        return aws_client(endpoint, service)

    cases = {}

    def add(kind, config, import_id, state_id=None, files=None):
        cases[f"aws_{kind}"] = Case(config, import_id, state_id, files or {})

    bucket = "tfstategen-catalog-fixture"
    api("s3").create_bucket(Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": REGION})
    add("s3_bucket", {"bucket": bucket}, bucket)

    ec2 = api("ec2")
    cidr = "10.40.0.0/16"
    vpc = ec2.create_vpc(CidrBlock=cidr)["Vpc"]["VpcId"]
    add("vpc", {"cidr_block": cidr}, vpc)
    subnet_cidr = "10.40.1.0/24"
    subnet = ec2.create_subnet(VpcId=vpc, CidrBlock=subnet_cidr,
                              AvailabilityZone=REGION + "a")["Subnet"]["SubnetId"]
    subnet_b = ec2.create_subnet(VpcId=vpc, CidrBlock="10.40.2.0/24",
                                AvailabilityZone=REGION + "b")["Subnet"]["SubnetId"]
    add("subnet", {"vpc_id": vpc, "cidr_block": subnet_cidr, "availability_zone": REGION + "a"}, subnet)
    group = ec2.create_security_group(GroupName="fixture-group", Description="Fixture",
                                      VpcId=vpc)["GroupId"]
    add("security_group", {"name": "fixture-group", "description": "Fixture", "vpc_id": vpc,
                           "egress": [{"protocol": "-1", "from_port": 0, "to_port": 0,
                                       "cidr_blocks": ["0.0.0.0/0"], "ipv6_cidr_blocks": [],
                                       "description": "", "prefix_list_ids": [],
                                       "security_groups": [], "self": False}]}, group)
    image = {"Name": "fixture-image", "RootDeviceName": "/dev/sda1",
             "BlockDeviceMappings": [{"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 8}}]}
    ami = ec2.register_image(**image)["ImageId"]
    tags = {"Name": "fixture-instance"}
    instance = ec2.run_instances(
        ImageId=ami, InstanceType="t3.micro", MinCount=1, MaxCount=1, SubnetId=subnet,
        SecurityGroupIds=[group], TagSpecifications=[
            {"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": tags["Name"]}]},
        ],
    )["Instances"][0]["InstanceId"]
    add("instance", {"ami": ami, "instance_type": "t3.micro", "subnet_id": subnet,
                     "vpc_security_group_ids": [group], "tags": tags}, instance)
    allocation = ec2.allocate_address(Domain="vpc", TagSpecifications=[
        {"ResourceType": "elastic-ip", "Tags": [{"Key": "Name", "Value": "fixture-eip"}]},
    ])["AllocationId"]
    add("eip", {"domain": "vpc", "tags": {"Name": "fixture-eip"}}, allocation)

    iam = api("iam")
    role = iam.create_role(RoleName="fixture-role",
                           AssumeRolePolicyDocument=ROLE_POLICY)["Role"]["Arn"]
    lambda_policy = ROLE_POLICY.replace("ec2.amazonaws.com", "lambda.amazonaws.com")
    lambda_role = iam.create_role(RoleName="fixture-lambda-role",
                                  AssumeRolePolicyDocument=lambda_policy)["Role"]["Arn"]
    add("iam_role", {"name": "fixture-role", "assume_role_policy": ROLE_POLICY}, "fixture-role")
    iam.create_user(UserName="fixture-user")
    add("iam_user", {"name": "fixture-user"}, "fixture-user")
    iam.create_group(GroupName="fixture-group")
    add("iam_group", {"name": "fixture-group"}, "fixture-group")
    policy_document = json.dumps({
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": "s3:ListAllMyBuckets", "Resource": "*"}],
    })
    policy = iam.create_policy(PolicyName="fixture-policy", PolicyDocument=policy_document)["Policy"]["Arn"]
    add("iam_policy", {"name": "fixture-policy", "policy": policy_document}, policy)
    iam.create_instance_profile(InstanceProfileName="fixture-profile")
    iam.add_role_to_instance_profile(InstanceProfileName="fixture-profile", RoleName="fixture-role")
    add("iam_instance_profile", {"name": "fixture-profile", "role": "fixture-role"}, "fixture-profile")

    kms = api("kms")
    key = kms.create_key()["KeyMetadata"]["KeyId"]
    kms.create_alias(AliasName="alias/fixture-key", TargetKeyId=key)
    add("kms_alias", {"name": "alias/fixture-key", "target_key_id": key}, "alias/fixture-key")
    api("logs").create_log_group(logGroupName="/fixture/logs")
    add("cloudwatch_log_group", {"name": "/fixture/logs"}, "/fixture/logs")
    queue_url = api("sqs").create_queue(QueueName="fixture-queue",
                                      Attributes={"MaximumMessageSize": "262144"})["QueueUrl"]
    add("sqs_queue", {"name": "fixture-queue"}, queue_url)
    topic = api("sns").create_topic(Name="fixture-topic")["TopicArn"]
    add("sns_topic", {"name": "fixture-topic"}, topic)
    secret = api("secretsmanager").create_secret(Name="fixture-secret", SecretString="synthetic")["ARN"]
    # These are create/delete request settings. DescribeSecret does not return them.
    add("secretsmanager_secret", {"name": "fixture-secret", "lifecycle": {
        "ignore_changes": ["force_overwrite_replica_secret", "recovery_window_in_days"],
    }}, secret)
    api("dynamodb").create_table(
        TableName="fixture-table", BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
    )
    add("dynamodb_table", {"name": "fixture-table", "billing_mode": "PAY_PER_REQUEST",
                           "hash_key": "pk", "attribute": [{"name": "pk", "type": "S"}]}, "fixture-table")
    content = io.BytesIO()
    with ZipFile(content, "w") as archive:
        archive.writestr("index.py", "def handler(event, context): return {}\n")
    api("lambda").create_function(FunctionName="fixture-function", Runtime="python3.12",
                                  Role=lambda_role, Handler="index.handler",
                                  Code={"ZipFile": content.getvalue()})
    add("lambda_function", {"filename": "function.zip", "function_name": "fixture-function",
                            "role": lambda_role, "handler": "index.handler", "runtime": "python3.12",
                            "lifecycle": {"ignore_changes": ["filename", "publish"]}},
        "fixture-function", files={"function.zip": content.getvalue()})
    api("ecr").create_repository(repositoryName="fixture-repository")
    add("ecr_repository", {"name": "fixture-repository"}, "fixture-repository")
    cluster = api("ecs").create_cluster(clusterName="fixture-cluster")["cluster"]["clusterArn"]
    add("ecs_cluster", {"name": "fixture-cluster"}, "fixture-cluster", cluster)

    elb = api("elbv2")
    lb = elb.create_load_balancer(Name="fixture-lb", Subnets=[subnet, subnet_b],
                                  SecurityGroups=[group], Scheme="internal",
                                  Type="application")["LoadBalancers"][0]["LoadBalancerArn"]
    lb_defaults = {
        "access_logs.s3.enabled": "false", "idle_timeout.timeout_seconds": "60",
        "client_keep_alive.seconds": "3600", "routing.http.desync_mitigation_mode": "defensive",
        "routing.http.drop_invalid_header_fields.enabled": "false", "routing.http2.enabled": "true",
        "routing.http.x_amzn_tls_version_and_cipher_suite.enabled": "false",
        "waf.fail_open.enabled": "false", "routing.http.xff_client_port.enabled": "false",
        "zonal_shift.config.enabled": "false", "routing.http.preserve_host_header.enabled": "false",
        "routing.http.xff_header_processing.mode": "append",
    }
    elb.modify_load_balancer_attributes(LoadBalancerArn=lb, Attributes=[
        {"Key": key, "Value": value} for key, value in lb_defaults.items()
    ])
    add("lb", {"name": "fixture-lb", "internal": True, "load_balancer_type": "application",
               "subnets": [subnet, subnet_b], "security_groups": [group]}, lb)
    target_group = elb.create_target_group(Name="fixture-targets", Protocol="HTTP", Port=80,
                                           VpcId=vpc)["TargetGroups"][0]["TargetGroupArn"]
    add("lb_target_group", {"name": "fixture-targets", "protocol": "HTTP", "port": 80,
                            "vpc_id": vpc}, target_group)
    efs = api("efs").create_file_system(CreationToken="fixture-efs")["FileSystemId"]
    add("efs_file_system", {"creation_token": "fixture-efs"}, efs)
    cluster_network = {"subnetIds": [subnet, subnet_b], "endpointPublicAccess": True,
                       "securityGroupIds": [group]}
    api("eks").create_cluster(name="fixture-eks", version="1.31", roleArn=role,
                              resourcesVpcConfig=cluster_network)
    add("eks_cluster", {"name": "fixture-eks", "version": "1.31", "role_arn": role,
                        "bootstrap_self_managed_addons": False, "enabled_cluster_log_types": [],
                        "kubernetes_network_config": {"service_ipv4_cidr": "172.20.0.0/16"},
                        "vpc_config": {"subnet_ids": [subnet, subnet_b],
                                       "security_group_ids": [group]}}, "fixture-eks")

    rds = api("rds")
    rds.create_db_cluster(DBClusterIdentifier="fixture-rds-cluster", Engine="aurora-mysql",
                          MasterUsername="fixtureadmin", MasterUserPassword="synthetic-password",
                          EnableGlobalWriteForwarding=False, EnableLocalWriteForwarding=False)
    add("rds_cluster", {"cluster_identifier": "fixture-rds-cluster", "engine": "aurora-mysql",
                        "master_username": "fixtureadmin", "skip_final_snapshot": True}, "fixture-rds-cluster")
    db = rds.create_db_instance(
        DBInstanceIdentifier="fixture-db", DBInstanceClass="db.t3.micro", Engine="postgres",
        AllocatedStorage=20, MasterUsername="fixtureadmin", MasterUserPassword="synthetic-password",
    )["DBInstance"]
    add("db_instance", {"identifier": "fixture-db", "instance_class": "db.t3.micro",
                        "engine": "postgres", "allocated_storage": 20, "username": "fixtureadmin",
                        "skip_final_snapshot": True,
                        "lifecycle": {"ignore_changes": ["apply_immediately"]}},
        "fixture-db", db["DbiResourceId"])
    return cases
