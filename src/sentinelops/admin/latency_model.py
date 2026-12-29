"""Verified external latency inference. Import only when the ML extra is enabled."""
from datetime import datetime, timezone

from sentinelops.ml.lane_b_runtime import LaneBDetector
from sentinelops.ml.local_evaluation import DetectorPersistence
from sentinelops.ml.model_benchmark_detector import predict_detectors
from sentinelops.ml.model_benchmark_detector_combo import COMBO_MODEL, combo_score
from sentinelops.ml.model_benchmark_detector_fit import BUCKET_SECONDS, DetectorMinute, project_detector_run
from sentinelops.ml.models import load_bundle
from sentinelops.ml.alibaba_training import load_config, service_windows_fast

# ADR-022. Do not accept a different bundle via CLI, API or discovery.
MANIFEST = "d52df5846ac5027507d96b67c751f02f2c5519e3ea970fbdc3599207d18eb84e"


# ADR-023 final handoff. The development pilot is not interchangeable.
LANE_B_FIT = "113e847de028b371cb47f5470c26a9b3cd9578bfcd396b8ae2d7987a124ab076"


def load_lane_b(root):
    return LaneBDetector.load(root, model_id=COMBO_MODEL, fit_sha256=LANE_B_FIT)


def lane_b_scores(detector, service, series):
    """Use the frozen combo and separately score the standalone ADSketch operating point."""
    fit = detector.fit
    history = (DetectorMinute(service, int(t) * BUCKET_SECONDS, float(rt)) for t, rt in series.rt.items())
    projected = project_detector_run(history, run_id=service, split="inference")
    protocol = dict(step_seconds=BUCKET_SECONDS, entry_windows=fit.persistence, exit_windows=fit.persistence)
    state = {key: DetectorPersistence(protocol) for key in ("combo", "adsketch")}
    by_minute = {}
    for pred in predict_detectors(fit.model, projected):
        if pred.model_id in ("adsketch", "median_mad"):
            by_minute.setdefault(pred.timestamp // BUCKET_SECONDS, {})[pred.model_id] = pred.score
    for minute, row in by_minute.items():
        stamp = datetime.fromtimestamp(minute * BUCKET_SECONDS, timezone.utc).isoformat()
        row["combo"] = combo_score(row["median_mad"], row["adsketch"], detector.operating_point["thresholds"])
        for name, model in (("combo", COMBO_MODEL), ("adsketch", "adsketch")):
            flag = None if row[name] is None else row[name] >= fit.calibration[model]["threshold"]
            row[name + "_flag"] = flag
            row[name + "_entered"] = state[name].update(stamp, stamp, flag)["entered"]
    return by_minute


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


def load_external_bundle(path):
    bundle = load_bundle(path, expected_manifest_sha256=MANIFEST)
    if bundle[0]["provenance"]["config"] != load_config():
        raise ValueError("Feature configuration differs from the trained model")
    return bundle


def describe(result, bundle, lane_b):
    manifest = bundle[0]
    if lane_b:
        result["lane_b"] = dict(fit_sha256=LANE_B_FIT, model_id=COMBO_MODEL,
                                component_thresholds=lane_b.operating_point["thresholds"],
                                combo_threshold=lane_b.operating_point["threshold"],
                                standalone_adsketch_threshold=lane_b.fit.calibration["adsketch"]["threshold"],
                                persistence=lane_b.fit.persistence)
    result.update(model_version=manifest["model_version"], manifest_sha256=MANIFEST,
                  if_threshold=manifest["thresholds"]["isolation_forest"],
                  risk_thresholds=manifest["risk_thresholds"], horizon_seconds=300,
                  forecast_mean_latency_ms=manifest["provenance"]["config"]["serving"]["breach_latency_ms"],
                  actions_allowed=False)
    return result


def latest_prediction(bundle, lane_b, endpoint_id, observations):
    import pandas as pd

    config = bundle[0]["provenance"]["config"]
    series = pd.DataFrame.from_dict(observations, orient="index", columns=["rt", "rate"]).sort_index()
    rows = score(bundle, service_windows_fast(series, config)[-1:])
    if not rows or rows[0]["minute"] != max(observations):
        return None
    row = rows[0]
    if lane_b:
        prediction = lane_b_scores(lane_b, endpoint_id, series)[row["minute"]]
        # A single bounded read cannot prove a transition before this history.
        row["lane_b"] = {k: v for k, v in prediction.items() if not k.endswith("_entered")}
    return row
