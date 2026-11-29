"""Restart survival. Run: part of make verify-m2 (test-isolation)
A dedicated cluster is used so stopping the database cannot disturb other tests. Data written through the API must survive:
a graceful database restart, a simulated crash (immediate shutdown, WAL recovery), an application restart (new process state), and a
migration run on the already-migrated database. The file store lives outside the database and must survive too."""
import pathlib
import pytest
import mda_support as M
from mdb import migrate, seed
from mdb.store import LocalObjectStore

TA, TB = seed.tenant_id("alder"), seed.tenant_id("brindle")
REV = seed.user_id("alder", "reviewer")
H = lambda: M.bearer(REV)


@pytest.fixture(scope="module")
def own(workdir):
    c = M.new_cluster()
    env = M.build_database(c, "persist", workdir / "persist_store")
    yield env
    env.close()
    c.destroy()


def test_state_survives_database_restart_crash_and_app_restart(own):
    api = own.client()
    cid = api.post(f"/v1/tenants/{TA}/clients", headers=H(), json={"name": "Persistent Client", "reference": "PC01"}).json()["id"]
    jid = api.post(f"/v1/tenants/{TA}/jobs", headers=H(), json={"client_id": cid, "title": "Persistent job", "period_start": "2025-04-06", "period_end": "2026-04-05", "status": "open"}).json()["id"]
    kept = b"item,amount\nmust survive,1\n"
    uid = api.post(f"/v1/tenants/{TA}/jobs/{jid}/uploads?filename=keep.csv", headers=H(), content=kept).json()["id"]
    assert own.drain() == ["clean"]
    oid = api.get(f"/v1/tenants/{TA}/uploads/{uid}", headers=H()).json()["released_object_id"]
    # and one upload is left waiting in the durable queue across every restart below, then processed at the end (M3a)
    waiting = api.post(f"/v1/tenants/{TA}/jobs/{jid}/uploads?filename=later.csv", headers=H(), content=b"a,b\nqueued,2\n").json()["id"]
    def check(client, label):
        assert client.get(f"/v1/tenants/{TA}/clients/{cid}", headers=H()).json()["name"] == "Persistent Client", label
        assert client.get(f"/v1/tenants/{TA}/jobs/{jid}", headers=H()).json()["status"] == "open", label
        d = client.get(f"/v1/tenants/{TA}/objects/{oid}", headers=H())
        assert d.status_code == 200 and d.content == kept, label
        assert client.get(f"/v1/tenants/{TA}/uploads/{waiting}", headers=H()).json()["state"] == "quarantined", f"{label}: the queued upload is still there, still held"
        assert client.get(f"/v1/tenants/{TB}/clients/{cid}", headers=H()).status_code == 404, f"{label}: isolation still holds"
        members = client.get(f"/v1/tenants/{TA}/members", headers=M.bearer(seed.user_id("alder", "admin"))).json()["items"]
        assert sum(1 for m in members if m["revoked_at"]) == 1, f"{label}: the seeded revocation is still a revocation"
    check(api, "before")
    own.cluster.restart("fast")
    check(api, "same app object after graceful restart (pool reconnects)")
    own.cluster.restart("immediate")                 # crash: no shutdown checkpoint, the server replays WAL on start
    check(api, "same app object after simulated crash")
    check(own.client(), "brand-new app instance (application restart)")
    assert own.drain() == ["clean"], "the job queued before the restarts is processed after them"
    assert api.get(f"/v1/tenants/{TA}/uploads/{waiting}", headers=H()).json()["state"] == "clean"
    # audit history is state too
    c = own.admin()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT count(*) FROM mda.audit_events WHERE action IN ('clients.insert', 'jobs.insert', 'storage_objects.insert', 'uploads.insert')"); assert cur.fetchone()[0] >= 3 + 6 + 6 + 2 + 2
    finally: c.close()


def test_running_migrations_again_after_restart_changes_nothing(own):
    own.cluster.restart("fast")
    c = own.admin()
    try:
        before = migrate.Migrator(c).status()
        assert migrate.Migrator(c).up() == []
        assert migrate.Migrator(c).status() == before == {"applied": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11], "pending": [], "latest": 11}
    finally: c.close()


def test_seed_is_idempotent_across_restarts(own, workdir):
    own.cluster.restart("fast")
    svc = own.conn("mda_service")
    try:
        out = seed.seed(svc, LocalObjectStore(workdir / "persist_store"), "demo")
    finally: svc.close()
    assert out == {"tenants": 0, "users": 0, "memberships": 0, "clients": 0, "jobs": 0, "objects": 0}, f"re-seeding must add nothing: {out}"
