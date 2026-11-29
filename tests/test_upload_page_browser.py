"""The client upload page in a real browser (Playwright Chromium) against a real uvicorn server on a real socket. Part of: make test-upload-page.

Accessibility is checked with axe-core, pinned and committed under tests/vendor (its SHA256SUMS is checked before it is injected): no serious or
critical violation on any page, at phone width (390 px) and desktop width. Also: every control reachable by keyboard with a visible focus ring, no
horizontal scrolling at 390 px, the whole flow working with JavaScript switched OFF, and the page's CSP actually stopping an injected script.
Writes screenshots and the axe results when MDA_BROWSER_OUT is set (make test-upload-page points it at artifacts/milestones/M3b/browser/)."""
import hashlib, json, os, pathlib, socket, threading, time
import httpx, pytest, uvicorn
import intake_fixtures as X
import mda_support as M
from mdb import seed
from test_isolation import TA, A, A_JOB

VENDOR = pathlib.Path(__file__).resolve().parent / "vendor" / "axe-core-4.10.3"
OUT = pathlib.Path(os.environ["MDA_BROWSER_OUT"]) if os.environ.get("MDA_BROWSER_OUT") else None
H = lambda who="reviewer": M.bearer(seed.user_id(A, who))
WIDTHS = {"phone": {"width": 390, "height": 844}, "desktop": {"width": 1280, "height": 900}}
AXE_RESULTS = []


def axe_source() -> str:
    sums = dict(reversed(line.split()) for line in (VENDOR / "SHA256SUMS").read_text().splitlines() if line.strip())
    data = (VENDOR / "axe.min.js").read_bytes()
    assert hashlib.sha256(data).hexdigest() == sums["axe.min.js"], "the vendored axe-core does not match its pinned checksum"
    return data.decode()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def server(env):
    """The real app under uvicorn, on 127.0.0.1 and a free port, without an access log (the token is in the path)."""
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(env.app(link_cookie_secure=False), host="127.0.0.1", port=port, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(200):
        if srv.started: break
        time.sleep(0.05)
    assert srv.started
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True; t.join(10)


def new_link(base, **body):
    r = httpx.post(f"{base}/v1/tenants/{TA}/jobs/{A_JOB}/links", headers=H(), json=body)
    assert r.status_code == 201, r.text
    return r.json()


def axe(page, name: str, width: str):
    page.add_script_tag(content=axe_source())
    res = page.evaluate("async () => await axe.run(document, {resultTypes: ['violations']})")
    found = [{"id": v["id"], "impact": v["impact"], "help": v["help"], "nodes": len(v["nodes"])} for v in res["violations"]]
    AXE_RESULTS.append({"page": name, "width": width, "axe_version": res["testEngine"]["version"], "violations": found})
    if OUT:
        (OUT / "screenshots").mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(OUT / "screenshots" / f"{name}-{width}.png"), full_page=True)
    bad = [v for v in found if v["impact"] in ("serious", "critical")]
    assert not bad, f"{name} at {width}: {bad}"
    return found


def no_horizontal_scroll(page):
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth"), "the page scrolls sideways"


# ---------------------------------------------------------------------------------------------- accessibility, every page, both widths
@pytest.mark.parametrize("width", list(WIDTHS))
def test_every_client_page_has_no_serious_accessibility_problem(env, server, browser, width):
    ctx = browser.new_context(viewport=WIDTHS[width], bypass_csp=True)            # bypass ONLY so the test can inject axe; the CSP is tested below
    try:
        page = ctx.new_page()
        page.goto(server + new_link(server)["url_path"]); axe(page, "upload-empty", width); no_horizontal_scroll(page)

        page.set_input_files("#files", [{"name": "statement-with-a-rather-long-file-name-2025.pdf", "mimeType": "application/pdf", "buffer": X.mini_pdf()},
                                        {"name": "receipt.png", "mimeType": "image/png", "buffer": X.png()}])
        page.click("button[type=submit]"); page.wait_for_load_state()
        axe(page, "upload-received", width); no_horizontal_scroll(page)
        env.drain()
        page.reload(); axe(page, "upload-checked", width); no_horizontal_scroll(page)

        page.set_input_files("#files", [{"name": "empty.pdf", "mimeType": "application/pdf", "buffer": b""}])
        page.click("button[type=submit]"); page.wait_for_load_state()
        assert page.title().startswith("Error:") and page.locator(".error-summary").is_visible()
        axe(page, "upload-error", width); no_horizontal_scroll(page)

        coded = new_link(server, access_code=True)
        page.goto(f"{server}{coded['url_path']}"); axe(page, "code", width); no_horizontal_scroll(page)
        page.fill("#code", "WRONG123"); page.click("button[type=submit]"); page.wait_for_load_state()
        axe(page, "code-wrong", width); no_horizontal_scroll(page)
        for _ in range(4): page.fill("#code", "WRONG123"); page.click("button[type=submit]"); page.wait_for_load_state()
        assert "locked" in page.locator("h1").inner_text().lower()
        axe(page, "locked", width); no_horizontal_scroll(page)

        page.goto(f"{server}/u/{'A' * 43}"); axe(page, "invalid", width); no_horizontal_scroll(page)
    finally: ctx.close()


def test_every_control_is_reachable_by_keyboard_with_a_visible_focus_ring(server, browser):
    ctx = browser.new_context(viewport=WIDTHS["phone"])
    try:
        page = ctx.new_page()
        page.goto(server + new_link(server)["url_path"])
        reached = []
        for _ in range(12):
            page.keyboard.press("Tab")
            el = page.evaluate("""() => { const e = document.activeElement; const s = getComputedStyle(e);
                                   return {tag: e.tagName, id: e.id, type: e.type || null, text: (e.innerText || '').trim().slice(0, 40),
                                           outline: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2}; }""")
            if el["tag"] == "BODY": break
            reached.append(el)
        kinds = {(e["tag"], e["id"] or e["type"] or e["text"]) for e in reached}
        assert ("INPUT", "files") in kinds and ("BUTTON", "submit") in kinds, reached
        assert reached[0]["text"].lower().startswith("skip"), "the first stop is the skip link"
        assert all(e["outline"] for e in reached), [e for e in reached if not e["outline"]]
    finally: ctx.close()


def test_the_whole_flow_works_with_javascript_switched_off(env, server, browser):
    ctx = browser.new_context(viewport=WIDTHS["phone"], java_script_enabled=False)
    try:
        page = ctx.new_page()
        link = new_link(server, access_code=True)
        page.goto(server + link["url_path"])
        assert page.locator("h1").inner_text() == "Enter your access code"
        page.fill("#code", link["access_code"].lower()); page.click("button[type=submit]"); page.wait_for_load_state()
        assert page.locator("h1").inner_text().startswith("Send documents to")
        page.set_input_files("#files", [{"name": "bank.csv", "mimeType": "text/csv", "buffer": b"date,amount\n2025-04-01,12.50\n"}])
        page.click("button[type=submit]"); page.wait_for_load_state()
        assert "bank.csv" in page.locator("#received").inner_text() and "Being checked" in page.locator("#received").inner_text()
        assert env.drain() == ["clean"]
        page.click("text=Check again"); page.wait_for_load_state()
        assert "Accepted" in page.locator("#received").inner_text()
        if OUT:
            (OUT / "screenshots").mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(OUT / "screenshots" / "no-javascript-flow-phone.png"), full_page=True)
    finally: ctx.close()


def test_the_page_csp_stops_an_injected_script(server, browser):
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        blocked = []
        page.on("console", lambda m: blocked.append(m.text) if "Content Security Policy" in m.text else None)
        page.goto(server + new_link(server)["url_path"])
        page.evaluate("""() => { const s = document.createElement('script'); s.textContent = 'window.__ran = 1'; document.head.appendChild(s); }""")
        page.wait_for_timeout(200)
        assert page.evaluate("window.__ran") is None and blocked, "an inline script ran on the upload page"
        assert page.evaluate("document.scripts.length") == 1 and page.evaluate("document.querySelectorAll('script[src]').length") == 0
    finally: ctx.close()


def test_the_axe_results_are_written(server):
    assert {r["width"] for r in AXE_RESULTS} == set(WIDTHS) and len({r["page"] for r in AXE_RESULTS}) == 8, "run the whole module"
    if OUT:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "axe_results.json").write_text(json.dumps({"engine": AXE_RESULTS[0]["axe_version"], "pages": len(AXE_RESULTS),
                                                          "serious_or_critical": sum(v["impact"] in ("serious", "critical") for r in AXE_RESULTS for v in r["violations"]),
                                                          "results": AXE_RESULTS}, indent=1) + "\n")
