"""Recover a multi-service AWS main.tf from objects created independently in Moto."""

import json
from pathlib import Path
import shutil
import sys
import tempfile

from catalog_aws import REGION, aws_client
from catalog_recovery import aws_api, environment, init_mirror
from cloud_import_smoke import ROOT, ROLE_POLICY, check, run


STACK = "tfstategen-stack"
TAGS = {"Environment": "test", "Stack": STACK}
BUCKET = STACK + "-artifacts"
ROLE = STACK + "-worker"
JOBS = STACK + "-jobs"
QUEUE_ADDRESS = "aws_sqs_queue.jobs"


def ec2_tags(kind, tags):
    return [{"ResourceType": kind, "Tags": [{"Key": key, "Value": value} for key, value in tags.items()]}]


def seed_network(ec2):
    cidr = "10.52.0.0/16"
    ec2.create_vpc(CidrBlock=cidr, TagSpecifications=ec2_tags("vpc", {"Name": "unrelated-stack"}))
    vpc = ec2.create_vpc(CidrBlock=cidr, TagSpecifications=ec2_tags("vpc", {**TAGS, "Name": STACK}))
    vpc_id = vpc["Vpc"]["VpcId"]
    ec2.modify_vpc_attribute(VpcId=vpc_id, EnableDnsHostnames={"Value": True})
    subnets = {}
    for key, subnet_cidr, zone in (
        ("app_a", "10.52.10.0/24", "a"),
        ("app_b", "10.52.20.0/24", "b"),
        ("data", "10.52.30.0/24", "c"),
    ):
        subnet = ec2.create_subnet(
            VpcId=vpc_id, CidrBlock=subnet_cidr, AvailabilityZone=REGION + zone,
            TagSpecifications=ec2_tags("subnet", {**TAGS, "Name": f"{STACK}-{key}"}),
        )
        subnets[key] = subnet["Subnet"]["SubnetId"]
    group = ec2.create_security_group(
        GroupName=STACK + "-workers", Description="Private workers", VpcId=vpc_id,
        TagSpecifications=ec2_tags("security-group", TAGS),
    )["GroupId"]
    ec2.authorize_security_group_ingress(GroupId=group, IpPermissions=[
        {"IpProtocol": "tcp", "FromPort": port, "ToPort": port,
         "IpRanges": [{"CidrIp": cidr, "Description": name}]}
        for name, port in (("api", 8443), ("metrics", 9100))
    ])
    return vpc_id, subnets, group


def seed_storage(s3):
    s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
    s3.put_bucket_tagging(Bucket=BUCKET, Tagging={
        "TagSet": [{"Key": key, "Value": value} for key, value in TAGS.items()],
    })
    s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
    s3.put_bucket_encryption(Bucket=BUCKET, ServerSideEncryptionConfiguration={
        "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}],
    })
    s3.put_public_access_block(Bucket=BUCKET, PublicAccessBlockConfiguration={
        "BlockPublicAcls": True, "BlockPublicPolicy": True,
        "IgnorePublicAcls": True, "RestrictPublicBuckets": True,
    })
    s3.put_bucket_ownership_controls(Bucket=BUCKET, OwnershipControls={
        "Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}],
    })


def seed_iam(iam):
    tags = [{"Key": key, "Value": value} for key, value in TAGS.items()]
    iam.create_role(RoleName=ROLE, AssumeRolePolicyDocument=ROLE_POLICY,
                    MaxSessionDuration=7200, Tags=tags)
    iam.create_instance_profile(InstanceProfileName=ROLE, Tags=tags)
    iam.add_role_to_instance_profile(InstanceProfileName=ROLE, RoleName=ROLE)
    policy = iam.create_policy(
        PolicyName=STACK + "-artifact-read", Description="Read objects from the worker artifacts bucket",
        Tags=tags, PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Action": "s3:GetObject", "Resource": f"arn:aws:s3:::{BUCKET}/*",
        }]}),
    )["Policy"]["Arn"]
    iam.attach_role_policy(RoleName=ROLE, PolicyArn=policy)
    return policy


def seed_workers(ec2, subnets, group):
    ami = ec2.register_image(Name=STACK, RootDeviceName="/dev/sda1", BlockDeviceMappings=[
        {"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 8}},
    ])["ImageId"]
    workers = {}
    for name in ("app_a", "app_b"):
        instance = ec2.run_instances(
            ImageId=ami, InstanceType="t3.micro", MinCount=1, MaxCount=1,
            IamInstanceProfile={"Name": ROLE},
            SubnetId=subnets[name], SecurityGroupIds=[group],
            BlockDeviceMappings=[{"DeviceName": "/dev/sda1", "Ebs": {
                "VolumeSize": 16, "VolumeType": "gp3", "Encrypted": True, "DeleteOnTermination": True,
            }}],
            MetadataOptions={"HttpEndpoint": "enabled", "HttpTokens": "required"},
            TagSpecifications=ec2_tags("instance", {**TAGS, "Name": f"{STACK}-worker-{name}"}),
        )
        workers[name] = instance["Instances"][0]["InstanceId"]
    return ami, workers


def seed_queues(sqs):
    dead_letter = sqs.create_queue(QueueName=STACK + "-dead-letter", tags=TAGS, Attributes={
        "MaximumMessageSize": "262144", "MessageRetentionPeriod": "604800",
    })["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=dead_letter, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
    jobs = sqs.create_queue(QueueName=JOBS, tags=TAGS, Attributes={
        "MaximumMessageSize": "262144", "VisibilityTimeout": "120", "ReceiveMessageWaitTimeSeconds": "10",
        "RedrivePolicy": json.dumps({"deadLetterTargetArn": arn, "maxReceiveCount": 4}),
    })["QueueUrl"]
    return dead_letter, jobs


def seed_table(dynamodb):
    dynamodb.create_table(
        TableName=JOBS, BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": name, "AttributeType": "S"}
                              for name in ("tenant_id", "job_id", "status")],
        KeySchema=[{"AttributeName": "tenant_id", "KeyType": "HASH"},
                   {"AttributeName": "job_id", "KeyType": "RANGE"}],
        GlobalSecondaryIndexes=[{
            "IndexName": "by-status",
            "KeySchema": [{"AttributeName": "status", "KeyType": "HASH"},
                          {"AttributeName": "job_id", "KeyType": "RANGE"}],
            "Projection": {"ProjectionType": "INCLUDE", "NonKeyAttributes": ["payload"]},
        }],
        StreamSpecification={"StreamEnabled": True, "StreamViewType": "NEW_AND_OLD_IMAGES"},
        Tags=[{"Key": key, "Value": value} for key, value in TAGS.items()],
    )
    dynamodb.update_time_to_live(TableName=JOBS, TimeToLiveSpecification={
        "AttributeName": "expires_at", "Enabled": True,
    })


def seed_stack(endpoint):
    def api(service):
        return aws_client(endpoint, service)

    ec2 = api("ec2")
    vpc, subnets, group = seed_network(ec2)
    seed_storage(api("s3"))
    policy = seed_iam(api("iam"))
    ami, workers = seed_workers(ec2, subnets, group)
    sqs = api("sqs")
    dead_letter, jobs = seed_queues(sqs)
    seed_table(api("dynamodb"))
    logs = api("logs")
    log_groups = {}
    for index in range(3):
        name = f"/{STACK}/worker-{index}"
        logs.create_log_group(logGroupName=name, tags=TAGS)
        logs.put_retention_policy(logGroupName=name, retentionInDays=30)
        log_groups[f"aws_cloudwatch_log_group.worker[{index}]"] = name

    discovered = {
        "aws_vpc.main": vpc, "aws_security_group.workers": group,
        **{f'aws_subnet.private["{key}"]': value for key, value in subnets.items()},
        **{f'aws_instance.worker["{key}"]': value for key, value in workers.items()},
        "aws_iam_policy.artifact_read": policy,
        "aws_sqs_queue.dead_letter": dead_letter, QUEUE_ADDRESS: jobs,
    }
    derived = {
        "aws_s3_bucket.artifacts": BUCKET,
        "aws_iam_role.worker": ROLE, "aws_iam_instance_profile.worker": ROLE,
        "aws_dynamodb_table.jobs": JOBS, **log_groups,
        # Terraform can expand the versioning key after the bucket is imported.
        f'aws_s3_bucket_versioning.artifacts["{BUCKET}"]': BUCKET,
        "aws_s3_bucket_server_side_encryption_configuration.artifacts": BUCKET,
        "aws_s3_bucket_public_access_block.artifacts": BUCKET,
        "aws_s3_bucket_ownership_controls.artifacts": BUCKET,
        "aws_iam_role_policy_attachment.artifact_read": f"{ROLE}/{policy}",
    }
    state_ids = {**discovered, **derived, "aws_iam_role_policy_attachment.artifact_read": f"{ROLE}-{policy}"}
    return ami, workers, sqs, discovered, derived, state_ids


def recover_stack(work, rc, lock, settings, seed):
    ami, workers, sqs, discovered, derived, state_ids = seed
    config = work / "stack"
    shutil.copytree(ROOT / "examples" / "aws-stack", config)
    shutil.copyfile(lock, config / ".terraform.lock.hcl")
    (config / "mock_override.tf.json").write_text(json.dumps({"provider": {"aws": settings}}))
    env = {**environment(work, rc), "TF_VAR_ami_id": ami}
    state = config / "recovered.tfstate"
    assert not list(config.glob("*.tfstate*"))
    recovery = run([
        sys.executable, "-m", "tfstategen", "recover", "--config-dir", str(config), "--verify",
    ], ROOT, env, timeout=600)
    assert recovery.returncode in (0, 2), recovery.stdout + recovery.stderr

    check(["terraform", "init", "-input=false", "-no-color"], config, env)
    plan = ["terraform", "plan", "-input=false", "-detailed-exitcode", "-no-color", f"-state={state}"]
    check(plan, config, env)
    assert recovery.returncode == 0, recovery.stdout + recovery.stderr
    assert {line for line in recovery.stdout.splitlines() if line.startswith("Discovered ")} == {
        f"Discovered {address} -> {import_id}" for address, import_id in discovered.items()
    }, recovery.stdout
    assert {line for line in recovery.stdout.splitlines() if line.startswith("Derived ")} == {
        f"Derived {address} -> {import_id}" for address, import_id in derived.items()
    }, recovery.stdout
    assert "Verified refreshed Terraform plan has no changes" in recovery.stdout, recovery.stdout

    shown = json.loads(check(["terraform", "show", "-json", str(state)], config, env))["values"]
    observed = {resource["address"]: resource["values"]["id"]
                for resource in shown["root_module"]["resources"] if resource["mode"] == "managed"}
    assert observed == state_ids, observed
    assert shown["outputs"]["worker_ids"]["value"] == workers, shown["outputs"]
    assert shown["outputs"]["job_queue_url"]["value"] == discovered[QUEUE_ADDRESS], shown["outputs"]
    print(f"PASS AWS stack: {len(observed)} recovered instances with exact IDs and a no-change plan "
          f"({len(derived)} derived, {len(discovered)} discovered)", flush=True)

    original_state = state.read_bytes()
    sqs.set_queue_attributes(QueueUrl=discovered[QUEUE_ADDRESS], Attributes={"VisibilityTimeout": "180"})
    drift_plan = work / "drift.tfplan"
    result = run([*plan, f"-out={drift_plan}"], config, env)
    assert result.returncode == 2, result.stdout + result.stderr
    shown_plan = json.loads(check(["terraform", "show", "-json", str(drift_plan)], config, env))
    changes = {resource["address"]: resource["change"] for resource in shown_plan["resource_changes"]
               if resource["mode"] == "managed" and resource["change"]["actions"] != ["no-op"]}
    assert changes.keys() == {QUEUE_ADDRESS}, changes.keys()
    change = changes[QUEUE_ADDRESS]
    assert change["actions"] == ["update"], change["actions"]
    assert change["before"]["visibility_timeout_seconds"] == 180, change["before"]
    assert change["after"]["visibility_timeout_seconds"] == 120, change["after"]
    queue = sqs.get_queue_attributes(QueueUrl=discovered[QUEUE_ADDRESS], AttributeNames=["VisibilityTimeout"])
    assert queue["Attributes"]["VisibilityTimeout"] == "180", queue
    assert state.read_bytes() == original_state
    print("PASS AWS stack: refreshed plan detected mocked SQS drift and preserved the candidate", flush=True)


def main():
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        rc, locks = init_mirror(work, ["aws"])
        with aws_api(seed_stack) as (settings, seed):
            print("Recovering the AWS stack from objects seeded in Moto", flush=True)
            recover_stack(work, rc, locks["aws"], settings, seed)


if __name__ == "__main__":
    main()
