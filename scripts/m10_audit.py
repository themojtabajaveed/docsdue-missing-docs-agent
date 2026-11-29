"""M10 evidence: the public demo site's lifecycle, the planted-defect negative check, and verify-m10.

  lifecycle       the real public app under uvicorn on a loopback TCP port, with its own throwaway PostgreSQL 16 (db/public/*.sql, the
                  least-privilege login): every page and its headers, the banner, the demo dataset, writes refused, one pilot request stored and
                  read back with the operator's command line, the honeypot, the time token, the rate limit, an oversized body, path traversal,
                  then purge. Synthetic data; no outbound connection; nothing is deployed. Writes lifecycle_transcript.txt.
  negative-check  plant defects one at a time in a copy of the tree; each must make a named test fail (with an unmutated control first)
  verify          check every deliverable and that the evidence says what M10 claims; scan the snapshot and the evidence for secrets"""
import argparse, concurrent.futures as cf, json, os, pathlib, re, secrets, shutil, socket, subprocess, sys, threading, time
import xml.etree.ElementTree as ET
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
import product  # noqa: E402
EVID = ROOT / "artifacts" / "milestones" / "M10"
JUNIT = {"public_junit.xml": 50, "public_db_junit.xml": 7, "public_ui_junit.xml": 6}
MIN_MUTATIONS = 31
MIN_LIFECYCLE_STEPS = 28
SECRET = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|gsk_[A-Za-z0-9]{20,}|Bearer ey|token=ey|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")


def write(name, data):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(data if isinstance(data, str) else json.dumps(data, indent=1, sort_keys=True, default=str) + "\n")


def cmd_lifecycle(a):
    import httpx, psycopg2, uvicorn
    import mda_support as M
    from public import app as P, pages
    from public.settings import Settings
    out, failures, steps = [], [], [0]
    c = M.new_cluster()
    srv = t = None
    try:
        c.create_database("site")
        con = c.connect("site"); con.autocommit = True
        pw = secrets.token_urlsafe(24)
        with con.cursor() as cur:
            cur.execute((ROOT / "db/public/0001_pilot_requests.sql").read_text())
            cur.execute("CREATE ROLE docsdue_app LOGIN PASSWORD %s", (pw,))
            cur.execute((ROOT / "db/public/0002_app_role.sql").read_text())
            cur.execute('GRANT CONNECT ON DATABASE "site" TO docsdue_app')
        con.close()
        owner = f"postgresql://postgres@/site?host={c.sock}&port={c.port}"
        app_url = f"postgresql://docsdue_app:{pw}@/site?host={c.sock}&port={c.port}"
        settings = Settings(database_url=app_url, operator_name="Example Operator (lifecycle)", contact_email="privacy@example.test", form_secret=secrets.token_bytes(32))
        clock = {"skew": 0.0}
        app = P.create_public_app(settings, clock=lambda: time.time() + clock["skew"])
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
        t = threading.Thread(target=srv.run, daemon=True); t.start()
        for _ in range(200):
            if srv.started: break
            time.sleep(0.05)
        base = f"http://127.0.0.1:{port}"
        h = httpx.Client(base_url=base, timeout=10, follow_redirects=False)

        def req(title, method, path, status, show=None, **kw):
            r = h.request(method, path, **kw); steps[0] += 1
            body = r.text
            shown = show(r) if show else (body[:300] if not r.headers.get("content-type", "").startswith("text/html") else f"<html {len(body)} bytes>")
            out.append(f"\n> {method} {path}   # {title}\n< {r.status_code} {shown}")
            if r.status_code != status: failures.append(f"{title}: HTTP {r.status_code}, expected {status}")
            return r

        def expect(cond, what):
            out.append(f"  check: {what}: {'ok' if cond else 'FAILED'}")
            if not cond: failures.append(what)
        out.append("# M10 lifecycle: the public demo site under uvicorn on loopback TCP, with its own throwaway PostgreSQL 16.\n"
                   "# Synthetic data only. Nothing is deployed and the system sends nothing.")
        for path, head in (("/", "Know which client documents"), ("/demo", f"{product.NAME} demo"), ("/pilot", "Request a pilot"), ("/privacy", "Privacy notice")):
            r = req(f"the {path} page", "GET", path, 200)
            expect((pages.DEMO_BANNER if path == "/demo" else pages.BANNER) in r.text and head in r.text, f"{path}: the banner and its content")
            expect(r.headers.get("content-security-policy") == P.CSP and "strict-transport-security" in r.headers and r.headers.get("x-frame-options") == "DENY"
                   and "set-cookie" not in r.headers, f"{path}: CSP, HSTS, frame denial, and no cookie")
        r = req("the demo dataset: who is visiting", "GET", "/v1/me", 200, show=lambda r: json.dumps(r.json())[:300])
        tid = r.json()["memberships"][0]["tenant_id"]
        expect(r.json()["demo"] is True and r.json()["memberships"][0]["role"] == "read_only", "the visitor is a read-only demo visitor")
        q = req("the demo queue", "GET", f"/v1/tenants/{tid}/queue", 200, show=lambda r: json.dumps({"jobs": len(r.json()["items"]), "counts": r.json()["counts"]}))
        expect(len(q.json()["items"]) == 21, "exactly the 21 sample cases")
        jid = q.json()["items"][0]["id"]
        for m, p in (("POST", f"/v1/tenants/{tid}/jobs/{jid}/drafts"), ("PUT", f"/v1/tenants/{tid}/jobs/{jid}/checklist"), ("DELETE", f"/v1/tenants/{tid}/queue")):
            r = req(f"a write to the demo ({m})", m, p, 403, show=lambda r: r.text, json={})
            expect(r.json()["message"] == "Demo only: nothing is saved or sent.", f"{m} is refused as demo-only")
        expect(req("the queue again", "GET", f"/v1/tenants/{tid}/queue", 200, show=lambda r: "unchanged" if r.json() == q.json() else "CHANGED").json() == q.json(),
               "the dataset is unchanged for the next visitor")
        req("another tenant", "GET", "/v1/tenants/00000000-0000-0000-0000-000000000000/queue", 404, show=lambda r: r.text)
        tok = re.search(r'name="t" value="([^"]+)"', req("the pilot form", "GET", "/pilot", 200).text).group(1)
        form = {"t": tok, "website": "", "name": "Lifecycle Tester", "firm": "Example Firm (synthetic)", "email": "tester@example.test", "message": "Synthetic request", "consent": "yes"}
        req("sent at once (a bot)", "POST", "/pilot", 400, data=form)
        clock["skew"] = 10
        r = req("a pilot request", "POST", "/pilot", 303, show=lambda r: r.headers.get("location"), data=form)
        expect(r.headers.get("location") == "/pilot/thanks", "a fixed redirect to the thanks page")
        req("the honeypot (looks successful)", "POST", "/pilot", 303, show=lambda r: r.headers.get("location"), data={**form, "website": "http://spam.example"})
        req("an email with a header injection", "POST", "/pilot", 422, data={**form, "email": "a@b.test\r\nBcc: x@y.test"})
        con = psycopg2.connect(owner)
        with con.cursor() as cur: cur.execute("SELECT name, firm, email, message FROM docsdue.pilot_requests"); stored = cur.fetchall()
        con.close()
        out.append(f"\n# rows in docsdue.pilot_requests (read as the owner): {stored}")
        expect(stored == [("Lifecycle Tester", "Example Firm (synthetic)", "tester@example.test", "Synthetic request")], "exactly one request stored, as sent")
        app_con = psycopg2.connect(app_url)
        try:
            with app_con.cursor() as cur: cur.execute("SELECT * FROM docsdue.pilot_requests")
            expect(False, "the site's login cannot read requests")
        except psycopg2.errors.InsufficientPrivilege: expect(True, "the site's login cannot read requests")
        finally: app_con.close()
        req("an oversized body", "POST", "/pilot", 413, content=b"a" * 20_000, headers={"content-type": "application/x-www-form-urlencoded"})
        codes = [h.post("/pilot", data={**form, "email": "not-an-email"}).status_code for _ in range(3)]; steps[0] += 3
        out.append(f"\n> POST /pilot x3   # more (refused) requests from the same address\n< {codes}")
        expect(codes[-1] == 429 and 303 not in codes, "the per-address limit (5 an hour, refused attempts included) answers 429")
        req("path traversal", "GET", "/review/static/..%2f..%2fapp.py", 404)
        req("a staff route that does not exist here", "GET", "/review", 404)
        for i in range(3): req(f"a page ({i + 1})", "GET", "/privacy", 200)
        req("health", "GET", "/healthz", 200, show=lambda r: r.text)
        req("readiness", "GET", "/readyz", 200, show=lambda r: r.text)
        env = {"PATH": os.environ["PATH"], "DATABASE_URL": owner}
        r = subprocess.run([sys.executable, "-m", "public.pilot", "list"], cwd=ROOT / "src", capture_output=True, text=True, timeout=60, env=env); steps[0] += 1
        out.append(f"\n$ python -m public.pilot list\n{r.stdout.strip()}")
        expect(r.returncode == 0 and "1 request(s)" in r.stdout, "the operator reads the request")
        r = subprocess.run([sys.executable, "-m", "public.pilot", "purge", "--older-than-days", "1"], cwd=ROOT / "src", capture_output=True, text=True, timeout=60, env=env); steps[0] += 1
        out.append(f"$ python -m public.pilot purge --older-than-days 1\n{r.stdout.strip()}")
        expect(r.returncode == 0 and "deleted 0" in r.stdout, "purge keeps a request younger than the cut-off")
        text = "\n".join(out)
        found = sum(1 for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY") if os.environ.get(k) and os.environ[k] in text) + int(pw in text) + int(bool(SECRET.search(text)))
        out.append(f"\n# key or password values found in it: {found}")
        if found: failures.append("a key or password appeared in the transcript")
    finally:
        if srv: srv.should_exit = True
        if t: t.join(10)
        c.destroy()
    write("lifecycle_transcript.txt", "\n".join(out) + f"\n\n# steps: {steps[0]}; failures: {len(failures)}\n" + "".join(f"#   - {f}\n" for f in failures))
    write("lifecycle.json", {"ok": not failures, "steps": steps[0], "problems": failures})
    print(f"lifecycle: {'PASS' if not failures else 'FAIL'} ({steps[0]} steps)"); [print("  -", f) for f in failures]
    return 1 if failures else 0


def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect)


AP, PG, PI, SE, LI, JS = ("src/public/" + f for f in ("app.py", "pages.py", "pilot.py", "settings.py", "limits.py", "../api/static/review/app.js"))
JS = "src/api/static/review/app.js"
CS = "src/api/static/review/app.css"
S1, S2 = "db/public/0001_pilot_requests.sql", "db/public/0002_app_role.sql"
TS, TD, TU = "tests/test_public_site.py", "tests/test_public_db.py", "tests/test_public_ui_browser.py"
TN = "tests/test_product_name.py"
TSD, TSB = "tests/test_sample_demo.py", "tests/test_sample_demo_browser.py"
BR, TB, TBB, RV = "src/brand.py", "tests/test_brand.py", "tests/test_brand_browser.py", "src/api/static/review/index.html"
MUT = [
    # ---- start-up, surface, headers
    M("settings: the site starts without MDA_PUBLIC_DEMO=1", SE, '    if (env.get("MDA_PUBLIC_DEMO") or "").strip() != "1":\n', "    if False:\n", [TS], ["starts_only_in_public_demo"]),
    M("app: the staff /review shell is served too", AP, "app.include_router(review_pages.make_router(serve_shell=False))", "app.include_router(review_pages.make_router())", [TS], ["exactly_its_listed_routes"]),
    M("headers: the CSP allows inline script", AP, "\"default-src 'none'; script-src 'self'; style-src", "\"default-src 'none'; script-src 'self' 'unsafe-inline'; style-src", [TS], ["safe_headers"]),
    M("headers: no HSTS", AP, '(b"strict-transport-security", b"max-age=31536000; includeSubDomains"),', "", [TS], ["safe_headers"]),
    M("headers: framing allowed", AP, "form-action 'self'; \"\n       \"frame-ancestors 'none'; base-uri 'none'\")", "form-action 'self'; \"\n       \"base-uri 'none'\")", [TS], ["safe_headers"]),
    # ---- the guard
    M("guard: writes to the demo API are not refused as demo-only", AP, '            if path.startswith("/v1/") and method not in ("GET", "HEAD"):\n                return await reply(JSONResponse(DEMO_ONLY, status_code=403))\n', "", [TS], ["can_change_what_another"]),
    M("guard: the Content-Length limit is 100 times too high", AP, "int(length) > self.s.max_body)", "int(length) > self.s.max_body * 100)", [TS], ["oversized_and_malformed"]),
    M("guard: a streamed body is not capped", AP, 'if seen["n"] > cap: raise BodyTooLarge()', "if False: raise BodyTooLarge()", [TS], ["oversized_and_malformed"]),
    M("guard: the form shares the page limit", AP, "(self.pilot if method == \"POST\" else self.pages).take(ip)", "self.pages.take(ip)", [TS], ["rate_limited_per_address"]),
    M("guard: maintenance leaves the demo open", AP, 'if self.s.maintenance and path != "/healthz" and not (method in ("GET", "HEAD") and path in self.assets):', 'if self.s.maintenance and path not in ("/healthz", "/demo") and not (method in ("GET", "HEAD") and path in self.assets):', [TS], ["maintenance_closes"]),
    # ---- maintenance keeps only its own stylesheet and fonts (integration fix for the accessibility audit's F2)
    M("maintenance: every /static path answers", AP, 'and path in self.assets):', 'and (path in self.assets or path.startswith("/static/"))):', [TS], ["maintenance_still_refuses"]),
    M("maintenance: its assets answer to any method", AP, 'and not (method in ("GET", "HEAD") and path in self.assets):', 'and not (path in self.assets):', [TS], ["maintenance_still_refuses"]),
    M("maintenance: the page loses its stylesheet", AP, "    return frozenset(css) | frozenset(named)", "    return frozenset(named)", [TS], ["keeps_its_own_stylesheet"]),
    M("limits: every static path skips the page limit", AP, 'not (method in ("GET", "HEAD") and path in self.unlimited)',
      'not (method in ("GET", "HEAD") and path.startswith(("/static/", "/review/static/")))', [TS], ["skip_the_page_limit"]),
    M("limits: stylesheets and fonts are limited again", AP, ", unlimited=unlimited_assets(static))", ")", [TS], ["skip_the_page_limit", "long_visit"]),
    M("limits: the page burst is back to 60", SE, "    pages_burst: int = 300 ", "    pages_burst: int = 60 ", [TS], ["long_visit"]),
    M("limits: a flood of pages is never refused", AP, '(self.pilot if method == "POST" else self.pages).take(ip)',
      '(self.pilot.take(ip) if method == "POST" else (True, 0))', [TS], ["rate_limited_per_address", "long_visit"]),
    M("review: a preview is asked for whatever the upload says", JS, '      if (!(up && up.preview_status === "ready")) img.replaceChildren(noPreview());\n      else try {',
      "      try {", [TSB], ["at_the_launch_limits"]),
    M("logo: the completing square drifts", BR, "SQUARE = (618, 256, 128, 128)", "SQUARE = (610, 256, 128, 128)", [TB], ["exactly_the_measured_numbers"]),
    M("logo: the D's curve is redrawn", BR, "C580 661 639 606 639 536", "C600 661 639 600 639 536", [TB], ["exactly_the_measured_numbers"]),
    M("logo: the favicon is the DD letters again", PG, "    return brand.favicon_svg()\n",
      "    return '<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 64 64\"><text x=\"32\" y=\"43\">DD</text></svg>'\n", [TB], ["favicon", "no_dd"]),
    M("logo: the header symbol is announced to screen readers", BR, ' aria-hidden="true" focusable="false">', ">", [TB], ["decorative"]),
    M("logo: the rail shows DD text again", RV, '<p class="mark">{{symbol}}<span class="visually-hidden">{{product}}</span></p>',
      '<p class="mark" aria-label="{{product}}">DD</p>', [TB], ["no_dd", "rail", "symbol_then_the_name"]),
    M("logo: the header symbol takes the page's text colour", BR, 'f\'<path fill="{COLOUR}" d="{D_BODY}"/>', 'f\'<path fill="currentColor" d="{D_BODY}"/>', [TB], ["one_colour"]),
    M("launch: render.yaml asks for a DATABASE_URL again", "render.yaml", "        generateValue: true\n",
      "        generateValue: true\n      - key: DATABASE_URL\n        sync: false\n", [TS], ["render_yaml_launches"]),
    M("launch: an upload route appears", AP, "    # ---- the demo dataset: exactly the recorded GET answers, nothing else\n",
      '    @app.post("/upload")\n    async def upload(request: Request): return {"ok": True}\n\n    # ---- the demo dataset: exactly the recorded GET answers, nothing else\n',
      [TS], ["no_route_accepts_a_file"]),
    M("limits: the first (visitor-chosen) forwarded address is trusted", LI, 'last = lines[-1].decode("latin-1").split(",")[-1].strip()', 'last = lines[0].decode("latin-1").split(",")[0].strip()', [TS], ["cannot_be_spoofed"]),
    M("logs: request paths are logged raw", AP, '    return "".join(ch if 32 <= ord(ch) < 127 else f"\\\\x{ord(ch) & 0xff:02x}" for ch in text[:limit])', "    return text[:limit]", [TS], ["logs_carry_no"]),
    # ---- the demo dataset
    M("demo: an unknown id answers with some other record", AP, '        r = index["responses"].get(key)\n        if r is None:', '        r = index["responses"].get(key) or next(iter(index["responses"].values()))\n        if r is None:', [TS], ["cannot_be_enumerated"]),
    M("demo: a snapshot file may point outside the snapshot", AP, "            if directory.resolve() not in p.parents: raise ValueError", "            if False: raise ValueError", [TS], ["cannot_escape"]),
    # ---- pages and honesty
    M("pages: the banner is missing", PG, '<p class="demo-banner" role="region" aria-label="About this demo"><strong>{BANNER}</strong> {n} is a demo on a fixed fictional dataset.</p>', "", [TS, TU], ["carries_the_banner", "carry_the_banner"]),
    M("name: a page types a name instead of product.NAME", PG, '<title>{e(title)} · {n}</title>', '<title>{e(title)} · Acme</title>', [TN], ["a_rename_is_one_line"]),
    M("pages: the trust page drops 'It never sends email.'", PG, "<li><strong>It never sends email.</strong> The demo has no mail connection", "<li>The demo has no mail connection", [TS], ["trust_page_says_exactly"]),
    M("pages: the landing page drops 'not deployed to any firm'", PG, "It is <strong>not deployed to any firm</strong>, and ", "It is ", [TS], ["claims_are_honest"]),
    M("pages: a form value is not escaped", PG, '''value="{e(v.get(name, ""))}"{attrs}>')''', '''value="{v.get(name, "")}"{attrs}>')''', [TS], ["shown_only_as_text"]),
    # ---- the pilot form
    M("pilot: the honeypot is ignored", AP, '        if (form.get("website") or [""])[0]:', "        if False:", [TS], ["honeypot"]),
    M("pilot: no minimum time", PI, "MIN_SECONDS, MAX_SECONDS = 3, 2 * 3600", "MIN_SECONDS, MAX_SECONDS = 0, 2 * 3600", [TS], ["time_token"]),
    M("pilot: a forged token is accepted", PI, "or not hmac.compare_digest(mac, hmac.new(secret, ts.encode(), hashlib.sha256).hexdigest()): return \"bad_token\"", ': return "bad_token"', [TS], ["time_token"]),
    M("pilot: an email only has to contain an address", PI, "(not EMAIL.fullmatch(em) or", "(not EMAIL.search(em) or", [TS], ["invalid_requests_are_refused"]),
    M("pilot: control characters are kept", PI, '    value = CONTROL.sub("", value) if not multiline else', "    value = value if not multiline else", [TS], ["stored_once"]),
    M("pilot: the form opens without the operator's details", SE, '        if not (self.operator_name and self.contact_email): return "operator_not_set"\n', "", [TS], ["closed_states"]),
    M("pilot: the CSV export keeps formulas", PI, 'return "\'" + s if s[:1] in ("=", "+", "-", "@", "\\t", "\\r") else s', "return s", [TS, TD], ["shown_only_as_text", "lists_exports_and_purges"]),
    M("readiness: the database error is returned", AP, 'return JSONResponse({"ok": False, "database": "unreachable"}, status_code=503)', 'return JSONResponse({"ok": False, "database": str(ex)}, status_code=503)', [TS], ["never_leaks"]),
    # ---- the database
    M("db: the site login may read requests", S2, "-- no table privilege at all:", "GRANT SELECT ON docsdue.pilot_requests TO docsdue_app; -- no table privilege at all:", [TD], ["never_read_change_or_delete"]),
    M("db: an email with CR/LF is stored", S1, "email !~ '[\\r\\n,;<>[:space:]]'", "true", [TD], ["should_already_have_refused"]),
    # ---- found in the independent review of the M10 PR (docs/milestones/M10_REVIEW.md)
    M("review: trailing-slash redirects come back (Host-steered, http://)", AP, "openapi_url=None, redirect_slashes=False)", "openapi_url=None)", [TS], ["trailing_slash"]),
    M("review: startup options a pooler refuses", PI, 'application_name="docsdue-public", **({"sslmode": mode} if mode else {}))',
      'application_name="docsdue-public", options="-c statement_timeout=5000", **({"sslmode": mode} if mode else {}))', [TS], ["startup_options"]),
    M("review: timeouts not set inside the transaction", PI, '    cur.execute("SET LOCAL statement_timeout = \'5s\'; SET LOCAL lock_timeout = \'2s\'")', "    pass", [TD], ["timeouts_are_set"]),
    M("review: a remote database may fall back to plaintext", PI, "    return None if (not host or host.startswith(\"/\") or host in LOCAL_HOSTS) else \"require\"", "    return None", [TS], ["always_uses_tls"]),
    M("review: /readyz checks the database on every call", AP, 'if ready["at"] is None or now - ready["at"] >= READY_TTL:', "if True:", [TS], ["at_most_every_15"]),
    M("review: idle addresses are kept forever", LI, "                if now - seen < self.max_idle: break", "                break", [TS], ["forgotten_after_an_hour"]),
    # ---- the screen in demo mode
    M("ui: demo actions stay enabled", JS, 'el.querySelectorAll("button:not([data-nav-only])").forEach(b => { b.disabled = true; b.setAttribute("aria-disabled", "true"); b.title = DEMO_NOTE; });',
      'el.querySelectorAll("button:not([data-nav-only])").forEach(b => { b.title = DEMO_NOTE; });', [TU], ["every_action_is_off"]),
    M("ui: the queue's Gmail button is live in the demo", JS, 'disabled: !approved || DEMO, "aria-disabled": String(!approved || DEMO), "data-gmail": "preview"', 'disabled: !approved, "aria-disabled": String(!approved), "data-gmail": "preview"', [TU], ["every_action_is_off"]),
    M("ui: no waking-up message", JS, 'say("Waking up the demo server, this can take about a minute…", false, "waking")', 'say("")', [TU], ["waking_up"]),
    M("ui: the row checkbox is a 15 px target", JS, 'h("label", { class: "pick" }, box),', "box,", [TU], ["targets_reflow_forced_colours"]),
    M("ui: a failure does not say whether anything was lost", JS, 'h("p", { class: "small muted", text: lost + " " + todo }),', "", [TU], ["whether_anything_was_lost"]),
    M("ui: the queue never says it is done", JS, "    if (need) return null;\n", "    return null;\n", [TU], ["says_when_it_is_done"]),
    M("ui: single-key shortcuts cannot be turned off", JS, "    if (!S.single || k.length !== 1) return;\n", "    if (k.length !== 1) return;\n", [TU], ["single_keys_can_be_turned_off"]),
    M("ui: Ctrl K opens no palette", JS, 'ev.preventDefault(); if (!document.querySelector("dialog[open]")) palette(); return; }', "return; }", [TU], ["palette_and_sheet"]),
    M("ui: moving through the queue rebuilds the whole list", JS, "    renderPreview(rows[i]);\n    prefetch(rows, i);\n", "    renderList();\n", [TU], ["changes_two_rows_not_the_list"]),
    M("ui: the queue shows no proof chain", JS, "    parts.push(line);\n", "", [TU], ["shows_its_proof_chain_in_one_line"]),
    M("ui: a finding gives no reason", JS, 'reason ? h("p", { class: "why", "data-why": "" }, reason) : null,', "null,", [TU], ["says_why_with_the_numbers"]),
    M("ui: an overdue job looks like any other open job", JS, 'const overdue = (r) => !!(r.due_date && r.group !== "complete" && daysUntil(r.due_date) < 0);',
      "const overdue = (r) => false;", [TU], ["overdue_jobs_are_marked"]),
    M("ui: the queue prints 'null' while jobs need a person", JS, '      doneForNow(q) || "",', "      doneForNow(q),", [TU], ["says_when_it_is_done"]),
    M("ui: on a phone the sections are a bar at the top, out of thumb reach", CS, "  .rail { position: fixed; top: auto; bottom: 0;", "  .rail { position: sticky; top: 0; bottom: auto;", [TU], ["thumb_zone"]),
    M("ui: a draft's lines do not say which checklist item they came from", JS, '      messageBody(d, c),', '      h("div", { class: "body", text: d.body }),', [TU], ["names_the_checklist_item"]),
    M("ui: a line a person changed is credited to a checklist item", JS, 'matched = !!it; from = it ? "From checklist item: "', 'matched = true; from = it ? "From checklist item: "', [TU], ["names_the_checklist_item"]),
    M("ui: the labels are written into the message's own text", JS, 'h("span", { class: "ln", "data-from": from, "data-matched": String(matched), text: ln })',
      'h("span", { class: "ln", "data-from": from, "data-matched": String(matched), text: ln + "  [" + from + "]" })', [TU], ["names_the_checklist_item"]),
    M("sample: the banner says something else", PG, 'DEMO_BANNER = "Interactive demo using sample data. Changes reset. No real documents or emails."',
      'DEMO_BANNER = "Interactive demo using sample data."', [TSD, TSB], ["banner_is_exactly", "banner_reads_exactly"]),
    M("sample: Upload documents says nothing", JS, '    if (up) up.addEventListener("click", refuseUpload);\n', "", [TSB], ["upload_accepts_no_file"]),
    M("sample: a decision is sent to the server", JS, '      if (method !== "GET") return sampleStep(path, body || {});', "", [TSB], ["changes_this_tab_only"]),
    M("sample: Reset keeps the decisions", JS, "    S.sandbox = {}; S.q = null; S.docs = {}; S.picked.clear();", "    S.q = null; S.docs = {}; S.picked.clear();", [TSB], ["reset_puts_it_back"]),
    M("sample: the known-limit case is not labelled in the queue", JS, 'h("span", { class: "chip limit", "data-known-limit": "", text: "Known limit" })', "null", [TSB], ["known_limit_case_is_labelled"]),
    M("sample: deadlines are counted against fixture periods", JS, "    for (const r of q.items) { r.due_date = null; r.due_rule = null; }\n", "", [TSB], ["no_deadline_is_counted"]),
    M("sample: a case not built from its fixture", "scripts/sample_cases.py", '    return dict(docs=(CS.inv("p1", D(2026, 2, 3), status="needs_review"),))',
      '    return dict(docs=(CS.inv("p1", D(2026, 2, 3)),))', [TSD], ["built_from_its_fixture"]),
    M("ui: Undo puts nothing back", JS, "    Object.assign(S, f); S.sel = 0; await queue(true);", "    S.sel = 0; await queue(true);", [TU], ["undo_is_offered"]),
    M("ui: the undo toast never goes away", JS, "S.toastTimer = setTimeout(() => toast(null), TOAST_MS);", "S.toastTimer = 0;", [TU], ["undo_is_offered"]),
    M("ui: an undo outlives the screen it was made on", JS, "    if (S.undo && S.undoAt !== location.hash) toast(null);\n", "", [TU], ["undo_is_offered"]),
    M("ui: on a phone the decision scrolls away with the finding", CS, "  .actionbar .main, .decide { position: sticky;", "  .actionbar .main, .decide { position: static;", [TU], ["thumb_zone"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    import m4_audit as m4
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M10_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M10_NEG_WORKERS", "3"))) as ex: results = list(ex.map(m4._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m10: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("src/public/app.py", "src/public/pages.py", "src/public/pilot.py", "src/public/settings.py", "src/public/limits.py", "src/public/serve.py",
              "src/public/static/public.css", "src/public/demo_snapshot/index.json", "db/public/0001_pilot_requests.sql", "db/public/0002_app_role.sql",
              "render.yaml", ".env.example", "requirements-public.txt", "scripts/warmup.py", "scripts/build_demo_snapshot.py", "docs/DEPLOY_DEMO.md",
              "docs/milestones/M10.md", "docs/milestones/M10_PLAN.md",
              *[f"artifacts/milestones/M10/{n}" for n in (*JUNIT, "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt", "browser/axe_results.json")]): need(p)
    if problems: return finish(problems)
    for n in ("negative_check.json", "lifecycle.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    nc = json.loads((EVID / "negative_check.json").read_text())
    if nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]): problems.append("negative check incomplete or a defect went undetected")
    lc = json.loads((EVID / "lifecycle.json").read_text())
    if lc.get("steps", 0) < MIN_LIFECYCLE_STEPS: problems.append(f"lifecycle ran {lc.get('steps')} steps (expected at least {MIN_LIFECYCLE_STEPS})")
    names = set()
    for fn, minimum in JUNIT.items():
        cases = list(ET.parse(EVID / fn).getroot().iter("testcase"))
        bad = [c for c in cases if c.find("failure") is not None or c.find("error") is not None]
        skipped = [c for c in cases if c.find("skipped") is not None]
        if len(cases) < minimum: problems.append(f"{fn}: only {len(cases)} tests (expected at least {minimum})")
        if bad: problems.append(f"{fn}: {len(bad)} failed/errored tests")
        if skipped: problems.append(f"{fn}: {len(skipped)} skipped tests (a skipped test is not evidence)")
        names |= {c.get("name", "").split("[")[0] for c in cases}
    axe = json.loads((EVID / "browser" / "axe_results.json").read_text())
    if {x["width"] for x in axe} != {"phone", "desktop"} or any(v["impact"] in ("serious", "critical") for x in axe for v in x["violations"]): problems.append("axe results are incomplete or show a serious/critical violation")
    shots = {p.stem for p in (EVID / "browser" / "screenshots").glob("*.png")}
    for s in ("public-landing", "public-pilot", "public-privacy", "public-404", "demo-queue", "demo-clients", "demo-review", "demo-draft"):
        if not {f"{s}-phone", f"{s}-desktop"} <= shots: problems.append(f"screenshots of {s} at both widths are missing")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("exactly one request stored, as sent: ok", "the site's login cannot read requests: ok", "Demo only: nothing is saved or sent.", "answers 429: ok",
                 "key or password values found in it: 0", "Nothing is deployed", "the dataset is unchanged for the next visitor: ok"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_public_\w+\.py::(\w+)", status))
    if len(cited) < 12: problems.append(f"docs/STATUS.md cites {len(cited)} M10 test ids (expected at least 12)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m10 = (ROOT / "docs/milestones/M10.md").read_text()
    for h in ("## Five-line founder summary", "## What is proven and what is not", "## Routes and behaviour", "## Security findings", "## Known gaps", "## Verified", "## Founder's next manual steps"):
        if h not in m10: problems.append(f"docs/milestones/M10.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+(.*?)\n## ", m10, re.S)                # the section up to the next heading (items may have sub-bullets)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    plain = re.sub(r"(?i)not (yet )?deployed|not production-ready|never (deployed|production)|no deployment|nothing (is|was) deployed|before (you )?deploy\w*|deploy(s|ed|ing)? (it )?(later|by hand)", "", m10)
    if re.search(r"(?i)\bis (now )?(live|deployed)\b|\bin production\b|\bproduction-ready\b", plain): problems.append("docs/milestones/M10.md claims a deployment or production readiness")
    if "ADR-016" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-016 is missing from docs/DECISIONS.md")
    risks = (ROOT / "docs/RISK_REGISTER.md").read_text()
    for r in ("R52", "R53", "R54", "R55", "R56", "R57"):
        if not re.search(rf"^\| {r} \|", risks, re.M): problems.append(f"docs/RISK_REGISTER.md lacks {r}")
    readme = (ROOT / "README.md").read_text()
    if "make verify-m10" not in readme or "public.serve" not in readme: problems.append("README.md does not document make verify-m10 and the public site")
    ry = (ROOT / "render.yaml").read_text()
    if "autoDeploy: false" not in ry or "plan: free" not in ry or re.search(r"(?im)^\s+value:\s*(postgres|https?://)", ry): problems.append("render.yaml must be free, manual-deploy and hold no connection value")
    for p in [*(ROOT / "src/public/demo_snapshot").rglob("*"), *EVID.rglob("*"), ROOT / ".env.example", ROOT / "render.yaml", ROOT / "docs/DEPLOY_DEMO.md"]:
        if p.is_file() and p.suffix != ".png" and SECRET.search(p.read_text(errors="ignore")): problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m10:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
