"""Wake the public demo before showing or recording it (M10). A free Render web service sleeps when idle and takes about a minute to wake.

  python scripts/warmup.py https://<your-service>.onrender.com        pings /healthz until it answers (up to 3 minutes), then /readyz and the
                                                                        demo pages, and prints how long each took. Read-only: it sends no form.
Uses only the standard library; sends no cookies and no credentials."""
import json, sys, time, urllib.error, urllib.request
from urllib.parse import urlsplit

PAGES = ("/", "/demo", "/review/static/app.js", "/v1/me")


def get(url, timeout=70):
    req = urllib.request.Request(url, headers={"User-Agent": "docsdue-warmup/1"})
    t = time.monotonic()
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.status, r.read(), time.monotonic() - t


def main(argv) -> int:
    if len(argv) != 2: print(__doc__); return 2
    base = argv[1].rstrip("/")
    u = urlsplit(base)
    if u.scheme not in ("https", "http") or not u.netloc or u.path or u.query: print("REFUSED: give the site's base address, e.g. https://example.onrender.com"); return 2
    start, deadline = time.monotonic(), time.monotonic() + 180
    while True:
        try:
            status, body, took = get(base + "/healthz")
            if status == 200 and json.loads(body).get("ok"): break
        except (urllib.error.URLError, TimeoutError, ValueError, ConnectionError) as ex: print(f"  not up yet ({type(ex).__name__}); waiting...")
        if time.monotonic() > deadline: print("FAILED: the site did not answer /healthz within 3 minutes"); return 1
        time.sleep(5)
    print(f"awake after {time.monotonic() - start:.0f}s")
    try:
        status, body, took = get(base + "/readyz")
        print(f"/readyz {status} {body.decode()[:120]} ({took * 1000:.0f} ms)")
    except urllib.error.HTTPError as ex: print(f"/readyz {ex.code}: the database is not reachable, so the pilot form will show its failure state")
    for p in PAGES:
        try: status, body, took = get(base + p); print(f"{p} {status} ({len(body)} bytes, {took * 1000:.0f} ms)")
        except urllib.error.HTTPError as ex: print(f"{p} {ex.code}"); return 1
    print("ready: open the demo now; it stays awake while it has traffic")
    return 0


if __name__ == "__main__": sys.exit(main(sys.argv))
