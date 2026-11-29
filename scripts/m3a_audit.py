"""M3a evidence and verification (secure intake, part a): lifecycle transcript (real CLIs, a real API server process, a real clamd, real uploads over
HTTP), mutation-based negative check, verify. Subcommands: lifecycle | negative-check | verify. Offline: a private PostgreSQL on a unix socket, clamd
on a unix socket, the API on 127.0.0.1 only. Needs PostgreSQL 16 server binaries and ClamAV with signatures (scripts/setup_clamav.sh)."""
import argparse, concurrent.futures as cf, datetime as dt, json, os, pathlib, re, shutil, socket, subprocess, sys, tempfile, time
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
EVID = ROOT / "artifacts" / "milestones" / "M3a"
# Floors, not inventories: each equals the count in the committed evidence when it was last raised; the actual counts live in the junit files and
# negative_check.json. A floor below the current count would let tests or planted defects silently disappear: raise it with them.
JUNIT = {"intake_junit.xml": 292, "upload_faults_junit.xml": 17, "scanner_junit.xml": 7}
MIN_MUTATIONS = 53
MIN_LIFECYCLE_STEPS = 40
MIN_MATRIX_FIXTURES = 71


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
    out, failures, steps = [], [], [0]
    c = Cluster().init().start(); pw = c.new_passwords()
    work = pathlib.Path(tempfile.mkdtemp(prefix="m3a-life-")); store, quar = work / "store", work / "quarantine"
    jwks = work / "jwks.json"; jwks.write_text(json.dumps(M.KEYS.jwks()))
    clamd, server = None, None
    T, TB_ = seed.tenant_id("alder"), seed.tenant_id("brindle")
    J1, J2 = seed.job_id("alder", "FB01", 1), seed.job_id("alder", "MP02", 1)
    tok = lambda practice, who: {"Authorization": "Bearer " + M.KEYS.mint(seed.user_id(practice, who))}
    try:
        c.create_database("intake")
        base = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "MDA_DB_HOST": str(c.sock), "MDA_DB_PORT": str(c.port), "MDA_DB_NAME": "intake", "MDA_ADMIN_USER": "postgres",
                "MDA_AUTHENTICATOR_PASSWORD": pw["mda_authenticator"], "MDA_SERVICE_PASSWORD": pw["mda_service"], "MDA_STORE_DIR": str(store), "MDA_QUARANTINE_DIR": str(quar)}
        for k in ("MDA_OWNER_PASSWORD", "MDA_ADMIN_PASSWORD"): base.pop(k, None)

        def step(title, args, expect_exit, env=None, show=True):
            r = subprocess.run([sys.executable, "-m", *args], capture_output=True, text=True, env=env or base, cwd=ROOT, timeout=300)
            steps[0] += 1
            out.append(f"\n$ python -m {' '.join(args)}   # {title}\n{(r.stdout + r.stderr).rstrip() if show else '(output omitted)'}\nexit status: {r.returncode}")
            if r.returncode != expect_exit: failures.append(f"{title}: expected exit {expect_exit}, got {r.returncode}")
            return r

        def http(title, method, path, expect, headers=None, **kw):
            r = getattr(api, method)(path, headers=headers or tok("alder", "reviewer"), **kw)
            steps[0] += 1
            try: body = r.json()
            except Exception: body = f"<{len(r.content)} bytes>"
            if isinstance(body, dict):
                body = {k: v for k, v in body.items() if k in ("id", "error", "state", "reason", "detected_type", "pages", "formula_cells", "duplicate_of", "message", "items")}
                if "items" in body: body["items"] = [{k: i.get(k) for k in ("filename", "state", "reason")} for i in body["items"]]
            shown = path.replace(str(T), "<A>").replace(str(TB_), "<B>").replace(str(J1), "<job1>").replace(str(J2), "<job2>")
            out.append(f"\n$ {method.upper()} {shown}   # {title}\nHTTP {r.status_code} {json.dumps(body, default=str)[:600]}")
            if r.status_code != expect: failures.append(f"{title}: expected HTTP {expect}, got {r.status_code}")
            return r

        step("provision the runtime roles (incl. the new NOLOGIN queue role mda_queue)", ["mdb.roles", "provision"], 0)
        step("upgrade to latest (0005 intake: uploads, intake_jobs, state machine, queue)", ["mdb.migrate", "up"], 0)
        step("declare this database a DEMO deployment", ["mdb.migrate", "declare-environment", "demo"], 0)
        step("seed two fictional practices", ["mdb.seed", "--environment", "demo", "--store-dir", str(store)], 0)
        clamd = Clamd(); base["MDA_CLAMD_SOCKET"] = clamd.socket
        from intake.scanner import ClamdScanner
        eng, built = ClamdScanner(clamd.socket).version()
        out.append(f"\n# clamd started on a private unix socket: {eng}, signatures built {built:%Y-%m-%d %H:%M} UTC")
        port = _free_port()
        api_env = {**base, "MDA_DB_USER": "mda_authenticator", "MDA_DB_PASSWORD": pw["mda_authenticator"], "MDA_JWT_ISSUER": M.ISS, "MDA_JWT_AUDIENCE": M.AUD, "MDA_JWKS_FILE": str(jwks)}
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "--factory", "api.app:app_from_env", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
                                  env=api_env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        api = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=60)
        for _ in range(100):
            try:
                if api.get("/healthz").status_code == 200: break
            except httpx.HTTPError: time.sleep(0.2)
        else: raise RuntimeError("the API server did not start")
        out.append(f"\n# API server process started: uvicorn --factory api.app:app_from_env on 127.0.0.1 (separate process, real HTTP)")
        up = lambda job=J1: f"/v1/tenants/{T}/jobs/{job}/uploads"
        files = {"receipt.pdf": X.mini_pdf(pages=2), "photo.png": X.png(), "statement.csv": b'date,payee,amount\n2025-04-07,"=HYPERLINK(""http://x.test"")",-12.50\n2025-04-08,Bakery,3.20\n',
                 "invoice.pdf (EICAR test file)": X.EICAR, "receipts.zip": X.zip_bytes(), "locked.pdf": X.encrypted_pdf(),
                 "form.pdf (JavaScript)": dict((n, f) for n, f, *_ in X.FIXTURES)["pdf_javascript_open_action"](), "picture.png (PNG with a PDF appended)": X.png() + X.mini_pdf()}
        ids = {}
        for name, data in files.items():
            ids[name] = http(f"upload {name}", "post", up(), 202, params={"filename": name.split(" ")[0]}, content=data).json()["id"]
        r = http("the same PDF sent again (a client retry): same upload, nothing new stored", "post", up(), 200, params={"filename": "receipt-again.pdf"}, content=files["receipt.pdf"])
        if r.json().get("id") != ids["receipt.pdf"]: failures.append("a retried upload got a new id")
        ids["photo.png in job 2"] = http("the same photo to ANOTHER job of the same practice", "post", up(J2), 202, params={"filename": "photo.png"}, content=files["photo.png"]).json()["id"]
        http("a read-only member cannot upload", "post", up(), 403, headers=tok("alder", "readonly"), params={"filename": "x.pdf"}, content=X.mini_pdf())
        http("over the 20 MB limit: refused before the body is read", "post", up(), 413, params={"filename": "big.pdf"}, content=b"%PDF-" + b"0" * (20 * 1024 * 1024))
        http("another practice's admin cannot see this upload", "get", f"/v1/tenants/{TB_}/uploads/{ids['receipt.pdf']}", 404, headers=tok("brindle", "admin"))
        http("every upload starts quarantined; nothing is downloadable yet", "get", f"/v1/tenants/{T}/jobs/{J1}/uploads", 200)
        step("intake worker: process everything that is due (real ClamAV, real sandbox)", ["intake.worker", "--once"], 0)
        expect = {"receipt.pdf": ("clean", None), "photo.png": ("clean", None), "statement.csv": ("clean", None), "invoice.pdf (EICAR test file)": ("rejected", "malware_detected"),
                  "receipts.zip": ("rejected", "archive_refused"), "locked.pdf": ("rejected", "encrypted_pdf"), "form.pdf (JavaScript)": ("rejected", "active_content"),
                  "picture.png (PNG with a PDF appended)": ("rejected", "polyglot"), "photo.png in job 2": ("duplicate", None)}
        for name, (st, reason) in expect.items():
            u = http(f"status of {name}", "get", f"/v1/tenants/{T}/uploads/{ids[name]}", 200).json()
            if (u.get("state"), u.get("reason")) != (st, reason): failures.append(f"{name}: expected {st}/{reason}, got {u.get('state')}/{u.get('reason')}")
        rel = lambda name: api.get(f"/v1/tenants/{T}/uploads/{ids[name]}", headers=tok("alder", "reviewer")).json()["released_object_id"]
        d = http("download the released PDF: identical bytes, served as an attachment", "get", f"/v1/tenants/{T}/objects/{rel('receipt.pdf')}", 200)
        if d.content != files["receipt.pdf"] or not d.headers.get("content-disposition", "").startswith("attachment"): failures.append("released PDF differs or is not an attachment")
        d = http("download the released CSV: the formula cell is neutralised, the negative amount is kept", "get", f"/v1/tenants/{T}/objects/{rel('statement.csv')}", 200)
        out.append(f"   released CSV: {d.content.decode()!r}")
        if b"\"'=HYPERLINK" not in d.content or b",-12.50" not in d.content: failures.append("CSV not neutralised as expected")
        from intake.worker import released_object_id
        import uuid as _u
        http("the malware file has no released copy to download", "get", f"/v1/tenants/{T}/objects/{released_object_id(_u.UUID(ids['invoice.pdf (EICAR test file)']))}", 404)
        # scanner outage: fail closed, then recover
        clamd.stop(); clamd = None
        ids["late.csv"] = http("upload while the malware scanner is DOWN", "post", up(), 202, params={"filename": "late.csv"}, content=b"a,b\nlate,1\n").json()["id"]
        r = step("intake worker with no scanner: the file stays quarantined and the job is re-queued with backoff", ["intake.worker", "--once"], 0)
        if "retry:scan_unavailable" not in r.stdout: failures.append("worker did not report retry:scan_unavailable")
        u = http("status while the scanner is down: still held", "get", f"/v1/tenants/{T}/uploads/{ids['late.csv']}", 200).json()
        if u.get("state") != "quarantined": failures.append("an upload left quarantine while the scanner was down")
        step("operator: queue health", ["intake.ops", "health"], 0)
        clamd = Clamd(); base["MDA_CLAMD_SOCKET"] = clamd.socket
        out.append("\n# clamd restarted"); time.sleep(6)                    # first retry is due 5 s after the failure
        step("intake worker after the scanner is back", ["intake.worker", "--once"], 0)
        u = http("status after recovery", "get", f"/v1/tenants/{T}/uploads/{ids['late.csv']}", 200).json()
        if u.get("state") != "clean": failures.append("upload not processed after the scanner came back")
        step("operator: retry is refused for an upload that is not in needs_attention", ["intake.ops", "retry", "--tenant", str(T), "--upload", ids["receipt.pdf"]], 1)
        step("operator: sweep the quarantine for orphaned files (none expected)", ["intake.ops", "sweep"], 0)
        step("verify the audit hash chain of every tenant (all intake decisions are audited)", ["mdb.audit", "verify"], 0)
        step("migration status", ["mdb.migrate", "status"], 0)
        step("rollback the intake migration on this disposable database", ["mdb.migrate", "down", "--to", "4", "--confirm-destroy"], 0)
        step("forward recovery", ["mdb.migrate", "up"], 0)
        # schema as it exists
        conn = c.connect("intake"); conn.autocommit = True; cur = conn.cursor(); dump = []
        def table(title, q):
            cur.execute(q); cols = [x.name for x in cur.description]
            dump.append(f"\n== {title} ==\n" + " | ".join(cols) + "\n" + "\n".join(" | ".join("" if v is None else str(v) for v in r) for r in cur.fetchall()))
        table("roles", "SELECT rolname, rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname LIKE 'mda\\_%' ORDER BY 1")
        table("intake tables: RLS enabled and forced, policies", "SELECT c.relname, c.relrowsecurity AS rls, c.relforcerowsecurity AS forced, (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) AS policies FROM pg_class c WHERE c.relnamespace = 'mda'::regnamespace AND c.relname IN ('uploads','intake_jobs','storage_objects') ORDER BY 1")
        table("intake policies", "SELECT tablename, policyname, cmd, roles FROM pg_policies WHERE schemaname = 'mda' AND tablename IN ('uploads','intake_jobs','storage_objects') ORDER BY 1, 2")
        table("intake privileges", "SELECT table_name, grantee, string_agg(privilege_type, ',' ORDER BY privilege_type) FROM information_schema.role_table_grants WHERE table_schema = 'mda' AND table_name IN ('uploads','intake_jobs','storage_objects') AND grantee <> 'mda_owner' GROUP BY 1, 2 ORDER BY 1, 2")
        table("intake triggers", "SELECT event_object_table, trigger_name, action_timing, string_agg(event_manipulation, ',') FROM information_schema.triggers WHERE event_object_schema = 'mda' AND event_object_table IN ('uploads','intake_jobs') GROUP BY 1, 2, 3 ORDER BY 1, 2")
        table("queue functions", "SELECT proname, proowner::regrole, prosecdef, proacl FROM pg_proc WHERE pronamespace = 'mda'::regnamespace AND proname IN ('claim_intake_job','enqueue_upload','intake_queue_health','upload_transition','upload_job_limit') ORDER BY 1")
        conn.close()
        out.append("\n\n########## INTAKE SCHEMA AS IT EXISTS AFTER THE LIFECYCLE ##########" + "\n".join(dump))
    except Exception as e:
        failures.append(f"lifecycle aborted: {type(e).__name__}: {str(e)[:300]}")
    finally:
        if server: server.terminate(); server.wait(20)
        if clamd: clamd.stop()
        c.destroy()
    text = "# M3a lifecycle transcript: real CLIs, a real API server process and a real clamd against a throwaway PostgreSQL 16, " + dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") + "\n" + "".join(out) + "\n"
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


MG6 = "db/migrations/0006_links_previews.up.sql"         # 0006 replaces mda.upload_transition(): the live state machine is defined there now
F_, SB, SC, W, MG, AP = "src/intake/formats.py", "src/intake/sandbox.py", "src/intake/scanner.py", "src/intake/worker.py", "db/migrations/0005_intake.up.sql", "src/api/app.py"
TF, TS, TSC, TD, TA_, TFA = "tests/test_intake_formats.py", "tests/test_intake_sandbox.py", "tests/test_intake_scanner.py", "tests/test_intake_db.py", "tests/test_intake_api.py", "tests/test_upload_faults.py"
MUT = [
    # ---- formats
    M("Formats: accept ZIP archives", F_, '"zip": "archive_refused", ', "", [TF], ["test_fixture_reaches_its_named_outcome"]),
    M("Formats: accept Office/OLE files", F_, '"office": "office_refused", ', "", [TF], ["test_fixture_reaches_its_named_outcome"]),
    M("Formats: accept executables", F_, '"executable": "executable_refused", ', "", [TF], ["test_fixture_reaches_its_named_outcome"]),
    M("Formats: skip the raw PDF name scan", F_, '        if n in _PDF_DANGER_NAMES: return f"name /{n}"', "        pass", [TF], ["pdf_hex_escaped_javascript_in_an_unlisted_object"]),
    M("Formats: do not decode #xx escapes in PDF names", F_, 'return re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m[1], 16)]), raw).decode("latin-1")', 'return raw.decode("latin-1")', [TF], ["pdf_hex_escaped_javascript_in_an_unlisted_object"]),
    M("Formats: skip the structural PDF walk", F_, "    if len(ids) > MAX_PDF_OBJECTS: return f\"{len(ids)} objects\"", "    return None", [TF], ["compressed_object_stream"]),
    M("Formats: ignore dangerous PDF action types", F_, 'if str(o.get("/S", "")) in _PDF_DANGER_ACTIONS: return f"action {o.get(\'/S\')}"', "pass", [TF], ["pdf_launch_action_in_compressed_object_stream"]),
    M("Formats: allow embedded file specifications", F_, 'if str(o.get("/Type", "")) == "/EmbeddedFile" or ("/EF" in o and str(o.get("/Type", "")) == "/Filespec"): return "embedded file"', "pass", [TF], ["pdf_embedded_file_spec_in_compressed_object_stream"]),
    M("Formats: accept encrypted PDFs", F_, 'if reader.is_encrypted: return None, None, ("encrypted_pdf", "")', "pass", [TF], ["pdf_encrypted"]),
    M("Formats: raise the page limit", F_, "MAX_PDF_PAGES = 20", "MAX_PDF_PAGES = 50", [TF], ["pdf_twenty_one_pages"]),
    M("Formats: raise the pixel limit", F_, "MAX_IMAGE_PIXELS = 40_000_000", "MAX_IMAGE_PIXELS = 400_000_000", [TF], ["png_claims_64_megapixels"]),
    M("Formats: no check for an archive inside the file", F_, 'if _zip_inside(data): return "ZIP archive inside"', "pass", [TF], ["png_with_zip_inside_a_chunk"]),
    M("Formats: allow data after the end of a PDF", F_, 'if tail: return f"{len(tail)} bytes after the end of the PDF"', "pass", [TF], ["pdf_with_bytes_after_eof"]),
    M("Formats: allow data after the end of a PNG", F_, 'if end is not None and data[end:]: return f"{len(data) - end} bytes after the end of the image"', "pass", [TF], ["png_with_trailing_bytes"]),
    M("Formats: allow data after the end of a JPEG", F_, '        if tail: return f"{len(tail)} bytes after the end of the image"', "        pass", [TF], ["jpeg_with_trailing_bytes"]),
    M("Formats: no scan for scripts or documents hidden in an image", F_, '        if low.find(sig, 1) >= 0: return f"{what} inside"', "        pass", [TF], ["jpeg_with_script_in_comment"]),
    M("Formats: accept one-column text as CSV", F_, 'if len(r) < 2: return _no("unsupported_type", "one-column text, not a CSV table")', "pass", [TF], ["plain_text_one_column"]),
    M("Formats: accept ragged rows (prose with a comma)", F_, 'if len(r) != width: return _no("csv_invalid"', 'if False: return _no("csv_invalid"', [TF], ["prose_with_a_comma"]),
    M("Formats: raise the CSV column limit", F_, "MAX_CSV_COLUMNS = 200", "MAX_CSV_COLUMNS = 2000", [TF], ["csv_too_many_columns"]),
    M("CSV intake: treat any leading digit-ish cell as a number", "src/intake/csvsafe.py", "if v and any(c.isdigit() for c in v) and _PLAIN_NUMBER.match(v): return v", "if v and any(c.isdigit() for c in v): return v", [TF], ["plain_numbers_in_a_client_csv"]),
    M("CSV intake: release formula cells unneutralised", F_, "w.writerow([safe_intake_cell(c) for c in r])", "w.writerow(r)", [TF], ["formula_cell_neutralised", "released_csv_has_every_formula_cell"]),
    # ---- sandbox
    M("Sandbox: no network namespace", "src/intake/_child.py", "    try: os.unshare(os.CLONE_NEWNET)  ", "    try: pass  ", [TS], ["no_network_at_all"]),
    M("Sandbox: keep root", "src/intake/_child.py", "    if os.geteuid() == 0:  ", "    if False:  ", [TS], ["runs_unprivileged"]),
    M("Sandbox: pass the parent's environment (secrets) to the parser", SB, 'env={"LANG": "C.UTF-8"}', "env=dict(os.environ)", [TS], ["runs_unprivileged"]),
    M("Sandbox: crash instead of refusing when root cannot be dropped", "src/intake/_child.py", "        try: os.setgroups([]); os.setgid(65534); os.setuid(65534)\n        except OSError as e:",
      "        os.setgroups([]); os.setgid(65534); os.setuid(65534)\n        if False:", [TS], ["cannot_drop_root"]),
    M("Sandbox: drop root before loading the parser code", "src/intake/_child.py", "    mod = _warm(cfg)\n    _drop_root()", "    _drop_root()\n    mod = _warm(cfg)", [TS], ["no_read_access_to_the_code"]),
    M("Sandbox: no memory limit", "src/intake/_child.py", '(resource.RLIMIT_AS, cfg["mem"])', "(resource.RLIMIT_AS, resource.RLIM_INFINITY)", [TS], ["memory_exhaustion"]),
    M("Sandbox: no CPU limit", "src/intake/_child.py", 'resource.setrlimit(resource.RLIMIT_CPU, (cfg["cpu"], cfg["cpu"] + 1))', "pass", [TS], ["cpu_exhaustion"]),
    M("Sandbox: treat missing isolation as a verdict on the file", SB, '    if p.returncode == EXIT_ISOLATION: raise SandboxError("isolation_unavailable", p.stderr.decode("utf-8", "replace")[-200:])',
      '    if p.returncode == EXIT_ISOLATION: return _too_complex("x")', [TS], ["environmental_failures_raise"]),
    M("Sandbox: trust an 'accepted' answer without released bytes", SB, '    if pages is None and v.ok != (rel is not None): raise SandboxError("bad_output", "accepted without released bytes, or refused with them")', "    pass", [TS], ["environmental_failures_raise"]),
    # ---- scanner
    M("Scanner: accept stale signatures", SC, "        if age > self.max_age: raise", "        if False: raise", [TSC, TFA], ["stale_signatures"]),
    M("Scanner: treat an error reply as clean", SC, '        raise ScannerUnavailable("scan_error", r[:120])', '        return ScanResult("clean", engine)', [TSC], ["fails_closed"]),
    # ---- worker
    M("Worker: skip the malware scan", W, "        try: scan = self.scanner.scan(data)", '        try: scan = __import__("intake.scanner", fromlist=["x"]).ScanResult("clean", "skipped")', [TA_], ["malware_is_rejected", "scan_runs_before_the_parser"]),
    M("Worker: no duplicate detection", W, "            if dup:", "            if False:", [TA_], ["is_a_duplicate"]),
    M("Worker: do not check the quarantined bytes against the recorded hash", W, "if hashlib.sha256(data).hexdigest() != sha or len(data) != size:", "if False:", [TFA], ["altered_quarantine_copy"]),
    M("Worker: no lease fencing", W, "        if cur.rowcount != 1: raise LostLease()\n\n    def _decide", "        pass\n\n    def _decide", [TFA], ["lost_its_lease"]),
    M("Worker: retry forever", W, "                if c.attempts >= c.max_attempts:", "                if False:", [TFA, TA_], ["outlasts_the_retries", "needs_attention_is_visible"]),
    M("Worker: no backoff", W, "        delay = min(self.backoff_cap, self.backoff_base * (2 ** (c.attempts - 1)))", "        delay = 0", [TFA], ["backs_off_until_it_returns"]),
    M("Worker: no cap on crash loops", W, "            if c.attempts > c.max_attempts:", "            if False:", [TFA], ["kills_every_worker"]),
    M("Worker: refuse to reuse a release written before a crash", W, "            try: return self.store.get(tenant, oid)", "            try: raise StoreError(\"refused\")", [TFA], ["before_committing_converges"]),
    # ---- database
    M("DB: no per-job file limit", MG, "IF n >= 20 THEN", "IF n >= 2000 THEN", [TD, TA_], ["twenty"]),
    M("DB: no queue job for a new upload", MG, "CREATE TRIGGER uploads_3_enqueue AFTER INSERT ON mda.uploads FOR EACH ROW EXECUTE FUNCTION mda.enqueue_upload();", "", [TD], ["exactly_one_job"]),
    M("DB: expired leases are never reclaimed", MG, " OR (q.state = 'running' AND q.lease_until < clock_timestamp())\n   ORDER BY", "\n   ORDER BY", [TD], ["expired_lease"]),
    M("DB: anyone with the service login may claim, whatever the actor", MG, "  IF NOT mda.actor_is_service() THEN RAISE EXCEPTION 'only the internal service may claim intake jobs'", "  IF false THEN RAISE EXCEPTION 'only the internal service may claim intake jobs'", [TD], ["only_the_service_may_claim"]),
    M("DB: staff keep their direct storage_objects insert", MG, "DROP POLICY storage_objects_staff_insert ON mda.storage_objects;\nREVOKE INSERT ON mda.storage_objects FROM mda_authenticated;", "", [TD], ["no_longer_create_a_downloadable_file"]),
    M("DB: uploads accepted on production", MG, "CREATE TRIGGER uploads_0_no_upload_in_production BEFORE INSERT ON mda.uploads FOR EACH ROW EXECUTE FUNCTION mda.refuse_upload_in_production();", "", ["tests/test_api_functional.py"], ["uploads_are_disabled_on_a_production"]),
    M("DB: any member of any tenant can read uploads", MG, "CREATE POLICY uploads_staff_read ON mda.uploads FOR SELECT TO mda_authenticated USING (tenant_id = mda.current_tenant_id() AND mda.actor_role(tenant_id) IS NOT NULL);",
      "CREATE POLICY uploads_staff_read ON mda.uploads FOR SELECT TO mda_authenticated USING (true);", [TD], ["other_tenants_cannot_see_uploads"]),
    M("DB: a clean upload may point at another job's file", MG6, "    IF o_job IS DISTINCT FROM NEW.job_id THEN RAISE EXCEPTION", "    IF false THEN RAISE EXCEPTION", [TD], ["released_into_its_own_job"]),
    M("DB: allow needs_attention -> clean without a fresh check", MG6, "(OLD.state = 'needs_attention' AND NEW.state IN ('quarantined','rejected'))", "(OLD.state = 'needs_attention' AND NEW.state IN ('quarantined','rejected','clean'))", [TD], ["needs_attention_cannot_jump_to_clean"]),
    M("DB: uploads table without FORCE RLS", MG, "ALTER TABLE mda.uploads ENABLE ROW LEVEL SECURITY; ALTER TABLE mda.uploads FORCE ROW LEVEL SECURITY;", "ALTER TABLE mda.uploads ENABLE ROW LEVEL SECURITY;", ["tests/test_db_security.py"], ["forces_row_level_security"]),
    # ---- API
    M("API: accept a readable store as the quarantine", AP, '    if not isinstance(quarantine, QuarantineWriter): raise TypeError', "    if False: raise TypeError", [TA_], ["write_only_quarantine"]),
    M("API: the job file limit becomes a server error", AP, '        if code == "54000": return JSONResponse(', '        if code == "x54000": return JSONResponse(', [TA_], ["twenty_first_file"]),
    M("DB: the same bytes to the same job can be recorded twice", MG, "  UNIQUE (tenant_id, job_id, sha256),", "", [TD], ["same_bytes_to_the_same_job_are_one_upload"]),     # the API pre-check is only an optimisation; this is the guarantee
]


def cmd_negative_check(a):
    import m2_audit as m2                  # the same copier, runner and junit reader as M2 (the copy is made readable for the sandbox's 'nobody' user)
    files = sorted({f for m in MUT for f in m["tests"]}); ks = sorted({e for m in MUT for e in m["expect"]})
    d = m2._copy_tree()
    try: rc, n, bad = m2._pytest(d, files, ks)
    finally: shutil.rmtree(d, ignore_errors=True)
    control = dict(name="control: unmutated copy passes the same test selection", ok=rc == 0 and n > 0 and not bad, tests_run=n, failing=bad)
    only = os.environ.get("M3A_NEG_ONLY")
    todo = [m for m in MUT if not only or only.lower() in m["name"].lower()]
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("M3A_NEG_WORKERS", "4"))) as ex: results = list(ex.map(m2._run_mutation, todo))
    problems = [] if control["ok"] else [f"control failed: {bad[:5]}"]
    problems += [f"NOT DETECTED: {r['name']} ({r.get('note', '')})" for r in results if not r["detected"]]
    if not only: write("negative_check.json", dict(ok=not problems, problems=problems, control=control, mutations=results, n_mutations=len(results)))
    print(f"negative-check-m3a: {sum(r['detected'] for r in results)}/{len(results)} planted defects detected; control {'passes' if control['ok'] else 'FAILS'}")
    for r in results: print(f"  [{'x' if r['detected'] else ' '}] {r['name']}  ({r.get('failing_total', 0)} failing tests)")
    [print("  -", p) for p in problems]
    return 1 if problems else 0


# ============================================================================================ verify
def cmd_verify(a):
    problems = []
    need = lambda p: (ROOT / p).exists() or problems.append(f"missing deliverable: {p}")
    for p in ("db/migrations/0005_intake.up.sql", "db/migrations/0005_intake.down.sql", "src/intake/formats.py", "src/intake/sandbox.py", "src/intake/_child.py", "src/intake/scanner.py",
              "src/intake/worker.py", "src/intake/ops.py", "src/intake/quarantine.py", "scripts/setup_clamav.sh", "docs/milestones/M3a.md",
              *[f"artifacts/milestones/M3a/{n}" for n in (*JUNIT, "intake_matrix.json", "negative_check.json", "lifecycle.json", "lifecycle_transcript.txt")]): need(p)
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
        if skipped: problems.append(f"{fn}: {len(skipped)} skipped tests (a skipped intake or scanner test is not evidence)")
        names |= {c.get("name", "").split("[")[0] for c in cases}
    mx = json.loads((EVID / "intake_matrix.json").read_text())
    if mx["fixtures"] < MIN_MATRIX_FIXTURES or not all(r["match"] for r in mx["rows"]): problems.append(f"intake matrix incomplete or mismatched ({mx['fixtures']} rows)")
    if not any(r["observed"] == "rejected:malware_detected" for r in mx["rows"]): problems.append("intake matrix lacks the malware case")
    import intake_fixtures as X
    if {r["fixture"] for r in mx["rows"]} != {f[0] for f in X.FIXTURES} | {"eicar_test_file"}: problems.append("intake matrix rows do not match the fixture list")
    tr = (EVID / "lifecycle_transcript.txt").read_text()
    for must in ("EICAR", "malware_detected", "retry:scan_unavailable", "\"state\": \"duplicate\"", "exit status: 0"):
        if must not in tr: problems.append(f"lifecycle transcript lacks {must!r}")
    status = (ROOT / "docs/STATUS.md").read_text()
    cited = set(re.findall(r"tests/test_(?:intake_\w+|upload_faults|scanner_clamav)\.py::(\w+)", status))
    if len(cited) < 10: problems.append(f"docs/STATUS.md cites {len(cited)} M3a test ids (expected at least 10)")
    for t in cited - names: problems.append(f"docs/STATUS.md cites a test that is not in the junit evidence: {t}")
    m3 = (ROOT / "docs/milestones/M3a.md").read_text()
    for h in ("## Five-line founder summary", "## Public-post fact sheet", "## Mocked versus live evidence", "## Known gaps", "## Verified"):
        if h not in m3: problems.append(f"docs/milestones/M3a.md lacks '{h}'")
    five = re.search(r"## Five-line founder summary\n+((?:.+\n?){1,8})", m3)
    if not five or len([l for l in five.group(1).splitlines() if l.strip().startswith(("1.", "2.", "3.", "4.", "5."))]) != 5: problems.append("founder summary is not exactly five numbered lines")
    if "ADR-008" not in (ROOT / "docs/DECISIONS.md").read_text(): problems.append("ADR-008 is missing from docs/DECISIONS.md")
    risks = (ROOT / "docs/RISK_REGISTER.md").read_text()
    for r in ("R32", "R33", "R34"):
        if f"| {r} |" not in risks: problems.append(f"docs/RISK_REGISTER.md lacks {r}")
    if "make verify-m3a" not in (ROOT / "README.md").read_text(): problems.append("README.md does not document make verify-m3a")
    for p in EVID.rglob("*"):
        if p.is_file() and re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-]{20,}|PASSWORD '[^']{8,}'|Bearer ey", p.read_text(errors="ignore")):
            problems.append(f"credential-like string in {p.relative_to(ROOT)}")
    return finish(problems)


def finish(problems):
    write("verify.json", dict(ok=not problems, problems=problems))
    print("verify-m3a:", "PASS" if not problems else "FAIL"); [print("  -", p) for p in problems]; return 1 if problems else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("cmd", choices=["lifecycle", "negative-check", "verify"]); a = ap.parse_args()
    sys.exit({"lifecycle": cmd_lifecycle, "negative-check": cmd_negative_check, "verify": cmd_verify}[a.cmd](a))
