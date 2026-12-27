"""Read-only ML diagnostics on verified Alibaba history or a registered Prometheus endpoint."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path

from sentinelops.ml.alibaba_training import load_config, load_minutes, service_windows_fast, split_of
from sentinelops.ml.models import load_bundle
from sentinelops.public_data.alibaba import file_sha256

# ADR-022. Do not accept a different bundle via CLI, API or discovery.
MANIFEST = "d52df5846ac5027507d96b67c751f02f2c5519e3ea970fbdc3599207d18eb84e"


def score(bundle, windows):
    manifest, detector, risk = bundle
    if not windows:
        return []
    features = [row["features"] for row in windows]
    detected = detector.predict(features)["isolation_forest"]
    scores = risk.predict_proba(features)[:, 1]
    limits = manifest["risk_thresholds"]
    return [
        {"minute": int(row["minute"]), "baseline_ms": row["baseline_rt"],
         "if_percentile": float(detected["score"][i]), "if_raw": float(detected["raw_score"][i]),
         "if_anomaly": bool(detected["alert"][i]), "xgboost_score": float(value),
         "risk_state": "degrading" if value >= limits["degrading"] else
                       "watch" if value >= limits["watch"] else "normal"}
        for i, (row, value) in enumerate(zip(windows, scores))
    ]


def replay(bundle, minutes, report):
    manifest = bundle[0]
    if file_sha256(report) != manifest["provenance"]["report_sha256"]:
        raise ValueError("Training report does not match the pinned bundle")
    sources = json.loads(report.read_bytes())["source_archives"]
    data, provenance = load_minutes(minutes)
    if provenance != sources[:len(provenance)]:
        raise ValueError("Expected a verified prefix of the Alibaba source archives")
    config = manifest["provenance"]["config"]
    runs = []
    data_minutes = data.minute.nunique()
    if data_minutes < config["baseline"]["min_minutes"] + config["window_minutes"]:
        raise ValueError("Insufficient archived history")
    for service, group in data.groupby("msname", sort=True):
        if split_of(service) != "evaluation" or len(group) != data_minutes:
            continue
        series = group.set_index("minute")[["http_rt_ms", "http_mcr_sum"]].rename(
            columns={"http_rt_ms": "rt", "http_mcr_sum": "rate"}).sort_index()
        rows = score(bundle, service_windows_fast(series, config))
        for row in rows:
            row["mean_ms"] = float(series.at[row["minute"], "rt"])
        runs.append({"service": service, "windows": rows})
        if len(runs) == 10:
            break
    if not any(run["windows"] for run in runs):
        raise ValueError("No evaluation service with full coverage")
    return {"source": "Alibaba MSRTMCR v2022", "mode": "historical-replay",
            "split": "evaluation", "archives": len(provenance), "source_rows": len(data),
            "selection": "first ten complete services in lexical order", "runs": runs}


async def live(bundle, endpoint_id):
    import pandas as pd
    from sentinelops.admin.registry import AdminServiceRegistry
    from sentinelops.admin.telemetry import (PrometheusAdminTelemetry, _latest_completed_bucket,
                                              _scalar, _validate_endpoint_labels)
    from sentinelops.contracts import utc_time
    from sentinelops.telemetry.prometheus import DURATION_SUM, DURATION_COUNT

    db = Path(os.environ["SENTINELOPS_ADMIN_DATABASE_PATH"])
    if not db.is_file():
        raise ValueError("Missing endpoint registry")
    registry = AdminServiceRegistry(db, endpoints_enabled=True)
    current = registry.endpoint_history(endpoint_id, limit=1)["items"][0]
    target = current["config"]
    if not target["enabled"]:
        raise ValueError("Endpoint is disabled")
    identity = target["name"], target["method"], target["route"]
    _validate_endpoint_labels(*identity)
    config = bundle[0]["provenance"]["config"]
    count = config["baseline"]["max_minutes"] + config["window_minutes"]
    observations = {}
    async with PrometheusAdminTelemetry(os.environ["SENTINELOPS_ADMIN_PROMETHEUS_URL"]) as provider:
        end = _latest_completed_bucket(datetime.now(timezone.utc), provider.watermark_seconds)
        selector = provider._endpoint_selector(*identity)
        for offset in range(count):
            at = end - timedelta(minutes=offset)
            if at - timedelta(minutes=1) < utc_time(current["at"]):
                break
            bucket = await provider._fetch_bucket(*identity, at)
            requests = bucket["raw_requests"]
            if bucket["coverage"] < provider.minimum_coverage or not requests or requests < provider.minimum_requests:
                break
            total, samples = await asyncio.gather(*(
                provider._query(f"sum(increase({metric}{{{selector}}}[60s]))", at)
                for metric in (DURATION_SUM, DURATION_COUNT)))
            duration, n = _scalar(total, "duration_sum"), _scalar(samples, "duration_count")
            if not duration or duration <= 0 or not n or not math.isclose(n, requests, abs_tol=1e-6):
                break
            observations[int(at.timestamp()) // 60] = (duration / n, requests)
    if registry.endpoint_history(endpoint_id, limit=1)["items"][0]["revision"] != current["revision"]:
        raise ValueError("Endpoint changed during collection")
    series = pd.DataFrame.from_dict(observations, orient="index", columns=["rt", "rate"]).sort_index()
    rows = score(bundle, service_windows_fast(series, config)[-1:])
    if datetime.now(timezone.utc) >= end + timedelta(minutes=1):
        raise ValueError("Forecast anchor expired. Retry on a fresh completed minute.")
    if not rows or rows[0]["minute"] != int(end.timestamp()) // 60:
        raise ValueError("Insufficient contiguous mean latency history for this revision")
    return {"source": "prometheus", "mode": "live-shadow", "endpoint_id": endpoint_id,
            "revision": current["revision"], "service": identity[0], "method": identity[1],
            "route": identity[2], "end_utc": end.isoformat(), "minutes": len(observations),
            "mean_ms": observations[rows[0]["minute"]][0], "prediction": rows[0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    modes = parser.add_subparsers(dest="mode", required=True)
    archive = modes.add_parser("replay")
    archive.add_argument("--minutes", type=Path, required=True)
    archive.add_argument("--report", type=Path, required=True)
    modes.add_parser("live").add_argument("--endpoint-id", required=True)
    args = parser.parse_args()
    bundle = load_bundle(args.bundle, expected_manifest_sha256=MANIFEST)
    manifest = bundle[0]
    if manifest["provenance"]["config"] != load_config():
        raise ValueError("Feature configuration differs from the trained model")
    result = (replay(bundle, args.minutes, args.report) if args.mode == "replay"
              else asyncio.run(live(bundle, args.endpoint_id)))
    result.update(model_version=manifest["model_version"], manifest_sha256=MANIFEST,
                  if_threshold=manifest["thresholds"]["isolation_forest"],
                  risk_thresholds=manifest["risk_thresholds"], horizon_seconds=300,
                  forecast_mean_latency_ms=manifest["provenance"]["config"]["serving"]["breach_latency_ms"],
                  actions_allowed=False)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
