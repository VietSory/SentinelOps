# Model training, review and serving

Isolation Forest and XGBoost are trained only on Alibaba
`cluster-trace-microservices-v2022` production traces
([ADR-016](../adr/ADR-016-public-production-training-source.md)). Local systems
are evaluation only. Local-data fitting (ADR-014) and its per-service candidate,
handoff, release and parity tools were retired on 2026-11-09 with owner approval;
they stay readable in git history, and their recorded evidence (candidate
`38bcc766`, D-19) is unchanged. Current model: `de38fc6b` under [ADR-019](../adr/ADR-019-breach-relative-retrain.md);
see its [G3 packet](../reports/G3_CANDIDATE_ALIBABA_DE38FC6B.md) and
[layer-2 report](../reports/LAYER2_LOCAL_ALIBABA_DE38FC6B.md). RCAEval remains RCA-only.

Numerical primitives implement actual train-only RobustScaler/IsolationForest,
median/MAD control and XGBoost binary risk. Per-service matrices preserve native
identities. Calibration ECDFs and higher-quantile thresholds use the designated
healthy calibration distribution with the same false-alert budget for IF/MAD.
Contamination stays `auto`; seed/config is saved. XGBoost uses train-only class
weighting, with fixed recorded watch/degrading thresholds and no test early stopping.
Required missing features reject inference; optional CPU/memory/DB observations are
never invented. Existing causal features retain their source-specific schemas.

Fixture tests fit estimators on explicitly synthetic matrices, serialize genuine
temporary artifacts and compare loaded inference. These artifacts cannot activate;
they are not trained SentinelOps models, data acceptance or performance evidence.

Bundles contain exact ordered features, train/calibration identities, source and
feature versions, preprocessing/model bytes, hashes, ECDF identity, thresholds,
seed/config and library versions. Loading verifies every checksum and library
version before loading trusted local joblib. Do not load API uploads/untrusted
pickle. Training writes `activation_allowed=false`, never the serving release ledger.

`ModelRegistry.load` consumes a separate operator-controlled content-addressed
`validated-model-release/v1`. Only the ADR-016 Alibaba release is servable: one
shared `sentinelops-model/v3` bundle for every business route, whose approval binds
the same model, separately accepted G2/G3, profile-v2 source parity, the fit report
and frozen config hashes, and evaluation refs. The registry checks them before
loading weights. Fixture, GAMMA and retired local-data bundles are rejected even
with forged PASS flags.
No endpoint writes approvals. Environment configuration uses both
`SENTINELOPS_MODEL_STORE` and `SENTINELOPS_MODEL_RELEASE_REF`; absent configuration
leaves the registry empty and `/v1/detect` returns 503. Invalid configured artifacts
fail initialization. Each worker pins its loaded bundle; process restart selects a
new immutable release. Distributed hot activation/CAS and production registry audit
are not claimed by this local loader.

The Alibaba bundle runs in the incident worker on accepted Prometheus v2 history.
Consumers read its available detection and risk signals from the pinned incident
revision. Missing history leaves the corresponding signal unavailable.

The risk worker can run a frozen Lane B detector for runtime parity. Give
`scripts/run_risk_worker.py` both `--lane-b-detector adsketch` (or
`adsketch_mad_or`) and `--lane-b-fit-sha256 SHA`. Place the frozen checkpoint at
`fit/b/fit.json` under `--model-store`. Use the fit file SHA-256 from the Lane B
freeze. The risk worker exits with `model_unavailable` if the pair is incomplete,
the fit is missing or invalid, or the selected operating point is unavailable.
Omit both flags to run the default validated release. On EKS, set
`lane_b_detector` and `lane_b_fit_sha256` in the runtime JSON passed to
`scripts/aws_demo/render_all.sh`; the renderer adds both flags to the
`risk-worker` sidecar and rejects a half-configured pair.

For each consumed bucket, look in `--scratch-store/signals` for the
`lane-b-detector/v1` receipt. It pins the fit digest, accepted batch and decision
time and records per-service scores, threshold flags and persistence. A missing
Lane B score is stored as `null`. Replay the same accepted mean latencies with
the recorded decision times and compare raw scores within `1e-6`. Start replay
at the worker session's first consumed bucket because persistence is in memory.
The validated Alibaba release still supplies the risk forecast and the
incident worker's model signals. Lane B release approval remains a separate
decision under ADR-021.

For EKS delivery of `de38fc6b`, see the
[modelwire runbook](../../scripts/aws_demo/MODELWIRE.md): exact release-store
layout, checksum-verified local/S3-to-PVC Jobs, worker/controller selection and
the fresh health-stream requirement when an existing consumer changes models.

The existing `/v1/detect` and `/v1/risk` routes still accept the legacy
`FeatureWindow` shape. With an Alibaba release loaded, they return
`409 model_requires_stream_history` for that shape because it cannot provide accepted
v2 history (owner decision 2026-11-09: no second inference path in the API). The
`model` dependency in `/ready` reports bundle load status, and `direct_inference`
is `false` for the Alibaba release. Verify the incident worker's v2 stream and a published incident revision
when accepting H1. The explicit demo remains separately marked.

Event evaluation matches actual alert emissions one-to-one to independent evaluator
events, keeps duplicate/missed alerts, reports measured delay/lead time and denominators,
and refuses to invent uncertainty or timing for missing/instantaneous precursors.
No numerical fixture score is reported as benchmark accuracy. Independent session
evidence, sealed final evaluation and a bootstrap protocol remain prerequisites for
generalization/uncertainty claims.

## Recorded model-signal clocks

The continuous collector emits `validated-window-model/v2` with a separate
`inference_started_at` and `evaluated_at`. It pins feature eligibility and model
execution to the recorded start, then records prediction availability at actual
completion. Alibaba uses `validated-window-model/v3`, which additionally pins
`model_feature_ref` and `source_batch_ref` to accepted profile-v2 history.
Replay recomputes with the original start and validates completion
ordering, source identity, signal status and actual estimator output. Completion
time does not become the feature freshness decision. The existing RCA stale
support guard still applies at the later RCA decision; replaying a valid inference
does not automatically make it eligible RCA evidence.

Readers retain v1 completion-based replay because v1 did not capture a start. No
historical start is invented and immutable v1 artifacts are not rewritten. Both
canonical and legacy replay use the same validator. Unsupported versions and
forged status/clock combinations fail closed. The strict HTTP prediction payloads,
source contract, model admission and activation gates are unchanged.

## Training on Alibaba production traces

Detectors are trained on Alibaba `cluster-trace-microservices-v2022` MSRTMCR
(production; research and study use per its README). Local corpora and the
detector-event epochs are evaluation only.

```sh
# 1. Immutable acquisition: one 3-minute archive per file, SHA-256 recorded at download.
#    Files 0..119 cover trace hours 0-6; the download loop retries and never overwrites.
# 2. Aggregate HTTP minutes per microservice (streams each archive, no extraction):
python -m scripts.aggregate_alibaba --raw <root>/raw --output <root>/minutes
# 3. Fit and evaluate under the frozen configs/alibaba_relative_features.json (clean checkout):
python -m scripts.train_alibaba --minutes <root>/minutes --output <root>/fit-<date>
# 4. Package a checksum-pinned bundle (sentinelops-model/v3, origin admitted-alibaba-v2022):
python -m scripts.package_alibaba_bundle --fit <root>/fit-<date> --output <root>/bundle-<date>
```

What each step does:

- **Features (`http-relative-5m/v2`, ADR-019):** compare the last five minutes with
  the service's trailing median (5–60 minutes, strictly before the window). The
  six features are latency level/slope/peak, call-rate level/slope and the log
  ratio of baseline latency to the breach level. IF uses latency level and peak.
- **Breach labels:** latency above K × baseline for two consecutive minutes,
  K ∈ {2, 4, 8, 16, 32, 64}. XGBoost predicts an onset within 300 s from three
  breach-relative latency inputs with increasing monotone constraints. Serving
  uses the frozen 750 ms SLO. `watch`/`degrading` thresholds come from Alibaba
  calibration at K = 64/16, respectively; do not reuse a fixed 0.8 threshold.
- **Pre-capture gate:** packaging requires the frozen synthetic fault-shape
  gate to pass. This checks that the trained models respond to the prescribed
  shapes; it is not local quality acceptance.
- **Splits:** by microservice identity (60/20/20), so evaluation services are
  never fitted.
- **5xx:** the source has no error field. Errors are covered by the SLO rule.
  MAD and slope are evaluation-only controls; they do not drive serving alerts.
- **Transform:** `service_windows` is the single-window reference and
  `service_windows_fast` the vectorised training path; a test keeps them equal.
- **No activation authority:** the bundle is never an approval or activation. G3, parity and
  release apply unchanged.

## Evaluation

| Layer | Command | Role |
| --- | --- | --- |
| 1 — unseen Alibaba services | `scripts.alibaba_controls --fit … --minutes … --output …` | Frozen config, run once; Q-05/Q-07 controls with ADR-019 bundled risk thresholds |
| 2 — local epoch `ald` (ADR-019) | `scripts.evaluate_alibaba_local` | Official local result; plan frozen before capture, ≥30 healthy minutes before each fault |
| ADR-015 epoch replay | `scripts.evaluate_alibaba_legacy_p95` | Development only: profile v1 has no `_sum`, so p95 replaces mean latency |

The ADR-015 detector epoch is still audited and frozen with
`scripts.audit_detector_events`; its event, persistence and bootstrap functions in
`ml.detector_evaluation` are shared by the replay.

## Source parity and serving release

1. `scripts.check_alibaba_source_parity --kind KIND --bundle BUNDLE --manifest-sha256 SHA
   --environment NAME --verified-by NAME --output DIR` runs the services on an owned
   kind cluster and checks criteria `alibaba-parity-criteria/v1` (P1–P6), fixed
   before measurement. Any failure makes the record `FAIL`; a run that stops early
   (bundle, readiness, preflight, deployment, interrupt) still writes `FAIL` evidence
   and exits non-zero. The output keeps the raw Prometheus responses as measurement
   provenance and a diagnostics file with status and event reasons only; sandbox
   tokens and the kubeconfig are always removed from it.
2. The owner decides G3 from the review packet
   ([current packet](../reports/G3_CANDIDATE_ALIBABA_DE38FC6B.md), D-27).
3. `scripts.build_alibaba_release --bundle … --manifest-sha256 … --controls …
   --parity-record … --parity-verification … --approved-by … --decision-note …
   --confirm-owner-decision --output NEW_DIR` writes a new trusted store after
   checking that every piece of evidence binds the exact bundle. It activates
   nothing; select the release with `SENTINELOPS_MODEL_STORE` /
   `SENTINELOPS_MODEL_RELEASE_REF`.

Live inference needs a v2 health stream (`--source-profile
prometheus-increase-60s-5s/v2`). Before a service has five baseline minutes ahead
of a five-minute window, its model signal is unavailable, never zero. For a new
stream epoch, supply healthy traffic until all three services can infer from
accepted history before injecting a fault. `/ready` reporting `model=true` only
confirms bundle load; inspect incident `service_signals` to verify actual inference.
See the [machine B rollout](../reports/LANE_B_ALIBABA_DE38FC6B_ACTIVATION.md)
for the exact release, parity, baseline and live-check evidence.

Code after ADR-019 rejects `http-relative-5m/v1` bundles, including `badf9da0`.
Keep the old immutable host release, model store and stream epoch together for
rollback; do not restart an old bundle with the new feature implementation.
