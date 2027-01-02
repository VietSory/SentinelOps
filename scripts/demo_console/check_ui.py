"""Offline browser smoke: intercept every request; never start the backend."""

from __future__ import annotations

import argparse
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .app import ACTIONS, HERE, SCRIPT_ACTIONS, action_catalog


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-executable", default=os.getenv("SENTINELOPS_CHROME"))
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    if shutil.which("node"):
        os.environ.setdefault("PLAYWRIGHT_NODEJS_PATH", shutil.which("node"))
    from playwright.sync_api import expect, sync_playwright

    origin = "http://127.0.0.1:8765"
    unavailable_oom = "The isolated OOM workload and reviewed runner are not configured."
    idle = {"configured": True, "configuration_error": None,
            "state": "idle", "returncode": None, "log_tail": ""}
    state = {"enabled": False, "actions": [a.public() for a in ACTIONS], "busy": False,
             "checked_at": datetime.now(timezone.utc).isoformat(),
             "services": {name: {"ok": True, "mode": "healthy", "delay_ms": 0,
                                 "observed_at": datetime.now(timezone.utc).isoformat(), "error": None}
                          for name in ("payment", "inventory")},
             "deployment": dict(idle),
             "oom": {**idle, "configured": False, "configuration_error": unavailable_oom},
             "terminal": {"entries": [], "logs": {"deployment": "", "oom": ""}}}
    assert len(state["actions"]) == 12 and any(a["id"] == "oom" for a in state["actions"])
    reads, posts, errors = [], [], []
    disconnected = False
    response_lost = False

    def journal(action, command, detail="HTTP 200 · latest read verified", result="verified"):
        state["terminal"]["entries"].append({
            "sequence": len(state["terminal"]["entries"]) + 1,
            "at": datetime.now(timezone.utc).isoformat(), "action_id": action.id,
            "command": command, "state": result, "detail": detail})

    def route_request(route):
        request = route.request
        assert request.url.startswith(origin + "/"), "Unexpected external browser request"
        path = urlsplit(request.url).path
        assets = {"/": ("index.html", "text/html"),
                  "/assets/app.js": ("app.js", "text/javascript"),
                  "/assets/styles.css": ("styles.css", "text/css")}
        if path in assets:
            name, content_type = assets[path]
            route.fulfill(path=HERE / "static" / name, content_type=content_type)
        elif path == "/api/status":
            reads.append(path)
            if disconnected:
                route.abort("failed")
            else:
                runners = state.get("scripts") or {k: state[k] for k in ("deployment", "oom")}
                for action in state["actions"]:
                    runner = runners.get(SCRIPT_ACTIONS.get(action["id"]))
                    unavailable = [not state["services"][s]["ok"] for s in action["services"]]
                    target_unavailable = (all(unavailable) if action["id"] == "recover" else any(unavailable))
                    reason = ("Fault injection is off." if not state["enabled"] else
                              "Another scenario is running." if state["busy"] or any(r["state"] == "running" for r in runners.values()) else
                              runner["configuration_error"] if runner and not runner["configured"] else
                              "Service observation unavailable." if not runner and target_unavailable else None)
                    action.update(available=reason is None, unavailable_reason=reason)
                route.fulfill(json=state)
        elif path.startswith("/api/actions/"):
            assert request.method == "POST"
            assert request.headers["origin"] == origin
            assert request.headers["x-console-action"] == "apply"
            action = next(a for a in action_catalog(state.get("pair_education")) if a.id == path.rsplit("/", 1)[1])
            assert request.headers.get("x-console-scope") == action.scope
            posts.append(action.id)
            if action.mode:
                for service in next(a["services"] for a in state["actions"] if a["id"] == action.id):
                    state["services"][service].update(action.payload())
                    journal(action, f'POST http://{service}-service:8000/internal/faults {action.payload()}')
            else:
                key = SCRIPT_ACTIONS[action.id]
                (state.get("scripts") or state)[key].update(state="running", log_tail="Offline fixture: script running")
                state["terminal"]["logs"][key] = "Offline fixture: script running"
                journal(action, f"bash /opt/demo/{key}.sh", "Process started; recovery unconfirmed", "running")
            if response_lost:
                route.abort("failed")
            else:
                route.fulfill(status=200 if action.mode else 202, json={"message": "Offline fixture accepted"})
        else:
            route.fulfill(status=404)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.browser_executable, headless=True,
                                             args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1100}, service_workers="block",
                                    color_scheme="dark", locale="vi-VN")
            page.on("pageerror", lambda error: errors.append(str(error)))
            dialogs = []
            def confirm(dialog):
                dialogs.append(dialog.message)
                dialog.accept()
            page.on("dialog", confirm)
            page.route("**/*", route_request)
            page.clock.install()
            page.goto(origin)
            expect(page.locator("html")).to_have_attribute("lang", "en")
            expect(page.locator("html")).to_have_css("color-scheme", "light")
            expect(page.locator("html")).to_have_css("background-color", "rgb(255, 255, 255)")
            expect(page.locator(".card")).to_have_count(len(ACTIONS))
            expect(page.locator("#mode")).to_contain_text("Fault injection off")
            expect(page.get_by_role("heading", name="Commands and output", exact=True)).to_be_visible()
            expect(page.locator("#terminal-output")).to_contain_text("No commands have run")
            assert page.locator(".execution input, .execution textarea").count() == 0
            assert all(button.is_disabled() for button in page.locator(".card button").all())
            assert posts == []

            state["enabled"] = True
            page.get_by_role("button", name="Refresh", exact=True).click()
            oom_card = page.locator('.card[data-action-id="oom"]')
            oom_button = oom_card.get_by_role("button")
            expect(oom_button).to_be_disabled()
            expect(oom_card.locator(".match")).to_have_text(unavailable_oom)
            assert "payment:" not in oom_card.locator(".state").inner_text()
            payment_button = page.get_by_role("button", name="Payment · HTTP 503", exact=True)
            expect(payment_button).to_be_enabled()
            payment_button.click()
            payment_card = page.locator(".card").filter(has=payment_button)
            expect(payment_card.locator(".state")).to_contain_text("mode=error")
            expect(page.locator("#terminal-output")).to_contain_text("POST http://payment-service:8000/internal/faults")
            assert posts == ["payment-error"]

            recovery = page.get_by_role("button", name="Reset fault modes", exact=True)
            expect(recovery).to_be_enabled()
            recovery.click()
            expect(payment_card.locator(".state")).to_contain_text("mode=healthy")
            assert posts == ["payment-error", "recover"]

            state["services"]["inventory"].update(ok=False, mode=None, delay_ms=None,
                                                 observed_at=None, error="Offline fixture: port-forward unavailable")
            before = len(reads)
            page.clock.fast_forward(5000)
            inventory_button = page.get_by_role("button", name="Inventory · HTTP 503", exact=True)
            expect(page.locator(".card").filter(has=inventory_button).locator(".state")).to_contain_text("Unavailable")
            expect(inventory_button).to_be_disabled()
            # One reachable target can still be reset; UI honors server readiness.
            expect(recovery).to_be_enabled()
            assert len(reads) > before
            state["services"]["inventory"].update(ok=True, mode="healthy", delay_ms=0,
                                                 observed_at=datetime.now(timezone.utc).isoformat(), error=None)

            last_terminal = page.locator("#terminal-output").inner_text()
            disconnected = True
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.locator("#mode")).to_have_text("Console disconnected")
            expect(page.locator("#terminal-status")).to_contain_text("last observed snapshot")
            assert page.locator("#terminal-output").inner_text() == last_terminal
            assert all(button.is_disabled() for button in page.locator(".card button").all())
            assert page.locator(".card.active").count() == 0

            disconnected = False
            page.get_by_role("button", name="Refresh", exact=True).click()
            deploy = page.get_by_role("button", name="Deploy regression image", exact=True)
            expect(deploy).to_be_enabled()
            deploy.click()
            expect(page.locator("#deployment-status")).to_contain_text("the script is running")
            expect(page.locator("#terminal-output")).to_contain_text("bash /opt/demo/deployment.sh")
            assert all(button.is_disabled() for button in page.locator(".card button").all())
            assert posts == ["payment-error", "recover", "deploy-bad-image"]

            # Server text must stay inert, and a nonzero script exit must stay visible.
            payload = '<img src=x onerror="window.untrustedExecuted=true">'
            state["deployment"].update(state="exited", returncode=2)
            state["terminal"]["logs"]["deployment"] = "Offline fixture: failed\n" + payload
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.locator("#deployment-status")).to_contain_text("code 2")
            expect(page.locator("#terminal-output")).to_contain_text(payload)
            assert page.locator("#terminal-output img").count() == 0
            assert page.evaluate("window.untrustedExecuted") is None

            state["oom"].update(configured=True, configuration_error=None)
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(oom_button).to_be_enabled()
            oom_button.click()
            expect(oom_card.locator(".state")).to_contain_text("the script is running")
            expect(page.locator("#terminal-output")).to_contain_text("bash /opt/demo/oom.sh")
            assert all(button.is_disabled() for button in page.locator(".card button").all())
            assert posts[-1] == "oom"
            state["oom"].update(state="exited", returncode=0)
            state["terminal"]["logs"]["oom"] = "OOM trigger submitted. Await actual Kubernetes OOMKilled evidence."
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(page.locator("#oom-status")).to_contain_text("code 0")
            expect(page.locator("#terminal-output")).to_contain_text("Await actual Kubernetes OOMKilled evidence")

            response_lost = True
            expect(payment_button).to_be_enabled()
            payment_button.click()
            expect(page.locator("#result")).to_contain_text("Response lost")
            expect(payment_card.locator(".state")).to_contain_text("mode=error")
            response_lost = False
            state["pair_education"] = True
            state["scripts"] = {"deployment": state["deployment"], "oom": state["oom"],
                                "gradual_image": dict(idle), "grade_image": dict(idle)}
            state["terminal"]["logs"].update(gradual_image="", grade_image="")
            row = dict(expected=True, confirmed_at=state["checked_at"], reasons=[], lead_seconds=42)
            state["drill"] = dict(id="a"*32, verdict="HOLD", through=state["checked_at"],
                                  reasons=["rca-abstained"], rows={
                                      "payment": dict(row, workspace="ecommerce", root="payment-service"),
                                      "grades": dict(row, workspace="education", lead_seconds=None,
                                                     reasons=["rca-abstained"])})
            state["services"]["grades"] = dict(state["services"]["inventory"])
            state["services"]["courses"] = dict(state["services"]["inventory"])
            state["services"]["payment"].update(mode="healthy")
            state["actions"] = [a.public() for a in action_catalog(True)]
            page.reload()
            shop = page.locator("#ecommerce")
            school = page.locator("#education")
            inject = page.locator("#inject")
            reset = page.locator("#clear-fault")
            expect(shop).to_be_visible()
            before_jump = list(posts)
            page.get_by_role("link", name="Demo approval and rollback").click()
            rollback = page.locator("#payment-rollback")
            expect(rollback).to_contain_text("Payment rollback review")
            expect(rollback).to_contain_text("approve or reject")
            assert posts == before_jump
            expect(inject).to_be_disabled()
            expect(reset).to_be_disabled()
            shop.select_option("payment")
            inject.click()
            expect(page.locator("#shop-services")).to_contain_text("HTTP 503")
            expect(rollback).to_contain_text("Reset HTTP faults first: Payment")
            assert "Grades" not in dialogs[-1]
            assert state["services"]["grades"]["mode"] == "healthy"
            school.select_option("grades")
            expect(page.locator("#impact")).to_contain_text("Payment + Grades")
            page.clock.fast_forward(5000)
            expect(school).to_have_value("grades")
            inject.click()
            expect(page.locator("#school-services")).to_contain_text("HTTP 503")
            assert "Ecommerce · Payment" in dialogs[-1] and "Education · Grades" in dialogs[-1]
            shop.select_option("")
            reset.click()
            expect(page.locator("#school-services")).not_to_contain_text("HTTP 503")
            assert state["services"]["payment"]["mode"] == "error" and "Payment" not in dialogs[-1]
            shop.select_option("inventory")
            expect(page.locator('input[value="2000"]')).to_be_disabled()
            page.get_by_text("+950 ms", exact=True).first.click()
            inject.click()
            expect(page.locator("#school-services")).to_contain_text("+950 ms")
            assert state["services"]["inventory"]["delay_ms"] == 950
            assert state["services"]["courses"]["mode"] == "healthy"
            before = len(posts)
            page.locator("#clear-selection").click()
            expect(inject).to_be_disabled()
            expect(reset).to_be_disabled()
            assert len(posts) == before
            shop.select_option("payment")
            school.select_option("grades")
            assert not errors, errors

            gradual_card = page.locator('.card[data-action-id="deploy-gradual-image"]')
            gradual_button = gradual_card.get_by_role("button")
            expect(gradual_button).to_be_enabled()
            gradual_button.click()
            expect(gradual_card.locator(".state")).to_contain_text("the script is running")
            assert posts[-1] == "deploy-gradual-image"
            assert "Ecommerce · Payment" in dialogs[-1] and "Education · Grades" not in dialogs[-1]
            assert "HTTP 503" in dialogs[-1]
            assert state["deployment"]["state"] == "exited"
            expect(page.locator("#deployment-status")).to_contain_text("code 2")
            expect(page.locator("#terminal-output")).to_contain_text("bash /opt/demo/gradual_image.sh")
            assert all(button.is_disabled() for button in page.locator(".card button").all())
            expect(inject).to_be_disabled()
            expect(reset).to_be_disabled()
            state["services"]["payment"].update(mode="healthy", delay_ms=0)
            state["services"]["grades"].update(mode="healthy", delay_ms=0)
            state["scripts"]["gradual_image"].update(state="exited", returncode=0)
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(gradual_card.locator(".state")).to_contain_text("code 0")
            expect(gradual_button).to_be_enabled()
            expect(page.locator("#shop-services")).to_contain_text("No HTTP override")
            assert not errors, errors

            grade_card = page.locator('.card[data-action-id="deploy-grade-image"]')
            expect(grade_card).to_contain_text("Use Reset demo to restore Grades")
            grade_card.get_by_role("button", name="Grades v2").click()
            expect(grade_card.locator(".state")).to_contain_text("the script is running")
            assert posts[-1] == "deploy-grade-image"
            assert "Education · Grades" in dialogs[-1] and "Ecommerce · Payment" not in dialogs[-1]
            assert all(button.is_disabled() for button in page.locator(".card button").all())
            state["scripts"]["grade_image"].update(state="exited", returncode=0)
            page.get_by_role("button", name="Refresh", exact=True).click()
            expect(grade_card.locator(".state")).to_contain_text("code 0")
            expect(page.locator("#cards")).to_contain_text("Payment v2 · latency + HTTP 503")
            for width in (1440, 768, 375):
                page.set_viewport_size({"width": width, "height": 844})
                expect(page.locator("#drill")).to_contain_text("42 s early")
                expect(page.locator("#drill")).to_contain_text("Lead unavailable")
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.locator("#terminal-output").focus()
            expect(page.locator("#terminal-output")).to_be_focused()
            if args.screenshot:
                page.screenshot(path=str(args.screenshot), full_page=True)
            print("PASS: single and independent workspace selection, paired and cross-workspace faults, scoped reset, scenario readiness, HTTP/reset clicks, both script locks, terminal commands/output/exit state, inert HTML, response loss, polling, service/backend failures and desktop/mobile; all requests intercepted, no backend or cluster calls.")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
