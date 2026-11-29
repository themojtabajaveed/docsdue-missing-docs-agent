"""The public demo site (M10) in a real browser (Playwright Chromium) against the real app under uvicorn. Part of: make test-public-ui.

Checked at 390 px and 1280 px: the landing, pilot, privacy and error pages and the demo screens (queue, clients, evidence review, chase draft)
show the banner, have no serious or critical axe-core violation and do not scroll sideways; the demo can be explored by mouse and keyboard but
every state-changing control is disabled and labelled "Demo only: nothing is saved or sent", and the browser sends no request other than GET
while exploring; the pilot form's error summary, success page and failure state; the "waking up" message on a slow start; no cookie is set; and
nothing is requested from another origin. Screenshots and axe results go to MDA_BROWSER_OUT (make test-public-ui: artifacts/milestones/M10/browser/)."""
import itertools, json, os, pathlib, re, socket, threading, time
import pytest, uvicorn
import product
from public import app as P, pages
from public.settings import Settings
from test_staff_ui_browser import browser, axe, no_sideways                    # noqa: F401 (fixtures)
from test_handoff_ui_browser import guarded
from test_upload_page_browser import WIDTHS
OUT = pathlib.Path(os.environ["MDA_BROWSER_OUT"]) if os.environ.get("MDA_BROWSER_OUT") else None

ROOT = pathlib.Path(__file__).resolve().parents[1]
# The review screen's features (overdue marks, approved drafts and their proof chain, not-delivered chases, printing...) are tested on the M10
# demo's 20-job dataset, kept as a fixture: the live public demo now serves the hands-on sample cases instead, which do not contain those
# states (tests/test_sample_demo_browser.py tests the live demo). Same recording format, same public app, same screen.
LEGACY = ROOT / "tests" / "fixtures" / "m10_demo_snapshot"
SNAP = json.loads((LEGACY / "index.json").read_text())


class Store:
    def __init__(self): self.rows, self.fail = [], False
    def __call__(self, url, values, notice, per_day, total):
        if self.fail: raise RuntimeError("database unavailable (test)")
        self.rows.append(values); return "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def public():
    store = Store()
    ticks = itertools.count()
    settings = Settings(database_url="postgresql://fake.invalid/db", operator_name="Example Operator (test)", contact_email="privacy@example.test",
                        form_secret=b"b" * 32, pages_burst=5000, pages_per_minute=60000, per_ip_pilot_per_hour=100)
    app = P.create_public_app(settings, snapshot_dir=LEGACY, store=store, clock=lambda: time.time() + 5 * next(ticks))     # each reading 5 s later: never "too fast"
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(200):
        if srv.started: break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", store
    srv.should_exit = True; t.join(10)


def methods(ctx):
    seen = []
    ctx.on("request", lambda r: seen.append(r.method))
    return seen


@pytest.mark.parametrize("width", list(WIDTHS))
def test_the_public_pages_are_accessible_and_carry_the_banner(public, browser, width):
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)                     # bypass ONLY so axe can be injected; the CSP is asserted below
    try:
        page = ctx.new_page()
        for path, name, heading in (("/", "public-landing", "Know which client documents"), ("/pilot", "public-pilot", "Request a pilot"),
                                    ("/privacy", "public-privacy", "Privacy notice"), ("/no-such-page", "public-404", "Page not found")):
            r = page.goto(base + path)
            assert r.headers["content-security-policy"] == P.CSP
            page.wait_for_selector(f"h1:has-text('{heading}')")
            assert page.locator(".demo-banner").inner_text().startswith(pages.BANNER), path
            axe(page, name, width); no_sideways(page)
        page.goto(base + "/"); page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.className") == "skip", "the first Tab reaches the skip link"
        page.click("text=Try the demo"); page.wait_for_selector("ol#rows li[data-job]")
        assert ctx.cookies() == [], "no cookie is ever set"
        assert net["blocked"] == [] and net["gmail"] == [], "nothing was requested from another origin"
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_overdue_jobs_are_marked_overdue_in_words_and_no_other_job_is(public, browser, width):
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        late = {x["id"] for x in q if x["due_date"] and x["group"] != "complete" and x["due_date"] < SNAP["built_at"][:10]}
        marked = {li.get_attribute("data-job") for li in page.locator("ol#rows li[data-job]").all() if li.locator(".l2 .overdue").count()}
        assert late and marked == late, (late, marked)
        one = next(x for x in q if x["id"] in late)
        row = page.locator(f"ol#rows li[data-job='{one['id']}']")
        y, m, d = (int(v) for v in one["due_date"].split("-"))
        assert row.locator(".l2 .overdue").inner_text() == f"Overdue since {d} {pages.MONTHS[m - 1][:3]} {y}", row.inner_text()
        row.locator(".rowbtn").click()
        flag = page.locator("#preview [data-overdue]")
        assert flag.inner_text().startswith("Overdue: VAT was due " + pages.uk_date(one["due_date"]) + ", ") and flag.inner_text().endswith(" before this dataset's date.")
        ok_ = next(x for x in q if x["id"] not in late and x["group"] != "complete" and x["due_date"])
        page.locator(f"ol#rows li[data-job='{ok_['id']}'] .rowbtn").click()
        assert page.locator("#preview [data-overdue]").count() == 0 and page.locator("#preview [data-due-in]").inner_text().startswith("VAT due in ")
        assert net["blocked"] == []
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_every_finding_says_why_with_the_numbers_beside_its_document(public, browser, width):
    """UX P1.1: one sentence says why the document was flagged, with the dates and the day count; the item's documents are listed with a
    verdict each; the rare or risky verbs sit apart from the primary; the document is beside the finding on a laptop, after it on a phone."""
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        wp = next(x for x in q if x["exception"]["code"] == "wrong_period")
        page.goto(f"{base}/demo#/job/{wp['id']}/review"); page.wait_for_selector("[data-why]")
        why = page.locator("[data-why]").inner_text()
        assert re.fullmatch(r"The invoice is dated \d{1,2} [A-Z][a-z]+ \d{4}, \d+ days? before the quarter starts \(1 [A-Z][a-z]+ \d{4}\)\.", why), why
        assert page.locator(".doclist li[aria-current]").count() == 1 and "dated outside the period" in page.locator(".doclist").inner_text()
        quiet = [x.inner_text() for x in page.locator(".actionbar .quiet button").all()]
        main = [x.inner_text() for x in page.locator(".actionbar .main button").all()]
        assert quiet[0] == "Dispute the date…" and main[-1] == "Confirm and exclude document", (quiet, main)
        doc, find = page.locator(".review > .docpane").bounding_box(), page.locator(".review > .findcol").bounding_box()
        if WIDTHS[width]["width"] >= 1024: assert doc["x"] < find["x"] and abs(doc["y"] - find["y"]) < 2, "side by side, the document on the left"
        else: assert find["y"] < doc["y"], "on a phone the finding comes first, then its document"
        assert net["blocked"] == []
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_every_job_shows_its_proof_chain_in_one_line_and_the_draft_says_where_it_stands(public, browser, width):
    """UX P1.2: the queue's detail shows the latest draft's proof chain in one line (drafted, approved, opened in Gmail, reported), with who
    and when once the chain has loaded; a job with no draft says so; the draft page opens with one sentence on where the message stands."""
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        T = SNAP["tenant_id"]; q = SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]["items"]
        w = next(x for x in q if x["latest_draft"] and x["latest_draft"]["handoff"]["outcome"] == "sent_changed")
        ch = SNAP["responses"][f"/v1/tenants/{T}/drafts/{w['latest_draft']['id']}/proof-chain"]["json"]
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        page.locator(f"ol#rows li[data-job='{w['id']}'] .rowbtn").click()
        line = page.locator(f"#preview ol.chainline[data-chainline='{w['latest_draft']['id']}']")
        page.wait_for_function("document.querySelector('#preview ol.chainline li .d') && document.querySelectorAll('#preview ol.chainline li.done').length === 4")
        steps = [li.inner_text() for li in line.locator("li").all()]
        assert [s.split(" (done)")[0].split("\n")[0] for s in steps] == ["Drafted", "Approved", "Opened in Gmail", "Reported sent with changes"], steps
        assert all("Reviewer Alder," in s for s in steps), "who, once the chain has loaded"
        none = next(x for x in q if not x["latest_draft"])
        page.locator(f"ol#rows li[data-job='{none['id']}'] .rowbtn").click()
        assert page.locator("#preview [data-chainline='none']").inner_text().startswith("No chase drafted yet.")
        ready = next(x for x in q if x["lane"] == "ready_to_send" and not x["latest_draft"]["handoff"]["opened_count"])
        page.goto(f"{base}/demo#/job/{ready['id']}/draft"); page.wait_for_selector("[data-status-sentence]")
        assert re.fullmatch(r"Approved by Reviewer Alder on \d{1,2} [A-Z][a-z]+ \d{4} at \d\d:\d\d\. Not opened in Gmail yet\.", page.locator("[data-status-sentence]").inner_text())
        assert ch["steps"][1]["done"] and net["blocked"] == []
    finally: ctx.close()


def big_queue(n=600):
    """The demo's queue answer with n jobs (copies of the 20 fictional ones, renamed), to measure the list at a busy practice's size."""
    qa = json.loads(json.dumps(SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]))
    base = qa["items"]; items = []
    for k in range(n):
        r = json.loads(json.dumps(base[k % len(base)])); r["id"] = f"00000000-0000-4000-8000-{k:012d}"; r["client"] = f"{r['client']} {k:03d}"
        r["title"] = r["title"].split(" - ")[0] + " - " + r["client"]; items.append(r)
    qa["items"] = items
    return qa


def test_moving_through_600_jobs_stays_instant_and_changes_two_rows_not_the_list(public, browser):
    """UX P1.3: J and K change two rows and the detail, never the whole list, so a keypress stays well under the 100 ms that reads as
    instant, even with 600 jobs listed. The time is measured in the page and recorded."""
    base, _ = public
    ctx, net = guarded(browser, "desktop", bypass=True)
    try:
        page = ctx.new_page()
        page.route("**/v1/tenants/*/queue", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(big_queue())))
        page.goto(base + "/demo"); page.wait_for_function("document.querySelectorAll('ol#rows li[data-job]').length === 600")
        page.evaluate("window.__first = document.querySelector('ol#rows').children[3]")
        t = page.evaluate("""() => { const out = []; for (let n = 0; n < 40; n++) { const t0 = performance.now();
            document.body.dispatchEvent(new KeyboardEvent("keydown", { key: "j", bubbles: true })); out.push(performance.now() - t0); }
            out.sort((a, b) => a - b); return { median: out[20], p90: out[36], max: out[39] }; }""")
        assert page.evaluate("document.querySelector('ol#rows').children[3] === window.__first"), "the rows are the same elements: nothing was rebuilt"
        assert page.locator("ol#rows li[data-selected='true']").count() == 1 and page.locator("ol#rows li[data-selected='true']").get_attribute("data-job").endswith("000000000040")
        assert t["median"] < 16 and t["p90"] < 50, f"a keypress at 600 jobs: {t}"
        if OUT: (OUT / "keypress_600_jobs.json").write_text(json.dumps({"jobs": 600, "keypresses": 40, "ms": t}, indent=1))
        assert net["blocked"] == []
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_keyboard_first_palette_and_sheet_and_single_keys_can_be_turned_off(public, browser, width):
    """UX P1.4 and WCAG 2.1.4 (Character Key Shortcuts, Level A): Ctrl K opens a real dialog that finds any job, client or action and runs
    it; ? opens the list of keys; single-key shortcuts can be turned off (and stay off after a reload) while Ctrl K, Esc, Enter and the
    arrows keep working; G then C goes to clients; A on a draft moves to Approve and never approves."""
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    seen = methods(ctx)
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        target = next(x for x in q if x["exception"]["code"] == "wrong_client")
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        sel = lambda: page.locator("ol#rows li[data-selected='true']").get_attribute("data-job")
        page.keyboard.press("Control+k"); page.wait_for_selector("dialog#palette[open]")
        assert page.evaluate("document.activeElement.id") == "palette-input"
        page.keyboard.type(target["client"][:8].lower())
        first = page.locator("#palette li[role=option]").first
        assert target["client"] in first.inner_text() and first.get_attribute("aria-selected") == "true"
        axe(page, "demo-palette", width)
        page.keyboard.press("Enter"); page.wait_for_url(f"**#/job/{target['id']}/review"); page.wait_for_selector("[data-why]")
        assert page.locator("dialog#palette[open]").count() == 0
        page.keyboard.press("Escape"); page.wait_for_selector("ol#rows li[data-job]")
        page.keyboard.press("?"); page.wait_for_selector("dialog#keys[open]")
        axe(page, "demo-keys", width)
        page.locator("[data-single-switch]").click()
        assert page.locator("[data-single-switch]").get_attribute("aria-pressed") == "false"
        page.keyboard.press("Escape"); assert page.locator("dialog#keys[open]").count() == 0
        before = sel(); page.keyboard.press("j"); assert sel() == before, "J does nothing while single-key shortcuts are off"
        assert "Single-key shortcuts are off." in page.locator("#keys-hint").inner_text()
        page.reload(); page.wait_for_selector("ol#rows li[data-job]")
        before = sel(); page.keyboard.press("j"); assert sel() == before, "and they stay off after a reload"
        page.locator(f"ol#rows li[data-selected='true'] .rowbtn").focus(); page.keyboard.press("ArrowDown"); assert sel() != before, "the arrows in the list stay on"
        page.keyboard.press("Control+k"); page.wait_for_selector("dialog#palette[open]")
        page.keyboard.type("turn single"); page.keyboard.press("Enter")
        assert page.locator("dialog#palette[open]").count() == 0 and "Single-key shortcuts are on." in page.locator("#status").inner_text()
        page.locator("main").focus(); before = sel(); page.keyboard.press("j"); assert sel() != before, "J moves again"
        page.keyboard.press("g"); page.keyboard.press("c"); page.wait_for_url("**#/clients"); page.wait_for_selector("#client-rows li[data-client]")
        ready = next(x for x in q if x["lane"] == "ready_to_send")
        page.goto(f"{base}/demo#/job/{ready['id']}/draft"); page.wait_for_selector("[data-status-sentence]")
        page.locator("main").focus(); page.keyboard.press("a")
        assert "Demo only: nothing is saved or sent." in page.locator("#status").inner_text(), "in the demo A says so; it approves nothing"
        assert set(seen) == {"GET"} and net["blocked"] == [] and ctx.cookies() == []
    finally: ctx.close()


def queue_where(keep):
    """The demo's queue answer with only the jobs keep() accepts, and the lane counts to match (to show the queue's end states)."""
    qa = json.loads(json.dumps(SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]))
    qa["items"] = [r for r in qa["items"] if keep(r)]
    qa["counts"] = {g: sum(1 for r in qa["items"] if (r["lane"] or r["group"]) == g) for g in qa["counts"]}
    return qa


@pytest.mark.parametrize("width", list(WIDTHS))
def test_the_queue_says_when_it_is_done_and_every_row_reads_its_deadline(public, browser, width):
    """UX P1.5: each row says its deadline with the days left (or that it is overdue) and how long the job has been at this stage; with
    nothing needing a person the queue says so, with what is waiting and the next deadline; an empty filter offers the way back."""
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        soon = next(x for x in q if x["group"] != "complete" and x["due_date"] > SNAP["built_at"][:10])
        l2 = page.locator(f"ol#rows li[data-job='{soon['id']}'] .l2").inner_text()
        assert re.search(r"· due \d{1,2} [A-Z][a-z]{2} \d{4} \(\d+ days?\) · (new today|\d+ days? at this stage) · ", l2), l2
        assert page.locator(".donefornow").count() == 0, "jobs need a person, so the queue is not done"
        stray = page.evaluate("() => { const w = document.createTreeWalker(document.getElementById('main'), NodeFilter.SHOW_TEXT); const out = [];"
                              " while (w.nextNode()) if (/^(null|undefined)$/.test(w.currentNode.nodeValue.trim())) out.push(w.currentNode.parentElement.className); return out; }")
        assert stray == [], f"a missing block printed as text: {stray}"
        page.fill("#q-search", "zzz-nothing"); page.wait_for_selector("text=No job matches these filters.")
        page.locator("ol#rows li.empty button").click(); page.wait_for_function("document.querySelectorAll('ol#rows li[data-job]').length === 20")
        page.route("**/v1/tenants/*/queue", lambda route: route.fulfill(status=200, content_type="application/json",
                   body=json.dumps(queue_where(lambda r: r["lane"] not in ("needs_decision", "not_delivered")))))
        page.reload(); page.wait_for_selector(".donefornow[data-done='now']")
        done = page.locator(".donefornow").inner_text()
        assert done.startswith("Nothing needs a decision.") and "ready to send" in done and "next deadline" in done, done
        axe(page, "demo-queue-done", width)
        page.unroute("**/v1/tenants/*/queue")
        page.route("**/v1/tenants/*/queue", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps(queue_where(lambda r: False))))
        page.reload(); page.wait_for_selector(".donefornow[data-done='empty']")
        assert page.locator(".donefornow").inner_text().startswith("No jobs yet.")
        assert net["blocked"] == []
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_failures_say_what_happened_whether_anything_was_lost_and_what_to_do(public, browser, width):
    """UX P1.6: a job outside the demo dataset says so; a server error says what happened, that nothing is lost, and offers Try again
    (which works once the server answers); going offline is announced, and the screen refreshes when the connection is back."""
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        page.goto(base + "/demo#/job/00000000-0000-4000-8000-000000000999/review"); page.wait_for_selector("[data-problem='not-in-demo']")
        assert "This job is not in the demo dataset." in page.locator(".problem").inner_text()
        axe(page, "demo-not-in-demo", width)
        page.route("**/v1/tenants/*/jobs/*", lambda route: route.fulfill(status=500, content_type="application/json", body='{"error": "internal_error"}'))
        page.goto(f"{base}/demo#/job/{q[0]['id']}/review"); page.wait_for_selector("[data-problem='error']")
        txt = page.locator(".problem").inner_text()
        assert "The server could not answer this time (error 500)." in txt and "Nothing in the demo is saved, so nothing is lost." in txt, txt
        page.unroute("**/v1/tenants/*/jobs/*")
        page.locator(".problem button:has-text('Try again')").click(); page.wait_for_selector("[data-why], section[aria-label='Finding']")
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        ctx.set_offline(True); page.wait_for_selector("#status p.offline")
        assert "You are offline." in page.locator("#status").inner_text()
        ctx.set_offline(False); page.wait_for_selector("text=Back online.")
        assert net["blocked"] == []
    finally: ctx.close()


def test_wcag_22_aa_targets_reflow_forced_colours_landmarks_and_text_size(public, browser):
    """UX P1.7: row checkboxes have a target of at least 24 x 24 px (2.5.8); the demo reflows at 320 px with no sideways scroll (1.4.10);
    the selected row stays visible in a Windows contrast theme (box-shadows are dropped there); every part of the page sits in a landmark;
    and the review screen's text size follows the browser's setting instead of a fixed 14 px."""
    from test_staff_ui_browser import axe_source
    base, _ = public
    assert re.search(r"html \{ font: 87\.5%/", (ROOT / "src/api/static/review/app.css").read_text()), "the root size is relative, so the reader's setting applies"
    ctx = browser.new_context(viewport={"width": 320, "height": 700}, bypass_csp=True)
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        for path in ("/demo", f"/demo#/job/{q[0]['id']}/review", "/"):
            page.goto(base + path); page.wait_for_timeout(400); no_sideways(page)
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        box = page.locator("ol#rows li[data-job] label.pick").first.bounding_box()
        assert box["width"] >= 24 and box["height"] >= 24, box
        for path in ("/", "/demo"):
            page.goto(base + path); page.wait_for_timeout(400); page.add_script_tag(content=axe_source())
            res = page.evaluate("async () => await axe.run(document, {runOnly: ['region', 'target-size'], resultTypes: ['violations']})")
            assert res["violations"] == [], (path, [v["id"] for v in res["violations"]])
        page.emulate_media(forced_colors="active"); page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-selected='true']")
        assert page.evaluate("getComputedStyle(document.querySelector('ol#rows li[data-selected=\"true\"]')).outlineStyle") != "none"
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_on_a_phone_the_tabs_and_the_decision_sit_in_the_thumb_zone(public, browser, width):
    """UX P2.3 (R11): at 390 px the four sections are a tab bar fixed to the bottom of the screen, each tab at least 48 px tall; on a job page
    the decision (primary and secondary) sticks just above it while the finding scrolls, with the primary full width and bottom-most, and
    the rare or risky verbs stay in the card. Keyboard focus is never left under either bar (2.4.11). On a wide screen the rail stays left."""
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        wp = next(x["id"] for x in q if x["exception"]["code"] == "wrong_period")
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        rail = page.evaluate("() => { const r = document.querySelector('.rail').getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, h: r.height,"
                             " vh: innerHeight, tabs: [...document.querySelectorAll('.rail a')].map(a => a.getBoundingClientRect().height)}; }")
        if width == "desktop":
            assert rail["left"] == 0 and rail["top"] <= 120 and rail["h"] > 600, rail          # under the banner and the demo controls
            assert page.evaluate("getComputedStyle(document.querySelector('section[aria-label=\"Selected job\"]') || document.body).position") != "sticky"
            return
        assert abs(rail["bottom"] - rail["vh"]) < 1 and rail["top"] > rail["vh"] / 2, ("the tab bar sits at the bottom", rail)
        assert len(rail["tabs"]) == 4 and min(rail["tabs"]) >= 48, rail
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)"); page.wait_for_timeout(100)
        assert page.evaluate("document.querySelector('.foot').getBoundingClientRect().bottom <= document.querySelector('.rail').getBoundingClientRect().top + 1"), \
            "the page ends above the tab bar, never under it"
        page.set_viewport_size({"width": 390, "height": 640})                     # a shorter phone, so the finding runs past the bottom of the screen
        page.goto(f"{base}/demo#/job/{wp}/review"); page.wait_for_selector("section[aria-label='Finding'] .actionbar .main .primary")
        page.evaluate("window.scrollTo(0, 0)"); page.wait_for_timeout(100)
        bar = page.evaluate("""() => { const b = (s) => { const r = document.querySelector(s).getBoundingClientRect(); return {top: r.top, bottom: r.bottom, left: r.left, right: r.right, h: r.height}; };
            return {main: b('.actionbar .main'), primary: b('.actionbar .main .primary'), rail: b('.rail'), quiet: b('.actionbar .quiet'),
                    kids: [...document.querySelectorAll('.actionbar .main > *')].map(e => ({text: e.innerText, top: e.getBoundingClientRect().top, h: e.getBoundingClientRect().height}))}; }""")
        assert abs(bar["main"]["bottom"] - bar["rail"]["top"]) < 1.5, ("the decision is held just above the tab bar", bar)
        assert page.evaluate("[getComputedStyle(document.querySelector('.actionbar .main')).position, getComputedStyle(document.querySelector('.actionbar .quiet')).position]") \
            == ["sticky", "static"], "only the decision is held; the rare or risky verbs stay in the card"
        assert bar["quiet"]["bottom"] > bar["main"]["bottom"] + 40, ("held: the decision shows while the verbs before it still run below the screen", bar)
        assert bar["kids"][-1]["text"] == "Confirm and exclude document" and all(k["top"] < bar["primary"]["top"] for k in bar["kids"][:-1]), bar["kids"]
        assert all(k["h"] >= 48 for k in bar["kids"]) and bar["primary"]["right"] - bar["primary"]["left"] >= bar["main"]["right"] - bar["main"]["left"] - 40, bar
        page.evaluate("window.scrollTo(0, 0); document.activeElement && document.activeElement.blur()")
        for _ in range(40):                                                       # 2.4.11: Tab never leaves focus entirely under a bar
            page.keyboard.press("Tab")
            hid = page.evaluate("""() => { const el = document.activeElement; if (!el || el === document.body) return false; if (el.closest('.rail, .actionbar .main')) return false;
                const r = el.getBoundingClientRect(); const pts = [[r.left + r.width / 2, r.top + r.height / 2], [r.left + 2, r.top + 2], [r.right - 2, r.bottom - 2]];
                return !pts.some(([x, y]) => { const hit = document.elementFromPoint(x, y); return hit && (hit === el || el.contains(hit) || hit.contains(el)); }) && (el.innerText || el.getAttribute('aria-label') || el.tagName); }""")
            assert not hid, f"focus is hidden behind a bar: {hid}"
        no_sideways(page)
        axe(page, "demo-review-phone-bars", width)
        assert net["blocked"] == []
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_undo_is_offered_for_local_actions_only_and_never_for_a_decision(public, browser, width):
    """UX P2.4 (R8, C-4): clearing the search (Esc), the lane (0) or every filter ("Show every job") offers Undo in a toast for 10 seconds,
    held while the pointer is on it. Undo puts back exactly what was cleared and focus where it was. Leaving the screen drops the offer.
    No decision is ever undone this way: every undoable action is screen state, and none of them calls the API."""
    from test_staff_ui_browser import axe_source
    js = (ROOT / "src/api/static/review/app.js").read_text()
    calls = [ln for ln in js.splitlines() if "undoable(" in ln and "function undoable" not in ln]
    assert len(calls) == 3 and not any("api(" in ln or "act(" in ln for ln in calls), calls
    assert "const filtersBack = (f, focus) => async () => {" in js and "api(" not in js.split("const filtersBack")[1].split("\n  function keysHint")[0]
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page(); page.clock.install()
        toast = page.locator("#toast")
        rows = lambda: page.locator("ol#rows li[data-job]").count()
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        assert toast.count() == 1 and toast.get_attribute("role") == "status" and toast.inner_text() == "", "the live region is there, empty, from the start"
        page.fill("#q-search", "Harrowgate"); page.wait_for_function("document.querySelectorAll('ol#rows li[data-job]').length === 1")
        page.press("#q-search", "Escape"); assert rows() == 20
        assert toast.inner_text().startswith("Search cleared.") and toast.locator("button[data-undo]").inner_text() == "Undo"
        box = toast.bounding_box(); vw = page.viewport_size
        assert abs(box["x"] + box["width"] / 2 - vw["width"] / 2) < 2, "bottom centre"
        rail = page.locator(".rail").bounding_box()
        if width == "phone": assert box["y"] + box["height"] <= rail["y"], "clear of the tab bar"
        toast.locator("button[data-undo]").click()
        page.wait_for_function("document.querySelectorAll('ol#rows li[data-job]').length === 1")
        assert page.input_value("#q-search") == "Harrowgate" and page.evaluate("document.activeElement.id") == "q-search" and toast.inner_text() == ""
        page.press("#q-search", "Escape"); page.locator("main").focus()
        page.keyboard.press("1"); page.keyboard.press("0")                       # a lane, then every lane
        assert toast.inner_text().startswith("Every lane is shown.")
        page.clock.run_for(9000); assert toast.inner_text() != ""
        toast.hover(); page.clock.run_for(5000); assert toast.inner_text() != "", "held while the pointer is on it"
        page.mouse.move(5, 5); page.clock.run_for(10500); assert toast.inner_text() == "", "gone after 10 seconds"
        assert page.locator(".lanes button[aria-pressed='true']").count() == 0, "an expired offer changes nothing"
        page.fill("#q-search", "zzz-nothing"); page.wait_for_selector("text=No job matches these filters.")
        page.locator("ol#rows li.empty button").click(); page.wait_for_function("document.querySelectorAll('ol#rows li[data-job]').length === 20")
        assert toast.inner_text().startswith("Filters cleared")
        page.add_script_tag(content=axe_source())
        res = page.evaluate("async () => await axe.run(document, {runOnly: ['region', 'color-contrast', 'target-size'], resultTypes: ['violations']})")
        assert res["violations"] == [], [v["id"] for v in res["violations"]]
        page.keyboard.press("Control+k"); page.fill("#palette-input", "undo"); page.keyboard.press("Enter")
        page.wait_for_selector("text=No job matches these filters.")
        assert page.input_value("#q-search") == "zzz-nothing" and toast.inner_text() == "", "the palette offers the same undo"
        page.locator("ol#rows li.empty button").click(); assert toast.inner_text() != ""
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        page.goto(f"{base}/demo#/job/{q[0]['id']}/review"); page.wait_for_selector("section[aria-label='Finding']")
        assert toast.inner_text() == "", "an undo only restores the screen it was made on"
        assert net["blocked"] == []
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_each_line_of_a_draft_names_the_checklist_item_it_came_from(public, browser, width):
    """UX P2.5 (R7, M3): a chase draft is built from checklist facts only, one line per missing item, so each such line names its item by
    the checklist's own label: in the margin on a wide screen, under the line on a phone. The labels are drawn by CSS, so the message's
    text (what is approved, fingerprinted and copied) is exactly the draft's body, character for character. A line a person changed
    matches no item, and says so."""
    base, _ = public
    T = SNAP["tenant_id"]
    q = SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]["items"]
    r = next(x for x in q if x["lane"] == "ready_to_send")
    d = SNAP["responses"][f"/v1/tenants/{T}/jobs/{r['id']}/drafts"]["json"]["items"][0]
    labels = {i["key"]: i["label"] for i in SNAP["responses"][f"/v1/tenants/{T}/jobs/{r['id']}/requirements"]["json"]["items"]}
    ctx, net = guarded(browser, width, bypass=True)
    try:
        page = ctx.new_page()
        page.goto(f"{base}/demo#/job/{r['id']}/draft"); page.wait_for_selector("#chain .steps")
        got = page.evaluate("""() => { const b = document.querySelector('.msg .body');
            return {text: b.textContent, inner: b.innerText, lines: [...b.querySelectorAll('.ln[data-from]')].map(e => { const a = getComputedStyle(e, '::after'), r = e.getBoundingClientRect();
              return {text: e.textContent, from: e.dataset.from, matched: e.dataset.matched, after: a.content, pos: a.position, right: r.right}; })}; }""")
        assert got["text"] == d["body"], "the message on screen is exactly the draft's body"
        assert got["inner"].replace("\n", "") == d["body"].replace("\n", ""), "the labels are not part of the message's text"
        assert [x["from"] for x in got["lines"]] == ["From checklist item: " + labels[i["key"]] for i in d["items"]], got["lines"]
        assert all(x["matched"] == "true" and x["from"] in x["after"] for x in got["lines"]), got["lines"]
        assert {x["pos"] for x in got["lines"]} == ({"absolute"} if width == "desktop" else {"static"}), "in the margin on a wide screen, under the line on a phone"
        no_sideways(page); axe(page, "demo-draft-sourced", width)
        changed = dict(d, body=d["body"].replace("- " + d["items"][0]["request"][0].upper() + d["items"][0]["request"][1:], "- Any invoices you can find", 1))
        page.route(f"**/v1/tenants/*/jobs/{r['id']}/drafts", lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [changed]})))
        page.reload(); page.wait_for_selector("#chain .steps")
        first = page.locator(".msg .body .ln[data-from]").first
        assert first.inner_text() == "- Any invoices you can find" and first.get_attribute("data-matched") == "false"
        assert first.get_attribute("data-from") == "Matches no checklist item: written or changed by a person"
        assert net["blocked"] == []
    finally: ctx.close()


def test_a_chase_draft_prints_with_its_proof_chain_and_the_demo_label(public, browser):
    """UX P2.2: printed (or saved as PDF for the client file), a draft keeps the message, the proof chain with the full fingerprint and the
    demo's truth label, and drops the navigation and buttons."""
    base, _ = public
    ctx, net = guarded(browser, "desktop", bypass=True)
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        ready = next(x for x in q if x["lane"] == "ready_to_send")
        page.goto(f"{base}/demo#/job/{ready['id']}/draft"); page.wait_for_selector("#chain .fp")
        page.emulate_media(media="print")
        shown = lambda sel: page.evaluate(f"(() => {{ const e = document.querySelector({json.dumps(sel)}); return !!e && getComputedStyle(e).display !== 'none'; }})()")
        assert not shown(".rail") and not shown("section.msg .buttons") and shown(".demo-banner") and shown("#chain") and shown(".fp .mono")
        pdf = page.pdf(format="A4")
        assert pdf[:5] == b"%PDF-" and len(pdf) > 10_000
        if OUT: (OUT / "draft-print.pdf").write_bytes(pdf)
        assert net["blocked"] == []
    finally: ctx.close()


@pytest.mark.parametrize("width", list(WIDTHS))
def test_the_demo_can_be_explored_but_every_action_is_off(public, browser, width):
    base, _ = public
    ctx, net = guarded(browser, width, bypass=True)
    seen = methods(ctx)
    try:
        page = ctx.new_page()
        page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        assert page.locator("ol#rows li[data-job]").count() == 20 and page.title() == f"{product.NAME} demo: review queue"
        banner = page.locator(".demo-banner").inner_text()
        assert banner == pages.DEMO_BANNER and pages.uk_date(SNAP["built_at"]) in page.locator(".demo-tools").inner_text()
        assert page.locator("#me").inner_text() == "DV"
        first = page.locator("ol#rows li[data-selected='true']").get_attribute("data-job")
        page.keyboard.press("j"); assert page.locator("ol#rows li[data-selected='true']").get_attribute("data-job") != first, "J moves"
        assert page.locator("[data-gmail='preview']").is_disabled()
        axe(page, "demo-queue", width); no_sideways(page)
        page.click(".rail a[data-nav='clients']"); page.wait_for_selector("#client-rows li[data-client]")
        assert page.locator("#client-detail a[href^='/staff']").count() == 0, "no link to a staff screen the public site does not have"
        axe(page, "demo-clients", width); no_sideways(page)
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        wp = next(x for x in q if x["exception"]["code"] == "wrong_period")
        page.goto(f"{base}/demo#/job/{wp['id']}/review"); page.wait_for_selector("text=Outside the requested quarter")
        finding = page.locator("section[aria-label='Finding']")
        assert finding.locator("button").count() >= 3 and all(b.is_disabled() for b in finding.locator("button").all())
        assert finding.locator(".demo-note").inner_text().startswith("Demo only: nothing is saved or sent.")
        assert page.locator(".pin .quote").count() == 1, "the evidence is still shown"
        axe(page, "demo-review", width); no_sideways(page)
        nd = next(x for x in q if x["lane"] == "not_delivered")
        page.goto(f"{base}/demo#/job/{nd['id']}/draft"); page.wait_for_selector("h2:has-text('Approved message')")
        card = page.locator("section.msg")
        assert card.locator("button").count() >= 4 and all(b.is_disabled() for b in card.locator("button").all())
        assert page.locator("[data-gmail='draft']").is_disabled() and page.locator("a[data-ready]").count() == 0, "Gmail can never open from the demo"
        assert re.fullmatch(r"([0-9a-f]{4} ){15}[0-9a-f]{4}", page.locator("#chain .fp .mono").inner_text()) and "Opening Gmail is not proof of sending." in page.locator("#chain").inner_text()
        page.locator("[data-gmail='draft']").click(force=True)                 # a forced click on a disabled button does nothing
        assert page.locator("a[data-ready]").count() == 0
        axe(page, "demo-draft", width); no_sideways(page)
        assert set(seen) == {"GET"}, f"exploring the demo sent only GET requests: {sorted(set(seen))}"
        assert net["blocked"] == [] and net["gmail"] == [] and ctx.cookies() == []
    finally: ctx.close()


def test_the_pilot_form_shows_errors_success_and_failure(public, browser):
    base, store = public
    ctx, net = guarded(browser, "desktop", bypass=True)
    try:
        page = ctx.new_page()
        page.goto(base + "/pilot"); page.click("button:has-text('Send request')")
        page.wait_for_selector("text=Please check the form.")
        assert page.locator("#name[aria-invalid='true']").count() == 1 and page.locator(".flag a[href='#email']").count() == 1
        axe(page, "public-pilot-errors", "desktop")
        page.fill("#name", "Ada Lovelace"); page.fill("#firm", "Lovelace & Co"); page.fill("#email", "ada@lovelace.example.test")
        page.fill("#message", "<script>window.__pwned=1</script>"); page.check("#consent")
        page.click("button:has-text('Send request')"); page.wait_for_selector("text=Your request has been saved.")
        assert page.url == base + "/pilot/thanks" and store.rows[-1]["name"] == "Ada Lovelace" and page.evaluate("window.__pwned === undefined")
        axe(page, "public-pilot-thanks", "desktop")
        store.fail = True
        page.goto(base + "/pilot")
        page.fill("#name", "Ada"); page.fill("#firm", "Co"); page.fill("#email", "ada@x.example.test"); page.check("#consent")
        page.click("button:has-text('Send request')"); page.wait_for_selector("text=We could not save your request. Nothing was saved.")
        assert page.locator("#name").input_value() == "Ada", "what they typed is kept so they can try again"
        axe(page, "public-pilot-failure", "desktop")
        assert ctx.cookies() == [] and net["blocked"] == []
    finally: ctx.close()


def test_a_slow_start_says_the_demo_is_waking_up(public, browser):
    base, _ = public
    ctx, _ = guarded(browser, "desktop")
    held = []
    try:
        page = ctx.new_page()
        page.route("**/v1/me", lambda route: held.append(route))
        page.goto(base + "/demo", wait_until="domcontentloaded")
        page.wait_for_selector("text=Waking up the demo server, this can take about a minute", timeout=10_000)
        held[0].continue_()
        page.wait_for_selector("ol#rows li[data-job]")
        assert "Waking up" not in page.locator("#status").inner_text()
    finally: ctx.close()
