"""Accessibility evidence for a UX PR (docs/milestones/UX_PLAN.md section 11): axe and a recorded keyboard walk on every page state, at each width.

  python scripts/ux_check.py OUT_DIR [--src SRC_DIR] [--widths 1440,1024,390] [--only demo-queue,demo-review]

Runs the public app in-process on loopback (synthetic snapshot; the pilot form backed by a recording fake, never a database), drives Chromium,
and for each state and width:
  - axe-core 4.10.3 (the pinned, checksummed copy in tests/vendor) with the WCAG 2.0/2.1/2.2 A and AA rules plus best practice;
  - a keyboard walk: Tab from the top of the page until focus comes back round (or 90 stops). At every stop it records the element (role,
    accessible name), whether a focus indicator is drawn (an outline of at least 2 px, or a box-shadow ring), and whether the element is
    entirely hidden by other content, such as a sticky bar (WCAG 2.2 2.4.11: five sample points, none of them reaching it).
Writes OUT_DIR/ux_check.json and a readable OUT_DIR/ux_check.md. Exit code 1 if axe finds a serious or critical violation, or if any stop
has no visible focus or is hidden. Nothing leaves the machine; every request to another host is refused."""
import argparse, json, pathlib, socket, sys, threading, time

WIDTHS = {"390": {"width": 390, "height": 844}, "1024": {"width": 1024, "height": 768}, "1280": {"width": 1280, "height": 900}, "1440": {"width": 1440, "height": 900}}
TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]
WALK = """() => {
  const el = document.activeElement;
  if (!el || el === document.body || el === document.documentElement) return null;
  const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
  const name = (el.getAttribute("aria-label") || (el.labels && el.labels[0] && el.labels[0].innerText) || el.innerText || el.value || el.title || el.getAttribute("alt") || "").trim().replace(/\\s+/g, " ").slice(0, 60);
  const ring = (cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) >= 2) || (cs.boxShadow && cs.boxShadow !== "none");
  const pts = [[r.left + r.width / 2, r.top + r.height / 2], [r.left + 2, r.top + 2], [r.right - 2, r.top + 2], [r.left + 2, r.bottom - 2], [r.right - 2, r.bottom - 2]];
  const reach = pts.some(([x, y]) => { if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return false; const hit = document.elementFromPoint(x, y); return !!hit && (hit === el || el.contains(hit) || hit.contains(el)); });
  const id = el.tagName.toLowerCase() + (el.id ? "#" + el.id : "") + "|" + name + "|" + Math.round(r.top + scrollY) + "|" + Math.round(r.left);
  return { id, tag: el.tagName.toLowerCase(), role: el.getAttribute("role") || "", type: el.getAttribute("type") || "", name, ring: !!ring, hidden: !reach,
           w: Math.round(r.width), h: Math.round(r.height) };
}"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(); ap.add_argument("out"); ap.add_argument("--src", default=str(pathlib.Path(__file__).resolve().parents[1] / "src"))
    ap.add_argument("--widths", default="1440,1024,390"); ap.add_argument("--only", default="")
    a = ap.parse_args(argv)
    root = pathlib.Path(__file__).resolve().parents[1]
    sys.path.insert(0, a.src)
    import uvicorn
    from playwright.sync_api import sync_playwright
    from public import app as P
    from public.settings import Settings
    axe_js = (root / "tests" / "vendor" / "axe-core-4.10.3" / "axe.min.js").read_text()
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    snap = json.loads((pathlib.Path(a.src) / "public" / "demo_snapshot" / "index.json").read_text())
    q = snap["responses"][f"/v1/tenants/{snap['tenant_id']}/queue"]["json"]["items"]
    wrong_period = next(x["id"] for x in q if x["exception"]["code"] == "wrong_period")
    ready = next((x["id"] for x in q if x["lane"] == "ready_to_send"), None) or next(c["job_id"] for c in snap["cases"] if c["id"] == "DD-03")   # the sample cases: a case's draft page
    store = lambda *a_, **k: "00000000-0000-4000-8000-000000000001"
    settings = Settings(database_url="postgresql://ux-check.invalid/db", operator_name="Example Operator (check)", contact_email="privacy@example.test",
                        form_secret=b"u" * 32, pages_burst=5000, pages_per_minute=60000, per_ip_pilot_per_hour=1000)
    app = P.create_public_app(settings, store=store)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started: time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    states = [("landing", "/", None), ("demo-queue", "/demo", "ol#rows li[data-job]"), ("demo-clients", "/demo#/clients", "#client-rows li[data-client]"),
              ("demo-review", f"/demo#/job/{wrong_period}/review", "section[aria-label='Finding']"), ("demo-draft", f"/demo#/job/{ready}/draft", "#chain .steps, section.casenote"),
              ("pilot", "/pilot", "form"), ("privacy", "/privacy", "h1"), ("trust", "/trust", "h1"), ("error-404", "/no-such-page", "h1")]
    only = [o for o in a.only.split(",") if o]
    states = [st for st in states if not only or any(st[0].startswith(o) for o in only)]
    results, bad = [], 0
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            for wname in a.widths.split(","):
                ctx = b.new_context(viewport=WIDTHS[wname], bypass_csp=True)          # bypass only so axe can be injected; the app's CSP is tested elsewhere
                ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort())
                for name, path, ready_sel in states:
                    page = ctx.new_page()
                    page.goto(base + path)
                    if ready_sel: page.wait_for_selector(ready_sel)
                    page.wait_for_timeout(300)
                    page.add_script_tag(content=axe_js)
                    res = page.evaluate("async (tags) => await axe.run(document, {runOnly: {type: 'tag', values: tags}, resultTypes: ['violations']})", TAGS)
                    viol = [{"id": v["id"], "impact": v["impact"], "help": v["help"], "nodes": len(v["nodes"])} for v in res["violations"]]
                    page.evaluate("window.scrollTo(0, 0); document.activeElement && document.activeElement.blur()")
                    stops, seen = [], set()
                    for _ in range(90):
                        page.keyboard.press("Tab"); page.wait_for_timeout(15)
                        st = page.evaluate(WALK)
                        if st is None: continue
                        if st["id"] in seen: break
                        seen.add(st["id"]); stops.append(st)
                    no_ring = [x for x in stops if not x["ring"]]; hidden = [x for x in stops if x["hidden"]]
                    serious = [v for v in viol if v["impact"] in ("serious", "critical")]
                    bad += len(serious) + len(no_ring) + len(hidden)
                    results.append({"state": name, "width": int(wname), "axe_version": res["testEngine"]["version"], "axe_tags": TAGS, "violations": viol,
                                    "tab_stops": len(stops), "no_visible_focus": no_ring, "hidden_when_focused": hidden, "walk": stops})
                    page.close()
                ctx.close()
            b.close()
    finally:
        srv.should_exit = True
    (out / "ux_check.json").write_text(json.dumps(results, indent=1) + "\n")
    lines = ["# Accessibility check: axe and keyboard walk", "", f"axe-core {results[0]['axe_version'] if results else '?'}, rules tagged {', '.join(TAGS)}. "
             "Keyboard walk: Tab from the top of the page until focus comes back round.", "",
             "| State | Width | axe violations (serious or critical) | Tab stops | No visible focus | Hidden when focused (2.4.11) |", "|---|---|---|---|---|---|"]
    for r in results:
        sv = [v for v in r["violations"] if v["impact"] in ("serious", "critical")]
        lines.append(f"| {r['state']} | {r['width']} | {len(r['violations'])} ({len(sv)}) | {r['tab_stops']} | {len(r['no_visible_focus'])} | {len(r['hidden_when_focused'])} |")
    for r in results:
        for v in r["violations"]: lines.append(f"- {r['state']} at {r['width']}: axe `{v['id']}` ({v['impact']}): {v['help']} ({v['nodes']} nodes)")
        for x in r["no_visible_focus"] + r["hidden_when_focused"]: lines.append(f"- {r['state']} at {r['width']}: focus problem at {x['tag']} \"{x['name']}\" (ring {x['ring']}, hidden {x['hidden']})")
    first = next((r for r in results if r["state"] == "demo-queue"), results[0] if results else None)
    if first:
        lines += ["", f"Tab order on {first['state']} at {first['width']} px (first 25 stops):", ""]
        lines += [f"{i}. {x['tag']}{'[' + x['type'] + ']' if x['type'] else ''} \"{x['name']}\"" for i, x in enumerate(first["walk"][:25], 1)]
    (out / "ux_check.md").write_text("\n".join(lines) + "\n")
    print(json.dumps({"ok": bad == 0, "states": len(results), "problems": bad, "out": str(out)}))
    return 0 if bad == 0 else 1


if __name__ == "__main__": sys.exit(main())
