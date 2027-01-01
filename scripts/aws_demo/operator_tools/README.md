# AWS demo operator tools

These commands replace the machine-specific console, runner, CI watcher and
receipt collector used during the November 2026 AWS rehearsal. They run from a
fresh checkout; no `.local-ops` directory is needed. They operate on an existing,
configured AWS demo. Build that environment with [REBUILD.md](../REBUILD.md)
first. No command grants an AI permission to Approve or Reject remediation.

## Bind the environment

Use the Python environment with the project's declared dependencies. Install
AWS CLI, kubectl, Docker and GitHub CLI as needed for the command.
Before preparing a console runner, set `SENTINELOPS_K8S_136_SPEC` or pass
`--k8s-schema` with the [pinned OpenAPI document](../README.render.md).
Long-running commands can run in an existing user systemd session.

```bash
export AWS_PROFILE=your-profile
export AWS_REGION=your-region
export CLUSTER_NAME=your-cluster-name
export SENTINELOPS_AWS_RUNTIME="$HOME/sentinelops-demo-runtime"
export SENTINELOPS_AWS_CONTEXT=your-demo-context
export SENTINELOPS_AWS_NAMESPACE=sentinelops-b-actions
install -d -m 700 "$SENTINELOPS_AWS_RUNTIME"
aws sts get-caller-identity
aws eks update-kubeconfig --region "$AWS_REGION" --name "$CLUSTER_NAME" \
  --alias "$SENTINELOPS_AWS_CONTEXT" \
  --kubeconfig "$SENTINELOPS_AWS_RUNTIME/kubeconfig"
```

The context is mandatory. The helpers never fall back to kubectl's current
context. Keep the runtime directory outside the checkout; it can contain
credentials and cluster bindings. `AWS_PROFILE` names an existing login; do not
copy access keys into a command or tracked file.

Populate these runtime inputs from the approved build and render outputs:

- `runtime-model.json`: the runtime JSON used by
  [render_all.py](../render_all.py), including actual cluster/namespace/Deployment
  UIDs, `health_stream`, and the health, known-good, deployment-change and
  remediation PVC names. Start with
  [k8s-runtime.example.json](../k8s-runtime.example.json); replace placeholders
  with values from the target environment, not a previous deployment.
- `runtime-images.json`: the approved image map used for rendering, including
  digest-pinned `application` and `control-plane`. See
  [k8s-images.example.json](../k8s-images.example.json).
- `demo-images.json`: approved abrupt and gradual regression digests. Use
  [demo-images.example.json](demo-images.example.json) as the shape only. Build
  them with `docker/Dockerfile.payment-regression` and
  `docker/Dockerfile.payment-gradual-regression`, using the approved application
  digest as `BASE`. Never deploy the example digests.
- `oom-console-config.json`, when using OOM: the real target and controller
  bindings described in [FAULT_CONSOLE_REDEPLOY.md](../../../docs/runbooks/FAULT_CONSOLE_REDEPLOY.md).
  [oom-console.example.json](oom-console.example.json) shows the shape. Render the
  healthy workload with `scripts.render_oom_demo` and its controller policy with
  `scripts.aws_demo.oom_controller`; bind the UIDs read from those actual Deployments.
  The target must be healthy at 256Mi before injecting the separate OOM fault.

These are inputs, not credentials to invent. The runner uses existing
Secret-backed database identities, known-good ledger bindings and mounted
artifact stores from the rendered environment. If those are missing, complete
the bootstrap and model review in REBUILD.md; do not bypass the preflight.

## Prepare and start the console

```bash
python -m scripts.aws_demo.operator_tools.prepare_console_runner --name console-demo-runner
python -m scripts.aws_demo.operator_tools.console_runner gradual --check
```

Preparation creates an idle runner and mounts the checked-out driver and quiet
checker. It does not start a fault, choose a new model, or approve a proposal.
Keep the runner's `console-runner.json` binding. It records the Deployment UID
and source hash. Each adapter call resolves the single running Pod by label.
The kubelet rotates the Payment token. The observer uses a separate Secret.
Both regression modes check the mounted credentials and observer permissions
inside the Pod before starting the driver. The same check runs with `--check`.
Reset does not depend on the observer.

### Keep the dev observer available

For the EKS demo in `sentinelops-b-actions`, run the renewal timer on the console
host with the existing operator profile. It checks the cluster and namespace
UIDs in `runtime-model.json`, which must name `incident-observer-credentials`
as `observer_secret`. When less than two hours remain, it requests a 23-hour
`incident-worker` token bound to the existing Secret UID. It replaces only
`data.token` if the resource version is unchanged. This requires permission
to issue the account's tokens and read and patch that Secret. The timer
does not change RBAC or start a drill. A 23-hour lifetime leaves about an hour
before expiry at the scheduled check after 22 hours.

From the checkout root with the project virtual environment active and the
AWS and SentinelOps variables above set, install the user units.

```bash
install -d -m 700 ~/.config/sentinelops ~/.config/systemd/user
(
  umask 077
  printf '%s\n' "PATH=$PATH" "PYTHONPATH=$PWD:$PWD/src" \
    "AWS_PROFILE=$AWS_PROFILE" "AWS_REGION=$AWS_REGION" \
    "SENTINELOPS_AWS_RUNTIME=$SENTINELOPS_AWS_RUNTIME" \
    "SENTINELOPS_AWS_CONTEXT=$SENTINELOPS_AWS_CONTEXT" \
    "SENTINELOPS_AWS_NAMESPACE=$SENTINELOPS_AWS_NAMESPACE" > ~/.config/sentinelops/observer.env
)
install -m 600 scripts/aws_demo/operator_tools/sentinelops-observer.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now sentinelops-observer.timer
systemctl --user start sentinelops-observer.service
```

The timer checks at startup and every two hours while the user manager is running. Keep
the host online and the AWS session valid. Check the latest result with
`journalctl --user -u sentinelops-observer.service -n 10`. Allow time for
Kubernetes to update the mounted Secret, then run the read-only check above.
If it fails, inspect the reported identity and connectivity before starting
another drill.

Forward Payment and Inventory HTTP ports to `127.0.0.1:18081` and
`127.0.0.1:18082`; forward Prometheus to `127.0.0.1:19090`. Use the ports in the
rendered Service/Deployment manifests. Keep each forward as a separate process
or user service so its readiness can be checked independently.

For the standard rendered Services, run these in separate terminals:

```bash
kubectl --kubeconfig "$SENTINELOPS_AWS_RUNTIME/kubeconfig" --context "$SENTINELOPS_AWS_CONTEXT" \
  -n "$SENTINELOPS_AWS_NAMESPACE" port-forward --address 127.0.0.1 svc/payment-service 18081:8000
kubectl --kubeconfig "$SENTINELOPS_AWS_RUNTIME/kubeconfig" --context "$SENTINELOPS_AWS_CONTEXT" \
  -n "$SENTINELOPS_AWS_NAMESPACE" port-forward --address 127.0.0.1 svc/inventory-service 18082:8000
kubectl --kubeconfig "$SENTINELOPS_AWS_RUNTIME/kubeconfig" --context "$SENTINELOPS_AWS_CONTEXT" \
  -n "$SENTINELOPS_AWS_NAMESPACE" port-forward --address 127.0.0.1 svc/prometheus 19090:9090
```

```bash
python -m scripts.aws_demo.operator_tools.start_console --enable-faults
```

This starts only the loopback console at `http://127.0.0.1:8765/`. It writes
quoted adapter wrappers in the runtime directory and does not invoke them.
Add `--enable-oom` only after the isolated OOM workload, observer and exact-node
GET permissions are prepared. The adapter uses the existing Amazon Time Sync
clock option; it does not change the host clock. Follow the node-binding
command's `--help` for explicit cluster/principal/username/node inputs.

## Run one main demo while the operator is available

```bash
python -m scripts.check_risk_quiet --prometheus http://127.0.0.1:19090 --minutes 60
```

Wait for PASS. Positive console adapters repeat the quiet-baseline gate inside
the runner before database initialization or any Kubernetes mutation. Do not
delete history, reset the health stream, or change model thresholds to shorten
this wait. Run gradual alone, before any prolonged Reject scenario.

Use the console's gradual-image action only when the human operator can review
the new proposal and Approve it. The driver has bounded evidence waits even
though the proposal itself has no approval TTL. Leaving a driver waiting for an
unavailable operator can end the invocation without a receipt. Never interpret
that as a completed demo, and never approve an old proposal just to obtain PASS.

After launch, collect the native result in a new directory:

```bash
python -m scripts.aws_demo.operator_tools.collect_round --output "$SENTINELOPS_AWS_RUNTIME/round-evidence"
python -m scripts.check_demo_round "$SENTINELOPS_AWS_RUNTIME/round-evidence/round-1.json" --require 1
```

The collector reads `scripts.gradual_image`, not the historical abrupt status.
It copies `1.json` and `round-1.json` byte-for-byte, records their hashes and
uses the unchanged gradual checker. Multiple receipt directories require an
explicit `--receipt-dir`; existing local evidence is never overwritten. A failed
or timed-out driver stays failed. The collector never reconstructs an onset or
writes an approval. This is one-round evidence, not an L3 claim.

Use `python -m scripts.aws_demo.operator_tools.read_snapshot --output <new-file.json>`
for a read-only snapshot of health, approval hashes, dispatches, final states
and SNS publish receipts. Keep raw snapshots private until reviewed. Inbox
delivery and visible email chronology still require the operator's own check.

## Exact CI and notifier-only rollout

```bash
python -m scripts.aws_demo.operator_tools.watch_ci --run-id "$CI_RUN" --source "$SOURCE_SHA"
```

The watcher stores the exact run's JSON/log/exit in the runtime directory. A
queued or running job is not success. Inspect failures rather than replaying
mutations. To prepare a notifier-only update, set `AWS_ACCOUNT_ID` to the
reviewed account and capture the current controller into the private runtime:

```bash
kubectl --kubeconfig "$SENTINELOPS_AWS_RUNTIME/kubeconfig" --context "$SENTINELOPS_AWS_CONTEXT" \
  -n "$SENTINELOPS_AWS_NAMESPACE" get deployment remediation-controller -o json \
  > "$SENTINELOPS_AWS_RUNTIME/controller-snapshot.json"
python -m scripts.aws_demo.operator_tools.build_notifier \
  --controller-snapshot "$SENTINELOPS_AWS_RUNTIME/controller-snapshot.json" \
  --account-id "$AWS_ACCOUNT_ID"
python -m scripts.aws_demo.operator_tools.rollout_notifier --account-id "$AWS_ACCOUNT_ID" --ci-run "$CI_RUN"
```

Before rollout, `workers-desired-with-oom.yaml` in the runtime directory must be
the reviewed current workers render, including the OOM sidecar. Do not use an old
pre-OOM manifest. The builder writes `notifier-image.json`; rollout writes
`notifier-rollout.json` and minimal before/rollback evidence. Choose fresh output
paths for another update instead of overwriting receipts. These commands document
their required inputs in `--help`; the rollout checks exact source CI,
an idle healthy console and the current image before a leaf CAS patch. It keeps
other container images, model bindings, policy and persistent notification keys.
Rollback evidence is stored separately from credentials.

The [published rehearsal evidence](../../../docs/reports/aws-demo-20261129/README.md)
distinguishes native recovery, reconstructed receipt checks, failures and the
unfinished fresh gradual round. Historical evidence is not proof for a different
cluster or source version. Credentials, Terraform state/plan, login invitations
and full Secret-bearing runtime exports must stay outside Git.
