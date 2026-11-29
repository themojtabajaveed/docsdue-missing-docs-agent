"""The public demo website (M10): a small, separate FastAPI app. It serves the landing page, the M9 review screen in demo mode over a
fixed synthetic dataset (read-only), the pilot request form, the privacy notice and health checks, and nothing else: no staff API, no sign-in,
no uploads, no client links, no workers, no model provider, no outbound connection. Start it with `python -m public.serve` (MDA_PUBLIC_DEMO=1).

Every response passes through Guard (a plain ASGI middleware): safe headers, the maintenance switch, allowed methods, a 16 KiB body limit (on
Content-Length and while streaming) and per-IP rate limits. Logs carry the method, a sanitised path, the status and the time taken, never a
request body or what a visitor typed."""
import json, logging, pathlib, re, time
from html import escape
from urllib.parse import parse_qs
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
import product
from api import review_pages, shells
from . import business, legal, pages, pilot
from .limits import Buckets, client_ip
from .settings import Settings

log = logging.getLogger("docsdue")
HERE = pathlib.Path(__file__).resolve().parent
SNAPSHOT = HERE / "demo_snapshot"
REVIEW_SHELL = pathlib.Path(review_pages.HERE) / "index.html"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob:; font-src 'self'; connect-src 'self'; form-action 'self'; "
       "frame-ancestors 'none'; base-uri 'none'")
HEADERS = [(b"content-security-policy", CSP.encode()), (b"strict-transport-security", b"max-age=31536000; includeSubDomains"),
           (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"), (b"x-frame-options", b"DENY"),
           (b"permissions-policy", b"accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), microphone=(), payment=(), usb=(), interest-cohort=()"),
           (b"cross-origin-opener-policy", b"same-origin"), (b"cross-origin-resource-policy", b"same-origin")]
OWNED = {k for k, _ in HEADERS} | {b"set-cookie"}
DEMO_ONLY = {"error": "demo_read_only", "message": "Demo only: nothing is saved or sent."}
READY_TTL = 15.0
STATIC_TYPES = {".css": "text/css", ".webp": "image/webp", ".png": "image/png"}
PUBLIC_GET = ("/", "/demo", "/pilot", "/pilot/thanks", "/privacy", "/healthz", "/readyz", "/static/public.css", "/v1/me")


def safe(text: str, limit: int = 200) -> str:
    """For logs: printable ASCII only (a visitor cannot forge a log line with CR/LF or escape codes), truncated."""
    return "".join(ch if 32 <= ord(ch) < 127 else f"\\x{ord(ch) & 0xff:02x}" for ch in text[:limit])


def wants_json(path: str) -> bool: return path.startswith("/v1/") or path in ("/healthz", "/readyz")


def error_response(status: int, path: str, detail: str | None = None, headers: dict | None = None) -> Response:
    if wants_json(path):
        return JSONResponse({"error": pages.ERRORS.get(status, pages.ERRORS[500])[0].lower().replace(" ", "_"), "message": detail or pages.ERRORS.get(status, pages.ERRORS[500])[1]},
                            status_code=status, headers=headers)
    return HTMLResponse(pages.error_page(status, detail), status_code=status, headers=headers)


class BodyTooLarge(Exception):
    pass


def stylesheet_assets(css: dict) -> frozenset:
    """The given stylesheets ({path: bytes}) and the fonts they name, each font checked against the review screen's font registry (a font that
    is not there stops start-up; nothing is guessed)."""
    fonts = {p.name for p in (review_pages.HERE / "fonts").iterdir() if p.suffix == ".woff2"}
    named = {m.decode() for data in css.values() for m in re.findall(rb'url\("(/review/static/fonts/[^"]+)"\)', data)}
    missing = sorted(u for u in named if u.rsplit("/", 1)[-1] not in fonts)
    if missing: raise RuntimeError(f"a stylesheet names fonts that are not registered: {missing}")
    return frozenset(css) | frozenset(named)


def public_css(static: dict) -> dict:
    return {"/static/" + name: data for name, (data, ctype) in static.items() if ctype == "text/css"}


def maintenance_assets(static: dict) -> frozenset:
    """What the maintenance page itself needs, taken from the registries: every stylesheet in the public static registry, and the fonts those
    stylesheets name. Only these answer during maintenance, and only to GET and HEAD; every other path stays 503."""
    return stylesheet_assets(public_css(static))


def unlimited_assets(static: dict) -> frozenset:
    """Stylesheets and fonts a visitor's browser fetches on every screen, taken from the registries: the public stylesheets, the review screen's
    stylesheet (review_pages.ASSETS) and every font they name. GET and HEAD for exactly these skip the per-address page limit (a touring
    visitor fetched them often enough to be refused, and the pages then rendered unstyled); every other check still applies to them, and every
    other path, the screen's script and the recorded data included, stays limited."""
    review_css = {"/review/static/" + name: (review_pages.HERE / name).read_bytes() for name, ctype in review_pages.ASSETS.items() if ctype == "text/css"}
    return stylesheet_assets({**public_css(static), **review_css})


class Guard:
    def __init__(self, app, settings: Settings, clock=time.monotonic, assets: frozenset = frozenset(), unlimited: frozenset = frozenset()):
        self.app, self.s, self.assets = app, settings, assets           # assets: what the maintenance page needs (maintenance_assets)
        self.unlimited = unlimited                                      # stylesheets and fonts outside the page limit (unlimited_assets)
        self.pages = Buckets(settings.pages_burst, settings.pages_per_minute / 60.0, clock=clock)
        self.pilot = Buckets(settings.per_ip_pilot_per_hour, settings.per_ip_pilot_per_hour / 3600.0, clock=clock)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http": return await self.app(scope, receive, send)
        started, path, method = time.monotonic(), scope.get("path", ""), scope.get("method", "GET")
        status = {"code": 0}

        head = method == "HEAD"
        if head: scope = {**scope, "method": "GET"}                      # HEAD is GET without the body

        async def send_safe(message):
            if head and message["type"] == "http.response.body": message = {**message, "body": b""}
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in OWNED]
                headers += HEADERS
                if path.startswith(("/v1/", "/demo")): headers.append((b"x-robots-tag", b"noindex, nofollow"))
                if not any(k.lower() == b"cache-control" for k, _ in headers): headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        async def reply(resp: Response):
            await resp(scope, receive, send_safe)

        try:
            if self.s.maintenance and path != "/healthz" and not (method in ("GET", "HEAD") and path in self.assets):
                return await reply(error_response(503, path, headers={"Retry-After": "600"}))
            if method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                return await reply(error_response(405, path))
            if path.startswith("/v1/") and method not in ("GET", "HEAD"):
                return await reply(JSONResponse(DEMO_ONLY, status_code=403))
            if method in ("PUT", "PATCH", "DELETE", "OPTIONS") or (method == "POST" and path != "/pilot"):
                return await reply(error_response(405, path))
            if path != "/healthz" and not (method in ("GET", "HEAD") and path in self.unlimited):
                ip = client_ip(scope, self.s.trust_proxy)
                ok, wait = (self.pilot if method == "POST" else self.pages).take(ip)
                if not ok: return await reply(error_response(429, path, headers={"Retry-After": str(wait)}))
            length = next((v for k, v in scope.get("headers") or [] if k == b"content-length"), None)
            if length is not None and (not length.isdigit() or int(length) > self.s.max_body):
                return await reply(error_response(413, path))
            seen = {"n": 0}
            cap = self.s.max_body

            async def receive_capped():
                message = await receive()
                if message["type"] == "http.request":
                    seen["n"] += len(message.get("body", b""))
                    if seen["n"] > cap: raise BodyTooLarge()
                return message
            try: await self.app(scope, receive_capped, send_safe)
            except BodyTooLarge:
                if not status["code"]: await reply(error_response(413, path))
        finally:
            log.info("%s %s %s %.0fms", method, safe(path), status["code"], (time.monotonic() - started) * 1000)


def load_snapshot(directory: pathlib.Path = SNAPSHOT) -> dict:
    index = json.loads((directory / "index.json").read_text())
    files = {}
    for key, r in index["responses"].items():
        if "file" in r:
            p = (directory / r["file"]).resolve()
            if directory.resolve() not in p.parents: raise ValueError(f"snapshot file outside the snapshot: {r['file']}")
            files[key] = p.read_bytes()
    return {"index": index, "files": files}


def demo_shell(built_at: str | None, sample: bool = False) -> bytes:
    html = shells.fill(REVIEW_SHELL.read_bytes()).decode()             # the staff review shell, its {{product}} slots filled
    as_of = (f'<span class="demo-tools-date">Sample dataset built on <time datetime="{built_at[:10]}">{pages.uk_date(built_at)}</time>.</span>'
             if built_at else "")
    n = escape(product.NAME)
    # the banner is exactly pages.DEMO_BANNER and nothing else; the demo's two controls sit in their own bar under it. "Upload documents" is a
    # plain button, never a file input: it accepts no file and says so (app.js); "Reset demo" clears this tab's changes (they live in memory only)
    banner = (f'<p class="demo-banner" role="region" aria-label="About this demo">{escape(pages.DEMO_BANNER)}</p>\n'
              f'<div class="demo-tools" role="region" aria-label="Demo controls">'
              f'<button type="button" id="demo-upload" data-nav-only aria-describedby="demo-upload-msg" data-refusal="{escape(pages.UPLOAD_REFUSAL)}">Upload documents</button>'
              f'<button type="button" id="demo-reset" data-nav-only>Reset demo</button>{as_of}<a href="/">About {n}</a>'
              f'<p id="demo-upload-msg" class="demo-upload-msg" role="status"></p></div>\n')
    as_of_meta = f'\n<meta name="mda-as-of" content="{built_at[:10]}">' if built_at else ""      # deadlines count from the dataset's own date
    if sample: as_of_meta += '\n<meta name="mda-sample-cases" content="1">'                         # the hands-on sample cases (see /demo/cases.json)
    out = (html.replace(f"<title>{n}: review</title>", f'<title>{n} demo: review queue</title>\n<meta name="mda-demo" content="1">\n' + pages.ICON_LINKS + as_of_meta)
               .replace('<div class="shell">', banner + '<div class="shell">', 1)
               .replace("Synthetic demo data · runs on this machine only · the system never sends email: you send an approved chase from your own mailbox",
                        "Sample data only · changes stay in this tab and reset · the system never sends email: in the real product a person sends an approved chase from their own mailbox"
                        + '<span aria-hidden="true"> · </span>' + business.legal_links()))
    for must in ('name="mda-demo"', escape(pages.DEMO_BANNER), 'id="demo-upload"', 'id="demo-reset"', f"{n} demo",
                 "changes stay in this tab and reset · the system never sends email"):
        if must not in out: raise RuntimeError(f"the review shell changed; the demo shell lacks {must!r}")
    return out.encode()


def create_public_app(settings: Settings, snapshot_dir: pathlib.Path = SNAPSHOT, store=pilot.store, clock=time.time) -> FastAPI:
    # redirect_slashes=False: Starlette's "/x/" -> "/x" redirect is absolute, built from the visitor's Host header and always http:// behind a
    # TLS proxy, so a forged Host steered it and every redirect downgraded to plain HTTP. A trailing slash is now a plain 404.
    app = FastAPI(title=f"{product.NAME} public demo", docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    snap = load_snapshot(snapshot_dir)
    index, files = snap["index"], snap["files"]
    built_at = index.get("built_at")
    built_day = built_at[:10] if built_at else None
    sample = index.get("kind") == "sample_cases"
    shell = demo_shell(built_at, sample)
    # the sample cases' notes and each case's recorded steps (scripts/build_sample_demo.py): data for the screen, read-only, the same for everyone
    cases = {"status": "Sample cases built from docs/sample_demo/docsdue-fixture-test-manifest.csv (PROPOSED ONLY).", "cases": index.get("cases", []),
             "not_built": index.get("not_built", {})} if sample else None
    static = {str(f.relative_to(HERE / "static").as_posix()): (f.read_bytes(), STATIC_TYPES[f.suffix])      # a fixed set, read once: no path handling
              for f in (HERE / "static").rglob("*") if f.is_file() and f.suffix in STATIC_TYPES}
    app.include_router(review_pages.make_router(serve_shell=False))

    @app.get("/healthz")
    def healthz(): return {"ok": True}

    ready = {"at": None, "ok": None}                                      # one database check per READY_TTL seconds, however often /readyz is asked

    @app.get("/readyz")
    def readyz():
        if not settings.database_url: return {"ok": True, "database": "not_configured", "pilot_form": settings.form_closed_reason or "open"}
        now = time.monotonic()
        if ready["at"] is None or now - ready["at"] >= READY_TTL:
            try:
                con = pilot.connect(settings.database_url)
                try:
                    with con, con.cursor() as cur: pilot.timeouts(cur); cur.execute("SELECT 1 FROM docsdue.request_counts()")
                finally: con.close()
                ready["ok"] = True
            except Exception as ex:                                      # the reason class only: never the connection string or server message
                log.warning("readyz database check failed: %s", type(ex).__name__)
                ready["ok"] = False
            ready["at"] = now
        if ready["ok"]: return {"ok": True, "database": "reachable", "pilot_form": settings.form_closed_reason or "open"}
        return JSONResponse({"ok": False, "database": "unreachable"}, status_code=503)

    @app.get("/static/{name:path}")
    def public_static(name: str):
        if name not in static: return error_response(404, "/static/" + name)
        data, ctype = static[name]
        return Response(data, media_type=ctype, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/", response_class=HTMLResponse)
    def landing(): return pages.landing(built_day, len(index.get("cases", [])) or index.get("jobs", 0))

    @app.get("/demo", response_class=HTMLResponse)
    def demo(): return HTMLResponse(shell)

    @app.get("/demo/cases.json")
    def demo_cases():
        if cases is None: return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse(cases)

    @app.get("/favicon.svg")
    def favicon(): return Response(pages.favicon(), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=3600"})

    # Crawl hygiene: the API and the ops probes are not crawlable; /demo stays out of search through its noindex header, not a
    # Disallow, so crawlers can still see that header. The sitemap lists only the public content pages.
    ROBOTS_TXT = ("User-agent: *\n"
                  "Disallow: /v1/\n"
                  "Disallow: /healthz\n"
                  "Disallow: /readyz\n"
                  "\nSitemap: https://docsdue.uk/sitemap.xml\n")
    SITEMAP_XML = ('<?xml version="1.0" encoding="UTF-8"?>\n'
                   '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                   + "".join(f"  <url><loc>https://docsdue.uk{p}</loc></url>\n" for p in
                             ("/", "/trust", "/privacy", "/terms", "/cookies", "/refunds", "/accessibility"))
                   + "</urlset>\n")

    @app.get("/robots.txt")
    def robots_txt(): return Response(ROBOTS_TXT, media_type="text/plain", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/sitemap.xml")
    def sitemap_xml(): return Response(SITEMAP_XML, media_type="application/xml", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/trust", response_class=HTMLResponse)
    def trust(): return pages.trust(built_at, index.get("cases"), index.get("not_built"))

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(): return legal.privacy(settings.operator_name, settings.contact_email)

    @app.get("/terms", response_class=HTMLResponse)
    def terms(): return legal.terms()

    @app.get("/cookies", response_class=HTMLResponse)
    def cookies(): return legal.cookies()

    @app.get("/refunds", response_class=HTMLResponse)
    def refunds(): return legal.refunds()

    @app.get("/accessibility", response_class=HTMLResponse)
    def accessibility(): return legal.accessibility()

    @app.get("/pilot", response_class=HTMLResponse)
    def pilot_get(): return pages.pilot_form(pilot.make_token(settings.form_secret, clock()), closed=settings.form_closed_reason)

    @app.get("/pilot/thanks", response_class=HTMLResponse)
    def pilot_thanks(): return pages.pilot_thanks()

    @app.post("/pilot")
    async def pilot_post(request: Request):
        if settings.form_closed_reason: return HTMLResponse(pages.pilot_form("", closed=settings.form_closed_reason), status_code=403)
        ctype = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ctype != "application/x-www-form-urlencoded": return error_response(415, "/pilot")
        raw = await request.body()
        try: form = parse_qs(raw.decode("utf-8", errors="strict"), keep_blank_values=True, strict_parsing=False, max_num_fields=12)
        except (UnicodeDecodeError, ValueError): return error_response(415, "/pilot", "That form could not be read. Nothing was saved.")
        now = clock()                                                     # one reading: the token is checked against the same instant
        fresh = pilot.make_token(settings.form_secret, now)
        if (form.get("website") or [""])[0]:                              # the honeypot: look successful, store nothing
            log.info("pilot_request refused reason=honeypot")
            return RedirectResponse("/pilot/thanks", status_code=303)
        why = pilot.check_token(settings.form_secret, (form.get("t") or [""])[0], now)
        values, errors = pilot.validate(form)
        if why:
            log.info("pilot_request refused reason=%s", why)
            msg = {"too_fast": "That was sent very quickly. Please check the form and send it again.",
                   "expired": "This form was open for a long time. Please send it again."}.get(why, "This form has expired. Please send it again.")
            return HTMLResponse(pages.pilot_form(fresh, values=values, failure=msg), status_code=400)
        if errors:
            log.info("pilot_request refused reason=invalid fields=%s", ",".join(sorted(errors)))
            return HTMLResponse(pages.pilot_form(fresh, errors=errors, values=values, failure="Nothing was saved." if "_form" in errors else None), status_code=422)
        try: store(settings.database_url, values, pages.NOTICE_VERSION, settings.site_pilot_per_day, settings.site_pilot_total)
        except pilot.Closed:
            log.warning("pilot_request refused reason=site_cap")
            return HTMLResponse(pages.pilot_form(fresh, values=values, failure="We cannot take more requests today. Nothing was saved. Please try again tomorrow."), status_code=503)
        except Exception as ex:
            log.error("pilot_request failed reason=%s", type(ex).__name__)
            return HTMLResponse(pages.pilot_form(fresh, values=values, failure="We could not save your request. Nothing was saved. Please try again in a few minutes."), status_code=503)
        return RedirectResponse("/pilot/thanks", status_code=303)

    # ---- the demo dataset: exactly the recorded GET answers, nothing else
    @app.get("/v1/me")
    def me(): return index["me"]

    @app.get("/v1/tenants/{rest:path}")
    def snapshot(rest: str):
        key = "/v1/tenants/" + rest
        r = index["responses"].get(key)
        if r is None: return JSONResponse({"error": "not_found"}, status_code=404)
        if "file" in r: return Response(files[key], media_type=r["type"], headers={"Cache-Control": "public, max-age=3600"})
        return JSONResponse(r["json"], status_code=r["status"])

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, ex: StarletteHTTPException):
        return error_response(ex.status_code if ex.status_code in pages.ERRORS else 500, request.url.path)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, ex: RequestValidationError):
        return error_response(404, request.url.path)

    @app.exception_handler(Exception)
    async def crash(request: Request, ex: Exception):
        if isinstance(ex, BodyTooLarge): return error_response(413, request.url.path)
        log.error("unhandled %s on %s", type(ex).__name__, safe(request.url.path))
        return error_response(500, request.url.path)

    guard = Guard(app, settings, assets=maintenance_assets(static), unlimited=unlimited_assets(static))
    guard.fastapi = app                                                   # for the route inventory test
    return guard
