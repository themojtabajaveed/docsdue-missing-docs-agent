"""The M9 review screen (/review) in a real browser (Playwright Chromium) against the real app under uvicorn, on documents that went through the real
intake and extraction workers (loopback fake provider). Part of: make test-review-ui.

Checked at 390 px and 1280 px: the split-triage queue is the default home; J/K, Enter, D, / and the lane keys work; the only bulk action is a CSV
export; a finding is decided with an explicit verb and a required reason and "does not approve an email"; the structured chase facts show the
checklist version and item; Open in Gmail stays disabled until this exact message is approved, opens exactly the approved message, and locks again
after an edit; the proof chain shows the full fingerprint and says that opening is not sending; a read-only member is offered no decision; a
hostile file name is text and the CSP blocks inline script; no request leaves this machine (fonts included); axe-core finds no serious or critical
violation. Screenshots and axe results go to MDA_BROWSER_OUT (make test-review-ui points it at artifacts/milestones/M9/browser/)."""
import csv, io, pathlib, re
import pytest
import intake_fixtures as X
import mda_support as M
from fake_provider import FakeProvider
from mdb import seed
import product
from test_staff_ui_browser import ui, browser, axe, no_sideways, H, CID, HOSTILE          # noqa: F401 (fixtures)
from test_handoff_ui_browser import guarded
from test_handoff_links import decode_gmail
from test_upload_page_browser import WIDTHS
from test_isolation import TA, A

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROOF = "Opening Gmail is not proof of sending. Reported sent is an explicit user report, not a delivery receipt."
MARLOW = seed.client_id(A, seed.CLIENTS[1][1])
FORMULA = '=HYPERLINK("http://evil.example.test","Click") Trading'


@pytest.fixture
def rich(env, ui):
    """The M6 staff-screen job (a statement waiting for a person, a hostile file name) plus a second job whose only invoice is dated outside the
    quarter, so the queue has a needs-review row, a wrong-period row and the seeded year-end jobs with no checklist."""
    base, jid = ui
    api = env.client()
    api.patch(f"/v1/tenants/{TA}/clients/{MARLOW}", headers=H(), json={"contact_email": "accounts@marlow.example.test"})
    api.post(f"/v1/tenants/{TA}/clients/{MARLOW}/aliases", headers=H("admin"), json={"alias": "Marlow Plumbing Services"})
    j2 = api.post(f"/v1/tenants/{TA}/jobs", headers=H("admin"), json={"client_id": str(MARLOW), "title": "VAT Q1 2026 - Marlow", "period_start": "2026-01-01",
                                                                     "period_end": "2026-03-31", "status": "open"}).json()["id"]
    vat = next(t["id"] for t in api.get(f"/v1/tenants/{TA}/requirement-templates", headers=H()).json()["items"] if t["builtin"] and t["key"] == "vat_quarterly")
    c = api.put(f"/v1/tenants/{TA}/jobs/{j2}/checklist", headers=H(), json={"template_id": vat}).json()
    for k, v in (("bank_accounts", ["Main current account"]), ("issued_credit_notes", False), ("vat_scheme", "standard")):
        c = api.post(f"/v1/tenants/{TA}/jobs/{j2}/requirements/facts", headers=H(), json={"key": k, "value": v, "checklist_version": c["checklist_version"]}).json()
    lines = ["ACME SUPPLIES LTD", "Invoice date: 14 December 2025", "Billed to: Marlow Plumbing Services", "Total due: £80.00"]
    assert api.post(f"/v1/tenants/{TA}/jobs/{j2}/uploads", params={"filename": "invoice-dec-2025.pdf"}, headers=H(), content=X.text_pdf([lines])).status_code == 202
    with FakeProvider() as fake:
        env.drain(); env.drain_extraction(fake.url)
    c3 = api.post(f"/v1/tenants/{TA}/clients", headers=H(), json={"name": FORMULA, "reference": "ZZ99"}).json()["id"]      # a name a spreadsheet would run
    assert api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json={"client_id": c3, "title": "Year end 2026 - ZZ99", "period_start": "2025-04-06", "period_end": "2026-04-05"}).status_code == 201
    return base, jid, j2, api


def review_link(base, who="reviewer"): return f"{base}/review#token={M.KEYS.mint(seed.user_id(A, who))}"


def open_queue(page, base, who="reviewer"):
    page.goto(review_link(base, who)); page.wait_for_selector("ol#rows li[data-job]")


def selected(page):
    li = page.locator("ol#rows li[data-selected='true']")
    assert li.locator("button.rowbtn").get_attribute("aria-current") == "true", "the selected row is announced"
    return li.get_attribute("data-job")


def queue_rows(api):
    return api.get(f"/v1/tenants/{TA}/queue", headers=H()).json()["items"]


# ============================================================================================ the queue
@pytest.mark.parametrize("width", list(WIDTHS))
def test_the_queue_is_the_default_home_and_works_from_the_keyboard(rich, browser, width):
    base, jid, j2, api = rich
    ctx, net = guarded(browser, width, bypass=True)                           # bypass ONLY so axe can be injected; the CSP is tested below
    try:
        page = ctx.new_page()
        open_queue(page, base)
        assert "token=" not in page.url and page.url.endswith("/review#/queue"), "the sign-in token leaves the address bar"
        rows = queue_rows(api)
        ids = page.eval_on_selector_all("ol#rows li[data-job]", "els => els.map(e => e.dataset.job)")
        assert ids == [r["id"] for r in rows], "the list is in the API's order: severity, then due date"
        assert selected(page) == ids[0]
        assert page.locator("#preview h2").inner_text() == rows[0]["client"], "the preview shows the selected job"
        for name, n in (("not_delivered", 0), ("needs_decision", len(rows))):
            assert page.locator(f".lanes button[data-lane='{name}'] .n").inner_text() == str(n)
        axe(page, "review-queue", width); no_sideways(page)
        page.keyboard.press("j"); assert selected(page) == ids[1]
        page.keyboard.press("j"); page.keyboard.press("k"); assert selected(page) == ids[1]
        page.keyboard.press("k"); assert selected(page) == ids[0]
        page.keyboard.press("/"); assert page.evaluate("document.activeElement.id") == "q-search"
        page.keyboard.type("marlow")
        shown = page.eval_on_selector_all("ol#rows li[data-job]", "els => els.map(e => e.dataset.job)")
        assert j2 in shown and jid not in shown and all("Marlow" in r["client"] for r in rows if r["id"] in shown)
        page.keyboard.press("Escape")                                           # clears the search box and leaves it
        assert page.locator("ol#rows li[data-job]").count() == len(rows) and page.evaluate("document.activeElement.id") != "q-search"
        page.keyboard.press("1")                                                # lane 1: not delivered (empty here)
        page.wait_for_selector("text=No job matches these filters.")
        assert page.locator(".lanes button[data-lane='not_delivered']").get_attribute("aria-pressed") == "true"
        page.keyboard.press("0"); page.wait_for_selector(f"ol#rows li[data-job='{jid}']")
        page.keyboard.press("Enter"); page.wait_for_selector("text=Structured chase facts")
        assert re.search(r"#/job/[0-9a-f-]+/review$", page.url)
        page.keyboard.press("Escape"); page.wait_for_selector("ol#rows li[data-job]")
        page.keyboard.press("d"); page.wait_for_selector("h1:has-text('Chase draft')")
        assert net["blocked"] == [], net["blocked"]
    finally: ctx.close()


def test_the_only_bulk_action_is_an_export_and_nothing_can_be_sent_from_the_queue(rich, browser, tmp_path):
    base, jid, j2, api = rich
    ctx, net = guarded(browser, "desktop")
    try:
        page = ctx.new_page()
        open_queue(page, base)
        j3 = next(r["id"] for r in queue_rows(api) if r["client"] == FORMULA)
        for j in (jid, j2, j3): page.locator(f"li[data-job='{j}'] input[type=checkbox]").check()
        bulk = page.locator(".list-head .bulk button")
        assert bulk.count() == 1 and bulk.get_attribute("data-bulk") == "export" and bulk.inner_text() == "Export selected (3) as CSV"
        with page.expect_download() as dl: bulk.click()
        path = tmp_path / "q.csv"; dl.value.save_as(path)
        got = list(csv.DictReader(io.StringIO(path.read_text())))
        assert {r["client"] for r in got} == {r["client"] for r in queue_rows(api) if r["id"] in (jid, j2)} | {"'" + FORMULA}, "a formula is written as text"
        assert all(not re.match(r"[=+\-@]", v) for r in got for v in r.values()), "no cell can start a spreadsheet formula"
        labels = page.eval_on_selector_all("button, a", "els => els.map(e => (e.innerText || '').trim())")
        assert not [l for l in labels if re.match(r"(?i)^(send|approve)\b", l)], ("the queue has no send or approve control", labels)
        assert page.locator("[data-gmail='preview']").is_disabled(), "no approved message yet: Gmail is locked in the preview"
    finally: ctx.close()


# ============================================================================================ clients
@pytest.mark.parametrize("width", list(WIDTHS))
def test_clients_render_in_the_review_shell_not_the_old_staff_page(rich, browser, width):
    base, jid, j2, api = rich
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page(); open_queue(page, base)
        assert page.locator(".rail a[data-nav='clients']").get_attribute("href") == "#/clients"
        page.click(".rail a[data-nav='clients']"); page.wait_for_selector("#client-rows li[data-client]")
        assert page.url.startswith(base + "/review#/clients") and page.title() == product.NAME + ": review", "still the review shell"
        assert page.locator(".rail").count() == 1 and page.locator(".rail a[data-nav='clients']").get_attribute("aria-current") == "page"
        assert page.locator("table.board").count() == 0 and page.locator("text=Something missing").count() == 0, "not the M6 staff board"
        clients = api.get(f"/v1/tenants/{TA}/clients?limit=200", headers=H()).json()["items"]
        assert page.locator("#client-rows li[data-client]").count() == len(clients)
        first = page.locator("#client-rows li[data-client]").first.get_attribute("data-client")
        worst = next(r for r in queue_rows(api) if r["client_id"] == first)
        assert worst["exception"]["severity"] == min(r["exception"]["severity"] for r in queue_rows(api)), "the client needing attention first is listed first"
        page.click(f"#client-rows li[data-client='{MARLOW}'] a"); page.wait_for_selector(f"#client-detail li[data-job='{j2}']")
        assert page.url.endswith(f"#/clients/{MARLOW}")
        card = page.locator(f"#client-detail li[data-job='{j2}']")
        assert card.locator(".chip").inner_text() == "Wrong period" and "VAT due 7 May 2026 (derived)" in card.inner_text()
        assert page.locator("#client-detail h2.serif").inner_text() == "Marlow Plumbing Services [alder]" and "accounts@marlow.example.test" in page.locator("#client-detail").inner_text()
        axe(page, "review-clients", width); no_sideways(page)
        page.fill("#c-search", "quill"); assert page.locator("#client-rows li[data-client]").count() == 1 and page.evaluate("document.activeElement.id") == "c-search"
        page.fill("#c-search", "")
        page.click(f"#client-rows li[data-client='{MARLOW}'] a"); page.wait_for_selector(f"#client-detail li[data-job='{j2}']")
        page.locator(f"#client-detail li[data-job='{j2}'] a:has-text('Review evidence')").click(); page.wait_for_selector("text=Outside the requested quarter")
        page.goto(f"{base}/review#/queue"); page.wait_for_selector(f"ol#rows li[data-job='{j2}']")
        page.locator(f"ol#rows li[data-job='{j2}'] .rowbtn").click()
        assert page.locator("#preview a:has-text('Open client file')").get_attribute("href") == f"#/clients/{MARLOW}", "the queue's client file is the new page too"
        assert net["blocked"] == []
    finally: ctx.close()


def test_age_is_shown_as_days_in_the_current_state(env, rich, browser):
    base, jid, j2, api = rich
    from test_review_queue import shift
    doc = next(r for r in queue_rows(api) if r["id"] == j2)["exception"]["document"]
    shift(env, "uploads", doc, 6)
    ctx, _ = guarded(browser, "desktop")
    try:
        page = ctx.new_page(); open_queue(page, base)
        row = page.locator(f"ol#rows li[data-job='{j2}']")
        assert " · 6 days at this stage · " in row.locator(".l2").inner_text(), row.inner_text()
        assert " · new today · " in page.locator(f"ol#rows li[data-job='{jid}'] .l2").inner_text()
        row.locator(".rowbtn").click()
        assert page.locator("#preview [data-age]").inner_text().startswith("6 days in this state, since the document arrived (")
    finally: ctx.close()


def test_the_queue_card_names_the_file_whose_date_it_shows(env, rich, browser):
    """The card beside the queue shows the exception document's date; its "Source" must be that document, not the first file the item's
    explanation happens to mention (here the accepted invoice, which the explanation lists first)."""
    base, jid, j2, api = rich
    lines = ["ACME SUPPLIES LTD", "Invoice date: 14 February 2026", "Billed to: Marlow Plumbing Services", "Total due: £40.00"]
    assert api.post(f"/v1/tenants/{TA}/jobs/{j2}/uploads", params={"filename": "invoice-feb-2026.pdf"}, headers=H(), content=X.text_pdf([lines])).status_code == 202
    with FakeProvider() as fake:
        env.drain(); env.drain_extraction(fake.url)
    c = api.get(f"/v1/tenants/{TA}/jobs/{j2}/requirements", headers=H()).json()
    feb = next(u["id"] for u in api.get(f"/v1/tenants/{TA}/jobs/{j2}/uploads", headers=H()).json()["items"] if u["filename"] == "invoice-feb-2026.pdf")
    r = api.post(f"/v1/tenants/{TA}/jobs/{j2}/requirements/links", headers=H(),
                 json={"item_key": "purchase_invoices", "upload_id": feb, "action": "accept", "reason": "checked the invoice", "checklist_version": c["checklist_version"]})
    assert r.status_code == 200, r.text
    row = next(x for x in queue_rows(api) if x["id"] == j2)
    assert row["exception"]["code"] == "wrong_period" and row["exception"]["explanation"].startswith("Accepted so far: invoice-feb-2026.pdf."), row["exception"]
    assert row["exception"]["filename"] == "invoice-dec-2025.pdf", "the queue names the exception document's own file"
    ctx, _ = guarded(browser, "desktop")
    try:
        page = ctx.new_page(); open_queue(page, base)
        page.locator(f"ol#rows li[data-job='{j2}'] .rowbtn").click()
        page.wait_for_selector("#pv-box .compare")
        assert page.locator("#pv-box .compare .v.r").nth(1).inner_text() == "14 December 2025", "the date shown is the December invoice's"
        assert page.locator("#pv-box p.small.muted").inner_text().startswith("Source: invoice-dec-2025.pdf"), page.locator("#pv-box").inner_text()
    finally: ctx.close()


# ============================================================================================ evidence review
@pytest.mark.parametrize("width", list(WIDTHS))
def test_a_wrong_period_finding_is_confirmed_with_a_required_reason(rich, browser, width):
    base, jid, j2, api = rich
    row = next(r for r in queue_rows(api) if r["id"] == j2)
    assert row["exception"]["code"] == "wrong_period"
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        open_queue(page, base)
        page.goto(f"{base}/review#/job/{j2}/review"); page.wait_for_selector("text=Outside the requested quarter")
        assert page.locator(".pin .quote").inner_text() == "Invoice date: 14 December 2025", "the evidence is pinned as the document's own words"
        assert page.locator("text=This decision does not approve an email.").count() == 1
        facts = page.locator("section[aria-label='Structured chase facts']")
        assert facts.locator("dd.mono").inner_text() == f"checklist {row['checklist_version'][:12]} · item {row['exception']['item']}"
        assert facts.locator("text=Drafts use checklist facts only.").count() == 1
        bar = page.locator("section[aria-label='Finding'] .actionbar")             # UX P1.1: outcome labels; the rare or risky verbs quiet, apart from the primary
        assert [x.inner_text() for x in bar.locator(".quiet button").all()] == ["Dispute the date…", "Waive item…", "Not applicable…"]
        assert [x.inner_text() for x in bar.locator(".main button").all()] == ["Correct the date…", "Confirm and exclude document"]
        assert page.locator("section[aria-label='Finding'] [data-why]").inner_text() == "The invoice is dated 14 December 2025, 18 days before the quarter starts (1 January 2026)."
        page.wait_for_function("document.querySelector('.page-img img') !== null")
        axe(page, "review-evidence", width); no_sideways(page)
        page.click("[data-verb='confirm']")
        form = page.locator("section[aria-label='Finding'] form")
        before = api.get(f"/v1/tenants/{TA}/jobs/{j2}/requirements", headers=H()).json()["checklist_version"]
        form.locator("input").fill("no")                                           # too short: refused on screen, nothing written
        form.locator("button[type=submit]").click()
        assert form.locator("input").evaluate("e => e.required && !e.validity.valid"), "a reason of at least 3 characters is required"
        assert api.get(f"/v1/tenants/{TA}/jobs/{j2}/requirements", headers=H()).json()["checklist_version"] == before
        form.locator("input").fill("December 2025 invoice belongs to the previous quarter")
        form.locator("button[type=submit]").click()
        page.wait_for_selector("ol#rows li[data-job]"); page.wait_for_selector("text=Finding confirmed")
        c = api.get(f"/v1/tenants/{TA}/jobs/{j2}/requirements", headers=H()).json()
        assert c["checklist_version"] != before
        inv = next(i for i in c["items"] if i["key"] == row["exception"]["item"])
        assert not inv["candidates"] and inv["state"] == "missing", "the rejected document no longer counts; the item is chased"
        assert net["blocked"] == []
    finally: ctx.close()


def test_rejecting_an_out_of_period_finding_only_offers_a_correction(rich, browser):
    base, jid, j2, api = rich
    ctx, _ = guarded(browser, "desktop")
    try:
        page = ctx.new_page(); open_queue(page, base)
        page.goto(f"{base}/review#/job/{j2}/review"); page.wait_for_selector("text=Outside the requested quarter")
        page.click("[data-verb='reject']")
        form = page.locator("section[aria-label='Finding'] form")
        assert form.locator("text=A document dated outside the period is not accepted as it stands.").count() == 1
        assert form.locator("input[type=date]").input_value() == "2025-12-14", "the misread date can be corrected; it cannot be accepted as it is"
    finally: ctx.close()


def test_a_document_waiting_for_a_person_is_accepted_with_a_reason(rich, browser):
    base, jid, j2, api = rich
    ctx, _ = guarded(browser, "desktop")
    try:
        page = ctx.new_page(); open_queue(page, base)
        page.goto(f"{base}/review#/job/{jid}/review"); page.wait_for_selector("text=A person needs to check this document")
        bar = page.locator("section[aria-label='Finding'] .actionbar")
        assert [x.inner_text() for x in bar.locator(".quiet button").all()] == ["Reject document…", "Waive item…", "Not applicable…"]
        assert [x.inner_text() for x in bar.locator(".main button").all()] == ["Correct the date…", "Accept document…"]
        assert page.locator("section[aria-label='Finding'] [data-why]").inner_text().startswith("Nothing was flagged: every automatic check passed.")
        page.click("[data-verb='accept-document']")
        page.locator("section[aria-label='Finding'] form input").fill("checked bank, account and dates")
        page.locator("section[aria-label='Finding'] form button[type=submit]").click()
        page.wait_for_selector("text=Document accepted with your reason.")
        c = api.get(f"/v1/tenants/{TA}/jobs/{jid}/requirements", headers=H()).json()
        st = next(i for i in c["items"] if i["key"] == "bank_statements@main_current_account")
        assert len(st["evidence"]) == 1, st
    finally: ctx.close()


# ============================================================================================ chase draft
@pytest.mark.parametrize("width", list(WIDTHS))
def test_gmail_unlocks_only_for_the_exact_approved_message_and_locks_again_after_an_edit(rich, browser, width):
    base, jid, j2, api = rich
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page(); open_queue(page, base)
        page.goto(f"{base}/review#/job/{jid}/draft"); page.click("button:has-text('Make a draft from the checklist')")
        page.wait_for_selector("text=Message to approve")
        gmail = page.locator("[data-gmail='draft']")
        assert gmail.is_disabled(), "Gmail is locked before exact-message approval"
        body = page.locator(".msg .body").inner_text()
        assert HOSTILE not in body and "Statement date" not in body and "NORTHGATE" not in body, "no document text in the message"
        assert page.locator("#chain .notice").inner_text() == PROOF
        axe(page, "review-draft-pending", width); no_sideways(page)
        page.click("[data-verb='approve']"); page.wait_for_selector("h2:has-text('Approved message')")
        d = api.get(f"/v1/tenants/{TA}/jobs/{jid}/drafts", headers=H()).json()["items"][0]
        assert d["status"] == "approved"
        fp = page.locator("#chain .fp .mono")                                     # UX P1.2: the full fingerprint, grouped in fours for reading aloud
        assert fp.get_attribute("data-sha256") == d["message_sha256"] and fp.inner_text().replace(" ", "") == d["message_sha256"], "the proof chain shows the full fingerprint"
        gmail = page.locator("[data-gmail='draft']"); assert gmail.is_enabled()
        axe(page, "review-draft-approved", width); no_sideways(page)
        gmail.click(); page.wait_for_selector("a[data-ready='gmail']")
        a = page.locator("a[data-ready='gmail']")
        assert a.get_attribute("rel") == "noopener noreferrer" and a.get_attribute("target") == "_blank"
        assert decode_gmail(a.get_attribute("href")) == (d["recipient"], d["subject"], d["body"]), "exactly the approved message"
        page.wait_for_selector("#chain li:nth-child(3).done")
        assert "done" not in (page.locator("#chain li:nth-child(4)").get_attribute("class") or ""), "opened is not reported sent"
        page.wait_for_selector("h3:has-text('Did you send it?')")
        page.click("[data-verb='edit-draft']")
        page.fill(".msg form textarea", d["body"] + "\nWith thanks for your help.")
        page.click(".msg form button[type=submit]"); page.wait_for_selector("text=Message to approve")
        assert page.locator("[data-gmail='draft']").is_disabled(), "an edit invalidates the approval and locks Gmail again"
        assert "done" not in (page.locator("#chain li:nth-child(2)").get_attribute("class") or "")
        d2 = api.get(f"/v1/tenants/{TA}/jobs/{jid}/drafts", headers=H()).json()["items"][0]
        assert d2["version"] == 2 and d2["status"] == "awaiting_approval"
        assert len(net["gmail"]) == 0 and net["blocked"] == [], "nothing left the machine (the Gmail link was never followed)"
    finally: ctx.close()


def test_a_read_only_member_is_offered_no_decision(rich, browser):
    base, jid, j2, api = rich
    ctx, _ = guarded(browser, "desktop")
    try:
        page = ctx.new_page(); open_queue(page, base, "readonly")
        page.goto(f"{base}/review#/job/{j2}/review"); page.wait_for_selector("text=Outside the requested quarter")
        assert page.locator("section[aria-label='Finding'] button").count() == 0
        assert page.locator("text=You have read-only access").count() == 1
        page.goto(f"{base}/review#/job/{jid}/draft"); page.wait_for_selector("text=No current draft")
        assert page.locator("button:has-text('Make a draft from the checklist')").count() == 0
    finally: ctx.close()


# ============================================================================================ safety
def test_document_text_is_text_the_csp_holds_and_nothing_leaves_the_machine(env, rich, browser):
    base, jid, j2, api = rich
    r = env.client().get("/review")
    assert r.headers["content-security-policy"] == ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; font-src 'self'; connect-src 'self'; "
                                                     "form-action 'none'; frame-ancestors 'none'; base-uri 'none'")
    assert r.headers["x-robots-tag"] == "noindex, nofollow" and r.headers["referrer-policy"] == "no-referrer"
    ctx, net = guarded(browser, "desktop")
    seen = []
    try:
        page = ctx.new_page(); page.on("request", lambda q: seen.append(q.url))
        open_queue(page, base)
        page.goto(f"{base}/review#/job/{jid}/review"); page.wait_for_selector("text=Structured chase facts")
        assert page.locator(f"text={HOSTILE}").count() >= 1, "the hostile file name is shown, as text"
        assert page.locator("img[src=x]").count() == 0 and page.evaluate("window.__pwned === undefined")
        assert page.evaluate("""() => { const s = document.createElement('script'); s.textContent = 'window.__inline = 1'; document.body.append(s); return window.__inline === undefined; }""")
        page.evaluate("document.fonts.ready")
        fonts = page.evaluate("[...document.fonts].filter(f => f.status === 'loaded').map(f => f.family)")
        assert {"Plex Sans", "Source Serif"} <= {f.strip('"') for f in fonts}, fonts
        assert all(u.startswith(base) or u.startswith("blob:" + base) for u in seen), [u for u in seen if not u.startswith(base)]
        assert net["blocked"] == [] and net["gmail"] == []
    finally: ctx.close()


def test_the_review_screen_cannot_reach_a_send_endpoint_and_the_fonts_are_free():
    js = (ROOT / "src/api/static/review/app.js").read_text()
    assert "send-intents" not in js and "send-allowlist" not in js, "the review screen never queues a system send"
    assert re.findall(r'"/drafts/" \+ [a-z.]+ \+ "/([a-z-]+)"', js) and set(re.findall(r'"/drafts/" \+ [a-z.]+ \+ "/([a-z-]+)"', js)) <= {"approvals", "handoffs", "send-report", "versions", "proof-chain"}
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    fonts = ROOT / "src/api/static/review/fonts"
    for lic in ("ibm-plex-sans", "source-serif-4", "ibm-plex-mono"):
        assert "SIL OPEN FONT LICENSE" in (fonts / f"{lic}.LICENSE.txt").read_text().upper(), lic
    css = (ROOT / "src/api/static/review/app.css").read_text()
    assert not re.search(r"url\((?!\"?/review/static/fonts/)", css), "every url() in the stylesheet is a self-hosted font"
