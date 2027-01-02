"""Pair the dev console's HTTP faults with two read-only Education routes."""
from __future__ import annotations

import asyncio
import json

import httpx

PEERS = {"payment": "grades", "inventory": "courses"}
EDUCATION = {
    "grades": ("http://127.0.0.1:18102", "grade-service", "/v1/grades"),
    "courses": ("http://127.0.0.1:18103", "course-service", "/v1/courses"),
}
HEALTHY = {"mode": "healthy", "delay_ms": 0}


def targets(services):
    return tuple(name for service in services for name in (service, PEERS[service]))


def payload(name, fault):
    if name not in EDUCATION:
        return fault
    mode = fault["mode"]
    return {"enabled": mode != "healthy", "delay_ms": fault["delay_ms"],
            "route": EDUCATION[name][2] if mode != "healthy" else None,
            "error_rate": fault.get("error_rate", 0.0 if mode == "latency" else 1.0), "status_code": 503}


async def read_education(client, name):
    origin, service, route = EDUCATION[name]
    identity, response = await asyncio.gather(
        client.get(origin + "/_demo/health"), client.get(origin + "/_demo/fault"))
    if identity.raise_for_status().json() != {"service": service}:
        raise ValueError("Unexpected Education service")
    state = response.raise_for_status().json()
    if not isinstance(state, dict) or type(state.get("enabled")) is not bool:
        raise ValueError("Invalid Education fault state")
    if not state["enabled"]:
        return dict(HEALTHY, service=service)
    delay = state.get("delay_ms")
    if state.get("route") != route or state.get("status_code") != 503 or type(delay) is not int:
        raise ValueError("Unexpected Education fault scope")
    if state.get("error_rate") == 1 and delay == 0:
        return dict(service=service, mode="error", delay_ms=0)
    if state.get("error_rate") == 0 and 0 < delay <= 10000:
        return dict(service=service, mode="latency", delay_ms=delay)
    rate = state.get("error_rate")
    if name == "grades" and type(rate) in (float, int) and 0 < rate <= 1 and 0 < delay <= 1200:
        return dict(service=service, mode="error", delay_ms=delay, error_rate=rate)
    raise ValueError("Unrecognized Education fault")


def matches(state, fault):
    return state["ok"] and all(state.get(k) == v for k, v in fault.items())


async def change(client, settings, names, fault, *, journal=None, action_id=""):
    """Preflight every identity before injection. Never undo successful recovery."""
    from .app import observe

    async def read():
        states = await asyncio.gather(*(observe(client, settings, n, journal=journal,
                                                 action_id=action_id) for n in names))
        return dict(zip(names, states))

    async def write(n, desired):
        data = payload(n, desired)
        url = settings.endpoint(n)
        command = "POST " + url + " " + json.dumps(data, sort_keys=True)
        if journal:
            journal.add(action_id, command, "running", "Sending fixed scenario payload.")
        try:
            (await client.post(url, json=data)).raise_for_status()
        except httpx.HTTPError as exc:
            if journal:
                journal.add(action_id, command, "unconfirmed", type(exc).__name__)
            return False
        if journal:
            journal.add(action_id, command, "acknowledged", "Checking observed state.")
        return True

    before = await read()
    ready = [n for n in names if before[n]["ok"]]
    recovering = fault == HEALTHY
    if not recovering and len(ready) != len(names):
        return {"verified": False, "results": {}, "services": before,
                "message": "A target is unavailable. No changes sent."}
    ack = dict(zip(ready, await asyncio.gather(*(write(n, fault) for n in ready))))
    after = await read()
    results = {}
    for n in names:
        ok = ack.get(n, False) and matches(after[n], fault)
        results[n] = {"acknowledged": ok, "error": None if ok else "Change not verified."}
    verified = all(item["acknowledged"] for item in results.values())
    message = "Verified all selected targets." if verified else "Partial recovery. Check each service."
    if not verified and not recovering:
        # A dropped response may hide a successful mutation. Only revert an
        # observed match, never an unrelated value or an unreachable target.
        previous = {n: {k: before[n][k] for k in ("mode", "delay_ms", "error_rate") if k in before[n]}
                    for n in ready}
        changed = [n for n in ready if matches(after[n], fault) and previous[n] != fault]
        await asyncio.gather(*(write(n, previous[n]) for n in changed))
        after = await read()
        for n in ready:
            results[n] = {"acknowledged": False, "error": (
                "Previous mode verified." if matches(after[n], previous[n]) else "Check current mode.")}
        restored = all(matches(after[n], previous[n]) for n in ready)
        message = ("Change failed. Previous modes verified." if restored else
                   "Change incomplete. Verify the selected targets and reset fault modes.")
    if journal:
        journal.add(action_id, "", "verified" if verified else "unconfirmed", message)
    return {"verified": verified, "results": results, "services": after, "message": message}


async def require_healthy(client, settings, names):
    from .app import observe

    states = await asyncio.gather(*(observe(client, settings, name) for name in names))
    if not all(matches(state, HEALTHY) for state in states):
        raise ValueError("Both workspaces must start healthy. Check the fault modes.")


async def set_delay(client, settings, names, delay, *, error_pct=0):
    fault = {"mode": "latency", "delay_ms": delay} if delay else HEALTHY
    if error_pct:
        if names != ("grades",) or not 0 < delay <= 1200 or not 0 < error_pct <= 100:
            raise ValueError("Combined faults require the Payment v2 Grades target")
        fault = {"mode": "error", "delay_ms": delay, "error_rate": error_pct / 100}
    result = await change(client, settings, names, fault)
    from .drills import script_event
    if not result["verified"]:
        script_event("unconfirmed")
        raise ValueError(result["message"])
    script_event("effect" if delay else "cleared",
                 observed={name: state["observed_at"] for name, state in result["services"].items()})
    errors = f" and {error_pct}% HTTP 503" if error_pct else ""
    print(f"Verified {', '.join(names)} delay {delay} ms{errors}", flush=True)
