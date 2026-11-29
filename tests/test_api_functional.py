"""API behaviour for authorised users: validation, search, CSV export, files, error hygiene. Part of: make test-isolation"""
import csv, datetime as dt, hashlib, io, uuid
import psycopg2
import pytest
import mda_support as M
from api.export import safe_cell, to_csv, clean_filename, clean_content_type, attachment_header
from mdb import seed, session as S
from mdb.store import LocalObjectStore
from test_isolation import TA, TB, A_CLIENT, A_JOB, A_OBJ, B_CLIENT
import intake_fixtures as X

REV = seed.user_id("alder", "reviewer")
H = lambda **kw: M.bearer(REV, **kw)


@pytest.fixture
def api(env): return env.client()


# ------------------------------------------------------------------------------------------------ clients and jobs
def test_client_lifecycle_and_validation(api):
    r = api.post(f"/v1/tenants/{TA}/clients", headers=H(), json={"name": "  New Client Ltd  ", "reference": "NC09", "contact_email": "c@example.test"})
    assert r.status_code == 201
    c = r.json(); assert c["name"] == "New Client Ltd" and set(c) == {"id", "name", "reference", "contact_email", "created_at", "updated_at"}
    assert api.get(f"/v1/tenants/{TA}/clients/{c['id']}", headers=H()).json() == c
    assert api.post(f"/v1/tenants/{TA}/clients", headers=H(), json={"name": "Dup", "reference": "nc09"}).status_code == 409, "references are unique per tenant, case-insensitively"
    # the same reference in the OTHER practice is fine: uniqueness is per tenant
    r = api.patch(f"/v1/tenants/{TA}/clients/{c['id']}", headers=H(), json={"name": "Renamed"})
    assert r.status_code == 200 and r.json()["name"] == "Renamed" and r.json()["updated_at"] >= c["updated_at"]
    assert api.patch(f"/v1/tenants/{TA}/clients/{c['id']}", headers=H(), json={}).status_code == 422
    assert api.patch(f"/v1/tenants/{TA}/clients/{c['id']}", headers=H(), json={"name": None}).status_code == 422
    assert api.patch(f"/v1/tenants/{TA}/clients/{uuid.uuid4()}", headers=H(), json={"name": "x"}).status_code == 404


@pytest.mark.parametrize("body", [
    {}, {"name": ""}, {"name": "   "}, {"name": "x" * 201}, {"name": "bad\x00name"}, {"name": "bad\nname"}, {"name": "rlo\u202etxt"}, {"name": "ok", "reference": "x" * 51},
    {"name": "ok", "contact_email": "not-an-email"}, {"name": "ok", "contact_email": "a b@example.test"}, {"name": "ok", "extra": 1}, {"name": 5}, {"name": ["a"]},
])
def test_invalid_client_payloads_are_rejected_without_echoing_input(api, body):
    r = api.post(f"/v1/tenants/{TA}/clients", headers=H(), json=body)
    assert r.status_code == 422 and r.json()["error"] == "invalid_request"
    assert "bad" not in r.text and "x" * 20 not in r.text, "submitted values must never be echoed back"


def test_job_lifecycle_and_validation(api):
    body = {"client_id": str(A_CLIENT), "title": "VAT return Q1", "period_start": "2025-04-06", "period_end": "2025-07-05"}
    r = api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json=body)
    assert r.status_code == 201 and r.json()["status"] == "draft"
    jid = r.json()["id"]
    assert api.patch(f"/v1/tenants/{TA}/jobs/{jid}", headers=H(), json={"status": "open"}).json()["status"] == "open"
    for bad in ({**body, "period_end": "2025-01-01"}, {**body, "status": "weird"}, {**body, "period_start": "not-a-date"}, {**body, "client_id": "nope"}, {**body, "title": ""}):
        assert api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json=bad).status_code == 422
    assert api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json={**body, "client_id": str(uuid.uuid4())}).status_code == 422, "unknown client"
    assert api.patch(f"/v1/tenants/{TA}/jobs/{jid}", headers=H(), json={"period_end": "2024-01-01"}).status_code == 422, "database CHECK also guards partial updates"
    assert api.patch(f"/v1/tenants/{TA}/jobs/{jid}", headers=H(), json={"client_id": str(A_CLIENT)}).status_code == 422, "client_id is not patchable"


def test_listing_pagination_and_filters(api):
    r = api.get(f"/v1/tenants/{TA}/clients?limit=2", headers=H()).json()["items"]
    r2 = api.get(f"/v1/tenants/{TA}/clients?limit=2&offset=2", headers=H()).json()["items"]
    assert len(r) == 2 and len(r2) == 1 and not ({c["id"] for c in r} & {c["id"] for c in r2})
    for bad in ("limit=0", "limit=201", "limit=-1", "offset=-1", "limit=abc", "offset=100001"):
        assert api.get(f"/v1/tenants/{TA}/clients?{bad}", headers=H()).status_code == 422, bad
    jobs = api.get(f"/v1/tenants/{TA}/jobs?client_id={A_CLIENT}", headers=H()).json()["items"]
    assert len(jobs) == 2 and all(j["client_id"] == str(A_CLIENT) for j in jobs)
    assert api.get(f"/v1/tenants/{TA}/jobs?client_id={B_CLIENT}", headers=H()).json()["items"] == [], "a filter by another practice's client yields nothing"


# ------------------------------------------------------------------------------------------------ search
def test_search_finds_within_the_tenant_and_treats_wildcards_literally(api):
    r = api.get(f"/v1/tenants/{TA}/search?q=fenwick", headers=H()).json()
    assert [c["reference"] for c in r["clients"]] == ["FB01"] and r["jobs"] == []
    assert len(api.get(f"/v1/tenants/{TA}/search?q=FB01", headers=H()).json()["clients"]) == 1, "searches references too, case-insensitively"
    assert len(api.get(f"/v1/tenants/{TA}/search?q=year end", headers=H()).json()["jobs"]) == 6
    assert api.get(f"/v1/tenants/{TA}/search?q=brindle", headers=H()).json() == {"clients": [], "jobs": []}, "nothing from the other practice, even by its own name"
    for wild in ("%", "_", "%%", "\\", "' OR '1'='1", "a%b", "\\%"):
        r = api.get(f"/v1/tenants/{TA}/search", params={"q": wild}, headers=H())
        assert r.status_code == 200 and r.json() == {"clients": [], "jobs": []}, f"{wild!r} must be matched literally, not as a pattern or SQL"
    assert api.get(f"/v1/tenants/{TA}/search?q=", headers=H()).status_code == 422
    assert api.get(f"/v1/tenants/{TA}/search?q={'x' * 101}", headers=H()).status_code == 422


# ------------------------------------------------------------------------------------------------ export
def test_csv_export_neutralises_formula_injection(api):
    evil = ["=HYPERLINK(\"http://evil.example\",\"x\")", "+1+1", "-2+3", "@SUM(A1)", "\t=cmd", "  =padded", "\r=cr"]
    for i, name in enumerate(evil):
        cid = api.post(f"/v1/tenants/{TA}/clients", headers=H(), json={"name": f"x{i}"}).json()["id"]
        assert api.patch(f"/v1/tenants/{TA}/clients/{cid}", headers=H(), json={"name": name.strip("\t\r") or "z"}).status_code in (200, 422)
        api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json={"client_id": cid, "title": name.strip("\t\r"), "period_start": "2025-01-01", "period_end": "2025-02-01"})
    r = api.get(f"/v1/tenants/{TA}/export/jobs.csv", headers=H())
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.text)))
    assert rows[0] == ["client_name", "client_reference", "job_title", "period_start", "period_end", "status"]
    assert len(rows) > 7
    for row in rows:
        for cell in row:
            assert cell[:1] not in ("=", "+", "-", "@", "\t", "\r"), f"formula trigger survived: {cell!r}"
    assert any(c.startswith("'=") or c.startswith("'+") or c.startswith("'-") or c.startswith("'@") for row in rows for c in row), "neutralised cells are visibly prefixed"


@pytest.mark.parametrize("v,out", [("=1+1", "'=1+1"), ("+1", "'+1"), ("-1", "'-1"), ("@x", "'@x"), ("\t=x", "'\t=x"), ("  =x", "'  =x"), ("plain", "plain"), (None, ""), (5, "5"), ("a=b", "a=b"), ("x\x00y", "xy")])
def test_safe_cell(v, out): assert safe_cell(v) == out


@pytest.mark.parametrize("v", [
    "\u00a0=1+1",                      # NBSP before a formula
    "\ufeff=1+1", "\ufeff+1", "\ufeff-1", "\ufeff@SUM(A1)",      # BOM / zero-width no-break space
    "\u200b=1", "\u200e@x", "\u202e=x",    # zero-width space, bidi marks
    " \u00a0 \ufeff =x",              # a mix
    "\uff1d1+1", "\uff0bcmd", "\uff20SUM(A1)",    # full-width = + @ (NFKC compatibility forms)
    "=cmd|' /C calc'!A0", "+cmd|' /C calc'!A0", "@cmd|' /C calc'!A0", "-2+3+cmd|' /C calc'!A0",     # DDE-style payloads
    "\u00a0=cmd|' /C calc'!A0", "\ufeff=cmd|' /C calc'!A0",
    "\x01=1", "\x1f+1",                 # control characters before the trigger
    "\n=1", "\r\n=1",
])
def test_safe_cell_neutralises_invisible_prefix_and_dde_payloads(v):
    out = safe_cell(v)
    assert out == "'" + v.replace("\x00", ""), repr(out)
    assert out[:1] == "'", "an apostrophe must be the first character so the spreadsheet shows text"


@pytest.mark.parametrize("v", ["\u00a0plain", "\ufeffplain", "a\u00a0=b", "x=1", "(=1)", "5 - 3", "email@example.com", "\u00e9=1", "", "   "])
def test_safe_cell_leaves_ordinary_text_alone(v): assert safe_cell(v) == v


def test_csv_export_of_hostile_cells_stays_neutral_after_a_csv_round_trip():
    hostile = ["\u00a0=1+1", "\ufeff@SUM(A1)", "=cmd|' /C calc'!A0", "\uff1d1", "ok"]
    rows = list(csv.reader(io.StringIO(to_csv(["h"], [[c] for c in hostile]).decode())))
    cells = [r[0] for r in rows[1:]]
    assert cells[:4] == ["'" + c for c in hostile[:4]] and cells[4] == "ok"


def test_export_over_the_row_cap_is_refused_not_truncated(api, monkeypatch):
    from api import export as E
    base = api.get(f"/v1/tenants/{TA}/export/jobs.csv", headers=H())
    n = len(list(csv.reader(io.StringIO(base.text)))) - 1
    assert n >= 2
    monkeypatch.setattr(E, "MAX_EXPORT_ROWS", n)
    assert api.get(f"/v1/tenants/{TA}/export/jobs.csv", headers=H()).status_code == 200, "exactly at the cap is allowed"
    monkeypatch.setattr(E, "MAX_EXPORT_ROWS", n - 1)
    r = api.get(f"/v1/tenants/{TA}/export/jobs.csv", headers=H())
    assert r.status_code == 413 and r.json() == {"error": "export_too_large"} and "text/csv" not in r.headers["content-type"]


def test_csv_quoting_survives_commas_quotes_and_newlines():
    data = to_csv(["a", "b"], [["x,y", 'he said "hi"'], ["line1\nline2", "=bad"]])
    back = list(csv.reader(io.StringIO(data.decode())))
    assert back[1] == ["x,y", 'he said "hi"'] and back[2] == ["line1\nline2", "'=bad"]


# ------------------------------------------------------------------------------------------------ files (M3a: uploads land in quarantine; only a released copy is ever served)
UP = f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads"


def released(api, env, upload_id):
    """Run the intake worker, then return the upload record (which names the released object once clean)."""
    env.drain()
    return api.get(f"/v1/tenants/{TA}/uploads/{upload_id}", headers=H()).json()


def test_upload_download_roundtrip_serves_safely(api, env):
    data = X.mini_pdf()
    r = api.post(UP + "?filename=receipt.pdf", headers={**H(), "Content-Type": "application/pdf"}, content=data)
    assert r.status_code == 202 and r.headers["location"] == f"/v1/tenants/{TA}/uploads/{r.json()['id']}"
    u = r.json()
    assert (u["state"], u["released_object_id"]) == ("quarantined", None) and u["message"].startswith("Received.")
    assert u["size_bytes"] == len(data) and u["sha256"] == hashlib.sha256(data).hexdigest() and u["filename"] == "receipt.pdf"
    assert not any(x["filename"] == "receipt.pdf" for x in api.get(f"/v1/tenants/{TA}/jobs/{A_JOB}/objects", headers=H()).json()["items"]), "nothing is downloadable while quarantined"
    q = env.quarantine_dir / str(TA) / u["id"]
    assert q.read_bytes() == data and oct(q.stat().st_mode & 0o777) == "0o600"
    u = released(api, env, u["id"])
    assert (u["state"], u["detected_type"], u["pages"]) == ("clean", "pdf", 1) and u["message"] == "Checked and accepted."
    o = u["released_object_id"]
    d = api.get(f"/v1/tenants/{TA}/objects/{o}", headers=H())
    assert d.status_code == 200 and d.content == data
    assert d.headers["content-type"] == "application/octet-stream", "stored files are never served with their own (attacker-chosen) type"
    assert d.headers["content-disposition"].startswith("attachment;") and d.headers["x-content-type-options"] == "nosniff"
    assert o in {x["id"] for x in api.get(f"/v1/tenants/{TA}/jobs/{A_JOB}/objects", headers=H()).json()["items"]}
    p = env.store_dir / str(TA) / o                     # the released copy lives under the tenant's own prefix in the object store, private permissions
    assert p.read_bytes() == data and oct(p.stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("given,stored", [("../../etc/passwd", "passwd"), ("..\\..\\windows\\system32\\cmd.exe", "cmd.exe"), ("a\x00b.txt", "ab.txt"), ("evil\u202egpj.exe", "evilgpj.exe"), ("  spaced.txt  ", "spaced.txt"), ("r\u00e9sum\u00e9.pdf", "r\u00e9sum\u00e9.pdf")])
def test_filenames_are_reduced_to_a_safe_basename(api, env, given, stored):
    r = api.post(UP, params={"filename": given}, headers=H(), content=X.mini_pdf())
    assert r.status_code == 202 and r.json()["filename"] == stored
    o = released(api, env, r.json()["id"])["released_object_id"]
    d = api.get(f"/v1/tenants/{TA}/objects/{o}", headers=H())
    assert "\n" not in d.headers["content-disposition"] and ".." not in d.headers["content-disposition"].split("filename=")[1].split(";")[0]


@pytest.mark.parametrize("given", ["", "..", ".", "/", "\x00\x01", "\u202e"])
def test_unusable_filenames_are_rejected(api, given):
    assert api.post(UP, params={"filename": given}, headers=H(), content=b"x").status_code == 422


def test_upload_limits_and_job_checks(api, env):
    small = env.client(max_upload_bytes=100)
    assert small.post(UP + "?filename=a.bin", headers=H(), content=b"x" * 101).status_code == 413
    assert small.post(UP + "?filename=a.bin", headers=H(), content=b"x" * 100).status_code == 202, "the API only receives: it never parses the file"
    assert api.post(UP + "?filename=a.bin", headers=H(), content=b"").status_code == 422
    assert api.post(f"/v1/tenants/{TA}/jobs/{uuid.uuid4()}/uploads?filename=a.bin", headers=H(), content=b"x").status_code == 404
    assert api.post(UP, headers=H(), content=b"x").status_code == 422, "filename is required"
    before = sorted(p.name for p in (env.quarantine_dir / str(TA)).iterdir())
    assert api.post(f"/v1/tenants/{TA}/jobs/{uuid.uuid4()}/uploads?filename=a.bin", headers=H(), content=b"y").status_code == 404
    assert sorted(p.name for p in (env.quarantine_dir / str(TA)).iterdir()) == before, "a refused upload leaves no file behind"


def test_client_declared_content_type_is_only_metadata(api, env):
    for i, (given, kept) in enumerate((("text/html; charset=utf-8", "text/html"), ("TEXT/PLAIN", "text/plain"), ("garbage", "application/octet-stream"), ("", "application/octet-stream"), ("a/b\r\nX-Evil: 1", "application/octet-stream"))):
        r = api.post(UP + "?filename=t.bin", headers={**H(), "Content-Type": given.replace("\r\n", " ") if "\r" in given else given}, content=f"a,b\n{i},<script>1</script>\n".encode())
        assert r.status_code == 202 and r.json()["declared_content_type"] == kept
        u = released(api, env, r.json()["id"])
        assert u["detected_type"] == "csv", "the type is decided from the content, not from what the client declared"
        d = api.get(f"/v1/tenants/{TA}/objects/{u['released_object_id']}", headers=H())
        assert d.headers["content-type"] == "application/octet-stream"


def test_download_detects_missing_and_tampered_bytes(api, env):
    p = env.store_dir / str(TA) / str(A_OBJ)
    original = p.read_bytes()
    p.write_bytes(original + b"tampered")
    r = api.get(f"/v1/tenants/{TA}/objects/{A_OBJ}", headers=H())
    assert r.status_code == 500 and r.json() == {"error": "object_corrupt"} and b"tampered" not in r.content
    p.unlink()
    r = api.get(f"/v1/tenants/{TA}/objects/{A_OBJ}", headers=H())
    assert r.status_code == 500 and r.json() == {"error": "object_missing"}


def _raw_post(app, path, token, chunks, chunk_size=1024 * 1024, headers=()):
    """Call the ASGI app directly and count how much of the request body it pulls. An HTTP test client sends the whole body up front, which hides this."""
    import asyncio
    state = {"pulled": 0}; sent = []
    async def go():
        queue = list(range(chunks))
        async def receive():
            if queue:
                queue.pop(); state["pulled"] += 1
                return {"type": "http.request", "body": b"x" * chunk_size, "more_body": bool(queue)}
            await asyncio.sleep(3600)
        async def send(msg): sent.append(msg)
        hdrs = [(b"host", b"testserver"), (b"authorization", b"Bearer " + token.encode()), (b"content-type", b"application/octet-stream"), *headers]
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http", "path": path, "raw_path": path.encode(),
                 "query_string": b"filename=a.bin", "headers": hdrs, "client": ("127.0.0.1", 1), "server": ("testserver", 80)}
        await asyncio.wait_for(app(scope, receive, send), 30)
    asyncio.run(go())
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, state["pulled"]


def test_upload_is_authorised_before_a_single_byte_of_the_body_is_read(env):
    """A caller who is not allowed to upload must not be able to make the server buffer up to 20 MB first."""
    app = env.app(); big = 20                                                  # 20 chunks of 1 MiB = the whole upload limit
    tok = lambda who, practice="alder", **kw: M.KEYS.mint(seed.user_id(practice, who), **kw)
    path = f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads"
    b_job = seed.job_id("brindle", "FB01", 1)
    # positive control: the same request by a reviewer of the tenant is accepted and its body IS consumed
    status, pulled = _raw_post(app, path, tok("reviewer"), 3)
    assert (status, pulled) == (202, 3), (status, pulled)
    refused = [("reviewer of another tenant, that tenant's path", f"/v1/tenants/{TB}/jobs/{b_job}/uploads", tok("reviewer")),
               ("reviewer, own tenant path, other tenant's job", f"/v1/tenants/{TA}/jobs/{b_job}/uploads", tok("reviewer")),
               ("read-only member", path, tok("readonly")), ("revoked member", path, tok("revoked")),
               ("job that does not exist", f"/v1/tenants/{TA}/jobs/{uuid.uuid4()}/uploads", tok("reviewer")),
               ("admin without MFA", path, tok("admin", mfa=False)), ("unknown user", path, M.KEYS.mint(uuid.uuid4())), ("no usable token", path, "garbage")]
    for label, p_, token in refused:
        status, pulled = _raw_post(app, p_, token, big)
        assert status in (401, 403, 404), (label, status)
        assert pulled == 0, f"{label}: the server read {pulled} MiB of the body before refusing"
    # a declared oversize body from an authorised caller is refused without reading it too
    status, pulled = _raw_post(app, path, tok("reviewer"), big, headers=[(b"content-length", str(50 * 1024 * 1024).encode())])
    assert (status, pulled) == (413, 0), (status, pulled)


def test_uploads_are_disabled_on_a_production_deployment(cluster, workdir):
    p = M.build_database(cluster, "produpl", workdir / "produpl", environment="production", do_seed=False)
    tid, cid, jid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    svc = p.conn("mda_service")
    try:
        with S.transaction(svc, "mda_service", S.Identity(S.SYSTEM_PRINCIPAL, tid), switch_role=False) as cur:
            cur.execute("INSERT INTO mda.tenants (id, name, slug, is_synthetic) VALUES (%s, 'Real Practice', 'real-prac', false)", (str(tid),))
            cur.execute("INSERT INTO mda.users (id, kind, email, display_name) VALUES (%s, 'staff', 'r@real.example.test', 'R')", (str(REV),))
            cur.execute("INSERT INTO mda.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'reviewer')", (str(tid), str(REV)))
            cur.execute("INSERT INTO mda.clients (id, tenant_id, name) VALUES (%s, %s, 'c')", (str(cid), str(tid)))
            cur.execute("INSERT INTO mda.jobs (id, tenant_id, client_id, title, period_start, period_end) VALUES (%s, %s, %s, 'j', '2025-01-01', '2025-02-01')", (str(jid), str(tid), str(cid)))
    finally: svc.close()
    api = p.client()
    r = api.post(f"/v1/tenants/{tid}/jobs/{jid}/uploads?filename=a.txt", headers=H(), content=b"x")
    assert r.status_code == 403 and r.json() == {"error": "uploads_disabled"}
    # the same rule holds in the database itself, with the API out of the picture: staff cannot record an upload, the service cannot release a file
    uid, oid = uuid.uuid4(), uuid.uuid4()
    attempts = (("mda_authenticated", False, REV, "INSERT INTO mda.uploads (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key) "
                 "VALUES (%s, %s, %s, 'a.txt', 'text/plain', 1, %s, %s)", (str(uid), str(tid), str(jid), "0" * 64, f"{tid}/{uid}")),
                ("mda_service", True, S.SYSTEM_PRINCIPAL, "INSERT INTO mda.storage_objects (id, tenant_id, job_id, object_key, filename, content_type, size_bytes, sha256) "
                 "VALUES (%s, %s, %s, %s, 'a.txt', 'text/plain', 1, %s)", (str(oid), str(tid), str(jid), f"{tid}/{oid}", "0" * 64)))
    for role, as_service, actor, ins, args in attempts:
        conn = p.conn("mda_service" if as_service else "mda_authenticator")
        try:
            with pytest.raises(psycopg2.Error) as ei:
                with S.transaction(conn, role, S.Identity(actor, tid, True, dt.datetime.now(dt.timezone.utc)), switch_role=not as_service) as cur:
                    cur.execute(ins, args)
            assert ei.value.pgcode == "42501" and "uploads are disabled" in str(ei.value), (role, ei.value)
        finally: conn.close()
    c = p.admin()
    try:
        c.autocommit = True; cur = c.cursor()
        for t in ("storage_objects", "uploads", "intake_jobs"): cur.execute(f"SELECT count(*) FROM mda.{t}"); assert cur.fetchone()[0] == 0, t
    finally: c.close()
    assert api.get(f"/v1/tenants/{tid}/clients", headers=H()).status_code == 200


# ------------------------------------------------------------------------------------------------ error hygiene
def test_unknown_routes_and_methods_and_malformed_ids(api):
    assert api.get("/nope").status_code == 404
    assert api.delete(f"/v1/tenants/{TA}/clients/{A_CLIENT}", headers=H()).status_code == 405, "there is no delete"
    assert api.get("/v1/tenants/not-a-uuid/clients", headers=H()).status_code == 422
    assert api.get(f"/v1/tenants/{TA}/clients/not-a-uuid", headers=H()).status_code == 422
    for path in ("/docs", "/redoc", "/openapi.json"): assert api.get(path).status_code == 404, "no interactive docs or schema endpoint is exposed"


def test_every_response_carries_security_headers_and_a_request_id(api):
    for r in (api.get("/healthz"), api.get("/v1/me"), api.get("/nope"), api.get(f"/v1/tenants/{TA}/clients", headers=H())):
        h = r.headers
        assert h["x-content-type-options"] == "nosniff" and h["cache-control"] == "no-store" and h["x-frame-options"] == "DENY" and "default-src 'none'" in h["content-security-policy"]
        assert len(h["x-request-id"]) == 32
        assert "access-control-allow-origin" not in h, "no CORS: the API is not callable from other origins' pages"


def test_internal_errors_never_leak_details(env, monkeypatch):
    api = env.client()
    def boom(*a, **k): raise RuntimeError("SECRET-INTERNAL-DETAIL password=hunter2 SELECT * FROM mda.users")
    monkeypatch.setattr("api.app.rows", boom)
    r = api.get(f"/v1/tenants/{TA}/clients", headers=H())
    assert r.status_code == 500 and set(r.json()) == {"error", "request_id"} and r.json()["error"] == "internal"
    assert "SECRET" not in r.text and "hunter2" not in r.text and "SELECT" not in r.text


def test_dead_pooled_connections_are_replaced_transparently(cluster, env):
    api = env.client()
    assert api.get("/readyz").status_code == 200
    # kill every pooled connection from the server side: the next request must transparently reconnect
    c = cluster.connect(); c.autocommit = True
    with c.cursor() as cur: cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND usename = 'mda_authenticator'", (env.dbname,))
    c.close()
    assert api.get(f"/v1/tenants/{TA}/clients", headers=H()).status_code == 200, "dead pooled connections are replaced"
