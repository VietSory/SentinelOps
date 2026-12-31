"""Local workspace launcher. One isolated SentinelOps app per loopback listener."""
from __future__ import annotations

import argparse
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
from tempfile import NamedTemporaryFile

from fastapi import Depends, FastAPI
from starlette.responses import JSONResponse

from sentinelops.admin.migration import prepare_pair, slo_path, verify_pair
from sentinelops.api import create_app
from sentinelops.api_http import ApiError
from sentinelops.api_settings import Settings
from sentinelops.workspace_directory import WorkspaceConflict, WorkspaceDirectory

EDUCATION_PROXY_PREFIX = "/v1/workspaces/education"
ECOMMERCE_ADMIN_MARKER = "ecommerce-admin.initialized"
_UNSAFE_PROXY_RAW = re.compile(rb"(?:%2e|%2f|%5c|\\|[\x00-\x1f\x7f\s])", re.IGNORECASE)


def is_education_proxy_path(path: str, raw_path: bytes | None = None) -> bool:
    if path == EDUCATION_PROXY_PREFIX or path.startswith(EDUCATION_PROXY_PREFIX + "/"):
        return True
    if raw_path:
        raw_text = raw_path.decode("latin-1")
        prefix_bytes = EDUCATION_PROXY_PREFIX.encode("ascii")
        if raw_path == prefix_bytes or raw_text.startswith(EDUCATION_PROXY_PREFIX + "/"):
            return True
        if raw_text.startswith(EDUCATION_PROXY_PREFIX + "%"):
            return True
    return False


def strip_education_proxy_prefix(method: str, path: str, raw_path: bytes | None = None) -> tuple[str, bytes] | None:
    """Validate and strip /v1/workspaces/education from ASGI path and raw_path.

    Returns (stripped_path, stripped_raw_path) when allowed, else None.
    """
    prefix_slash = EDUCATION_PROXY_PREFIX + "/"
    if not path.startswith(prefix_slash):
        return None
    if re.search(r"[\x00-\x1f\x7f\s\\]|%2e|%2f|%5c", path, re.IGNORECASE):
        return None
    suffix = path[len(EDUCATION_PROXY_PREFIX):]
    if "//" in suffix or "/./" in suffix or suffix.endswith("/.") or ".." in suffix.split("/"):
        return None

    allowed = (
        (suffix == "/ui/auth-config" and method.upper() == "GET")
        or suffix.startswith("/v1/admin/")
        or suffix.startswith("/v1/operations/")
    )
    if not allowed:
        return None

    if raw_path is None:
        return suffix, suffix.encode("utf-8")
    prefix_bytes = prefix_slash.encode("ascii")
    if not raw_path.startswith(prefix_bytes) or _UNSAFE_PROXY_RAW.search(raw_path):
        return None
    raw_suffix = raw_path[len(EDUCATION_PROXY_PREFIX.encode("ascii")):]
    if b"//" in raw_suffix or b"/./" in raw_suffix or raw_suffix.endswith(b"/.") or b".." in raw_suffix.split(b"/"):
        return None
    return suffix, raw_suffix


@dataclass(frozen=True)
class Workspace:
    directory: WorkspaceDirectory
    id: str
    kind: str
    active: tuple[str, ...]
    origins: dict[str, str] | None = None

    def describe(self, item):
        if self.origins:
            return {**item, "origin": self.origins[item["id"]]}
        return item

    def public_config(self):
        # Never link to a previously registered port that is no longer served.
        catalog = {item["id"]: item for item in self.directory.list()}
        # Hosted workspaces own independent catalogs. Peer links use stable
        # deployment names and never query another workspace's database.
        if self.origins:
            for key in self.active:
                catalog.setdefault(key, dict(id=key, kind=key, name=key.capitalize(), port=443, revision=1))
        return {"workspace": self.describe(catalog[self.id]),
                "workspaces": [self.describe(catalog[key]) for key in self.active]}

    def install(self, app, authorize_admin, authorize_operator):
        @app.get("/v1/operations/workspace")
        def operations_workspace(actor=Depends(authorize_operator)):
            return self.describe(self.directory.get(self.id))

        @app.get("/v1/admin/workspace")
        def current(actor=Depends(authorize_admin)):
            return self.describe(self.directory.get(self.id))

        @app.put("/v1/admin/workspace")
        def rename(body: dict, actor=Depends(authorize_admin)):
            if set(body) != {"name", "revision"}:
                raise ApiError(422, "invalid_workspace", "Supply name and revision")
            try:
                return self.describe(self.directory.rename(self.id, body["name"], body["revision"], actor=actor))
            except ValueError:
                raise ApiError(422, "invalid_workspace", "Invalid workspace name or revision") from None
            except WorkspaceConflict:
                raise ApiError(409, "workspace_conflict", "Name in use or stale revision") from None
            except (sqlite3.Error, OSError):
                raise ApiError(503, "workspace_unavailable", "Workspace directory unavailable") from None


def _settings(profile, root, dist, env):
    key = profile["id"]
    prefix = "SENTINELOPS_" + key.upper().replace("-", "_") + "_"
    common = dict(admin_enabled=True, admin_ui_dist=str(dist),
                  admin_token=env.get(prefix + "ADMIN_TOKEN"), operator_token=env.get(prefix + "OPERATOR_TOKEN"))
    if not common["admin_token"] or not common["operator_token"]:
        raise ValueError(f"Missing {prefix}ADMIN_TOKEN or {prefix}OPERATOR_TOKEN")
    folder = root / key
    if folder.is_symlink():
        raise ValueError("Workspace folders cannot be symlinks")
    if profile["kind"] == "ecommerce":
        # The original commerce adapters must never be inherited by an external workspace.
        prom_port = profile.get("prometheus_port", 9092)
        jaeger_port = profile.get("jaeger_port", 16688)
        return Settings(**common, admin_endpoints_enabled=True,
                        admin_database_path=str(folder / "admin.db"),
                        admin_prometheus_url=f"http://127.0.0.1:{prom_port}",
                        admin_jaeger_url=f"http://127.0.0.1:{jaeger_port}",
                        external_ml_bundle=env.get(prefix + "EXTERNAL_ML_BUNDLE"),
                        external_lane_b_root=env.get(prefix + "EXTERNAL_LANE_B_ROOT"),
                        control_database_url=env.get("CONTROL_DATABASE_URL"),
                        api_token=env.get("SENTINELOPS_API_TOKEN"),
                        action_database_url=env.get("SENTINELOPS_ACTION_READ_DATABASE_URL"),
                        runbook_proposal_store=env.get("SENTINELOPS_RUNBOOK_PROPOSAL_STORE"),
                        incident_artifact_store=env.get("SENTINELOPS_INCIDENT_ARTIFACT_STORE"),
                        health_artifact_store=env.get("SENTINELOPS_HEALTH_ARTIFACT_STORE"))
    return Settings(**common, admin_endpoints_enabled=True,
                    admin_database_path=str(folder / "admin.db"),
                    admin_prometheus_url=f"http://127.0.0.1:{profile['prometheus_port']}",
                    admin_jaeger_url=f"http://127.0.0.1:{profile['jaeger_port']}",
                    external_ml_bundle=env.get(prefix + "EXTERNAL_ML_BUNDLE"),
                    external_lane_b_root=env.get(prefix + "EXTERNAL_LANE_B_ROOT"))


def _check_store(path: Path) -> None:
    # SQLite also opens sidecars. Reject dangling links before SQLite can create a target.
    for suffix in ("", "-wal", "-shm", "-journal"):
        file = path.with_name(path.name + suffix)
        if file.is_symlink() or (file.exists() and (not file.is_file() or file.stat().st_nlink != 1)):
            raise ValueError("Workspace stores cannot be linked or shared")


def _write_marker(path: Path) -> None:
    _check_store(path)
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, prefix=".marker-", delete=False, encoding="utf-8") as tmp:
        tmp_path = Path(tmp.name)
        json.dump({"version": 1, "workspace": "ecommerce"}, tmp)
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        tmp_path.chmod(0o600)
        try:
            os.link(tmp_path, path)
        except FileExistsError:
            pass
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        tmp_path.unlink(missing_ok=True)


def prepare_workspaces(profiles, root: Path, dist: Path, env):
    """Validate the whole catalog before opening stores. No global credential fallback."""
    if not isinstance(profiles, list) or not profiles:
        raise ValueError("Expected workspace profiles")
    ports, tokens, configs = set(), set(), {}
    public = []
    for item in profiles:
        fields = {"id", "name", "kind", "port"}
        if not isinstance(item, dict) or not fields <= item.keys():
            raise ValueError("Invalid workspace profile")
        key = item["id"]
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", key) or key in configs:
            raise ValueError("Invalid or duplicate workspace ID")
        kind = item["kind"]
        if kind != (key if key in ("ecommerce", "education") else "external"):
            raise ValueError("Reserved workspace kind")
        if kind == "ecommerce":
            optional = {"prometheus_port", "jaeger_port"}
            if not (fields <= item.keys() <= fields | optional):
                raise ValueError("Invalid workspace settings")
            port_fields = {"port"} | (item.keys() & optional)
        else:
            extra = {"prometheus_port", "jaeger_port"}
            if item.keys() != fields | extra:
                raise ValueError("Invalid workspace settings")
            port_fields = {"port"} | extra
        for field in port_fields:
            port = item[field]
            if type(port) is not int or not 1 <= port <= 65535 or port in ports:
                raise ValueError("Every listener and telemetry source needs a distinct port")
            ports.add(port)
        settings = _settings(item, root, dist, env)
        for token in (settings.admin_token, settings.operator_token, settings.api_token):
            if token is not None:
                if token in tokens:
                    raise ValueError("Credentials must be distinct across workspaces")
                tokens.add(token)
        configs[key] = settings
        public.append({field: item[field] for field in fields})

    catalog = root / "directory.db"
    _check_store(catalog)
    ecommerce_marker = root / ECOMMERCE_ADMIN_MARKER
    if "ecommerce" in configs:
        _check_store(ecommerce_marker)
    stores = {key: Path(settings.admin_database_path) for key, settings in configs.items()
              if settings.admin_database_path}
    for path in stores.values():
        _check_store(path)
        _check_store(slo_path(path))
        _check_store(path.with_name(path.name + ".pair.json"))

    directory = WorkspaceDirectory(catalog, public)
    pairs = set()
    for key, path in stores.items():
        partial = slo_path(path).exists() or path.with_name(path.name + ".pair.json").exists()
        if not path.exists():
            if key == "ecommerce":
                if ecommerce_marker.exists() or partial:
                    raise ValueError("Workspace store missing for ecommerce. Restore its original database pair.")
            elif key not in directory.created_ids:
                raise ValueError(f"Workspace store missing for {key}. Restore its original database pair.")
        pair = verify_pair(path) if path.exists() else prepare_pair(path)
        if key == "ecommerce":
            _write_marker(ecommerce_marker)
        if pair in pairs:
            raise ValueError("Workspace database pairs must be distinct")
        pairs.add(pair)
    ids = tuple(configs)
    return {item["port"]: (Workspace(directory, item["id"], item["kind"], ids), configs[item["id"]])
            for item in public}


class WorkspaceServer:
    """Dispatch by the bound socket, never by a client-controlled workspace header."""
    def __init__(self, bindings):
        self.apps = {port: create_app(settings, workspace=workspace)
                     for port, (workspace, settings) in bindings.items()}
        self.kinds = {port: workspace.kind for port, (workspace, _) in bindings.items()}
        self.education_port = next((port for port, (workspace, _) in bindings.items()
                                    if workspace.kind == "education"), None)

        @asynccontextmanager
        async def lifespan(_):
            async with AsyncExitStack() as stack:
                for app in self.apps.values():
                    await stack.enter_async_context(app.router.lifespan_context(app))
                yield

        self.lifecycle = FastAPI(lifespan=lifespan)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.lifecycle(scope, receive, send)
        if scope["type"] != "http":
            return await send({"type": "websocket.close"})
        port = scope["server"][1]
        hosts = [v for k, v in scope["headers"] if k == b"host"]
        if port not in self.apps or hosts != [f"127.0.0.1:{port}".encode()]:
            return await JSONResponse({"code": "wrong_origin"}, 421)(scope, receive, send)
        path = scope.get("path", "")
        raw_path = scope.get("raw_path")
        if is_education_proxy_path(path, raw_path):
            if self.kinds[port] != "ecommerce" or self.education_port is None:
                return await JSONResponse({"code": "not_found"}, 404)(scope, receive, send)
            stripped = strip_education_proxy_prefix(scope.get("method", ""), path, raw_path)
            if stripped is None:
                return await JSONResponse({"code": "not_found"}, 404)(scope, receive, send)
            new_path, new_raw_path = stripped
            next_scope = {**scope, "path": new_path, "raw_path": new_raw_path}
            return await self.apps[self.education_port](next_scope, receive, send)
        if self.kinds[port] != "ecommerce" and not path.startswith(
            ("/ui", "/health", "/v1/admin/", "/v1/operations/")
        ):
            return await JSONResponse({"code": "not_found"}, 404)(scope, receive, send)
        return await self.apps[port](scope, receive, send)


def main():
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--dist", type=Path, default=Path("web/dist"))
    args = parser.parse_args()
    if not (args.dist / "index.html").is_file():
        parser.error("Build the React UI with VITE_BASE_PATH=/ui/ first")
    profiles = json.loads(args.config.read_text(encoding="utf-8"))
    bindings = prepare_workspaces(profiles, args.data.resolve(), args.dist.resolve(), os.environ)
    with ExitStack() as stack:
        sockets = []
        for port in bindings:
            listener = stack.enter_context(socket.socket())
            listener.bind(("127.0.0.1", port))
            sockets.append(listener)
        config = uvicorn.Config(WorkspaceServer(bindings), proxy_headers=False, access_log=False, ws="none")
        uvicorn.Server(config).run(sockets=sockets)


if __name__ == "__main__":
    main()
