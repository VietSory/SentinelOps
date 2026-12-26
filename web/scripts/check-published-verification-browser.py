#!/usr/bin/env python3
"""Offline Chromium verification for the 4 exported published-receipt HTML files.

Usage:
  /tmp/sentinelops-report-browser.eJsa7n/venv/bin/python web/scripts/check-published-verification-browser.py <export-dir>
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

EXPECTED_CHECKS = {
    "oom-normal": ["64Mi", "256Mi", "stable-ready-pod-and-30s-http-success", "Chưa có revision"],
    "reject": ["reject", "mutation_count", "dispatch_delta", "Chưa có revision"],
    "abrupt-retry": ["telemetry_verified", "required_buckets", "support_bucket_count", "rev 2"],
    "gradual-reconstructed": ["TÁI DỰNG", "CẢNH BÁO TÁI DỰNG", "3m 00s", "PASS_RECONSTRUCTED_REVALIDATION_ONLY"],
}


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check-published-verification-browser.py <export-dir>", file=sys.stderr)
        return 2
    export_dir = Path(sys.argv[1]).resolve()
    html_files = sorted(export_dir.glob("*.html"))
    if not html_files:
        print(f"No HTML files found in {export_dir}", file=sys.stderr)
        return 1

    browsers_dir = Path("/tmp/sentinelops-report-browser.eJsa7n/browsers")
    if browsers_dir.is_dir() and "PLAYWRIGHT_BROWSERS_PATH" not in os.environ:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers_dir)

    results = []
    failed = False
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for html_path in html_files:
                case = next((c for c in EXPECTED_CHECKS if html_path.name.startswith(f"{c}-")), None)
                if not case:
                    continue
                console_errors: list[str] = []
                page_errors: list[str] = []
                external_requests: list[str] = []
                overflow: dict[str, bool] = {}

                context = browser.new_context(offline=True)
                page = context.new_page()
                page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on("request", lambda req: external_requests.append(req.url) if not req.url.startswith("file://") else None)

                page.goto(html_path.as_uri(), wait_until="load")
                text = page.locator("main").inner_text()
                lower_text = text.lower()
                missing = [token for token in EXPECTED_CHECKS[case] if token.lower() not in lower_text]
                for width in (1440, 768):
                    page.set_viewport_size({"width": width, "height": 900})
                    overflow[str(width)] = page.evaluate(
                        "() => document.documentElement.scrollWidth > document.documentElement.clientWidth"
                    )
                context.close()

                ok = not console_errors and not page_errors and not external_requests and not missing and not any(overflow.values())
                failed |= not ok
                results.append({
                    "case": case,
                    "file": html_path.name,
                    "ok": ok,
                    "missing": missing,
                    "overflow": overflow,
                    "console_errors": console_errors,
                    "page_errors": page_errors,
                    "external_requests": external_requests,
                })
        finally:
            browser.close()

    print(json.dumps({"ok": not failed, "checked": len(results), "results": results}, ensure_ascii=False, indent=2))
    return 1 if failed or len(results) != 4 else 0


if __name__ == "__main__":
    raise SystemExit(main())
