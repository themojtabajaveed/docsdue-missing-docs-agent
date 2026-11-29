"""The public site's storage (M10) on a real throwaway PostgreSQL 16. Part of: make test-public-db.

Proves: db/public/0001 applies (twice: idempotent) and 0002 gives the site's login only "add a request" and "count requests"; the site-wide
daily and total caps hold, also when requests race; injected text is stored verbatim through parameters; the database refuses a CR/LF or
comma in an email even if the application did not; the operator's command line lists, exports (formula cells written as text) and purges; and
the whole form, end to end over HTTP, stores exactly one row."""
import concurrent.futures as cf, csv, io, os, pathlib, re, secrets, subprocess, sys
import psycopg2, pytest
from fastapi.testclient import TestClient
from public import app as P, pages, pilot
from public.settings import Settings

ROOT = pathlib.Path(__file__).resolve().parents[1]
SQL = ROOT / "db" / "public"
GOOD = {"name": "Ada Lovelace", "firm": "Lovelace & Co", "email": "ada@lovelace.example.test", "message": "Hello"}


def url(c, db, user="postgres", password=None):
    pw = f":{password}" if password else ""
    return f"postgresql://{user}{pw}@/{db}?host={c.sock}&port={c.port}"


@pytest.fixture
def site_db(cluster):
    name = "pub_" + secrets.token_hex(4)
    cluster.create_database(name)
    con = cluster.connect(name); con.autocommit = True
    try:
        with con.cursor() as cur:
            for _ in range(2): cur.execute((SQL / "0001_pilot_requests.sql").read_text())          # idempotent
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'docsdue_app'")
            pw = secrets.token_urlsafe(24)
            if cur.fetchone(): cur.execute("ALTER ROLE docsdue_app LOGIN PASSWORD %s", (pw,))
            else: cur.execute("CREATE ROLE docsdue_app LOGIN PASSWORD %s", (pw,))
            cur.execute((SQL / "0002_app_role.sql").read_text())
            cur.execute(f'GRANT CONNECT ON DATABASE "{name}" TO docsdue_app')
    finally: con.close()
    yield {"owner": url(cluster, name), "app": url(cluster, name, "docsdue_app", pw), "name": name}


def rows(owner):
    con = psycopg2.connect(owner)
    try:
        with con.cursor() as cur:
            cur.execute("SELECT name, firm, email, message, notice_version FROM docsdue.pilot_requests ORDER BY created_at"); return cur.fetchall()
    finally: con.close()


def test_the_site_login_can_add_and_count_but_never_read_change_or_delete(site_db):
    rid = pilot.store(site_db["app"], GOOD, "2026-10-14", 50, 2000)
    assert re.fullmatch(r"[0-9a-f-]{36}", rid) and rows(site_db["owner"]) == [(*GOOD.values(), "2026-10-14")]
    con = psycopg2.connect(site_db["app"]); con.autocommit = True
    try:
        with con.cursor() as cur:
            for sql in ("SELECT * FROM docsdue.pilot_requests", "UPDATE docsdue.pilot_requests SET name = 'x'", "DELETE FROM docsdue.pilot_requests",
                        "INSERT INTO docsdue.pilot_requests (name, firm, email, notice_version) VALUES ('a', 'b', 'c@d.test', 'v')", "TRUNCATE docsdue.pilot_requests",
                        "CREATE TABLE docsdue.x (a int)"):
                with pytest.raises(psycopg2.errors.InsufficientPrivilege): cur.execute(sql)
            cur.execute("SELECT * FROM docsdue.request_counts()"); assert cur.fetchone() == (1, 1)
    finally: con.close()


def test_the_database_refuses_what_the_application_should_already_have_refused(site_db):
    con = psycopg2.connect(site_db["owner"]); con.autocommit = True
    try:
        with con.cursor() as cur:
            for email in ("a@b.test\r\nBcc: x@y.test", "a@b.test, c@d.test", "a b@c.test", "<a@b.test>"):
                with pytest.raises(psycopg2.errors.CheckViolation): cur.execute("SELECT docsdue.add_request('n', 'f', %s, '', 'v')", (email,))
            for sql in ("SELECT docsdue.add_request(repeat('x', 101), 'f', 'a@b.test', '', 'v')", "SELECT docsdue.add_request('n', 'f', 'a@b.test', repeat('x', 2001), 'v')",
                        "SELECT docsdue.add_request('', 'f', 'a@b.test', '', 'v')"):
                with pytest.raises(psycopg2.errors.CheckViolation): cur.execute(sql)
    finally: con.close()


def test_injected_text_is_stored_verbatim_through_parameters(site_db):
    evil = {"name": "Robert'); DROP TABLE docsdue.pilot_requests;--", "firm": "<script>alert(1)</script>", "email": "o'brien@x.example.test", "message": "=cmd|' /C calc'!A0"}
    pilot.store(site_db["app"], evil, "v", 50, 2000)
    assert rows(site_db["owner"]) == [(*evil.values(), "v")], "the table is still there and the text is exactly as sent"


def test_the_site_wide_caps_hold_even_when_requests_race(site_db):
    for _ in range(3): pilot.store(site_db["app"], GOOD, "v", 5, 2000)
    def one(_):
        try: pilot.store(site_db["app"], GOOD, "v", 5, 2000); return "stored"
        except pilot.Closed: return "closed"
    with cf.ThreadPoolExecutor(8) as ex: got = list(ex.map(one, range(8)))
    assert got.count("stored") == 2 and len(rows(site_db["owner"])) == 5, "the daily cap of 5 holds under a race"
    with pytest.raises(pilot.Closed): pilot.store(site_db["app"], GOOD, "v", 100, 5)
    con = psycopg2.connect(site_db["owner"]); con.autocommit = True
    with con.cursor() as cur: cur.execute("UPDATE docsdue.pilot_requests SET created_at = now() - interval '2 days'")
    con.close()
    pilot.store(site_db["app"], GOOD, "v", 5, 2000)
    assert len(rows(site_db["owner"])) == 6, "yesterday's requests no longer count towards today's cap"


def test_the_operator_lists_exports_and_purges(site_db):
    pilot.store(site_db["owner"], {**GOOD, "name": "=HYPERLINK(\"http://evil\")", "message": "+1\nline two"}, "v", 50, 2000)
    pilot.store(site_db["owner"], GOOD, "v", 50, 2000)
    con = psycopg2.connect(site_db["owner"]); con.autocommit = True
    with con.cursor() as cur: cur.execute("UPDATE docsdue.pilot_requests SET created_at = now() - interval '400 days' WHERE name = 'Ada Lovelace'")
    con.close()
    run = lambda *a: subprocess.run([sys.executable, "-m", "public.pilot", *a], cwd=ROOT / "src", capture_output=True, text=True, timeout=60,
                                    env={"PATH": os.environ["PATH"], "DATABASE_URL": site_db["owner"]})
    r = run("list"); assert r.returncode == 0 and "2 request(s)" in r.stdout and site_db["owner"] not in r.stdout
    r = run("export", "--csv"); assert r.returncode == 0
    out = list(csv.reader(io.StringIO(r.stdout)))
    assert out[0] == ["id", "created_at", "name", "firm", "email", "message", "notice_version"]
    assert {row[2] for row in out[1:]} == {"'=HYPERLINK(\"http://evil\")", "Ada Lovelace"} and any(row[5] == "'+1\nline two" for row in out[1:]), "formula cells are text"
    assert run("purge", "--older-than-days", "0").returncode == 2, "purge needs at least one day"
    r = run("purge", "--older-than-days", "365"); assert r.returncode == 0 and "deleted 1" in r.stdout
    assert [x[0] for x in rows(site_db["owner"])] == ["=HYPERLINK(\"http://evil\")"]
    r = subprocess.run([sys.executable, "-m", "public.pilot", "list"], cwd=ROOT / "src", capture_output=True, text=True, timeout=60, env={"PATH": os.environ["PATH"]})
    assert r.returncode == 2 and "DATABASE_URL" in r.stderr


def test_the_form_end_to_end_stores_exactly_one_row(site_db):
    clock = iter(range(1_800_000_000, 1_900_000_000, 10))
    app = P.create_public_app(Settings(database_url=site_db["app"], operator_name="Op (test)", contact_email="p@example.test", form_secret=b"s" * 32), clock=lambda: next(clock))
    c = TestClient(app, raise_server_exceptions=False)
    assert c.get("/readyz").json() == {"ok": True, "database": "reachable", "pilot_form": "open"}
    t = re.search(r'name="t" value="([^"]+)"', c.get("/pilot").text).group(1)
    r = c.post("/pilot", data={"t": t, "website": "", **GOOD, "consent": "yes"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/pilot/thanks"
    assert rows(site_db["owner"]) == [(*GOOD.values(), pages.NOTICE_VERSION)], "stored with the version of the notice its sender saw"
    r = c.post("/pilot", data={"t": t, "website": "", **GOOD, "email": "bad", "consent": "yes"}, follow_redirects=False)
    assert r.status_code == 422 and len(rows(site_db["owner"])) == 1


def test_timeouts_are_set_inside_each_transaction(site_db):
    """Review finding (pooler): the statement and lock timeouts are SET LOCAL at the start of each transaction, so they hold behind a
    transaction pooler and end with the transaction."""
    con = pilot.connect(site_db["app"])
    try:
        with con, con.cursor() as cur:
            pilot.timeouts(cur)
            cur.execute("SHOW statement_timeout"); assert cur.fetchone()[0] == "5s"
            cur.execute("SHOW lock_timeout"); assert cur.fetchone()[0] == "2s"
        with con, con.cursor() as cur:
            cur.execute("SHOW statement_timeout"); assert cur.fetchone()[0] == "0", "SET LOCAL ends with its transaction"
    finally: con.close()
    assert pilot.store(site_db["app"], GOOD, "v", 50, 2000)
