"""The staff screen (M6) at its edges, in a real browser (Playwright Chromium) against the real app under uvicorn: a screen that fails to load
while moving between jobs, a double click, a sign-in that ends mid-session, a lost connection, an address that is not a job, very long
unbroken names at 390 px, and previews that give back their memory. Failures are made with Playwright's request interception, so nothing
leaves the machine. Each of these failed on main before the fix (see the PR); the M6 suite (test_staff_ui_browser.py) still passes.
Not covered: the export link's release after 60 seconds (a timer; the download itself is covered by the M6 export test)."""
import httpx
from test_staff_ui_browser import ui, browser, axe, no_sideways, H, CID, signin, open_job          # noqa: F401 (fixtures)
from test_upload_page_browser import WIDTHS
from test_isolation import TA

UNAUTHORIZED = '{"error":"unauthorized"}'
HTTP = httpx.Client(trust_env=False, timeout=30)                            # loopback only: no proxy from the environment


def only_post(handler):
    """A route handler that intercepts POSTs and lets every other method through (a job page GETs the same /drafts path)."""
    return lambda route: handler(route) if route.request.method == "POST" else route.continue_()


def test_a_screen_that_fails_to_load_says_so_and_offers_a_retry(ui, browser):
    """Before: a failed request while moving to a job was an unhandled rejection, and the page stayed on "Loading the job…" for good."""
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"], bypass_csp=True)       # bypass ONLY so axe can be injected; the M6 suite tests the CSP
    try:
        page = ctx.new_page(); page.goto(signin(base)); page.wait_for_selector("table.board")
        page.route("**/v1/tenants/*/jobs/*/timeline", lambda route: route.fulfill(status=500, content_type="application/json", body='{"error":"internal"}'))
        page.click(f"a[href='#/job/{jid}']")
        page.wait_for_selector("h1:has-text('This screen did not load')", timeout=10000)
        assert page.locator("main h1").count() == 1 and "Loading" not in page.locator("main").inner_text(), "never left on a loading screen"
        assert "internal" in page.locator("main p.error").inner_text()
        axe(page, "edge-load-failed", "desktop")
        page.unroute("**/v1/tenants/*/jobs/*/timeline")
        page.click("main button:has-text('Try again')"); page.wait_for_selector("h2:has-text('Checklist')")
        # the job itself cannot be fetched: that is "did not load" with a retry, never "Job not found"
        page.route(f"**/v1/tenants/*/jobs/{jid}", lambda route: route.abort("internetdisconnected"))
        page.click("a:has-text('← All jobs')"); page.wait_for_selector("table.board")
        page.click(f"a[href='#/job/{jid}']"); page.wait_for_selector("h1:has-text('This screen did not load')")
        assert "Job not found" not in page.locator("main").inner_text() and "The server did not answer" in page.locator("main").inner_text()
    finally: ctx.close()


def test_a_double_click_sends_one_request_and_makes_one_draft(ui, browser):
    """Before: every press sent its own request, so a double click on "Make a draft" made two drafts."""
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"])
    try:
        page = ctx.new_page(); open_job(page, base, jid)
        held = []
        page.route(f"**/v1/tenants/*/jobs/{jid}/drafts", only_post(held.append))     # the first request waits here until released
        button = page.locator("button:has-text('Make a draft from the checklist')")
        button.dblclick(); button.click()
        page.wait_for_timeout(600)
        assert len(held) == 1, f"{len(held)} requests were sent for one draft"
        assert page.locator("main[aria-busy='true']").count() == 1, "the screen says it is busy"
        held[0].continue_()
        page.wait_for_selector("text=Draft version 1: Waiting for approval")
        assert page.locator("main[aria-busy]").count() == 0
        drafts = HTTP.get(f"{base}/v1/tenants/{TA}/jobs/{jid}/drafts", headers=H()).json()["items"]
        assert [d["version"] for d in drafts] == [1], drafts
    finally: ctx.close()


def test_a_sign_in_that_ends_mid_session_says_so_and_forgets_the_token(ui, browser):
    """Before: the status line said "unauthorized" and the dead token stayed in sessionStorage."""
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["phone"], bypass_csp=True)         # bypass ONLY so axe can be injected; the M6 suite tests the CSP
    try:
        page = ctx.new_page(); open_job(page, base, jid)
        assert page.evaluate("sessionStorage.getItem('mda_token')")
        page.route(f"**/v1/tenants/*/jobs/{jid}/drafts", only_post(lambda route: route.fulfill(status=401, content_type="application/json", body=UNAUTHORIZED)))
        page.click("button:has-text('Make a draft from the checklist')")
        page.wait_for_selector("h1:has-text('Signed out')")
        assert "Your sign-in has ended" in page.locator("main").inner_text() and page.evaluate("sessionStorage.getItem('mda_token')") is None
        axe(page, "edge-signed-out", "phone")
        asked = []
        page.on("request", lambda r: asked.append(r.url) if "/v1/" in r.url else None)
        page.evaluate("location.hash = '#/board/outstanding'"); page.wait_for_timeout(400)
        assert page.locator("h1:has-text('Signed out')").count() == 1 and asked == [], "nothing is asked of the API once signed out"
        # a sign-in that ends while a screen loads (the board's own error handling runs first) ends the same way
        page.goto(signin(base)); page.wait_for_selector("table.board")
        page.route("**/v1/tenants/*/board*", lambda route: route.fulfill(status=401, content_type="application/json", body=UNAUTHORIZED))
        page.evaluate("location.hash = '#/board/review'")
        page.wait_for_selector("h1:has-text('Signed out')")
        assert page.evaluate("sessionStorage.getItem('mda_token')") is None
    finally: ctx.close()


def test_a_lost_connection_is_said_in_plain_words(ui, browser):
    """Before: the browser's own words ("Failed to fetch"), and nothing about whether a write was saved."""
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"])
    try:
        page = ctx.new_page(); open_job(page, base, jid)
        page.route("**/v1/tenants/*/board*", lambda route: route.abort("internetdisconnected"))
        page.click("a:has-text('← All jobs')")
        page.wait_for_selector("main p.error")
        text = page.locator("main").inner_text()
        assert "The server did not answer. Check your connection, then try again." in text and "Failed to fetch" not in text, text
        page.unroute("**/v1/tenants/*/board*")
        open_job(page, base, jid)
        page.route(f"**/v1/tenants/*/jobs/{jid}/drafts", only_post(lambda route: route.abort("connectionreset")))
        page.click("button:has-text('Make a draft from the checklist')")
        page.wait_for_selector(".status .error")
        assert "cannot tell whether that was saved" in page.locator(".status").inner_text(), "a write with no answer is never called saved or unsaved"
    finally: ctx.close()


def test_an_address_that_is_not_a_job_id_asks_nothing_of_the_api(ui, browser):
    """Before: whatever followed #/job/ went into the API path, so "#/job/.." made the browser fetch a different, normalised path."""
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"])
    try:
        page = ctx.new_page(); page.goto(signin(base)); page.wait_for_selector("table.board")
        asked = []
        page.on("request", lambda r: asked.append(r.url) if "/v1/tenants/" in r.url else None)
        for bad in ("..", "..%2F..%2Fme", "../../../me", "x%22%3E%3Cimg%20src%3Dx%3E", jid[:-1] + "g"):
            page.goto("about:blank"); page.goto(f"{base}/staff#/job/{bad}")     # a fresh load each time; the token stays in this tab's sessionStorage
            page.wait_for_selector("h1:has-text('Job not found')")
        assert asked == [], f"an address that is not a job id reached the API: {asked}"
        page.goto(f"{base}/staff#/job/{jid}"); page.wait_for_selector("h2:has-text('Checklist')")
        assert any(u.endswith(f"/jobs/{jid}") for u in asked), "a real job id still opens the job"
    finally: ctx.close()


def test_very_long_unbroken_names_do_not_push_the_page_sideways(ui, browser):
    """A client name and a job title with no space to break at, at 390 px: the board, the job and its timeline stay inside the screen."""
    base, jid = ui
    HTTP.patch(f"{base}/v1/tenants/{TA}/clients/{CID}", headers=H(), json={"name": "Fenwick" + "X" * 150}).raise_for_status()
    HTTP.patch(f"{base}/v1/tenants/{TA}/jobs/{jid}", headers=H(), json={"title": "VAT" + "Q" * 190}).raise_for_status()
    ctx = browser.new_context(viewport=WIDTHS["phone"])
    try:
        page = ctx.new_page(); page.goto(signin(base)); page.wait_for_selector("table.board")
        no_sideways(page)
        page.click(f"a[href='#/job/{jid}']"); page.wait_for_selector("h2:has-text('Timeline')")
        no_sideways(page)
    finally: ctx.close()


def test_a_preview_gives_back_its_memory_once_shown(ui, browser):
    """Before: every "Show page 1" kept its picture's bytes until the tab closed. Now the object URL is released once the picture is shown."""
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"])
    ctx.add_init_script("window.__released = []; const r = URL.revokeObjectURL.bind(URL); URL.revokeObjectURL = (u) => { window.__released.push(u); r(u); };")
    try:
        page = ctx.new_page(); open_job(page, base, jid)
        page.locator("button:has-text('Show page 1')").first.click()
        page.wait_for_function("() => { const i = document.querySelector('.preview img'); return i && i.complete && i.naturalWidth > 0; }")
        page.wait_for_function("() => window.__released.length === 1")
        assert page.evaluate("document.querySelector('.preview img').src") == page.evaluate("window.__released[0]")
        assert page.evaluate("document.querySelector('.preview img').naturalWidth") > 0, "the picture stays on screen"
    finally: ctx.close()
