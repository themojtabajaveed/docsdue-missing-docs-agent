"""Fault injection for intake. Run: make test-upload-faults.
Real crashes (a separate process killed with os._exit at a chosen point: tests/fault_driver.py), a lost client connection, a lost response, an
unavailable scanner or sandbox, stale signatures, damaged quarantine copies, competing and re-delivered work, lost leases and a database restart.
The invariant every test checks: no upload is lost, none is processed twice, none is released without passing every check."""
import os, pathlib, subprocess, sys, threading, time, uuid
import pytest
import intake_fixtures as X
import mda_support as M
from intake import ops
from intake.sandbox import SandboxError
from intake.scanner import ClamdScanner
from intake.worker import INTAKE_WORKER, released_object_id
from mdb import seed, session as S
from test_intake_scanner import FakeDaemon
from test_isolation import TA, A, A_JOB

REV = seed.user_id(A, "reviewer")
H = lambda: M.bearer(REV)
UP = f"/v1/tenants/{TA}/jobs/{A_JOB}/uploads"
DRIVER = pathlib.Path(__file__).with_name("fault_driver.py")


def q(env, sql, *p):
    """Superuser ground truth and fault setup (e.g. re-delivering a job). Writes are signed as the system principal: every write needs an actor."""
    c = env.admin()
    try:
        c.autocommit = True
        with c.cursor() as cur:
            cur.execute("SELECT set_config('app.actor_id', %s, false)", (str(S.SYSTEM_PRINCIPAL),))
            cur.execute(sql, p or None); return cur.fetchall() if cur.description else cur.rowcount
    finally: c.close()


def state(env, uid): return q(env, "SELECT state, reason FROM mda.uploads WHERE id = %s", str(uid))[0]
def job(env, uid): return q(env, "SELECT state, attempts, last_error FROM mda.intake_jobs WHERE upload_id = %s", str(uid))[0]
def released_rows(env, uid): return q(env, "SELECT count(*) FROM mda.storage_objects WHERE id = %s", str(released_object_id(uuid.UUID(str(uid)))))[0][0]
def events(env, action, entity_id): return q(env, "SELECT count(*) FROM mda.audit_events WHERE action = %s AND entity_id = %s", action, str(entity_id))[0][0]


def upload(env, api, data=None):
    r = api.post(UP, params={"filename": "f.pdf"}, headers=H(), content=data or X.mini_pdf(pages=2))
    assert r.status_code == 202, r.text
    return uuid.UUID(r.json()["id"])


def crash(env, mode, **extra):
    e = {**os.environ, "T_HOST": str(env.cluster.sock), "T_PORT": str(env.cluster.port), "T_DB": env.dbname, "T_SVC_PW": env.cluster.passwords["mda_service"],
         "T_AUTH_PW": env.cluster.passwords["mda_authenticator"], "T_QUARANTINE": str(env.quarantine_dir), "T_STORE": str(env.store_dir), **extra}
    p = subprocess.run([sys.executable, str(DRIVER), mode], env=e, capture_output=True, text=True, timeout=120)
    assert p.returncode == 137, f"the process must die at the crash point (exit {p.returncode}): {p.stderr[-800:]}"


def wait_for_lease_expiry(): time.sleep(1.3)


@pytest.fixture
def api(env): return env.client()


# ---------------------------------------------------------------------------------------------- the client and the API
def test_a_client_that_disconnects_mid_upload_leaves_nothing_behind(env):
    import asyncio
    app = env.app(); sent = []
    async def go():
        n = {"i": 0}
        async def receive():
            n["i"] += 1
            if n["i"] <= 2: return {"type": "http.request", "body": b"%PDF-1.7 partial", "more_body": True}
            return {"type": "http.disconnect"}
        async def send(m): sent.append(m)
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http", "path": UP, "raw_path": UP.encode(),
                 "query_string": b"filename=a.pdf", "headers": [(b"host", b"t"), (b"authorization", H()["Authorization"].encode())], "client": ("127.0.0.1", 1), "server": ("t", 80)}
        try: await asyncio.wait_for(app(scope, receive, send), 30)
        except Exception: pass
    asyncio.run(go())
    assert q(env, "SELECT count(*) FROM mda.uploads")[0][0] == 0 and q(env, "SELECT count(*) FROM mda.intake_jobs")[0][0] == 0
    assert not (env.quarantine_dir / str(TA)).exists() or not list((env.quarantine_dir / str(TA)).iterdir())


def test_a_lost_response_is_safe_to_retry(env, api):
    data = X.mini_pdf()
    first = upload(env, api, data)                                                # the client never saw this answer...
    r = api.post(UP, params={"filename": "f.pdf"}, headers=H(), content=data)    # ...so it sends the file again
    assert r.status_code == 200 and r.json()["id"] == str(first)
    assert q(env, "SELECT count(*) FROM mda.uploads")[0][0] == 1 and q(env, "SELECT count(*) FROM mda.intake_jobs")[0][0] == 1
    assert len(list((env.quarantine_dir / str(TA)).iterdir())) == 1


def test_an_api_crash_after_the_quarantine_write_leaves_only_a_sweepable_orphan(env, tmp_path):
    f = tmp_path / "f.pdf"; f.write_bytes(X.mini_pdf())
    crash(env, "api_crash_after_quarantine_write", T_PATH=UP, T_USER=str(REV), T_FILE=str(f))
    assert q(env, "SELECT count(*) FROM mda.uploads")[0][0] == 0, "the row never committed"
    files = list((env.quarantine_dir / str(TA)).iterdir())
    assert len(files) == 1, "the bytes were written before the crash"
    svc = env.conn("mda_service")
    try:
        report = ops.sweep(svc, env.quarantine_dir, confirm=True, min_age_seconds=3600)
        assert [o["file"] for o in report["orphans"]] == [files[0].name] and not report["orphans"][0]["deleted"], "too young to delete: it could be mid-commit"
        report = ops.sweep(svc, env.quarantine_dir, confirm=True, min_age_seconds=0)
        assert report["orphans"][0]["deleted"] and not files[0].exists()
    finally: svc.close()


def test_a_failed_commit_removes_the_quarantine_copy(env, api):
    """The non-crash failure path: the database refuses the row after the bytes were written; the API withdraws them before answering."""
    path = f"/v1/tenants/{TA}/jobs/{seed.job_id(A, 'QC03', 2)}/uploads"
    for i in range(20): assert api.post(path, params={"filename": "a.csv"}, headers=H(), content=f"a,b\n{i},x\n".encode()).status_code == 202
    before = sorted(p.name for p in (env.quarantine_dir / str(TA)).iterdir())
    assert api.post(path, params={"filename": "a.csv"}, headers=H(), content=b"a,b\n99,x\n").status_code == 409
    assert sorted(p.name for p in (env.quarantine_dir / str(TA)).iterdir()) == before


# ---------------------------------------------------------------------------------------------- the worker
def test_a_worker_killed_mid_job_is_replaced_and_the_file_is_processed_once(env, api):
    uid = upload(env, api)
    crash(env, "worker_crash_during_scan")
    assert state(env, uid) == ("quarantined", None) and job(env, uid)[:2] == ("running", 1)
    assert env.drain() == [], "while the dead worker's lease is live nobody else takes the job"
    wait_for_lease_expiry()
    assert env.drain() == ["clean"]
    assert job(env, uid)[:2] == ("done", 2) and released_rows(env, uid) == 1 and events(env, "storage_objects.insert", released_object_id(uid)) == 1


def test_a_worker_killed_after_writing_the_release_but_before_committing_converges_to_one_release(env, api):
    uid = upload(env, api)
    crash(env, "worker_crash_after_release_write")
    oid = released_object_id(uid)
    assert (env.store_dir / str(TA) / str(oid)).exists(), "the bytes reached the store..."
    assert released_rows(env, uid) == 0 and state(env, uid)[0] == "quarantined", "...but nothing was recorded"
    wait_for_lease_expiry()
    assert env.drain() == ["clean"]
    assert released_rows(env, uid) == 1 and events(env, "storage_objects.insert", oid) == 1
    assert (env.store_dir / str(TA) / str(oid)).read_bytes() == (env.quarantine_dir / str(TA) / str(uid)).read_bytes()


def test_a_redelivered_or_replayed_job_does_nothing_the_second_time(env, api):
    uid = upload(env, api)
    assert env.drain() == ["clean"]
    audit_before = q(env, "SELECT count(*) FROM mda.audit_events")[0][0]
    assert q(env, "UPDATE mda.intake_jobs SET state = 'queued', attempts = 0, run_after = now() - interval '1 second' WHERE upload_id = %s", str(uid)) == 1
    assert env.drain() == ["noop"]
    assert released_rows(env, uid) == 1 and q(env, "SELECT count(*) FROM mda.audit_events")[0][0] == audit_before, "no second release, no second decision"
    q(env, "INSERT INTO mda.intake_jobs (tenant_id, upload_id, created_at, created_by, updated_at, updated_by) VALUES (%s, %s, now(), %s, now(), %s) ON CONFLICT DO NOTHING",
      str(TA), str(uid), str(INTAKE_WORKER), str(INTAKE_WORKER))
    assert q(env, "SELECT count(*) FROM mda.intake_jobs WHERE upload_id = %s", str(uid))[0][0] == 1, "an upload can never have two jobs"


def test_competing_workers_process_every_upload_exactly_once(env, api):
    ids = [upload(env, api, f"a,b\n{i},x\n".encode()) for i in range(16)]
    outs, lock = [], threading.Lock()
    def run():
        w = env.worker()
        try:
            while (o := w.run_once()) is not None:
                with lock: outs.append(o)
        finally: w.close()
    ts = [threading.Thread(target=run) for _ in range(4)]
    [t.start() for t in ts]; [t.join(120) for t in ts]
    assert sorted(outs) == ["clean"] * 16
    for uid in ids: assert released_rows(env, uid) == 1 and job(env, uid)[:2] == ("done", 1)


def test_a_worker_that_lost_its_lease_cannot_overwrite_the_result(env, api):
    uid = upload(env, api)
    slow, fast = env.worker(worker_id="slow", lease_seconds=1), env.worker(worker_id="fast")
    try:
        claim = slow.claim()
        wait_for_lease_expiry()
        assert fast.run_once() == "clean"
        from intake.worker import LostLease
        with pytest.raises(LostLease): slow._process(claim)
    finally: slow.close(); fast.close()
    assert released_rows(env, uid) == 1 and state(env, uid)[0] == "clean"


def test_a_file_that_kills_every_worker_ends_in_needs_attention_not_a_loop(env, api):
    uid = upload(env, api)
    q(env, "UPDATE mda.intake_jobs SET max_attempts = 2 WHERE upload_id = %s", str(uid))
    for _ in range(2):
        crash(env, "worker_crash_during_scan"); wait_for_lease_expiry()
    assert env.drain() == ["dead:worker_crashed"]
    assert state(env, uid) == ("needs_attention", "worker_crashed") and job(env, uid)[0] == "dead"


# ---------------------------------------------------------------------------------------------- the scanner and the sandbox
def test_an_unavailable_scanner_keeps_the_file_held_and_backs_off_until_it_returns(env, api):
    uid = upload(env, api)
    down = M.FakeScanner(down=True)
    assert env.drain(down) == ["retry:scan_unavailable"]
    assert state(env, uid) == ("quarantined", None) and job(env, uid) == ("queued", 1, "scan_unavailable")
    assert env.drain(down) == [], "backoff: the job is not due again immediately"
    q(env, "UPDATE mda.intake_jobs SET run_after = now() WHERE upload_id = %s", str(uid))
    assert env.drain(M.FakeScanner()) == ["clean"] and job(env, uid)[:2] == ("done", 2)


def test_stale_signatures_count_as_no_scanner(env, api, tmp_path):
    import datetime as dt
    d = FakeDaemon(tmp_path / "clamd.sock")
    try:
        uid = upload(env, api)
        stale = ClamdScanner(d.path, timeout=2, now=lambda: dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc))
        assert env.drain(stale) == ["retry:scan_unavailable"] and state(env, uid) == ("quarantined", None)
    finally: d.close()


def test_a_scanner_outage_that_outlasts_the_retries_is_visible_and_an_operator_can_retry(env, api):
    uid = upload(env, api)
    assert env.drain(M.FakeScanner(down=True), backoff_base=0)[-1] == "dead:scan_unavailable"
    assert state(env, uid) == ("needs_attention", "scan_unavailable")
    svc = env.conn("mda_service")
    try:
        assert ops.retry(svc, TA, uid)["queued"]
        with pytest.raises(ops.OpsError): ops.retry(svc, TA, uid)                       # only a needs_attention upload can be retried
        assert {r["state"] for r in ops.health(svc)} >= {"queued"}
    finally: svc.close()
    assert env.drain() == ["clean"] and state(env, uid) == ("clean", None)


def test_an_unavailable_sandbox_is_retried_never_treated_as_a_verdict(env, api):
    uid = upload(env, api)
    def broken(data): raise SandboxError("isolation_unavailable", "test")
    assert env.drain(inspect=broken) == ["retry:sandbox_unavailable"] and state(env, uid) == ("quarantined", None)


@pytest.mark.parametrize("damage,reason", [("delete", "quarantine_missing"), ("alter", "quarantine_corrupt")])
def test_a_missing_or_altered_quarantine_copy_is_flagged_never_processed(env, api, damage, reason):
    uid = upload(env, api)
    f = env.quarantine_dir / str(TA) / str(uid)
    f.unlink() if damage == "delete" else f.write_bytes(f.read_bytes() + b"x")
    assert env.drain() == [f"dead:{reason}"]
    assert state(env, uid) == ("needs_attention", reason) and released_rows(env, uid) == 0


# ---------------------------------------------------------------------------------------------- the database
@pytest.fixture(scope="module")
def own(workdir):
    c = M.new_cluster()
    e = M.build_database(c, "faults", workdir / "faults_store")
    yield e
    e.close(); c.destroy()


def test_a_database_restart_during_processing_loses_nothing(own):
    api = own.client()
    ids = [upload(own, api, f"a,b\nrestart{i},x\n".encode()) for i in range(12)]
    stop, w = threading.Event(), own.worker(lease_seconds=2)
    t = threading.Thread(target=w.run, args=(stop, 0.2)); t.start()
    try:
        time.sleep(0.4)
        own.cluster.restart("immediate")                                           # crash-restart under the running worker
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and q(own, "SELECT count(*) FROM mda.uploads WHERE state = 'clean' AND id = ANY(%s::uuid[])", [str(i) for i in ids])[0][0] < len(ids):
            time.sleep(0.5)
    finally: stop.set(); t.join(30); w.close()
    for uid in ids: assert state(own, uid)[0] == "clean" and released_rows(own, uid) == 1, uid
