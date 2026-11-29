"""The public site's legal pages and storage promises in a real browser (Playwright Chromium) against the real app under uvicorn. Part of:
make test-compliance-ui.

Checked at 390 px and 1280 px: each legal page shows the banner, its heading, the work-in-progress banner and the footer's business line,
does not scroll sideways, and has no axe-core violation of the WCAG 2.0, 2.1 or 2.2 A and AA rules. Across every public page and the demo's
screens: no cookie, no session storage, IndexedDB or Cache Storage, no request to another origin, and nothing in local storage until a
visitor uses the demo's shortcut switch, which then keeps exactly one entry: what the cookies page says. Writes screenshots and the axe results when MDA_COMPLIANCE_OUT is set (make test-compliance-ui: artifacts/compliance/browser/)."""
import itertools, json, os, pathlib, re, socket, threading, time
import pytest, uvicorn
from public import app as P, business, pages
from public.settings import Settings
from test_staff_ui_browser import browser, no_sideways                     # noqa: F401 (fixture)
from test_handoff_ui_browser import guarded
from test_upload_page_browser import axe_source, WIDTHS

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAP = json.loads((ROOT / "src/public/demo_snapshot/index.json").read_text())
OUT = pathlib.Path(os.environ["MDA_COMPLIANCE_OUT"]) if os.environ.get("MDA_COMPLIANCE_OUT") else None
LEGAL = {"/privacy": "Privacy notice", "/terms": "Terms of use", "/cookies": "Cookies", "/refunds": "Refunds", "/accessibility": "Accessibility"}
WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa"]
RESULTS = []


class Store:
    def __init__(self): self.rows = []
    def __call__(self, url, values, notice, per_day, total): self.rows.append(values); return "00000000-0000-4000-8000-000000000001"


@pytest.fixture(scope="module")
def site():
    ticks = itertools.count()
    settings = Settings(database_url="postgresql://fake.invalid/db", operator_name=business.OPERATOR_NAME, contact_email=business.CONTACT_EMAIL,
                        form_secret=b"c" * 32, pages_burst=5000, pages_per_minute=60000, per_ip_pilot_per_hour=100)
    app = P.create_public_app(settings, store=Store(), clock=lambda: time.time() + 5 * next(ticks))
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(200):
        if srv.started: break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True; t.join(10)


def wcag_axe(page, name, width):
    """axe-core 4.10.3 (pinned, checksummed) with every WCAG A and AA rule of 2.0, 2.1 and 2.2: any violation fails, whatever its impact."""
    page.add_script_tag(content=axe_source())
    res = page.evaluate("async (tags) => await axe.run(document, {runOnly: {type: 'tag', values: tags}, resultTypes: ['violations']})", WCAG)
    found = [{"id": v["id"], "impact": v["impact"], "help": v["help"], "nodes": [n["target"] for n in v["nodes"]][:5]} for v in res["violations"]]
    RESULTS.append({"page": name, "width": width, "axe_version": res["testEngine"]["version"], "tags": WCAG, "violations": found})
    if OUT:
        (OUT / "screenshots").mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(OUT / "screenshots" / f"{name}-{width}.png"), full_page=True)
        (OUT / "axe_results.json").write_text(json.dumps(RESULTS, indent=1) + "\n")
    return found


STORED = """async () => ({cookie: document.cookie, local: localStorage.length, session: sessionStorage.length,
                     idb: (indexedDB.databases ? (await indexedDB.databases()).length : 0), caches: (await caches.keys()).length})"""


@pytest.mark.parametrize("width", list(WIDTHS))
def test_the_legal_pages_are_accessible_and_say_who_runs_the_site(site, browser, width):
    ctx, net = guarded(browser, width, bypass=True)                     # bypass ONLY so axe can be injected; the CSP is asserted below
    try:
        page = ctx.new_page()
        for path, heading in LEGAL.items():
            r = page.goto(site + path)
            assert r.headers["content-security-policy"] == P.CSP and "set-cookie" not in r.headers, path
            page.wait_for_selector(f"h1:has-text('{heading}')")
            assert page.locator(".demo-banner").inner_text().startswith(pages.BANNER), path
            wip = page.locator("main .wip")
            assert wip.is_visible() and wip.inner_text().startswith("Work in progress.") and business.CONTACT_EMAIL in wip.inner_text(), path
            foot = page.locator("footer .foot-business").inner_text()
            assert business.operated_by() in foot and business.LOCATION in foot and business.CONTACT_EMAIL in foot, path
            no_sideways(page)
            found = wcag_axe(page, "legal" + path.replace("/", "-"), width)
            assert not found, f"{path} at {width}: {found}"
        assert net["blocked"] == [] and ctx.cookies() == []
    finally: ctx.close()


def test_the_device_keeps_nothing_but_the_shortcut_switch_the_cookies_page_names(site, browser):
    ctx, net = guarded(browser, "desktop")
    try:
        page = ctx.new_page()
        q = SNAP["responses"][f"/v1/tenants/{SNAP['tenant_id']}/queue"]["json"]["items"]
        visits = [("/", "h1"), ("/pilot", "h1"), ("/privacy", "h1"), ("/terms", "h1"), ("/cookies", "h1"), ("/refunds", "h1"), ("/accessibility", "h1"), ("/no-such-page", "h1"),
                  ("/demo", "ol#rows li[data-job]"), ("/demo#/clients", "#client-rows li[data-client]"),
                  (f"/demo#/job/{q[0]['id']}/review", "section[aria-label='Finding'], main h1, main h2"), (f"/demo#/job/{q[0]['id']}/draft", "main h2")]
        for path, ready in visits:
            page.goto(site + path); page.wait_for_selector(ready)
            if path == "/demo": page.keyboard.press("j"); page.keyboard.press("k")
            stored = page.evaluate(STORED)
            assert stored == {"cookie": "", "local": 0, "session": 0, "idb": 0, "caches": 0}, (path, stored)
        # the one thing the cookies page says the demo keeps: the shortcut switch, and only once a visitor uses it
        page.goto(site + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        page.keyboard.press("?"); page.locator("[data-single-switch]").click()
        assert page.evaluate("() => Object.assign({}, localStorage)") == {"mda.single-key-shortcuts": "off"}
        assert page.evaluate(STORED) == {"cookie": "", "local": 1, "session": 0, "idb": 0, "caches": 0}
        assert ctx.cookies() == [], "no cookie was ever set"
        assert net["blocked"] == [] and net["gmail"] == [], f"nothing was requested from another origin: {net}"
        script = (ROOT / "src/api/static/review/app.js").read_text()
        assert "indexedDB" not in script and re.findall(r"localStorage\.\w+\((\w+)", script) == ["KEYS_PREF", "KEYS_PREF"], \
            "the review script uses local storage only for the shortcut switch, and never IndexedDB (its sessionStorage use is for the staff sign-in, never in the demo)"
    finally: ctx.close()


STATE = """() => ({hash: location.hash, sel: (document.querySelector('#rows li[data-selected="true"]') || {}).dataset?.job || null,
                  active: document.activeElement === document.body ? 'body' : document.activeElement.tagName + '#' + document.activeElement.id,
                  dialogs: document.querySelectorAll('dialog[open]').length, rows: document.querySelectorAll('#rows li[data-job]').length,
                  ticked: document.querySelectorAll('#rows input[type=checkbox]:checked').length})"""


def test_with_single_key_shortcuts_off_no_character_key_does_anything(site, browser):
    """The accessibility statement no longer lists WCAG 2.1.4 (docs/compliance/ACCESSIBILITY_AUDIT.md, F1 fixed): with the switch off, every
    character-key shortcut the key sheet lists does nothing, on the queue and on a case's review page; Ctrl K stays on (not a character key)."""
    ctx, net = guarded(browser, "desktop")
    try:
        page = ctx.new_page()
        page.goto(site + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
        page.evaluate("() => document.activeElement.blur()")
        before = page.evaluate(STATE); page.keyboard.press("j")
        assert page.evaluate(STATE)["sel"] != before["sel"], "J moves while single-key shortcuts are on"
        page.keyboard.press("?"); page.locator("[data-single-switch]").click()
        assert page.locator("[data-single-switch]").get_attribute("aria-pressed") == "false"
        page.keyboard.press("Escape"); page.wait_for_selector("dialog[open]", state="detached")
        for where in ("/demo", f"/demo#/job/{SNAP['responses'][f'/v1/tenants/{SNAP['tenant_id']}/queue']['json']['items'][0]['id']}/review"):
            page.goto(site + where); page.wait_for_selector("ol#rows li[data-job]" if where == "/demo" else "main h2"); page.wait_for_timeout(200)
            page.evaluate("() => document.activeElement.blur()")
            base = page.evaluate(STATE)
            for keys in ("j", "k", "r", "d", "x", "/", "?", "1", "2", "3", "4", "0", "a", "e", "g q", "g c", "g d", "g h"):
                for k in keys.split(): page.keyboard.press(k)
                page.wait_for_timeout(60)
                assert page.evaluate(STATE) == base, (where, keys, page.evaluate(STATE), base)
        page.keyboard.press("Control+k"); page.wait_for_selector("dialog[open]")      # not a character key: always on
        assert net["blocked"] == []
    finally: ctx.close()
