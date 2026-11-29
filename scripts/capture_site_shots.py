"""Screenshots of every state of the public demo site at 390 px and 1280 px (M10 craft pass): before/after evidence for design review.

  python scripts/capture_site_shots.py OUT_DIR [--src SRC_DIR] [--widths 390,1280] [--only demo-queue,demo-review]

Runs the public app in-process (synthetic snapshot; the pilot form backed by a recording fake, never a database) under uvicorn on loopback, one
instance per state that needs different settings (open form, closed form, a failing store, a tiny rate limit, maintenance, a forced 500), and
drives Chromium through: landing, demo queue / clients / evidence review / chase draft / waking up, pilot form (empty, errors, thanks,
failure, closed), privacy, 404, 429, 500 and 503. Nothing leaves the machine; every request to another host is refused. --src points at
another checkout's src/ (used to capture the BEFORE state from the M10 branch with this same script)."""
import argparse, itertools, json, pathlib, socket, sys, threading, time

WIDTHS = {"390": {"width": 390, "height": 844}, "1024": {"width": 1024, "height": 768}, "1280": {"width": 1280, "height": 900}, "1440": {"width": 1440, "height": 900}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("--src", default=str(pathlib.Path(__file__).resolve().parents[1] / "src"))
    ap.add_argument("--widths", default="390,1280"); ap.add_argument("--only", default="", help="comma-separated state names (prefixes); default: every state")
    a = ap.parse_args(argv)
    sys.path.insert(0, a.src)
    import uvicorn
    from playwright.sync_api import sync_playwright
    from public import app as P, pages
    from public.settings import Settings
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    snap = json.loads((pathlib.Path(a.src) / "public" / "demo_snapshot" / "index.json").read_text())
    q = snap["responses"][f"/v1/tenants/{snap['tenant_id']}/queue"]["json"]["items"]
    wrong_period = next(x["id"] for x in q if x["exception"]["code"] == "wrong_period")
    ready = next((x["id"] for x in q if x["lane"] == "ready_to_send"), None) or next(c["job_id"] for c in snap["cases"] if c["id"] == "DD-03")   # the sample cases: a case's draft page

    class Store:
        def __init__(self, fail=False): self.fail = fail
        def __call__(self, *a, **k):
            if self.fail: raise RuntimeError("capture: storage unavailable")
            return "00000000-0000-4000-8000-000000000001"

    servers = []

    def serve(store=None, **kw):
        base = dict(database_url="postgresql://capture.invalid/db", operator_name="Example Operator (capture)", contact_email="privacy@example.test",
                    form_secret=b"c" * 32, pages_burst=5000, pages_per_minute=60000, per_ip_pilot_per_hour=1000)
        ticks = itertools.count()
        app = P.create_public_app(Settings(**{**base, **kw}), store=store or Store(), clock=lambda: time.time() + 5 * next(ticks))
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
        threading.Thread(target=srv.run, daemon=True).start()
        while not srv.started: time.sleep(0.05)
        servers.append(srv)
        return f"http://127.0.0.1:{port}"

    main_url, failing_url = serve(), serve(store=Store(fail=True))
    closed_url, limited_url, maint_url = serve(database_url=None), serve(pages_burst=14, pages_per_minute=1), serve(maintenance=True)
    broken_url = serve()
    real_landing = pages.landing
    shots = []
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            only = [o for o in a.only.split(",") if o]
            for wname, vp in ((w, WIDTHS[w]) for w in a.widths.split(",")):
                ctx = b.new_context(viewport=vp, device_scale_factor=1)
                ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith("http://127.0.0.1:") else route.abort())
                page = ctx.new_page()

                def shot(name):
                    if only and not any(name.startswith(o) for o in only): return
                    page.wait_for_timeout(250)
                    # decoded pictures only: a full-page capture can otherwise paint a loaded picture as an empty frame
                    page.evaluate("Promise.all([...document.images].filter(i => i.complete && i.naturalWidth).map(i => i.decode().catch(() => null)))")
                    path = out / f"{name}-{wname}.png"; page.screenshot(path=str(path), full_page=True); shots.append(path.name)

                page.goto(main_url + "/")                                # load the pictures a visitor would see on scrolling down
                page.evaluate("document.querySelectorAll('img[loading=lazy]').forEach(i => { i.loading = 'eager'; })")
                page.wait_for_function("[...document.images].every(i => i.complete && i.naturalWidth > 0)"); shot("landing")
                page.goto(main_url + "/demo"); page.wait_for_selector("ol#rows li[data-job]"); shot("demo-queue")
                page.goto(main_url + "/demo#/clients"); page.wait_for_selector("#client-rows li[data-client]"); shot("demo-clients")
                page.goto(main_url + f"/demo#/job/{wrong_period}/review"); page.wait_for_selector("text=Structured chase facts"); page.wait_for_timeout(400); shot("demo-review")
                page.goto(main_url + f"/demo#/job/{ready}/draft"); page.wait_for_selector("#chain .steps, section.casenote"); shot("demo-draft")
                held = []
                page.route("**/v1/me", lambda route: held.append(route))
                page.goto(main_url + "/demo", wait_until="domcontentloaded"); page.wait_for_selector("text=Waking up the demo server", timeout=10_000); shot("demo-waking")
                for r in held: r.continue_()
                page.unroute("**/v1/me")
                page.goto(main_url + "/pilot"); shot("pilot")
                page.click("button[type=submit]"); page.wait_for_load_state(); shot("pilot-errors")
                page.goto(main_url + "/pilot")
                page.fill("#name", "Ada Lovelace"); page.fill("#firm", "Lovelace & Co"); page.fill("#email", "ada@lovelace.example.test"); page.check("#consent")
                page.click("button[type=submit]"); page.wait_for_url("**/pilot/thanks"); shot("pilot-thanks")
                page.goto(failing_url + "/pilot")
                page.fill("#name", "Ada Lovelace"); page.fill("#firm", "Lovelace & Co"); page.fill("#email", "ada@lovelace.example.test"); page.check("#consent")
                page.click("button[type=submit]"); page.wait_for_load_state(); shot("pilot-failure")
                page.goto(closed_url + "/pilot"); shot("pilot-closed")
                page.goto(main_url + "/privacy"); shot("privacy")
                if page.goto(main_url + "/trust").status == 200: shot("trust")
                page.goto(main_url + "/no-such-page"); shot("error-404")
                for _ in range(30):                                       # browse until the address is limited (assets already cached, as for a real visitor)
                    if page.goto(limited_url + "/privacy").status == 429: break
                shot("error-429")
                pages.landing = lambda *_: (_ for _ in ()).throw(RuntimeError("capture: forced error"))
                try: page.goto(broken_url + "/"); shot("error-500")
                finally: pages.landing = real_landing
                page.goto(maint_url + "/"); shot("error-503-maintenance")
                ctx.close()
            b.close()
    finally:
        for s in servers: s.should_exit = True
    print(json.dumps({"ok": True, "out": str(out), "shots": len(shots)}))
    return 0


if __name__ == "__main__": sys.exit(main())
