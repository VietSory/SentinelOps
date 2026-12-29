"""Offline preflight tests for scripts/aws_demo/rebuild_infra.py (no AWS calls)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

from scripts.aws_demo import rebuild_infra

ACCOUNT = "123456789012"
REGION = "ap-southeast-1"
PROFILE = "demo-profile"
NOW = datetime(2026, 12, 29, 16, 0, tzinfo=timezone.utc)
ADDON_DEFAULTS = {
    "aws-ebs-csi-driver": "v1.68.0-eksbuild.1",
    "eks-pod-identity-agent": "v1.4.1-eksbuild.3",
    "vpc-cni": "v1.21.0-eksbuild.1",
    "kube-proxy": "v1.36.0-eksbuild.2",
    "coredns": "v1.13.1-eksbuild.1",
}


def _inputs(**overrides) -> dict:
    base = {
        "region": REGION,
        "allowed_account_ids": [ACCOUNT],
        "environment": "dev",
        "name_prefix": "sentinelops",
        "kubernetes_version": "1.36",
        "ebs_csi_addon_version": "v1.68.0-eksbuild.1",
        "pod_identity_addon_version": ADDON_DEFAULTS["eks-pod-identity-agent"],
        "workspaces_enabled": True,
    }
    base.update(overrides)
    return base


def _fake_aws(
    calls: list[tuple[list[str], dict]],
    *,
    cluster_entry: dict | None = None,
    addon_overrides: dict[str, list[dict]] | None = None,
):
    overrides = addon_overrides or {}

    def check_output(cmd, env=None, text=True):
        calls.append((list(cmd), dict(env or {})))
        assert cmd[:5] == ["aws", "--profile", PROFILE, "--region", REGION]
        assert env["AWS_PROFILE"] == PROFILE and env["AWS_REGION"] == REGION
        if "sts" in cmd and "get-caller-identity" in cmd:
            return json.dumps({"Account": ACCOUNT})
        if "describe-cluster-versions" in cmd:
            entry = cluster_entry if cluster_entry is not None else {
                "clusterVersion": "1.36",
                "clusterType": "eks",
                "versionStatus": "STANDARD_SUPPORT",
                "status": "standard-support",
                "endOfStandardSupportDate": "2027-07-01T00:00:00+00:00",
            }
            return json.dumps({"clusterVersions": [entry] if entry else []})
        if "describe-addon-versions" in cmd:
            name = cmd[cmd.index("--addon-name") + 1]
            k8s = cmd[cmd.index("--kubernetes-version") + 1]
            versions = overrides[name] if name in overrides else [{
                "addonVersion": ADDON_DEFAULTS[name],
                "compatibilities": [{"clusterVersion": k8s, "defaultVersion": True}],
            }]
            return json.dumps({"addons": [
                {"addonName": name, "addonVersions": []},
                {"addonName": name, "addonVersions": versions},
            ]})
        raise AssertionError(f"unexpected AWS command: {cmd}")

    return check_output


def test_preflight_only_allows_standard_support_and_never_touches_workdir(tmp_path, capsys):
    inputs_file = tmp_path / "inputs.json"
    example = Path(rebuild_infra.__file__).with_name("demo.tfvars.example.json")
    inputs = json.loads(example.read_text(encoding="utf-8"))
    inputs["allowed_account_ids"] = [ACCOUNT]
    inputs_file.write_text(json.dumps(inputs), encoding="utf-8")
    work_dir = tmp_path / "should-not-exist"
    calls: list[tuple[list[str], dict]] = []

    with patch.object(rebuild_infra.subprocess, "check_output", side_effect=_fake_aws(calls)):
        with patch.object(rebuild_infra.subprocess, "run", side_effect=AssertionError("must not call terraform/describe-cluster")):
            with patch.object(sys, "argv", [
                "rebuild_infra.py", "--profile", PROFILE, "--inputs", str(inputs_file),
                "--work-dir", str(work_dir), "--preflight-only",
            ]):
                rebuild_infra.main()

    assert not work_dir.exists()
    output = json.loads(capsys.readouterr().out)
    assert output["account"] == ACCOUNT and output["preflight"]["kubernetes_version"] == "1.36"
    assert [item["addon"] for item in output["preflight"]["addons"]] == [
        "aws-ebs-csi-driver", "eks-pod-identity-agent", "vpc-cni", "kube-proxy", "coredns",
    ]
    assert [item["pinned"] for item in output["preflight"]["addons"]] == [True, True, False, False, False]


def test_preflight_skips_vpc_cni_when_workspaces_disabled_and_reads_tf_defaults():
    inputs = _inputs(workspaces_enabled=False)
    del inputs["ebs_csi_addon_version"]
    del inputs["pod_identity_addon_version"]
    calls: list[tuple[list[str], dict]] = []
    aws = ["aws", "--profile", PROFILE, "--region", REGION, "--output", "json"]
    env = {"AWS_PROFILE": PROFILE, "AWS_REGION": REGION}

    with patch.object(rebuild_infra.subprocess, "check_output", side_effect=_fake_aws(calls)):
        report = rebuild_infra.check_eks_preflight(inputs, env, aws, now=NOW)

    checked = [item["addon"] for item in report["addons"]]
    assert checked == ["aws-ebs-csi-driver", "eks-pod-identity-agent", "kube-proxy", "coredns"]
    assert all(item["pinned"] == (item["addon"] in {"aws-ebs-csi-driver", "eks-pod-identity-agent"}) for item in report["addons"])


def test_wire_timestamp_and_paginated_ec2_addons():
    entry = {"clusterVersion": "1.36", "versionStatus": "STANDARD_SUPPORT",
             "endOfStandardSupportDate": NOW.timestamp() + 1}
    versions = [{"addonVersion": ADDON_DEFAULTS["coredns"], "architecture": ["amd64", "arm64"],
                 "computeTypes": ["ec2"], "compatibilities": [{"clusterVersion": "1.36", "defaultVersion": True}]}]
    fake = _fake_aws([], cluster_entry=entry, addon_overrides={"coredns": versions})
    env = {"AWS_PROFILE": PROFILE, "AWS_REGION": REGION}
    aws = ["aws", "--profile", PROFILE, "--region", REGION, "--output", "json"]
    with patch.object(rebuild_infra.subprocess, "check_output", side_effect=fake):
        assert len(rebuild_infra.check_eks_preflight(_inputs(), env, aws, now=NOW)["addons"]) == 5
        entry["endOfStandardSupportDate"] = int(NOW.timestamp())
        with pytest.raises(ValueError, match="passed standard support"):
            rebuild_infra.check_eks_preflight(_inputs(), env, aws, now=NOW)


@pytest.mark.parametrize("cluster_entry,match", [
    ({}, "not available"),
    ({"clusterVersion": "1.36", "clusterType": "eks", "versionStatus": "EXTENDED_SUPPORT"}, "STANDARD_SUPPORT"),
    ({"clusterVersion": "1.36", "clusterType": "eks", "versionStatus": "UNSUPPORTED"}, "STANDARD_SUPPORT"),
    ({"clusterVersion": "1.36", "clusterType": "eks"}, "missing"),
    ({"clusterVersion": "1.36", "clusterType": "eks", "status": "standard-support", "versionStatus": "EXTENDED_SUPPORT"}, "STANDARD_SUPPORT"),
    ({"clusterVersion": "1.36", "clusterType": "eks", "status": "extended-support", "versionStatus": "STANDARD_SUPPORT"}, "STANDARD_SUPPORT"),
    ({"clusterVersion": "1.36", "clusterType": "eks", "status": "   ", "versionStatus": "STANDARD_SUPPORT"}, "invalid support status"),
    ({"clusterVersion": "1.36", "clusterType": "eks", "versionStatus": "STANDARD_SUPPORT", "endOfStandardSupportDate": "2026-12-28T00:00:00+00:00"}, "passed standard support"),
])
def test_preflight_rejects_non_standard_or_expired_cluster_version(cluster_entry, match):
    aws = ["aws", "--profile", PROFILE, "--region", REGION, "--output", "json"]
    env = {"AWS_PROFILE": PROFILE, "AWS_REGION": REGION}
    with patch.object(rebuild_infra.subprocess, "check_output", side_effect=_fake_aws([], cluster_entry=cluster_entry)):
        with pytest.raises(ValueError, match=match):
            rebuild_infra.check_eks_preflight(_inputs(), env, aws, now=NOW)


@pytest.mark.parametrize("addon_overrides,match", [
    ({"aws-ebs-csi-driver": [{"addonVersion": "v1.68.0-eksbuild.1", "compatibilities": [{"clusterVersion": "1.35", "defaultVersion": True}]}]}, "aws-ebs-csi-driver.*not supported"),
    ({"eks-pod-identity-agent": [{"addonVersion": "v9.9.9-eksbuild.1", "compatibilities": [{"clusterVersion": "1.36", "defaultVersion": True}]}]}, "eks-pod-identity-agent.*not supported"),
    ({"vpc-cni": [{"addonVersion": "v1.21.0-eksbuild.1", "compatibilities": [{"clusterVersion": "1.36", "defaultVersion": False}]}]}, "vpc-cni has no default"),
    ({"vpc-cni": [{"compatibilities": [{"clusterVersion": "1.36", "defaultVersion": True}]}]}, "missing addonVersion"),
    ({"coredns": [{"addonVersion": "   ", "compatibilities": [{"clusterVersion": "1.36", "defaultVersion": True}]}]}, "missing addonVersion"),
    ({"kube-proxy": [{"addonVersion": "v1.36.0-eksbuild.2", "compatibilities": [{"clusterVersion": "1.36", "defaultVersion": False}]}]}, "kube-proxy has no default"),
    ({"coredns": []}, "coredns has no default"),
    ({"coredns": [{"architecture": ["arm64"], "addonVersion": ADDON_DEFAULTS["coredns"],
                   "compatibilities": [{"clusterVersion": "1.36", "defaultVersion": True}]}]}, "coredns has no default"),
    ({"aws-ebs-csi-driver": [{"computeTypes": ["auto"], "addonVersion": ADDON_DEFAULTS["aws-ebs-csi-driver"],
                               "compatibilities": [{"clusterVersion": "1.36"}]}]}, "aws-ebs-csi-driver.*not supported"),
])
def test_preflight_rejects_unsupported_pin_or_missing_default(addon_overrides, match):
    aws = ["aws", "--profile", PROFILE, "--region", REGION, "--output", "json"]
    env = {"AWS_PROFILE": PROFILE, "AWS_REGION": REGION}
    with patch.object(rebuild_infra.subprocess, "check_output", side_effect=_fake_aws([], addon_overrides=addon_overrides)):
        with pytest.raises(ValueError, match=match):
            rebuild_infra.check_eks_preflight(_inputs(), env, aws, now=NOW)


def test_preflight_blocks_plan_apply_before_workdir_creation(tmp_path):
    inputs_file = tmp_path / "inputs.json"
    inputs_file.write_text(json.dumps(_inputs()), encoding="utf-8")
    work_dir = tmp_path / "work"
    bad_cluster = {"clusterVersion": "1.36", "clusterType": "eks", "versionStatus": "EXTENDED_SUPPORT"}

    with patch.object(rebuild_infra.subprocess, "check_output", side_effect=_fake_aws([], cluster_entry=bad_cluster)):
        with patch.object(rebuild_infra.subprocess, "run", side_effect=AssertionError("must not run terraform")):
            with patch.object(sys, "argv", [
                "rebuild_infra.py", "--profile", PROFILE, "--inputs", str(inputs_file), "--work-dir", str(work_dir),
            ]):
                with pytest.raises(ValueError, match="STANDARD_SUPPORT"):
                    rebuild_infra.main()
    assert not work_dir.exists()


def test_preflight_only_rejects_apply_flag(tmp_path):
    inputs_file = tmp_path / "inputs.json"
    inputs_file.write_text(json.dumps(_inputs()), encoding="utf-8")
    with patch.object(sys, "argv", [
        "rebuild_infra.py", "--profile", PROFILE, "--inputs", str(inputs_file), "--preflight-only", "--apply",
    ]):
        with pytest.raises(SystemExit):
            rebuild_infra.main()
