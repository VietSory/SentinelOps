#!/usr/bin/env python3
"""Plan or create the Terraform foundation for a fresh SentinelOps AWS demo."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


SOURCE = Path(__file__).resolve().parents[2] / "infra/aws"
K8S_VERSION_RE = re.compile(r"^1\.(3[0-9]|[4-9][0-9])$")


def _tf_default(name: str) -> str | None:
    text = (SOURCE / "variables.tf").read_text(encoding="utf-8")
    match = re.search(rf'variable\s+"{re.escape(name)}"\s*\{{(.*?)\n\}}', text, re.DOTALL)
    if match is None:
        return None
    default = re.search(r'^\s*default\s*=\s*(null|"[^"]*")', match.group(1), re.MULTILINE)
    if default is None or default.group(1) == "null":
        return None
    return default.group(1)[1:-1]


def _addon_targets(inputs: dict) -> list[tuple[str, str | None]]:
    def pin(var_name: str) -> str | None:
        return inputs[var_name] if var_name in inputs else _tf_default(var_name)

    targets = [
        ("aws-ebs-csi-driver", pin("ebs_csi_addon_version")),
        ("eks-pod-identity-agent", pin("pod_identity_addon_version")),
    ]
    if inputs.get("workspaces_enabled"):
        targets.append(("vpc-cni", pin("vpc_cni_addon_version")))
    targets.extend([("kube-proxy", None), ("coredns", None)])
    return targets


def check_eks_preflight(inputs: dict, env: dict, aws: list[str], *, now: datetime | None = None) -> dict:
    """Validate EKS standard support and addon compatibility via read-only AWS CLI calls."""
    region = inputs["region"]
    k8s_version = inputs["kubernetes_version"] if "kubernetes_version" in inputs else _tf_default("kubernetes_version")
    if not isinstance(k8s_version, str) or not K8S_VERSION_RE.fullmatch(k8s_version):
        raise ValueError(f"invalid kubernetes_version: {k8s_version!r}")

    current = now if now is not None else datetime.now(timezone.utc)
    raw_versions = subprocess.check_output(
        aws + ["eks", "describe-cluster-versions", "--cluster-type", "eks", "--cluster-versions", k8s_version],
        env=env,
        text=True,
    )
    entries = json.loads(raw_versions).get("clusterVersions", [])
    match = next(
        (item for item in entries
         if item.get("clusterVersion") == k8s_version and item.get("clusterType") in (None, "eks")),
        None,
    )
    if match is None:
        raise ValueError(f"EKS version {k8s_version} is not available in {region}")
    raw_statuses = [s for s in (match.get("versionStatus"), match.get("status")) if s is not None]
    statuses = set()
    for raw in raw_statuses:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"EKS version {k8s_version} returned invalid support status: {raw!r}")
        statuses.add(raw.strip().upper().replace("-", "_"))
    if not statuses or statuses != {"STANDARD_SUPPORT"}:
        raise ValueError(f"EKS version {k8s_version} is not in STANDARD_SUPPORT (got {sorted(statuses) or ['missing']})")
    end_std = match.get("endOfStandardSupportDate")
    if end_std is not None:
        # AWS CLI v2 normally emits ISO 8601. A profile can request wire timestamps.
        if type(end_std) in (int, float):
            end_dt = datetime.fromtimestamp(end_std, tz=timezone.utc)
        elif isinstance(end_std, str):
            end_dt = datetime.fromisoformat(end_std)
        else:
            raise ValueError(f"EKS version {k8s_version} returned invalid endOfStandardSupportDate")
        if end_dt.tzinfo is None:
            raise ValueError(f"EKS version {k8s_version} returned naive endOfStandardSupportDate")
        if end_dt <= current:
            raise ValueError(f"EKS version {k8s_version} passed standard support on {end_std}")

    addons_report = []
    for addon_name, pinned in _addon_targets(inputs):
        raw_addon = subprocess.check_output(
            aws + ["eks", "describe-addon-versions", "--addon-name", addon_name, "--kubernetes-version", k8s_version],
            env=env,
            text=True,
        )
        addons = json.loads(raw_addon).get("addons", [])
        # CLI pagination can return multiple records for the same add-on.
        versions = [
            v for entry in addons if entry.get("addonName") == addon_name
            for v in entry.get("addonVersions", [])
        ]

        def matches_k8s(item: dict) -> list[dict]:
            # This demo uses x86 managed EC2 nodes. Older responses omit computeTypes.
            if "architecture" in item and "amd64" not in item["architecture"]:
                return []
            if "computeTypes" in item and "ec2" not in item["computeTypes"]:
                return []
            return [c for c in item.get("compatibilities", []) if c.get("clusterVersion") == k8s_version]

        if pinned is not None:
            if not isinstance(pinned, str) or not pinned:
                raise ValueError(f"invalid pin for addon {addon_name}: {pinned!r}")
            selected = next(
                (item for item in versions if item.get("addonVersion") == pinned and matches_k8s(item)),
                None,
            )
            if selected is None:
                raise ValueError(f"addon {addon_name} version {pinned} is not supported for EKS {k8s_version}")
            selected_version = pinned
        else:
            selected = next(
                (item for item in versions if any(c.get("defaultVersion") is True for c in matches_k8s(item))),
                None,
            )
            if selected is None:
                raise ValueError(f"addon {addon_name} has no default version for EKS {k8s_version}")
            selected_version = selected.get("addonVersion")
            if not isinstance(selected_version, str) or not selected_version.strip():
                raise ValueError(f"addon {addon_name} default version for EKS {k8s_version} is missing addonVersion")
        addons_report.append({"addon": addon_name, "version": selected_version, "pinned": pinned is not None})

    return {
        "region": region,
        "kubernetes_version": k8s_version,
        "status": "STANDARD_SUPPORT",
        "addons": addons_report,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--inputs", required=True, type=Path, help="Reviewed JSON Terraform variables")
    parser.add_argument("--work-dir", type=Path, help="Dedicated private directory on Linux/WSL")
    parser.add_argument("--apply", action="store_true", help="Create resources and incur AWS charges")
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="Run read-only account, EKS version, and addon compatibility checks without touching state or Terraform",
    )
    args = parser.parse_args()
    if args.preflight_only and args.apply:
        parser.error("--preflight-only cannot be combined with --apply")
    if not args.preflight_only and args.work_dir is None:
        parser.error("--work-dir is required unless --preflight-only is set")
    if os.name != "posix":
        parser.error("run this command in Linux/WSL")
    import fcntl

    inputs = json.loads(args.inputs.read_text())
    accounts = inputs.get("allowed_account_ids", [])
    if len(accounts) != 1 or not re.fullmatch(r"[0-9]{12}", accounts[0]):
        raise ValueError("inputs must pin exactly one AWS account")
    if inputs.get("environment") != "dev" or inputs.get("region") != "ap-southeast-1":
        raise ValueError("expected the dev demo in ap-southeast-1")
    prefix = inputs.get("name_prefix")
    if not isinstance(prefix, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", prefix):
        raise ValueError("inputs must set a valid name_prefix")
    cluster = f"{prefix}-dev"
    if inputs.get("edge_enabled"):
        # On a fresh VPC CloudFront must create the origin service SG first.
        inputs["edge_vpc_origin_bootstrap"] = True

    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("TF_CLI_ARGS", "TF_VAR_", "TF_LOG"))
           and key not in {"TF_DATA_DIR", "TF_WORKSPACE", "AWS_DEFAULT_PROFILE", "AWS_ACCESS_KEY_ID",
                           "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_WEB_IDENTITY_TOKEN_FILE",
                           "AWS_ROLE_ARN"}}
    env.update(AWS_PROFILE=args.profile, AWS_REGION=inputs["region"], AWS_DEFAULT_REGION=inputs["region"],
               AWS_PAGER="", AWS_CLI_AUTO_PROMPT="off", TF_IN_AUTOMATION="1")
    aws = ["aws", "--profile", args.profile, "--region", inputs["region"], "--output", "json"]
    caller = subprocess.check_output(aws + ["sts", "get-caller-identity"], env=env, text=True)
    if json.loads(caller)["Account"] != accounts[0]:
        raise ValueError("active AWS profile does not match the reviewed input account")
    preflight = check_eks_preflight(inputs, env, aws)
    if args.preflight_only:
        print(json.dumps({"account": accounts[0], "profile": args.profile, "preflight": preflight}, indent=2))
        return

    os.umask(0o077)
    directory = args.work_dir.resolve()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise ValueError("work-dir must be owned by you and private, e.g. a new directory under your Linux home")
    with (directory / ".rebuild.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(args, inputs, cluster, env, aws, directory)


def run(args, inputs, cluster, env, aws, directory):
    rendered_inputs = directory / "demo.tfvars.json"
    state = directory / "terraform.tfstate"
    owned_files = [*SOURCE.glob("*.tf"), SOURCE / ".terraform.lock.hcl"]
    expected_inputs = json.dumps(inputs, indent=2) + "\n"
    if state.exists() and (not rendered_inputs.exists() or rendered_inputs.read_text() != expected_inputs):
        raise ValueError("work-dir already contains state with different inputs")
    extra_configs = set(directory.glob("*.tf*")) - {
        directory / item.name for item in owned_files
    } - {state, rendered_inputs, directory / "terraform.tfstate.backup", directory / "terraform.tfplan"}
    if extra_configs:
        raise ValueError("work-dir has unexpected Terraform files")

    existing = subprocess.run(aws + ["eks", "describe-cluster", "--name", cluster],
                              env=env, capture_output=True, text=True, check=False)
    if existing.returncode and "(ResourceNotFoundException)" not in existing.stderr:
        raise ValueError("unable to confirm cluster name availability in AWS")
    if args.apply and not existing.returncode:
        live = json.loads(existing.stdout)["cluster"]
        tracked = json.loads(state.read_text())["resources"] if state.exists() else []
        matching = any(instance["attributes"].get("endpoint") == live["endpoint"]
                       for resource in tracked if resource["type"] == "aws_eks_cluster"
                       for instance in resource["instances"])
        if not matching:
            raise ValueError("the AWS cluster already exists outside this rebuild directory")
    for item in owned_files:
        shutil.copyfile(item, directory / item.name)
    rendered_inputs.write_text(expected_inputs)

    def terraform(*command, capture=False):
        return subprocess.run(["terraform", *command], cwd=directory, env=env, check=True, text=True,
                              capture_output=capture).stdout

    terraform("init", "-backend=false", "-lockfile=readonly", "-input=false", "-no-color")
    terraform("plan", "-input=false", "-no-color", "-var-file=demo.tfvars.json", "-out=terraform.tfplan")
    plan = json.loads(terraform("show", "-json", "terraform.tfplan", capture=True))
    for item in plan.get("resource_changes", []):
        change = item["change"]
        if "delete" in change["actions"]:
            raise ValueError(f"plan would delete or replace {item['address']}")
        if (item["type"] == "aws_cloudfront_distribution" and (change.get("before") or {}).get("enabled")
                and not (change.get("after") or {}).get("enabled")):
            raise ValueError("edge has already been published; use its deployment runbook for changes")
    if args.apply:
        terraform("apply", "-input=false", "-no-color", "terraform.tfplan")
        outputs = terraform("output", "-json", capture=True)
        (directory / "outputs.json").write_text(outputs)
        print(f"Infrastructure outputs saved to {directory / 'outputs.json'}")
    else:
        print(f"Plan saved to {directory / 'terraform.tfplan'}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Infrastructure rebuild stopped: {exc}") from None
