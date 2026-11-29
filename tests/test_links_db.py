"""Client upload links enforced by the DATABASE (db/migrations/0006_links_previews.up.sql), checked as the real roles. Part of: make test-links.
A client request runs as mda_link, which holds no table privilege at all: everything goes through the link functions."""
import datetime as dt, hashlib, secrets, threading, time, uuid
import psycopg2, pytest
from mdb import seed
from test_isolation import db, TA, TB, A, A_JOB, NOW

REV, ADM, RO = seed.user_id(A, "reviewer"), seed.user_id(A, "admin"), seed.user_id(A, "readonly")
LINK_PRINCIPAL = "00000000-0000-4000-8000-000000000003"
INS = "INSERT INTO mda.upload_links (id, tenant_id, job_id, token_hash, expires_at, max_files, code_salt, code_hash) VALUES (%s, %s, %s, %s, now() + %s::interval, %s, %s, %s)"


def h(b): return hashlib.sha256(b).digest()


def make_link(env, job=A_JOB, days="14 days", max_files=20, code=None, actor=REV, tenant=TA):
    token, lid = secrets.token_bytes(32), uuid.uuid4()
    salt = secrets.token_bytes(16) if code else None
    ch = h(salt + code.encode()) if code else None
    res = db(env, INS, (str(lid), str(tenant), str(job), h(token), days, max_files, salt, ch), actor=actor, tenant=tenant)
    assert res == ("rowcount", 1), res
    return token, lid


def client(env, q, params=()): return db(env, q, params, role="mda_link")
def view(env, token, session=None): return client(env, "SELECT status, practice_name, period_start, period_end, files_remaining FROM mda.link_view(%s, %s)", (h(token), session))[1][0]
def unlock(env, token, code, session): return client(env, "SELECT mda.link_unlock(%s, %s, %s)", (h(token), code, session))[1][0][0]
def add(env, token, sha=None, session=None, uid=None):
    return client(env, "SELECT upload_id, created FROM mda.link_add_upload(%s, %s, %s, 'photo.jpg', 'image/jpeg', 10, %s)", (h(token), session, str(uid or uuid.uuid4()), sha or secrets.token_hex(32)))


def svc(env, q, params=()): return db(env, q, params, actor=seed.SYSTEM_PRINCIPAL if hasattr(seed, "SYSTEM_PRINCIPAL") else __import__("mdb.session", fromlist=["x"]).SYSTEM_PRINCIPAL, tenant=TA, as_service=True)


# ---------------------------------------------------------------------------------------------- the client role holds nothing
@pytest.mark.parametrize("table", ["tenants", "users", "memberships", "clients", "jobs", "storage_objects", "uploads", "intake_jobs", "upload_links", "link_sessions", "document_previews", "audit_events", "deployment"])
def test_the_client_role_cannot_touch_any_table(env, table):
    assert client(env, f"SELECT 1 FROM mda.{table} LIMIT 1") == ("error", "42501"), table


def test_the_client_role_can_call_only_the_link_functions(env):
    internal = ("SELECT * FROM mda.link_resolve(%s, NULL)" % "'\\x00'::bytea", "SELECT mda.link_session_ok(NULL::mda.upload_links, NULL)", "SELECT mda.link_files_remaining(NULL::mda.upload_links)")
    for q in ("SELECT mda.actor_role(gen_random_uuid())", "SELECT * FROM mda.claim_intake_job('x', 60)", "SELECT mda.record_event('a.b', 'x', NULL, '{}')", "SELECT mda.audit_export(1)", *internal):
        assert client(env, q) == ("error", "42501"), q
    token, _ = make_link(env)
    assert view(env, token)[0] == "ok", "control: the link functions work for the client role"


# ---------------------------------------------------------------------------------------------- creating links
def test_reviewers_create_links_read_only_members_and_other_practices_cannot(env):
    make_link(env)
    with pytest.raises(AssertionError): make_link(env, actor=RO)
    b_admin = seed.user_id("brindle", "admin")
    assert db(env, INS, (str(uuid.uuid4()), str(TA), str(A_JOB), h(b"x" * 32), "14 days", 20, None, None), actor=b_admin, tenant=TA)[0] == "error"


def test_staff_never_read_token_or_code_hashes_back(env):
    make_link(env, code="ABCD2345")
    for col in ("token_hash", "code_hash", "code_salt"):
        assert db(env, f"SELECT {col} FROM mda.upload_links", actor=REV, tenant=TA) == ("error", "42501"), col
    assert db(env, "SELECT id, expires_at, max_files FROM mda.upload_links", actor=REV, tenant=TA)[0] == "rows", "control"


@pytest.mark.parametrize("days,ok", [("1 day", True), ("30 days", True), ("31 days", False), ("-1 day", False)])
def test_a_link_expires_within_thirty_days(env, days, ok):
    token, lid = secrets.token_bytes(32), uuid.uuid4()
    res = db(env, INS, (str(lid), str(TA), str(A_JOB), h(token), days, 5, None, None), actor=REV, tenant=TA)
    assert (res == ("rowcount", 1)) is ok, (days, res)


def test_a_link_may_allow_at_most_the_jobs_remaining_capacity(env):
    job = seed.job_id(A, "QC03", 2)
    t, _ = make_link(env, job=job, max_files=20)
    for _ in range(18): assert add(env, t)[0] == "rows"
    assert db(env, INS, (str(uuid.uuid4()), str(TA), str(job), h(b"y" * 32), "1 day", 3, None, None), actor=REV, tenant=TA) == ("error", "54000")
    make_link(env, job=job, max_files=2)


def test_links_cannot_be_created_on_production(cluster, workdir):
    import mda_support as M
    from mdb import session as S
    p = M.build_database(cluster, "prodlinks", workdir / "prodlinks", environment="production", do_seed=False)
    tid, cid, jid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    c = p.conn("mda_service")
    try:
        with S.transaction(c, "mda_service", S.Identity(S.SYSTEM_PRINCIPAL, tid), switch_role=False) as cur:
            cur.execute("INSERT INTO mda.tenants (id, name, slug, is_synthetic) VALUES (%s, 'Real', 'real-links', false)", (str(tid),))
            cur.execute("INSERT INTO mda.users (id, kind, email, display_name) VALUES (%s, 'staff', 'r@links.example.test', 'R')", (str(REV),))
            cur.execute("INSERT INTO mda.memberships (tenant_id, user_id, role) VALUES (%s, %s, 'reviewer')", (str(tid), str(REV)))
            cur.execute("INSERT INTO mda.clients (id, tenant_id, name) VALUES (%s, %s, 'c')", (str(cid), str(tid)))
            cur.execute("INSERT INTO mda.jobs (id, tenant_id, client_id, title, period_start, period_end) VALUES (%s, %s, %s, 'j', '2025-01-01', '2025-02-01')", (str(jid), str(tid), str(cid)))
    finally: c.close()
    res = db(p, INS, (str(uuid.uuid4()), str(tid), str(jid), h(b"z" * 32), "1 day", 1, None, None), actor=REV, tenant=tid)
    assert res == ("error", "42501")


# ---------------------------------------------------------------------------------------------- resolving links
def test_the_client_sees_the_practice_name_and_period_only(env):
    token, _ = make_link(env)
    status, practice, start, end, remaining = view(env, token)
    assert status == "ok" and practice == "Alder Row Accountancy (SYNTHETIC)" and (start, end) == (dt.date(2024, 4, 6), dt.date(2025, 4, 5)) and remaining == 20
    cols = [d for d in client(env, "SELECT * FROM mda.link_view(%s, NULL)", (h(token),))[1][0]]
    assert len(cols) == 6, "status, practice, period start and end, expiry, files remaining: no client name, no job title"


def test_unknown_expired_and_revoked_links_are_indistinguishable(env):
    revoked, rid = make_link(env)
    assert db(env, "UPDATE mda.upload_links SET revoked_at = now() WHERE id = %s", (str(rid),), actor=REV, tenant=TA) == ("rowcount", 1)
    expiring, _ = make_link(env, days="1 second")
    time.sleep(1.2)
    answers = {view(env, t) for t in (revoked, expiring, secrets.token_bytes(32))}
    assert answers == {("invalid", None, None, None, None)}


def test_revocation_is_final_and_counters_never_go_back(env):
    token, lid = make_link(env)
    db(env, "UPDATE mda.upload_links SET revoked_at = now() WHERE id = %s", (str(lid),), actor=REV, tenant=TA)
    assert db(env, "UPDATE mda.upload_links SET revoked_at = NULL WHERE id = %s", (str(lid),), actor=REV, tenant=TA) == ("error", "42501")
    assert db(env, "UPDATE mda.upload_links SET files_received = 0 WHERE id = %s", (str(lid),), actor=ADM, tenant=TA) == ("error", "42501"), "no staff grant on the counters"
    c = env.admin()                                          # the trigger holds even for a role that may write the counters (here: the superuser)
    try:
        c.autocommit = True
        with c.cursor() as cur:
            cur.execute("SELECT set_config('app.actor_id', %s, false)", (LINK_PRINCIPAL,))
            cur.execute("UPDATE mda.upload_links SET files_received = 2, failed_attempts = 2 WHERE id = %s", (str(lid),))
            for col in ("files_received", "failed_attempts"):
                with pytest.raises(psycopg2.Error, match="never go back"): cur.execute(f"UPDATE mda.upload_links SET {col} = 1 WHERE id = %s", (str(lid),))
    finally: c.close()


# ---------------------------------------------------------------------------------------------- the access code
def test_a_link_with_a_code_shows_nothing_until_the_code_is_given(env):
    token, _ = make_link(env, code="K7M2Q9XA")
    session = secrets.token_bytes(32)
    assert view(env, token) == ("needs_code", None, None, None, None)
    assert add(env, token) == ("error", "42501") and client(env, "SELECT * FROM mda.link_status(%s, NULL)", (h(token),)) == ("rows", [])
    assert unlock(env, token, "k7m2q9xa ", session) == "ok", "case and surrounding spaces are forgiven"
    assert view(env, token, session)[0] == "ok" and view(env, token, secrets.token_bytes(32))[0] == "needs_code", "the session is this browser's only"
    assert add(env, token, session=session)[0] == "rows"


def test_five_wrong_codes_lock_the_link_for_good(env):
    token, lid = make_link(env, code="K7M2Q9XA")
    s = secrets.token_bytes(32)
    assert [unlock(env, token, "WRONG", s) for _ in range(5)] == ["wrong"] * 4 + ["locked"]
    assert unlock(env, token, "K7M2Q9XA", s) == "locked" and view(env, token)[0] == "locked"


def test_simultaneous_guesses_still_lock_at_exactly_five(env):
    token, lid = make_link(env, code="K7M2Q9XA")
    out = []
    ts = [threading.Thread(target=lambda: out.append(unlock(env, token, "NOPE", secrets.token_bytes(32)))) for _ in range(12)]
    [t.start() for t in ts]; [t.join(60) for t in ts]
    assert sorted(out).count("wrong") == 4 and out.count("locked") == 8
    assert db(env, "SELECT failed_attempts, locked_at IS NOT NULL FROM mda.upload_links WHERE id = %s", (str(lid),), actor=REV, tenant=TA)[1] == [(5, True)]


# ---------------------------------------------------------------------------------------------- uploading through a link
def test_an_upload_through_a_link_lands_in_its_job_quarantined_and_attributed(env):
    token, lid = make_link(env)
    res = add(env, token)
    uid = res[1][0][0]
    row = db(env, "SELECT job_id, state, upload_link_id, created_by FROM mda.uploads WHERE id = %s", (str(uid),), actor=REV, tenant=TA)[1][0]
    assert [str(x) for x in row] == [str(A_JOB), "quarantined", str(lid), LINK_PRINCIPAL]
    assert svc(env, "SELECT state FROM mda.intake_jobs WHERE upload_id = %s", (str(uid),)) == ("rows", [("queued",)]), "queued for the worker like any upload"
    assert db(env, "SELECT files_received FROM mda.upload_links WHERE id = %s", (str(lid),), actor=REV, tenant=TA)[1] == [(1,)]


def test_the_same_file_again_is_the_same_upload_and_uses_no_slot(env):
    token, lid = make_link(env, max_files=2)
    sha = secrets.token_hex(32)
    first, again = add(env, token, sha), add(env, token, sha)
    assert first[1][0][0] == again[1][0][0] and (first[1][0][1], again[1][0][1]) == (True, False)
    assert db(env, "SELECT files_received FROM mda.upload_links WHERE id = %s", (str(lid),), actor=REV, tenant=TA)[1] == [(1,)]


def test_a_link_stops_at_its_file_cap_even_under_concurrency(env):
    token, lid = make_link(env, max_files=3)
    out = []
    ts = [threading.Thread(target=lambda: out.append(add(env, token)[0])) for _ in range(8)]
    [t.start() for t in ts]; [t.join(60) for t in ts]
    assert out.count("rows") == 3 and out.count("error") == 5
    assert add(env, token) == ("error", "54000")


def test_a_link_revoked_or_expired_while_the_file_arrives_cannot_commit(env):
    token, lid = make_link(env)
    db(env, "UPDATE mda.upload_links SET revoked_at = now() WHERE id = %s", (str(lid),), actor=REV, tenant=TA)
    assert add(env, token) == ("error", "42501")
    t2, _ = make_link(env, days="1 second"); time.sleep(1.2)
    assert add(env, t2) == ("error", "42501")


def test_status_shows_only_the_files_sent_through_this_link(env):
    t1, _ = make_link(env); t2, _ = make_link(env)
    a, b = add(env, t1)[1][0][0], add(env, t2)[1][0][0]
    rows = client(env, "SELECT upload_id, state FROM mda.link_status(%s, NULL)", (h(t1),))[1]
    assert [str(r[0]) for r in rows] == [str(a)] and rows[0][1] == "quarantined"
