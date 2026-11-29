"""Fault injection for the client link path and for previews. Part of: make test-link-faults.
A link revoked while a file is still arriving, an API process killed after the quarantine write on the link path, and a worker killed after
writing preview objects but before committing. The invariant: no upload is lost or counted twice, nothing is accepted by a dead link, and a
retried release records exactly one set of previews whose bytes match their recorded hashes."""
import hashlib, socket, threading, time, uuid
import httpx, pytest, uvicorn
import intake_fixtures as X
import mda_support as M
from intake import ops
from intake.worker import preview_object_id
from mdb import seed
from test_isolation import TA, A, A_JOB
from test_upload_faults import crash, q, state, wait_for_lease_expiry, UP

H = lambda: M.bearer(seed.user_id(A, "reviewer"))
LINKS = f"/v1/tenants/{TA}/jobs/{A_JOB}/links"


@pytest.fixture
def api(env): return env.client(link_cookie_secure=False)


def new_link(api, **body):
    r = api.post(LINKS, headers=H(), json=body); assert r.status_code == 201, r.text
    return r.json()


def files_received(env, lid): return q(env, "SELECT files_received FROM mda.upload_links WHERE id = %s", lid)[0][0]


@pytest.fixture
def server(env):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = uvicorn.Server(uvicorn.Config(env.app(link_cookie_secure=False), host="127.0.0.1", port=port, log_level="warning", access_log=False))
    t = threading.Thread(target=srv.run, daemon=True); t.start()
    for _ in range(200):
        if srv.started: break
        time.sleep(0.05)
    assert srv.started
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True; t.join(10)


def test_a_link_revoked_while_files_are_arriving_takes_nothing_more(env, server):
    """Real HTTP: the first file arrives and is stored; staff revoke the link; the rest of the same request is refused, and nothing of it is kept."""
    link = httpx.post(server + LINKS, headers=H(), json={}).json()
    boundary = "----mdaRevokeTest"
    part = lambda name, data: (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"{name}\"\r\nContent-Type: application/pdf\r\n\r\n").encode() + data + b"\r\n"
    revoked = threading.Event()

    def body():
        yield part("first.pdf", X.mini_pdf(pages=1))
        yield f"--{boundary}\r\nContent-Disposition: form-data; name=\"files\"; filename=\"second.pdf\"\r\n".encode()   # the boundary ends file 1
        for _ in range(200):                                                                                          # wait until the server stored it
            if q(env, "SELECT count(*) FROM mda.uploads WHERE upload_link_id = %s", link["id"])[0][0] == 1: break
            time.sleep(0.05)
        assert httpx.post(f"{server}/v1/tenants/{TA}/links/{link['id']}/revoke", headers=H()).status_code == 200
        revoked.set()
        yield b"Content-Type: application/pdf\r\n\r\n" + X.mini_pdf(pages=2) + b"\r\n"
        yield f"--{boundary}--\r\n".encode()

    r = httpx.post(server + link["url_path"] + "/files", content=body(), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=60)
    assert revoked.is_set()
    assert r.status_code == 404 and "not valid any more" in r.text, "the client is told the link is dead"
    names = [n for (n,) in q(env, "SELECT filename FROM mda.uploads WHERE upload_link_id = %s", link["id"])]
    assert names == ["first.pdf"], "the file that arrived before the revoke is kept; the one after is not"
    assert files_received(env, link["id"]) == 1
    assert len(list((env.quarantine_dir / str(TA)).iterdir())) == 1, "no quarantine copy of the refused file"
    assert httpx.get(server + link["url_path"]).status_code == 404


def test_an_api_crash_after_the_quarantine_write_on_the_link_path_counts_nothing(env, api, tmp_path):
    link = new_link(api)
    f = tmp_path / "f.pdf"; f.write_bytes(X.mini_pdf())
    crash(env, "link_crash_after_quarantine_write", T_PATH=link["url_path"], T_FILE=str(f))
    assert q(env, "SELECT count(*) FROM mda.uploads")[0][0] == 0, "the row never committed"
    assert files_received(env, link["id"]) == 0, "the crashed file is not counted against the link"
    orphans = list((env.quarantine_dir / str(TA)).iterdir())
    assert len(orphans) == 1
    svc = env.conn("mda_service")
    try: assert ops.sweep(svc, env.quarantine_dir, confirm=True, min_age_seconds=0)["orphans"][0]["deleted"] and not orphans[0].exists()
    finally: svc.close()
    r = api.post(link["url_path"] + "/files", files=[("files", ("again.pdf", f.read_bytes(), "application/pdf"))], follow_redirects=False)
    assert r.status_code == 303 and files_received(env, link["id"]) == 1, "the client simply sends it again"
    assert env.drain() == ["clean"]


@pytest.mark.parametrize("puts", [2, 3], ids=["after_first_preview_page", "after_last_preview_page"])
def test_a_worker_killed_after_writing_previews_converges_to_one_set(env, api, puts):
    r = api.post(UP, params={"filename": "f.pdf"}, headers=H(), content=X.mini_pdf(pages=2)); uid = uuid.UUID(r.json()["id"])
    crash(env, "worker_crash_after_preview_write", T_PUTS=str(puts))
    written = [(env.store_dir / str(TA) / str(preview_object_id(uid, i))).exists() for i in (1, 2)]
    assert written == [True, puts == 3], "the preview bytes reached the store..."
    assert state(env, uid)[0] == "quarantined" and q(env, "SELECT count(*) FROM mda.document_previews")[0][0] == 0, "...but nothing was recorded"
    wait_for_lease_expiry()
    assert env.drain() == ["clean"]
    rows = q(env, "SELECT page, id, sha256, size_bytes FROM mda.document_previews WHERE upload_id = %s ORDER BY page", str(uid))
    assert [p for p, *_ in rows] == [1, 2]
    for _, pid, sha, size in rows:
        data = (env.store_dir / str(TA) / str(pid)).read_bytes()
        assert hashlib.sha256(data).hexdigest() == sha and len(data) == size
    assert q(env, "SELECT preview_status, preview_pages FROM mda.uploads WHERE id = %s", str(uid))[0] == ("ready", 2)
