"""The public demo site (M10) over HTTP, without a database (storage is a recording fake). Part of: make test-public.

Proves: the app starts only with MDA_PUBLIC_DEMO=1 and exposes exactly its listed routes; safe headers and no cookie on every response,
including errors; the banner and the honest claims on every page; no inline script or style; the demo dataset is read-only and identical for
every visitor; the pilot form's validation, honeypot, time token, closed states, success and failure states; rate limits and the proxy rule;
body and method limits; and the abuse cases of docs/milestones/M10_PLAN.md section 10 (oversized, malformed, injection, CRLF, path traversal,
enumeration, repeated posts, open redirect, SSRF, log injection). It also proves the app opens no outbound connection and reads no key."""
import collections, datetime as dt, hashlib, html, json, logging, pathlib, re, socket, subprocess, sys
import pytest
from fastapi.testclient import TestClient
from public import app as P, business, pages, pilot
from public.settings import NotPublicDemo, Settings, from_env

ROOT = pathlib.Path(__file__).resolve().parents[1]
SNAP = json.loads((ROOT / "src/public/demo_snapshot/index.json").read_text())
T = SNAP["tenant_id"]
OPEN = dict(database_url="postgresql://fake.invalid/db", operator_name="Example Operator (test)", contact_email="privacy@example.test", form_secret=b"k" * 32)


class Clock:
    """Time for the form token: each read moves on 10 seconds, so a test's form is never 'too fast' unless it asks to be."""
    def __init__(self, t=1_800_000_000.0): self.t = t
    def __call__(self): self.t += 10; return self.t


class Store:
    def __init__(self, fail=None): self.rows, self.fail = [], fail
    def __call__(self, url, values, notice, per_day, total):
        if self.fail: raise self.fail
        self.rows.append(values); return "00000000-0000-4000-8000-000000000001"


def frozen_limits(guard, at: float = 1_000.0):
    """Stop the per-address buckets' clock: no token is refilled while a test runs, so a count of requests gives the same answer on a fast
    machine and a loaded one (the buckets otherwise refill on the real monotonic clock, 10 a second for pages at the launch settings)."""
    guard.pages.clock = guard.pilot.clock = lambda: at
    return guard


def site(store=None, clock=None, **kw):
    st = store if store is not None else Store()
    app = P.create_public_app(Settings(**{**OPEN, **kw}), store=st, clock=clock or Clock())
    return TestClient(app, raise_server_exceptions=False), st, app


def token(c): return re.search(r'name="t" value="([^"]+)"', c.get("/pilot").text).group(1)


def good(c, **over):
    return {"t": token(c), "website": "", "name": "Ada Lovelace", "firm": "Lovelace & Co", "email": "ada@lovelace.example.test", "message": "Hello", "consent": "yes", **over}


def post(c, data, headers=None):
    """POST /pilot as a browser would (form-encoded); a str or bytes body is sent exactly as given."""
    if isinstance(data, (str, bytes)):
        return c.post("/pilot", content=data, headers={"content-type": "application/x-www-form-urlencoded", **(headers or {})}, follow_redirects=False)
    return c.post("/pilot", data=data, headers=headers, follow_redirects=False)


# ============================================================================================ start-up and surface
def test_the_site_starts_only_in_public_demo_mode(monkeypatch):
    with pytest.raises(NotPublicDemo): from_env({})
    with pytest.raises(NotPublicDemo): from_env({"MDA_PUBLIC_DEMO": "true"})
    s = from_env({"MDA_PUBLIC_DEMO": "1"})
    assert s.form_open is False and s.form_closed_reason == "switched_off" and len(s.form_secret) == 32, "the form is off unless switched on; a random form secret"
    assert from_env({"MDA_PUBLIC_DEMO": "1", "DATABASE_URL": "x"}).form_closed_reason == "switched_off", "a database alone does not open it: off at launch"
    assert from_env({"MDA_PUBLIC_DEMO": "1", "DOCSDUE_PILOT_FORM": "off", "DATABASE_URL": "x"}).form_closed_reason == "switched_off"
    assert from_env({"MDA_PUBLIC_DEMO": "1", "DOCSDUE_PILOT_FORM": "on"}).form_closed_reason == "no_database", "switched on, still closed without a database"
    assert from_env({"MDA_PUBLIC_DEMO": "1", "DOCSDUE_PILOT_FORM": "on", "DATABASE_URL": "x"}).form_open
    monkeypatch.setattr(business, "CONTACT_EMAIL", "x@y.test\r\nBcc: a@b.test")                 # the operator's details are constants (business.py)
    s = from_env({"MDA_PUBLIC_DEMO": "1", "DOCSDUE_PILOT_FORM": "on", "DATABASE_URL": "postgresql://h/d"})
    assert s.contact_email is None and s.form_closed_reason == "operator_not_set", "an unusable contact address closes the form instead of being shown"
    r = subprocess.run([sys.executable, "-m", "public.serve"], cwd=ROOT / "src", env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "REFUSED" in r.stderr


def test_the_site_has_exactly_its_listed_routes_and_no_staff_api():
    _, _, app = site()
    def flat(routes):                                                     # FastAPI nests an included router as one route
        for r in routes:
            if hasattr(r, "original_router"): yield from flat(r.original_router.routes)
            else: yield r
    paths = sorted({r.path for r in flat(app.fastapi.routes)})
    assert paths == ["/", "/accessibility", "/cookies", "/demo", "/demo/cases.json", "/favicon.svg", "/healthz", "/pilot", "/pilot/thanks", "/privacy", "/readyz",
                     "/refunds", "/review/static/fonts/{name}", "/review/static/{name}", "/robots.txt", "/sitemap.xml", "/static/{name:path}", "/terms", "/trust", "/v1/me", "/v1/tenants/{rest:path}"], paths
    c, _, _ = site()
    for p in ("/review", "/staff", "/u/abc", "/docs", "/openapi.json", "/redoc", "/v1/tenants/" + T + "/jobs/x/uploads"):
        assert c.get(p).status_code == 404, p


def test_the_public_app_loads_no_staff_worker_provider_or_mail_module_and_reads_no_key():
    code = ("import sys; sys.path.insert(0, 'src'); from public.settings import from_env; from public.app import create_public_app; "
            "create_public_app(from_env({'MDA_PUBLIC_DEMO': '1'})); "
            "print(sorted(m for m in sys.modules if m.split('.')[0] in ('jwt', 'httpx', 'requests', 'smtplib', 'extraction', 'extract', 'dispatch', 'intake', 'drafts', 'mdb', 'requirements')))")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin:/bin"})
    assert r.returncode == 0 and r.stdout.strip() == "[]", (r.stdout, r.stderr[-500:])
    src = "\n".join(p.read_text() for p in (ROOT / "src/public").rglob("*.py"))
    assert not re.search(r"_API_KEY|GEMINI|GROQ|OPENAI|urllib\.request|http\.client|smtplib|\bimport requests|\bfrom requests|requests\.(get|post|put|request|Session)\b|httpx", src), "no key is read and no outbound client exists"


def test_no_outbound_connection_is_opened_while_every_page_is_served(monkeypatch):
    opened = []
    real = socket.socket.connect
    def connect(self, addr): opened.append(addr); return real(self, addr)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: opened.append(a) or (_ for _ in ()).throw(OSError("blocked")))
    c, st, _ = site()
    for p in ("/", "/demo", "/pilot", "/privacy", "/healthz", "/v1/me", *list(SNAP["responses"])[:40], "/nope"): c.get(p)
    assert post(c, good(c)).status_code == 303 and st.rows
    assert opened == [], f"the public app opened {opened}"


# ============================================================================================ headers, banner, honesty
HTML_PAGES = ("/", "/demo", "/pilot", "/privacy", "/trust", "/pilot/thanks", "/no-such-page")


def test_every_response_has_the_safe_headers_and_none_sets_a_cookie():
    c, _, _ = site()
    probes = [("GET", p) for p in (*HTML_PAGES, "/healthz", "/readyz", "/v1/me", "/static/public.css", "/review/static/app.js", "/review/static/fonts/ibm-plex-sans.LICENSE.txt")]
    probes += [("POST", "/v1/tenants/x"), ("DELETE", "/"), ("POST", "/demo")]
    for m, p in probes:
        r = c.request(m, p)
        h = r.headers
        assert h["content-security-policy"] == P.CSP and "unsafe-inline" not in P.CSP and "frame-ancestors 'none'" in P.CSP, p
        assert h["strict-transport-security"].startswith("max-age=31536000") and h["x-content-type-options"] == "nosniff", p
        assert h["referrer-policy"] == "no-referrer" and h["x-frame-options"] == "DENY" and "camera=()" in h["permissions-policy"], p
        assert h["cross-origin-opener-policy"] == "same-origin" and h["cross-origin-resource-policy"] == "same-origin", p
        assert "set-cookie" not in h, (m, p)
        assert h.get_list("content-security-policy") == [P.CSP], "one CSP, not one per layer"
    assert c.get("/v1/me").headers["x-robots-tag"] == "noindex, nofollow" and c.get("/demo").headers["x-robots-tag"] == "noindex, nofollow"


def test_every_page_carries_the_banner_and_no_inline_script_or_style():
    c, _, _ = site()
    for p in HTML_PAGES:
        html = c.get(p).text
        assert (pages.DEMO_BANNER if p == "/demo" else pages.BANNER) in html, p
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I) and not re.search(r"\sstyle\s*=", html, re.I) and not re.search(r"\son[a-z]+\s*=", html, re.I), p
        assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", html.replace('href="mailto:', 'href="x')), f"{p} loads nothing from another origin"
    demo = c.get("/demo").text
    assert '<meta name="mda-demo" content="1">' in demo and pages.DEMO_BANNER in demo and SNAP["built_at"][:10] in demo


def test_the_claims_are_honest():
    c, _, _ = site()
    box = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.search(r'<section class="honest[^"]*".*?</section>', c.get("/").text, re.S).group(0)))
    for must in ("hands-on demo on sample data", "21 made-up cases covering common document-checking scenarios", "not deployed to any firm", "no firm is using it",
                 "The system never sends email", "nothing is saved or sent", "not production-ready", "no security certification or compliance accreditation"):
        assert must in box, f"the landing page's honest box says: {must}"
    text = re.sub(r"<[^>]+>", " ", " ".join(c.get(p).text for p in ("/", "/privacy", "/pilot", "/demo")))
    text = re.sub(r"\s+", " ", text)
    for must in ("hands-on demo on sample data", "21 made-up cases covering common document-checking scenarios", "not deployed to any firm", "no firm is using it",
                 "The system never sends email", "nothing is saved or sent", "not production-ready", "no security certification or compliance accreditation"):
        assert must in text, must
    for never in (r"(?<!not )production-ready", r"trusted by", r"testimonial", r"ISO ?27001", r"SOC ?2", r"GDPR[- ]compliant", r"Cyber Essentials", r"\bcustomers?\b",
                  r"\d+ (firms|practices) (use|trust)", r"bank-grade", r"military-grade", r"guarantee"):
        assert not re.search(never, text, re.I), never


# ============================================================================================ the demo dataset (read-only, the same for everyone)
def test_the_demo_api_serves_exactly_the_recorded_answers():
    c, _, _ = site(pages_burst=10_000)
    assert c.get("/v1/me").json() == SNAP["me"] and SNAP["me"]["memberships"][0]["role"] == "read_only" and SNAP["me"]["demo"] is True
    for key, rec in SNAP["responses"].items():
        r = c.get(key)
        assert r.status_code == rec["status"], key
        if "json" in rec: assert r.json() == rec["json"], key
        else: assert r.headers["content-type"] == rec["type"] and r.content[:8] == b"\x89PNG\r\n\x1a\n", key
    assert c.get(f"/v1/tenants/{T}/clients?limit=200").json() == SNAP["responses"][f"/v1/tenants/{T}/clients"]["json"], "the query string is ignored"
    q = SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]
    assert len(q["items"]) == len(SNAP["cases"]) == 21 and not [x for x in q["items"] if "[" in x["client"] or x["title"].startswith("Year end")]


def test_no_visitor_can_change_what_another_visitor_sees():
    c, _, _ = site()
    before = hashlib.sha256((ROOT / "src/public/demo_snapshot/index.json").read_bytes()).hexdigest()
    first = {k: c.get(k).content for k in list(SNAP["responses"])[:30]}
    d = next(iter(k for k in SNAP["responses"] if k.endswith("/drafts") and SNAP["responses"][k]["json"]["items"]))
    did = SNAP["responses"][d]["json"]["items"][0]["id"]
    for m, path, body in (("POST", f"/v1/tenants/{T}/drafts/{did}/approvals", {"message_sha256": "0" * 64}), ("POST", f"/v1/tenants/{T}/drafts/{did}/handoffs", {"kind": "gmail"}),
                          ("POST", f"/v1/tenants/{T}/drafts/{did}/send-report", {"kind": "sent_unchanged"}), ("PUT", f"/v1/tenants/{T}/jobs/x/checklist", {}),
                          ("PATCH", f"/v1/tenants/{T}/clients/x", {"name": "x"}), ("DELETE", f"/v1/tenants/{T}/queue", None), ("POST", f"/v1/tenants/{T}/send-intents", {}),
                          ("POST", f"/v1/tenants/{T}/jobs/x/uploads", None)):
        r = c.request(m, path, json=body)
        assert r.status_code == 403 and r.json() == P.DEMO_ONLY, (m, path)
    assert {k: c.get(k).content for k in first} == first
    assert hashlib.sha256((ROOT / "src/public/demo_snapshot/index.json").read_bytes()).hexdigest() == before


def test_ids_and_other_tenants_cannot_be_enumerated():
    c, _, _ = site()
    some = next(k for k in SNAP["responses"] if "/jobs/" in k and k.count("/") == 5)
    jid = some.split("/")[-1]
    for p in (f"/v1/tenants/00000000-0000-0000-0000-000000000000/jobs/{jid}", f"/v1/tenants/{T}/jobs/{jid[:-1]}{'1' if jid[-1] == '0' else '0'}", f"/v1/tenants/{T}/jobs/{jid}/../..",
              f"/v1/tenants/{T}/jobs/{jid.upper()}", f"/v1/tenants/{T}/board", f"/v1/tenants/{T}/members", f"/v1/tenants/{T}"):
        r = c.get(p)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}, p


def test_the_snapshot_is_synthetic_and_holds_no_secret():
    raw = (ROOT / "src/public/demo_snapshot/index.json").read_text()
    assert not re.search(r"eyJ[A-Za-z0-9_\-]{10,}\.|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_|PRIVATE KEY|Bearer\s", raw)
    emails = set(re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", raw))
    assert emails and all(e.endswith(".example.test") for e in emails), sorted(e for e in emails if not e.endswith(".example.test"))
    assert "(SYNTHETIC)" in raw


# ============================================================================================ the pilot form
def test_a_valid_request_is_stored_once_and_answered_with_a_fixed_redirect():
    c, st, _ = site()
    r = post(c, good(c, name="  Adá Lovelace\u200b  ", message="Line one\r\nLine two"))
    assert r.status_code == 303 and r.headers["location"] == "/pilot/thanks"
    assert st.rows == [{"name": "Adá Lovelace", "firm": "Lovelace & Co", "email": "ada@lovelace.example.test", "message": "Line one\nLine two"}], "NFC, control characters removed, trimmed"
    page = c.get("/pilot/thanks").text
    assert "Your request has been saved" in page and "Nothing has been sent to you automatically" in page


@pytest.mark.parametrize("field, value, message", [
    ("name", "", "Enter your name."), ("firm", "   ", "Enter your firm's name."), ("email", "", "Enter your work email."),
    ("email", "not-an-email", "Enter one email address"), ("email", "a@b.test\r\nBcc: victim@evil.example", "Enter one email address"),
    ("email", "a@b.test, c@d.test", "Enter one email address"), ("name", "x" * 101, "under 100"), ("message", "x" * 2001, "under 2,000"),
    ("consent", "", "Tick to confirm")])
def test_invalid_requests_are_refused_and_nothing_is_stored(field, value, message):
    c, st, _ = site()
    r = post(c, good(c, **{field: value}))
    assert r.status_code == 422 and message in html.unescape(r.text) and 'aria-invalid="true"' in r.text and st.rows == []


def test_unknown_or_repeated_fields_are_refused():
    c, st, _ = site()
    assert post(c, {**good(c), "role": "admin"}).status_code == 422
    body = "&".join(f"{k}={v}" for k, v in good(c).items()) + "&email=second@x.test"
    r = post(c, body)
    assert r.status_code == 422 and "Nothing was saved" in r.text and st.rows == []


def test_the_honeypot_looks_successful_and_stores_nothing():
    c, st, _ = site()
    r = post(c, good(c, website="https://spam.example"))
    assert r.status_code == 303 and r.headers["location"] == "/pilot/thanks" and st.rows == []


def test_the_time_token_refuses_bots_old_forms_and_forgeries():
    clock = Clock()
    c, st, _ = site(clock=clock, per_ip_pilot_per_hour=100)              # refused attempts count towards the limit; this test makes many
    t = token(c); d = good(c, t=t)
    clock.t = int(t.split(".")[0]) - 9                                     # the next reading is 1 second after the form was shown
    assert post(c, d).status_code == 400 and st.rows == []
    t = token(c); d = good(c, t=t)
    clock.t = int(t.split(".")[0]) + 3 * 3600
    r = post(c, d)
    assert r.status_code == 400 and "open for a long time" in r.text and st.rows == []
    for forged in ("", "123", "9999999999.00", t.split(".")[0] + "." + "0" * 64, "abc.def"):
        assert post(c, good(c, t=forged)).status_code == 400, forged
    assert st.rows == []
    assert pilot.check_token(b"k" * 32, pilot.make_token(b"other" * 8, 100), 110) == "bad_token", "a token from another secret is refused"


def test_closed_states_collect_nothing():
    for kw, text in ((dict(database_url=None), "nowhere safe to store"), (dict(operator_name=None), "operator's name and contact address"),
                     (dict(contact_email=None), "operator's name and contact address"), (dict(pilot_form=False), "closed at the moment")):
        c, st, _ = site(**kw)
        page = html.unescape(c.get("/pilot").text)
        assert text in page and "<form" not in page, kw
        assert c.post("/pilot", data={"name": "x"}, follow_redirects=False).status_code == 403 and st.rows == [], kw
        assert (f'href="mailto:{business.CONTACT_EMAIL}"' in page.split("<footer")[0]) == (kw.get("operator_name", 1) is not None and kw.get("contact_email", 1) is not None), \
            "a closed form points to the contact address, unless the operator's details are what is missing"


def render_env() -> dict:
    """render.yaml's environment, read the way Render reads it: each "- key:" with its literal "value:" (a generateValue becomes a random value)."""
    out = {}
    for key, body in re.findall(r"^\s+- key: (\w+)[^\n]*\n((?:\s+(?!- )\w+:[^\n]*\n)*)", (ROOT / "render.yaml").read_text(), re.M):
        value = re.search(r'^\s+value:\s*"?([^"\n#]*?)"?\s*(#.*)?$', body, re.M)
        out[key] = value.group(1) if value else ("g" * 40 if "generateValue: true" in body else None)
    return out


def test_render_yaml_launches_without_a_database_and_with_the_form_off():
    """The Render Blueprint asks for a value for every "sync: false" entry, so render.yaml has none: no DATABASE_URL, because the pilot form
    is off and the site uses no database. Started with exactly that environment, the site is up, says there is no database, and the form is
    closed and collects nothing."""
    text = (ROOT / "render.yaml").read_text()
    env = render_env()
    assert "DATABASE_URL" not in env and not re.search(r"(?m)^\s*-?\s*key:\s*DATABASE_URL", text) and "sync: false" not in text, sorted(env)
    assert env["DOCSDUE_PILOT_FORM"] == "off" and env["MDA_PUBLIC_DEMO"] == "1" and env["MDA_MAINTENANCE"] == "0" and None not in env.values(), env
    s = from_env(env)
    assert s.database_url is None and s.form_closed_reason == "switched_off" and not s.form_open
    calls = []
    c = TestClient(P.create_public_app(s, store=lambda *a, **k: calls.append(a)), raise_server_exceptions=False)
    assert c.get("/healthz").status_code == 200
    assert c.get("/readyz").json() == {"ok": True, "database": "not_configured", "pilot_form": "switched_off"}
    assert "<form" not in c.get("/pilot").text and c.post("/pilot", data={"name": "Ada"}).status_code == 403 and calls == []


def test_the_pilot_form_is_off_at_launch_and_the_page_shows_the_contact_address():
    assert re.search(r'key: DOCSDUE_PILOT_FORM\b[^\n]*\n\s*value: "off"', (ROOT / "render.yaml").read_text()), "render.yaml launches with the form off"
    c = TestClient(P.create_public_app(from_env({"MDA_PUBLIC_DEMO": "1"})), raise_server_exceptions=False)                # the environment render.yaml gives
    page = html.unescape(c.get("/pilot").text)
    assert "<form" not in page and "Pilot requests are closed at the moment." in page and f"To ask about a pilot, email {business.CONTACT_EMAIL}." in re.sub(r"<[^>]+>", "", page)
    assert c.get("/readyz").json()["pilot_form"] == "switched_off"


def test_storage_failure_and_the_site_cap_are_clear_and_save_nothing():
    c, _, _ = site(store=Store(fail=RuntimeError("password=hunter2 host=db.internal")))
    r = post(c, good(c))
    assert r.status_code == 503 and "We could not save your request. Nothing was saved." in r.text and "hunter2" not in r.text and "db.internal" not in r.text
    c, _, _ = site(store=Store(fail=pilot.Closed()))
    r = post(c, good(c))
    assert r.status_code == 503 and "cannot take more requests today" in r.text


def test_an_injected_value_is_stored_as_given_and_shown_only_as_text():
    c, st, _ = site()
    evil = {"name": "Robert'); DROP TABLE pilot_requests;--", "firm": '<script>alert(1)</script><img src=x onerror=alert(1)>', "message": "=HYPERLINK(\"http://evil\")"}
    r = post(c, good(c, **evil, email="x@y.test"))
    assert r.status_code == 303 and st.rows[0]["name"] == evil["name"] and st.rows[0]["firm"] == evil["firm"]
    r = post(c, good(c, **evil, email="bad"))
    assert "<script>alert(1)</script>" not in r.text and "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text and "onerror=alert(1)>" not in r.text.replace("&gt;", ">").split("value=")[0]
    assert pilot.neutral("=HYPERLINK(1)") == "'=HYPERLINK(1)" and pilot.neutral("+1") == "'+1" and pilot.neutral("-1") == "'-1" and pilot.neutral("@x") == "'@x" and pilot.neutral("ok") == "ok"


# ============================================================================================ limits and abuse
def test_oversized_and_malformed_bodies_are_refused():
    c, st, _ = site(per_ip_pilot_per_hour=100)
    r = c.post("/pilot", content=b"a" * 20_000, headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413 and pages.BANNER in r.text
    def chunks():
        for _ in range(40): yield b"name=" + b"a" * 1000 + b"&"
    r = c.post("/pilot", content=chunks(), headers={"content-type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413, "a streamed body without Content-Length is capped too"
    assert c.post("/pilot", json={"name": "x"}).status_code == 415
    assert c.post("/pilot", content=b"name=%ff%fe", headers={"content-type": "application/x-www-form-urlencoded"}).status_code in (400, 415, 422)
    assert c.post("/pilot", content=b"\xff\xfe\x00", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 415
    assert c.post("/pilot", content="&".join(f"f{i}=1" for i in range(50)), headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 415
    assert c.post("/pilot", content=b"{not json", headers={"content-type": "application/json"}).status_code == 415
    r = c.post(f"/v1/tenants/{T}/queue", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 403 and r.json() == P.DEMO_ONLY
    assert c.get("/", headers={"content-length": "abc"}).status_code == 413
    r = c.post("/pilot", content=b"name=x", headers={"content-type": "application/x-www-form-urlencoded", "content-length": "999999"})
    assert r.status_code == 413, "a declared length over the cap is refused before anything is read"
    assert st.rows == []


def test_methods_other_than_get_and_the_form_post_are_refused():
    c, _, _ = site()
    for m, p in (("DELETE", "/"), ("PUT", "/pilot"), ("PATCH", "/privacy"), ("POST", "/"), ("POST", "/demo"), ("OPTIONS", "/"), ("TRACE", "/"), ("CONNECT", "/")):
        assert c.request(m, p).status_code == 405, (m, p)
    r = c.head("/")
    assert r.status_code == 200 and r.content == b"" and r.headers["content-security-policy"] == P.CSP


def test_pages_and_the_form_are_rate_limited_per_address():
    burst = Settings().pages_burst
    c, st, app = site(); frozen_limits(app)
    codes = [c.get("/privacy").status_code for _ in range(burst + 10)]
    assert codes == [200] * burst + [429] * 10, "exactly the burst is answered, then a flood of pages from one address is refused"
    r = c.get("/privacy")
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1 and pages.BANNER in r.text
    assert c.get("/healthz").status_code == 200, "the health check is never limited"
    c, st, app = site(); frozen_limits(app)
    results = [post(c, good(c)).status_code for _ in range(7)]
    assert results[:5] == [303] * 5 and results[5:] == [429, 429] and len(st.rows) == 5


def test_behind_the_proxy_the_last_forwarded_address_counts_and_cannot_be_spoofed():
    c, st, _ = site(trust_proxy=True)
    for i in range(5): assert post(c, good(c), headers={"x-forwarded-for": f"10.9.9.{i}, 203.0.113.7"}).status_code == 303
    assert post(c, good(c), headers={"x-forwarded-for": "1.2.3.4, 203.0.113.7"}).status_code == 429, "a fake first entry does not buy a fresh bucket"
    assert post(c, good(c), headers={"x-forwarded-for": "203.0.113.8"}).status_code == 303
    assert post(c, good(c), headers={"x-forwarded-for": "not-an-ip\r\nX: y"}).status_code in (303, 429)


def test_maintenance_closes_everything_but_the_health_check():
    c, _, _ = site(maintenance=True)
    for p in ("/", "/demo", "/pilot", "/v1/me"):
        r = c.get(p)
        assert r.status_code == 503 and r.headers["retry-after"] == "600", p
    assert pages.BANNER in c.get("/").text and "Down for maintenance" in c.get("/").text
    assert c.get("/healthz").json() == {"ok": True}



def test_maintenance_keeps_its_own_stylesheet_and_fonts():
    """Integration fix (accessibility audit F2, 2.5.8): the maintenance page links /static/public.css, which names the self-hosted fonts.
    Those, and only those, still answer during maintenance, so the page is styled and its links keep their size and spacing."""
    c, _, app = site(maintenance=True)
    css = c.get("/static/public.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css") and "retry-after" not in css.headers
    fonts = re.findall(r'url\("(/review/static/fonts/[^"]+)"\)', css.text)
    assert fonts and set(app.assets) == {"/static/public.css", *fonts}, "the allowlist is the registered stylesheet and the fonts it names"
    for f in fonts:
        r = c.get(f)
        assert r.status_code == 200 and r.headers["content-type"] == "font/woff2", f
    h = c.head("/static/public.css")
    assert h.status_code == 200 and h.content == b""
    for r in (css, c.get(fonts[0])):                                         # the same safe headers as every other answer
        assert {"content-security-policy", "x-content-type-options", "x-frame-options", "referrer-policy"} <= set(r.headers)
        assert "set-cookie" not in r.headers
    page = c.get("/")
    assert page.status_code == 503 and '<link rel="stylesheet" href="/static/public.css">' in page.text


def test_maintenance_still_refuses_everything_that_is_not_the_pages_own_assets():
    c, _, _ = site(maintenance=True)
    for p in ("/static/shots/queue.webp", "/static/public.css/", "/review/static/app.js", "/review/static/app.css",
              "/review/static/fonts/ibm-plex-mono-latin-400-normal.woff2", "/review/static/fonts/ibm-plex-sans.LICENSE.txt", "/favicon.svg", "/demo", "/privacy"):
        r = c.get(p)
        assert r.status_code == 503 and r.headers["retry-after"] == "600", p
    for m in ("post", "put", "delete", "patch", "options"):
        r = c.request(m.upper(), "/static/public.css", content=b"x")
        assert r.status_code == 503, m


def test_only_the_registered_stylesheets_and_their_fonts_skip_the_page_limit():
    """A touring visitor fetched the stylesheets and fonts often enough to be refused, and the pages rendered unstyled. GET and HEAD for exactly
    the registered stylesheets (the public ones and the review screen's) and the fonts they name now skip the per-address page limit; the set
    comes from the registries, every other check still applies to them, and everything else stays limited."""
    static = {str(f.relative_to(P.HERE / "static").as_posix()): (f.read_bytes(), P.STATIC_TYPES[f.suffix])
              for f in (P.HERE / "static").rglob("*") if f.is_file() and f.suffix in P.STATIC_TYPES}
    exempt = P.unlimited_assets(static)
    sheets = {"/static/public.css", "/review/static/app.css"}
    c = site()[0]
    named = {m for path in sheets for m in re.findall(r'url\("(/review/static/fonts/[^"]+\.woff2)"\)', c.get(path).text)}
    assert exempt == sheets | named and len(named) >= 5, sorted(exempt)
    assert P.maintenance_assets(static) <= exempt and "/review/static/app.js" not in exempt
    c, _, app = site(pages_burst=3, pages_per_minute=1); frozen_limits(app)
    for path in sorted(exempt):
        assert [c.get(path).status_code for _ in range(8)] == [200] * 8, path
        assert c.head(path).status_code == 200, path
    codes = [c.get("/review/static/app.js").status_code for _ in range(6)]
    assert 429 in codes, "the screen's script is not a stylesheet or font: still limited"
    assert c.get("/privacy").status_code == 429 and c.get("/static/shots/queue.webp").status_code == 429, "pages and other static files: still limited"
    c, _, _ = site(pages_burst=3, pages_per_minute=1)
    for path in ("/static/public.css", "/review/static/app.css"):
        assert c.post(path).status_code == 405 and c.put(path).status_code == 405, "only GET and HEAD"
        assert c.get(path, headers={"content-length": str(64 * 1024)}).status_code == 413, "the body cap still applies"
    c, _, _ = site(maintenance=True)
    assert c.get("/review/static/app.css").status_code == 503, "maintenance still lets through only its own page's assets"


def test_paths_cannot_escape_the_static_or_snapshot_files():
    c, _, _ = site()
    for p in ("/review/static/..%2f..%2fapp.py", "/review/static/../review_pages.py", "/review/static/fonts/..%2fapp.js", "/review/static/fonts/%2e%2e%2f%2e%2e%2fapp.py",
              "/static/..%2fapp.py", "/static/public.css/..%2f..%2fapp.py", "/v1/tenants/%2e%2e/%2e%2e/etc/passwd", f"/v1/tenants/{T}/uploads/..%2f..%2findex.json",
              "/review/static/fonts/ibm-plex-sans.LICENSE.txt%00.js"):
        r = c.get(p)
        assert r.status_code == 404 and b"def " not in r.content and b"import" not in r.content, p
    with pytest.raises(ValueError):
        bad = ROOT / "tests" / "_snap_tmp"; bad.mkdir(exist_ok=True)
        try:
            (bad / "index.json").write_text(json.dumps({"responses": {"/x": {"status": 200, "file": "../../src/public/app.py", "type": "text/plain"}}}))
            P.load_snapshot(bad)
        finally:
            for f in bad.iterdir(): f.unlink()
            bad.rmdir()


def test_there_is_no_redirect_a_visitor_can_steer():
    c, _, _ = site()
    for q in ("?next=//evil.example", "?next=https://evil.example", "?redirect=https://evil.example", "?return_to=%2F%2Fevil.example"):
        assert c.get("/pilot" + q, follow_redirects=False).status_code == 200
        r = c.post("/pilot" + q, data=good(c), follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/pilot/thanks", q
    assert "evil" not in c.get("/?next=//evil.example").text


def test_logs_carry_no_submitted_text_and_cannot_be_forged(caplog):
    caplog.set_level(logging.INFO)
    c, _, _ = site()
    c.get("/x%0d%0aINFO%20docsdue%20forged%20line")
    post(c, good(c, name="Secret Name", firm="Secret Firm", email="secret@private.example.test", message="secret message"))
    post(c, good(c, name="Other\r\nINJECTED", email="bad"))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "Secret" not in text and "secret" not in text and "INJECTED" not in text and "private.example" not in text
    assert "\r" not in text and not any("forged line" in r.getMessage() and "\n" in r.getMessage() for r in caplog.records)
    assert "\\x0d\\x0a" in text or "%0d%0a" in text.lower(), "the forged CR/LF is logged escaped"


def test_errors_are_friendly_pages_without_internals():
    c, _, app = site()
    r = c.get("/nope")
    assert r.status_code == 404 and "Page not found" in r.text and pages.BANNER in r.text
    assert c.get("/v1/tenants/nope").json() == {"error": "not_found"}
    orig = pages.landing
    pages.landing = lambda *_: (_ for _ in ()).throw(RuntimeError("internal detail: /etc/secret"))
    try: r = c.get("/")
    finally: pages.landing = orig
    assert r.status_code == 500 and "Something went wrong" in r.text and "internal detail" not in r.text and "Traceback" not in r.text and pages.BANNER in r.text


def test_readiness_never_leaks_the_database_address():
    c, _, _ = site(database_url=None)
    assert c.get("/readyz").json() == {"ok": True, "database": "not_configured", "pilot_form": "no_database"}
    c, _, _ = site(database_url="postgresql://user:hunter2@127.0.0.1:1/nodb?connect_timeout=1")
    r = c.get("/readyz")
    assert r.status_code == 503 and r.json() == {"ok": False, "database": "unreachable"} and "hunter2" not in r.text


def test_the_privacy_notice_says_what_the_form_collects_and_who_to_ask():
    c, _, _ = site()
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", c.get("/privacy").text))
    for must in ("Example Operator (test)", "privacy@example.test", "name, your firm, your work email", "legitimate interests", "do not store your IP address",
                 "no cookies, no analytics, no tracking", "do not sell it or share it", "nothing deletes a request automatically", "Information Commissioner", pages.NOTICE_VERSION):
        assert must in t, must
    c, _, _ = site(operator_name="<b>Op</b>")
    assert "&lt;b&gt;Op&lt;/b&gt;" in c.get("/privacy").text


# ============================================================================================ found in the independent review of the M10 PR
def test_a_trailing_slash_is_not_redirected_and_the_host_header_steers_nothing():
    """Review finding: Starlette's automatic "/x/" -> "/x" redirect was absolute, built from the Host header (so a forged Host chose the
    target) and always http:// behind Render's TLS proxy (a downgrade). Now a trailing slash is a plain 404 with no Location at all."""
    c, _, _ = site()
    for p in ("/v1/me/", "/demo/", "/pilot/", "/privacy/", "/review/static/fonts/", "/static/public.css/", f"/v1/tenants/{T}/queue/"):
        r = c.get(p, headers={"host": "evil.example"}, follow_redirects=False)
        assert r.status_code == 404 and "location" not in r.headers, p
    for p in ("/", "/demo", "/pilot", "/privacy", "/healthz"):
        assert "location" not in c.get(p, headers={"host": "evil.example"}, follow_redirects=False).headers, p
    r = c.post("/pilot", data=good(c), headers={"host": "evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/pilot/thanks", "the only redirect is relative and fixed"


def test_readiness_checks_the_database_at_most_every_15_seconds(monkeypatch):
    """Review finding: /readyz is public and opened a database connection on every call; a flood could use up a free plan's connections."""
    calls = []
    def fake_connect(url):
        calls.append(url)
        raise OSError("unreachable (test)")
    monkeypatch.setattr(pilot, "connect", fake_connect)
    c, _, _ = site(pages_burst=1000)
    assert [c.get("/readyz").status_code for _ in range(20)] == [503] * 20 and len(calls) == 1
    monkeypatch.setattr(P, "READY_TTL", 0.0)
    c, _, _ = site(pages_burst=1000)
    for _ in range(3): c.get("/readyz")
    assert len(calls) == 4, "with no cache window every call checks"


@pytest.mark.parametrize("url, mode", [
    ("postgresql://u:p@db.example.invalid:5432/postgres", "require"), ("postgresql://u:p@aws-0-eu.pooler.example.invalid:6543/postgres", "require"),
    ("postgresql://u:p@db.example.invalid/postgres?sslmode=verify-full", None), ("postgresql://u:p@db.example.invalid/postgres?sslmode=disable", None),
    ("postgresql://u:p@localhost/postgres", None), ("postgresql://u:p@127.0.0.1:5432/postgres", None), ("postgresql://u@/site?host=/tmp/sock&port=5432", None),
    ("postgresql://u:p@/site?host=db.example.invalid", "require")])
def test_a_database_across_a_network_always_uses_tls(url, mode):
    """Review finding: libpq's default sslmode ("prefer") silently falls back to plaintext. A remote DATABASE_URL without an sslmode now gets
    "require"; an explicit sslmode (the operator's choice) and a database on this machine are left as they are."""
    assert pilot.tls_mode(url) == mode


def test_no_connection_sends_startup_options_a_pooler_would_refuse(monkeypatch):
    """Review finding: a transaction pooler (pgbouncer; Supabase's pooled connection string) refuses `options=-c statement_timeout=...`, so
    every pilot request failed there. Timeouts are now SET LOCAL inside each transaction; the connection carries no startup options."""
    import psycopg2
    seen = []
    monkeypatch.setattr(psycopg2, "connect", lambda *a, **k: seen.append(k) or (_ for _ in ()).throw(psycopg2.OperationalError("stop (test)")))
    with pytest.raises(psycopg2.OperationalError): pilot.connect("postgresql://u:p@db.example.invalid/postgres")
    assert seen and "options" not in seen[0] and seen[0]["sslmode"] == "require" and seen[0]["connect_timeout"] == 5


def test_an_address_is_forgotten_after_an_hour_without_requests():
    """Review finding: the privacy notice says an address is forgotten after an hour; the rate-limit table kept idle addresses until a restart
    or until 20,000 others pushed them out."""
    from public.limits import Buckets
    now = [0.0]
    b = Buckets(5, 5 / 3600, clock=lambda: now[0])
    b.take("192.0.2.1"); now[0] = 1800; b.take("192.0.2.2")
    assert set(b._b) == {"192.0.2.1", "192.0.2.2"}
    now[0] = 3600 + 1; b.take("192.0.2.3")
    assert set(b._b) == {"192.0.2.2", "192.0.2.3"}, "the address idle for over an hour is gone; the one seen 30 minutes ago stays"
    now[0] = 10_000; b.take("192.0.2.3")
    assert set(b._b) == {"192.0.2.3"}


# ============================================================================================ the landing page's pictures (M10 craft pass)
def test_the_landing_pictures_are_real_screenshots_served_as_webp_with_their_size_and_a_description():
    from PIL import Image
    c, _, _ = site()
    shots = ROOT / "src/public/static/shots"
    man = json.loads((shots / "manifest.json").read_text())
    assert set(man) == {"queue", "queue-phone", "evidence", "checklist", "chain"}, "made by scripts/capture_product_shots.py from the demo's own screens"
    for name, m in man.items():
        r = c.get("/static/shots/" + m["file"])
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content[:4] == b"RIFF" and r.content[8:12] == b"WEBP", name
        assert "max-age" in r.headers["cache-control"] and len(r.content) < 250_000, name
        with Image.open(shots / m["file"]) as im:
            assert im.size == (m["width"] * 2, m["height"] * 2), f"{name}: captured at twice the pixel density of its stated size"
        assert len(m["alt"]) > 60 and "demo" in m["alt"].lower(), f"{name}: the description says what the picture shows, and that it is the demo"
    page = c.get("/").text
    imgs = re.findall(r"<img\b[^>]*>", page)
    assert len(imgs) == 4, "the hero and the three steps"
    for tag in imgs:
        assert re.search(r'\swidth="\d+"', tag) and re.search(r'\sheight="\d+"', tag), "a fixed size: no layout shift while a picture loads"
        assert re.search(r'\salt="[^"]{60,}"', tag), "every picture is described"
    assert page.count('loading="lazy"') == 3 and page.count('fetchpriority="high"') == 1, "only the hero loads first"
    assert '<source media="(max-width: 40rem)" srcset="/static/shots/queue-phone.webp"' in page, "phones get the phone-sized queue"
    assert c.get("/static/shots/manifest.json").status_code == 404, "the manifest is read by the server, never served"
    assert c.get("/static/shots/").status_code == 404 and c.get("/static/shots").status_code == 404, "no directory listing"


# ============================================================================================ the demo dataset's dates (founder's approval, 14 Oct 5:11 PM)
def test_the_sample_cases_are_named_from_the_manifest_and_no_deadline_is_counted_against_them():
    """Each queue row is one sample case, titled with its manifest id and scenario and named for its synthetic client; every one is a VAT
    quarter (no tax-year or calendar-year case); the screen is told these are sample cases, so it counts no deadline against a fixture's
    fixed period, and the controls still say which day the dataset was built."""
    import csv
    rows = {r["id"]: r for r in csv.DictReader((ROOT / "docs/sample_demo/docsdue-fixture-test-manifest.csv").open())}
    q = {r["id"]: r for r in SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]["items"]}
    for case in SNAP["cases"]:
        r, row = q[case["job_id"]], rows[case["id"]]
        assert r["client"] == row["synthetic_client"] == case["client"] and r["title"] == f"{case['id']} {row['scenario']} - {row['synthetic_client']}", case["id"]
        assert r["template"]["key"] == "vat_quarterly", case["id"]
    assert all(r["owner"]["name"].endswith("(SYNTHETIC)") for r in q.values()), "every person in the dataset is labelled synthetic"
    c, _, _ = site()
    page = c.get("/demo").text
    asof = SNAP["built_at"][:10]
    assert '<meta name="mda-sample-cases" content="1">' in page and f'datetime="{asof}"' in page and pages.uk_date(SNAP["built_at"]) in page


# ============================================================================================ the trust page (UX P2.1)
def test_the_trust_page_says_exactly_what_the_site_does_stores_and_logs():
    c, _, _ = site()
    t = html.unescape(c.get("/trust").text)
    assert "It never sends email." in t and "Not your IP address, and not what you typed into the form." in t
    assert "Nothing from the demo." in t and "Nothing deletes it automatically" in t and "No cookies, no analytics, no tracking" in t
    assert not re.search(r"\d+ months|deleted after|kept for up to", t), "no retention period is promised: nothing deletes requests on a schedule"
    assert "keyboard-shortcut setting" in t and 'href="/cookies"' in t, "the one thing the demo keeps on the device is named"
    assert "production-ready" not in t.replace("not production-ready", ""), "never claimed"
    for page in ("/", "/privacy", "/pilot"): assert 'href="/trust"' in c.get(page).text, page
    src = (ROOT / "src/public/app.py").read_text()
    assert 'log.info("%s %s %s %.0fms", method, safe(path), status["code"]' in src, "the page's logging sentence matches the one request log line"


# ============================================================================================ identity (UX P2.2)
def test_the_favicon_is_the_symbol_and_pages_describe_themselves():
    import brand, product
    c, _, _ = site()
    r = c.get("/favicon.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and r.text == brand.favicon_svg() and "<text" not in r.text
    assert "<script" not in r.text and "href" not in r.text, "a plain drawing: no script, no link"
    for page in ("/", "/trust", "/demo"):
        assert '<link rel="icon" href="/favicon.svg" type="image/svg+xml">' in c.get(page).text, page
    home = c.get("/").text
    assert f'<meta property="og:title" content="A review queue for missing client documents · {product.NAME}">' in home
    assert "og:image" not in home, "no picture card: nothing that could pass for a logo or a badge"


def test_robots_and_sitemap_point_crawlers_at_the_public_pages_only():
    c, _, _ = site()
    r = c.get("/robots.txt")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain") and r.headers["cache-control"] == "public, max-age=3600"
    for line in ("User-agent: *", "Disallow: /v1/", "Disallow: /healthz", "Disallow: /readyz", "Sitemap: https://docsdue.uk/sitemap.xml"):
        assert line in r.text.splitlines(), line
    assert "Disallow: /demo" not in r.text, "the demo stays out of search through its noindex header, which a Disallow would hide"
    r = c.get("/sitemap.xml")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml") and r.headers["cache-control"] == "public, max-age=3600"
    import xml.etree.ElementTree as ET
    urls = [e.text for e in ET.fromstring(r.text).iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    assert urls == ["https://docsdue.uk" + p for p in ("/", "/trust", "/privacy", "/terms", "/cookies", "/refunds", "/accessibility")], urls
    for absent in ("/demo", "/pilot", "/v1/", "/healthz", "/static"):
        assert absent not in r.text, absent


# ============================================================================================ launch: no upload anywhere, the form off
LAUNCH_ENV = {"MDA_PUBLIC_DEMO": "1", "DOCSDUE_HOST": "127.0.0.1", "MDA_TRUST_PROXY": "1", "MDA_MAINTENANCE": "0", "DOCSDUE_PILOT_FORM": "off"}   # render.yaml


def test_at_launch_no_route_accepts_a_file_and_the_pilot_form_is_off():
    """Why the launch can accept the ClamAV suite failing in this environment: the public site has no upload route at all, and its only
    write (the pilot form) is off. (1) The routes: every declared route is GET or HEAD, except POST /pilot. (2) Over HTTP, at render.yaml's
    settings: a multipart file sent to every upload path of the staff product, and to every route this site declares, is refused and
    nothing is stored; the form is closed. (3) The public app never imports the upload, intake or scanner code."""
    calls = []
    app = P.create_public_app(from_env(LAUNCH_ENV), store=lambda *a, **k: calls.append(a))
    def flat(rs):
        for r in rs:
            if hasattr(r, "original_router"): yield from flat(r.original_router.routes)
            else: yield r
    writes = sorted((m, r.path) for r in flat(app.fastapi.routes) for m in (getattr(r, "methods", None) or ()) if m not in ("GET", "HEAD"))   # app.fastapi: the app behind the Guard
    assert writes == [("POST", "/pilot")], writes
    c = TestClient(app, raise_server_exceptions=False)
    jid = SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]["items"][0]["id"]
    staff_upload_paths = ["/upload", "/u/abc", f"/u/{jid}/upload", f"/v1/tenants/{T}/uploads", f"/v1/tenants/{T}/jobs/{jid}/uploads",
                          f"/v1/tenants/{T}/jobs/{jid}/link-uploads", f"/v1/tenants/{T}/jobs/{jid}/links"]
    declared = sorted({re.sub(r"\{[^}]+\}", "x", r.path) for r in flat(app.fastapi.routes) if hasattr(r, "path")})
    pdf = ("statement.pdf", b"%PDF-1.4\n%synthetic\n", "application/pdf")
    for path in staff_upload_paths + declared:
        for method in ("POST", "PUT", "PATCH"):
            r = c.request(method, path, files={"file": pdf})
            assert r.status_code in (403, 404, 405, 413, 415), (method, path, r.status_code)
    r = c.post("/pilot", data={"name": "Ada", "firm": "Co", "email": "ada@x.example.test", "message": "", "consent": "yes"})
    assert r.status_code == 403 and "Pilot requests are closed at the moment." in html.unescape(r.text), "the form is off: closed before the body is read"
    assert calls == [], "nothing was stored"
    page = c.get("/pilot").text
    assert "<form" not in page and not re.search(r'type\s*=\s*["\']?file', page, re.I)
    demo = c.get("/demo").text
    assert not re.search(r'<input[^>]*type\s*=\s*["\']?file|enctype|multipart', demo, re.I), "the demo shell has no file input or upload form"
    probe = ("import sys, public.app as P, public.settings as S; P.create_public_app(S.from_env(%r)); "
             "print(sorted(m for m in sys.modules if m.split('.')[0] in ('intake', 'extract', 'extraction', 'pipeline') "
             "or m in ('api.app', 'api.client_pages', 'api.staff_pages', 'api.db', 'mdb') or 'clam' in m.lower()))") % LAUNCH_ENV           # intake.scanner is the ClamAV client
    out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT / "src", capture_output=True, text=True, check=True).stdout.strip()
    assert out == "[]", f"the public app loads upload or scanning code: {out}"


def test_a_long_visit_at_the_launch_limits_never_meets_429_but_a_flood_and_the_form_still_do():
    """At the launch settings (render.yaml; the limits are Settings' defaults): a visitor reading every page and every sample case, with the
    stylesheet, fonts, script and recorded data each screen asks for, well over the 72 requests that met 429 before, gets no 429. One address
    flooding pages is still refused, and the pilot form keeps its own limit of 5 an hour."""
    app = frozen_limits(P.create_public_app(from_env({**LAUNCH_ENV, "DOCSDUE_FORM_SECRET": "k" * 40})))      # no refill: the whole visit spends one burst
    c = TestClient(app, raise_server_exceptions=False)
    assets = ["/static/public.css", "/review/static/app.css", "/review/static/app.js"] + sorted(
        set(re.findall(r'url\("(/review/static/fonts/[^"]+)"\)', c.get("/review/static/app.css").text)))
    q = SNAP["responses"][f"/v1/tenants/{T}/queue"]["json"]["items"]
    tour = []
    for page in ("/", "/trust", "/privacy", "/cookies", "/terms", "/refunds", "/accessibility", "/pilot", "/demo"): tour += [page] + assets
    tour += ["/demo/cases.json", "/v1/me", f"/v1/tenants/{T}/queue"]
    for _ in range(2):                                                    # every case, then back over them all
        for row in q: tour += [f"/v1/tenants/{T}/queue", f"/v1/tenants/{T}/jobs/{row['id']}/requirements"] + assets[:3]
    codes = collections.Counter(c.get(p).status_code for p in tour)
    assert len(tour) > 300 and codes[429] == 0 and codes[200] == len(tour), (len(tour), codes)
    flood = [c.get("/privacy").status_code for _ in range(Settings().pages_burst + 50)]
    assert 429 in flood and flood[-50:] == [429] * 50, "a flood of pages from one address is still refused"
    c, st, app = site(pilot_form=True); frozen_limits(app)
    results = [post(c, good(c)).status_code for _ in range(7)]
    assert results[:5] == [303] * 5 and results[5:] == [429, 429] and len(st.rows) == 5, "the form's own limit is unchanged"
