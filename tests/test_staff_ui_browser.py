"""The staff screen in a real browser (Playwright Chromium) against the real app under uvicorn, on documents that went through the real intake and
extraction workers (loopback fake provider). Part of: make test-ui.

Checked: axe-core (pinned, checksummed) finds no serious or critical violation on any screen at 390 px and 1280 px; no sideways scrolling at 390 px;
every control is reachable by keyboard with a visible focus ring; states are written as words; a reviewer can go from evidence to an approved draft
and export it; a hostile file name is shown as text and the CSP blocks inline script; the sign-in token leaves the address bar; there is no send
control anywhere. Screenshots and axe results go to MDA_BROWSER_OUT when set (make test-ui points it at artifacts/milestones/M6/browser/).
Not covered here (a human acceptance step): a manual screen-reader spot check."""
import json, os, pathlib, re, socket, threading, time
import pytest, uvicorn
import intake_fixtures as X
import mda_support as M
from fake_provider import FakeProvider
from mdb import seed
from test_checklist_db import publish
from test_extraction_worker import approve as approve_config, policy
from test_isolation import TA, A
from test_upload_page_browser import axe_source, WIDTHS

OUT = pathlib.Path(os.environ["MDA_BROWSER_OUT"]) if os.environ.get("MDA_BROWSER_OUT") else None
AXE = []
CID = seed.client_id(A, seed.CLIENTS[0][1])
H = lambda who="reviewer": M.bearer(seed.user_id(A, who))
HOSTILE = '<img src=x onerror="window.__pwned=1">statement.pdf'


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(); yield b; b.close()


@pytest.fixture
def ui(env):
    publish(env); policy(env, [approve_config(env)])
    api = env.client()
    api.patch(f"/v1/tenants/{TA}/clients/{CID}", headers=H(), json={"contact_email": "accounts@fenwick-bakery.example.test"})
    api.post(f"/v1/tenants/{TA}/clients/{CID}/aliases", headers=H("admin"), json={"alias": "Fenwick Bakery Ltd"})
    jid = api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json={"client_id": str(CID), "title": "VAT Q1 2026", "period_start": "2026-01-01", "period_end": "2026-03-31", "status": "open"}).json()["id"]
    vat = next(t["id"] for t in api.get(f"/v1/tenants/{TA}/requirement-templates", headers=H()).json()["items"] if t["builtin"] and t["key"] == "vat_quarterly")
    c = api.put(f"/v1/tenants/{TA}/jobs/{jid}/checklist", headers=H(), json={"template_id": vat}).json()
    for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
        c = api.post(f"/v1/tenants/{TA}/jobs/{jid}/requirements/facts", headers=H(), json={"key": k, "value": v, "checklist_version": c["checklist_version"]}).json()
    stmt = lambda a, b: ["NORTHGATE BANK PLC", f"Statement date: {b}", "Billed to: Fenwick Bakery Ltd", f"Statement period: {a} to {b}", "Balance: £1,000.00"]
    for lines, name in ((stmt("1 January 2026", "31 January 2026"), HOSTILE), (stmt("1 March 2026", "31 March 2026"), "statement-mar.pdf"),
                        (["ACME SUPPLIES LTD", "Invoice date: 14 February 2026", "Billed to: Fenwick Bakery Ltd", "Total due: £120.00"], "invoice-feb.pdf")):
        assert api.post(f"/v1/tenants/{TA}/jobs/{jid}/uploads", params={"filename": name}, headers=H(), content=X.text_pdf([lines])).status_code == 202
    with FakeProvider() as fake:
        env.drain(); env.drain_extraction(fake.url)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(env.app(), host="127.0.0.1", port=port, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(200):
        if srv.started: break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", jid
    srv.should_exit = True; t.join(10)


def signin(base, who="reviewer"): return f"{base}/staff#token={M.KEYS.mint(seed.user_id(A, who))}"


def axe(page, name, width):
    page.add_script_tag(content=axe_source())
    res = page.evaluate("async () => await axe.run(document, {resultTypes: ['violations']})")
    found = [{"id": v["id"], "impact": v["impact"], "help": v["help"], "nodes": len(v["nodes"])} for v in res["violations"]]
    AXE.append({"page": name, "width": width, "axe_version": res["testEngine"]["version"], "violations": found})
    if OUT:
        (OUT / "screenshots").mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(OUT / "screenshots" / f"{name}-{width}.png"), full_page=True)
        (OUT / "axe_results.json").write_text(json.dumps(AXE, indent=1))
    bad = [v for v in found if v["impact"] in ("serious", "critical")]
    assert not bad, f"{name} at {width}: {bad}"


def no_sideways(page): assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), "the page scrolls sideways"


def open_job(page, base, jid, who="reviewer"):
    page.goto(signin(base, who)); page.wait_for_selector("table.board")
    page.click(f"a[href='#/job/{jid}']"); page.wait_for_selector("h2:has-text('Checklist')")


@pytest.mark.parametrize("width", list(WIDTHS))
def test_every_staff_screen_has_no_serious_accessibility_problem(ui, browser, width):
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS[width], bypass_csp=True)               # bypass ONLY so axe can be injected; the CSP is tested below
    try:
        page = ctx.new_page()
        page.goto(signin(base)); page.wait_for_selector("table.board")
        axe(page, "board", width); no_sideways(page)
        page.click("button:has-text('Documents still being read')"); page.wait_for_selector("text=No job matches this filter.")
        axe(page, "board-empty-filter", width); no_sideways(page)
        open_job(page, base, jid)
        axe(page, "job", width); no_sideways(page)
        page.click("button:has-text('Make a draft from the checklist')"); page.wait_for_selector("text=Draft version 1")
        axe(page, "job-draft", width); no_sideways(page)
    finally: ctx.close()


def test_a_reviewer_goes_from_evidence_to_an_approved_export(ui, browser, tmp_path):
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"], accept_downloads=True)
    try:
        page = ctx.new_page()
        open_job(page, base, jid)
        assert page.locator(".state.missing").first.inner_text() == "Missing", "states are written as words"
        card = page.locator("li.card", has_text="Purchase invoices received in the quarter")
        card.locator("input[type=text]").first.fill("checked supplier, date and total")
        card.locator("button:has-text('Accept')").first.click()
        page.wait_for_selector("text=Accepted so far: invoice-feb.pdf")
        card = page.locator("li.card", has_text="Purchase invoices received in the quarter")
        card.locator("summary:has-text('Decide this item')").click()
        card.locator("label:has-text('Why is the set complete?') + input").fill("client confirmed one purchase")
        card.locator("button:has-text('Confirm the set')").click()
        page.wait_for_selector("li.card.complete:has-text('Purchase invoices')")
        page.click("button:has-text('Make a draft from the checklist')"); page.wait_for_selector("text=Draft version 1: Waiting for approval")
        body = page.locator(".draft pre").inner_text()
        assert "- Bank statements for Main current account covering 1 February 2026 to 28 February 2026" in body, body
        assert "purchase invoices" not in body.lower(), "a completed item is not chased"
        page.click("button:has-text('Approve this exact message')"); page.wait_for_selector("text=Approved: ready to export for manual sending")
        with page.expect_download() as dl: page.click("button:has-text('Export for manual sending')")
        path = tmp_path / "chase.txt"; dl.value.save_as(path)
        text = path.read_text()
        assert text.startswith("To: accounts@fenwick-bakery.example.test") and "NOT SENT" in text
        page.wait_for_selector("text=exported for manual sending (not sent by the system)")
        labels = page.eval_on_selector_all("button, a, input[type=submit]", "els => els.map(e => (e.innerText || e.value || '').trim())")
        assert not [l for l in labels if re.match(r"(?i)^send\b", l)], ("there is no send control", labels)
    finally: ctx.close()


def test_an_approval_goes_stale_on_screen_when_a_document_arrives(env, ui, browser):
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"])
    try:
        page = ctx.new_page()
        open_job(page, base, jid)
        page.click("button:has-text('Make a draft from the checklist')"); page.wait_for_selector("text=Draft version 1")
        page.click("button:has-text('Approve this exact message')"); page.wait_for_selector("text=Approved: ready to export")
        env.client().post(f"/v1/tenants/{TA}/jobs/{jid}/uploads", params={"filename": "late.pdf"}, headers=H(), content=X.text_pdf([["late document"]]))
        page.reload(); page.wait_for_selector("text=Approval no longer valid")
        assert page.locator("text=The checklist changed after approval").count() >= 1
        assert page.locator("button:has-text('Export for manual sending')").count() == 0
    finally: ctx.close()


def test_every_control_is_reachable_by_keyboard_with_a_visible_focus_ring(ui, browser):
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["phone"])
    try:
        page = ctx.new_page()
        page.goto(signin(base)); page.wait_for_selector("table.board")
        assert page.evaluate("document.activeElement.id") == "main", "after each navigation, focus moves to the new content"
        page.focus(".skip"); page.keyboard.press("Enter")
        assert page.evaluate("document.activeElement.id") == "main", "the skip link goes to the content"
        reached = []
        for _ in range(16):
            page.keyboard.press("Tab")
            el = page.evaluate("""() => { const e = document.activeElement; const s = getComputedStyle(e);
                                   return {tag: e.tagName, text: (e.innerText || '').trim().slice(0, 40), outline: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2}; }""")
            if el["tag"] == "BODY": break
            reached.append(el)
        texts = [e["text"] for e in reached]
        assert "Something missing" in texts and "VAT Q1 2026" in texts, texts
        assert all(e["outline"] for e in reached), [e for e in reached if not e["outline"]]
    finally: ctx.close()


def test_document_text_is_text_and_the_csp_stops_injected_script(ui, browser):
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"])
    try:
        page = ctx.new_page()
        open_job(page, base, jid)
        assert page.locator(f"text={HOSTILE}").count() >= 1, "the hostile file name is shown, as text"
        assert page.locator("img[src=x]").count() == 0 and page.evaluate("window.__pwned === undefined")
        blocked = page.evaluate("""() => { const s = document.createElement('script'); s.textContent = 'window.__inline = 1'; document.body.append(s); return window.__inline === undefined; }""")
        assert blocked, "the CSP blocks inline script"
    finally: ctx.close()


def test_the_sign_in_token_leaves_the_address_bar_and_a_bad_token_is_signed_out(ui, browser):
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["phone"])
    try:
        page = ctx.new_page()
        page.goto(signin(base)); page.wait_for_selector("table.board")
        assert "token=" not in page.url
        page2 = ctx.new_page(); page2.goto(f"{base}/staff#token=not-a-token"); page2.wait_for_selector("h1:has-text('Signed out')")
        page3 = browser.new_context().new_page(); page3.goto(f"{base}/staff"); page3.wait_for_selector("h1:has-text('Sign in')")
    finally: ctx.close()


def test_a_read_only_member_sees_but_cannot_approve(ui, browser):
    base, jid = ui
    ctx = browser.new_context(viewport=WIDTHS["desktop"])
    try:
        page = ctx.new_page()
        open_job(page, base, jid, "readonly")
        page.click("button:has-text('Make a draft from the checklist')")
        page.wait_for_selector(".status .error")
        assert "forbidden" in page.locator(".status").inner_text().lower()
    finally: ctx.close()
