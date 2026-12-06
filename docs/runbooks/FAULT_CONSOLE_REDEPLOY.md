# Reconnect the local fault console after an AWS rebuild

Use this procedure when the AWS UI is healthy but a previous local console no
longer targets the current cluster. Run Python commands from the reviewed checkout
root: `PYTHONPATH` does not override the current directory for `python -m`.
Preparation consists of read-only checks and reviewed configuration changes.
Do not inject a fault to test readiness. Start a
scenario only when its operator clicks and confirms it; remediation requires a
separate Approve on the concrete proposal in Operator UI.

Keep runtime JSON, kubeconfig, credentials and deployment captures outside Git.
Use the current deployment's private runtime directory and explicit context:

```sh
export AWS_PROFILE=your-reviewed-profile
export KUBECONFIG=/absolute/private/runtime/kubeconfig
export KCTX=your-reviewed-context
export NS=sentinelops-b-actions
k() { kubectl --context "$KCTX" -n "$NS" "$@"; }
aws sts get-caller-identity --query '{Account:Account,Arn:Arn}' --output json
```

Confirm account, cluster/namespace/Deployment UIDs and image digests against the
current deployment record. Names and successful HTTP responses alone do not
establish target identity. Never reuse an old cluster's OOM config or health epoch.

## Run positive scenarios before a prolonged Reject scenario

The accepted `de38fc6b` model uses a five-minute feature window and a median of
up to sixty preceding minutes as its relative baseline. A long fault remains in
that accepted history after Reset. A Ready pod, healthy fault mode and three
healthy SLO buckets prove recovery; they do not prove the model baseline is clean.

Use this order for a complete rehearsal:

1. Keep the system healthy for sixty minutes and pass
   `python -m scripts.check_risk_quiet --prometheus <reviewed-url> --minutes 60`.
2. Run the gradual positive scenario, receive the human approval, and verify
   recovery and its unchanged round checker. Respect the 600-second Payment
   cooldown before another Payment action.
3. Run the abrupt positive scenario and verify its separate human-approved
   recovery. The image has a 130-second startup delay before adding 950 ms.
4. The isolated OOM scenario can overlap a Payment scenario only after verifying
   separate target/proposal identities and no shared controller rollout. Console
   launcher processes are serialized. Distinguish the two proposals when approving.
5. Run the prolonged Reject scenario last, preserve its full declared observation
   window, then explicitly Reset. Before starting another positive rehearsal,
   collect a new healthy sixty-minute baseline and pass the same quiet checker.

At the start of a new positive rehearsal, pass `--require-quiet-baseline` to
`scripts.run_runbook_demo`. It runs the existing checker once before any database
initialization or deployment mutation, prints the failed services and refuses to
inject a regression when the gate fails. It requires `--prometheus` and cannot be
combined with Reject, kill-switch or failed-verification modes. Subsequent rounds
in the same invocation retain their existing cooldown rather than restarting a
sixty-minute gate between rounds. Mount the checker with the driver using the
updated idle Job example; no model, threshold or accepted history is changed.

A live rehearsal demonstrated why this order matters: after a prolonged rejected
fault, 34 of 58 eligible baseline mean-latency samples exceeded 750 ms. The median
baseline was 953.4 ms rather than about 3.9 ms in the earlier successful captures.
The subsequent abrupt fault produced an Isolation Forest score of 0.5274 and RCA
score of 0.6814, below the unchanged RCA minimum of 0.75. It correctly abstained
and escalated, but the positive rollback scenario failed its acceptance.

Do not lower the RCA/model thresholds, discard accepted history, start a new
stream to erase the failed run, or repeat injections until one passes. Preserve
the failed result, restore the service explicitly and rerun only after the
baseline precondition is verified. Do not relabel an unexpected escalation as a
passing positive scenario.

## Controller log is fresh but OOM reports an idle-baseline failure

`memory controller is not freshly observing an idle baseline` can mean a pending
proposal, an unhealthy controller or clock skew. Inspect the latest timestamped
JSON phase from `oom-demo-controller`. It must be exactly
`observing/no-current-oom-at-low-limit`; check the controller UID/config and the
workload's healthy 256Mi baseline as well.

Keep the existing freshness window: at most one second in the future and ten
seconds old. Synchronize the operator host clock through its normal time service.
When host time cannot be corrected during a demo, the source trigger also supports
explicit process-only calibration through Amazon Time Sync:

```sh
export DEMO_CONSOLE_OOM_CONFIG=/absolute/private/runtime/oom-console-config.json
export DEMO_CONSOLE_KUBECONFIG="$KUBECONFIG"
export DEMO_CONSOLE_KUBE_CONTEXT="$KCTX"
export DEMO_CONSOLE_OOM_CLOCK_SOURCE=amazon-time-sync
python -B -m scripts.demo_console.trigger_oom --check
```

The default remains `system`, with no NTP query. The optional source queries
`time.aws.com` over UDP port 123 before a PATCH can be authorized. Three samples
must agree within 0.05 seconds; each sample must have network delay at most
0.5 seconds and absolute clock offset at most 30 seconds. Invalid replies, timeouts and
inconsistent samples block the operation. There is no silent system-clock
fallback. Calibration applies only to the short-lived trigger process, using
monotonic elapsed time; it does not set host time or change the freshness/CAS
checks. Export the selection in the console's environment so child runners inherit
it. Do not add a fixed offset, widen freshness or bypass preflight.

## Node reads fail after bootstrap admin is revoked

EKS View/Edit policies do not necessarily permit `GET nodes`. The OOM preflight
must still verify Ready and absence of MemoryPressure on the exact scheduled
node. Grant only GET on the observed demo node names to both the controller
service account and, when needed, the local operator:

```sh
OPERATOR_USERNAME=$(kubectl --context "$KCTX" auth whoami -o jsonpath='{.status.userInfo.username}')
python -m scripts.aws_demo.oom_rbac \
  --node-name "$OBSERVED_NODE_A" --node-name "$OBSERVED_NODE_B" \
  --operator-username "$OPERATOR_USERNAME" \
  --output /absolute/private/runtime/oom-rbac.yaml
```

Set the two node variables from the reviewed cluster's actual node names while
bootstrap read access is available. Pass only one `--node-name` if one node is
needed. Rendering is offline and grants nothing. An authorized administrator
reviews and applies the generated RBAC, then revokes temporary bootstrap policies.
The optional operator ClusterRoleBinding references only the pinned-node GET role;
it does not bind the operator to the controller's Deployment PATCH role. The full
OOM renderer also accepts `--operator-username` with the same behavior.

After revocation, verify the real operator can read each pinned node and cannot
create cluster bindings:

```sh
kubectl --context "$KCTX" get node "$OBSERVED_NODE_A" -o name
kubectl --context "$KCTX" auth can-i create clusterrolebindings
python -B -m scripts.demo_console.trigger_oom --check
```

The second command must return `no`/exit 1; the final check must pass. Do not leave
ClusterAdmin enabled or replace exact node names with unrestricted node access.
If scheduling moves to an unlisted node, review and refresh the node binding.

## Review OOM evidence and choose the approval path explicitly

An OOM incident displays the recorded Kubernetes termination and proposed memory
change. Its fixed rule score is a value from 0 to 1, not an ML probability. HTTP
RED impact and memory usage remain unavailable unless actually measured; a rule
score does not fill those metrics or prove why memory was exhausted.

**Approve** uses the normal OOM policy, including evidence freshness. It sends no
`approval_mode`. **Manual memory recovery** is a distinct, explicitly confirmed
choice offered only when the server permits the bounded 64Mi to 256Mi recovery.
That choice sends `approval_mode=manual_memory_recovery`; it does not establish
fresh OOM cause or failed-pod evidence. Reject never sends a manual recovery mode.
If normal approval is blocked, inspect its outcome before choosing manual recovery;
the UI must not silently switch policies. Existing referenced OOM evidence remains
visible when a later manual recovery adds its own provenance.

## Regression buttons point at an old cluster or health store

Use [the source idle Job](../../scripts/aws_demo/demo-runner.yaml) and
[`run_runbook_demo.py`](../../scripts/run_runbook_demo.py), rather than a copied
runner with dated cluster/PVC/health values. `prepare_console_runner` renders that
template as a single-replica runner Deployment. Before preparing it:

1. Read `--health-stream` and `--source-store` from the live remediation controller.
   The stream must equal `SENTINELOPS_HEALTH_STREAM` in
   `sentinelops-workers-runtime`. The root can be `/artifacts/health` itself or a
   reviewed subdirectory; do not require a dated suffix.
2. Bind the runner's `HEALTH_ROOT`, `HEALTH_STREAM`, target ConfigMap, known-good
   registry and PVC names to that same current runtime. Pin its image digest and
   record its Deployment UID. Creating the idle runner must not invoke the driver.
3. Configure abrupt and gradual wrappers to invoke the source driver only after a
   console click. Use `--rounds 1`, the matching `--scenario`, and no `--approve-as`.
   For the standard gradual image, record
   `--image-params '{"max_ms":1200,"ramp_s":600,"start_delay_s":60}'`.
   Use the same application repository as the approved known-good image.
4. Keep rollback exclusive to the approved controller action. Do not add a watchdog
   that restores an image after timeout. A driver timeout is not recovery; inspect
   current state before any explicit operator reset.

The idle runner has no active deadline and mounts the kubelet-rotated
ServiceAccount token directly, so it does not expire during a demo day. Each
adapter call resolves the single running Pod by label. Check Pod readiness before
starting a regression; missing mounts require a newly reviewed runner, never an
automatic scenario retry.
When adding the OOM sidecar, preserve the updated desired controller manifest;
reapplying a pre-OOM workers manifest would remove the sidecar.

## Reconnect service tunnels and verify readiness

Run these forwards under the task's process manager with bounded restart on
failure. A Service forward still selects a Pod and can disconnect during rollout:

```sh
k port-forward --address 127.0.0.1 service/payment-service 18081:8000
k port-forward --address 127.0.0.1 service/inventory-service 18082:8000
```

Run each forward separately. Verify GET `/internal/faults` on both loopback ports.
The service names must match, with `healthy` mode and zero delay before a demo.
Use the [console configuration](../../scripts/demo_console/README.md) to bind the
reviewed wrappers; keep the HTTP server at `http://127.0.0.1:8765/` and never
expose it publicly. Check from the operator's Windows browser as well as WSL.

GET `/api/status` must report the expected actions configured, all runners idle,
`busy=false` and no unexpected command entries. Also run the OOM and regression
wrappers' read-only checks: a configured file path alone does not prove readiness.
An explicit Reset may reconnect and retry reads after rollout, but must not retry
an uncertain POST/PATCH or restore OOM memory without the approved recovery action.

Inventory project workloads with `k get deployments` and the expected current
manifest. Do not assert a fixed project count against `kubectl get deployments -A`:
that includes EKS system workloads. Check PVCs and model pins independently.

At demo end, stop only its console/forward processes and remove its idle runner Deployment,
temporary ConfigMap and optional operator node binding. Preserve PVCs and model
artifacts. Existing deployment fixes for risk CLI arguments and public UI asset
permissions are in commits `2cb8495` and `ff89e65`; use their successful CI evidence
when selecting a rebuild baseline.

## A recovered gradual run fails its timing or notification checks

Preserve the original receipts and run the unchanged checker first. A functional
rollback does not prove early-warning acceptance. The production model projection
does not supply the optional `service_signals.first_anomaly_at`; the round producer
now resolves the opening signal from the selected immutable health stream, checks
its artifact hash and database payload, and binds service, environment and policy
before using its SLO onset. Never substitute the host clock or parse onset from a
free-form explanation.

For an already completed run, a read-only reconstruction must retain original
receipt hashes, producer revision and runner invocation, use the same decision and
health ledger, and write a separate receipt with reconstruction provenance. Report
the original failure separately from the corrected producer result. Do not lower
lead-time thresholds, alter the onset or inject another fault to hide a receipt
error. A reconstructed pass is not a new end-to-end run of the updated producer.
