"""M3b evidence and verification (secure intake, part b: client upload links, the accessible upload page, sandboxed previews): lifecycle transcript
(real CLIs, a real API server process started WITHOUT an access log, a real clamd, a client and staff over real HTTP), mutation-based negative check,
verify. Subcommands: lifecycle | negative-check | verify. Offline: a private PostgreSQL on a unix socket, clamd on a unix socket, the API on 127.0.0.1.
Every link token and access code is replaced by <token>/<code> in the transcript; verify checks that none survived."""
import argparse, concurrent.futures as cf, datetime as dt, json, os, pathlib, re, shutil, socket, subprocess, sys, tempfile, time
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "milestones" / "M3b"
# Floors, not inventories (see m3a_audit.py): raise them with the tests.
JUNIT = {"links_junit.xml": 57, "preview_junit.xml": 21, "link_faults_junit.xml": 4, "upload_page_junit.xml": 6}
MIN_MUTATIONS = 48
MIN_LIFECYCLE_STEPS = 50
BROWSER_PAGES = ("upload-empty", "upload-received", "upload-checked", "upload-error", "code", "code-wrong", "locked", "invalid")


def write(name, text):
    EVID.mkdir(parents=True, exist_ok=True)
    (EVID / name).write_text(text if isinstance(text, str) else json.dumps(text, indent=1, sort_keys=True) + "\n")


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


# ============================================================================================ lifecycle
def cmd_lifecycle(a):
    import httpx
    import intake_fixtures as X
    import mda_support as M
    from clamav_support import Clamd
    from mdb import seed
    from mdb.pgharness import Cluster
    out, failures, steps, secrets_seen = [], [], [0], []
    c = Cluster().init().start(); pw = c.new_passwords()
    work = pathlib.Path(tempfile.mkdtemp(prefix="m3b-life-")); store, quar = work / "store", work / "quarantine"
    jwks = work / "jwks.json"; jwks.write_text(json.dumps(M.KEYS.jwks()))
    server_log = work / "server.log"
    clamd, server = None, None
    T, TB_ = seed.tenant_id("alder"), seed.tenant_id("brindle")
    J1 = seed.job_id("alder", "FB01", 1)
    tok = lambda practice, who: {"Authorization": "Bearer " + M.KEYS.mint(seed.user_id(practice, who))}
    try:
        c.create_database("links")
        base = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "MDA_DB_HOST": str(c.sock), "MDA_DB_PORT": str(c.port), "MDA_DB_NAME": "links", "MDA_ADMIN_USER": "postgres",
                "MDA_AUTHENTICATOR_PASSWORD": pw["mda_authenticator"], "MDA_SERVICE_PASSWORD": pw["mda_service"], "MDA_STORE_DIR": str(store), "MDA_QUARANTINE_DIR": str(quar)}
        for k in ("MDA_OWNER_PASSWORD", "MDA_ADMIN_PASSWORD"): base.pop(k, None)

        def step(title, args, expect_exit, show=True):
            r = subprocess.run([sys.executable, "-m", *args], capture_output=True, text=True, env=base, cwd=ROOT, timeout=300)
            steps[0] += 1
            out.append(f"\n$ python -m {' '.join(args)}   # {title}\n{(r.stdout + r.stderr).rstrip() if show else '(output omitted)'}\nexit status: {r.returncode}")
            if r.returncode != expect_exit: failures.append(f"{title}: expected exit {expect_exit}, got {r.returncode}")
            return r

        def shown(path): return path.replace(str(T), "<A>").replace(str(TB_), "<B>").replace(str(J1), "<job>")

        def http(title, method, path, expect, headers=None, client=None, note=None, **kw):
            r = getattr(client or api, method)(path, headers=headers if headers is not None else tok("alder", "reviewer"), **kw)
            steps[0] += 1
            ctype = r.headers.get("content-type", "")
            if "json" in ctype:
                body = r.json()
                if isinstance(body, dict):
                    body = {k: v for k, v in body.items() if k in ("id", "error", "state", "reason", "status", "pages", "max_files", "expires_at", "files_received",
                                                                   "access_code", "shown_once", "url_path", "items", "preview_status", "preview_pages", "preview_reason", "message")}
                    if "items" in body and isinstance(body["items"], list):
                        body["items"] = [{k: i.get(k) for k in ("filename", "state", "reason", "status", "page", "kind", "width", "height", "action", "max_files", "files_received") if k in i} for i in body["items"]][:12]
                desc = json.dumps(body, default=str)[:700]
            elif "html" in ctype:
                h1 = re.search(r"<h1>(.*?)</h1>", r.text, re.S)
                desc = f"<html> title={re.search(r'<title>(.*?)</title>', r.text, re.S).group(1)!r} h1={h1.group(1).strip() if h1 else None!r}"
            else: desc = f"<{len(r.content)} bytes {ctype}>"
            loc = r.headers.get("location")
            out.append(f"\n$ {method.upper()} {shown(path)}   # {title}\nHTTP {r.status_code} {desc}" + (f"\n   Location: {shown(loc)}" if loc else "") + (f"\n   {note(r)}" if note else ""))
            if r.status_code != expect: failures.append(f"{title}: expected HTTP {expect}, got {r.status_code}")
            return r

        def multipart(files): return [("files", (n, d, t)) for n, d, t in files]

        step("provision the runtime roles (incl. the new NOLOGIN roles mda_link and mda_linkdef)", ["mdb.roles", "provision"], 0)
        step("upgrade to latest (0006: upload links, access codes, link sessions, previews)", ["mdb.migrate", "up"], 0)
        step("declare this database a DEMO deployment", ["mdb.migrate", "declare-environment", "demo"], 0)
        step("seed two fictional practices", ["mdb.seed", "--environment", "demo", "--store-dir", str(store)], 0)
        clamd = Clamd(); base["MDA_CLAMD_SOCKET"] = clamd.socket
        from intake.scanner import ClamdScanner
        eng, built = ClamdScanner(clamd.socket).version()
        out.append(f"\n# clamd started on a private unix socket: {eng}, signatures built {built:%Y-%m-%d %H:%M} UTC")
        port = _free_port()
        api_env = {**base, "MDA_DB_USER": "mda_authenticator", "MDA_DB_PASSWORD": pw["mda_authenticator"], "MDA_JWT_ISSUER": M.ISS, "MDA_JWT_AUDIENCE": M.AUD,
                   "MDA_JWKS_FILE": str(jwks), "MDA_LINK_COOKIE_INSECURE": "1"}
        log_f = open(server_log, "w")
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "api.app:app_from_env", "--host", "127.0.0.1", "--port", str(port), "--no-access-log", "--log-level", "info"],
                                  env=api_env, cwd=ROOT, stdout=log_f, stderr=subprocess.STDOUT)
        api = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
        for _ in range(100):
            try:
                if api.get("/healthz").status_code == 200: break
            except httpx.HTTPError: time.sleep(0.2)
        else: raise RuntimeError("the API server did not start")
        out.append("\n# API server process started: uvicorn --factory api.app:app_from_env --no-access-log on 127.0.0.1 (the link token is in the URL path, so the"
                   "\n# access log stays off; the cookie Secure flag is off only because this local server speaks plain http: MDA_LINK_COOKIE_INSECURE=1)")
        LINKS = f"/v1/tenants/{T}/jobs/{J1}/links"
        job = api.get(f"/v1/tenants/{T}/jobs/{J1}", headers=tok("alder", "reviewer")).json()
        client_name = api.get(f"/v1/tenants/{T}/clients/{job['client_id']}", headers=tok("alder", "reviewer")).json()["name"]

        # ---- staff create links
        l1 = http("a reviewer creates a link: 14 days by default, the job's remaining capacity, token shown once", "post", LINKS, 201, json={}).json()
        secrets_seen.append(l1["url_path"].split("/u/")[1])
        lc = http("a link WITH an access code (sent to the client separately): shown once", "post", LINKS, 201, json={"access_code": True, "max_files": 3}).json()
        secrets_seen += [lc["url_path"].split("/u/")[1], lc["access_code"]]
        ll = http("a second coded link, to show the lockout", "post", LINKS, 201, json={"access_code": True, "max_files": 1}).json()
        secrets_seen += [ll["url_path"].split("/u/")[1], ll["access_code"]]
        http("31 days is refused (30 at most)", "post", LINKS, 422, json={"expires_in_days": 31})
        http("21 files is refused (20 at most)", "post", LINKS, 422, json={"max_files": 21})
        http("a read-only member cannot create links", "post", LINKS, 403, headers=tok("alder", "readonly"), json={})
        r = http("another practice listing this job's links sees none (row-level security)", "get", f"/v1/tenants/{TB_}/jobs/{J1}/links", 200, headers=tok("brindle", "admin"))
        if r.json()["items"]: failures.append("another practice sees this job's links")
        r = http("the link list shows status and counts, never the token", "get", LINKS, 200)
        if any(s in r.text for s in secrets_seen): failures.append("a token or code appears in the link list")

        # ---- the client, with no sign-in
        cl = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
        r = http("the client opens the link on a phone: practice name and period only", "get", l1["url_path"], 200, headers={}, client=cl,
                 note=lambda r: f"contains the practice name: {'Alder' in r.text}; the client's name: {client_name in r.text}; the job title: {job['title'] in r.text}")
        if client_name in r.text or job["title"] in r.text or "Alder" not in r.text: failures.append("the page reveals more than the practice name and period")
        if r.headers.get("content-security-policy", "").find("script-src") != -1: failures.append("the page CSP allows scripts")
        out.append(f"\n   Content-Security-Policy: {r.headers.get('content-security-policy')}\n   X-Robots-Tag: {r.headers.get('x-robots-tag')}")
        bad1 = http("an unknown token", "get", "/u/" + "A" * 43, 404, headers={}, client=cl)
        http("a malformed token", "get", "/u/short", 404, headers={}, client=cl)
        files = [("receipt.pdf", X.mini_pdf(pages=2), "application/pdf"), ("photo.png", X.png(), "image/png"),
                 ("statement.csv", b'date,payee,amount\n2025-04-07,"=HYPERLINK(""http://x.test"")",-12.50\n2025-04-08,Bakery,3.20\n', "text/csv"),
                 ("invoice.pdf", X.EICAR, "application/pdf"), ("receipts.zip", X.zip_bytes(), "application/zip")]
        http("the client sends five files in one form (multipart, streamed)", "post", l1["url_path"] + "/files", 303, headers={}, client=cl, files=multipart(files), follow_redirects=False)
        http("the same receipt again: received once, no slot used", "post", l1["url_path"] + "/files", 303, headers={}, client=cl, files=multipart(files[:1]), follow_redirects=False)
        http("eleven files at once: the first 10 are taken as they stream in, the 11th is refused (at most 10 per send)", "post", l1["url_path"] + "/files", 413, headers={}, client=cl,
             files=multipart([(f"p{i}.csv", f"a,b\n{i},x\n".encode(), "text/csv") for i in range(11)]))
        http("a 21 MB file: refused while it streams in", "post", l1["url_path"] + "/files", 413, headers={}, client=cl, files=multipart([("big.pdf", b"%PDF-" + b"0" * (21 * 1024 * 1024), "application/pdf")]))
        states = lambda r: re.findall(r'<span class="name">(.*?)</span> <span class="label">(.*?)</span>', r.text)
        r = http("the client's page: every file listed, 'Being checked'", "get", l1["url_path"], 200, headers={}, client=cl, note=lambda r: f"files: {states(r)}")
        r = http("staff see the uploads in the job, quarantined, attributed to the link", "get", f"/v1/tenants/{T}/jobs/{J1}/uploads", 200)
        uploads = {u["filename"]: u for u in r.json()["items"]}
        if len(uploads) < 5 or any(u["state"] != "quarantined" for u in uploads.values()): failures.append("uploads not all quarantined before the worker ran")
        step("intake worker: scan, validate, release and render previews (real ClamAV, real sandbox)", ["intake.worker", "--once"], 0)
        r = http("the client's page after checking: each state in words", "get", l1["url_path"], 200, headers={}, client=cl, note=lambda r: f"files: {states(r)}")
        got = dict(states(r))
        want = {"receipt.pdf": "Accepted", "photo.png": "Accepted", "statement.csv": "Accepted", "invoice.pdf": "Not accepted", "receipts.zip": "Not accepted", **{f"p{i}.csv": "Accepted" for i in range(10)}}
        if got != want: failures.append(f"client page states {got} != {want}")

        # ---- previews (staff only)
        ups = {u["filename"]: u for u in api.get(f"/v1/tenants/{T}/jobs/{J1}/uploads", headers=tok("alder", "reviewer")).json()["items"]}
        P = lambda name, page=None: f"/v1/tenants/{T}/uploads/{ups[name]['id']}/previews" + (f"/{page}" if page else "")
        for name in ("receipt.pdf", "photo.png", "statement.csv"):
            u = http(f"status of {name}: clean, preview ready", "get", f"/v1/tenants/{T}/uploads/{ups[name]['id']}", 200).json()
            if (u["state"], u["preview_status"]) != ("clean", "ready"): failures.append(f"{name}: {u['state']}/{u['preview_status']}")
        r = http("the PDF's previews: one PNG per page", "get", P("receipt.pdf"), 200)
        if [i["page"] for i in r.json()["items"]] != [1, 2]: failures.append("PDF preview pages")
        hdr = lambda r: f"Content-Type: {r.headers.get('content-type')}; X-Content-Type-Options: {r.headers.get('x-content-type-options')}; CSP: {r.headers.get('content-security-policy')}; starts {r.content[:8]!r}"
        r = http("view page 2 of the PDF: a fresh PNG, inline, nosniff, sandboxed", "get", P("receipt.pdf", 2), 200, note=hdr)
        if not r.content.startswith(b"\x89PNG") or r.headers.get("x-content-type-options") != "nosniff": failures.append("PDF preview is not a locked-down PNG")
        http("view the photo's preview", "get", P("photo.png", 1), 200, note=hdr)
        r = http("view the CSV's preview: neutralised rows as JSON", "get", P("statement.csv", 1), 200, note=lambda r: f"rows: {r.json()['rows']}")
        if r.json()["rows"][1][1] != "'=HYPERLINK(\"http://x.test\")" or r.json()["rows"][1][2] != "-12.50": failures.append("CSV preview not neutralised as expected")
        ups_all = {u["filename"]: u for u in api.get(f"/v1/tenants/{T}/jobs/{J1}/uploads", headers=tok("alder", "reviewer")).json()["items"]}
        r = http("the malware file has no preview", "get", f"/v1/tenants/{T}/uploads/{ups_all['invoice.pdf']['id']}/previews/1", 404)
        http("another practice cannot view a preview", "get", f"/v1/tenants/{TB_}/uploads/{ups['receipt.pdf']['id']}/previews/1", 404, headers=tok("brindle", "admin"))
        http("the client page has no route to previews", "get", l1["url_path"] + "/previews/1", 404, headers={}, client=cl)

        # ---- the access code
        cc = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
        http("a coded link asks for the code first, and shows nothing else", "get", lc["url_path"], 200, headers={}, client=cc,
             note=lambda r: f"mentions the practice: {'Alder' in r.text}")
        http("sending a file without the code is refused", "post", lc["url_path"] + "/files", 200, headers={}, client=cc, files=multipart([("x.csv", b"a,b\n1,2\n", "text/csv")]))
        http("a wrong code", "post", lc["url_path"] + "/code", 400, headers={}, client=cc, data={"code": "WRONG123"})
        r = http("the right code (typed in lower case): a session cookie, HttpOnly, SameSite=Strict, scoped to this link", "post", lc["url_path"] + "/code", 303, headers={}, client=cc,
                 data={"code": lc["access_code"].lower()}, follow_redirects=False,
                 note=lambda r: "Set-Cookie flags: " + "; ".join(p.strip() for p in r.headers.get("set-cookie", "").split(";")[1:]).replace(lc["url_path"].split("/u/")[1], "<token>"))
        http("now the upload page", "get", lc["url_path"], 200, headers={}, client=cc)
        http("send a file with the session", "post", lc["url_path"] + "/files", 303, headers={}, client=cc, files=multipart([("bank.csv", b"date,amount\n2025-05-01,10.00\n", "text/csv")]), follow_redirects=False)
        cx = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
        for i in range(1, 6):
            http(f"wrong code {i} of 5 on the other coded link", "post", ll["url_path"] + "/code", 400 if i < 5 else 403, headers={}, client=cx, data={"code": f"WRONG00{i}"})
        http("the RIGHT code after five wrong ones: still locked", "post", ll["url_path"] + "/code", 403, headers={}, client=cx, data={"code": ll["access_code"]})
        http("staff see the link as locked", "get", LINKS, 200)

        # ---- revoke
        http("staff revoke the first link", "post", f"/v1/tenants/{T}/links/{l1['id']}/revoke", 200)
        r = http("the client opens it again: the same page as an unknown link", "get", l1["url_path"], 404, headers={}, client=cl)
        if r.text != bad1.text: failures.append("a revoked link is distinguishable from an unknown one")
        http("and cannot send", "post", l1["url_path"] + "/files", 404, headers={}, client=cl, files=multipart([("late.csv", b"a,b\n1,2\n", "text/csv")]))
        r = http("the audit log: link creation, revocation, preview views (as admin)", "get", f"/v1/tenants/{T}/audit?limit=200", 200, headers=tok("alder", "admin"))
        acts = [i["action"] for i in r.json()["items"]]
        out.append(f"\n   actions counted: object.preview={acts.count('object.preview')}, upload_links.insert={acts.count('upload_links.insert')}, upload_links.update={acts.count('upload_links.update')}")
        if acts.count("object.preview") < 3: failures.append("preview views are not audited")
        step("intake worker: the coded link's file", ["intake.worker", "--once"], 0)
        step("verify the audit hash chain of every tenant", ["mdb.audit", "verify"], 0)
        step("operator: queue health", ["intake.ops", "health"], 0)
        step("operator: sweep the quarantine for orphaned files (none expected)", ["intake.ops", "sweep"], 0)
        step("migration status", ["mdb.migrate", "status"], 0)
        step("rollback the links/previews migration on this disposable database", ["mdb.migrate", "down", "--to", "5", "--confirm-destroy"], 0)
        step("forward recovery", ["mdb.migrate", "up"], 0)
        # schema as it exists
        conn = c.connect("links"); conn.autocommit = True; cur = conn.cursor(); dump = []
        def table(title, q):
            cur.execute(q); cols = [x.name for x in cur.description]
            dump.append(f"\n== {title} ==\n" + " | ".join(cols) + "\n" + "\n".join(" | ".join("" if v is None else str(v) for v in r) for r in cur.fetchall()))
        TABLES = "('upload_links','link_sessions','document_previews','uploads')"
        table("roles", "SELECT rolname, rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname LIKE 'mda\\_%' ORDER BY 1")
        table("RLS enabled and forced, policies", f"SELECT c.relname, c.relrowsecurity AS rls, c.relforcerowsecurity AS forced, (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies FROM pg_class c WHERE c.relnamespace = 'mda'::regnamespace AND c.relname IN {TABLES} ORDER BY 1")
        table("policies", f"SELECT tablename, policyname, cmd, roles FROM pg_policies WHERE schemaname = 'mda' AND tablename IN {TABLES} ORDER BY 1, 2")
        table("table privileges (mda_link holds none)", "SELECT table_name, grantee, string_agg(privilege_type, ',' ORDER BY privilege_type) FROM information_schema.role_table_grants WHERE table_schema = 'mda' AND (table_name IN ('upload_links','link_sessions','document_previews') OR grantee IN ('mda_link','mda_linkdef')) AND grantee <> 'mda_owner' GROUP BY 1, 2 ORDER BY 1, 2")
        table("column privileges on upload_links (no staff read of token_hash, code_hash, code_salt)", "SELECT grantee, privilege_type, string_agg(column_name, ',' ORDER BY column_name) FROM information_schema.column_privileges WHERE table_schema = 'mda' AND table_name = 'upload_links' AND grantee <> 'mda_owner' GROUP BY 1, 2 ORDER BY 1, 2")
        table("link and preview functions", "SELECT proname, proowner::regrole, prosecdef, proacl FROM pg_proc WHERE pronamespace = 'mda'::regnamespace AND (proname LIKE 'link\\_%' OR proname IN ('audit_preview','upload_link_guard','upload_transition')) ORDER BY 1")
        conn.close()
        out.append("\n\n########## LINK AND PREVIEW SCHEMA AS IT EXISTS AFTER THE LIFECYCLE ##########" + "\n".join(dump))
    except Exception as e:
        failures.append(f"lifecycle aborted: {type(e).__name__}: {str(e)[:300]}")
    finally:
        if server: server.terminate(); server.wait(20)
        if clamd: clamd.stop()
        c.destroy()
    log_text = server_log.read_text() if server_log.exists() else ""
    leaked = [i for i, s in enumerate(secrets_seen) if s in log_text]
    out.append(f"\n\n# API server log: {len(log_text.splitlines())} lines; link tokens or access codes found in it: {len(leaked)}")
    if leaked: failures.append("a link token or access code reached the server log")
    text = "# M3b lifecycle transcript: real CLIs, a real API server process and a real clamd against a throwaway PostgreSQL 16, " + dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + "\n" + "".join(out) + "\n"
    for s in secrets_seen: text = text.replace(s, "<code>" if len(s) == 8 else "<token>")
    for k, v in pw.items():
        if v in text: failures.append(f"the transcript contains the {k} secret")
    if steps[0] < MIN_LIFECYCLE_STEPS: failures.append(f"only {steps[0]} lifecycle steps ran (expected at least {MIN_LIFECYCLE_STEPS})")
    text = text.replace(str(c.sock), "<socket-dir>").replace(str(work), "<work-dir>")
    write("lifecycle_transcript.txt", text)
    shutil.rmtree(work, ignore_errors=True)
    write("lifecycle.json", dict(ok=not failures, problems=failures, steps=steps[0]))
    print(f"lifecycle: {'PASS' if not failures else 'FAIL'} ({steps[0]} steps)"); [print("  -", f) for f in failures]
    return 1 if failures else 0


# ============================================================================================ negative check
def M(name, file, old, new, tests, expect): return dict(name=name, file=file, old=old, new=new, tests=tests, expect=expect, count=None)


MG, CP, PV, SB, W, AP = "db/migrations/0006_links_previews.up.sql", "src/api/client_pages.py", "src/intake/preview.py", "src/intake/sandbox.py", "src/intake/worker.py", "src/api/app.py"
TD, TL, TP, TF, TB = "tests/test_links_db.py", "tests/test_links_api.py", "tests/test_preview.py", "tests/test_link_faults.py", "tests/test_upload_page_browser.py"
MUT = [
    # ---- database: links
    M("DB: links may last a year", MG, "expires_at <= created_at + interval '30 days'", "expires_at <= created_at + interval '365 days'", [TD], ["expires_within_thirty_days"]),
    M("DB: a link may allow more than the job's remaining capacity", MG, "IF NEW.max_files > 20 - live THEN", "IF false THEN", [TD], ["remaining_capacity"]),
    M("DB: a revoked link can be revived", MG, "IF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at THEN RAISE", "IF false THEN RAISE", [TD], ["revocation_is_final"]),
    M("DB: link counters can be reset", MG, "IF NEW.files_received < OLD.files_received OR NEW.failed_attempts < OLD.failed_attempts THEN", "IF false THEN", [TD], ["counters_never_go_back"]),
    M("DB: links can be created on a production deployment", MG, "CREATE TRIGGER upload_links_0_no_links_in_production BEFORE INSERT ON mda.upload_links FOR EACH ROW EXECUTE FUNCTION mda.refuse_upload_in_production();", "", [TD], ["on_production"]),
    M("DB: staff can read token hashes back", MG, "GRANT SELECT (id, tenant_id, job_id, expires_at,", "GRANT SELECT (id, tenant_id, job_id, token_hash, code_hash, code_salt, expires_at,", [TD], ["never_read_token_or_code_hashes"]),
    M("DB: read-only members can create links", MG, "upload_links_staff_insert ON mda.upload_links FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IN ('admin','reviewer'))",
      "upload_links_staff_insert ON mda.upload_links FOR INSERT TO mda_authenticated WITH CHECK (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL)", [TD, TL], ["read_only_members", "who_may_create"]),
    M("DB: expired links still work", MG, "IF NOT FOUND OR l.revoked_at IS NOT NULL OR l.expires_at <= now() THEN RETURN NULL", "IF NOT FOUND OR l.revoked_at IS NOT NULL THEN RETURN NULL", [TD, TL], ["expired"]),
    M("DB: revoked links still work", MG, "IF NOT FOUND OR l.revoked_at IS NOT NULL OR l.expires_at", "IF NOT FOUND OR l.expires_at", [TD, TL, TF], ["revoked"]),
    M("DB: the access code is never actually required", MG, "SELECT l.code_hash IS NULL OR (p_session_hash IS NOT NULL", "SELECT true OR (p_session_hash IS NOT NULL", [TD, TL], ["shows_nothing_until_the_code", "access_code_flow"]),
    M("DB: a locked link still accepts the right code", MG, "  IF l.locked_at IS NOT NULL THEN RETURN 'locked'; END IF;\n  IF l.code_hash IS NULL THEN RETURN 'ok'; END IF;", "  IF l.code_hash IS NULL THEN RETURN 'ok'; END IF;", [TD, TL], ["lock_the_link"]),
    M("DB: code guesses are not serialised (a burst can beat the lockout)", MG, "DECLARE l mda.upload_links := mda.link_resolve(p_token_hash, NULL, true);", "DECLARE l mda.upload_links := mda.link_resolve(p_token_hash, NULL, false);", [TD], ["simultaneous_guesses"]),
    M("DB: a link takes files past its cap", MG, "IF mda.link_files_remaining(l) < 1 THEN RAISE EXCEPTION 'this link has no files left'", "IF false THEN RAISE EXCEPTION 'this link has no files left'", [TD, TL], ["file_cap", "full_link"]),
    M("DB: a link's status shows the whole job", MG, "u.upload_link_id = l.id ORDER BY u.created_at", "u.job_id = l.job_id ORDER BY u.created_at", [TD], ["only_the_files_sent_through_this_link"]),
    M("DB: link_view returns the job title (the column grant must refuse it too)", MG, "RETURN QUERY SELECT 'ok'::text, t.name, j.period_start", "RETURN QUERY SELECT 'ok'::text, t.name || ' - ' || j.title, j.period_start", [TD, TL], ["practice_name_and_period_only", "practice_and_period_only"]),
    M("DB: the client role may read uploads directly", MG, "TO mda_link;\nSET LOCAL ROLE mda_policy;", "TO mda_link;\nGRANT SELECT ON mda.uploads TO mda_link;\nSET LOCAL ROLE mda_policy;", [TD], ["cannot_touch_any_table"]),
    M("DB: the client role may resolve links itself", MG, "mda.link_status(bytea, bytea) TO mda_link;", "mda.link_status(bytea, bytea), mda.link_resolve(bytea, bytea, boolean) TO mda_link;", [TD], ["only_the_link_functions"]),
    # ---- database: previews
    M("DB: previews readable across tenants", MG, "CREATE POLICY document_previews_staff_read ON mda.document_previews FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);",
      "CREATE POLICY document_previews_staff_read ON mda.document_previews FOR SELECT TO mda_authenticated USING (true);", [TP], ["isolated_by_the_database"]),
    M("DB: a preview view can be audited for a preview that does not exist", MG, "  IF NOT EXISTS (SELECT 1 FROM mda.document_previews p WHERE p.tenant_id = tid AND p.upload_id = p_upload AND p.page = p_page) THEN",
      "  IF false THEN", [TP], ["audited_for_a_preview_that_exists"]),
    # ---- the client page
    M("Page: no per-file size limit while streaming", CP, '            if len(cur_part["data"]) > MAX_FILE: raise TooLarge("file")', "            pass", [TL], ["limits_are_enforced_while_the_body_streams"]),
    M("Page: no per-send file count", CP, "MAX_FILES_PER_REQUEST = 10", "MAX_FILES_PER_REQUEST = 1000", [TL], ["limits_are_enforced_while_the_body_streams"]),
    M("Page: unbounded multipart headers", CP, "max_header_count=8", "max_header_count=10000", [TL], ["too_many_header_lines"]),
    M("Page: the session cookie is readable by scripts", CP, "httponly=True", "httponly=False", [TL], ["access_code_flow"]),
    M("Page: the session cookie works on every path", CP, 'path=f"/u/{token}", httponly', 'path="/", httponly', [TL], ["access_code_flow"]),
    M("Config: the Secure cookie flag is off by default", "src/api/config.py", "link_cookie_secure: bool = True", "link_cookie_secure: bool = False", [TL], ["secure_cookie_flag_is_on_by_default"]),
    M("Page: no HTML escaping", CP, 'autoescape=select_autoescape(["html"])', "autoescape=False", [TL], ["filenames_are_escaped"]),
    M("Page: the CSP allows inline scripts", CP, "PAGE_CSP = \"default-src 'none'; style-src 'self';", "PAGE_CSP = \"default-src 'none'; script-src 'unsafe-inline'; style-src 'self';", [TL, TB], ["practice_and_period_only", "csp_stops_an_injected_script"]),
    M("Page: the token is logged", CP, "        if not TOKEN_RE.match(token): return invalid()\n        st, files = await run_in_threadpool(view, token_hash(token), session_hash(request))",
      "        if not TOKEN_RE.match(token): return invalid()\n        log.warning('link opened: %s', token)\n        st, files = await run_in_threadpool(view, token_hash(token), session_hash(request))", [TL], ["never_reaches_the_logs"]),
    M("Page: the file field loses its label", "src/api/templates/upload.html", '<label for="files">Choose files</label>', "<span>Choose files</span>", [TB], ["no_serious_accessibility_problem"]),
    M("Page: no language declared", "src/api/templates/base.html", '<html lang="en-GB">', "<html>", [TB], ["no_serious_accessibility_problem"]),
    M("Page: hint text with too little contrast", "src/api/static/upload.css", "--muted: #484949;", "--muted: #b8b8b8;", [TB], ["no_serious_accessibility_problem"]),
    M("Page: the focus ring is removed", "src/api/static/upload.css", ":focus-visible { outline: 3px solid var(--focus);", ":focus-visible { outline: none;", [TB], ["reachable_by_keyboard"]),
    M("Page: a fixed-width layout that scrolls sideways on a phone", "src/api/static/upload.css", ":root { --ink:", "body { min-width: 640px; }\n:root { --ink:", [TB], ["no_serious_accessibility_problem"]),
    # ---- previews: renderer, sandbox, worker, API
    M("Preview: no pixel cap", PV, "MAX_SIDE = 1600", "MAX_SIDE = 4000", [TP], ["giant_page", "one_png_per_page"]),
    M("Preview: the original image bytes are passed through", PV, "    return _png(ImageOps.exif_transpose(img))", '    return {"kind": "png", "width": img.width, "height": img.height, "data": data}', [TP], ["carry_no_metadata", "exif_orientation"]),
    M("Preview: EXIF orientation ignored", PV, "    return _png(ImageOps.exif_transpose(img))", "    return _png(img)", [TP], ["exif_orientation"]),
    M("Preview: CSV cells not neutralised", PV, "safe_intake_cell(c)[:CSV_CELL]", "c[:CSV_CELL]", [TP], ["csv_preview_is_bounded_neutralised", "neutralises_csv_cells_itself"]),
    M("Preview: CSV rows unbounded", PV, "CSV_ROWS = 50", "CSV_ROWS = 5000", [TP], ["csv_preview_is_bounded_neutralised"]),
    M("Preview: CSV columns unbounded", PV, "CSV_COLS = 50", "CSV_COLS = 5000", [TP], ["wide_csv"]),
    M("Worker: a preview failure holds the file back", W, '            return {"preview_status": "unavailable", "preview_reason": "preview_sandbox_unavailable"}, []', '            raise Retry("sandbox_unavailable")', [TP], ["leaves_the_file_clean"]),
    M("Worker: previews rendered from the quarantined original", W, "        pcols, prows = self._previews(c, released)", "        pcols, prows = self._previews(c, self.quarantine.get(c.tenant_id, c.upload_id))", [TP], ["only_ever_sees_the_released_bytes"]),
    M("Worker: a preview written before a crash is not reused", W, "            try: return self.store.get(tenant, oid)", '            try: raise StoreError("refused")', [TP, TF], ["rendered_twice", "converges_to_one_set"]),
    M("API: previews served without a sandbox CSP", AP, "    PREVIEW_CSP = \"default-src 'none'; sandbox\"", "    PREVIEW_CSP = \"default-src *\"", [TP], ["locked_down_response"]),
    M("API: preview bytes not checked against their hash", AP, '            if hashlib.sha256(data).hexdigest() != row["sha256"]:\n                log.error("preview bytes', '            if False:\n                log.error("preview bytes', [TP], ["tampered_preview_bytes"]),
    M("API: preview views not audited", AP, '            cur.execute("SELECT mda.audit_preview(%s, %s)", (str(uid), pg))', "            pass", [TP], ["is_audited"]),
    M("API: preview pages unbounded", AP, "pg: int = Path(..., ge=1, le=20)", "pg: int = Path(...)", [TP], ["page_numbers_are_bounded"]),
    M("API: access codes use look-alike characters (0/O, 1/I/L)", AP, "CODE_ALPHABET = \"ABCDEFGHJKMNPQRSTUVWXYZ23456789\"", "CODE_ALPHABET = \"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789\"", [TL], ["eight_easy_characters"]),
]
MUT += [
    M("DB: an expired or revoked link is told apart from an unknown one", MG, "  IF l.id IS NULL THEN RETURN QUERY SELECT 'invalid'::text, NULL::text,",
      "  IF l.id IS NULL THEN RETURN QUERY SELECT 'invalid'::text, (SELECT 'known' FROM mda.upload_links x WHERE x.token_hash = p_token_hash),", [TL, TD], ["indistinguishable", "same_page"]),
]


def cmd_negative_check(a):
    import m2_audit as m2
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M3B_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M3B_NEG_WORKERS", "4"))) as ex: results = list(ex.map(m2._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m3b: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


# ============================================================================================ verify
def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("db/migrations/0006_links_previews.up.sql", "db/migrations/0006_links_previews.down.sql", "src/api/client_pages.py", "src/intake/preview.py",
              "src/api/templates/base.html", "src/api/templates/upload.html", "src/api/templates/code.html", "src/api/templates/message.html", "src/api/static/upload.css",
              "tests/vendor/axe-core-4.10.3/axe.min.js", "tests/vendor/axe-core-4.10.3/SHA256SUMS", "tests/vendor/axe-core-4.10.3/LICENSE", "docs/milestones/M3b.md",
              *[f"artifacts/milestones/M3b/{n}" for n in (*JUNIT, "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt", "browser/axe_results.json")]): need(p)
    if problems: return finish(problems)
    for n in ("negative_check.json", "lifecycle.json"):
        j = json.loads((EVID / n).read_text())
        if not j["ok"]: problems.append(f"{n} records a failure: {j['problems']}")
    nc = json.loads((EVID / "negative_check.json").read_text())
    if nc["n_mutations"] < MIN_MUTATIONS or not nc["control"]["ok"] or any(not m["detected"] for m in nc["mutations"]):
        problems.append(f"negative check is incomplete ({nc['n_mutations']} mutations, expected at least {MIN_MUTATIONS}) or has an undetected defect")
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
    ax = json.loads((EVID / "browser" / "axe_results.json").read_text())
    import hashlib
    vend = ROOT / "tests/vendor/axe-core-4.10.3"
    if hashlib.sha256((vend / "axe.min.js").read_bytes()).hexdigest() not in (vend / "SHA256SUMS").read_text(): problems.append("vendored axe-core does not match SHA256SUMS")
    if ax["serious_or_critical"] != 0: problems.append(f"axe found {ax['serious_or_critical']} serious or critical violations")
    seen = {(r["page"], r["width"]) for r in ax["results"]}
    for pg in BROWSER_PAGES:
        for w in ("phone", "desktop"):
            if (pg, w) not in seen: problems.append(f"axe did not check {pg} at {w} width")
            if not (EVID / "browser" / "screenshots" / f"{pg}-{w}.png").exists(): problems.append(f"missing screenshot {pg}-{w}.png")
    if not (EVID / "browser" / "screenshots" / "no-javascript-flow-phone.png").exists(): problems.append("missing the no-JavaScript flow screenshot")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("<token>", "<code>", "Being checked", "Accepted", "Not accepted", "image/png", "nosniff", "HttpOnly", "the RIGHT code after five wrong ones", "found in it: 0", "exit status: 0"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    if re.search(r"/u/[A-Za-z0-9_-]{43}", tr.replace("/u/" + "A" * 43, "")): problems.append("a link token survived in the lifecycle transcript")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_(?:links_db|links_api|preview|link_faults|upload_page_browser)\.py::(\w+)", status))
    if len(cited) < 10: problems.append(f"docs/STATUS.md cites {len(cited)} M3b test ids (expected at least 10)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m3 = (ROOT / "docs/milestones/M3b.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps", "## Verified"):
        if h not in m3: problems.append(f"docs/milestones/M3b.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,8})", m3)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if "ADR-009" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-009 is missing from docs/DECISIONS.md")
    risks = (ROOT / "docs/RISK_REGISTER.md").read_text()
    for r in ("R36", "R37", "R38"):
        if f"| {r} |" not in risks: problems.append(f"docs/RISK_REGISTER.md lacks {r}")
    readme = (ROOT / "README.md").read_text()
    for t in ("make verify-m3b", "make verify-m3", "--no-access-log"):
        if t not in readme: problems.append(f"README.md does not document {t}")
    for p in EVID.rglob("*"):
        if p.is_file() and p.suffix != ".png" and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|PASSWORD '[^']{8,}'|Bearer ey", p.read_text(errors="ignore")):
            problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m3b:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
