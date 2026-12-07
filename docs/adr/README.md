# Architecture Decision Records

ADRs protect frozen product decisions from accidental redesign during implementation.

Status values: `Proposed`, `Accepted`, `Superseded`.

Breaking changes require a new ADR before code is merged.

## Current decisions

| ADR | Status | Scope |
| --- | --- | --- |
| [001](ADR-001-system-boundaries.md) | Accepted | Pipeline responsibilities |
| [002](ADR-002-ml-models.md) | Accepted | IF/XGBoost roles and leakage boundary |
| [003](ADR-003-rca-strategy.md) | Accepted | Deterministic evidence-based RCA |
| [004](ADR-004-grounded-llm.md) | Accepted | Explanation-only LLM and fallback |
| [005](ADR-005-controlled-remediation.md) | Accepted | Approved, verified, audited actions |
| [006](ADR-006-control-plane-and-storage.md) | Accepted 2026-10-26 | Modular control plane, adapters and storage |
| [007](ADR-007-contract-compatibility-and-provenance.md) | Accepted 2026-10-26 | Strict legacy payloads, supplemental envelopes, semantic validation |
| [008](ADR-008-event-time-and-evaluation.md) | Accepted 2026-10-26 | Time, missingness, provenance and evaluation semantics |
| [009](ADR-009-payment-rollback-runbook.md) | Accepted 2026-10-26 | Known-good Payment image rollback |
| [010](ADR-010-public-training-data-and-transfer.md) | Accepted; source choice superseded by 011 | Public provenance, local integration and source-transfer gates |
| [011](ADR-011-frozen-gamma-rcaeval-contract.md) | Accepted historically; prospective primary fitting superseded by 014 | Frozen v1 reproduced unchanged; RCAEval role and source isolation retained |
| [012](ADR-012-continuous-incident-consumer.md) | Accepted for local implementation | Accepted continuous-health lineage, stable delayed grouping and durable incident publication; full G4 remains separate |
| [013](ADR-013-native-rcaeval-evaluation.md) | Accepted for native development software | Exact source clocks/entities, research-only support and post-business label evaluation; no operational/quality G4 acceptance |
| [014](ADR-014-proposed-local-training-evidence.md) | **Superseded by 016** (2026-11-08); accepted 2026-10-31 | Prospective local HTTP primary training, independent oracle/labels/groups; versioned v2 contract; readiness not implied |
| [015](ADR-015-detector-event-evaluation-coverage.md) | Accepted 2026-11-08 — explicit owner approval | Evaluation-only abrupt S1 detector events beside unchanged gradual protocol; H4 via separate Kubernetes S2 |
| [016](ADR-016-public-production-training-source.md) | Accepted 2026-11-08 — explicit owner approval | IF/XGBoost trained on Alibaba production traces (`http-relative-5m/v1`); local data evaluation-only; supersedes ADR-014 training source |
| [017](ADR-017-cumulative-service-evaluation.md) | Accepted 2026-11-10 — explicit owner approval (D-24), before layer-2 epoch 2 data | Evidence per (system version, service, epoch); new services add a supplementary epoch on the same bundle, no full rerun or silent pooling |
| [018](ADR-018-proposed-monotone-latency-detector.md) | **Rejected** 2026-11-12 by owner | Proposed serving the bundled MAD/slope controls; owner requires trained models to drive detection. `alc` capture stopped unevaluated and deleted |
| [019](ADR-019-breach-relative-retrain.md) | Accepted 2026-11-13 — explicit owner approval | Retrain IF on latency level/peak and XGBoost as a monotone breach-relative exceedance model (`http-relative-5m/v2`); calibrated thresholds; synthetic pre-capture gate; `alb` as development data; confirm on epoch `ald` |
| [020](ADR-020-ltfp-development.md) | Proposed 2026-11-26 | Keep the verified baseline pending heldout and runtime evidence for LTFP. |
| [021](ADR-021-lane-b-v17-preregistration.md) | Accepted 2026-11-30 — explicit owner approval | Lane B v17 pre-registration: Alibaba proxy event rule, `adsketch_mad_or` candidate and gate. |
| [022](ADR-022-lane-a-v17-holdout.md) | Accepted 2026-11-30 — explicit owner approval | Lane A v17 holdout: Q-07 FAIL for all forecasts; keep XGBoost `de38fc6b`, do not replace with LTFP; graph effect inconclusive. |
| [023](ADR-023-lane-b-v17-result.md) | Accepted 2026-12-07 | Lane B v17 Alibaba proxy ranking returns KEEP Isolation Forest `de38fc6b`; the owner switches EKS dev demo live anomaly scoring to ADSketch + MAD; Isolation Forest remains in RCA ranking. Release and gates unchanged. |

ADR-001…005 remain current. ADR-007 supersedes the contradictory unknown-field rule and example wire formats in historical PRODUCT_SPEC v1.0; that source is archived. Numeric thresholds/performance targets are not automatically accepted or measured by these ADRs.
