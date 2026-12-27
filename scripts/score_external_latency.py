"""Read-only ML diagnostics on verified Alibaba history or a registered Prometheus endpoint."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from sentinelops.ml.alibaba_training import load_minutes, service_windows_fast, split_of
from sentinelops.admin.latency_model import describe, lane_b_scores, load_external_bundle, load_lane_b, score
from sentinelops.public_data.alibaba import file_sha256


def replay(bundle, minutes, report, lane_b=None):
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
        if lane_b:
            predictions = lane_b_scores(lane_b, service, series)
            for row in rows:
                row["lane_b"] = predictions[row["minute"]]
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


async def live(bundle, endpoint_id, lane_b=None):
    from sentinelops.admin.registry import AdminServiceRegistry
    from sentinelops.admin.telemetry import PrometheusAdminTelemetry
    from sentinelops.admin.latency_routes import read_signal

    db = Path(os.environ["SENTINELOPS_ADMIN_DATABASE_PATH"])
    if not db.is_file():
        raise ValueError("Missing endpoint registry")
    registry = AdminServiceRegistry(db, endpoints_enabled=True)
    async with PrometheusAdminTelemetry(os.environ["SENTINELOPS_ADMIN_PROMETHEUS_URL"]) as provider:
        result = await read_signal(registry, provider, endpoint_id, bundle, lane_b)
    if result["status"] != "ready":
        raise ValueError("Insufficient contiguous mean latency history for this revision")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--lane-b-root", type=Path, help="ADR-023 handoff directory containing fit/b/fit.json")
    modes = parser.add_subparsers(dest="mode", required=True)
    archive = modes.add_parser("replay")
    archive.add_argument("--minutes", type=Path, required=True)
    archive.add_argument("--report", type=Path, required=True)
    modes.add_parser("live").add_argument("--endpoint-id", required=True)
    args = parser.parse_args()
    bundle = load_external_bundle(args.bundle)
    lane_b = load_lane_b(args.lane_b_root) if args.lane_b_root else None
    result = (replay(bundle, args.minutes, args.report, lane_b) if args.mode == "replay"
              else asyncio.run(live(bundle, args.endpoint_id, lane_b)))
    describe(result, bundle, lane_b)
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
