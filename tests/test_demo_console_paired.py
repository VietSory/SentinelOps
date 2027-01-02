"""Run paired Fault Console requests against in-memory services only."""
import asyncio
import json
import subprocess
from contextlib import contextmanager

from fastapi.testclient import TestClient
import httpx
import pytest

from scripts.admin_demo.otel import FaultController
from scripts.aws_demo.operator_tools import paired_image
from scripts.demo_console import gradual_fault, paired
from scripts.demo_console.app import Settings, create_app
from services.common.faults import FaultRequest, FaultState

SETTINGS = Settings(enabled=True, pair_education=True)
HEADERS = {"origin": SETTINGS.origin, "x-console-action": "apply", "x-console-scope": "both"}


class Targets:
    def __init__(self):
        self.academic = {n: FaultController() for n in paired.EDUCATION}
        self.shop = {n: FaultState() for n in paired.PEERS}
        self.writes = []
        self.wrong = None
        self.lose_response = False

    def __call__(self, request):
        key = {18081: "payment", 18082: "inventory", 18102: "grades", 18103: "courses"}[request.url.port]
        if request.url.path == "/_demo/health":
            assert request.method == "GET"
            name = "wrong" if key == self.wrong else paired.EDUCATION[key][1]
            return httpx.Response(200, json={"service": name})
        assert str(request.url) == SETTINGS.endpoint(key)
        if request.method == "POST":
            body = json.loads(request.content)
            self.writes.append((key, body))
            if key in self.shop:
                self.shop[key].update(FaultRequest(**body))
            else:
                self.academic[key].update(body)
                if self.lose_response:
                    self.lose_response = False
                    raise httpx.ReadTimeout("lost", request=request)
        if key in self.shop:
            return httpx.Response(200, json={"service": key + "-service", **self.shop[key].snapshot()})
        return httpx.Response(200, json=self.academic[key].snapshot())


@contextmanager
def console():
    targets = Targets()
    app = create_app(SETTINGS, transport=httpx.MockTransport(targets))
    with TestClient(app, base_url=SETTINGS.origin, client=("127.0.0.1", 50000), headers=HEADERS) as client:
        yield client, targets


@pytest.mark.parametrize("action,services,expected", [
    ("payment-latency-950", ["payment"], (None, 950)),
    ("payment-latency-2000", ["payment"], (None, 2000)),
    ("inventory-latency-950", ["inventory"], (None, 950)),
    ("payment-error", ["payment"], (503, 0)),
    ("inventory-error", ["inventory"], (503, 0)),
    ("both-error", ["payment", "inventory"], (503, 0)),
])
def test_pair_and_recover(action, services, expected):
    with console() as (client, targets):
        status = client.get("/api/status").json()
        assert status["pair_education"] and not targets.writes
        response = client.post("/api/actions/" + action)
        assert response.status_code == 200 and response.json()["verified"]
        assert {key for key, _ in targets.writes} == set(paired.targets(services))
        for name in services:
            peer = paired.PEERS[name]
            assert targets.academic[peer].maybe_inject(paired.EDUCATION[peer][2]) == expected
            assert targets.academic[peer].maybe_inject("/v1/courses/enroll") == (None, 0)
        assert client.post("/api/actions/recover").json()["verified"]
        assert all(not c.snapshot()["enabled"] for c in targets.academic.values())
        assert all(c.mode == "healthy" for c in targets.shop.values())


def test_paired_ports_must_match_reset_script():
    with pytest.raises(ValueError, match="loopback ports"):
        Settings(enabled=True, pair_education=True, payment_url="http://127.0.0.1:18082")


def test_stale_tab_or_wrong_identity_cannot_partially_apply():
    with console() as (client, targets):
        response = client.post("/api/actions/payment-error", headers={"x-console-scope": "old"})
        assert response.status_code == 409
        targets.wrong = "grades"
        assert client.post("/api/actions/both-error").status_code == 502
        assert not targets.writes
        assert client.post("/api/actions/recover").status_code == 502
        assert {k for k, _ in targets.writes} == {"payment", "inventory", "courses"}


def test_lost_ack_restores_previous_modes_and_reports_failure():
    with console() as (client, targets):
        assert client.post("/api/actions/payment-latency-950").status_code == 200
        targets.lose_response = True
        result = client.post("/api/actions/payment-error")
        assert result.status_code == 502 and not result.json()["verified"]
        assert all(not item["acknowledged"] for item in result.json()["results"].values())
        assert targets.shop["payment"].snapshot() == {"mode": "latency", "delay_ms": 950}
        assert targets.academic["grades"].maybe_inject("/v1/grades") == (None, 950)


def test_gradual_fault_pair_cleans_up():
    async def exercise():
        targets = Targets()
        async with httpx.AsyncClient(transport=httpx.MockTransport(targets)) as client:
            await gradual_fault.run_paired(client, SETTINGS, duration_s=90, max_ms=1200,
                                           sleep=lambda _: asyncio.sleep(0))
        for name in ("payment", "grades"):
            assert [body["delay_ms"] for key, body in targets.writes if key == name] == [60, 400, 800, 0]
    asyncio.run(exercise())


@pytest.mark.parametrize("mode,at,expected,rate", [
    ("gradual", 360, 600, 0), ("gradual", 540, 960, .4), ("gradual", 660, 1200, 1),
    ("abrupt", 130, 950, 0),
])
def test_image_mirror_waits_for_ready_and_clears_when_payment_returns(mode, at, expected, rate):
    async def exercise():
        targets = Targets()
        class Driver:
            returncode = None

            async def wait(self):
                await asyncio.sleep(1)

        ready = iter([False, True, True, False])
        clock = iter([0, 0, at])
        async with httpx.AsyncClient(transport=httpx.MockTransport(targets)) as client:
            await paired_image.follow(mode, lambda: next(ready), Driver(), client, SETTINGS,
                                      clock=lambda: next(clock), interval=.001)
        assert [(key, body["delay_ms"]) for key, body in targets.writes] == [
            ("grades", expected), ("grades", 0)]
        assert targets.writes[0][1]["error_rate"] == rate
        assert not targets.academic["grades"].snapshot()["enabled"]
    asyncio.run(exercise())


@pytest.mark.parametrize("final,cleared", [(True, False), ("unreadable", False), (False, True)])
def test_grades_stays_faulty_after_driver_exit_until_payment_returns(final, cleared, capsys):
    async def exercise():
        targets = Targets()

        class Driver:
            returncode = None

            async def wait(self):
                if targets.writes:
                    self.returncode = 1

        states = iter([True, final])

        def current():
            state = next(states)
            if state == "unreadable":
                raise subprocess.CalledProcessError(1, ["kubectl"])
            return state

        clock = iter([0, 660])
        async with httpx.AsyncClient(transport=httpx.MockTransport(targets)) as client:
            await paired_image.follow("gradual", current, Driver(), client, SETTINGS,
                                      clock=lambda: next(clock), interval=.001)
        assert [body["delay_ms"] for _, body in targets.writes] == ([1200, 0] if cleared else [1200])
        assert targets.academic["grades"].snapshot()["enabled"] is not cleared
        assert ("Use Reset demo" in capsys.readouterr().out) is not cleared
    asyncio.run(exercise())


def test_failed_change_restores_mixed_grades_state():
    async def exercise():
        targets = Targets()
        async with httpx.AsyncClient(transport=httpx.MockTransport(targets)) as client:
            await paired.set_delay(client, SETTINGS, ("grades",), 960, error_pct=40)
            previous = targets.academic["grades"].snapshot()
            targets.lose_response = True
            with pytest.raises(ValueError, match="Previous modes verified"):
                await paired.set_delay(client, SETTINGS, ("grades",), 1200, error_pct=100)
            assert targets.academic["grades"].snapshot() == previous

    asyncio.run(exercise())


def test_paired_receipt_tracks_verified_states_across_restarts(tmp_path):
    from dataclasses import replace
    from scripts.demo_console.drills import Recorder

    targets = Targets()
    settings = replace(SETTINGS, drills_dir=str(tmp_path))
    recorder = Recorder(tmp_path)
    for action in ("payment-error", "recover"):
        app = create_app(settings, transport=httpx.MockTransport(targets))
        with TestClient(app, base_url=settings.origin, client=("127.0.0.1", 50000), headers=HEADERS) as client:
            assert client.post("/api/actions/" + action).json()["verified"]
            assert client.get("/api/status").json()["drill"]["id"] == recorder.current().name
    folder = recorder.current()
    assert json.loads((folder / "truth.json").read_text())["targets"] == ["payment", "grades"]
    rows = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    assert [r["phase"] for r in rows] == ["requested", "effect", "cleared"]
    assert set(rows[1]["observed"]) == {"payment", "grades"}
    assert set(rows[2]["observed"]) == set(paired.targets(paired.PEERS))


@pytest.mark.parametrize("shop", [(), ("payment",), ("inventory",), ("payment", "inventory")])
@pytest.mark.parametrize("school", [(), ("grades",), ("courses",), ("grades", "courses")])
def test_selected_faults_and_reset_touch_only_explicit_targets(shop, school):
    selected = set(shop + school)
    with console() as (client, targets):
        actions = client.get("/api/status").json()["actions"]
        assert len({row["id"] for row in actions}) == len(actions)
        choices = [row for row in actions if row["fault"] and set(row["services"]) == selected]
        if not selected:
            assert not choices
            return
        effects = {(a["fault"]["mode"], a["fault"]["delay_ms"]) for a in choices}
        assert ("error", 0) in effects and ("healthy", 0) in effects
        assert (("latency", 950) in effects) == (len(shop) <= 1 and len(school) <= 1)
        assert (("latency", 2000) in effects) == selected.issubset({"payment", "grades"})
        for action in sorted(choices, key=lambda a: a["fault"]["mode"] == "healthy"):
            assert all(service.title() in action["title"] for service in selected)
            targets.writes.clear()
            path = "/api/actions/" + action["id"]
            mismatch = "payment" if action["scope"] == "both" else "both"
            assert client.post(path, headers={"x-console-scope": mismatch}).status_code == 409
            assert not targets.writes
            response = client.post(path, headers={"x-console-scope": action["scope"]})
            assert response.status_code == 200 and response.json()["verified"]
            assert sorted(name for name, _ in targets.writes) == sorted(selected)
            assert set(response.json()["services"]) == selected
            for name, body in targets.writes:
                assert body == paired.payload(name, action["fault"])


def test_unselected_service_is_not_a_prerequisite_or_a_reset_target():
    with console() as (client, targets):
        assert client.post("/api/actions/payment-error").json()["verified"]
        targets.wrong = "grades"
        rows = client.get("/api/status").json()["actions"]
        for row in rows:
            if row["services"] == ["payment"] and row["fault"]["mode"] == "healthy":
                assert row["available"]
                response = client.post("/api/actions/" + row["id"], headers={"x-console-scope": row["scope"]})
                assert response.json()["verified"]
        assert targets.shop["payment"].mode == "healthy"
        assert targets.academic["grades"].maybe_inject("/v1/grades") == (503, 0)


def test_selected_only_receipt_keeps_target_on_recovery(tmp_path):
    from dataclasses import replace
    from scripts.demo_console.drills import Recorder

    app = create_app(replace(SETTINGS, drills_dir=str(tmp_path)), transport=httpx.MockTransport(Targets()))
    with TestClient(app, base_url=SETTINGS.origin, client=("127.0.0.1", 50000), headers=HEADERS) as client:
        rows = client.get("/api/status").json()["actions"]
        for mode in ("error", "healthy"):
            action, = [a for a in rows if a["services"] == ["grades"] and a["fault"]["mode"] == mode]
            assert client.post("/api/actions/" + action["id"], headers={"x-console-scope": action["scope"]}).json()["verified"]
    folder = Recorder(tmp_path).current()
    assert json.loads((folder / "truth.json").read_text())["targets"] == ["grades"]
    events = [json.loads(line) for line in (folder / "events.jsonl").read_text().splitlines()]
    assert [e["phase"] for e in events] == ["requested", "effect", "cleared"]
    assert all(set(e["observed"]) == {"grades"} for e in events[1:])
