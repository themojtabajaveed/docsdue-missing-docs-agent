"""WCAG 2.2 AA audit of the public site (compliance pass, session D, phase 2): every public page, every pilot-form state and the demo's four
screens, in Chromium at 320, 390 and 1280 CSS pixels, against the real app under uvicorn on loopback (synthetic data; nothing leaves the machine).

For each page and width it records:
  axe        axe-core 4.10.3 (pinned, checksummed) with every WCAG 2.0, 2.1 and 2.2 A and AA rule: violations of ANY impact, and "incomplete"
             results (the checks axe could not decide, for a person to review)
  keyboard   a Tab walk: each stop's focus indicator (outline or box-shadow), whether a sticky layer covers it (2.4.11), and the order
  targets    every pointer target under 24 by 24 CSS px, with the spacing and inline exceptions of 2.5.8 applied
  reflow     sideways scrolling at 320 px (1.4.10)
  spacing    the 1.4.12 text-spacing overrides applied: sideways scrolling and clipped boxes

  python scripts/a11y_audit.py run [--out artifacts/compliance/a11y]

It is evidence, not a gate: the gate on the pages this pass owns is tests/test_public_legal_browser.py. Findings in other sessions' files are
reported in docs/compliance/ACCESSIBILITY_AUDIT.md, not fixed here."""
import argparse, itertools, json, pathlib, socket, sys, threading, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
WIDTHS = {"320": {"width": 320, "height": 720}, "390": {"width": 390, "height": 844}, "1280": {"width": 1280, "height": 900}}
WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa"]
SPACING_CSS = ("*{line-height:1.5 !important;letter-spacing:.12em !important;word-spacing:.16em !important}"
               "p,li,dd,blockquote{margin-bottom:2em !important}")

TARGETS_JS = """() => {
  const sel = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [tabindex]:not([tabindex="-1"])';
  const els = [...document.querySelectorAll(sel)].filter(el => {
    if (el.closest('[aria-hidden="true"]') || el.getAttribute('tabindex') === '-1') return false;
    const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
  });
  const seen = el => {                                     // false when a scrolling or clipping ancestor hides the whole target
    const r = el.getBoundingClientRect(); let x1 = r.left, y1 = r.top, x2 = r.right, y2 = r.bottom;
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (cs.overflowX === 'visible' && cs.overflowY === 'visible') continue;
      const c = p.getBoundingClientRect(); x1 = Math.max(x1, c.left); y1 = Math.max(y1, c.top); x2 = Math.min(x2, c.right); y2 = Math.min(y2, c.bottom);
    }
    return x2 > x1 && y2 > y1;
  };
  const box = el => { const r = el.getBoundingClientRect(); return {x: r.left + scrollX, y: r.top + scrollY, w: r.width, h: r.height}; };   // a target's own size
  const all = els.filter(seen).map(el => ({el, b: box(el)}));
  const centre = b => [b.x + b.w / 2, b.y + b.h / 2];
  const inline = el => {                                  // 2.5.8 "Inline": a link inside running text, its size set by the line height
    if (el.tagName !== 'A' || getComputedStyle(el).display !== 'inline') return false;
    const block = el.closest('p, li, dd, td, label, figcaption'); if (!block || block.closest('nav')) return false;
    const links = [...block.querySelectorAll('a')].reduce((n, a) => n + (a.innerText || '').trim().length, 0);
    return (block.innerText || '').trim().length - links > 15;    // real words around the link, not a row of links
  };
  const circleHitsRect = (cx, cy, b) => { const nx = Math.max(b.x, Math.min(cx, b.x + b.w)), ny = Math.max(b.y, Math.min(cy, b.y + b.h));
                                           return (nx - cx) ** 2 + (ny - cy) ** 2 < 144; };
  const small = all.filter(t => t.b.w < 24 || t.b.h < 24);
  return small.map(t => {
    const [cx, cy] = centre(t.b);
    const hits = all.filter(o => o !== t && circleHitsRect(cx, cy, o.b)).map(o => o.el.tagName.toLowerCase() + ':' + (o.el.innerText || o.el.id || '').trim().slice(0, 24));
    const near = small.filter(o => o !== t && Math.hypot(...centre(o.b).map((v, i) => v - [cx, cy][i])) < 24).map(o => (o.el.innerText || o.el.id || '').trim().slice(0, 24));
    const label = (t.el.innerText || t.el.value || t.el.getAttribute('aria-label') || t.el.id || '').trim().slice(0, 40);
    return {tag: t.el.tagName.toLowerCase(), label, w: Math.round(t.b.w * 10) / 10, h: Math.round(t.b.h * 10) / 10, inline: inline(t.el),
            spacing_ok: hits.length === 0 && near.length === 0, overlaps: [...hits, ...near].slice(0, 4)};
  });
}"""

FOCUS_JS = """() => {
  const el = document.activeElement; if (!el || el === document.body || el === document.documentElement) return null;
  const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
  const px = Math.min(innerWidth - 1, Math.max(0, r.left + r.width / 2)), py = Math.min(innerHeight - 1, Math.max(0, r.top + r.height / 2));
  const top = document.elementFromPoint(px, py);
  const ring = (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) || (cs.boxShadow && cs.boxShadow !== 'none');
  const path = el.id ? '#' + el.id : el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.split(' ')[0] : '');
  return {path, text: (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 40), indicator: ring,
          outline: cs.outlineStyle + ' ' + cs.outlineWidth, in_view: r.bottom > 0 && r.top < innerHeight,
          covered: top ? !(el === top || el.contains(top) || top.contains(el)) : false};
}"""

CLIPPED_JS = """() => {
  const out = [];
  for (const el of document.querySelectorAll('body *')) {
    const cs = getComputedStyle(el);
    if (!['hidden', 'clip'].includes(cs.overflowX) && !['hidden', 'clip'].includes(cs.overflowY)) continue;
    if (el.closest('[aria-hidden="true"]') || el.classList.contains('hp') || el.classList.contains('visually-hidden') || el.classList.contains('skip')) continue;
    if (el.scrollHeight > el.clientHeight + 2 || el.scrollWidth > el.clientWidth + 2)
      out.push({el: el.tagName.toLowerCase() + (el.className && typeof el.className === 'string' ? '.' + el.className.split(' ')[0] : ''), text: (el.innerText || '').trim().slice(0, 40)});
  }
  return out.slice(0, 10);
}"""


class Store:
    def __init__(self, fail=False): self.fail = fail
    def __call__(self, *a):
        if self.fail: raise RuntimeError("database unavailable (audit)")
        return "00000000-0000-4000-8000-000000000001"


def serve(app):
    import uvicorn
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    threading.Thread(target=srv.run, daemon=True).start()
    for _ in range(200):
        if srv.started: break
        time.sleep(0.05)
    return f"http://127.0.0.1:{port}", srv


def apps():
    from public import app as P, business
    from public.settings import Settings
    base = dict(form_secret=b"a" * 32, pages_burst=100_000, pages_per_minute=1_000_000, per_ip_pilot_per_hour=10_000)
    live = dict(database_url="postgresql://fake.invalid/db", operator_name=business.OPERATOR_NAME, contact_email=business.CONTACT_EMAIL)
    ticks = itertools.count()
    clock = lambda: time.time() + 5 * next(ticks)
    return {"open": serve(P.create_public_app(Settings(**base, **live), store=Store(), clock=clock)),
            "failing": serve(P.create_public_app(Settings(**base, **live), store=Store(fail=True), clock=clock)),
            "closed": serve(P.create_public_app(Settings(**base), store=Store(), clock=clock)),
            "maintenance": serve(P.create_public_app(Settings(**base, maintenance=True), store=Store(), clock=clock))}


def pages():
    snap = json.loads((ROOT / "src/public/demo_snapshot/index.json").read_text())
    q = snap["responses"][f"/v1/tenants/{snap['tenant_id']}/queue"]["json"]["items"]
    wp = next(x for x in q if x["exception"]["code"] == "wrong_period")
    # the M10 dataset has a sent-but-not-delivered draft; the sample cases (#48) have no drafts until a visitor makes one, so DD-03's draft page
    nd = next((x["id"] for x in q if x["lane"] == "not_delivered"), None) or next(c["job_id"] for c in snap["cases"] if c["id"] == "DD-03")
    fill = lambda page: (page.fill("#name", "Ada Lovelace"), page.fill("#firm", "Lovelace & Co"), page.fill("#email", "ada@lovelace.example.test"), page.check("#consent"))
    submit = lambda page: page.click("button:has-text('Send request')")
    out = [("landing", "open", "/", "h1", None), ("pilot", "open", "/pilot", "h1", None),
           ("pilot-errors", "open", "/pilot", "text=Please check the form.", submit),
           ("pilot-failure", "failing", "/pilot", "text=We could not save your request", lambda p: (fill(p), submit(p))),
           ("pilot-closed", "closed", "/pilot", "h1", None), ("pilot-thanks", "open", "/pilot/thanks", "h1", None),
           ("privacy", "open", "/privacy", "h1", None), ("terms", "open", "/terms", "h1", None), ("cookies", "open", "/cookies", "h1", None),
           ("refunds", "open", "/refunds", "h1", None), ("not-found", "open", "/no-such-page", "h1", None), ("maintenance", "maintenance", "/", "h1", None),
           ("demo-queue", "open", "/demo", "ol#rows li[data-job]", None), ("demo-clients", "open", "/demo#/clients", "#client-rows li[data-client]", None),
           ("demo-review", "open", f"/demo#/job/{wp['id']}/review", "section[aria-label='Finding']", None),
           ("demo-draft", "open", f"/demo#/job/{nd}/draft", "#chain .steps, section.casenote", None)]
    if (ROOT / "src/public/legal.py").read_text().find("def accessibility(") >= 0: out.insert(10, ("accessibility", "open", "/accessibility", "h1", None))
    return out


def audit_page(browser, base, name, path, ready, act, width, axe_src):
    ctx = browser.new_context(viewport=WIDTHS[width], bypass_csp=True)          # bypass ONLY so axe can be injected
    try:
        page = ctx.new_page()
        page.goto(base + path, wait_until="domcontentloaded")
        if act: page.wait_for_selector("h1"); act(page)
        page.wait_for_selector(ready)
        page.add_script_tag(content=axe_src)
        res = page.evaluate("async (tags) => await axe.run(document, {runOnly: {type: 'tag', values: tags}, resultTypes: ['violations', 'incomplete']})", WCAG)
        brief = lambda vs: [{"id": v["id"], "impact": v["impact"], "help": v["help"], "wcag": [t for t in v["tags"] if t.startswith("wcag") and t[4:5].isdigit() and len(t) > 6],
                             "nodes": [n["target"] for n in v["nodes"]][:6], "n": len(v["nodes"])} for v in vs]
        row = {"page": name, "path": path, "width": width, "axe_version": res["testEngine"]["version"], "violations": brief(res["violations"]),
               "incomplete": brief(res["incomplete"]), "sideways": page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")}
        if width == "320": return row
        row["targets"] = [t for t in page.evaluate(TARGETS_JS) if not t["inline"] and not t["spacing_ok"]]
        row["small_targets_ok"] = len([t for t in page.evaluate(TARGETS_JS) if t["inline"] or t["spacing_ok"]])
        stops, seen = [], set()
        page.evaluate("window.scrollTo(0, 0)"); page.focus("body") if page.locator("body").count() else None
        for _ in range(90):
            page.keyboard.press("Tab"); f = page.evaluate(FOCUS_JS)
            if not f: continue
            key = (f["path"], f["text"])
            if key in seen and len(stops) > 3: break
            seen.add(key); stops.append(f)
        row["focus_stops"] = len(stops)
        row["focus_problems"] = [s for s in stops if not s["indicator"] or s["covered"] or not s["in_view"]]
        row["default_clipped"] = page.evaluate(CLIPPED_JS)                     # before the overrides: truncation the design already does
        page.add_style_tag(content=SPACING_CSS)
        row["spacing_sideways"] = page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")
        row["spacing_clipped"] = page.evaluate(CLIPPED_JS)
        return row
    finally: ctx.close()


def cmd_run(a):
    from playwright.sync_api import sync_playwright
    from test_upload_page_browser import axe_source
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    servers = apps(); rows = []
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            try:
                for name, which, path, ready, act in pages():
                    for width in WIDTHS:
                        rows.append(audit_page(b, servers[which][0], name, path, ready, act, width, axe_source()))
                        r = rows[-1]
                        print(f"{name:14} {width:>4}  axe {len(r['violations'])} violations, {len(r['incomplete'])} to review"
                              + (f"; small targets failing {len(r['targets'])}; focus problems {len(r['focus_problems'])} of {r['focus_stops']} stops"
                                 f"; spacing sideways {r['spacing_sideways']}, clipped {len(r['spacing_clipped'])}" if width != "320" else "")
                              + f"; sideways {r['sideways']}")
            finally: b.close()
    finally:
        for _, srv in servers.values(): srv.should_exit = True
    (out / "report.json").write_text(json.dumps({"tags": WCAG, "widths": list(WIDTHS), "rows": rows}, indent=1) + "\n")
    print(f"wrote {out / 'report.json'}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["run"]); ap.add_argument("--out", default=str(ROOT / "artifacts/compliance/a11y"))
    a = ap.parse_args(); sys.exit({"run": cmd_run}[a.cmd](a))
