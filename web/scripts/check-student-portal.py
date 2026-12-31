"""Exercise the student portal with deterministic write and refresh failures."""

from playwright.sync_api import expect, sync_playwright

from scripts.admin_demo.student_api import PORTAL_HTML, StudentStore


def check(page):
    store = StudentStore()
    posts = []
    errors = []
    offline = True
    refresh_failure = False
    late_write = None

    def handle(route):
        nonlocal refresh_failure, late_write
        req = route.request
        path = req.url.removeprefix("https://student.test")
        if path == "/":
            return route.fulfill(content_type="text/html", body=PORTAL_HTML)
        if offline:
            return route.abort("internetdisconnected")
        if path == "/v1/student/grades":
            return route.fulfill(json=store.get_grades())
        if path == "/v1/student/enroll" and req.method == "POST":
            payload = req.post_data_json
            posts.append(payload)
            if payload["action"] == "enroll":
                late_write = payload
                return route.fulfill(status=504, json={"error": "downstream_timeout"})
            refresh_failure = True
            return route.fulfill(json=store.update_enrollment(**payload))
        if path == "/v1/student/courses":
            if refresh_failure:
                refresh_failure = False
                return route.fulfill(status=503, json={})
            snapshot = store.get_courses()
            if late_write:
                # First read is stale. The write becomes visible on the next read.
                store.update_enrollment(**late_write)
                late_write = None
            return route.fulfill(json=snapshot)
        route.fulfill(status=404)

    page.on("pageerror", lambda error: errors.append(str(error)))
    page.route("**/*", handle)
    page.goto("https://student.test/")
    heading = page.get_by_role("heading", name="Bảng điểm học phần")
    expect(heading).to_be_visible()
    # A detached grave accent in Windows Georgia adds space after the vowel.
    assert heading.evaluate("""el => {
        const ctx = document.createElement('canvas').getContext('2d');
        const style = getComputedStyle(el);
        ctx.font = style.fontWeight + ' ' + style.fontSize + ' ' + style.fontFamily;
        return Math.abs(ctx.measureText('ầ').width - ctx.measureText('â').width) < 1;
    }"""), "Detached Vietnamese accent in the grade heading"
    banner = page.locator("#status-text")
    retry = page.locator("#retry-btn")
    credits = page.locator("#kpi-enrolled")
    expect(banner).to_contain_text("Không kết nối")
    assert banner.inner_text().count("Không kết nối") == 1
    assert "Failed to fetch" not in page.locator("body").inner_text()
    offline = False
    retry.click()
    page.locator("#tab-courses").click()
    expect(credits).to_have_text("5/18")

    course = page.locator('button[data-code="INT312"]')
    course.click()
    expect(banner).to_contain_text("Chưa xác định")
    expect(retry).to_be_disabled()
    expect(course).to_be_disabled()
    expect(credits).to_have_text("8/18")
    expect(course).to_have_attribute("data-action", "drop")
    expect(course).to_be_enabled()
    expect(page.locator("#status-banner.success")).to_be_visible()
    course.click()
    expect(banner).to_contain_text("Đã hủy đăng ký")
    expect(credits).to_have_text("--")
    expect(course).to_have_count(0)
    # A separate grade service outage must not erase the enrollment result.
    page.route("**/v1/student/grades", lambda route: route.fulfill(status=503), times=1)
    retry.click()
    expect(banner).to_contain_text("bảng điểm")
    expect(banner).to_contain_text("Đã hủy đăng ký")
    retry.click()
    expect(page.locator("#status-banner")).to_be_hidden()
    expect(credits).to_have_text("5/18")
    expect(course).to_be_enabled()
    assert posts == [{"code": "INT312", "action": action} for action in ("enroll", "drop")]
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            check(browser.new_page())
        finally:
            browser.close()
