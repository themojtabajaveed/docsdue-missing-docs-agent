"""The landing page's product pictures (M10 craft pass): real screenshots of the public demo's own screens, never mock-ups.

  python scripts/capture_product_shots.py            (or: make product-shots)

Runs the public app in-process on loopback over the committed sample cases, drives Chromium at twice the pixel density (sharp text on
high-density screens) and writes src/public/static/shots/: the review queue at 1280 px and at 390 px, and three slices of the demo
(evidence review, a chase draft's checklist source, its proof chain) as WebP, plus manifest.json with each picture's size and description,
which src/public/pages.py reads. Re-run it after a change to the review screens, the demo dataset or the symbol (src/brand.py), and review the pictures before
committing them. Nothing leaves the machine; every request to another host is refused."""
import io, json, pathlib, socket, sys, threading, time

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "public" / "static" / "shots"
ALT = {
    "queue": ("Screenshot of the demo's review queue of sample cases: lanes counting cases by what they need; the list of made-up clients, each "
              "with its case id, scenario and state; and the selected case, a statement dated outside the requested quarter."),
    "queue-phone": "Screenshot of the demo's review queue on a phone: the lanes and the first made-up clients in the list, each with its state.",
    "evidence": ("Screenshot of evidence review for a sample case in the demo: the finding, which sets the quarter expected against the period read from a "
                 "statement and says why it is excluded, with the decisions a person can make."),
    "checklist": "Screenshot of a chase draft's checklist source in the demo: each outstanding item with its status, the period and the checklist version.",
    "chain": ("Screenshot of a chase draft's proof chain in the demo after approving it: drafted, then approved with the approver, the time and the "
              "full message fingerprint; not opened in Gmail or reported sent; and the note that opening Gmail is not proof of sending."),
}


def main() -> int:
    sys.path.insert(0, str(ROOT / "src"))
    import uvicorn
    from PIL import Image
    from playwright.sync_api import sync_playwright
    from public import app as P
    from public.settings import Settings
    snap = json.loads((ROOT / "src/public/demo_snapshot/index.json").read_text())
    q = snap["responses"][f"/v1/tenants/{snap['tenant_id']}/queue"]["json"]["items"]
    cases = {c["id"]: c["job_id"] for c in snap.get("cases", [])}
    wrong_period = cases["DD-06"]                                                   # the sample case: a statement and invoice from the wrong year
    drafted = cases["DD-03"]                                                        # its chase draft is made and approved in the tab, as a visitor would
    app = P.create_public_app(Settings(pages_burst=5000, pages_per_minute=60000))
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    threading.Thread(target=srv.run, daemon=True).start()
    while not srv.started: time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {}

    def save(name, png: bytes):
        im = Image.open(io.BytesIO(png)).convert("RGB")
        im = im.crop((0, 0, im.width - im.width % 2, im.height - im.height % 2))   # even, so the stated CSS size is exact at 2x
        im.save(OUT / f"{name}.webp", "WEBP", quality=84, method=6)
        manifest[name] = {"file": f"{name}.webp", "width": im.width // 2, "height": im.height // 2, "alt": ALT[name]}

    def region(page, selector, pad=16, max_h=None):
        box = page.locator(selector).first.bounding_box()
        vw = page.viewport_size["width"]
        x, y = max(0, box["x"] - pad), max(0, box["y"] - pad)
        w, h = min(vw - x, box["width"] + 2 * pad), box["height"] + 2 * pad
        if max_h: h = min(h, max_h)
        return {"x": x, "y": y, "width": w, "height": h}

    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            for vp in ({"width": 1280, "height": 860}, {"width": 390, "height": 844}):
                ctx = b.new_context(viewport=vp, device_scale_factor=2)
                ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort())
                page = ctx.new_page()
                page.goto(base + "/demo"); page.wait_for_selector("ol#rows li[data-job]")
                if vp["width"] == 1280:
                    page.locator(f"li[data-job='{wrong_period}'] .rowbtn").click(); page.wait_for_selector("#pv-box .compare")
                    page.mouse.move(5, 5); page.evaluate("document.activeElement && document.activeElement.blur()"); page.wait_for_timeout(300)
                    top = page.locator(".shell").bounding_box()["y"]
                    clip = {"x": 0, "y": top, "width": 1280, "height": 780}
                    save("queue", page.screenshot(clip=clip, full_page=True))
                    page.goto(f"{base}/demo#/job/{wrong_period}/review"); page.wait_for_selector("text=Outside the requested quarter"); page.wait_for_timeout(300)
                    clip = region(page, "section[aria-label='Finding']", max_h=600)
                    save("evidence", page.screenshot(clip=clip, full_page=True))
                    page.goto(f"{base}/demo#/job/{drafted}/draft"); page.wait_for_selector("text=Make a draft from the checklist")
                    page.click("text=Make a draft from the checklist"); page.wait_for_selector("[data-verb='approve']")
                    page.click("[data-verb='approve']"); page.wait_for_selector("h2:has-text('Approved message')")
                    page.mouse.move(5, 5); page.evaluate("document.activeElement && document.activeElement.blur(); window.scrollTo(0, 0)"); page.wait_for_timeout(300)
                    clip = region(page, "#chain")                                # measured at the top of the page: the clip is in page coordinates
                    save("chain", page.screenshot(clip=clip, full_page=True))
                    clip = region(page, "section[aria-label='Checklist source']")
                    save("checklist", page.screenshot(clip=clip, full_page=True))
                else:
                    page.wait_for_timeout(300)
                    top = page.locator(".shell").bounding_box()["y"]
                    clip = {"x": 0, "y": top, "width": 390, "height": 760}
                    save("queue-phone", page.screenshot(clip=clip, full_page=True))
                ctx.close()
            b.close()
    finally:
        srv.should_exit = True
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    sizes = {n: (OUT / m["file"]).stat().st_size for n, m in manifest.items()}
    print(json.dumps({"ok": True, "shots": {n: {"css": [m["width"], m["height"]], "bytes": sizes[n]} for n, m in manifest.items()}}))
    return 0


if __name__ == "__main__": sys.exit(main())
