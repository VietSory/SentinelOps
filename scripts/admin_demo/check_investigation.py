"""Run a real two-breach, two-clear external incident drill on local binaries."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from fastapi.testclient import TestClient
import httpx

from scripts.admin_demo.check_academic import academic_stack
from sentinelops.admin.migration import prepare_pair
from sentinelops.api import create_app
from sentinelops.api_settings import Settings


def drill(bin_dir: Path, *, slow: bool = False):
    with academic_stack(bin_dir) as urls, TemporaryDirectory() as root:
        database = Path(root) / "admin.db"
        prepare_pair(database)
        settings = Settings(admin_enabled=True, admin_endpoints_enabled=True,
                            admin_token=secrets.token_urlsafe(), operator_token=secrets.token_urlsafe(),
                            admin_database_path=str(database), admin_prometheus_url=urls["prometheus"],
                            admin_jaeger_url=urls["jaeger"])
        with TestClient(create_app(settings=settings)) as api, httpx.Client(trust_env=False) as traffic:
            return exercise(api, traffic, urls, settings, slow)


def exercise(api, traffic, urls, settings, slow):
    admin = {"Authorization": "Bearer " + settings.admin_token}
    operator = {"Authorization": "Bearer " + settings.operator_token}
    enroll = "/v1/student/enroll"
    grades = "/v1/student/grades"
    keys = {}
    for method, route in [("POST", enroll), ("GET", grades)]:
        saved = api.post("/v1/admin/endpoints", headers=admin, json=dict(
            name="student-api", method=method, route=route, enabled=True, p95_ms=200, error_rate_pct=5))
        assert saved.status_code == 201, saved.text
        keys[route] = saved.json()["endpoint_id"]
    assert keys[grades] != keys[enroll]
    operations = "/v1/operations/external-incidents"
    start = (int(time.time()) // 60 + 1) * 60
    time.sleep(max(0, start - time.time()))
    previous = None
    report = {}
    next_poll = 0
    while time.time() < start + 360:
        now = time.time()
        failed = now < start + 120
        if failed != previous:
            traffic.post(urls["course"] + "/_demo/fault", json={
                "enabled": failed, "error_rate": int(failed and not slow), "delay_ms": 320 if failed and slow else 0}).raise_for_status()
            previous = failed
            print(("Course slow" if slow else "Course 503") if failed else "Course restored", flush=True)
        response = traffic.post(urls["student"] + enroll, json={"code": "INT305", "action": "enroll"})
        assert response.status_code == (503 if failed and not slow else 200)
        traffic.get(urls["student"] + grades).raise_for_status()
        if now >= next_poll:
            next_poll = now + 10
            listing = api.get(operations, headers=operator).raise_for_status().json()
            assert listing["total"] <= 1
            if listing["items"]:
                row = listing["items"][0]
                assert row["endpoint_id"] == keys[enroll]
                path = f"{operations}/{row['incident_id']}"
                if not report:
                    assert row["status"] == "open"
                    if slow:
                        assert row["peak_error_rate_pct"] == 0 and row["peak_p95_ms"] > 200
                    else:
                        assert row["peak_error_rate_pct"] > 5
                    assert api.get(path + "/investigation", headers=admin).status_code == 401
                    result = api.get(path + "/investigation", headers=operator).raise_for_status().json()
                    report = {k: v for k, v in result.items() if k != "evidence"}
                    print(json.dumps(report), flush=True)
                    assert result["qualified_root"] == "course-service" and not result["actions_allowed"]
                    assert result["edges"] and all(e["callee"] == "course-service" for e in result["edges"])
                    assert result["revision"] == 1 and result["endpoint_id"] == keys[enroll]
                if row["status"] == "recovered":
                    assert row["incident_id"] == report["incident_id"] and row["recovery_source"] == "natural"
                    for role in ("student", "course", "grade"):
                        counters = traffic.get(urls[role] + "/_demo/flush").raise_for_status().json()
                        assert not counters["metric_errors"] and not counters["trace_errors"], counters
                    return dict(investigation=report, incident=row, grade_incidents=0)
        time.sleep(max(0, 1.5 - (time.time() - now)))
    raise AssertionError("incident did not open and recover within the deadline")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bin-dir", type=Path, required=True)
    parser.add_argument("--slow", action="store_true", help="Delay Course by 320 ms instead of returning 503")
    args = parser.parse_args()
    print(json.dumps(drill(args.bin_dir, slow=args.slow)))
