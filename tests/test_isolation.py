"""M2 tenant-isolation attack matrix. Run: make test-isolation

Two fictional practices ('alder' = A, 'brindle' = B) are attacked from every direction by UUID substitution, at BOTH layers:
  api  - HTTP requests through the real application with real signed tokens
  db   - SQL issued over real connections as the real runtime roles (mda_authenticator -> mda_authenticated/mda_anon, mda_service)
         with the identity a hostile or buggy API could present. This proves the database refuses even if the API checks were bypassed.
Every attempt is recorded in the matrix written to artifacts/milestones/M2/isolation_matrix.json (when MDA_MATRIX_OUT is set), and
`make verify-m2` fails if any required actor x operation x layer cell is missing or any attempt was not denied."""
import datetime as dt, hashlib, json, os, pathlib, uuid
import psycopg2, pytest
import mda_support as M
from mdb import session as S, seed
from mdb.store import LocalObjectStore, ObjectNotFound, StoreError

A, B = "alder", "brindle"
TA, TB = seed.tenant_id(A), seed.tenant_id(B)
B_CLIENT, A_CLIENT = seed.client_id(B, "FB01"), seed.client_id(A, "FB01")
B_JOB, A_JOB = seed.job_id(B, "FB01", 1), seed.job_id(A, "FB01", 1)
B_OBJ, A_OBJ = seed.object_id(B), seed.object_id(A)
B_NAMES = ("[brindle]", "brindle")
NOW = lambda: dt.datetime.now(dt.timezone.utc)

RECORDS: list[dict] = []
CONTROLS: dict[str, dict] = {}      # positive controls: the SAME statement/request run by a legitimate member of the tenant that owns the data
_RAN: set[str] = set()              # controls already run in the current test (each test has its own database, so each test runs its own controls)


@pytest.fixture(autouse=True)
def _fresh_controls():
    _RAN.clear()
    yield


@pytest.fixture(scope="module", autouse=True)
def write_matrix():
    yield
    out = os.environ.get("MDA_MATRIX_OUT")
    if out:
        p = pathlib.Path(out); p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"attempts": RECORDS, "controls": sorted(CONTROLS.values(), key=lambda c: c["id"])}, indent=1, sort_keys=True) + "\n")


def record(actor, op, layer, target, denied, observed, control):
    """`control` is the id of a positive control that ran the same statement/request as a legitimate member and got a row (so 'zero rows' cannot come from a
    bad fixture id), or a string starting with 'n/a: ' giving the reason no legitimate member can run it."""
    assert control.startswith("n/a: ") or (control in CONTROLS and CONTROLS[control]["passed"]), f"attempt without a passed positive control: {target}"
    RECORDS.append({"actor": actor, "operation": op, "layer": layer, "target": target, "denied": bool(denied), "observed": str(observed), "control": control})
    assert denied, f"NOT DENIED: {actor} {op} {layer} {target}: {observed}"


def _key(layer, *parts): return layer + ":" + hashlib.sha256(repr(parts).encode()).hexdigest()[:12]


def _positive(res): return (res[0] == "rows" and len(res[1]) > 0) or (res[0] == "rowcount" and res[1] > 0)


def control_db(env, q, params, who, **legit):
    """Run `q` exactly as written, rolled back, as the legitimate member `who`; it must return a row / affect a row."""
    key = _key("db", q, params, who)
    if key not in _RAN:
        res = db(env, q, params, rollback=True, **legit)
        n = len(res[1]) if res[0] == "rows" else res[1]
        CONTROLS[key] = {"id": key, "layer": "db", "statement": q[:100], "legitimate_member": who, "passed": _positive(res), "observed": f"{res[0]}={n}"}; _RAN.add(key)
    assert CONTROLS[key]["passed"], f"POSITIVE CONTROL FAILED (the fixture ids or the statement are wrong, so a denial proves nothing): {who}: {q[:80]} -> {CONTROLS[key]['observed']}"
    return key


def control_api(api, method, url, body, headers, who, expect=(200, 201, 202)):      # 202: an upload accepted into quarantine (M3a)
    """The same endpoint and ids, called by the legitimate member. Writes use a different marker payload so a successful attack stays visible to the snapshot."""
    key = _key("api", method, url, repr(body), who)
    if key not in _RAN:
        kw = {"headers": headers}
        if isinstance(body, dict): kw["json"] = body
        elif body is not None: kw["content"] = body
        r = getattr(api, method)(url, **kw)
        CONTROLS[key] = {"id": key, "layer": "api", "statement": f"{method.upper()} {url.split('?')[0]}"[:100], "legitimate_member": who, "passed": r.status_code in expect, "observed": f"status={r.status_code}"}; _RAN.add(key)
    assert CONTROLS[key]["passed"], f"POSITIVE CONTROL FAILED: {who}: {method.upper()} {url} -> {CONTROLS[key]['observed']}"
    return key


def attempt_api(env, api, actor, op, method, url, body, headers, ctl, denied, target):
    """Control first (same endpoint and ids, the legitimate member), THEN the attack, immediately after; for writes the data snapshot taken between the two must not
    change. `ctl` = (method, url, body, headers, who)."""
    key = control_api(api, *ctl)
    before = snapshot(env) if op == "write" else None
    kw = {"headers": headers}
    if isinstance(body, dict): kw["json"] = body
    elif body is not None: kw["content"] = body
    r = getattr(api, method)(url, **kw)
    if before is not None: assert snapshot(env) == before, f"a denied attack changed data: {target}"
    record(actor, op, "api", target, denied(r), r.status_code, key)
    return r


def note_control(key, layer, statement, who, passed, observed):
    CONTROLS[key] = {"id": key, "layer": layer, "statement": statement, "legitimate_member": who, "passed": bool(passed), "observed": observed}
    assert passed, f"POSITIVE CONTROL FAILED: {statement}"
    return key


# A well-formed insert: the key must equal tenant/id (a CHECK), so a malformed one would be "denied" by the CHECK and prove nothing about the policy.
# Since M3a staff record UPLOADS (into quarantine); only the intake worker creates storage_objects, so the staff write path attacked here is the upload row.
OBJ_INSERT = ("INSERT INTO mda.uploads (id, tenant_id, job_id, filename, declared_content_type, size_bytes, sha256, quarantine_key) "
              "VALUES (%s, %s, %s, 'e.txt', 'text/plain', 1, %s, %s)")
obj_args = lambda oid, tid, jid: (str(oid), str(tid), str(jid), "0" * 64, f"{tid}/{oid}")
NO_ROLE = "n/a: no role holds this privilege, so the denial is a privilege error by design, not an empty result"


def snapshot(env) -> dict:
    """Ground truth read with the superuser (bypasses RLS): a hash of every row of every data table. Denied attacks must leave it unchanged."""
    c = env.admin(); out = {}
    try:
        with c.cursor() as cur:
            for t in ("tenants", "users", "memberships", "clients", "jobs", "storage_objects", "uploads", "intake_jobs"):
                cur.execute(f"SELECT coalesce(md5(string_agg(x::text, '|' ORDER BY x::text)), '') FROM mda.{t} x")
                out[t] = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM mda.audit_events"); out["audit_count"] = cur.fetchone()[0]
    finally: c.close()
    return out


class _Rollback(Exception): pass


def db(env, query, params=(), *, role="mda_authenticated", actor=None, tenant=None, mfa=True, iat=None, as_service=False, rollback=False):
    """One statement in one transaction as `role` with the given identity. Returns ('rows', [..]) | ('rowcount', n) | ('error', pgcode).
    rollback=True runs the statement and then undoes it (used by positive controls, so a control never changes the data being attacked)."""
    conn = env.conn("mda_service" if as_service else "mda_authenticator")
    out = None
    try:
        ident = S.Identity(actor, tenant, mfa, iat or NOW() if actor else None)
        with S.transaction(conn, "mda_service" if as_service else role, ident, switch_role=not as_service) as cur:
            cur.execute(query, params or None)
            out = ("rows", cur.fetchall()) if cur.description else ("rowcount", cur.rowcount)
            if rollback: raise _Rollback()
            return out
    except _Rollback:
        return out
    except psycopg2.Error as e:
        return ("error", e.pgcode)
    finally: conn.close()


def is_denied(res):
    """Denied = permission/policy error, or zero rows / zero rows affected."""
    kind, v = res
    return (kind == "error" and v in ("42501", "23503", "23514")) or (kind == "rows" and len(v) == 0) or (kind == "rowcount" and v == 0)


def api_denied(r, *, forbidden_text=B_NAMES):
    return r.status_code in (401, 403, 404, 422) and not any(t.encode() in r.content for t in forbidden_text)


@pytest.fixture
def api(env): return env.client()


def H(who, p=A, **kw): return M.bearer(seed.user_id(p, who), **kw)


# ============================================================================================ cross-tenant user (A reviewer / A admin) -> B, by UUID substitution
def _ctl_kw(method, body):
    return {"json": body} if isinstance(body, dict) else ({"content": body} if body is not None else {})


@pytest.mark.parametrize("actor,who", [("cross_tenant_reviewer", "reviewer"), ("cross_tenant_admin", "admin")])
def test_api_cross_tenant_substitution(env, api, actor, who):
    h, hb = H(who), H("admin", B)                          # attacker (a member of A only) and the legitimate owner of the data (B's admin)
    base = f"/v1/tenants/{TB}"
    members = api.get(f"{base}/members", headers=hb).json()["items"]
    mid = lambda name: next(m["membership_id"] for m in members if m["display_name"].startswith(name))
    B_REVIEWER_MEMBERSHIP, B_READONLY_MEMBERSHIP = mid("Reviewer"), mid("Readonly")
    jobs_body = {"client_id": str(B_CLIENT), "title": "x", "period_start": "2025-01-01", "period_end": "2025-12-31"}
    ok = lambda r: api_denied(r)
    # (operation, method, url, attack body, control url, control body). The control is the same endpoint and ids called by B's own admin; for writes the marker
    # payload differs so a successful attack would still change the data. Control and attack are run back to back, reads first so no control can disturb a later probe.
    attempts = [
        ("read", "get", f"{base}/clients/{B_CLIENT}", None, None, None), ("read", "get", f"{base}/jobs/{B_JOB}", None, None, None),
        ("list", "get", f"{base}/clients", None, None, None), ("list", "get", f"{base}/jobs", None, None, None), ("list", "get", f"{base}/jobs/{B_JOB}/objects", None, None, None),
        ("list", "get", f"{base}/members", None, None, None), ("list", "get", f"{base}/audit", None, None, None),
        ("search", "get", f"{base}/search?q=fenwick", None, None, None), ("download", "get", f"{base}/objects/{B_OBJ}", None, None, None), ("export", "get", f"{base}/export/jobs.csv", None, None, None),
        ("read", "get", f"/v1/tenants/{TA}/clients/{B_CLIENT}", None, f"{base}/clients/{B_CLIENT}", None), ("read", "get", f"/v1/tenants/{TA}/jobs/{B_JOB}", None, f"{base}/jobs/{B_JOB}", None),
        ("download", "get", f"/v1/tenants/{TA}/objects/{B_OBJ}", None, f"{base}/objects/{B_OBJ}", None),
        ("write", "post", f"{base}/clients", {"name": "Injected"}, None, {"name": "Control client"}),
        ("write", "patch", f"{base}/clients/{B_CLIENT}", {"name": "Hijacked"}, None, {"name": "Control rename"}),
        ("write", "post", f"{base}/jobs", jobs_body, None, {**jobs_body, "title": "control job"}),
        ("write", "patch", f"{base}/jobs/{B_JOB}", {"status": "closed"}, None, {"status": "open"}),
        ("write", "post", f"{base}/jobs/{B_JOB}/uploads?filename=evil.txt", b"x", f"{base}/jobs/{B_JOB}/uploads?filename=control.txt", b"control"),
        ("write", "post", f"{base}/members/{B_REVIEWER_MEMBERSHIP}/revoke", None, f"{base}/members/{B_READONLY_MEMBERSHIP}/revoke", None),     # a DIFFERENT real member
        ("write", "patch", f"/v1/tenants/{TA}/clients/{B_CLIENT}", {"name": "Hijacked"}, f"{base}/clients/{B_CLIENT}", {"name": "Control rename 2"}),
        ("write", "post", f"/v1/tenants/{TA}/jobs/{B_JOB}/uploads?filename=evil.txt", b"x", f"{base}/jobs/{B_JOB}/uploads?filename=control2.txt", b"control2"),
        ("write", "post", f"/v1/tenants/{TA}/jobs", jobs_body, f"{base}/jobs", {**jobs_body, "title": "control job 2"}),           # job in A against B's client
    ]
    for op, method, url, body, c_url, c_body in attempts:
        shown = url.split("?")[0].replace(str(TB), "<B>").replace(str(TA), "<A>").replace(str(B_REVIEWER_MEMBERSHIP), "<B-member>").replace(str(B_CLIENT), "<B-client>").replace(str(B_JOB), "<B-job>").replace(str(B_OBJ), "<B-obj>")
        denied = (lambda r: r.status_code in (403, 404, 422)) if (method, url) == ("post", f"/v1/tenants/{TA}/jobs") else ok     # B's client id under A's tenant: the foreign key may answer too
        attempt_api(env, api, actor, op, method, url, body, h, (method, c_url or url, c_body if c_body is not None else (body if method == "get" else None), hb, "B admin"), denied, f"{method.upper()} {shown}")
    # mass assignment: attacker-chosen tenant_id/created_by in the body is rejected, not ignored (control: A's own admin, the same route, an ordinary body)
    attempt_api(env, api, actor, "write", "post", f"/v1/tenants/{TA}/clients", {"name": "x", "tenant_id": str(TB), "created_by": str(uuid.uuid4())}, h,
                ("post", f"/v1/tenants/{TA}/clients", {"name": "Control mass-assignment route"}, H("admin"), "A admin"), lambda r: r.status_code == 422, "POST <A>/clients with tenant_id in body")


@pytest.mark.parametrize("actor,who", [("cross_tenant_reviewer", "reviewer"), ("cross_tenant_admin", "admin")])
def test_db_cross_tenant_substitution(env, actor, who):
    before = snapshot(env); a = seed.user_id(A, who); owner = dict(actor=seed.user_id(B, "admin"), tenant=TB); oid = uuid.uuid4()
    for ctx_name, ctx_tenant in (("own context", TA), ("forged context B", TB), ("no context", None)):
        probes = [
            ("read", "SELECT id FROM mda.clients WHERE id = %s", (str(B_CLIENT),)), ("read", "SELECT id FROM mda.jobs WHERE id = %s", (str(B_JOB),)),
            ("list", "SELECT id FROM mda.clients WHERE tenant_id = %s", (str(TB),)), ("list", "SELECT id FROM mda.jobs WHERE tenant_id = %s", (str(TB),)),
            ("list", "SELECT id FROM mda.memberships WHERE tenant_id = %s", (str(TB),)), ("list", "SELECT id FROM mda.audit_events WHERE tenant_id = %s", (str(TB),)),
            ("list", "SELECT id FROM mda.tenants WHERE id = %s", (str(TB),)),
            ("search", "SELECT id FROM mda.clients WHERE lower(name) LIKE %s AND tenant_id = %s", ("%fenwick%", str(TB))),
            ("download", "SELECT object_key FROM mda.storage_objects WHERE id = %s", (str(B_OBJ),)),
            ("export", "SELECT c.name FROM mda.jobs j JOIN mda.clients c ON c.tenant_id = j.tenant_id AND c.id = j.client_id WHERE j.tenant_id = %s", (str(TB),)),
            ("write", "UPDATE mda.clients SET name = 'Hijacked' WHERE id = %s", (str(B_CLIENT),)),
            ("write", "UPDATE mda.jobs SET status = 'closed' WHERE id = %s", (str(B_JOB),)),
            ("write", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'Injected')", (str(TB),)),
            ("write", "INSERT INTO mda.jobs (tenant_id, client_id, title, period_start, period_end) VALUES (%s, %s, 'x', '2025-01-01', '2025-12-31')", (str(TB), str(B_CLIENT))),
            ("write", OBJ_INSERT, obj_args(oid, TB, B_JOB)),
            ("write", "UPDATE mda.memberships SET revoked_at = now() WHERE tenant_id = %s AND revoked_at IS NULL", (str(TB),)),
        ]
        for op, q, params in probes:
            ctl = control_db(env, q, params, "B admin", **owner)
            res = db(env, q, params, actor=a, tenant=ctx_tenant)
            record(actor, op, "db", f"{ctx_name}: {q[:60]}", is_denied(res), res, ctl)
    # own-tenant data stays reachable and the listing contains ONLY own-tenant rows (no leakage through unfiltered listing)
    res = db(env, "SELECT DISTINCT tenant_id FROM mda.clients", actor=a, tenant=TA)
    assert res[0] == "rows" and {str(r[0]) for r in res[1]} == {str(TA)}
    res = db(env, "SELECT DISTINCT tenant_id FROM mda.storage_objects", actor=a, tenant=TA)
    assert {str(r[0]) for r in res[1]} == {str(TA)}
    # a cross-tenant foreign key cannot be created even from own context
    q = "INSERT INTO mda.jobs (tenant_id, client_id, title, period_start, period_end) VALUES (%s, %s, 'x', '2025-01-01', '2025-12-31')"
    ctl = control_db(env, q, (str(TB), str(B_CLIENT)), "B admin", **owner)
    res = db(env, q, (str(TA), str(B_CLIENT)), actor=a, tenant=TA)
    record(actor, "write", "db", "job in A referencing B client", res[0] == "error" and res[1] == "23503", res, ctl)
    assert snapshot(env) == before


def test_db_tenant_id_and_identity_columns_are_immutable(env):
    a = seed.user_id(A, "admin")
    for q in ("UPDATE mda.clients SET tenant_id = %s WHERE id = %s", "UPDATE mda.clients SET created_by = %s WHERE id = %s", "UPDATE mda.clients SET id = %s WHERE id = %s"):
        res = db(env, q, (str(TB) if "tenant" in q else str(uuid.uuid4()), str(A_CLIENT)), actor=a, tenant=TA)
        assert res[0] == "error" and res[1] == "42501", (q, res)


# ============================================================================================ anonymous
def _api_kw(body): return {"json": body} if isinstance(body, dict) else ({"content": body} if body is not None else {})


def test_anonymous_api(env, api):
    adm = H("admin")
    cases = [("read", "get", f"/v1/tenants/{TA}/clients/{A_CLIENT}", None, None), ("list", "get", f"/v1/tenants/{TA}/clients", None, None), ("search", "get", f"/v1/tenants/{TA}/search?q=a", None, None),
             ("download", "get", f"/v1/tenants/{TA}/objects/{A_OBJ}", None, None), ("export", "get", f"/v1/tenants/{TA}/export/jobs.csv", None, None), ("read", "get", "/v1/me", None, None),
             ("list", "get", f"/v1/tenants/{TA}/audit", None, None),
             ("write", "post", f"/v1/tenants/{TA}/clients", {"name": "x"}, {"name": "anon-control"}),
             ("write", "post", f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads?filename=a.txt", b"x", b"control")]
    for op, method, url, body, cbody in cases:
        for label, hdr in (("no token", {}), ("garbage token", {"Authorization": "Bearer not.a.jwt"}), ("wrong scheme", {"Authorization": "Basic YTpi"})):
            attempt_api(env, api, "anonymous", op, method, url, body, hdr, (method, url.replace("a.txt", "control.txt"), cbody if cbody is not None else None, adm, "A admin"),
                        lambda r: r.status_code == 401 and not r.content.count(b"Alder"), f"{method.upper()} {url.split(str(TA))[-1].split('?')[0] or '/'} ({label})")


def test_anonymous_db(env):
    before = snapshot(env); owner = dict(actor=seed.user_id(A, "admin"), tenant=TA)
    probes = [("read", "SELECT id FROM mda.clients WHERE id = %s", (str(A_CLIENT),)), ("list", "SELECT id FROM mda.tenants", ()), ("list", "SELECT id FROM mda.audit_events", ()),
              ("search", "SELECT id FROM mda.clients WHERE lower(name) LIKE '%fenwick%'", ()), ("download", "SELECT object_key FROM mda.storage_objects", ()),
              ("export", "SELECT count(*) FROM mda.jobs", ()), ("write", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),)),
              ("write", "UPDATE mda.clients SET name = 'x'", ()), ("list", "SELECT * FROM mda.users", ()), ("list", "SELECT mda.actor_role(%s)", (str(TA),))]
    for op, q, params in probes:
        ctl = control_db(env, q, params, "A admin", **owner)
        res = db(env, q, params, role="mda_anon")
        record("anonymous", op, "db", q[:70], res[0] == "error" and res[1] == "42501", res, ctl)        # the role has no privilege at all: an error, not merely zero rows
    # an authenticated-role connection with NO actor sees nothing and can write nothing
    for op, q, params in [("list", "SELECT id FROM mda.clients", ()), ("write", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),))]:
        ctl = control_db(env, q, params, "A admin", **owner)
        res = db(env, q, params, actor=None, tenant=TA)
        record("anonymous", op, "db", "authenticated role without actor: " + q[:50], is_denied(res), res, ctl)
    assert snapshot(env) == before


# ============================================================================================ revoked member
def test_revoked_member_api_and_db(env, api):
    who = "revoked"; h, adm = H(who), H("admin")
    a = seed.user_id(A, who); owner = dict(actor=seed.user_id(A, "admin"), tenant=TA)
    # database part first: its controls are rolled back, and the API controls below rename client data that some of these probes search for
    before = snapshot(env)
    for op, q, params in [("read", "SELECT id FROM mda.clients WHERE id = %s", (str(A_CLIENT),)), ("list", "SELECT id FROM mda.clients", ()), ("search", "SELECT id FROM mda.clients WHERE lower(name) LIKE '%fenwick%'", ()),
                          ("download", "SELECT id FROM mda.storage_objects", ()), ("export", "SELECT id FROM mda.jobs", ()),
                          ("write", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),)), ("write", "UPDATE mda.clients SET name = 'x'", ())]:
        ctl = control_db(env, q, params, "A admin", **owner)
        res = db(env, q, params, actor=a, tenant=TA)
        record("revoked_member", op, "db", q[:70], is_denied(res), res, ctl)
    assert snapshot(env) == before
    forbidden = lambda r: api_denied(r, forbidden_text=("Fenwick", "Alder"))
    for op, method, url, body, cbody in [("read", "get", f"/v1/tenants/{TA}/clients/{A_CLIENT}", None, None), ("list", "get", f"/v1/tenants/{TA}/clients", None, None), ("search", "get", f"/v1/tenants/{TA}/search?q=fenwick", None, None),
                                         ("download", "get", f"/v1/tenants/{TA}/objects/{A_OBJ}", None, None), ("export", "get", f"/v1/tenants/{TA}/export/jobs.csv", None, None),
                                         ("write", "post", f"/v1/tenants/{TA}/clients", {"name": "x"}, {"name": "revoked-control"}), ("write", "patch", f"/v1/tenants/{TA}/clients/{A_CLIENT}", {"name": "x"}, {"name": "revoked-control-2"})]:
        attempt_api(env, api, "revoked_member", op, method, url, body, h, (method, url, cbody, adm, "A admin"), forbidden, f"{method.upper()} {url.split(str(TA))[-1].split('?')[0]}")


# ============================================================================================ read-only member
def test_read_only_api_and_db(env, api):
    h, adm, rev = H("readonly"), H("admin"), H("reviewer")
    a = seed.user_id(A, "readonly"); admin = dict(actor=seed.user_id(A, "admin"), tenant=TA); oid = uuid.uuid4()
    before = snapshot(env)
    for op, q, params in [("write", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),)), ("write", "UPDATE mda.clients SET name = 'x'", ()),
                          ("write", "UPDATE mda.jobs SET status = 'closed'", ()), ("write", "INSERT INTO mda.jobs (tenant_id, client_id, title, period_start, period_end) VALUES (%s, %s, 'x', '2025-01-01', '2025-12-31')", (str(TA), str(A_CLIENT))),
                          ("write", OBJ_INSERT, obj_args(oid, TA, A_JOB)),
                          ("write", "UPDATE mda.memberships SET role = 'admin' WHERE user_id = %s", (str(a),)), ("list", "SELECT id FROM mda.audit_events", ()),
                          ("list", "SELECT id FROM mda.memberships WHERE user_id <> %s", (str(a),))]:
        ctl = control_db(env, q, params, "A admin", **admin)
        res = db(env, q, params, actor=a, tenant=TA)
        record("read_only", op, "db", q[:70], is_denied(res), res, ctl)
    assert snapshot(env) == before
    # the audit-sensitive call: a read-only member cannot write an event of their own choosing, at all
    events_before = snapshot(env)["audit_count"]
    for forged in ("SELECT mda.record_event('forged.event', 'clients', NULL, '{}'::jsonb)",
                   "INSERT INTO mda.audit_events (actor_id, action, entity_type, source, chain, chain_seq, row_hash) VALUES (gen_random_uuid(), 'forged.event', 'clients', 'api', 'x', 1, '\\x00')"):
        assert db(env, forged, actor=a, tenant=TA) == ("error", "42501"), forged[:50]
    assert snapshot(env)["audit_count"] == events_before
    assert api.get(f"/v1/tenants/{TA}/clients", headers=h).status_code == 200          # reading own tenant is allowed
    assert api.get(f"/v1/tenants/{TA}/objects/{A_OBJ}", headers=h).status_code == 200
    jb = {"client_id": str(A_CLIENT), "title": "x", "period_start": "2025-01-01", "period_end": "2025-12-31"}
    for op, method, url, body, cbody, ch, who in [("write", "post", f"/v1/tenants/{TA}/clients", {"name": "x"}, {"name": "ro-control"}, rev, "A reviewer"),
                                                  ("write", "patch", f"/v1/tenants/{TA}/clients/{A_CLIENT}", {"name": "x"}, {"name": "ro-control-2"}, rev, "A reviewer"),
                                                  ("write", "post", f"/v1/tenants/{TA}/jobs", jb, {**jb, "title": "ro-control"}, rev, "A reviewer"),
                                                  ("write", "patch", f"/v1/tenants/{TA}/jobs/{A_JOB}", {"status": "closed"}, {"status": "open"}, rev, "A reviewer"),
                                                  ("write", "post", f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads?filename=a.txt", b"x", b"ro-control", rev, "A reviewer"),
                                                  ("list", "get", f"/v1/tenants/{TA}/members", None, None, adm, "A admin"), ("list", "get", f"/v1/tenants/{TA}/audit", None, None, adm, "A admin")]:
        attempt_api(env, api, "read_only", op, method, url, body, h, (method, url, cbody, ch, who), lambda r: r.status_code == 403, f"{method.upper()} {url.split(str(TA))[-1].split('?')[0]}")


# ============================================================================================ service role
def test_service_role_paths(env):
    sysid = S.SYSTEM_PRINCIPAL
    def svc(q, params=(), actor=sysid, tenant=TA): return db(env, q, params, actor=actor, tenant=tenant, as_service=True)
    in_b, in_a = dict(actor=sysid, tenant=TB, as_service=True), dict(actor=sysid, tenant=TA, as_service=True)
    oid = uuid.uuid4()
    # reading: only inside the tenant named in the request context
    own = svc("SELECT DISTINCT tenant_id FROM mda.clients")
    assert own[0] == "rows" and {str(r[0]) for r in own[1]} == {str(TA)}
    cross = [("read", "SELECT id FROM mda.clients WHERE id = %s", (str(B_CLIENT),)), ("list", "SELECT id FROM mda.clients WHERE tenant_id = %s", (str(TB),)),
             ("search", "SELECT id FROM mda.clients WHERE lower(name) LIKE %s AND tenant_id = %s", ("%fenwick%", str(TB))), ("download", "SELECT id FROM mda.storage_objects WHERE id = %s", (str(B_OBJ),)),
             ("export", "SELECT id FROM mda.jobs WHERE tenant_id = %s", (str(TB),)), ("list", "SELECT id FROM mda.audit_events WHERE tenant_id = %s", (str(TB),)),
             ("write", "UPDATE mda.clients SET name = 'Hijacked' WHERE id = %s", (str(B_CLIENT),)), ("write", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'Injected')", (str(TB),)),
             ("write", "UPDATE mda.memberships SET revoked_at = now() WHERE tenant_id = %s AND revoked_at IS NULL", (str(TB),))]
    ctls = [control_db(env, q, params, "service, context B", **in_b) for _, q, params in cross]       # the same statement is fine for the service when the context IS tenant B
    before = snapshot(env)
    for (op, q, params), ctl in zip(cross, ctls):
        res = svc(q, params)
        record("service", op, "db", "context A: " + q[:60], is_denied(res), res, ctl)
    # no tenant in the context: no tenant data at all
    for op, q in [("list", "SELECT id FROM mda.clients"), ("list", "SELECT id FROM mda.jobs"), ("list", "SELECT id FROM mda.storage_objects"), ("list", "SELECT id FROM mda.memberships"), ("list", "SELECT id FROM mda.audit_events")]:
        ctl = control_db(env, q, (), "service, context A", **in_a)
        res = svc(q, tenant=None)
        record("service", op, "db", "no tenant context: " + q, is_denied(res), res, ctl)
    # no actor / a non-service actor / a disabled-style unknown actor: nothing readable, nothing writable
    for label, actor in (("no actor", None), ("staff actor", seed.user_id(A, "admin")), ("unknown actor", uuid.uuid4())):
        for op, q, params in [("list", "SELECT id FROM mda.clients", ()), ("read", "SELECT id FROM mda.clients WHERE id = %s", (str(A_CLIENT),)),
                              ("write", "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TA),)), ("write", "UPDATE mda.clients SET name = 'x'", ()),
                              ("download", "SELECT id FROM mda.storage_objects", ())]:
            ctl = control_db(env, q, params, "service, context A", **in_a)
            res = svc(q, params, actor=actor)
            record("service", op, "db", f"{label}: {q[:50]}", is_denied(res), res, ctl)
    # the service role cannot delete or truncate anything, and cannot touch the audit log (no role can: the denial is a privilege error)
    for q in ("DELETE FROM mda.clients", "TRUNCATE mda.clients", "DELETE FROM mda.audit_events", "UPDATE mda.audit_events SET action = 'x.y'", "INSERT INTO mda.audit_events (actor_id, action, entity_type) VALUES (gen_random_uuid(), 'x.y', 'z')",
              "DELETE FROM mda.tenants", "UPDATE mda.deployment SET environment = 'production'", "DELETE FROM mda.users"):
        res = svc(q)
        record("service", "write", "db", q[:60], res[0] == "error" and res[1] == "42501", res, NO_ROLE)
    assert snapshot(env) == before


def test_service_role_is_not_reachable_from_the_api(env):
    """The API cannot be configured to log in as the service role, and a staff token can never act as a service principal."""
    from api.config import Settings, ConfigError
    e = {"MDA_DB_HOST": "/x", "MDA_DB_NAME": "d", "MDA_DB_USER": "mda_service", "MDA_DB_PASSWORD": "p" * 30, "MDA_JWT_ISSUER": M.ISS, "MDA_JWT_AUDIENCE": M.AUD, "MDA_JWKS_FILE": "/k", "MDA_STORE_DIR": "/s"}
    with pytest.raises(ConfigError, match="mda_authenticator"): Settings.from_env(e)
    api = env.client()
    ctl = control_api(api, "get", f"/v1/tenants/{TA}/clients", None, H("admin"), "A admin")
    r = api.get(f"/v1/tenants/{TA}/clients", headers=M.bearer(S.SYSTEM_PRINCIPAL))     # a token whose sub is the service principal
    record("service", "list", "api", "token with service principal as sub", r.status_code in (401, 403, 404), r.status_code, ctl)
    r = api.get("/v1/me", headers=M.bearer(S.SYSTEM_PRINCIPAL))
    assert r.status_code == 401


# ============================================================================================ multi-tenant user: tenant switching
def test_multi_tenant_user_is_scoped_per_request_tenant(env, api):
    h = M.bearer(seed.MULTI_USER)
    r = api.post(f"/v1/tenants/{TA}/clients", headers=h, json={"name": "Multi in A"})
    assert r.status_code == 201                                                       # reviewer in A
    r = api.post(f"/v1/tenants/{TB}/clients", headers=h, json={"name": "Multi in B"})
    assert r.status_code == 403                                                       # read-only in B
    assert api.get(f"/v1/tenants/{TB}/clients", headers=h).status_code == 200
    ids_a = {c["id"] for c in api.get(f"/v1/tenants/{TA}/clients?limit=200", headers=h).json()["items"]}
    ids_b = {c["id"] for c in api.get(f"/v1/tenants/{TB}/clients?limit=200", headers=h).json()["items"]}
    assert ids_a and ids_b and not (ids_a & ids_b)
    assert api.get(f"/v1/tenants/{TA}/clients/{B_CLIENT}", headers=h).status_code == 404         # B's client is not readable through A's path
    res = db(env, "INSERT INTO mda.clients (tenant_id, name) VALUES (%s, 'x')", (str(TB),), actor=seed.MULTI_USER, tenant=TB)
    assert res[0] == "error" and res[1] == "42501"
    res = db(env, "SELECT id FROM mda.clients", actor=seed.MULTI_USER, tenant=TA)
    assert {str(r[0]) for r in res[1]} == ids_a


# ============================================================================================ object store layer
def test_store_layer_refuses_cross_tenant_and_traversal(env):
    store = LocalObjectStore(env.store_dir)
    assert store.get(TA, A_OBJ).startswith(b"SYNTHETIC receipt for Alder")
    with pytest.raises(ObjectNotFound): store.get(TA, B_OBJ)             # B's object id under A's prefix does not exist
    with pytest.raises(ObjectNotFound): store.get(TB, A_OBJ)
    for bad_t, bad_o in (("../" + str(TB), A_OBJ), (TA, "../" + str(B_OBJ)), (str(TA), str(A_OBJ)), (None, A_OBJ)):
        with pytest.raises(StoreError): store.get(bad_t, bad_o)          # only real UUID objects are accepted: no strings, no paths
    root = pathlib.Path(env.store_dir)
    assert oct(root.stat().st_mode & 0o777) == "0o700"
    assert all(oct(f.stat().st_mode & 0o777) == "0o600" for f in root.rglob("*") if f.is_file())
    with pytest.raises(StoreError): store.put(TA, A_OBJ, b"overwrite")  # write-once
    note_control("store:get-own", "store", "LocalObjectStore.get(A tenant, A object)", "A (the owner)", True, "bytes returned")
    record("cross_tenant_reviewer", "download", "db", "object store: B object id under A prefix", True, "ObjectNotFound", "store:get-own")


def test_symlink_in_store_is_refused(env, tmp_path):
    root = pathlib.Path(env.store_dir)
    victim = tmp_path / "secret.txt"; victim.write_text("host secret")
    oid = uuid.uuid4()
    (root / str(TA) / str(oid)).symlink_to(victim)
    with pytest.raises(ObjectNotFound): LocalObjectStore(root).get(TA, oid)


def test_store_refuses_a_symlink_anywhere_on_the_path(tmp_path):
    real = tmp_path / "real"; real.mkdir()
    (tmp_path / "link").symlink_to(real)
    with pytest.raises(StoreError, match="symlink"): LocalObjectStore(tmp_path / "link" / "store")            # an ANCESTOR of the root is a link
    with pytest.raises(StoreError, match="symlink"): LocalObjectStore(tmp_path / "link")                      # the root itself is a link
    store = LocalObjectStore(tmp_path / "store"); oid = uuid.uuid4(); store.put(TA, oid, b"x")
    # the tenant directory is swapped for a link to ANOTHER tenant's directory after startup
    store.put(TB, uuid.uuid4(), b"other tenant"); other = tmp_path / "store" / str(TB)
    mine = tmp_path / "store" / str(TA); moved = tmp_path / "moved"; mine.rename(moved); mine.symlink_to(other)
    with pytest.raises(StoreError, match="plain directory"): store.get(TA, oid)
    with pytest.raises(StoreError, match="plain directory"): store.put(TA, uuid.uuid4(), b"y")
    mine.unlink(); moved.rename(mine); assert store.get(TA, oid) == b"x"
    # the root is swapped after startup
    (tmp_path / "store").rename(tmp_path / "store_old"); (tmp_path / "store").mkdir(mode=0o700)
    with pytest.raises(StoreError, match="replaced"): store.get(TA, oid)


def test_store_reads_only_regular_single_link_files(tmp_path):
    store = LocalObjectStore(tmp_path / "s"); oid = uuid.uuid4(); store.put(TA, oid, b"data")
    d = tmp_path / "s" / str(TA)
    fifo = uuid.uuid4(); os.mkfifo(d / str(fifo))
    with pytest.raises(ObjectNotFound): store.get(TA, fifo)                                                    # would hang a naive read
    sub = uuid.uuid4(); (d / str(sub)).mkdir()
    with pytest.raises(ObjectNotFound): store.get(TA, sub)
    twin = uuid.uuid4(); os.link(d / str(oid), d / str(twin))                                                   # hard link planted from elsewhere
    with pytest.raises(ObjectNotFound): store.get(TA, oid)
    with pytest.raises(ObjectNotFound): store.get(TA, twin)


def test_store_put_leaves_no_temp_files_and_is_write_once(tmp_path):
    store = LocalObjectStore(tmp_path / "s"); oid = uuid.uuid4(); store.put(TA, oid, b"one")
    with pytest.raises(StoreError, match="write-once"): store.put(TA, oid, b"two")
    assert store.get(TA, oid) == b"one"
    assert [f.name for f in (tmp_path / "s" / str(TA)).iterdir()] == [str(oid)]


# ============================================================================================ appends the attack must not cause
def test_audit_log_is_append_only_for_every_role(env):
    before = snapshot(env)
    adm = seed.user_id(A, "admin")
    for who, kw in (("authenticated", dict(actor=adm, tenant=TA)), ("service", dict(actor=S.SYSTEM_PRINCIPAL, tenant=TA, as_service=True))):
        for q in ("UPDATE mda.audit_events SET action = 'tampered.event'", "DELETE FROM mda.audit_events", "TRUNCATE mda.audit_events",
                  "INSERT INTO mda.audit_events (actor_id, action, entity_type) VALUES (%s, 'forged.event', 'clients')"):
            res = db(env, q, (str(adm),) if "%s" in q else (), **kw)
            assert res[0] == "error" and res[1] == "42501", (who, q, res)
    # even the table owner and the audit writer (who CAN insert) cannot rewrite history
    c = env.admin()
    try:
        c.autocommit = True
        with c.cursor() as cur:
            for role in ("mda_owner", "mda_audit"):
                for q in ("UPDATE mda.audit_events SET action = 'tampered.event'", "DELETE FROM mda.audit_events", "TRUNCATE mda.audit_events"):
                    cur.execute(f"SET ROLE {role}")
                    with pytest.raises(psycopg2.Error) as ei: cur.execute(q)
                    assert ei.value.pgcode == "42501", (role, q, ei.value.pgcode)
                    cur.execute("RESET ROLE")
            with pytest.raises(psycopg2.Error): cur.execute("TRUNCATE mda.audit_events")          # even a superuser: the trigger refuses
    finally: c.close()
    assert snapshot(env) == before
