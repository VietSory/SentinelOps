"""Reproducible seeded traffic generator for student-api and shipping-service."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import math
import random
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

CITIES = ("Hanoi", "DaNang", "HoChiMinh", "CanTho", "HaiPhong")
TIERS = ("standard", "express")


def build_plan(
    *,
    target: str,
    count: int,
    seed: int,
    student_url: str,
    shipping_url: str,
) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    steps: list[dict[str, Any]] = []
    student_base = student_url.rstrip("/")
    shipping_base = shipping_url.rstrip("/")

    for index in range(count):
        if target in ("academic", "enroll"):
            operation = 2 if target == "enroll" else index % 3
            route = "/v1/student/" + ("grades", "courses", "enroll")[operation]
            step = {
                "service": "student-api", "method": "POST" if operation == 2 else "GET",
                "route": route, "url": student_base + route,
            }
            if operation == 2:
                action = "drop" if target == "academic" and index // 3 % 2 else "enroll"
                step["body"] = {"code": "INT305", "action": action}
            steps.append(step)
            continue
        if target == "student":
            svc = "student-api"
        elif target == "shipping":
            svc = "shipping-service"
        else:
            svc = rng.choice(("student-api", "shipping-service"))

        if svc == "student-api":
            route = rng.choice(("/v1/student/grades", "/v1/student/courses"))
            steps.append(
                {
                    "service": svc,
                    "method": "GET",
                    "route": route,
                    "url": f"{student_base}{route}",
                }
            )
        else:
            origin = rng.choice(CITIES)
            destination = rng.choice(CITIES)
            weight_kg = round(rng.uniform(0.5, 12.0), 1)
            tier = rng.choice(TIERS)
            query = urlencode(
                {"from": origin, "to": destination, "weight_kg": weight_kg, "tier": tier}
            )
            steps.append(
                {
                    "service": svc,
                    "method": "GET",
                    "route": "/v1/shipping/quote",
                    "url": f"{shipping_base}/v1/shipping/quote?{query}",
                }
            )
    return steps


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil(pct * len(ordered)) - 1))
    return round(ordered[idx], 3)


def run_traffic(
    *,
    target: str = "both",
    count: int = 20,
    seed: int = 42,
    student_url: str = "http://127.0.0.1:8101",
    shipping_url: str = "http://127.0.0.1:8102",
    timeout: float = 2.0,
    interval: float = 0.0,
) -> dict[str, Any]:
    plan = build_plan(
        target=target,
        count=count,
        seed=seed,
        student_url=student_url,
        shipping_url=shipping_url,
    )
    status_counts: Counter[str] = Counter()
    route_counts: Counter[str] = Counter()
    latencies: list[float] = []

    if interval < 0 or not math.isfinite(interval):
        raise ValueError("interval must be finite and nonnegative")
    start = time.perf_counter()
    for index, step in enumerate(plan):
        remaining = start + index * interval - time.perf_counter()
        if remaining > 0:
            time.sleep(remaining)
        t0 = time.perf_counter()
        req = Request(step["url"], method=step["method"])
        if "body" in step:
            req.add_header("Content-Type", "application/json")
            req.data = json.dumps(step["body"]).encode()
        try:
            with urlopen(req, timeout=timeout) as resp:
                resp.read()
                status = resp.status
        except HTTPError as exc:
            status = exc.code
            exc.read()
        except (URLError, TimeoutError, OSError):
            status = 0
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(elapsed_ms)
        route_counts[f"{step['service']} {step['method']} {step['route']}"] += 1
        status_counts[str(status)] += 1

    return {
        "seed": seed,
        "target": target,
        "total": count,
        "routes": dict(sorted(route_counts.items())),
        "statuses": dict(sorted(status_counts.items())),
        "p95_ms": _percentile(latencies, 0.95),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate reproducible local demo traffic")
    parser.add_argument("--target", choices=("student", "shipping", "both", "academic", "enroll"), default="both")
    parser.add_argument("--count", type=int, default=20)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--student-url", default="http://127.0.0.1:8101")
    parser.add_argument("--shipping-url", default="http://127.0.0.1:8102")
    parser.add_argument("--timeout", type=float, default=2.0)
    parser.add_argument("--interval", type=float, default=0, help="Seconds between request starts")
    args = parser.parse_args()
    summary = run_traffic(
        target=args.target,
        count=args.count,
        seed=args.seed,
        student_url=args.student_url,
        shipping_url=args.shipping_url,
        timeout=args.timeout,
        interval=args.interval,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
