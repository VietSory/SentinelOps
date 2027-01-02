"""Run with python -m scripts.demo_console. Never creates a port-forward."""

from __future__ import annotations

import asyncio
from collections import deque
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, ValidationError

from services.common.faults import FaultMode, FaultRequest

from . import drills, paired


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SERVICE_NAMES = {"payment": "payment-service", "inventory": "inventory-service"}


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    payment_url: str = "http://127.0.0.1:18081"
    inventory_url: str = "http://127.0.0.1:18082"
    port: int = 8765
    deploy_script: str = ""
    oom_script: str = ""
    gradual_script: str = ""
    grade_script: str = ""
    reset_script: str = ""
    oom_enabled: bool = False
    pair_education: bool = False
    drills_dir: str = ""

    def __post_init__(self):
        if not 1 <= self.port <= 65535:
            raise ValueError("DEMO_CONSOLE_PORT must be between 1 and 65535.")
        for service in SERVICE_NAMES:
            value = getattr(self, service + "_url")
            if self.pair_education and value.rstrip("/") != getattr(Settings, service + "_url"):
                raise ValueError("Paired scenarios require the default Payment and Inventory loopback ports.")
            parsed = urlsplit(value)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username or parsed.password or parsed.query or parsed.fragment
                    or parsed.path not in {"", "/"}):
                raise ValueError(f"DEMO_CONSOLE_{service.upper()}_URL must be an HTTP(S) origin without credentials, a path or a query.")
            try:
                parsed.port
            except ValueError as exc:
                raise ValueError(f"Invalid port for {service}.") from exc

    @classmethod
    def from_env(cls):
        return cls(
            drills_dir=os.getenv("DEMO_CONSOLE_DRILLS_DIR", ""),
            pair_education=os.getenv("DEMO_CONSOLE_PAIR_EDUCATION", "false").lower() == "true",
            enabled=os.getenv("DEMO_CONSOLE_ENABLE_FAULTS", "false").lower() == "true",
            payment_url=os.getenv("DEMO_CONSOLE_PAYMENT_URL", "http://127.0.0.1:18081"),
            inventory_url=os.getenv("DEMO_CONSOLE_INVENTORY_URL", "http://127.0.0.1:18082"),
            port=int(os.getenv("DEMO_CONSOLE_PORT", "8765")),
            deploy_script=os.getenv("DEMO_CONSOLE_DEPLOY_SCRIPT", ""),
            oom_script=os.getenv("DEMO_CONSOLE_OOM_SCRIPT", ""),
            gradual_script=os.getenv("DEMO_CONSOLE_GRADUAL_SCRIPT", ""),
            grade_script=os.getenv("DEMO_CONSOLE_GRADE_SCRIPT", ""),
            reset_script=os.getenv("DEMO_CONSOLE_RESET_SCRIPT", ""),
            oom_enabled=os.getenv("DEMO_CONSOLE_ENABLE_OOM", "false").lower() == "true",
        )

    def endpoint(self, service: str) -> str:
        if self.pair_education and service in paired.EDUCATION:
            return paired.EDUCATION[service][0] + "/_demo/fault"
        return getattr(self, service + "_url").rstrip("/") + "/internal/faults"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@dataclass(frozen=True)
class Action:
    id: str
    title: str
    description: str
    services: tuple[str, ...]
    mode: FaultMode | None = None
    delay_ms: int = 0
    scope: str | None = None

    def payload(self):
        return FaultRequest(mode=self.mode, delay_ms=self.delay_ms).model_dump()

    def public(self):
        return {"id": self.id, "title": self.title, "description": self.description,
                "services": self.services, "scope": self.scope,
                "fault": self.payload() if self.mode else None}


ACTIONS = (
    Action("payment-latency-950", "Payment · 950 ms delay", "Add 950 ms to each payment request.", ("payment",), "latency", 950),
    Action("payment-latency-2000", "Payment · 2,000 ms delay", "Add 2 seconds to each payment request.", ("payment",), "latency", 2000),
    Action("payment-error", "Payment · HTTP 503", "Make the Payment API return HTTP 503.", ("payment",), "error"),
    Action("inventory-latency-950", "Inventory · 950 ms delay", "Add 950 ms to each inventory request.", ("inventory",), "latency", 950),
    Action("inventory-error", "Inventory · HTTP 503", "Make the Inventory API return HTTP 503.", ("inventory",), "error"),
    Action("both-error", "Both services · HTTP 503", "Make Payment and Inventory return HTTP 503. Each service reports its result separately.", ("payment", "inventory"), "error"),
    Action("recover", "Reset fault modes", "Set all targeted fault modes to healthy with zero delay. Verify the deployed image and service health separately.", ("payment", "inventory"), "healthy"),
    Action("deploy-bad-image", "Deploy regression image", "Start the configured B7 or B9 script. Check rollout and recovery evidence separately from the fault mode.", ("payment",)),
    Action("payment-gradual-fault", "Payment · latency creeps up (20 min)", "Raise Payment latency every 30 s up to 1,200 ms over 20 minutes through the fault endpoint, then reset. Shows the early warning on the evaluated gradual shape.", ("payment",)),
    Action("deploy-gradual-image", "Payment v2 · latency + HTTP 503", "After 1 minute, delay rises to +1,200 ms over 10 minutes. Delayed HTTP 503 responses rise from 0% at 7 min 40 s to 100% at 11 min. Roll back or use Reset demo to restore Payment.", ("payment",)),
    Action("reset-demo", "Reset demo", "Start the configured script that restores the known-good Payment image, resets fault modes and waits until services are healthy.", ()),
    Action("oom", "Pod memory · OOM", "Run the configured bounded OOM scenario on the isolated demo workload. Recovery still requires approval in the incident workspace.", ()),
)


GRADE_IMAGE = Action("deploy-grade-image", "Grades v2 · latency + HTTP 503",
    "Grades adds up to 1,200 ms from minute 1 to 11. Delayed HTTP 503 responses rise from 0% at 7 min 40 s to 100% at 11 min. "
    "Education stays faulty until Reset demo runs. Ecommerce is unaffected. All Education services restart briefly.",
    ("grades",), scope="education")


def action_catalog(pair_education):
    """Bind each public action to its exact targets before status or dispatch."""
    if not pair_education:
        return ACTIONS

    # Preserve the existing paired IDs and confirmation header for old clients.
    presets = {
        (frozenset(paired.targets(a.services)), a.mode, a.delay_ms): a.id for a in ACTIONS if a.mode
    }
    actions = []
    for shop in ((), ("payment",), ("inventory",), tuple(SERVICE_NAMES)):
        for school in ((), ("grades",), ("courses",), tuple(paired.EDUCATION)):
            if not shop and not school:
                continue
            targets = shop + school
            labels = " + ".join(name.title() for name in targets)
            scope = "+".join(targets)
            effects = [
                ("error", 0, "HTTP 503", "Return HTTP 503 on each request."),
                ("healthy", 0, "Reset HTTP faults", "Clear delays and errors. Images stay unchanged."),
            ]
            if len(shop) <= 1 and len(school) <= 1:
                effects.append(("latency", 950, "+950 ms", "Add 950 ms per request."))
                if not {"inventory", "courses"}.intersection(targets):
                    effects.append(("latency", 2000, "+2,000 ms", "Add 2,000 ms per request."))
            for mode, delay, effect, description in effects:
                preset = presets.get((frozenset(targets), mode, delay))
                suffix = f"{mode}-{delay}" if delay else mode
                identifier = preset or "-".join(("selected", *targets, suffix))
                actions.append(Action(identifier, f"{labels} · {effect}", description, targets,
                                      mode, delay, "both" if preset else scope))

    scripts = {
        "deploy-bad-image": ("Payment regression · 950 ms",
                             "Deploy the Payment image that adds 950 ms after 130 seconds. Ecommerce stays faulty until the rollback is approved or Reset demo runs. Education is unaffected."),
        "payment-gradual-fault": ("Payment + Grades · gradual latency",
                                  "Increase delays on both services up to 1,200 ms over 20 minutes, then reset."),
        "deploy-gradual-image": ("Payment v2 · latency + HTTP 503",
                                 "Payment adds up to 1,200 ms from minute 1 to 11. Delayed HTTP 503 responses rise from 0% at 7 min 40 s to 100% at 11 min. Ecommerce stays faulty until the rollback is approved or Reset demo runs. Education is unaffected."),
        "reset-demo": ("Reset demo · both workspaces",
                       "Restore the Payment and Grades images and clear HTTP faults on all four services."),
    }
    for action in ACTIONS:
        if action.id == "oom":
            actions.append(replace(action, scope="isolated"))
        elif action.mode is None:
            title, description = scripts[action.id]
            if action.id in ("deploy-bad-image", "deploy-gradual-image"):
                scope, services = "ecommerce", action.services
            else:
                scope, services = "both", paired.targets(
                    SERVICE_NAMES if action.id == "reset-demo" else action.services)
            actions.append(replace(action, scope=scope, services=services,
                                   title=title, description=description))
            if action.id == "deploy-gradual-image":
                actions.append(GRADE_IMAGE)
    return tuple(actions)


class Snapshot(BaseModel):
    service: str
    mode: FaultMode
    delay_ms: int = Field(strict=True, ge=0, le=10_000)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def safe_output(value: str, *, limit: int = 8192) -> str:
    """A terminal preview must not turn script output into a credential export."""
    value = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", value)
    value = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value)
    value = "".join(c for c in value if c in "\n\t" or ord(c) >= 32 and ord(c) != 127)
    # Also remove credentials inherited by reviewed scripts even if a script
    # prints a value without its field name. Never return environment metadata.
    for key, secret in os.environ.items():
        if secret and len(secret) >= 6 and re.search(r"TOKEN|SECRET|PASSWORD|CREDENTIAL|DATABASE_URL|DSN|(?:API|ACCESS|PRIVATE)_?KEY", key, re.I):
            value = value.replace(secret, "[redacted]")
    value = re.sub(r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|$)",
                   "[redacted private key]", value, flags=re.S)
    key_name = r"[-\w]*(?:token|password|secret|credential|dsn|api[-_]?key|access[-_]?key|private[-_]?key)[-\w]*"
    # Decode one JSON value at a time, rather than using a regex to guess where
    # nested arrays/objects or escaped quoted strings end. Script output can
    # contain JSON amid other log lines, so a whole-log JSON parse is insufficient.
    decoder = json.JSONDecoder()
    spans = []
    covered = 0
    for match in re.finditer(r'"(?:authorization|' + key_name + r')"\s*:\s*', value, re.I):
        if match.start() < covered:
            continue
        try:
            _decoded, end = decoder.raw_decode(value, match.end())
        except ValueError:
            continue
        spans.append((match.end(), end))
        covered = end
    for start, end in reversed(spans):
        value = value[:start] + '"[redacted]"' + value[end:]
    sensitive = re.compile(
        r"authorization|(?:^|[\s\"'])" + key_name + r"[\"']?\s*(?:[:=]|\s+\S)|"
        r"(?:postgres(?:ql)?|mysql)://|https?://[^\s/]+@|[?&](?:x-amz-|signature=)|"
        r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", re.I)
    empty_value = re.compile(r"(?:authorization|" + key_name + r")[\"']?\s*[:=]\s*(?:Bearer|Basic)?\s*$", re.I)
    lines = []
    continuation = False
    for line in value.splitlines(keepends=True):
        if sensitive.search(line):
            lines.append("[redacted sensitive log line]\n")
            # JSON formatting and HTTP header continuation may put the value
            # on the following line. Do not leave that orphan value visible.
            continuation = bool(empty_value.search(line.rstrip()))
        elif continuation:
            lines.append("[redacted sensitive log continuation]\n")
            continuation = not bool(line.strip())
        else:
            lines.append(line)
    value = "".join(lines)
    encoded = value.encode("utf-8")
    if len(encoded) > limit:
        value = encoded[-limit:].decode("utf-8", errors="ignore")
        value = value.split("\n", 1)[1] if "\n" in value else "[log line exceeds preview bound]"
    return value


class ExecutionJournal:
    """Bounded command/result history; periodic status reads do not append commands."""

    def __init__(self):
        self.entries = deque(maxlen=200)
        self.sequence = 0
        self.lock = threading.Lock()

    def add(self, action_id: str, command: str, state: str, detail: str = ""):
        with self.lock:
            self.sequence += 1
            self.entries.append({"sequence": self.sequence, "at": now(), "action_id": action_id,
                                 "command": safe_output(command, limit=2048), "state": state,
                                 "detail": safe_output(detail, limit=2048)})

    def snapshot(self):
        with self.lock:
            return [dict(entry) for entry in self.entries]


class DeploymentRunner:
    """One inherited-environment Bash process; logs cannot fill a pipe or memory."""

    def __init__(self, script: str, *, environment_key="DEMO_CONSOLE_DEPLOY_SCRIPT", argv=None):
        self.drill = None
        self.script = script
        self.environment_key = environment_key
        self.argv = list(argv) if argv else None
        self.process: subprocess.Popen | None = None
        self.output = None
        self.journal: ExecutionJournal | None = None
        self.action_id = "deploy-bad-image"
        self.exit_recorded = False

    @property
    def command(self):
        return shlex.join(self.argv or ["bash", self.script])

    def configuration_error(self):
        if self.argv:
            return None
        if not self.script:
            return f"Scenario script is not configured. {self.environment_key} requires an absolute path to a reviewed script."
        path = Path(self.script)
        if not path.is_absolute() or not path.is_file() or not os.access(path, os.R_OK):
            return f"{self.environment_key} must point to an existing, readable file using an absolute path."
        return None

    def snapshot(self):
        code = self.process.poll() if self.process else None
        state = "idle" if self.process is None else "running" if code is None else "exited"
        tail = ""
        if self.output:
            size = os.fstat(self.output.fileno()).st_size
            # pread does not move the shared child file offset while reading its log.
            offset = max(0, size - 16384)
            tail = os.pread(self.output.fileno(), 16384, offset).decode("utf-8", errors="replace")
            # A truncated leading line might contain a token whose field name
            # was outside the read window. Do not publish that partial line.
            if offset:
                tail = tail.split("\n", 1)[1] if "\n" in tail else "[log line exceeds preview bound]"
            tail = safe_output(tail)
        if code is not None and not self.exit_recorded:
            self.exit_recorded = True
            if self.journal:
                self.journal.add(self.action_id, self.command, "exited", f"Process exit code {code}. Service recovery is unconfirmed.")
        error = self.configuration_error()
        return {"configured": error is None, "configuration_error": error,
                "state": state, "returncode": code, "log_tail": tail}

    def start(self):
        error = self.configuration_error()
        if error:
            if self.journal:
                self.journal.add(self.action_id, "", "blocked", error)
            raise HTTPException(503, error)
        if self.process and self.process.poll() is None:
            raise HTTPException(409, "The deployment script is already running.")
        if self.output:
            self.output.close()
        self.output = tempfile.TemporaryFile()
        self.exit_recorded = False
        try:
            if self.journal:
                self.journal.add(self.action_id, self.command, "starting", "Starting the configured scenario script.")
            env = os.environ.copy()
            env.pop("DEMO_CONSOLE_ACTIVE_DRILL", None)
            if self.drill:
                env["DEMO_CONSOLE_ACTIVE_DRILL"] = str(self.drill)
            self.process = subprocess.Popen(
                self.argv or ["bash", self.script], cwd=ROOT, env=env,
                stdin=subprocess.DEVNULL, stdout=self.output, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            self.output.close()
            self.output = None
            self.process = None
            if self.journal:
                self.journal.add(self.action_id, self.command, "failed", "Could not start Bash. No scenario process was created.")
            raise HTTPException(503, "Could not start the deployment script. Check Bash, the script path and read permissions.") from exc
        if self.journal:
            self.journal.add(self.action_id, self.command, "running", "Process started. Fault injection and recovery remain unconfirmed.")


async def observe(client: httpx.AsyncClient, settings: Settings, service: str, *, journal=None, action_id=""):
    endpoint = settings.endpoint(service)
    command = "GET " + endpoint
    if journal:
        journal.add(action_id, command, "running", "Reading the actual fault mode.")
    try:
        if service in paired.EDUCATION:
            state = await paired.read_education(client, service)
            if journal:
                journal.add(action_id, command, "succeeded", json.dumps(state, sort_keys=True))
            return {"ok": True, **state, "observed_at": now(), "error": None}
        try:
            response = await client.get(endpoint)
        except httpx.TimeoutException:
            raise
        except httpx.RequestError as exc:
            # A port-forward can drop one connection while the next one works.
            # This read is idempotent, so retry once before reporting Unavailable.
            print(f"fault console: {service} read failed once ({type(exc).__name__}); retrying", file=sys.stderr)
            response = await client.get(endpoint)
        response.raise_for_status()
        snapshot = Snapshot.model_validate(response.json())
        if snapshot.service != SERVICE_NAMES[service]:
            raise ValueError("wrong service")
        if journal:
            journal.add(action_id, command, "succeeded", f"HTTP {response.status_code}: " + json.dumps(snapshot.model_dump(), sort_keys=True))
        return {"ok": True, **snapshot.model_dump(), "observed_at": now(), "error": None}
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        error = f"GET {endpoint}: HTTP {status}."
        if status == 404:
            error += " The fault endpoint may be disabled. Check ENABLE_FAULT_INJECTION=true, DEPLOYMENT_ENVIRONMENT=dev and ALLOW_DEV_FAULT_INJECTION=true on the service."
    except httpx.TimeoutException:
        error = f"GET {endpoint} timed out after {UPSTREAM_TIMEOUT_SECONDS:g} s. Check the port-forward and cluster latency."
    except httpx.RequestError as exc:
        print(f"fault console: {service} read failed ({type(exc).__name__})", file=sys.stderr)
        error = f"GET {endpoint} could not connect. Check the configured address and port-forward."
    except (ValidationError, ValueError):
        error = f"GET {endpoint}: Invalid fault status or unexpected service name."
    if journal:
        journal.add(action_id, command, "unavailable", error)
    return {"ok": False, "mode": None, "delay_ms": None, "observed_at": None,
            "error": error}


# kubectl port-forward to EKS adds 1-2 s spikes; 3 s produced false Unavailable states.
UPSTREAM_TIMEOUT_SECONDS = 10.0

SCRIPT_ACTIONS = {"deploy-bad-image": "deployment", "oom": "oom", "payment-gradual-fault": "gradual_fault",
                  "deploy-gradual-image": "gradual_image", "deploy-grade-image": "grade_image", "reset-demo": "reset"}


def script_runners(settings: Settings, *, runner=None, oom_runner=None):
    """One process runner per script-backed action (WP5 adds three)."""
    return {
        "deploy-bad-image": runner or DeploymentRunner(settings.deploy_script),
        "oom": oom_runner or DeploymentRunner(settings.oom_script, environment_key="DEMO_CONSOLE_OOM_SCRIPT"),
        "payment-gradual-fault": DeploymentRunner("", environment_key="DEMO_CONSOLE_PAYMENT_URL", argv=[
            sys.executable, "-m", "scripts.demo_console.gradual_fault", "--url", settings.payment_url,
            *(["--pair-education"] if settings.pair_education else [])]),
        "deploy-gradual-image": DeploymentRunner(settings.gradual_script, environment_key="DEMO_CONSOLE_GRADUAL_SCRIPT"),
        "deploy-grade-image": DeploymentRunner(settings.grade_script, environment_key="DEMO_CONSOLE_GRADE_SCRIPT"),
        "reset-demo": DeploymentRunner(settings.reset_script, environment_key="DEMO_CONSOLE_RESET_SCRIPT"),
    }


def create_app(settings: Settings | None = None, *, transport=None, runner=None, oom_runner=None):
    settings = settings or Settings.from_env()
    runners = script_runners(settings, runner=runner, oom_runner=oom_runner)
    runner, oom_runner = runners["deploy-bad-image"], runners["oom"]
    action_lock = asyncio.Lock()
    journal = ExecutionJournal()
    recorder = None
    if settings.pair_education and settings.drills_dir:
        from .drill_observer import watch
        recorder = drills.Recorder(settings.drills_dir)

    def evidence(action_id, operation, *args):
        # A failed disk write must never prevent a recovery attempt.
        try:
            return operation(*args)
        except (OSError, ValueError, KeyError, TypeError):
            journal.add(action_id, "", "unconfirmed", "Drill evidence unavailable. Verify manually.")
            return None
    for action_id, process_runner in runners.items():
        process_runner.journal = journal
        process_runner.action_id = action_id

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            timeout=UPSTREAM_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False, transport=transport,
        ) as client:
            app.state.upstream = client
            observer = asyncio.create_task(watch(recorder)) if recorder else None
            try:
                yield
            finally:
                if observer:
                    observer.cancel()
                    await asyncio.gather(observer, return_exceptions=True)

    app = FastAPI(title="SentinelOps Dev Fault Console", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        # Fixed Host + peer + Origin keep an unauthenticated local control off
        # remote clients, DNS rebinding and cross-origin browser form submissions.
        if not request.client or request.client.host != "127.0.0.1":
            response = JSONResponse({"detail": "The console accepts clients from 127.0.0.1 only."}, status_code=403)
        elif request.headers.get("host") != f"127.0.0.1:{settings.port}":
            response = JSONResponse({"detail": f"Open the console at {settings.origin}."}, status_code=400)
        elif request.method == "POST" and (
            request.headers.get("origin") != settings.origin
            or request.headers.get("x-console-action") != "apply"
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            response = JSONResponse({"detail": "Actions must come from the same origin as the console."}, status_code=403)
        else:
            response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        })
        return response

    @app.get("/")
    async def index():
        return FileResponse(HERE / "static" / "index.html")

    @app.get("/assets/{filename}")
    async def asset(filename: str):
        if filename not in {"app.js", "styles.css"}:
            raise HTTPException(404)
        return FileResponse(HERE / "static" / filename)

    service_names = paired.targets(SERVICE_NAMES) if settings.pair_education else tuple(SERVICE_NAMES)

    actions_by_id = {action.id: action for action in action_catalog(settings.pair_education)}

    async def observations(*, record_action=""):
        rows = await asyncio.gather(*(observe(app.state.upstream, settings, s,
            journal=journal if record_action else None, action_id=record_action) for s in service_names))
        return dict(zip(service_names, rows))

    @app.get("/api/status")
    async def status():
        services = await observations()
        snapshots = {action_id: process_runner.snapshot() for action_id, process_runner in runners.items()}
        deployment, oom = snapshots["deploy-bad-image"], snapshots["oom"]
        busy = action_lock.locked() or any(value["state"] == "running" for value in snapshots.values())
        actions = []
        for action in actions_by_id.values():
            reason = None
            names = action.services
            if not settings.enabled:
                reason = "Fault injection is disabled by configuration."
            elif busy:
                reason = "Another scenario is running."
            elif action.id == "oom" and not settings.oom_enabled:
                reason = "OOM is disabled. Configure the isolated workload and controller, then set DEMO_CONSOLE_ENABLE_OOM=true."
            elif action.id in SCRIPT_ACTIONS:
                reason = snapshots[action.id]["configuration_error"]
                if reason is None and action.id == "payment-gradual-fault" and not services["payment"]["ok"]:
                    reason = "The Payment fault endpoint is unavailable. Refresh and check the service connection."
                if settings.pair_education and not reason and action.id != "reset-demo" and any(
                        not services[n]["ok"] for n in names):
                    reason = "Every target service must be reachable."
            elif any(not services[service]["ok"] for service in names):
                # A partial reset remains useful when one service is unreachable.
                if action.mode != "healthy" or not any(services[service]["ok"] for service in names):
                    reason = "The target fault endpoint is unavailable. Refresh and check the service connection."
            actions.append({**action.public(), "available": reason is None, "unavailable_reason": reason})
        return {"enabled": settings.enabled, "pair_education": settings.pair_education, "actions": actions,
                "services": services, "deployment": deployment, "oom": oom,
                "scripts": {SCRIPT_ACTIONS[k]: v for k, v in snapshots.items()},
                "terminal": {"entries": journal.snapshot(), "logs": {
                    SCRIPT_ACTIONS[k]: v["log_tail"] for k, v in snapshots.items()}},
                "drill": evidence("", recorder.summary) if recorder else None,
                "busy": busy, "checked_at": now()}

    @app.post("/api/actions/{action_id}")
    async def execute(action_id: str, request: Request):
        if not settings.enabled:
            raise HTTPException(403, "Fault injection is off. Actions require DEMO_CONSOLE_ENABLE_FAULTS=true at startup.")
        action = actions_by_id.get(action_id)
        if action is None:
            raise HTTPException(404, "Fault scenario not found.")
        if request.headers.get("x-console-scope") != action.scope:
            raise HTTPException(409, "Reload the console to confirm the current workspace scope.")
        if action_lock.locked() or any(r.snapshot()["state"] == "running" for r in runners.values()):
            raise HTTPException(409, "An action is in progress. If the deployment script is running, wait for it to finish.")
        async with action_lock:
            if action_id in SCRIPT_ACTIONS:
                if action_id == "oom" and not settings.oom_enabled:
                    message = "OOM requires DEMO_CONSOLE_ENABLE_OOM=true and a configured scenario script."
                    journal.add(action_id, "", "blocked", message)
                    raise HTTPException(403, message)
                selected = runners[action_id]
                if recorder and action_id != "oom" and not selected.configuration_error():
                    selected.drill = evidence(action_id, recorder.begin, action_id, action.services)
                selected.start()
                key = SCRIPT_ACTIONS[action_id]
                return JSONResponse({"accepted": True, "message": "The script started. Fault injection and recovery are unconfirmed.",
                                     key: selected.snapshot()}, status_code=202)
            if settings.pair_education:
                recovering = action.mode == "healthy"
                drill_action = "recover" if recovering else action_id
                folder = evidence(action_id, recorder.begin, drill_action, action.services) if recorder else None
                result = await paired.change(app.state.upstream, settings, action.services,
                                             action.payload(), journal=journal, action_id=action.id)
                evidence(action_id, drills.record_change, folder, result, recovering)
                return JSONResponse(result, status_code=200 if result["verified"] else 502)
            results = {}
            for service in action.services:
                # Check service identity before sending any mutation to a configurable URL.
                before = await observe(app.state.upstream, settings, service, journal=journal, action_id=action_id)
                if not before["ok"]:
                    results[service] = {"acknowledged": False, "error": before["error"]}
                    continue
                try:
                    command = "POST " + settings.endpoint(service) + " " + json.dumps(action.payload(), sort_keys=True)
                    journal.add(action_id, command, "running", "Sending the fixed scenario payload.")
                    response = await app.state.upstream.post(settings.endpoint(service), json=action.payload())
                    response.raise_for_status()
                    journal.add(action_id, command, "acknowledged", f"HTTP {response.status_code}. Reading the fault mode again to verify.")
                    results[service] = {"acknowledged": True, "error": None}
                except httpx.HTTPStatusError as exc:
                    journal.add(action_id, command, "failed", f"HTTP {exc.response.status_code}. No current state is inferred from this response.")
                    results[service] = {"acknowledged": False, "error": f"POST {service}: HTTP {exc.response.status_code}. Refresh the current fault mode."}
                except httpx.RequestError:
                    journal.add(action_id, command, "unknown", "Response lost. The mutation may have applied; inspect the next GET before retrying.")
                    results[service] = {"acknowledged": False, "error": f"POST to {service} lost its connection. The action may have taken effect. Check the port-forward and current fault mode before retrying."}
            # POST acknowledgement is never used as a current-state observation.
            services = await observations(record_action=action_id)
            verified = all(results[s]["acknowledged"] and services[s]["ok"]
                           and all(services[s][key] == value for key, value in action.payload().items())
                           for s in action.services)
            journal.add(action_id, "", "verified" if verified else "unconfirmed",
                        "The observed fault mode matches the requested mode." if verified else
                        "The requested mode was not confirmed for every target. Inspect each service before retrying.")
            return JSONResponse({"verified": verified, "results": results, "services": services,
                                 "message": "The latest read confirms the requested fault mode." if verified else "The action may have applied only in part. Check each service before retrying."},
                                status_code=200 if verified else 502)

    return app


def main():
    import uvicorn

    settings = Settings.from_env()
    uvicorn.run(create_app(settings), host="127.0.0.1", port=settings.port,
                proxy_headers=False, workers=1)
