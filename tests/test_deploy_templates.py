"""Guide Phase 10: AWS deployment configuration, checked offline.

cfn-lint validates the CloudFormation templates against the AWS resource specification. The other tests read the
templates and the Atlas specs and check the properties the PRD and Phase 1 architecture require: one cell per
data region, nothing replicated across regions, encryption with the cell's own key, private networking, backups
with point-in-time restore, and alarms. None of this proves a deployment works: that needs an AWS account and
is listed as not verified in the release readiness report.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CFN = ROOT / "deploy" / "cloudformation"
ATLAS = ROOT / "deploy" / "atlas"
REGIONS = ("us-east-1", "eu-west-1")


class _CfnLoader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return {f"!{suffix}": value}


_CfnLoader.add_multi_constructor("!", _tag)


def _template(name: str) -> dict:
    return yaml.load((CFN / name).read_text(encoding="utf-8"), Loader=_CfnLoader)  # noqa: S506 - SafeLoader subclass


def _resources(t: dict, rtype: str) -> dict:
    return {k: v for k, v in t["Resources"].items() if v["Type"] == rtype}


def test_cfn_lint_passes():
    exe = shutil.which("cfn-lint") or str(Path(sys.executable).with_name("cfn-lint"))
    if not (shutil.which("cfn-lint") or Path(exe).exists() or Path(exe + ".exe").exists()):
        pytest.skip("cfn-lint is not installed (requirements-dev.txt)")
    r = subprocess.run([exe, *sorted(str(p) for p in CFN.glob("*.yaml"))], capture_output=True, text=True,  # noqa: S603
                       check=False)
    assert r.returncode == 0, r.stdout + r.stderr


def test_cell_must_be_deployed_in_its_own_region():
    t = _template("csp-cell.yaml")
    assert t["Parameters"]["CellRegion"]["AllowedValues"] == list(REGIONS)
    rule = t["Rules"]["DeployInTheCellRegion"]["Assertions"][0]["Assert"]
    assert rule == {"!Equals": [{"!Ref": "AWS::Region"}, {"!Ref": "CellRegion"}]}
    assert _template("csp-registry.yaml")["Rules"]["DeployInTheCellRegion"]


def test_cell_key_is_regional_rotated_and_kept():
    key = _template("csp-cell.yaml")["Resources"]["CellKey"]
    assert key["Properties"]["EnableKeyRotation"] is True and key["Properties"]["MultiRegion"] is False
    assert key["DeletionPolicy"] == "Retain"


def test_nothing_in_the_cell_replicates_to_another_region():
    text = (CFN / "csp-cell.yaml").read_text(encoding="utf-8")
    for word in ("ReplicaRegions", "ReplicationConfiguration", "AddReplicaRegions", "MultiRegion: true",
                 "CrossRegion"):
        assert word not in text, word


def test_logs_secrets_and_alarms_use_the_cell_key():
    t = _template("csp-cell.yaml")
    for name, lg in _resources(t, "AWS::Logs::LogGroup").items():
        assert lg["Properties"]["KmsKeyId"] == {"!GetAtt": "CellKey.Arn"}, name
        assert lg["Properties"]["RetentionInDays"] >= 90, name
    secret = t["Resources"]["AppSecrets"]["Properties"]
    assert secret["KmsKeyId"] == {"!Ref": "CellKey"}
    assert "SecretString" not in secret  # values are set by the runbook, never in the template
    assert t["Resources"]["AlarmTopic"]["Properties"]["KmsMasterKeyId"] == {"!Ref": "CellKey"}


_NO_VALUE = {"!Ref": "AWS::NoValue"}


def _resolve(value, rehearsal: bool):
    """Resolve the template's `Rehearsal` condition (CSP-D-109) the way CloudFormation would."""
    if isinstance(value, dict) and set(value) == {"!If"} and value["!If"][0] == "Rehearsal":
        return _resolve(value["!If"][1 if rehearsal else 2], rehearsal)
    if isinstance(value, dict):
        resolved = {k: _resolve(v, rehearsal) for k, v in value.items()}
        return {k: v for k, v in resolved.items() if v != _NO_VALUE}
    if isinstance(value, list):
        return [r for r in (_resolve(v, rehearsal) for v in value) if r != _NO_VALUE]
    return value


def _app_containers(t: dict, rehearsal: bool) -> dict:
    tasks = {k: v for k, v in _resources(t, "AWS::ECS::TaskDefinition").items() if v.get("Condition") != "Rehearsal"}
    return {k: _resolve(v["Properties"]["ContainerDefinitions"][0], rehearsal) for k, v in tasks.items()}


def test_tasks_are_private_read_only_and_get_secrets_from_secrets_manager():
    t = _template("csp-cell.yaml")
    for svc in _resources(t, "AWS::ECS::Service").values():
        net = svc["Properties"]["NetworkConfiguration"]["AwsvpcConfiguration"]
        assert net["AssignPublicIp"] == "DISABLED"
    containers = _app_containers(t, rehearsal=False)
    assert set(containers) == {"WebTask", "WorkerTask"}
    for name, c in containers.items():
        assert c["ReadonlyRootFilesystem"] is True and c["User"] == "10001", name
        env = {e["Name"]: e["Value"] for e in c["Environment"]}
        assert env["CSP_ENV"] == "production" and env["CSP_CELL_REGION"] == {"!Ref": "CellRegion"}
        assert env["AUTH_MODE"] == "google" and env["CRM_MODE"] == "http" and env["SEED_ON_START"] == "false"
        assert "CSP_REHEARSAL_HOST_REGION" not in env and "DockerLabels" not in c, name
        secrets = {s["Name"] for s in c["Secrets"]}
        assert {"SECRET_KEY", "MONGODB_URI", "CRM_SERVICE_KEY", "CRM_ASSERTION_PRIVATE_KEY", "CRM_EVENT_SECRET",
                "GOOGLE_CLIENT_SECRET"} <= secrets, name
        assert not secrets & set(env), name


def test_a_rehearsal_is_staging_synthetic_and_closed_to_the_internet():
    t = _template("csp-cell.yaml")
    assert t["Parameters"]["RehearsalHostRegion"]["AllowedValues"] == ["", "us-east-2"]
    asserts = [a["Assert"] for a in t["Rules"]["ARehearsalIsStagingAndClosed"]["Assertions"]]
    assert {"!Equals": [{"!Ref": "EnvironmentName"}, "staging"]} in asserts
    assert {"!Not": [{"!Equals": [{"!Ref": "RehearsalAllowedCidr"}, "0.0.0.0/0"]}]} in asserts
    for name, c in _app_containers(t, rehearsal=True).items():
        env = {e["Name"]: e["Value"] for e in c["Environment"]}
        assert env["CSP_ENV"] == "staging" and env["AUTH_MODE"] == "dev" and env["CRM_MODE"] == "fake", name
        assert env["CSP_REHEARSAL_HOST_REGION"] == {"!Ref": "RehearsalHostRegion"}, name
        assert "MONGODB_URI" not in {s["Name"] for s in c["Secrets"]}, name
    alb = _resolve(t["Resources"]["AlbSecurityGroup"]["Properties"]["SecurityGroupIngress"], rehearsal=True)
    assert all(r["CidrIp"] == {"!Ref": "RehearsalAllowedCidr"} for r in alb)
    for name, res in t["Resources"].items():
        if name.startswith("Mongo") or name == "RehearsalNamespace":
            assert res.get("Condition") == "Rehearsal", name


def test_load_balancer_is_https_only_behind_waf():
    t = _template("csp-cell.yaml")
    https = t["Resources"]["HttpsListener"]["Properties"]
    assert https["Protocol"] == "HTTPS" and "TLS13" in https["SslPolicy"]
    http = t["Resources"]["HttpListener"]["Properties"]["DefaultActions"][0]
    assert http["Type"] == "redirect" and http["RedirectConfig"]["Protocol"] == "HTTPS"
    assert t["Resources"]["WebAclAssociation"]
    rules = {r["Name"] for r in t["Resources"]["WebAcl"]["Properties"]["Rules"]}
    assert {"aws-common", "aws-known-bad-inputs", "rate-limit"} <= rules
    sg = t["Resources"]["ServiceSecurityGroup"]["Properties"]["SecurityGroupIngress"]
    assert all("CidrIp" not in r for r in sg)  # tasks are reachable from the load balancer only


def test_alarms_cover_availability_errors_latency_worker_and_queues():
    t = _template("csp-cell.yaml")
    alarms = _resources(t, "AWS::CloudWatch::Alarm")
    for name in ("NoHealthyTargetsAlarm", "ServerErrorsAlarm", "LatencyAlarm", "WorkerDownAlarm", "DeadWorkAlarm",
                 "InboxAgeAlarm", "DeadLettersAlarm", "OutboxFailedAlarm", "OpsAlertAlarm", "ErrorLogsAlarm"):
        assert name in alarms, name
        assert alarms[name]["Properties"]["AlarmActions"] == [{"!Ref": "AlarmTopic"}], name
    assert alarms["WorkerDownAlarm"]["Properties"]["TreatMissingData"] == "breaching"
    uptime = _template("csp-uptime.yaml")
    checks = _resources(uptime, "AWS::Route53::HealthCheck")
    assert {c["Properties"]["HealthCheckConfig"]["ResourcePath"] for c in checks.values()} == {"/readyz"}
    assert len(_resources(uptime, "AWS::CloudWatch::Alarm")) == 2


def test_metric_filters_read_fields_the_app_logs():
    from csp.log import ALLOWED_FIELDS
    t = _template("csp-cell.yaml")
    for name, mf in _resources(t, "AWS::Logs::MetricFilter").items():
        for m in mf["Properties"]["MetricTransformations"]:
            v = m["MetricValue"]
            if v.startswith("$."):
                assert v[2:] in ALLOWED_FIELDS, (name, v)


@pytest.mark.parametrize("region", REGIONS)
def test_parameter_files_match_their_region_and_hold_no_secret(region):
    params = {p["ParameterKey"]: p["ParameterValue"]
              for p in json.loads((CFN / "parameters" / f"{region}.json").read_text(encoding="utf-8"))}
    assert params["CellRegion"] == region and params["EnvironmentName"] == "production"
    assert "RehearsalHostRegion" not in params
    assert f".dkr.ecr.{region}." in params["ImageUri"] and f"fake-csp-{region}" in params["ImageUri"]
    template_params = _template("csp-cell.yaml")["Parameters"]
    assert set(params) <= set(template_params)
    for key, p in template_params.items():
        if p.get("NoEcho"):
            assert key not in params, key


@pytest.mark.parametrize("region", REGIONS)
def test_atlas_cluster_is_single_region_backed_up_and_encrypted(region):
    spec = json.loads((ATLAS / f"cluster-{region}.json").read_text(encoding="utf-8"))
    regions = {rc["regionName"] for rs in spec["replicationSpecs"] for rc in rs["regionConfigs"]}
    assert regions == {region.upper().replace("-", "_")}
    assert spec["backupEnabled"] and spec["pitEnabled"] and spec["encryptionAtRestProvider"] == "AWS"
    policy = json.loads((ATLAS / f"backup-policy-{region}.json").read_text(encoding="utf-8"))
    assert policy["copySettings"] == []  # snapshots never leave the region
    items = {i["frequencyType"]: i for p in policy["policies"] for i in p["policyItems"]}
    assert items["daily"]["retentionValue"] >= 35 and items["hourly"]["frequencyInterval"] <= 6
    assert policy["restoreWindowDays"] >= 1  # point-in-time restore inside the RPO


def test_dockerfile_runs_unprivileged_and_ships_no_secrets():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER 10001" in text and "python:3.12" in text
    ignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for item in (".env", ".git", "tests", "*.pem", "*.key"):
        assert item in ignore, item
