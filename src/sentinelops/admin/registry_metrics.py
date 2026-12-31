"""Publish the current endpoint catalog to the workspace's own OTLP collector."""
import asyncio
import logging
import time

import httpx


def snapshot(management, children):
    # One timestamp ties a complete export to its heartbeat. Old label sets can
    # remain in the collector after an edit or archive until metric expiration.
    now = time.time_ns()

    def point(**labels):
        return {
            "attributes": [{"key": key, "value": {"stringValue": str(value)}} for key, value in labels.items()],
            "timeUnixNano": str(now), "asDouble": now / 1e9,
        }

    parent = management.workspace.public_config()["workspace"]
    spaces = [parent, *management.catalog.list()]
    endpoints = []
    registries = {parent["id"]: management.registry, **children}
    for space in spaces:
        registry = registries.get(space["id"])
        if registry is None:
            continue  # Activation is still in progress, retry on the next export.
        offset = 0
        while True:
            page = registry.list_endpoints(limit=100, offset=offset)
            for item in page["items"]:
                endpoints.append(point(
                    workspace=space["id"], workspace_name=space["name"], service=item["name"],
                    method=item["method"], route=item["route"], p95_ms=item["p95_ms"],
                    error_rate_pct=item["error_rate_pct"], enabled=str(item["enabled"]).lower(),
                ))
            offset += len(page["items"])
            if not page["items"] or offset >= page["total"]:
                break

    metrics = [{"name": "sentinelops_admin_snapshot_seconds", "gauge": {"dataPoints": [point()]}}]
    metrics.append({"name": "sentinelops_admin_workspace_seconds", "gauge": {"dataPoints": [
        point(workspace=space["id"], workspace_name=space["name"]) for space in spaces
    ]}})
    if endpoints:
        metrics.append({"name": "sentinelops_admin_endpoint_seconds", "gauge": {"dataPoints": endpoints}})
    return {"resourceMetrics": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "sentinelops-admin"}}]},
        "scopeMetrics": [{"scope": {"name": "sentinelops.admin"}, "metrics": metrics}],
    }]}


async def publish(management):
    async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
        while True:
            try:
                # Take the child references on the event loop, then read SQLite off-loop.
                children = {key: app.state.runtime.registry for key, app in management.children.items()}
                payload = await asyncio.to_thread(snapshot, management, children)
                response = await client.post("http://otel-collector:4318/v1/metrics", json=payload)
                response.raise_for_status()
                if response.json().get("partialSuccess", {}).get("rejectedDataPoints"):
                    raise ValueError("incomplete registry export")
            except Exception as exc:
                logging.getLogger(__name__).warning("registry_export_failed error=%s", type(exc).__name__)
            await asyncio.sleep(15)
