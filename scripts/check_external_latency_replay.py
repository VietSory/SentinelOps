"""Check real replay results against the online transform using only past observations."""
import argparse
import json
import math
from datetime import datetime, timezone
from pathlib import Path

from sentinelops.admin.latency_model import MANIFEST, load_lane_b
from sentinelops.ml.lane_b_runtime import LaneBDetector
from sentinelops.ml.alibaba_live import relative_feature_values
from sentinelops.ml.alibaba_training import load_config, load_minutes, split_of
from sentinelops.ml.models import load_bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--minutes", type=Path, required=True)
    parser.add_argument("--lane-b-root", type=Path)
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    result = json.loads(args.results.read_bytes())
    data, _ = load_minutes(args.minutes)
    manifest, detector, risk = load_bundle(args.bundle, expected_manifest_sha256=MANIFEST)
    assert result["mode"] == "historical-replay" and result["model_version"] == manifest["model_version"]
    assert ("lane_b" in result) == bool(args.lane_b_root)
    if args.lane_b_root:
        combo = load_lane_b(args.lane_b_root)
        standalone = LaneBDetector(combo.fit, "adsketch")
        assert result["lane_b"]["fit_sha256"] == combo.fit.fit_sha256
    checked = 0
    for run in result["runs"]:
        service = run["service"]
        assert split_of(service) == "evaluation"
        minutes = {r.minute: (r.http_rt_ms, r.http_mcr_sum)
                   for r in data[data.msname == service].itertuples()}
        for row in run["windows"][::35]:
            anchor = row["minute"]
            past = {k: x for k, x in minutes.items() if k <= anchor}
            values = relative_feature_values(past, anchor, load_config())
            prediction = detector.predict([values])["isolation_forest"]
            assert bool(prediction["alert"][0]) == row["if_anomaly"]
            assert math.isclose(prediction["raw_score"][0], row["if_raw"], abs_tol=1e-10)
            assert math.isclose(risk.predict_proba([values])[0, 1], row["xgboost_score"], abs_tol=1e-6)
            if args.lane_b_root:
                for name, model in (("adsketch", standalone), ("combo", combo)):
                    actual = model._predict(end=datetime.fromtimestamp(anchor * 60, timezone.utc),
                                            stream_id=service, service=service, minutes=past)
                    assert math.isclose(actual["score"], row["lane_b"][name], abs_tol=1e-10)
                    assert row["lane_b"][name + "_flag"] == (actual["score"] >= model.operating_point["threshold"])
            checked += 1
    assert checked > 0
    print(f"Verified {checked} anchors with past data only.")


if __name__ == "__main__":
    main()
