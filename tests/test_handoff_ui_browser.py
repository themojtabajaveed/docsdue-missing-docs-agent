"""The hand-off buttons in a real browser (Playwright Chromium) against the real app under uvicorn (M8). Part of: make test-handoff-ui.

Checked at 390 px and 1280 px: the Gmail, mail-app and copy buttons appear only on a still-valid approval; the Gmail link opens in a new tab with
rel="noopener noreferrer" and carries exactly the approved message; the "Did you send it?" prompt records what the reviewer says; a "not delivered"
report flags the job on the board and the job page; an admin switches four-eyes; axe-core finds no serious or critical violation; keyboard reach.
The browser never leaves this machine: every request to mail.google.com is intercepted and answered locally, and the mailto: link is not opened."""
import pytest
from urllib.parse import urlsplit
import intake_fixtures as X
from test_staff_ui_browser import ui, browser, signin, axe, open_job, no_sideways, H, CID     # noqa: F401 (fixtures)
from test_upload_page_browser import WIDTHS
from test_handoff_links import decode_gmail, decode_mailto
from test_isolation import TA

EMAIL = "accounts@fenwick-bakery.example.test"


def guarded(browser, width, bypass=False):
    """A browser context in which nothing can leave this machine: mail.google.com is answered locally, and every other host is refused."""
    ctx = browser.new_context(viewport=WIDTHS[width], bypass_csp=bypass)
    out = {"gmail": [], "blocked": []}
    def handle(route):
        u = urlsplit(route.request.url)
        if u.hostname in ("127.0.0.1", "localhost"): return route.continue_()
        if u.hostname == "mail.google.com":
            out["gmail"].append(route.request.url); return route.fulfill(status=200, content_type="text/html", body="<!doctype html><title>intercepted</title><p>intercepted")
        out["blocked"].append(route.request.url); return route.abort()
    ctx.route("**/*", handle)
    return ctx, out


def draft_and_approve(page):
    page.click("button:has-text('Make a draft from the checklist')"); page.wait_for_selector("text=Draft version 1")
    page.click("button:has-text('Approve this exact message')"); page.wait_for_selector("text=Approved: ready to export")


def latest(env, jid):
    api = env.client()
    return api, api.get(f"/v1/tenants/{TA}/jobs/{jid}/drafts", headers=H()).json()["items"][0]


@pytest.mark.parametrize("width", list(WIDTHS))
def test_a_reviewer_hands_off_an_approved_chase_and_says_it_was_sent(env, ui, browser, width):
    base, jid = ui
    ctx, net = guarded(browser, width, bypass=True)                            # bypass ONLY so axe can be injected; the CSP is tested in M6
    try:
        page = ctx.new_page()
        open_job(page, base, jid)
        page.click("button:has-text('Make a draft from the checklist')"); page.wait_for_selector("text=Draft version 1")
        assert page.locator("button:has-text('Open in Gmail')").count() == 0, "no hand-off before approval"
        page.click("button:has-text('Approve this exact message')"); page.wait_for_selector("text=Approved: ready to export")
        for t in ("Open in Gmail", "Open in mail app", "Copy text"): assert page.locator(f"button:has-text('{t}')").count() == 1, t
        page.wait_for_selector("text=Send it once, to " + EMAIL)
        axe(page, "handoff", width); no_sideways(page)
        api, d = latest(env, jid)
        page.click("button:has-text('Open in Gmail')"); page.wait_for_selector("a[data-ready='gmail']")
        a = page.locator("a[data-ready='gmail']")
        assert a.get_attribute("target") == "_blank" and a.get_attribute("rel") == "noopener noreferrer"
        assert decode_gmail(a.get_attribute("href")) == (EMAIL, d["subject"], d["body"])
        assert page.evaluate("document.activeElement.dataset.ready") == "gmail", "focus moves to the ready link"
        with ctx.expect_page() as popup: a.click()
        popup.value.wait_for_load_state()
        assert len(net["gmail"]) == 1 and decode_gmail(net["gmail"][0]) == (EMAIL, d["subject"], d["body"]), "the tab opened exactly the approved message (answered locally)"
        page.click("button:has-text('Open in mail app')"); page.wait_for_selector("a[data-ready='mailto']")
        assert decode_mailto(page.locator("a[data-ready='mailto']").get_attribute("href")) == (EMAIL, d["subject"], d["body"])
        page.wait_for_selector("text=You opened this 2 times. Send it only once.")
        page.wait_for_selector("h4:has-text('Did you send it?')")
        axe(page, "handoff-ready", width); no_sideways(page)
        page.click("button:has-text('Yes, I sent it unchanged')"); page.wait_for_selector("text=Sent from a person's own mailbox, unchanged")
        assert page.locator("text=reported sent unchanged").count() >= 1
        axe(page, "handoff-reported", width); no_sideways(page)
        assert net["blocked"] == [], f"nothing else left the machine: {net['blocked']}"
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_not_delivered_is_flagged_on_the_board_and_the_job(env, ui, browser, width):
    base, jid = ui
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        open_job(page, base, jid); draft_and_approve(page)
        api, d = latest(env, jid)
        assert api.post(f"/v1/tenants/{TA}/drafts/{d['id']}/handoffs", headers=H(), json={"kind": "gmail"}).status_code == 201
        page.reload(); page.wait_for_selector("h4:has-text('Did you send it?')")
        page.fill("label:has-text('It bounced or was not delivered') + input", "mailer-daemon: no such user")
        page.click("button:has-text('Record: not delivered')"); page.wait_for_selector(".flag:has-text('Not delivered')")
        assert page.locator("text=Failed: not delivered").count() >= 1 and page.locator("text=Not retried").count() >= 1
        assert page.locator("button:has-text('Make a new draft (the last one was not delivered)')").count() == 1, "the way forward is a new chase, never a retry"
        axe(page, "not-delivered-job", width); no_sideways(page)
        page.click("a:has-text('All jobs')"); page.wait_for_selector("table.board")
        assert page.locator("td .flag:has-text('Not delivered')").count() == 1
        page.click("button:has-text('Not delivered')"); page.wait_for_selector("button[aria-pressed='true']:has-text('Not delivered')"); page.wait_for_selector("text=1 job shown.")
        assert page.locator("table.board tbody tr").count() == 1
        axe(page, "not-delivered-board", width); no_sideways(page)
        assert net["blocked"] == []
    finally: ctx.close()


def test_no_hand_off_buttons_on_a_stale_approval(env, ui, browser):
    base, jid = ui
    ctx, net = guarded(browser, "desktop")
    try:
        page = ctx.new_page()
        open_job(page, base, jid); draft_and_approve(page)
        api = env.client()
        api.post(f"/v1/tenants/{TA}/jobs/{jid}/uploads", params={"filename": "late.pdf"}, headers=H(), content=X.text_pdf([["late"]]))
        page.reload(); page.wait_for_selector("text=Approval no longer valid")
        for t in ("Open in Gmail", "Open in mail app", "Copy text"): assert page.locator(f"button:has-text('{t}')").count() == 0, t
    finally: ctx.close()


def test_the_hand_off_is_reachable_by_keyboard(env, ui, browser):
    base, jid = ui
    ctx, net = guarded(browser, "desktop")
    try:
        page = ctx.new_page()
        open_job(page, base, jid); draft_and_approve(page)
        page.locator("button:has-text('Open in Gmail')").focus(); page.keyboard.press("Enter")
        page.wait_for_selector("a[data-ready='gmail']")
        assert page.evaluate("document.activeElement.dataset.ready") == "gmail"
        page.locator("button:has-text('Copy text')").focus(); page.keyboard.press("Enter")
        page.wait_for_selector(".ready pre"); assert "NOT SENT" in page.locator(".ready pre").inner_text()
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_an_admin_switches_four_eyes_on_the_board(env, ui, browser, width):
    base, jid = ui
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        page.goto(signin(base, "admin")); page.wait_for_selector("h2:has-text('Approval policy')")
        assert page.locator("text=Four-eyes is OFF").count() == 1
        axe(page, "approval-policy", width); no_sideways(page)
        page.fill("label:has-text('Why turn four-eyes on?') + input", "two people approve every chase")
        page.click("button:has-text('Turn four-eyes on')"); page.wait_for_selector("text=Four-eyes is ON")
        p2 = ctx.new_page(); p2.goto(signin(base, "reviewer")); p2.wait_for_selector("table.board")
        assert p2.locator("h2:has-text('Approval policy')").count() == 0, "only admins see the setting"
    finally: ctx.close()
